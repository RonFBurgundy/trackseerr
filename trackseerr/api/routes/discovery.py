"""Discovery REST API endpoints for trending charts, new releases, and unified multi-source search."""

import concurrent.futures
from dataclasses import dataclass, field
from datetime import datetime, timezone
import logging
import os
import sqlite3
from typing import Any, Optional

import httpx
import requests
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status

from trackseerr.api.dependencies import (
    actor_id,
    get_config,
    get_db,
    get_discovery_client,
    get_lidarr_client,
    get_media_client,
    has_permission,
    require_user,
)
from trackseerr import artist_profile, discover_layout, lidarr_library
from trackseerr.api.schemas.discovery import (
    ArtistProfileResponse,
    DiscoveryAlbumDetail,
    DiscoveryArtistDetail,
    DiscoverLayout,
    DiscoverLayoutUpdate,
    DiscoveryListResponse,
    DiscoverySearchResponse,
    DiscoveryTrackDetail,
    ForMeFeed,
    ForMeRowPage,
)
from trackseerr.api.routes.account import account_user_or_acting_key
from trackseerr.artist_links import extract_mbid, normalize_artist_name
from trackseerr.clients.lidarr import LidarrApiError, LidarrClient, LidarrNotFound
from trackseerr.api.routes.library._shared import _versioned_art_url
from trackseerr.library_manager import MODE_LIDARR, build_lidarr_client, get_library_mode
from trackseerr.clients.core_client import CoreClient
from trackseerr.clients.discovery import DiscoveryClient, DiscoveryUpstreamError
from trackseerr.clients.mbid_enricher import interactive_mb
from trackseerr.clients.plex import PlexClient
from trackseerr.media_servers import as_media_server
from trackseerr.config import Config
from trackseerr.library_availability import get_item_availability
from trackseerr.models import UserPermission
from trackseerr.storage import Database
from trackseerr.storage_common import clean_library_name, ts_to_us

logger = logging.getLogger(__name__)

router = APIRouter()


_CORE_ANNOTATE_BATCH_SIZE = 200


def _whole_seconds(value: Any) -> Optional[int]:
    """Rounds a library duration (may be fractional) to whole seconds; None if unusable."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value or value in (float("inf"), float("-inf")):
        return None
    return int(round(value))


def _gateway_core_client(config: Optional[Config]) -> Optional[CoreClient]:
    """Returns a CoreClient when running as a gateway with a configured core, else None."""
    if config is None:
        return None
    role = (config.role or os.getenv("ROLE", "all-in-one")).lower().strip()
    if role == "gateway" and config.trackseerr_core_url:
        return CoreClient(core_url=config.trackseerr_core_url, secret=config.internal_core_secret)
    return None


def _copy_core_annotations(
    items: list[dict[str, Any]],
    annotations: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    if len(annotations) != len(items):
        raise ValueError(f"Expected {len(items)} annotated items from Core, got {len(annotations)}")
    annotated: list[dict[str, Any]] = []
    for item, entry in zip(items, annotations, strict=True):
        it = dict(item)
        it["status"] = entry.get("status") or "none"
        if entry.get("request_id") is not None:
            it["request_id"] = entry["request_id"]
        else:
            it.pop("request_id", None)
        if entry.get("request_status") is not None:
            it["request_status"] = entry["request_status"]
        else:
            it.pop("request_status", None)
        if entry.get("quality") is not None:
            it["quality"] = entry["quality"]
        else:
            it.pop("quality", None)
        annotated.append(it)
    return annotated


def _annotate_via_core(
    client: CoreClient,
    items: list[dict[str, Any]],
    user: Optional[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Annotates discovery items in batch via Core (signed as ``user``); failures fall back to ``none``."""
    if not items:
        return []
    try:
        if len(items) <= _CORE_ANNOTATE_BATCH_SIZE:
            results = client.annotate_items(items, user_info=user)
        else:
            results = []
            for start in range(0, len(items), _CORE_ANNOTATE_BATCH_SIZE):
                results.extend(
                    client.annotate_items(
                        items[start : start + _CORE_ANNOTATE_BATCH_SIZE],
                        user_info=user,
                    )
                )
        return _copy_core_annotations(items, results)
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("Core batch item annotation failed: %s", exc)
        fallback: list[dict[str, Any]] = []
        for item in items:
            it = dict(item)
            it["status"] = "none"
            it.pop("request_id", None)
            it.pop("request_status", None)
            it.pop("quality", None)
            fallback.append(it)
        return fallback


def _is_admin(user: Optional[dict[str, Any]]) -> bool:
    """True only for a direct admin session; forwarded (gateway-signed) calls and missing users are never admin."""
    return bool(user and user.get("is_admin") and not user.get("forwarded"))


def _can_manage_requests(user: Optional[dict[str, Any]]) -> bool:
    """True for direct admins and non-forwarded request managers (never forwarded gateway principals)."""
    if not user or user.get("forwarded"):
        return False
    return _is_admin(user) or has_permission(user, UserPermission.MANAGE_REQUESTS)


def _user_scope(user: Optional[dict[str, Any]]) -> tuple[Optional[str], bool]:
    """Returns the canonical (user_id, can_manage) pair for request-visibility scoping."""
    user_id = str(user["id"]) if user and user.get("id") is not None else None
    return user_id, _can_manage_requests(user)


def _library_artist_ids_by_name(
    db: Database, config: Optional[Config], library_mode: str, clean_names: set[str]
) -> dict[str, str]:
    """``{clean_name: library_artist_id}`` for the given normalised names, in one batched lookup (no per-item queries)."""
    names = sorted(n for n in clean_names if n)
    if not names:
        return {}
    found: dict[str, str] = {}
    if library_mode == MODE_LIDARR:
        client = build_lidarr_client(db, config)
        if client is None:
            return {}
        try:
            for row in lidarr_library.snapshot("artists", client):
                clean = row.record.get("clean_name") or normalize_artist_name(row.record.get("name"))
                if clean in clean_names:
                    found.setdefault(clean, str(row.id))
        except (LidarrApiError, LidarrNotFound, httpx.HTTPError) as exc:
            logger.warning("Lidarr artist list unavailable for library hints: %s", exc)
        return found
    try:
        with db._lock:
            for start in range(0, len(names), 500):
                chunk = names[start : start + 500]
                marks = ",".join("?" for _ in chunk)
                rows = db.conn.execute(
                    f"SELECT clean_name, id FROM library_artists WHERE clean_name IN ({marks}) ORDER BY name COLLATE NOCASE, id",
                    chunk,
                ).fetchall()
                for clean, art_id in rows:
                    found.setdefault(clean, str(art_id))
    except sqlite3.Error as exc:
        logger.warning("Could not look up library artists for discovery hints: %s", exc)
    return found


_ACTIVE_REQUEST_STATUSES = frozenset({"processing", "approved", "pending"})
_GLOBAL_REQUEST_STATUSES = frozenset({"processing", "approved", "available", "completed"})
_OWNED_STATUSES = frozenset({"in_library", "available", "cutoff_unmet"})
_ALBUM_INHERITED_STATUSES = frozenset({"requested", "processing", "monitored"})
_TRACK_INHERITABLE_STATUSES = frozenset({None, "none", "rejected"})

