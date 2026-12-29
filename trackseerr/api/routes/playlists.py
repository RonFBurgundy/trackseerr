"""Playlist management routes with SSRF protection, targeting, and direct track imports."""

import concurrent.futures
import hashlib
import json
import logging
import threading
import time
from typing import Any, Literal, Optional, Union

import requests
import spotipy
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator, model_validator

from trackseerr.api.dependencies import (
    get_config,
    get_current_user,
    get_current_user_or_api_key,
    get_db,
    get_deezer_client,
    get_media_client,
    get_spotify_client,
    has_permission,
    require_admin,
    require_permission,
)
from trackseerr.api.routes.issues import _Stripped, _is_admin, _reject_control_chars, file_issue
from trackseerr.missing_state import annotate_monitor_state
from trackseerr.api.routes.sync import (
    _dispatch_server_push,
    _playlist_servers,
    _push_to_extra_server,
    _server_push_outcome,
)
from trackseerr.api.schemas.playlists import (
    FeaturedChart,
    ListeningSourcesResponse,
    PlaylistAutoRequestResponse,
    PlaylistDeletedResponse,
    PlaylistEnabledResponse,
    PlaylistImportResponse,
    PlaylistMonitorModeResponse,
    PlaylistRecord,
    PlaylistServersRequest,
    PlaylistServersResponse,
    PlaylistTargetsResponse,
    PlaylistTrackItem,
    PlaylistTracksResponse,
    TrackAliasSuggestion,
)
from trackseerr.clients.deezer import DeezerApiUnavailable, DeezerClient
from trackseerr.clients.import_lists import listenbrainz as lb_provider
from trackseerr.clients.import_lists.base import ImportListError
from trackseerr.media_servers import PlaylistSyncOptions, as_media_server, describe_error
from trackseerr.media_servers.registry import ServerRecord
from trackseerr.clients.spotify import SpotifyClient
from trackseerr.clients.spotify_scraper import SpotifyWebScraper
from trackseerr.clients.youtube_music import get_shared_youtube_music_client
from ytmusicapi.exceptions import YTMusicError
from trackseerr.config import MEDIA_SERVER_NONE, Config
from trackseerr.native_match import match_playlist_tracks_native, resolve_playlist_library_hits
from trackseerr.library_monitoring import validate_list_monitor_mode
from trackseerr.list_monitoring import apply_playlist_missing_safely
from trackseerr.m3u import parse_m3u
from trackseerr.listening_playlists import (
    PROVIDER_LISTENBRAINZ,
    KIND_LB_CREATED_FOR,
    ListeningSourceError,
    describe_source,
    fetch_listening_tracks,
    list_sources,
    playlist_id_for,
    resolve_created_for_slug,
    validate_source,
)
from trackseerr.models import IssueType, Playlist, Track, UserPermission
from trackseerr.playlist_policy import initial_monitor_mode_forced, is_listening_playlist, is_smart_collection
from trackseerr.redaction import safe_exc
from trackseerr.security import (
    extract_deezer_id,
    extract_spotify_id,
    extract_youtube_music_id,
    is_private_youtube_list,
    is_safe_image_url,
    sanitize_text,
)
from trackseerr.storage import Database
from trackseerr.track_alias_store import track_alias_key

logger = logging.getLogger(__name__)

router = APIRouter()

# Album and artist modes add to the library with no quota or approval, so only admins may pick them. Track mode
# searches every missing track on its own, so it needs admin or the AUTO_REQUEST_PLAYLISTS permission.
NON_ADMIN_MONITOR_MODES = ("track", "none")
SUGGESTION_DETAILS_MAX = 2000
LISTENING_MODE_DETAIL = "Listening playlists only list missing tracks; use auto-request instead"


def _require_mode_allowed(current_user: dict[str, Any], mode: Optional[str]) -> None:
    if mode is None or mode == "none" or current_user.get("is_admin"):
        return
    if mode not in NON_ADMIN_MONITOR_MODES:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only admins can set an album or artist monitor mode",
        )
    if not has_permission(current_user, UserPermission.AUTO_REQUEST_PLAYLISTS):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You need the auto-request playlist tracks permission to acquire missing tracks automatically",
        )


def _require_auto_request_allowed(current_user: dict[str, Any]) -> None:
    if not has_permission(current_user, UserPermission.AUTO_REQUEST_PLAYLISTS):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You need the auto-request playlist tracks permission to request missing tracks automatically",
        )


def _reject_listening_mode(playlist: dict[str, Any], mode: Optional[str]) -> None:
    if mode not in (None, "none"):
        if is_smart_collection(playlist):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Smart collections only list tracks already in your library",
            )
        if is_listening_playlist(playlist):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=LISTENING_MODE_DETAIL)


def _force_list_only_if_not_allowed(db: Database, playlist_id: str, current_user: dict[str, Any]) -> None:
    """A new playlist of a user who may not auto-request is list-only whatever the column default is."""
    forced = initial_monitor_mode_forced(current_user)
    if forced is not None:
        db.set_playlist_monitor_mode(playlist_id, forced)


def _apply_missing_in_background(db: Database, config: Config, playlist_id: str) -> None:
    """Runs the monitor-mode apply (MusicBrainz lookups, Lidarr waits) off the request thread."""
    threading.Thread(
        target=apply_playlist_missing_safely,
        args=(db, config, playlist_id),
        name=f"playlist-monitor-{playlist_id}",
        daemon=True,
    ).start()


class PlaylistCreateRequest(BaseModel):
    url_or_id: str = Field(..., description="Spotify/Deezer URL, URI, or alphanumeric/numeric ID")
    service: Optional[str] = Field(default=None, description="Optional service hint: 'spotify', 'deezer' or 'youtube_music'")
    targets: Optional[list[str]] = Field(default=None, description="Optional list of target user IDs")


class TrackImportItem(BaseModel):
    title: str = Field(..., description="Track title")
    artist: Optional[str] = Field(default="", description="Artist name")
    album: Optional[str] = Field(default="", description="Album name")
    uri: Optional[str] = Field(default="", description="Optional Spotify/Deezer URI or URL")


class PlaylistDirectImportRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=200, description="Playlist name")
    service: Optional[str] = Field(default="spotify", description="Service tag: spotify, deezer, or custom")
    description: Optional[str] = Field(default="", max_length=1000, description="Playlist description")
    poster_url: Optional[str] = Field(default="", description="Cover artwork URL")
    tracks: list[TrackImportItem] = Field(..., min_length=1, max_length=2000, description="List of tracks to import")
    targets: Optional[list[str]] = Field(default=None, description="Optional target user IDs")