_RequestRank = tuple[bool, int, int]
_RankedRequest = tuple[_RequestRank, dict[str, Any]]


@dataclass
class _LidarrAvailabilityIndex:
    artists_by_name: dict[str, dict[str, Any]] = field(default_factory=dict)
    artists_by_mbid: dict[str, dict[str, Any]] = field(default_factory=dict)
    albums_by_key: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)
    albums_by_mbid: dict[str, dict[str, Any]] = field(default_factory=dict)


@dataclass
class AnnotationContext:
    """Per-request cache of request lookups, library mode, and Lidarr index for annotate_item_statuses."""

    library_mode: str
    req_by_foreign_id: dict[tuple[str, str], _RankedRequest]
    req_by_artist_title: dict[tuple[str, str, str], _RankedRequest]
    user_id: Optional[str] = None
    can_manage: bool = False
    lidarr_index: Optional[_LidarrAvailabilityIndex] = None
    lidarr_artists_loaded: bool = False
    lidarr_albums_loaded: bool = False
    lidarr_failed: bool = False
    core_client: Optional[CoreClient] = None


def _item_type(item: dict[str, Any]) -> str:
    """Returns canonical lowercase discovery item type ('track', 'album', or 'artist')."""
    return str(item.get("item_type") or item.get("type") or "track").strip().lower()


def _item_artist_name(item: dict[str, Any]) -> str:
    """Returns the artist name associated with a discovery item (falling back to title for artists)."""
    artist = item.get("artist")
    if artist:
        return str(artist)
    if _item_type(item) == "artist" and item.get("title"):
        return str(item["title"])
    return ""


def _has_no_files(avail: dict[str, Any], *, item_type: str = "") -> bool:
    """Returns True when an in-library availability entry is a catalog row without files."""
    if avail.get("status") in ("missing", "none"):
        return True
    if item_type == "artist":
        return False
    return "file_count" in avail and avail["file_count"] == 0


def _is_deleted_media_request(req: dict[str, Any]) -> bool:
    """True when a fulfilled request's library files were deleted and it no longer blocks re-requesting."""
    return str(req.get("status_reason") or "").strip().lower() == "files_deleted"


def _request_status_for_item(matched_req: dict[str, Any]) -> str:
    """Maps a music_requests record status to its discovery annotation status."""
    if _is_deleted_media_request(matched_req):
        return "none"
    req_status = matched_req.get("status")
    if req_status in ("available", "completed"):
        return "available"
    if req_status in ("processing", "approved"):
        return "processing"
    if req_status == "rejected":
        return "rejected"
    return "requested"


def _request_visible_to_user(
    req: dict[str, Any],
    user_id: Optional[str],
    *,
    can_manage: bool = False,
) -> bool:
    """Processing/approved/available requests apply globally; pending and deleted-media requests are visible to managers and owners; rejected stays owner-only."""
    if _is_deleted_media_request(req):
        return can_manage or (user_id is not None and str(req.get("user_id") or "") == user_id)
    req_status = str(req.get("status") or "").strip().lower()
    if req_status in _GLOBAL_REQUEST_STATUSES:
        return True
    if can_manage and req_status == "pending":
        return True
    return user_id is not None and str(req.get("user_id") or "") == user_id


def _request_rank(req: dict[str, Any], order_index: int) -> _RequestRank:
    """Ranks requests so active statuses beat terminal ones and ties pick the newest row."""
    req_status = str(req.get("status") or "").strip().lower()
    return (req_status in _ACTIVE_REQUEST_STATUSES, ts_to_us(req.get("created_at")), -order_index)


def _request_match_key(
    item_type: str,
    artist: Optional[str],
    title: Optional[str],
) -> Optional[tuple[str, str, str]]:
    """Builds a normalized (item_type, artist, title) key for request matching."""
    norm_title = (
        artist_profile.normalize_album_title(title)
        if item_type == "album"
        else clean_library_name((title or "").replace("&", " and "))
    )
    if not norm_title:
        return None
    return (item_type, clean_library_name((artist or "").replace("&", " and ")), norm_title)


def _store_best_request(
    table: dict[Any, _RankedRequest],
    key: Any,
    rank: _RequestRank,
    req: dict[str, Any],
) -> None:
    existing = table.get(key)
    if existing is None or rank > existing[0]:
        table[key] = (rank, req)


def _build_request_lookups(
    db: Database,
    user: Optional[dict[str, Any]],
) -> tuple[dict[tuple[str, str], _RankedRequest], dict[tuple[str, str, str], _RankedRequest]]:
    """Loads visible requests indexed by (type, foreign_id) and normalized (type, artist, title)."""
    req_by_foreign_id: dict[tuple[str, str], _RankedRequest] = {}
    req_by_artist_title: dict[tuple[str, str, str], _RankedRequest] = {}
    user_id, can_manage = _user_scope(user)
    try:
        all_requests = db.list_requests()
    except Exception as e:
        logger.warning("Error loading requests for status annotation: %s", e)
        return req_by_foreign_id, req_by_artist_title

    for idx, req in enumerate(all_requests):
        if not _request_visible_to_user(req, user_id, can_manage=can_manage):
            continue
        req_type = _item_type(req)
        rank = _request_rank(req, idx)
        fid = req.get("foreign_id")
        if fid:
            _store_best_request(req_by_foreign_id, (req_type, str(fid)), rank, req)
        key = _request_match_key(req_type, _item_artist_name(req), req.get("title"))
        if key is not None:
            _store_best_request(req_by_artist_title, key, rank, req)

    return req_by_foreign_id, req_by_artist_title


def _match_request(
    item: dict[str, Any],
    req_by_foreign_id: dict[tuple[str, str], _RankedRequest],
    req_by_artist_title: dict[tuple[str, str, str], _RankedRequest],
) -> Optional[dict[str, Any]]:
    """Returns the highest-priority matching request for a discovery item."""
    item_type = _item_type(item)
    foreign_id = item.get("id") or None
    by_fid = req_by_foreign_id.get((item_type, str(foreign_id))) if foreign_id else None
    key = _request_match_key(item_type, _item_artist_name(item), item.get("title"))
    by_key = req_by_artist_title.get(key) if key is not None else None
    if by_fid is None:
        return by_key[1] if by_key else None
    if by_key is None:
        return by_fid[1]
    return by_fid[1] if by_fid[0] >= by_key[0] else by_key[1]


def _lidarr_album_rank(record: dict[str, Any]) -> tuple[bool, bool, int, bool]:
    tc = int(record.get("track_count") or record.get("total_tracks") or 0)
    fc = int(record.get("track_file_count") or 0)
    return (fc > 0, fc > 0 and (tc <= 0 or fc >= tc), fc, bool(record.get("monitored", False)))


def _index_lidarr_artists(index: _LidarrAvailabilityIndex, client: LidarrClient) -> None:
    for row in lidarr_library.snapshot("artists", client):
        rec = row.record
        clean = rec.get("clean_name") or normalize_artist_name(rec.get("name"))
        if clean:
            index.artists_by_name.setdefault(clean, rec)
        mbid = extract_mbid(rec.get("mbid"))
        if mbid:
            index.artists_by_mbid.setdefault(mbid, rec)


def _index_lidarr_albums(index: _LidarrAvailabilityIndex, client: LidarrClient) -> None:
    for row in lidarr_library.snapshot("albums", client):
        rec = row.record
        rec_rank = _lidarr_album_rank(rec)
        mbid = extract_mbid(rec.get("mbid"))
        if mbid:
            prev = index.albums_by_mbid.get(mbid)
            if prev is None or rec_rank > _lidarr_album_rank(prev):
                index.albums_by_mbid[mbid] = rec
        norm_title = artist_profile.normalize_album_title(rec.get("title"))
        norm_artist = clean_library_name(rec.get("artist_name") or "")
        if norm_title:
            key = (norm_artist, norm_title)
            prev = index.albums_by_key.get(key)
            if prev is None or rec_rank > _lidarr_album_rank(prev):
                index.albums_by_key[key] = rec


def build_annotation_context(
    db: Database,
    config: Optional[Config] = None,
    user: Optional[dict[str, Any]] = None,
) -> AnnotationContext:
    """Builds a reusable annotation context (library mode + request lookups) once per HTTP request."""
    user_id, can_manage = _user_scope(user)
    core_client = _gateway_core_client(config)
    if core_client is not None:
        return AnnotationContext(
            library_mode="native",
            req_by_foreign_id={},
            req_by_artist_title={},
            user_id=user_id,
            can_manage=can_manage,
            core_client=core_client,
        )
    try:
        media_settings = db.get_media_management_settings()
        library_mode = media_settings.get("library_mode", "native")
    except Exception as e:
        logger.warning("Error loading media management settings for status annotation: %s", e)
        library_mode = "native"
    req_by_foreign_id, req_by_artist_title = _build_request_lookups(db, user)
    lidarr_index = _LidarrAvailabilityIndex() if library_mode == MODE_LIDARR else None
    return AnnotationContext(
        library_mode=library_mode,
        req_by_foreign_id=req_by_foreign_id,
        req_by_artist_title=req_by_artist_title,
        user_id=user_id,
        can_manage=can_manage,
        lidarr_index=lidarr_index,
    )


def _ensure_lidarr_index(
    ctx: AnnotationContext,
    db: Database,
    config: Optional[Config],
    items: list[dict[str, Any]],
) -> Optional[_LidarrAvailabilityIndex]:
    """Lazily loads cached Lidarr artist/album snapshots into ``ctx`` at most once per kind."""
    if ctx.library_mode != MODE_LIDARR:
        return None
    if ctx.lidarr_index is None:
        ctx.lidarr_index = _LidarrAvailabilityIndex()
    if ctx.lidarr_failed:
        return ctx.lidarr_index
    need_artists = not ctx.lidarr_artists_loaded and any(_item_type(it) == "artist" for it in items)
    need_albums = not ctx.lidarr_albums_loaded and any(_item_type(it) == "album" for it in items)
    if not (need_artists or need_albums):
        return ctx.lidarr_index
    client = build_lidarr_client(db, config)
    if client is None:
        ctx.lidarr_artists_loaded = ctx.lidarr_artists_loaded or need_artists
        ctx.lidarr_albums_loaded = ctx.lidarr_albums_loaded or need_albums
        return ctx.lidarr_index
    try:
        if need_artists:
            _index_lidarr_artists(ctx.lidarr_index, client)
            ctx.lidarr_artists_loaded = True
        if need_albums:
            _index_lidarr_albums(ctx.lidarr_index, client)
            ctx.lidarr_albums_loaded = True
    except (LidarrApiError, LidarrNotFound, requests.RequestException, httpx.HTTPError) as exc:
        logger.warning("Lidarr snapshot unavailable for discovery status annotation: %s", exc)
        ctx.lidarr_failed = True
    return ctx.lidarr_index


def _lidarr_availability(item: dict[str, Any], lidarr_index: _LidarrAvailabilityIndex) -> dict[str, Any]:
    """Resolves availability for an artist or album against cached Lidarr snapshots."""
    item_type = _item_type(item)
    mbid = extract_mbid(item.get("id"))
    if item_type == "artist":
        art = (mbid and lidarr_index.artists_by_mbid.get(mbid)) or lidarr_index.artists_by_name.get(
            normalize_artist_name(_item_artist_name(item))
        )
        return {"in_library": True, "status": "in_library"} if art else {"in_library": False}
    if item_type == "album":
        norm_title = artist_profile.normalize_album_title(item.get("title"))
        norm_artist = clean_library_name(item.get("artist") or "")
        alb = (mbid and lidarr_index.albums_by_mbid.get(mbid)) or (
            lidarr_index.albums_by_key.get((norm_artist, norm_title)) if norm_title else None
        )
        if alb:
            track_count = int(alb.get("track_count") or alb.get("total_tracks") or 0)
            file_count = int(alb.get("track_file_count") or 0)
            if file_count > 0 and (track_count <= 0 or file_count >= track_count):
                status_str = "in_library"
            elif 0 < file_count < track_count:
                status_str = "partial"
            else:
                status_str = "missing"
            return {
                "in_library": True,
                "monitored": bool(alb.get("monitored", False)),
                "status": status_str,
                "quality": None,
                "file_count": file_count,
                "track_count": track_count,
            }
    return {"in_library": False}


def _native_availability(item: dict[str, Any], db: Database) -> dict[str, Any]:
    """Resolves availability for a discovery item against the native library tables."""
    item_type = _item_type(item)
    foreign_id = item.get("id") or None
    if item_type == "artist":
        lib_art = db.get_library_artist_by_foreign_id(foreign_id) if foreign_id else None
        if not lib_art:
            artist_name = _item_artist_name(item)
            if artist_name:
                lib_art = db.get_library_artist_by_name(artist_name)
        return {"in_library": True, "status": "in_library"} if lib_art else {"in_library": False}

    is_album = item_type == "album"
    return get_item_availability(
        db,
        artist_name=item.get("artist"),
        album_title=item.get("title") if is_album else None,
        track_title=item.get("title") if not is_album else None,
        foreign_id=foreign_id,
    )


def _set_request_fields(it: dict[str, Any], matched_req: dict[str, Any]) -> None:
    """Stamps the matched request's id and its own stored status string onto a discovery item."""
    it["request_id"] = matched_req.get("id")
    if _is_deleted_media_request(matched_req):
        it["request_status"] = "deleted"
        return
    status = matched_req.get("status")
    it["request_status"] = str(status) if status is not None else None