class PlaylistTargetsRequest(BaseModel):
    user_ids: list[str] = Field(..., description="List of target user IDs for this playlist")


class PlaylistEnabledRequest(BaseModel):
    """Playlist settings update: ``enabled`` and/or ``monitor_mode`` (at least one)."""

    enabled: Optional[bool] = Field(
        default=None, description="True if playlist should be auto-synced; False if paused/static"
    )
    monitor_mode: Optional[str] = Field(
        default=None, description="What a sync does with missing tracks: track, album, artist or none"
    )

    @field_validator("monitor_mode")
    @classmethod
    def _valid_mode(cls, value: Optional[str]) -> Optional[str]:
        return None if value is None else validate_list_monitor_mode(value)

    @model_validator(mode="after")
    def _something_to_change(self) -> "PlaylistEnabledRequest":
        if self.enabled is None and self.monitor_mode is None:
            raise ValueError("Provide enabled and/or monitor_mode")
        return self


class PlaylistMonitorModeRequest(BaseModel):
    monitor_mode: str = Field(..., description="track, album, artist or none")

    @field_validator("monitor_mode")
    @classmethod
    def _valid_mode(cls, value: str) -> str:
        return validate_list_monitor_mode(value)


class ListeningPlaylistCreateRequest(BaseModel):
    provider: Literal["lastfm", "listenbrainz"] = Field(..., description="Linked scrobbling account to read")
    kind: str = Field(
        ...,
        description="Last.fm: loved or top_tracks. ListenBrainz: playlist or created_for",
    )
    ref: str = Field(
        default="",
        max_length=200,
        description="Last.fm top_tracks period, or the ListenBrainz playlist id (for created_for: that playlist or its kind)",
    )
    keep_in_sync: bool = Field(default=True, description="Refresh the playlist on every sync cycle")
    auto_request: bool = Field(
        default=False, description="Request missing tracks automatically (admin or auto-request permission)"
    )


class PlaylistAutoRequestRequest(BaseModel):
    auto_request: bool


class M3UImportRequest(BaseModel):
    content: str = Field(..., min_length=1, description="Raw M3U/M3U8 file contents")
    name: Optional[str] = Field(default="Imported M3U Playlist", max_length=200, description="Playlist title")
    description: Optional[str] = Field(default="Imported from M3U playlist file", max_length=1000)
    targets: Optional[list[str]] = Field(default=None, description="Optional target user IDs")


FEATURED_CHARTS = [
    {
        "id": "chart-billboard-hot-100",
        "name": "Billboard Hot 100",
        "service": "spotify",
        "url_or_id": "6UeSakyzhiEt4NB3UAd6NQ",
        "description": "The weekly definitive list of the most popular songs in the United States across all genres.",
        "poster_url": "https://image-cdn-ak.spotifycdn.com/image/ab67706c0000bebb8d0e513812822a1b9448a379",
        "category": "Charts",
    },
    {
        "id": "chart-todays-top-hits",
        "name": "Today's Top Hits",
        "service": "spotify",
        "url_or_id": "37i9dQZF1DXcBWIGoYBM5M",
        "description": "The hottest 50 tracks in the world right now, updated weekly.",
        "poster_url": "https://i.scdn.co/image/ab67706f00000002161f30141f173c35b80a5a3a",
        "category": "Charts",
    },
    {
        "id": "chart-global-viral-50",
        "name": "Viral 50 - Global",
        "service": "spotify",
        "url_or_id": "37i9dQZF1DX2L0iB23Enbq",
        "description": "The most viral tracks across social media and streaming worldwide.",
        "poster_url": "https://i.scdn.co/image/ab67706f00000002c98d697855e347ad68b209c1",
        "category": "Trending",
    },
    {
        "id": "chart-rock-classics",
        "name": "Rock Classics",
        "service": "spotify",
        "url_or_id": "37i9dQZF1DWXRqgorJj26U",
        "description": "Iconic rock anthems and timeless guitar legends through the decades.",
        "poster_url": "https://i.scdn.co/image/ab67706f0000000278b4745cb9ce8ffe32da91f9",
        "category": "Classics",
    },
    {
        "id": "chart-chill-hits",
        "name": "Chill Hits",
        "service": "spotify",
        "url_or_id": "37i9dQZF1DX4WYpdgoIcn6",
        "description": "Kick back with the best relaxed pop, acoustic, and downtempo melodies.",
        "poster_url": "https://i.scdn.co/image/ab67706f000000029bbd352b22bbec2412702581",
        "category": "Mood",
    },
    {
        "id": "chart-deezer-top-worldwide",
        "name": "Deezer Top Worldwide",
        "service": "deezer",
        "url_or_id": "3155776842",
        "description": "The top streamed music tracks globally on Deezer.",
        "poster_url": "https://e-cdns-images.dzcdn.net/images/cover/9082ebca4314c1d76378e9b049d53c73/500x500-000000-80-0-0.jpg",
        "category": "Charts",
    },
]


def _guard_existing_playlist(
    db: Database, playlist_id: str, current_user: dict[str, Any]
) -> Optional[dict[str, Any]]:
    """Returns the existing playlist row (or None). Non-admins touching another user's row get 404."""
    existing = db.get_playlist(playlist_id)
    if existing is None:
        return None
    if current_user.get("is_admin"):
        return existing
    owner = existing.get("creator_id")
    if owner is None or str(owner) != str(current_user["id"]):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Playlist not found")
    return existing


def _attach_server_fields(db: Database, playlist: dict[str, Any], is_admin: bool) -> None:
    """Populate admin-only per-server exclusions and sync state; non-admins get empty defaults."""
    if is_admin:
        pid = str(playlist["id"])
        playlist["excluded_servers"] = sorted(db.get_playlist_server_excludes(pid))
        playlist["server_states"] = [
            {
                "server_id": st["server_id"],
                "status": st["status"],
                "matched": st["matched"],
                "missing": st["missing"],
                "error": st["error"],
                "synced_at": st["synced_at"],
            }
            for st in db.list_playlist_server_state(pid)
        ]
    else:
        playlist["excluded_servers"] = []
        playlist["server_states"] = []