def _apply_item_status(
    it: dict[str, Any],
    avail: Optional[dict[str, Any]],
    matched_req: Optional[dict[str, Any]],
) -> None:
    """Applies canonical library/request/monitored status fields to a single discovery item dict."""
    if avail and avail.get("in_library"):
        if avail.get("collecting") and avail.get("status") not in ("available", "in_library"):
            it["status"] = "collecting"
            it["quality"] = avail.get("quality")
            if matched_req:
                _set_request_fields(it, matched_req)
            return
        if not _has_no_files(avail, item_type=_item_type(it)):
            it["status"] = avail["status"]
            it["quality"] = avail.get("quality")
            if matched_req:
                _set_request_fields(it, matched_req)
            return
        if matched_req and not _is_deleted_media_request(matched_req):
            it["status"] = _request_status_for_item(matched_req)
            _set_request_fields(it, matched_req)
        elif avail.get("monitored"):
            it["status"] = "monitored"
            if matched_req:
                _set_request_fields(it, matched_req)
        else:
            it["status"] = "none"
            if matched_req:
                _set_request_fields(it, matched_req)
        return

    if matched_req:
        it["status"] = _request_status_for_item(matched_req)
        _set_request_fields(it, matched_req)
    else:
        it["status"] = "none"


def _attach_admin_library_hints(
    annotated: list[dict[str, Any]],
    db: Database,
    config: Optional[Config],
    library_mode: str,
) -> None:
    """Attaches admin-only library_artist_id routing hints via a single batched lookup."""
    clean_names = {
        normalize_artist_name(_item_artist_name(it))
        for it in annotated
        if _item_artist_name(it)
    }
    hints = _library_artist_ids_by_name(db, config, library_mode, clean_names)
    if not hints:
        return
    for it in annotated:
        artist_name = _item_artist_name(it)
        lib_id = hints.get(normalize_artist_name(artist_name)) if artist_name else None
        if lib_id:
            it["library_artist_id"] = lib_id


def _apply_plex_fallback(
    annotated: list[dict[str, Any]],
    plex_client: Optional[PlexClient],
) -> None:
    """Checks Plex for small unannotated lists (<= 5 items) when status is still none."""
    server = as_media_server(plex_client)
    if server is None or len(annotated) > 5:
        return
    plex_lookups: list[tuple[int, str, str]] = []
    for idx, it in enumerate(annotated):
        if it.get("status") in (None, "none") and not it.get("request_id"):
            art = (it.get("artist") or "").lower().strip()
            tit = (it.get("title") or "").lower().strip()
            if tit:
                plex_lookups.append((idx, art, tit))
    if not plex_lookups:
        return

    def _check_plex(entry: tuple[int, str, str]) -> tuple[int, bool]:
        i, a, t = entry
        try:
            plex_matches = server.search_tracks(t, limit=5)
            for pm in plex_matches:
                pm_artist = (pm.get("artist") or "").lower().strip()
                pm_title = (pm.get("title") or "").lower().strip()
                if (pm_artist and (a in pm_artist or pm_artist in a)) and (pm_title == t):
                    return i, True
        except Exception as exc:
            logger.debug("Plex library check error for '%s': %s", t, exc)
        return i, False

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(5, len(plex_lookups))) as executor:
        futures = [executor.submit(_check_plex, entry) for entry in plex_lookups]
        for fut in concurrent.futures.as_completed(futures):
            try:
                idx_found, is_match = fut.result(timeout=2.0)
                if is_match:
                    annotated[idx_found]["status"] = "in_library"
            except Exception as exc:
                logger.debug("Plex check future error: %s", exc)


def annotate_item_statuses(
    items: list[dict[str, Any]],
    db: Database,
    plex_client: Optional[PlexClient] = None,
    config: Optional[Config] = None,
    user: Optional[dict[str, Any]] = None,
    *,
    context: Optional[AnnotationContext] = None,
) -> list[dict[str, Any]]:
    """Cross-references discovery items with music_requests and native/Lidarr library or Plex.

    On a gateway the local database holds neither the library nor requests, so Core
    annotates the batch through ``CoreClient.annotate_items`` (as ``user``).
    """
    if not items:
        return []

    ctx = context if context is not None else build_annotation_context(db, config, user)
    if ctx.core_client is not None:
        annotated = _annotate_via_core(ctx.core_client, items, user)
        _apply_plex_fallback(annotated, plex_client)
        return annotated

    user_scope = _user_scope(user)
    if (ctx.user_id, ctx.can_manage) != user_scope:
        ctx.req_by_foreign_id, ctx.req_by_artist_title = _build_request_lookups(db, user)
        ctx.user_id, ctx.can_manage = user_scope

    lidarr_index = _ensure_lidarr_index(ctx, db, config, items)

    annotated: list[dict[str, Any]] = []
    for item in items:
        it = dict(item)
        matched_req = _match_request(it, ctx.req_by_foreign_id, ctx.req_by_artist_title)
        avail: Optional[dict[str, Any]] = None
        if ctx.library_mode == "native":
            avail = _native_availability(it, db)
        elif lidarr_index is not None:
            avail = _lidarr_availability(it, lidarr_index)
        _apply_item_status(it, avail, matched_req)
        if it.get("status") == "collecting" and not _is_admin(user):
            it["status"] = "monitored"  # "getting it myself" is an admin detail; users just see it is wanted
        if avail and avail.get("album_id") and _is_admin(user):
            it["library_album_id"] = avail["album_id"]
        annotated.append(it)

    # Routing hints: link each item to its library artist (one batched lookup). Admin-only: a library id is a
    # library-management handle. Gateways hold no library and a forwarded call is never admin.
    if _is_admin(user):
        _attach_admin_library_hints(annotated, db, config, ctx.library_mode)

    _apply_plex_fallback(annotated, plex_client)
    return annotated


@router.get("/trending", response_model=DiscoveryListResponse, response_model_exclude_unset=True)
def get_trending(
    limit: int = Query(default=25, ge=1, le=50),
    discovery: DiscoveryClient = Depends(get_discovery_client),
    db: Database = Depends(get_db),
    plex_client: Optional[Any] = Depends(get_media_client),
    config: Config = Depends(get_config),
    _user: dict[str, Any] = Depends(require_user),
) -> dict[str, Any]:
    """Retrieves trending music tracks and albums annotated with library & request status."""
    from trackseerr import chart_personal

    raw_items = chart_personal.shape_chart(db, discovery, "trending", discovery.get_trending(limit=limit), personal=False, limit=limit)
    annotated = annotate_item_statuses(raw_items, db=db, plex_client=plex_client, config=config, user=_user)
    return {"items": annotated, "count": len(annotated)}


@router.get("/new-releases", response_model=DiscoveryListResponse, response_model_exclude_unset=True)
def get_new_releases(
    limit: int = Query(default=25, ge=1, le=50),
    discovery: DiscoveryClient = Depends(get_discovery_client),
    db: Database = Depends(get_db),
    plex_client: Optional[Any] = Depends(get_media_client),
    config: Config = Depends(get_config),
    _user: dict[str, Any] = Depends(require_user),
) -> dict[str, Any]:
    """Retrieves latest album releases annotated with library & request status."""
    from trackseerr import chart_personal

    raw_items = chart_personal.shape_chart(
        db, discovery, "new_releases", discovery.get_new_releases(limit=limit), personal=False,
        limit=limit,
    )
    annotated = annotate_item_statuses(raw_items, db=db, plex_client=plex_client, config=config, user=_user)
    return {"items": annotated, "count": len(annotated)}


def _annotate_chart_items(
    items: list[dict[str, Any]],
    db: Database,
    plex_client: Optional[Any],
    config: Config,
    user: dict[str, Any],
    *,
    context: Optional[AnnotationContext] = None,
) -> list[dict[str, Any]]:
    """Annotate chart items without filtering owned entries."""
    annotated = annotate_item_statuses(items, db=db, plex_client=plex_client, config=config, user=user, context=context)
    if not _is_admin(user):
        for item in annotated:
            item.pop("library_artist_id", None)
            item.pop("library_album_id", None)
    return annotated


_CHART_SPECS: tuple[tuple[str, str, str, str], ...] = (
    ("trending", "Trending", "mixed", "get_trending"),
    ("new_releases", "New releases", "albums", "get_new_releases"),
)


def _build_chart_row(
    key: str,
    title: str,
    kind: str,
    method_name: str,
    discovery: DiscoveryClient,
    db: Database,
    plex_client: Optional[Any],
    config: Config,
    user: dict[str, Any],
    *,
    context: Optional[AnnotationContext] = None,
    slice_offset: int = 0,
    slice_limit: Optional[int] = None,
) -> Optional[dict[str, Any]]:
    """Fetch and annotate a single live chart row, returning None on failure or empty."""
    try:
        raw_items = getattr(discovery, method_name)(limit=50)
    except DiscoveryUpstreamError as exc:
        logger.warning("Skipping chart row %s due to upstream error: %s", key, exc)
        return None
    if not isinstance(raw_items, list) or not raw_items:
        logger.warning("Skipping chart row %s because upstream returned no items", key)
        return None
    from trackseerr import chart_personal

    raw_items = chart_personal.shape_chart(db, discovery, key, raw_items, str(user["id"]))
    if key == "trending" and str(raw_items[0].get("id") or "").startswith("musicbrainz:"):
        title = "Top on ListenBrainz"
    kept = _filter_chart_rows(db, user, [{"key": key, "title": title, "kind": kind, "items": raw_items}])
    items = list(kept[0]["items"]) if kept else []
    total = len(items)
    window = items[slice_offset : slice_offset + slice_limit] if slice_limit is not None else items
    annotated = _annotate_chart_items(window, db, plex_client, config, user, context=context)
    if window and not annotated:
        logger.warning("Skipping chart row %s because no items remained after annotation", key)
        return None
    return {"key": key, "title": title, "kind": kind, "items": annotated, "total": total}


def _chart_rows(
    discovery: DiscoveryClient,
    db: Database,
    plex_client: Optional[Any],
    config: Config,
    user: dict[str, Any],
    *,
    context: Optional[AnnotationContext] = None,
    slice_limit: Optional[int] = 10,
) -> list[dict[str, Any]]:
    """Build live global chart rows for Trending and New releases."""
    rows: list[dict[str, Any]] = []
    for key, title, kind, method_name in _CHART_SPECS:
        row = _build_chart_row(
            key,
            title,
            kind,
            method_name,
            discovery,
            db,
            plex_client,
            config,
            user,
            context=context,
            slice_limit=slice_limit,
        )
        if row is not None:
            rows.append(row)
    return rows


def _visible_items(
    items: list[dict[str, Any]],
    db: Database,
    plex_client: Optional[Any],
    config: Config,
    user: dict[str, Any],
    *,
    context: Optional[AnnotationContext] = None,
) -> list[dict[str, Any]]:
    """Annotate discovery items, drop already-owned entries, and strip admin-only library hints."""
    annotated = annotate_item_statuses(items, db=db, plex_client=plex_client, config=config, user=user, context=context)
    visible = [item for item in annotated if item.get("status") not in _OWNED_STATUSES]
    if not _is_admin(user):
        for item in visible:
            item.pop("library_artist_id", None)
            item.pop("library_album_id", None)
    return visible


def _refresh_release_statuses(items: list[dict[str, Any]]) -> None:
    """Recompute ``release_status`` on release items from UTC today and freshly annotated ``status``."""
    from trackseerr.for_me import derive_release_status

    today = datetime.now(timezone.utc).date()
    for item in items:
        if "release_status" not in item:
            continue
        recomputed = derive_release_status(item.get("release_date"), item.get("status"), today=today)
        if recomputed is not None:
            item["release_status"] = recomputed


def _shape_snapshot_row(
    row: dict[str, Any],
    db: Database,
    plex_client: Optional[Any],
    config: Config,
    user: dict[str, Any],
    *,
    context: Optional[AnnotationContext] = None,
) -> Optional[dict[str, Any]]:
    """Shape a cached or now row with ownership filtering and first-10 slicing."""
    stored_items = row.get("items") or []
    visible = _visible_items(list(stored_items), db, plex_client, config, user, context=context)
    if not visible:
        return None
    _refresh_release_statuses(visible)
    return {
        "key": row["key"],
        "title": row["title"],
        "kind": row["kind"],
        "items": visible[:10],
        "total": len(visible),
    }


def _shape_chart_row(row: dict[str, Any]) -> dict[str, Any]:
    """Slice a chart row to its first 10 items while preserving total count."""
    items = row["items"]
    return {
        "key": row["key"],
        "title": row["title"],
        "kind": row["kind"],
        "items": items[:10],
        "total": row.get("total", len(items)),
    }


def _lb_chart_rows(
    discovery: DiscoveryClient,
    db: Database,
    plex_client: Optional[Any],
    config: Config,
    user: dict[str, Any],
    *,
    context: Optional[AnnotationContext] = None,
    slice_limit: Optional[int] = 10,
) -> tuple[list[dict[str, Any]], bool]:
    """Return annotated ListenBrainz chart rows and whether a background build is warming."""
    from trackseerr import chart_personal, discover_charts

    raw_rows, warming = discover_charts.get_rows(discovery)
    annotated_rows: list[dict[str, Any]] = []
    for raw_row in raw_rows:
        raw_items = chart_personal.shape_chart(
            db, discovery, raw_row["key"], list(raw_row.get("items") or []), str(user["id"])
        )
        if not raw_items:
            continue
        window = raw_items[:slice_limit] if slice_limit is not None else raw_items
        annotated = _annotate_chart_items(window, db, plex_client, config, user, context=context)
        if annotated:
            annotated_rows.append(
                {
                    "key": raw_row["key"],
                    "title": raw_row["title"],
                    "kind": raw_row["kind"],
                    "items": annotated,
                    "total": len(raw_items),
                }
            )
    return annotated_rows, warming


def _apple_chart_rows(
    db: Database,
    plex_client: Optional[Any],
    config: Config,
    user: dict[str, Any],
    context: Optional[AnnotationContext],
    *,
    only_key: Optional[str] = None,
    slice_offset: int = 0,
    slice_limit: Optional[int] = 10,
) -> list[dict[str, Any]]:
    """Annotated What's hot rows (Apple Music charts for the user's country) in Apple's own order."""
    from trackseerr import apple_charts

    out: list[dict[str, Any]] = []
    for raw in apple_charts.rows_for_user(db, str(user["id"])):
        if only_key is not None and raw["key"] != only_key:
            continue
        kept = _filter_chart_rows(db, user, [raw])
        items = list(kept[0]["items"]) if kept else []
        window = items[slice_offset : slice_offset + slice_limit] if slice_limit is not None else items
        annotated = _annotate_chart_items(window, db, plex_client, config, user, context=context)
        if annotated:
            out.append({**raw, "items": annotated, "total": len(items)})
    return out