def _subscribe_to_existing(
    db: Database,
    playlist_id: str,
    existing: Optional[dict[str, Any]],
    current_user: dict[str, Any],
    requested: Optional[list[str]],
) -> Optional[dict[str, Any]]:
    """When a non-admin adds a playlist another user owns, subscribe them to it and return the row; else None."""
    if existing is None or current_user.get("is_admin"):
        return None
    owner = existing.get("creator_id")
    uid = str(current_user["id"])
    if owner is not None and str(owner) == uid:
        return None
    db.set_playlist_targets(playlist_id, _resolve_targets(db, playlist_id, existing, current_user, requested))
    logger.info("User %s subscribed to existing playlist %s", uid, playlist_id)
    playlist = db.get_playlist(playlist_id) or existing
    playlist["targets"] = db.get_playlist_targets(playlist_id)
    _attach_server_fields(db, playlist, bool(current_user.get("is_admin")))
    playlist["subscribed"] = True
    return playlist


def _resolve_targets(
    db: Database,
    playlist_id: str,
    existing: Optional[dict[str, Any]],
    current_user: dict[str, Any],
    requested: Optional[list[str]],
) -> list[str]:
    """Targets to persist. Non-admins never wipe other users' targets on an existing playlist."""
    uid = str(current_user["id"])
    if current_user.get("is_admin"):
        return list(requested) if requested is not None else [uid]
    if existing is None:
        return [uid]
    current = db.get_playlist_targets(playlist_id)
    return current if uid in current else [*current, uid]


@router.get("", response_model=list[PlaylistRecord], response_model_exclude_unset=True)
def list_playlists(
    current_user: dict[str, Any] = Depends(get_current_user_or_api_key),
    db: Database = Depends(get_db),
) -> list[dict[str, Any]]:
    """Lists playlists. Admins see all; regular users see only playlists they created or that target them."""
    if current_user.get("is_admin"):
        playlists = db.list_playlists()
    else:
        playlists = db.list_playlists(user_id=str(current_user["id"]))

    is_admin = bool(current_user.get("is_admin"))
    for p in playlists:
        p["targets"] = db.get_playlist_targets(p["id"])
        _attach_server_fields(db, p, is_admin)

    return playlists


def _fetch_tracks_snapshot(
    service: str,
    pl_id: str,
    spotify_client: Optional[Union[SpotifyClient, SpotifyWebScraper]],
    deezer_client: Optional[DeezerClient],
) -> Optional[str]:
    """JSON snapshot of the playlist's source tracks, or None when unavailable (a failed fetch never fails the add)."""
    if service == "spotify":
        client = spotify_client
    elif service == "deezer":
        client = deezer_client
    elif service == "youtube_music":
        client = get_shared_youtube_music_client()
    else:
        client = None
    if client is None:
        return None
    try:
        fetched = client.get_playlist_tracks(pl_id)
    except DeezerApiUnavailable as e:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=e.message) from e
    except (spotipy.exceptions.SpotifyException, requests.RequestException, ValueError, KeyError, YTMusicError) as e:
        logger.warning("Could not load %s tracks for %s: %s", service, pl_id, e)
        return None
    if not isinstance(fetched, list) or not fetched:
        return None
    return json.dumps(
        [{"title": t.title, "artist": t.artist, "album": t.album, "url": t.url} for t in fetched]
    )


def _track_key(artist: Any, title: Any) -> tuple[str, str]:
    return (str(artist or "").casefold().strip(), str(title or "").casefold().strip())


def _alias_suggestion(alias: Optional[dict[str, Any]]) -> Optional[Literal["pending", "approved"]]:
    """The state of a suggested-match ``alias`` row for a track, or None (ignore rows are not suggestions)."""
    if alias is None or alias["kind"] != "alias":
        return None
    return "approved" if alias["status"] == "approved" else "pending"


def _snapshot_entries(playlist: dict[str, Any]) -> list[dict[str, Any]]:
    raw = playlist.get("tracks_json")
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except ValueError:
        logger.warning("Playlist %s has invalid tracks_json; showing no stored tracks", playlist.get("id"))
        return []
    return [t for t in data if isinstance(t, dict)] if isinstance(data, list) else []


def _resolve_playlist_source(url_or_id: str, service_hint: Optional[str]) -> tuple[str, str]:
    if is_private_youtube_list(url_or_id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Liked Music and Watch Later are private — share a public or unlisted playlist instead",
        )

    hint = service_hint.lower().strip() if service_hint else None
    pl_id: Optional[str] = None
    service: Optional[str] = None

    if hint == "spotify":
        pl_id = extract_spotify_id(url_or_id)
        service = "spotify"
    elif hint == "deezer":
        pl_id = extract_deezer_id(url_or_id)
        service = "deezer"
    elif hint == "youtube_music":
        pl_id = extract_youtube_music_id(url_or_id)
        service = "youtube_music"
    else:
        sp_id = extract_spotify_id(url_or_id)
        dz_id = extract_deezer_id(url_or_id)
        yt_id = extract_youtube_music_id(url_or_id)
        if sp_id:
            pl_id = sp_id
            service = "spotify"
        elif dz_id:
            pl_id = dz_id
            service = "deezer"
        elif yt_id:
            pl_id = yt_id
            service = "youtube_music"

    if not pl_id or not service:
        logger.warning("Rejected invalid or malicious playlist input: '%s'", url_or_id)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid Spotify, Deezer or YouTube Music playlist URL or ID",
        )
    return pl_id, service


def _validate_youtube_music_playlist(pl_id: str) -> list[Track]:
    yt_client = get_shared_youtube_music_client()
    try:
        yt_meta = yt_client.get_playlist_by_id(pl_id)
    except Exception as e:
        logger.warning("Could not fetch YouTube Music metadata for %s: %s", pl_id, e)
        yt_meta = None
    if yt_meta is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Couldn't read this YouTube Music playlist. Make sure it is set to Public or Unlisted — private playlists can't be read.",
        )
    try:
        yt_tracks = yt_client.get_playlist_tracks(pl_id)
    except Exception as e:
        logger.warning("Could not fetch YouTube Music tracks for %s: %s", pl_id, e)
        yt_tracks = []
    if not yt_tracks:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Couldn't read this YouTube Music playlist. Make sure it is set to Public or Unlisted — private playlists can't be read.",
        )
    return yt_tracks