def _for_me_setup(db: Database, user: dict[str, Any]) -> dict[str, bool]:
    """Which taste inputs the user has set up (cheap reads), so the UI can point at the missing ones."""
    from datetime import timedelta

    from trackseerr import for_me

    user_id = str(user["id"])
    since_iso = (datetime.now(timezone.utc) - timedelta(days=for_me._LISTEN_WINDOW_DAYS)).isoformat(timespec="seconds")
    scrobble_cfg = db.get_scrobble_config(user_id) or {}
    return {
        "has_picks": bool(db.list_favorite_artists(user_id)),
        "has_listens": bool(db.top_artists(user_id, since_iso, limit=1)),
        "listenbrainz_connected": bool(scrobble_cfg.get("listenbrainz_token")),
    }


def _profile_source(db: Database, user: dict[str, Any]) -> str:
    """``library`` when this user's taste profile stands on the shared library rather than their own listening."""
    from trackseerr import taste_profile

    try:
        return taste_profile.profile_source(db, str(user["id"]))
    except sqlite3.Error as exc:
        logger.warning("Could not tell where user %s's taste profile comes from: %s", user.get("id"), exc)
        return "personal"


def _build_for_me_feed(
    snap: dict[str, Any],
    discovery: DiscoveryClient,
    db: Database,
    plex_client: Optional[Any],
    config: Config,
    user: dict[str, Any],
    *,
    context: Optional[AnnotationContext] = None,
) -> dict[str, Any]:
    """Shape the live 'now' row, release rows, chart rows, and remaining snapshot rows."""
    from trackseerr import for_me

    ctx = context if context is not None else build_annotation_context(db, config, user)
    now_row = for_me.build_now_row(db, discovery, user, config=config)
    snap_rows = list(snap.get("rows") or [])
    release_rows = [r for r in snap_rows if r.get("key") in ("soon", "new")]
    other_rows = [r for r in snap_rows if r.get("key") not in ("soon", "new")]

    rows: list[dict[str, Any]] = []
    for raw_row in ([now_row] if now_row else []) + release_rows:
        shaped = _shape_snapshot_row(raw_row, db, plex_client, config, user, context=ctx)
        if shaped is not None:
            rows.append(shaped)

    # Placeholder so the client's shows row can be hidden/moved like any other row;
    # the shows themselves come from the concerts API, never from this feed.
    rows.append({"key": "shows", "title": "Upcoming shows near you", "kind": "shows", "items": [], "total": 0})

    chart_rows = _chart_rows(discovery, db, plex_client, config, user, context=ctx, slice_limit=10)
    lb_rows, lb_warming = _lb_chart_rows(discovery, db, plex_client, config, user, context=ctx, slice_limit=10)
    chart_rows, lb_rows = _filter_chart_rows(db, user, chart_rows), _filter_chart_rows(db, user, lb_rows)
    for hot_row in _apple_chart_rows(db, plex_client, config, user, ctx, slice_limit=10):
        rows.append(_shape_chart_row(hot_row))
    trending_rows = [r for r in chart_rows if r["key"] == "trending"]
    other_chart_rows = [r for r in chart_rows if r["key"] != "trending"]
    for chart_row in trending_rows + lb_rows + other_chart_rows:
        rows.append(_shape_chart_row(chart_row))

    for raw_row in other_rows:
        shaped = _shape_snapshot_row(raw_row, db, plex_client, config, user, context=ctx)
        if shaped is not None:
            rows.append(shaped)

    rows = discover_layout.apply_layout(rows, discover_layout.get_layout(db, user["id"]))

    return {
        "rows": rows,
        "built_at": snap.get("built_at"),
        "stale": bool(snap.get("stale", False)) or lb_warming,
        "setup": _for_me_setup(db, user),
        "profile_source": _profile_source(db, user),
    }


def _filter_chart_rows(db: Database, user: dict[str, Any], rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Applies the user's hidden artists/genres to chart rows, without network lookups."""
    from trackseerr.discovery_feedback import filter_rows, load_feedback

    return filter_rows(db, load_feedback(db, str(user["id"])), rows, library_only=True)


@router.get("/for-me", response_model=ForMeFeed, response_model_exclude_unset=True)
def get_for_me(
    background_tasks: BackgroundTasks,
    discovery: DiscoveryClient = Depends(get_discovery_client),
    db: Database = Depends(get_db),
    plex_client: Optional[Any] = Depends(get_media_client),
    config: Config = Depends(get_config),
    user: dict[str, Any] = Depends(account_user_or_acting_key),
) -> dict[str, Any]:
    """Returns the personalized For Me discovery feed for the signed-in user."""
    from trackseerr import for_me

    snap = for_me.get_or_build(db, config, discovery, user, blocking=False)
    if snap.get("stale") and snap.get("built_at"):
        for_me._start_background_build(db, config, discovery, user, force=True)
    return _build_for_me_feed(snap, discovery, db, plex_client, config, user)


@router.get("/for-me/rows/{key}", response_model=ForMeRowPage, response_model_exclude_unset=True)
def get_for_me_row(
    key: str,
    offset: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=50),
    discovery: DiscoveryClient = Depends(get_discovery_client),
    db: Database = Depends(get_db),
    plex_client: Optional[Any] = Depends(get_media_client),
    config: Config = Depends(get_config),
    user: dict[str, Any] = Depends(account_user_or_acting_key),
) -> dict[str, Any]:
    """Returns a paginated slice of a single For Me discovery row."""
    from trackseerr import for_me

    ctx = build_annotation_context(db, config, user)
    chart_spec = next((spec for spec in _CHART_SPECS if spec[0] == key), None)
    if chart_spec is not None:
        row = _build_chart_row(
            *chart_spec,
            discovery,
            db,
            plex_client,
            config,
            user,
            context=ctx,
            slice_offset=offset,
            slice_limit=limit,
        )
        if row is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No such row")
        kept = _filter_chart_rows(db, user, [row])
        page_items = kept[0]["items"] if kept else []
        total = row.get("total", len(page_items))
    elif key in ("hot", "hot_songs"):
        hot = _apple_chart_rows(db, plex_client, config, user, ctx, only_key=key, slice_offset=offset, slice_limit=limit)
        if not hot:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No such row")
        row = hot[0]
        page_items, total = row["items"], row["total"]
    elif key.startswith("lb_"):
        from trackseerr import chart_personal, discover_charts

        row = discover_charts.get_row(discovery, key)
        if row is None or not row.get("items"):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No such row")
        shaped_items = chart_personal.shape_chart(
            db, discovery, key, list(row["items"]), str(user["id"])
        )
        filtered = _filter_chart_rows(db, user, [{**row, "items": shaped_items}])
        raw_items = list(filtered[0]["items"]) if filtered else []
        total = len(raw_items)
        page_items = _annotate_chart_items(
            raw_items[offset : offset + limit], db, plex_client, config, user, context=ctx
        )
    else:
        if key == "now":
            row = for_me.build_now_row(db, discovery, user, config=config)
        else:
            snap = for_me.get_or_build(db, config, discovery, user, blocking=False)
            row = next((r for r in (snap.get("rows") or []) if r.get("key") == key), None)
        if row is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No such row")
        items = _visible_items(list(row.get("items") or []), db, plex_client, config, user, context=ctx)
        _refresh_release_statuses(items)
        total = len(items)
        page_items = items[offset : offset + limit]

    return {
        "key": row["key"],
        "title": row["title"],
        "kind": row["kind"],
        "items": page_items,
        "total": total,
        "offset": offset,
    }