def _fetch_playlist_metadata(
    service: str,
    pl_id: str,
    spotify_client: Optional[Union[SpotifyClient, SpotifyWebScraper]],
    deezer_client: Optional[DeezerClient],
) -> tuple[str, str, str]:
    if service == "youtube_music":
        default_title = f"YouTube Music Playlist {pl_id}"
    else:
        default_title = f"{service.title()} Playlist {pl_id}"
    title = default_title
    description = ""
    poster_url = ""

    if service == "spotify" and spotify_client:
        try:
            meta = spotify_client.get_playlist_by_id(pl_id)
            if meta:
                title = meta.name
                description = meta.description
                poster_url = meta.poster
        except Exception as e:
            logger.warning("Could not fetch Spotify metadata for %s: %s", pl_id, e)
    elif service == "deezer" and deezer_client:
        try:
            meta = deezer_client.get_playlist_by_id(pl_id)
            if meta:
                title = meta.name
                description = meta.description
                poster_url = meta.poster
        except DeezerApiUnavailable as e:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=e.message) from e
        except Exception as e:
            logger.warning("Could not fetch Deezer metadata for %s: %s", pl_id, e)
    elif service == "youtube_music":
        try:
            meta = get_shared_youtube_music_client().get_playlist_by_id(pl_id)
            if meta:
                title = meta.name
                description = meta.description
                poster_url = meta.poster
        except Exception as e:
            logger.warning("Could not fetch YouTube Music metadata for %s: %s", pl_id, e)

    clean_title = sanitize_text(title) or default_title
    clean_desc = sanitize_text(description)
    return clean_title, clean_desc, poster_url


@router.post("", response_model=PlaylistRecord, response_model_exclude_unset=True, status_code=status.HTTP_201_CREATED)
def create_playlist(
    req: PlaylistCreateRequest,
    current_user: dict[str, Any] = Depends(get_current_user),
    db: Database = Depends(get_db),
    spotify_client: Optional[Union[SpotifyClient, SpotifyWebScraper]] = Depends(get_spotify_client),
    deezer_client: Optional[DeezerClient] = Depends(get_deezer_client),
) -> dict[str, Any]:
    """Adds playlist via Spotify/Deezer/YouTube Music URL or ID. Validates SSRF.

    Extracts metadata and sets initial targets.
    """
    pl_id, service = _resolve_playlist_source(req.url_or_id, req.service)

    yt_tracks = _validate_youtube_music_playlist(pl_id) if service == "youtube_music" else []

    existing = db.get_playlist(pl_id)
    subscribed = _subscribe_to_existing(db, pl_id, existing, current_user, req.targets)
    if subscribed is not None:
        return subscribed

    clean_title, clean_desc, poster_url = _fetch_playlist_metadata(service, pl_id, spotify_client, deezer_client)

    if service == "youtube_music" and yt_tracks:
        snapshot_json = json.dumps(
            [{"title": t.title, "artist": t.artist, "album": t.album, "url": t.url} for t in yt_tracks]
        )
    else:
        snapshot_json = _fetch_tracks_snapshot(service, pl_id, spotify_client, deezer_client)

    # Upsert playlist into DB with creator_id
    creator_id = str(current_user["id"])
    playlist = db.upsert_playlist(
        playlist_id=pl_id,
        name=clean_title,
        service=service,
        description=clean_desc,
        poster_url=poster_url,
        creator_id=creator_id,
        **({"tracks_json": snapshot_json} if snapshot_json else {}),
    )

    if existing is None:
        _force_list_only_if_not_allowed(db, pl_id, current_user)
        playlist = db.get_playlist(pl_id) or playlist
    initial_targets = _resolve_targets(db, pl_id, existing, current_user, req.targets)
    db.set_playlist_targets(pl_id, initial_targets)
    playlist["targets"] = db.get_playlist_targets(pl_id)
    _attach_server_fields(db, playlist, bool(current_user.get("is_admin")))

    return playlist


@router.get("/listening/sources", response_model=ListeningSourcesResponse, response_model_exclude_unset=True)
def get_listening_sources(
    current_user: dict[str, Any] = Depends(get_current_user),
    db: Database = Depends(get_db),
    config: Config = Depends(get_config),
) -> dict[str, Any]:
    """What the current user can build a playlist from: their own linked Last.fm / ListenBrainz accounts only."""
    sources = list_sources(db, config, str(current_user["id"]))
    sources["can_auto_request"] = has_permission(current_user, UserPermission.AUTO_REQUEST_PLAYLISTS)
    return sources


@router.post("/listening", response_model=PlaylistImportResponse, response_model_exclude_unset=True, status_code=status.HTTP_201_CREATED)
def create_listening_playlist(
    req: ListeningPlaylistCreateRequest,
    current_user: dict[str, Any] = Depends(get_current_user),
    db: Database = Depends(get_db),
    config: Config = Depends(get_config),
    plex_client: Optional[Any] = Depends(get_media_client),
) -> dict[str, Any]:
    """Creates a playlist from the current user's own Last.fm or ListenBrainz listening.

    Missing tracks are listed only. ``auto_request`` opts into requesting them and needs admin or the
    auto-request permission. The owner is also the only target, and the monitor mode is always ``none``.
    """
    if req.auto_request:
        _require_auto_request_allowed(current_user)
    user_id = str(current_user["id"])
    try:
        kind, ref = validate_source(req.provider, req.kind, req.ref)
        title: Optional[str] = None
        if req.provider == PROVIDER_LISTENBRAINZ and kind == KIND_LB_CREATED_FOR:
            ref, title = resolve_created_for_slug(db, user_id, ref)
        playlist_id = playlist_id_for(user_id, req.provider, kind, ref)
        draft = {
            "creator_id": user_id,
            "service": req.provider,
            "source_kind": kind,
            "source_ref": ref,
        }
        tracks = fetch_listening_tracks(db, config, draft)
    except ListeningSourceError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    if req.provider == PROVIDER_LISTENBRAINZ and kind != KIND_LB_CREATED_FOR:
        title = _own_playlist_title(db, user_id, ref)
    name = sanitize_text(describe_source(req.provider, kind, ref, title))
    _guard_existing_playlist(db, playlist_id, current_user)
    tracks_json = json.dumps([{"title": t.title, "artist": t.artist, "album": t.album} for t in tracks])
    db.upsert_playlist(
        playlist_id=playlist_id,
        name=name,
        service=req.provider,
        description="Built from your listening history",
        enabled=req.keep_in_sync,
        creator_id=user_id,
        tracks_json=tracks_json,
    )
    db.set_playlist_source(playlist_id, kind, ref)
    db.set_playlist_monitor_mode(playlist_id, "none")
    db.set_playlist_auto_request(playlist_id, req.auto_request)
    targets = [user_id]
    db.set_playlist_targets(playlist_id, targets)

    matched_count, missing_count = _sync_stored_playlist(
        db, config, plex_client, playlist_id, name, "Built from your listening history", "", tracks, targets
    )
    return {
        "id": playlist_id,
        "name": name,
        "service": req.provider,
        "track_count": len(tracks),
        "matched_count": matched_count,
        "missing_count": missing_count,
        "targets": targets,
        "status": "created",
    }


def _own_playlist_title(db: Database, user_id: str, mbid: str) -> Optional[str]:
    """Title of one of the user's own ListenBrainz playlists, or None when it is someone else's or unreachable."""
    cfg = db.get_scrobble_config(user_id) or {}
    username = str(cfg.get("listenbrainz_username") or "").strip()
    if not username:
        return None
    try:
        for entry in lb_provider.list_user_playlists(username, {"token": str(cfg.get("listenbrainz_token") or "")}):
            if entry["mbid"] == mbid:
                return entry["title"] or None
    except ImportListError as exc:
        logger.info("Could not look up the title of ListenBrainz playlist %s: %s", mbid, exc)
    return None


@router.put("/{playlist_id}/auto-request", response_model=PlaylistAutoRequestResponse, response_model_exclude_unset=True)
def set_playlist_auto_request(
    playlist_id: str,
    req: PlaylistAutoRequestRequest,
    current_user: dict[str, Any] = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Turns automatic requesting of a listening playlist's missing tracks on or off.

    Turning it on needs admin or the auto-request permission (403 otherwise); turning it off is always allowed.
    """
    playlist = db.get_playlist(playlist_id)
    is_admin = bool(current_user.get("is_admin"))
    is_creator = bool(playlist) and str(playlist.get("creator_id")) == str(current_user["id"])
    if not playlist or not (is_admin or is_creator):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Playlist not found")
    if is_smart_collection(playlist):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Smart collections only list tracks already in your library",
        )
    if not is_listening_playlist(playlist):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Only listening playlists can auto-request missing tracks"
        )
    if req.auto_request:
        _require_auto_request_allowed(current_user)
    db.set_playlist_auto_request(playlist_id, req.auto_request)
    return {"id": playlist_id, "auto_request": req.auto_request}


_FEATURED_COVER_CACHE: dict[str, tuple[float, str]] = {}
_FEATURED_COVER_LOCK = threading.Lock()
_FEATURED_COVER_TTL_SECONDS = 12 * 3600


def _featured_with_live_covers(
    spotify_client: Optional[Union[SpotifyClient, SpotifyWebScraper]],
    deezer_client: Optional[DeezerClient],
) -> list[dict[str, Any]]:
    """Return copies of FEATURED_CHARTS with live cover URLs cached for 12 hours."""
    now = time.monotonic()
    result = [dict(chart) for chart in FEATURED_CHARTS]
    to_fetch: list[dict[str, Any]] = []

    with _FEATURED_COVER_LOCK:
        for chart_copy in result:
            cached = _FEATURED_COVER_CACHE.get(chart_copy["id"])
            if cached and (now - cached[0]) < _FEATURED_COVER_TTL_SECONDS:
                chart_copy["poster_url"] = cached[1]
            else:
                to_fetch.append(chart_copy)

    if not to_fetch:
        return result

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as executor:
        futures = {
            executor.submit(
                _fetch_playlist_metadata,
                chart_copy["service"],
                chart_copy["url_or_id"],
                spotify_client,
                deezer_client,
            ): chart_copy
            for chart_copy in to_fetch
        }
        done, not_done = concurrent.futures.wait(futures.keys(), timeout=8)
        for fut in not_done:
            fut.cancel()
            logger.debug("Timed out fetching live cover for %s", futures[fut]["id"])

        updates: dict[str, str] = {}
        for fut in done:
            chart_copy = futures[fut]
            try:
                _, _, poster_url = fut.result()
            except Exception as exc:
                logger.debug("Could not fetch live cover for %s: %s", chart_copy["id"], exc)
                continue
            if isinstance(poster_url, str) and poster_url.startswith(("http://", "https://")):
                chart_copy["poster_url"] = poster_url
                updates[chart_copy["id"]] = poster_url

        if updates:
            fetched_at = time.monotonic()
            with _FEATURED_COVER_LOCK:
                for chart_id, poster_url in updates.items():
                    _FEATURED_COVER_CACHE[chart_id] = (fetched_at, poster_url)

    return result


@router.get("/featured", response_model=list[FeaturedChart], response_model_exclude_unset=True)
def list_featured_charts(
    current_user: dict[str, Any] = Depends(get_current_user),
    spotify_client: Optional[Union[SpotifyClient, SpotifyWebScraper]] = Depends(get_spotify_client),
    deezer_client: Optional[DeezerClient] = Depends(get_deezer_client),
) -> list[dict[str, Any]]:
    """Returns curated popular charts for 1-click subscription."""
    return _featured_with_live_covers(spotify_client, deezer_client)



def _require_visible_playlist(db: Database, playlist_id: str, current_user: dict[str, Any]) -> dict[str, Any]:
    """The playlist row when ``current_user`` is an admin, its creator or a target user; 404 otherwise."""
    not_found = HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Playlist not found")
    playlist = db.get_playlist(playlist_id)
    if not playlist:
        raise not_found
    perms = int(current_user.get("permissions") if current_user.get("permissions") is not None else 0)
    is_admin = bool(current_user.get("is_admin") or (perms & int(UserPermission.ADMIN)))
    if not is_admin:
        visible = {p["id"] for p in db.list_playlists(user_id=str(current_user["id"]))}
        if playlist_id not in visible:
            raise not_found
    return playlist


def _attach_library_track_ids(
    db: Database, items: list[PlaylistTrackItem], entries_by_item: dict[int, dict[str, Any]]
) -> None:
    """Fills ``library_track_id`` on matched rows with one database-only batch resolve (no network)."""
    if not entries_by_item:
        return
    order = sorted(entries_by_item)
    tracks = [
        Track(
            title=str(entries_by_item[i].get("title") or ""),
            artist=str(entries_by_item[i].get("artist") or ""),
            album=str(entries_by_item[i].get("album") or ""),
        )
        for i in order
    ]
    hits, _missing = resolve_playlist_library_hits(db, tracks)
    for pos, item_index in enumerate(order):
        hit = hits.get(pos)
        if hit is not None:
            items[item_index].library_track_id = hit.track_id


@router.get("/{playlist_id}/tracks", response_model=PlaylistTracksResponse, response_model_exclude_unset=True)
def get_playlist_tracks_status(
    playlist_id: str,
    current_user: dict[str, Any] = Depends(get_current_user_or_api_key),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Every track of a playlist with its sync status. Admins, the creator and target users only (404 otherwise)."""
    playlist = _require_visible_playlist(db, playlist_id, current_user)

    synced = playlist.get("last_synced_at") is not None
    missing_rows = annotate_monitor_state(db, db.get_missing_tracks(playlist_id=playlist_id))
    missing_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    for row in missing_rows:
        missing_by_key.setdefault(_track_key(row["artist"], row["title"]), row)

    aliases = {a["source_key"]: a for a in db.list_track_aliases() if a["status"] in ("pending", "approved")}

    items: list[PlaylistTrackItem] = []
    used: set[int] = set()
    matched_entries: dict[int, dict[str, Any]] = {}
    for entry in _snapshot_entries(playlist):
        title = str(entry.get("title") or "")
        artist = str(entry.get("artist") or "")
        alias = aliases.get(track_alias_key(artist, title))
        row = missing_by_key.get(_track_key(artist, title)) if synced else None
        if alias is not None and alias["kind"] == "ignore" and alias["status"] == "approved":
            state, missing_id = "ignored", None
            if row is not None:
                used.add(int(row["id"]))
        elif row is not None:
            used.add(int(row["id"]))
            state, missing_id = "missing", int(row["id"])
        else:
            state, missing_id = ("matched" if synced else "pending"), None
        monitor = row.get("monitor_state") if state == "missing" and row is not None else None
        item_kwargs: dict[str, Any] = {
            "position": len(items) + 1,
            "title": title,
            "artist": artist,
            "album": str(entry.get("album") or ""),
            "status": state,
            "missing_track_id": missing_id,
            "suggestion": _alias_suggestion(alias),
        }
        if monitor is not None:
            item_kwargs["monitor_state"] = monitor
        if state == "matched":
            matched_entries[len(items)] = entry
        items.append(PlaylistTrackItem(**item_kwargs))
    _attach_library_track_ids(db, items, matched_entries)
    for row in missing_rows:
        if int(row["id"]) in used:
            continue
        trailing_kwargs: dict[str, Any] = {
            "position": len(items) + 1,
            "title": str(row["title"] or ""),
            "artist": str(row["artist"] or ""),
            "album": str(row["album"] or ""),
            "status": "missing",
            "missing_track_id": int(row["id"]),
        }
        if row.get("monitor_state") is not None:
            trailing_kwargs["monitor_state"] = row["monitor_state"]
        items.append(PlaylistTrackItem(**trailing_kwargs))
    return {
        "tracks": items,
        "total": len(items),
        "missing": sum(1 for i in items if i.status == "missing"),
        "synced": synced,
    }


class TrackSuggestBody(BaseModel):
    source_title: _Stripped = Field(min_length=1, max_length=300)
    source_artist: _Stripped = Field(min_length=1, max_length=300)
    discovery_id: _Stripped = Field(min_length=1, max_length=200)
    target_title: _Stripped = Field(min_length=1, max_length=300)
    target_artist: _Stripped = Field(min_length=1, max_length=300)
    target_album: Optional[_Stripped] = Field(default=None, max_length=300)
    note: Optional[_Stripped] = Field(default=None, max_length=1000)

    @field_validator(
        "source_title", "source_artist", "discovery_id", "target_title", "target_artist", "target_album", "note"
    )
    @classmethod
    def _no_control_chars(cls, value: Optional[str]) -> Optional[str]:
        return _reject_control_chars(value) if value is not None else None


def _suggestion_details(playlist_name: str, body: TrackSuggestBody) -> str:
    text = f"Suggested match in playlist '{playlist_name}': {body.target_artist} \u2013 {body.target_title}"
    if body.target_album:
        text += f" ({body.target_album})"
    if body.note:
        text += f"\nNote: {body.note}"
    return text[:SUGGESTION_DETAILS_MAX]


@router.post(
    "/{playlist_id}/tracks/suggest",
    response_model=TrackAliasSuggestion,
    response_model_exclude_unset=True,
    status_code=status.HTTP_201_CREATED,
)
def suggest_track_match(
    playlist_id: str,
    body: TrackSuggestBody,
    current_user: dict[str, Any] = Depends(require_permission(UserPermission.REPORT_ISSUE)),
    db: Database = Depends(get_db),
) -> Any:
    """Suggests the catalog song a missing playlist track really is.

    Admins' suggestions apply at once; everyone else's become a pending alias plus a ``playlist_match`` issue for
    an admin to approve. 404 when the playlist is not visible or the track is not missing; 409 when an approved
    alias already exists (or the user already has an open issue for it).
    """
    playlist = _require_visible_playlist(db, playlist_id, current_user)
    key = track_alias_key(body.source_artist, body.source_title)
    if not any(track_alias_key(r["artist"], r["title"]) == key for r in db.get_missing_tracks(playlist_id=playlist_id)):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Track is not missing from this playlist")
    existing = next((a for a in db.list_track_aliases(status="approved") if a["source_key"] == key), None)
    if existing is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This track already has an approved match")

    user_id = str(current_user["id"])
    targets = {
        "target_title": body.target_title,
        "target_artist": body.target_artist,
        "target_album": body.target_album,
        "discovery_id": body.discovery_id,
        "playlist_id": playlist_id,
    }
    if _is_admin(current_user):
        alias = db.upsert_track_alias(
            body.source_title, body.source_artist, "alias", "approved",
            suggested_by=user_id, decided_by=user_id, **targets,
        )
        return {"alias_id": alias["id"], "status": "approved"}

    outcome = file_issue(
        db,
        current_user,
        {
            "media_title": body.source_title,
            "artist": body.source_artist,
            "issue_type": IssueType.PLAYLIST_MATCH.value,
            "problem_details": _suggestion_details(str(playlist.get("name") or playlist_id), body),
            "discovery_id": body.discovery_id,
            "item_type": "track",
        },
    )
    if isinstance(outcome, JSONResponse):
        return outcome
    alias = db.upsert_track_alias(
        body.source_title, body.source_artist, "alias", "pending",
        issue_id=outcome["id"], suggested_by=user_id, **targets,
    )
    return {"alias_id": alias["id"], "status": "pending", "issue_id": outcome["id"]}


@router.put("/{playlist_id}/targets", response_model=PlaylistTargetsResponse, response_model_exclude_unset=True)
def update_playlist_targets(
    playlist_id: str,
    req: PlaylistTargetsRequest,
    current_user: dict[str, Any] = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Updates the target user list for a playlist.

    Admins may set any targets. A non-admin may act only on a playlist they created (404
    otherwise, so existence is not revealed) and may only target themselves or nobody (403).
    """
    playlist = db.get_playlist(playlist_id)
    uid = str(current_user["id"])
    is_admin = bool(current_user.get("is_admin"))
    if not playlist or (not is_admin and str(playlist.get("creator_id")) != uid):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Playlist not found",
        )

    if is_admin:
        new_targets = req.user_ids
    else:
        if any(str(target) != uid for target in req.user_ids):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Forbidden: you may only target yourself",
            )
        new_targets = [uid] if req.user_ids else []

    db.set_playlist_targets(playlist_id, new_targets)
    return {
        "id": playlist_id,
        "targets": db.get_playlist_targets(playlist_id),
    }


@router.put("/{playlist_id}/servers", response_model=PlaylistServersResponse, response_model_exclude_unset=True)
def update_playlist_servers(
    playlist_id: str,
    req: PlaylistServersRequest,
    _admin: dict[str, Any] = Depends(require_admin),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Update the excluded media server IDs for a playlist (admin only)."""
    if not db.get_playlist(playlist_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Playlist not found",
        )
    known_ids = {str(row["id"]) for row in db.list_media_server_rows()}
    unknown = [sid for sid in req.excluded_server_ids if sid not in known_ids]
    if unknown:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Unknown media server id(s): {', '.join(unknown)}",
        )
    db.set_playlist_server_excludes(playlist_id, req.excluded_server_ids)
    return {
        "id": playlist_id,
        "excluded_servers": sorted(db.get_playlist_server_excludes(playlist_id)),
    }


@router.put("/{playlist_id}/enabled", response_model=PlaylistEnabledResponse, response_model_exclude_unset=True)
def set_playlist_enabled(
    playlist_id: str,
    req: PlaylistEnabledRequest,
    current_user: dict[str, Any] = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Toggles playlist auto-sync state between Active (enabled) and Paused (disabled)."""
    playlist = db.get_playlist(playlist_id)
    is_admin = bool(current_user.get("is_admin"))
    is_creator = bool(playlist) and str(playlist.get("creator_id")) == str(current_user["id"])
    if not playlist or not (is_admin or is_creator):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Playlist not found",
        )
    _reject_listening_mode(playlist, req.monitor_mode)
    _require_mode_allowed(current_user, req.monitor_mode)

    if req.enabled is not None:
        db.set_playlist_enabled(playlist_id, req.enabled)
    if req.monitor_mode is not None:
        db.set_playlist_monitor_mode(playlist_id, req.monitor_mode)
    updated = db.get_playlist(playlist_id)
    return {
        "id": playlist_id,
        "enabled": bool(updated.get("enabled", True)) if updated else bool(req.enabled),
        "monitor_mode": str(updated.get("monitor_mode") or "track") if updated else req.monitor_mode,
    }


@router.put("/{playlist_id}/monitor-mode", response_model=PlaylistMonitorModeResponse, response_model_exclude_unset=True)
def set_playlist_monitor_mode(
    playlist_id: str,
    req: PlaylistMonitorModeRequest,
    current_user: dict[str, Any] = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Sets what a sync does with the playlist's missing tracks (track, album, artist or none)."""
    playlist = db.get_playlist(playlist_id)
    is_admin = bool(current_user.get("is_admin"))
    is_creator = bool(playlist) and str(playlist.get("creator_id")) == str(current_user["id"])
    if not playlist or not (is_admin or is_creator):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Playlist not found")
    _reject_listening_mode(playlist, req.monitor_mode)
    _require_mode_allowed(current_user, req.monitor_mode)
    db.set_playlist_monitor_mode(playlist_id, req.monitor_mode)
    return {"id": playlist_id, "monitor_mode": req.monitor_mode}


@router.delete("/{playlist_id}", response_model=PlaylistDeletedResponse, response_model_exclude_unset=True)
def delete_playlist(
    playlist_id: str,
    current_user: dict[str, Any] = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Deletes a playlist (admin, or the creator; others get 404)."""
    playlist = db.get_playlist(playlist_id)
    is_admin = bool(current_user.get("is_admin"))
    is_creator = bool(playlist) and str(playlist.get("creator_id")) == str(current_user["id"])
    if not playlist or not (is_admin or is_creator):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Playlist not found",
        )

    db.delete_playlist(playlist_id)
    return {"status": "deleted", "id": playlist_id}


def _push_stored_to_first_server(
    db: Database,
    config: Config,
    first_rec: Optional[ServerRecord],
    first_server: Any,
    model_playlist: Playlist,
    target_usernames: list[str],
) -> tuple[int, int]:
    """Push a just-stored playlist to its primary/first server and record overall playlist state."""
    playlist_id = model_playlist.id
    server_name = first_rec.name if first_rec is not None else "Plex"
    try:
        options = PlaylistSyncOptions.from_config(config, db=db)
        results = _dispatch_server_push(
            db, config, first_rec, first_server, model_playlist, target_usernames, options
        )
        server_status, matched_count, missing, error_msg = _server_push_outcome(
            results, len(model_playlist.tracks)
        )
        if server_status == "skipped":
            _, native_missing = match_playlist_tracks_native(db, model_playlist.tracks)
            db.record_sync_result(playlist_id, status="skipped", missing_tracks=native_missing)
            if first_rec is not None:
                db.record_playlist_server_state(
                    playlist_id,
                    first_rec.id,
                    "skipped",
                    matched=0,
                    missing=0,
                    error=error_msg,
                )
            _apply_missing_in_background(db, config, playlist_id)
            return 0, 0
        success = server_status == "success"
        missing_count = len(missing)
        db.record_sync_result(
            playlist_id,
            status="success" if (success and not missing) else ("partial" if success else "error"),
            missing_tracks=missing,
        )
        if first_rec is not None:
            db.record_playlist_server_state(
                playlist_id,
                first_rec.id,
                server_status,
                matched=matched_count,
                missing=missing_count,
                error=error_msg,
            )
    except Exception as e:
        logger.error("Error during direct import sync to %s: %s", server_name, describe_error(e))
        logger.debug("Direct import sync traceback", exc_info=True)
        db.record_sync_result(playlist_id, status="error")
        if first_rec is not None:
            db.record_playlist_server_state(
                playlist_id,
                first_rec.id,
                "failed",
                error=describe_error(e),
            )
        return 0, 0
    _apply_missing_in_background(db, config, playlist_id)
    return matched_count, missing_count


def _sync_stored_playlist(
    db: Database,
    config: Config,
    plex_client: Optional[Any],
    playlist_id: str,
    name: str,
    description: str,
    poster_url: str,
    model_tracks: list[Track],
    targets: list[str],
) -> tuple[int, int]:
    """Pushes a just-stored playlist to the media servers (or matches it natively) and records its missing tracks.

    Returns ``(matched, missing)`` from the primary server. Failures are logged and recorded on the playlist, never raised.
    """
    matched_count = 0
    missing_count = 0
    fallback_server = as_media_server(plex_client)
    servers = _playlist_servers(db, {"id": playlist_id, "name": name}, fallback_server)
    if servers and model_tracks:
        target_usernames = []
        for uid in targets:
            user_row = db.get_user(uid)
            if user_row:
                target_usernames.append(user_row["username"])

        if target_usernames:
            model_playlist = Playlist(
                id=playlist_id,
                name=name,
                tracks=model_tracks,
                description=description,
                poster=poster_url,
            )
            first_rec, first_server = servers[0]
            matched_count, missing_count = _push_stored_to_first_server(
                db, config, first_rec, first_server, model_playlist, target_usernames
            )
            for rec, adapter in servers[1:]:
                if rec is not None:
                    _push_to_extra_server(db, config, rec, adapter, model_playlist, target_usernames)
    elif model_tracks and not servers:
        # No media server: nothing to push, but the playlist is still matched against the native library so its
        # missing tracks feed monitoring / wanted.
        try:
            matched, missing = match_playlist_tracks_native(db, model_tracks)
            matched_count = len(matched)
            missing_count = len(missing)
            db.record_sync_result(
                playlist_id,
                status="success" if not missing else "partial",
                missing_tracks=missing,
            )
        except Exception as e:  # the playlist is already stored; the root cause is logged
            logger.error("Native library match failed for imported playlist: %s", safe_exc(e))
            logger.debug("Native match traceback", exc_info=True)
            db.record_sync_result(playlist_id, status="error")
        else:
            _apply_missing_in_background(db, config, playlist_id)
    return matched_count, missing_count


@router.post("/import", response_model=PlaylistImportResponse, response_model_exclude_unset=True, status_code=status.HTTP_201_CREATED)
def import_playlist_tracks(
    req: PlaylistDirectImportRequest,
    current_user: dict[str, Any] = Depends(get_current_user),
    db: Database = Depends(get_db),
    config: Config = Depends(get_config),
    plex_client: Optional[Any] = Depends(get_media_client),
) -> dict[str, Any]:
    """Imports playlist and tracks directly from browser helpers, clipboard, or bookmarklet."""
    clean_name = sanitize_text(req.name)
    clean_desc = sanitize_text(req.description or "")
    poster_url = req.poster_url.strip() if req.poster_url else ""
    if poster_url and not is_safe_image_url(poster_url):
        logger.warning("Rejected unsafe or SSRF-prone poster URL: %s", poster_url)
        poster_url = ""

    # Generate stable unique ID based on creator and name hash
    hash_seed = f"{current_user['id']}_{clean_name}_{len(req.tracks)}"
    import_id = f"imp_{hashlib.sha256(hash_seed.encode()).hexdigest()[:12]}"

    tracks_data = [
        {"title": t.title, "artist": t.artist or "", "album": t.album or ""}
        for t in req.tracks
        if t.title.strip()
    ]
    tracks_json_str = json.dumps(tracks_data)

    existing = _guard_existing_playlist(db, import_id, current_user)

    db.upsert_playlist(
        playlist_id=import_id,
        name=clean_name,
        service=req.service.lower() if req.service else "spotify",
        description=clean_desc,
        poster_url=poster_url,
        creator_id=str(current_user["id"]),
        tracks_json=tracks_json_str,
    )
    if existing is None:
        _force_list_only_if_not_allowed(db, import_id, current_user)

    # Admins can target anyone; regular users only add themselves (never wiping others' targets)
    if current_user.get("is_admin") and req.targets is not None:
        targets = req.targets
    else:
        targets = _resolve_targets(db, import_id, existing, current_user, None)

    db.set_playlist_targets(import_id, targets)

    # Convert to Track models
    model_tracks = [
        Track(
            title=sanitize_text(t.title),
            artist=sanitize_text(t.artist or ""),
            album=sanitize_text(t.album or ""),
        )
        for t in req.tracks
        if t.title.strip()
    ]

    matched_count, missing_count = _sync_stored_playlist(
        db, config, plex_client, import_id, clean_name, clean_desc, poster_url, model_tracks, targets
    )

    return {
        "id": import_id,
        "name": clean_name,
        "service": req.service,
        "track_count": len(model_tracks),
        "matched_count": matched_count,
        "missing_count": missing_count,
        "targets": targets,
        "status": "imported",
    }


@router.post("/import/m3u", response_model=PlaylistImportResponse, response_model_exclude_unset=True, status_code=status.HTTP_201_CREATED)
def import_m3u_playlist(
    req: M3UImportRequest,
    current_user: dict[str, Any] = Depends(get_current_user),
    db: Database = Depends(get_db),
    config: Config = Depends(get_config),
    plex_client: Optional[Any] = Depends(get_media_client),
) -> dict[str, Any]:
    """Imports a playlist from raw M3U / M3U8 file contents."""
    parsed_tracks = parse_m3u(req.content)
    if not parsed_tracks:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Could not extract any valid tracks from the provided M3U content.",
        )

    import_items = []
    for t in parsed_tracks:
        title, artist = t["title"], t.get("artist", "")
        alt = t.get("alt")
        # An ambiguous 'A - B' display name (iTunes writes 'Title - Artist'): when only the swapped reading names
        # an artist the library knows, use that one.
        if alt and not db.get_library_artist_by_name(artist) and db.get_library_artist_by_name(alt["artist"]):
            title, artist = alt["title"], alt["artist"]
        import_items.append(TrackImportItem(title=title, artist=artist, album=t.get("album", "")))

    import_req = PlaylistDirectImportRequest(
        name=req.name or "Imported M3U Playlist",
        service="m3u",
        description=req.description or "Imported from M3U playlist file",
        tracks=import_items,
        targets=req.targets,
    )

    return import_playlist_tracks(
        req=import_req,
        current_user=current_user,
        db=db,
        config=config,
        plex_client=plex_client,
    )