@router.post("/for-me/refresh", response_model=ForMeFeed, response_model_exclude_unset=True)
def refresh_for_me(
    discovery: DiscoveryClient = Depends(get_discovery_client),
    db: Database = Depends(get_db),
    plex_client: Optional[Any] = Depends(get_media_client),
    config: Config = Depends(get_config),
    user: dict[str, Any] = Depends(account_user_or_acting_key),
) -> dict[str, Any]:
    """Forces a fresh rebuild of the personalized For Me discovery feed."""
    from trackseerr import for_me

    snap = for_me.get_or_build(db, config, discovery, user, force=True)
    return _build_for_me_feed(snap, discovery, db, plex_client, config, user)


@router.get("/for-me/layout", response_model=DiscoverLayout)
def get_for_me_layout(
    db: Database = Depends(get_db),
    user: dict[str, Any] = Depends(account_user_or_acting_key),
) -> dict[str, Any]:
    """Returns the signed-in user's Discover row order and visibility preferences."""
    return {"rows": discover_layout.get_layout(db, user["id"])}


@router.put("/for-me/layout", response_model=DiscoverLayout)
def update_for_me_layout(
    body: DiscoverLayoutUpdate,
    db: Database = Depends(get_db),
    user: dict[str, Any] = Depends(account_user_or_acting_key),
) -> dict[str, Any]:
    """Replaces the signed-in user's Discover row order and visibility preferences."""
    uid = actor_id(user)
    if uid is None or uid in {"feed_token_user", "gateway_service"}:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="A real user account is required")
    try:
        rows = discover_layout.save_layout(
            db,
            uid,
            [{"key": row.key, "hidden": row.hidden} for row in body.rows],
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return {"rows": rows}


@router.get("/search", response_model=DiscoverySearchResponse, response_model_exclude_unset=True)
def search_discovery(
    q: str = Query(..., min_length=1),
    type: str = Query(default="all"),
    limit: int = Query(default=25, ge=1, le=50),
    discovery: DiscoveryClient = Depends(get_discovery_client),
    db: Database = Depends(get_db),
    plex_client: Optional[Any] = Depends(get_media_client),
    config: Config = Depends(get_config),
    _user: dict[str, Any] = Depends(require_user),
) -> dict[str, Any]:
    """Performs unified multi-source search across iTunes and Deezer public APIs."""
    raw_items = discovery.search(query=q, item_type=type, limit=limit)
    annotated = annotate_item_statuses(raw_items, db=db, plex_client=plex_client, config=config, user=_user)
    return {"items": annotated, "query": q, "type": type, "count": len(annotated)}


def _propagate_album_status_to_tracks(
    annotated_album: dict[str, Any],
    annotated_tracks: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Propagates an active album request or monitored status onto unowned tracks."""
    album_status = annotated_album.get("status")
    if album_status not in _ALBUM_INHERITED_STATUSES:
        return annotated_tracks
    inheritable = (
        _TRACK_INHERITABLE_STATUSES | {"monitored"}
        if album_status in ("requested", "processing")
        else _TRACK_INHERITABLE_STATUSES
    )
    for track in annotated_tracks:
        if track.get("status") in inheritable:
            track["status"] = album_status
            if album_status in ("requested", "processing") and annotated_album.get("request_status"):
                track["request_status"] = annotated_album["request_status"]
    return annotated_tracks


def _library_album_detail(
    album_id: str,
    discovery: DiscoveryClient,
    db: Database,
    plex_client: Optional[Any],
    config: Config,
    user: dict[str, Any],
) -> dict[str, Any]:
    """Builds a DiscoveryAlbumDetail payload from a native library album and its tracks."""
    if get_library_mode(db) == MODE_LIDARR:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Album not found")

    lib_id = album_id[len("library:album:"):]
    album = db.get_library_album(lib_id)
    if not album:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Album not found")

    artist_obj = db.get_library_artist(album["artist_id"]) if album.get("artist_id") else None
    artist_name = (artist_obj or {}).get("name") or album.get("artist_name") or ""
    cover_url = (
        album.get("cover_url")
        if user.get("forwarded")
        else _versioned_art_url("album", lib_id, album.get("art_version"), album.get("cover_url"))
    )

    artist_discovery_id: Optional[str] = None
    if artist_name:
        from trackseerr import for_me

        try:
            artist_discovery_id = for_me.artist_discovery_id(discovery, artist_name)
        except DiscoveryUpstreamError as exc:
            logger.warning("Discovery artist lookup for '%s' failed: %s", artist_name, exc)

    tracks_raw = db.list_library_tracks(album_id=lib_id, limit=500)
    tracks_raw.sort(key=lambda t: (t.get("disc_number") or 1, t.get("track_number") or 0, t.get("title") or ""))

    album_title = album.get("title") or ""
    tracks: list[dict[str, Any]] = []
    for t in tracks_raw:
        track_artist = t.get("artist_name") or artist_name
        track_dict: dict[str, Any] = {
            "id": f"library:track:{t['id']}",
            "item_type": "track",
            "title": t.get("title") or "",
            "artist": track_artist,
            "album": album_title,
            "track_number": t.get("track_number"),
            "disc_number": t.get("disc_number"),
            "duration_seconds": _whole_seconds(t.get("duration_seconds")),
        }
        if artist_discovery_id and track_artist == artist_name:
            track_dict["artist_discovery_id"] = artist_discovery_id
        tracks.append(track_dict)

    album_dict: dict[str, Any] = {
        "id": album_id,
        "item_type": "album",
        "title": album_title,
        "artist": artist_name,
        "cover_url": cover_url,
        "release_date": album.get("release_date"),
        "track_count": album.get("track_count") if album.get("track_count") is not None else len(tracks),
    }
    if artist_discovery_id:
        album_dict["artist_discovery_id"] = artist_discovery_id

    annotated_all = annotate_item_statuses(
        [album_dict, *tracks], db=db, plex_client=plex_client, config=config, user=user
    )
    annotated_album = annotated_all[0]
    annotated_tracks = annotated_all[1:]
    annotated_album["tracks"] = _propagate_album_status_to_tracks(annotated_album, annotated_tracks)
    return annotated_album


def _fetch_core_album_detail(
    core_client: CoreClient,
    album_id: str,
    user: dict[str, Any],
) -> dict[str, Any]:
    """Relays a library-scoped album detail request from Gateway to Core as ``user``."""
    try:
        return core_client.get_discovery_album(album_id, user_info=user)
    except httpx.HTTPStatusError as exc:
        try:
            err_detail = exc.response.json().get("detail", exc.response.text)
        except (ValueError, AttributeError):
            err_detail = exc.response.text
        raise HTTPException(status_code=exc.response.status_code, detail=err_detail) from exc
    except (httpx.RequestError, ValueError) as exc:
        logger.error("Failed to forward library album detail request to Core: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Unable to communicate with TrackSeerr Core engine",
        ) from exc


@router.get("/album/{album_id}", response_model=DiscoveryAlbumDetail, response_model_exclude_unset=True)
def get_album(
    album_id: str,
    discovery: DiscoveryClient = Depends(get_discovery_client),
    db: Database = Depends(get_db),
    plex_client: Optional[Any] = Depends(get_media_client),
    config: Config = Depends(get_config),
    _user: dict[str, Any] = Depends(require_user),
) -> dict[str, Any]:
    """Retrieves deep album details including tracklist and previews annotated with status."""
    core_client = _gateway_core_client(config)
    if core_client is not None and album_id.startswith("library:album:"):
        return _fetch_core_album_detail(core_client, album_id, _user)
    if album_id.startswith("library:album:"):
        return _library_album_detail(album_id, discovery, db, plex_client, config, _user)

    with interactive_mb():
        album_data = discovery.get_album_details(album_id)
    if not album_data:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Album '{album_id}' not found",
        )

    album_dict = dict(album_data)
    album_dict.setdefault("item_type", "album")

    raw_tracks = album_dict.get("tracks", [])
    for t in raw_tracks:
        t.setdefault("item_type", "track")

    album_artist_ref = album_dict.get("artist_id")
    for t in raw_tracks:
        if album_artist_ref and t.get("artist") == album_dict.get("artist"):
            t.setdefault("artist_discovery_id", album_artist_ref)
    if album_artist_ref:
        album_dict.setdefault("artist_discovery_id", album_artist_ref)

    annotated_all = annotate_item_statuses(
        [album_dict, *raw_tracks], db=db, plex_client=plex_client, config=config, user=_user
    )
    annotated_album = annotated_all[0]
    annotated_tracks = annotated_all[1:]
    annotated_album["tracks"] = _propagate_album_status_to_tracks(annotated_album, annotated_tracks)
    return annotated_album


@router.get("/track/{track_id}", response_model=DiscoveryTrackDetail, response_model_exclude_unset=True)
def get_track(
    track_id: str,
    discovery: DiscoveryClient = Depends(get_discovery_client),
    db: Database = Depends(get_db),
    plex_client: Optional[Any] = Depends(get_media_client),
    config: Config = Depends(get_config),
    _user: dict[str, Any] = Depends(require_user),
) -> dict[str, Any]:
    """Retrieves a single track's metadata (Deezer/iTunes) annotated with request/library status."""
    try:
        track = discovery.get_track_details(track_id)
    except DiscoveryUpstreamError as exc:
        logger.warning("Track lookup for '%s' failed upstream: %s", track_id, exc)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Track metadata provider is unavailable",
        ) from exc
    if not track:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Track '{track_id}' not found",
        )
    track_dict = dict(track)
    track_dict.setdefault("item_type", "track")
    album_id = track_dict.get("album_discovery_id")
    album_title = track_dict.get("album")
    if album_id or album_title:
        parent_album: dict[str, Any] = {
            "id": album_id or "",
            "item_type": "album",
            "title": album_title or "",
            "artist": track_dict.get("artist"),
        }
        annotated_track, annotated_album = annotate_item_statuses(
            [track_dict, parent_album], db=db, plex_client=plex_client, config=config, user=_user
        )
        annotated_track["album_status"] = annotated_album.get("status")
        annotated_track["album_request_status"] = annotated_album.get("request_status")
        _propagate_album_status_to_tracks(annotated_album, [annotated_track])
        return annotated_track
    return annotate_item_statuses([track_dict], db=db, plex_client=plex_client, config=config, user=_user)[0]


@router.get("/artist/{artist_id}", response_model=DiscoveryArtistDetail, response_model_exclude_unset=True)
def get_artist(
    artist_id: str,
    discovery: DiscoveryClient = Depends(get_discovery_client),
    db: Database = Depends(get_db),
    plex_client: Optional[Any] = Depends(get_media_client),
    config: Config = Depends(get_config),
    _user: dict[str, Any] = Depends(require_user),
) -> dict[str, Any]:
    """Retrieves artist details and discography grouped into albums, singles_eps, and compilations."""
    with interactive_mb():
        artist_data = discovery.get_artist_details(artist_id)
    if not artist_data:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Artist '{artist_id}' not found",
        )

    artist_dict = dict(artist_data)
    group_keys = ("albums", "singles_eps", "compilations")
    combined: list[dict[str, Any]] = []
    group_slices: list[tuple[str, int, int]] = []
    for group_key in group_keys:
        items = artist_dict.get(group_key) or []
        for it in items:
            it.setdefault("item_type", "album")
        start = len(combined)
        combined.extend(items)
        group_slices.append((group_key, start, len(combined)))

    annotated_all = (
        annotate_item_statuses(combined, db=db, plex_client=plex_client, config=config, user=_user)
        if combined
        else []
    )
    for group_key, start, end in group_slices:
        artist_dict[group_key] = annotated_all[start:end]

    return artist_dict


@router.get("/artist-profile", response_model=ArtistProfileResponse, response_model_exclude_unset=True)
def get_artist_profile(
    discovery_id: Optional[str] = Query(default=None, min_length=1, max_length=200),
    library_artist_id: Optional[str] = Query(default=None, min_length=1, max_length=200),
    discovery: DiscoveryClient = Depends(get_discovery_client),
    db: Database = Depends(get_db),
    plex_client: Optional[Any] = Depends(get_media_client),
    config: Config = Depends(get_config),
    lidarr: Optional[LidarrClient] = Depends(get_lidarr_client),
    _user: dict[str, Any] = Depends(require_user),
) -> dict[str, Any]:
    """Unified artist profile: top tracks plus the full discography merged with what the library owns.

    Pass exactly one of ``discovery_id`` (``deezer:artist:<n>`` / ``itunes:artist:<n>`` / ``musicbrainz:artist:<mbid>``) or ``library_artist_id``.
    Admins get the full profile; everyone else gets library-free fields only (see ``shape_for_requester``).
    Library data survives a Deezer or MusicBrainz failure (empty discography, ``link_confidence: "none"``).
    """
    if bool(discovery_id) == bool(library_artist_id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Provide exactly one of discovery_id or library_artist_id",
        )

    admin = _is_admin(_user)
    if library_artist_id and not admin:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Library artist ids are admin-only")

    is_gateway = _gateway_core_client(config) is not None
    source = None if is_gateway else artist_profile.make_library_source(db, lidarr)

    ctx = build_annotation_context(db, config, _user)

    def _annotate(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return annotate_item_statuses(items, db=db, plex_client=plex_client, config=config, user=_user, context=ctx)

    profile = artist_profile.build_profile(
        db,
        discovery,
        source,
        _annotate,
        discovery_id=discovery_id,
        library_artist_id=library_artist_id,
    )
    if profile is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Artist not found")
    return profile if admin else artist_profile.shape_for_requester(profile)
