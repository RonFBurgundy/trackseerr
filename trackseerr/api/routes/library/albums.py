"""Endpoints for album management and bulk hydration."""

import logging
import sqlite3
import time
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Query, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field


from trackseerr import album_editions as album_editions_service
from trackseerr import art_pipeline
from trackseerr import lidarr_library
from trackseerr.issue_autoclose import note_fix_started
from trackseerr.api.routes.library.tagging import (
    retag_album_files_in_background,
    retag_files_in_background,
)
from trackseerr.redaction import safe_exc
from trackseerr.match_suggestions import MIN_SUGGEST_CONFIDENCE
from trackseerr.api.dependencies import (
    get_config,
    get_db,
    get_media_client,
    get_discovery_client,
    get_lidarr_client,
    get_mbid_enricher,
    require_admin,
    require_core_tier,
    require_user,
    track_admin_actor,
)
from trackseerr.api.schemas.library import (
    ServerLink,
    AlbumDeleteFilesResponse,
    AlbumEditionApplyRequest,
    AlbumEditionApplyResponse,
    AlbumEditionPreview,
    AlbumEditionsResponse,
    AlbumsExcludedResponse,
    AlbumsUpdatedResponse,
    CommandResponse,
    LibraryAlbumRecord,
    MatchApplyRequest,
    MatchApplyResponse,
    MatchSuggestionsResponse,
    StoredMatchApplyRequest,
    StoredMatchApplyResponse,
    StoredMatchSuggestionsPage,
    MbLinkRequest,
    MbReleaseSeed,
    MbUnlinkedPage,
    SuccessResponse,
)
from trackseerr.api.routes.activity import (
    lidarr_numeric_id,
    require_lidarr,
)
from trackseerr.clients.discovery import DiscoveryClient
from trackseerr.clients.lidarr import (
    LidarrApiError,
    LidarrClient,
    LidarrNotFound,
)
from trackseerr.exclusions import annotate_exclusions, find_exclusion
from trackseerr.api.dependencies import actor_id
from trackseerr.api.routes.exclusions import create_exclusion_row
from trackseerr.api.schemas.exclusions import ExclusionCreate
from trackseerr.backlog_worker import backlog_worker
from trackseerr.album_track_hydration import hydrate_album_tracks
from trackseerr.clients.mbid_enricher import MbidEnricherClient
from trackseerr import match_suggestions
from trackseerr.media_servers import as_media_server
from trackseerr.media_servers.refresh_scheduler import request_library_refresh
from trackseerr.mb_seed import build_release_seed, link_album_release
from trackseerr.config import Config
from trackseerr.open_in_links import server_links
from trackseerr.storage import Database


logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/albums/{album_id}/server-links", dependencies=[Depends(require_core_tier)], response_model=list[ServerLink])
def get_album_server_links(
    album_id: str,
    db: Database = Depends(get_db),
    config: Config = Depends(get_config),
    _user: dict[str, Any] = Depends(require_user),
) -> list[dict[str, str]]:
    """Open-in links for an album on every connected media server that has it."""
    if db.get_library_album(album_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Album not found")
    return server_links(db, config, "album", album_id)

from ._shared import (_is_lidarr, native_only, _lidarr_fetch, _lidarr_mutation, _lidarr_image, album_cover_url, _art_media_type, _native_art, _unlink_library_file, _enrich_albums, _attach_album_at_home, _cutoff_unmet_counts, _missing_monitored_counts, _collecting_missing_counts, _chunked)
from .models import (AlbumBulkExcludeRequest, AlbumSearchBulkRequest, AlbumPhysicalRequest, AlbumCollectingRequest, AlbumMonitoredRequest, AlbumBulkEditRequest)

# Most albums whose tracklists one bulk "monitor" request will fetch on demand.
BULK_HYDRATE_LIMIT = 25

# Total wall-clock budget for all hydration in one bulk "monitor" request.
BULK_HYDRATE_DEADLINE_SECONDS = 15.0

@router.get("/albums", response_model=list[LibraryAlbumRecord], response_model_exclude_unset=True)
def list_albums(
    artist_id: Optional[str] = None,
    monitored_only: bool = False,
    query: Optional[str] = None,
    limit: int = Query(100, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    db: Database = Depends(get_db),
    _admin: dict[str, Any] = Depends(require_admin),
) -> list[dict[str, Any]]:
    """Lists library albums with optional artist filtering, search query, and pagination, attaching artist name and track count."""
    albums = db.list_library_albums(
        artist_id=artist_id, monitored_only=monitored_only, query=query, limit=limit, offset=offset
    )
    if not albums:
        return []
    enriched = _enrich_albums(db, albums)
    annotate_exclusions(db, "album", enriched)
    return enriched

def _build_native_album_record(db: Database, album_id: str, album: dict[str, Any]) -> dict[str, Any]:
    result = dict(album)
    art = db.get_library_artist(result["artist_id"]) if result.get("artist_id") else None
    artist_name = art["name"] if art else None
    result["artist_name"] = artist_name
    result["cover_url"] = album_cover_url(album_id, album.get("art_version"), album.get("cover_url"))
    tracks = db.list_library_tracks(album_id=album_id, limit=500)
    for t in tracks:
        t["file"] = db.get_library_file_for_track(t["id"])
        if not t.get("artist_name"):
            t["artist_name"] = artist_name
        if not t.get("album_title"):
            t["album_title"] = result.get("title")
    artist_map = {result["artist_id"]: artist_name} if result.get("artist_id") and artist_name else None
    annotate_exclusions(db, "album", [result], artist_name_by_id=artist_map)
    annotate_exclusions(db, "track", tracks, artist_name_by_id=artist_map)
    result["cutoff_unmet_track_count"] = _cutoff_unmet_counts(db, "album_id", [album_id]).get(str(album_id), 0)
    result["missing_track_count"] = _missing_monitored_counts(db, "album_id", [album_id]).get(str(album_id), 0)
    result["collecting_missing_track_count"] = _collecting_missing_counts(db, "album_id", [album_id]).get(str(album_id), 0)
    _attach_album_at_home(db, [result])
    if result.get("track_count") is None:
        result["track_count"] = len(tracks)
    result["track_file_count"] = sum(1 for t in tracks if t.get("has_file"))
    result["tracks"] = tracks
    return result


@router.get("/albums/{album_id}", dependencies=[Depends(require_core_tier)], response_model=LibraryAlbumRecord, response_model_exclude_unset=True)
def get_album(
    album_id: str,
    db: Database = Depends(get_db),
    client: Optional[LidarrClient] = Depends(get_lidarr_client),
    _admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    """Retrieves an album by ID, including its tracks and their linked library files."""
    if _is_lidarr(db):
        numeric = lidarr_numeric_id(album_id, "Album")
        lidarr = require_lidarr(client)
        return _lidarr_fetch(lambda: lidarr_library.album_detail(lidarr, numeric), "Album")
    album = db.get_library_album(album_id)
    if album is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Album not found")
    return _build_native_album_record(db, album_id, album)

@router.get("/albums/{album_id}/cover", dependencies=[Depends(require_core_tier)])
def get_album_cover(
    album_id: str,
    db: Database = Depends(get_db),
    client: Optional[LidarrClient] = Depends(get_lidarr_client),
    if_none_match: Optional[str] = Header(None),
    size: Optional[int] = Query(None, description="Thumbnail size: 64, 250 or 500; anything else serves the original"),
    v: Optional[str] = Query(None, description="Art version token; the response is immutable only when it equals the served file's version"),
    _user: dict[str, Any] = Depends(require_user),
) -> Any:
    """Serves local album cover artwork or redirects to remote artwork / placeholder."""
    if _is_lidarr(db):
        return _lidarr_image("albums", "album", album_id, "Album", ("cover",), client, if_none_match, size, v)
    album = db.get_library_album(album_id)
    if album is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Album not found")

    remote_cover = album.get("cover_url")
    served = art_pipeline.serve_art(db, "album", album, db.get_media_management_settings())
    if served is not None:
        return _native_art(served, _art_media_type(served), size, if_none_match, v)

    if remote_cover and (remote_cover.startswith("http://") or remote_cover.startswith("https://")):
        return RedirectResponse(url=remote_cover, status_code=status.HTTP_307_TEMPORARY_REDIRECT)

    return RedirectResponse(url="/placeholder.svg", status_code=status.HTTP_307_TEMPORARY_REDIRECT)

def _prepare_manual_monitor(
    db: Database,
    enricher: MbidEnricherClient,
    discovery: Optional[DiscoveryClient],
    album: dict[str, Any],
    *,
    hydrate: bool = True,
    deadline: Optional[float] = None,
) -> None:
    """Steps shared by every way of monitoring an album by hand; raises 409 when an exclusion covers it.

    Checks the exclusion list, fetches the album's tracks when it has none yet (so the track cascade has rows to
    monitor), and monitors the parent artist without touching sibling albums.
    """
    album_id = str(album["id"])
    art = db.get_library_artist(album["artist_id"]) if album.get("artist_id") else None
    alb_mbid = album.get("mb_release_group_id") or album.get("foreign_album_id")
    hit = find_exclusion(db, artist=art["name"] if art else None, album=album.get("title"), album_mbid=alb_mbid)
    if hit is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"{hit.describe()}. Remove the exclusion to monitor it.",
        )
    if hydrate:
        hydrate_album_tracks(db, enricher, album_id, discovery=discovery, deadline=deadline)
    if art and not art.get("monitored"):
        db.set_artist_monitored(str(art["id"]), True, cascade_children=False)


@router.put("/albums/{album_id}/monitored", dependencies=[Depends(require_core_tier), Depends(track_admin_actor)], response_model=LibraryAlbumRecord, response_model_exclude_unset=True)
def set_album_monitored(
    album_id: str,
    body: AlbumMonitoredRequest,
    db: Database = Depends(get_db),
    client: Optional[LidarrClient] = Depends(get_lidarr_client),
    enricher: MbidEnricherClient = Depends(get_mbid_enricher),
    discovery: DiscoveryClient = Depends(get_discovery_client),
    _admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    """Updates monitoring status for an album and optionally cascades to child tracks."""
    if _is_lidarr(db):
        numeric = lidarr_numeric_id(album_id, "Album")
        lidarr = require_lidarr(client)
        if body.monitored:
            raw_alb = _lidarr_fetch(lambda: lidarr.fetch_album(numeric), "Album")
            art_name = raw_alb.get("artist", {}).get("artistName") if isinstance(raw_alb.get("artist"), dict) else None
            if not art_name:
                art_name = raw_alb.get("artistName")
            alb_title = raw_alb.get("title")
            alb_mbid = raw_alb.get("foreignAlbumId")
            hit = find_exclusion(db, artist=art_name, album=alb_title, album_mbid=alb_mbid)
            if hit is not None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"{hit.describe()}. Remove the exclusion to monitor it.",
                )
        return _lidarr_mutation(
            db, lambda: lidarr_library.set_album_monitored(lidarr, numeric, body.monitored), "Album"
        )
    album = db.get_library_album(album_id)
    if album is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Album not found")

    if body.monitored:
        _prepare_manual_monitor(db, enricher, discovery, album, hydrate=body.cascade_tracks)
    db.set_album_monitored(
        album_id=album_id,
        monitored=body.monitored,
        cascade_tracks=body.cascade_tracks,
        by_hand=True,
    )
    plan = album.get("physical_plan")
    if body.monitored and plan == "none":
        db.set_album_physical_plan(album_id, "download")
    elif not body.monitored and plan == "rip":
        db.set_album_physical_plan(album_id, "none")
    updated = db.get_library_album(album_id)
    if updated is None:  # deleted between the write and the read
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Album not found")
    annotate_exclusions(db, "album", [updated])
    return updated


def _apply_collecting(
    db: Database,
    enricher: MbidEnricherClient,
    discovery: Optional[DiscoveryClient],
    album_id: str,
    collecting: bool,
    *,
    hydrate: bool = True,
    deadline: Optional[float] = None,
) -> bool:
    """Turns "getting it myself" on or off for one album; False when the album is unknown. 409 when excluded."""
    album = db.get_library_album(album_id)
    if album is not None and collecting:
        _prepare_manual_monitor(db, enricher, discovery, album, hydrate=hydrate, deadline=deadline)
    if not db.set_album_collecting(album_id, collecting):
        return False
    if album is not None and not collecting and album.get("physical_plan") == "rip":
        db.set_album_physical_plan(album_id, "download")
    return True


@router.put(
    "/albums/{album_id}/collecting",
    dependencies=[Depends(require_core_tier), Depends(native_only), Depends(track_admin_actor)],
    response_model=LibraryAlbumRecord,
    response_model_exclude_unset=True,
)
def set_album_collecting(
    album_id: str,
    body: AlbumCollectingRequest,
    db: Database = Depends(get_db),
    enricher: MbidEnricherClient = Depends(get_mbid_enricher),
    discovery: DiscoveryClient = Depends(get_discovery_client),
    _admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    """Marks an album as one you are getting yourself (buying or ripping): automatic searches and grabs skip it until its files arrive."""
    if not _apply_collecting(db, enricher, discovery, album_id, body.collecting):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Album not found")
    updated = db.get_library_album(album_id)
    if updated is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Album not found")
    logger.info(
        "Album %s (%s) collecting state set to %s",
        album_id,
        updated.get("title"),
        body.collecting,
    )
    return _build_native_album_record(db, album_id, updated)

@router.put(
    "/albums/{album_id}/physical",
    dependencies=[Depends(require_core_tier), Depends(native_only), Depends(track_admin_actor)],
    response_model=LibraryAlbumRecord,
    response_model_exclude_unset=True,
)
def set_album_physical(
    album_id: str,
    body: AlbumPhysicalRequest,
    db: Database = Depends(get_db),
    enricher: MbidEnricherClient = Depends(get_mbid_enricher),
    discovery: DiscoveryClient = Depends(get_discovery_client),
    _admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    """Records the physical copies you own (CD, vinyl, cassette) and what you want to do about a digital copy."""
    if body.formats and body.plan is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Choose a plan (rip, download or none) when an album is at home",
        )
    album = db.get_library_album(album_id)
    if album is not None and body.formats and body.plan in ("rip", "download"):
        _prepare_manual_monitor(db, enricher, discovery, album)
    if not db.set_album_physical(album_id, list(body.formats), body.plan):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Album not found")
    updated = db.get_library_album(album_id)
    if updated is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Album not found")
    logger.info("Album %s (%s) at home as %s, plan %s", album_id, updated.get("title"), body.formats, body.plan)
    return _build_native_album_record(db, album_id, updated)

def _monitor_parent_artists_for_albums(db: Database, album_ids: list[str]) -> None:
    """Monitors any unmonitored parent artists of ``album_ids`` without cascading to sibling albums."""
    if not album_ids:
        return
    artist_ids: set[str] = set()
    for chunk in _chunked(album_ids, 500):
        marks = ",".join("?" for _ in chunk)
        rows = db.conn.execute(
            f"""
            SELECT DISTINCT ar.id
            FROM library_albums alb
            JOIN library_artists ar ON ar.id = alb.artist_id
            WHERE alb.id IN ({marks}) AND ar.monitored = 0
            """,
            list(chunk),
        ).fetchall()
        artist_ids.update(str(row["id"]) for row in rows)
    for aid in sorted(artist_ids):
        db.set_artist_monitored(aid, True, cascade_children=False)


def _filter_excluded_albums(db: Database, album_ids: list[str]) -> tuple[list[str], int]:
    if not album_ids:
        return [], 0
    album_map: dict[str, dict[str, Any]] = {}
    for chunk in _chunked(album_ids, 500):
        placeholders = ",".join("?" for _ in chunk)
        rows = db.conn.execute(
            f"SELECT id, artist_id, title, mb_release_group_id, foreign_album_id FROM library_albums WHERE id IN ({placeholders})",
            list(chunk),
        ).fetchall()
        for r in rows:
            album_map[r["id"]] = dict(r)
    artist_ids = {r["artist_id"] for r in album_map.values() if r.get("artist_id")}
    artist_names: dict[str, str] = {}
    if artist_ids:
        for chunk in _chunked(list(artist_ids), 500):
            a_placeholders = ",".join("?" for _ in chunk)
            a_rows = db.conn.execute(
                f"SELECT id, name FROM library_artists WHERE id IN ({a_placeholders})",
                list(chunk),
            ).fetchall()
            for r in a_rows:
                artist_names[r["id"]] = r["name"]

    allowed_ids: list[str] = []
    skipped = 0
    for aid in album_ids:
        alb = album_map.get(aid)
        if not alb:
            allowed_ids.append(aid)
            continue
        art_name = artist_names.get(alb.get("artist_id"))
        alb_mbid = alb.get("mb_release_group_id") or alb.get("foreign_album_id")
        hit = find_exclusion(db, artist=art_name, album=alb.get("title"), album_mbid=alb_mbid)
        if hit is not None:
            skipped += 1
        else:
            allowed_ids.append(aid)
    return allowed_ids, skipped


def _filter_lidarr_excluded_albums(db: Database, lidarr: LidarrClient, album_ids: list[str]) -> tuple[list[str], int]:
    allowed = []
    skipped = 0
    for alb_id_str in album_ids:
        num = lidarr_numeric_id(alb_id_str, "Album")
        hit = None
        try:
            raw_alb = _lidarr_fetch(lambda n=num: lidarr.fetch_album(n), "Album")
            art_name = raw_alb.get("artist", {}).get("artistName") if isinstance(raw_alb.get("artist"), dict) else None
            if not art_name:
                art_name = raw_alb.get("artistName")
            alb_title = raw_alb.get("title")
            alb_mbid = raw_alb.get("foreignAlbumId")
            hit = find_exclusion(db, artist=art_name, album=alb_title, album_mbid=alb_mbid)
        except (LidarrApiError, LidarrNotFound, HTTPException):
            pass
        if hit is not None:
            skipped += 1
        else:
            allowed.append(alb_id_str)
    return allowed, skipped


def _bulk_prepare_monitor(
    db: Database, enricher: MbidEnricherClient, discovery: Optional[DiscoveryClient], album_ids: list[str]
) -> tuple[list[str], int]:
    """Runs the by-hand monitoring steps for albums getting a monitoring plan; returns (usable ids, excluded count)."""
    usable: list[str] = []
    excluded = 0
    deadline = time.monotonic() + BULK_HYDRATE_DEADLINE_SECONDS
    for index, alb_id in enumerate(album_ids):
        album = db.get_library_album(alb_id)
        if album is None:
            continue
        hydrate = index < BULK_HYDRATE_LIMIT and time.monotonic() < deadline
        try:
            _prepare_manual_monitor(db, enricher, discovery, album, hydrate=hydrate, deadline=deadline)
        except HTTPException as exc:
            if exc.status_code != status.HTTP_409_CONFLICT:
                raise
            excluded += 1
            continue
        usable.append(alb_id)
    return usable, excluded


def _bulk_physical_response(updated: int, skipped_excluded: int) -> dict[str, Any]:
    out: dict[str, Any] = {"albums_updated": updated}
    if skipped_excluded > 0:
        out["skipped_excluded"] = skipped_excluded
    return out


def _apply_bulk_physical(
    db: Database,
    album_ids: list[str],
    body: AlbumBulkEditRequest,
    enricher: Optional[MbidEnricherClient] = None,
    discovery: Optional[DiscoveryClient] = None,
) -> tuple[int, int]:
    """Sets the physical copies and plan on each album; returns (albums updated, albums skipped as excluded).

    A plan on its own is applied to albums that already have copies (their formats stay); albums without copies are
    skipped. In ``add`` mode each album keeps its existing formats and gains the given ones; an album that already
    has a plan keeps it unless the request names one, and one with no plan gets a default.
    """
    skipped = 0
    if body.physical_plan in ("rip", "download") and enricher is not None:
        album_ids, skipped = _bulk_prepare_monitor(db, enricher, discovery, album_ids)
    formats = list(body.physical_formats or [])
    existing = db.get_album_physical(album_ids)
    updated = 0
    if body.physical_formats is None:
        for alb_id in album_ids:
            if existing.get(alb_id) and db.set_album_physical(alb_id, existing[alb_id], body.physical_plan):
                updated += 1
        return updated, skipped
    if body.physical_mode != "add":
        return sum(1 for alb_id in album_ids if db.set_album_physical(alb_id, formats, body.physical_plan)), skipped
    for alb_id in album_ids:
        merged = sorted(set(existing.get(alb_id, [])) | set(formats))
        plan = body.physical_plan
        apply_plan = True
        if plan is None and merged:
            stored = (db.get_library_album(alb_id) or {}).get("physical_plan")
            plan = stored or ("rip" if {"cd", "cassette"} & set(merged) else "download")
            apply_plan = not stored  # a plan the user already set is not re-applied
        if db.set_album_physical(alb_id, merged, plan, apply_plan=apply_plan):
            updated += 1
    return updated, skipped


@router.post("/albums/bulk-edit", dependencies=[Depends(require_core_tier), Depends(track_admin_actor)], response_model=AlbumsUpdatedResponse, response_model_exclude_unset=True)
def bulk_edit_albums(
    body: AlbumBulkEditRequest,
    db: Database = Depends(get_db),
    client: Optional[LidarrClient] = Depends(get_lidarr_client),
    enricher: MbidEnricherClient = Depends(get_mbid_enricher),
    discovery: DiscoveryClient = Depends(get_discovery_client),
    _admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    """Monitors or unmonitors many albums at once (native: albums and their tracks; Lidarr: one album/monitor call)."""
    if not body.album_ids:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="album_ids must not be empty")

    if (
        body.monitored is None
        and body.physical_formats is None
        and body.physical_plan is None
        and body.collecting is None
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Give monitored, physical_formats, physical_plan or collecting to change",
        )
    if body.physical_formats and body.physical_plan is None and body.physical_mode != "add":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Choose a plan (rip, download or none) when albums are at home",
        )
    target_ids = list(dict.fromkeys(body.album_ids))
    skipped_excluded = 0

    if _is_lidarr(db):
        if (
            body.monitored is None
            or body.physical_formats is not None
            or body.physical_plan is not None
            or body.collecting is not None
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Physical copies and Getting it myself are only available in native mode"
            )
        lidarr = require_lidarr(client)
        if body.monitored:
            target_ids, skipped_excluded = _filter_lidarr_excluded_albums(db, lidarr, target_ids)

        numeric_ids = [lidarr_numeric_id(i, "Album") for i in target_ids]
        updated = _lidarr_mutation(
            db, lambda: lidarr_library.set_albums_monitored(lidarr, numeric_ids, body.monitored), "Album"
        ) if numeric_ids else 0
        res: dict[str, Any] = {"albums_updated": int(updated)}
        if skipped_excluded > 0:
            res["skipped_excluded"] = skipped_excluded
        return res

    res = _bulk_edit_native(db, body, target_ids, enricher, discovery)
    if body.collecting is not None:
        collecting_ids = target_ids
        pre_excluded = 0
        if body.collecting and (body.monitored or body.physical_plan in ("rip", "download")):
            collecting_ids, pre_excluded = _filter_excluded_albums(db, target_ids)
        done, excluded = _apply_bulk_collecting(db, enricher, discovery, collecting_ids, body.collecting)
        only_collecting = body.monitored is None and body.physical_formats is None and body.physical_plan is None
        res["albums_updated"] = done if only_collecting else max(res["albums_updated"], done)
        if not pre_excluded and excluded:
            res["skipped_excluded"] = res.get("skipped_excluded", 0) + excluded
    return res


def _apply_bulk_collecting(
    db: Database,
    enricher: MbidEnricherClient,
    discovery: Optional[DiscoveryClient],
    album_ids: list[str],
    collecting: bool,
) -> tuple[int, int]:
    """Applies "getting it myself" to each album with the single-album logic; returns (updated, skipped as excluded)."""
    done = 0
    excluded = 0
    deadline = time.monotonic() + BULK_HYDRATE_DEADLINE_SECONDS
    for index, alb_id in enumerate(album_ids):
        hydrate = index < BULK_HYDRATE_LIMIT and time.monotonic() < deadline
        try:
            if _apply_collecting(db, enricher, discovery, alb_id, collecting, hydrate=hydrate, deadline=deadline):
                done += 1
        except HTTPException as exc:
            if exc.status_code != status.HTTP_409_CONFLICT:
                raise
            excluded += 1
    return done, excluded


def _bulk_edit_native(
    db: Database,
    body: AlbumBulkEditRequest,
    target_ids: list[str],
    enricher: MbidEnricherClient,
    discovery: DiscoveryClient,
) -> dict[str, Any]:
    """Native monitored / physical part of the bulk edit."""
    skipped_excluded = 0
    if body.monitored is None:
        if body.physical_formats is None and body.physical_plan is None:
            return {"albums_updated": 0}
        return _bulk_physical_response(*_apply_bulk_physical(db, target_ids, body, enricher, discovery))
    if body.monitored:
        target_ids, skipped_excluded = _filter_excluded_albums(db, target_ids)
        deadline = time.monotonic() + BULK_HYDRATE_DEADLINE_SECONDS
        for alb_id in target_ids[:BULK_HYDRATE_LIMIT]:
            if time.monotonic() >= deadline:
                break
            hydrate_album_tracks(db, enricher, alb_id, deadline=deadline)

    updated_count = db.bulk_set_albums_monitored(target_ids, body.monitored, by_hand=True) if target_ids else 0
    if body.monitored and updated_count > 0:
        _monitor_parent_artists_for_albums(db, target_ids)
    if body.physical_formats is not None or body.physical_plan is not None:
        _apply_bulk_physical(db, target_ids, body, enricher, discovery)
    res_albums: dict[str, Any] = {"albums_updated": updated_count}
    if skipped_excluded > 0:
        res_albums["skipped_excluded"] = skipped_excluded
    return res_albums

def _search_wanted_for_albums(db: Database, album_ids: list[str], admin: dict[str, Any]) -> dict[str, Any]:
    """Queues the same search Wanted's "Search selected" runs for every wanted song on the albums."""
    track_ids = db.wanted_track_ids_for_albums(album_ids)
    if not track_ids and len(album_ids) == 1 and db.wanted_track_ids_for_albums(album_ids, released_only=False):
        return {"success": True, "message": "This album isn't out yet, so it isn't searched."}
    if not track_ids:
        return {"success": True, "message": "Nothing on this album is wanted" if len(album_ids) == 1 else "Nothing on these albums is wanted"}
    result = backlog_worker.queue_wanted_search(
        db, db.list_wanted_search_targets(track_ids=track_ids), actor_user_id=actor_id(admin)
    )
    queued = int(result.get("queued") or 0)
    message = result.get("message")
    if not message:
        message = f"Searching for {queued} song{'' if queued == 1 else 's'}" if queued else "Nothing was queued"
    return {"success": True, "message": message}


@router.post("/albums/search", dependencies=[Depends(require_core_tier), Depends(native_only), Depends(track_admin_actor)], response_model=CommandResponse, response_model_exclude_unset=True)
def search_albums(
    body: AlbumSearchBulkRequest,
    db: Database = Depends(get_db),
    _admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    """Searches for the wanted songs on all the selected albums in one batch (native mode)."""
    return _search_wanted_for_albums(db, list(body.album_ids), _admin)


@router.post("/albums/bulk-exclude", dependencies=[Depends(require_core_tier), Depends(native_only), Depends(track_admin_actor)], response_model=AlbumsExcludedResponse, response_model_exclude_unset=True)
def bulk_exclude_albums(
    body: AlbumBulkExcludeRequest,
    db: Database = Depends(get_db),
    _admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    """Excludes many albums like the single exclusion does (and unmonitors them); already-excluded ones are skipped."""
    ids = list(dict.fromkeys(body.album_ids))
    known = [i for i in ids if db.get_library_album(i) is not None]
    allowed, _already = _filter_excluded_albums(db, known) if known else ([], 0)
    for album_id in allowed:
        create_exclusion_row(
            db, ExclusionCreate(library_album_id=album_id, reason=body.reason), _admin.get("username")
        )
    return {"excluded": len(allowed), "skipped": len(ids) - len(allowed)}


@router.post("/albums/{album_id}/search", dependencies=[Depends(require_core_tier), Depends(track_admin_actor)], response_model=CommandResponse, response_model_exclude_unset=True)
def search_album(
    album_id: str,
    db: Database = Depends(get_db),
    client: Optional[LidarrClient] = Depends(get_lidarr_client),
    _admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    """Searches for the album: Lidarr runs its own search, native queues the album's wanted songs."""
    if not _is_lidarr(db):
        if db.get_library_album(album_id) is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Album not found")
        result = _search_wanted_for_albums(db, [album_id], _admin)
        note_fix_started(
            db,
            actor_id(_admin),
            album_id=album_id,
            text="Admin searched for a replacement.",
        )
        return result
    numeric = lidarr_numeric_id(album_id, "Album")
    lidarr = require_lidarr(client)
    _lidarr_mutation(db, lambda: lidarr_library.search_album(lidarr, numeric), "Album")
    note_fix_started(
        db,
        actor_id(_admin),
        album_id=album_id,
        text="Admin searched for a replacement.",
    )
    return {"success": True, "message": "Search queued in Lidarr"}

@router.delete("/albums/{album_id}", dependencies=[Depends(require_core_tier), Depends(native_only), Depends(track_admin_actor)], response_model=SuccessResponse, response_model_exclude_unset=True)
def delete_album(
    album_id: str,
    delete_files: bool = Query(False),
    db: Database = Depends(get_db),
    _admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    """Deletes an album and cascades to child tracks and files. Optionally moves their files to the recycle bin."""
    album = db.get_library_album(album_id)
    if album is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Album not found")

    if delete_files:
        tracks = db.list_library_tracks(album_id=album_id, limit=10000)
        for t in tracks:
            for f in db.list_library_files_for_track(t["id"]):
                if f.get("file_path"):
                    _unlink_library_file(db, f)

    db.mark_requests_files_deleted_for_albums([album_id], cascade_tracks=True)
    success = db.delete_library_album(album_id)
    return {"success": success}


class AlbumDeleteFilesRequest(BaseModel):
    file_ids: Optional[list[str]] = Field(default=None, max_length=2000)
    unmonitor: bool = False


def _unmonitor_tracks(db: Database, album_id: str, track_ids: set[str]) -> int:
    """Unmonitors the given tracks, and the album once none of its tracks is monitored. Returns the track count."""
    unmonitored_tracks: list[str] = []
    for tid in sorted(track_ids):
        track = db.get_library_track(tid)
        if track is None or not track.get("monitored"):
            continue
        if db.set_track_monitored(tid, False, by_hand=True):
            unmonitored_tracks.append(tid)
    if unmonitored_tracks:
        if not any(t.get("monitored") for t in db.list_library_tracks(album_id=album_id, limit=10000)):
            db.set_album_monitored(album_id, False, cascade_tracks=False, by_hand=True)
    return len(unmonitored_tracks)


@router.post("/albums/{album_id}/delete-files", dependencies=[Depends(require_core_tier), Depends(native_only), Depends(track_admin_actor)], response_model=AlbumDeleteFilesResponse, response_model_exclude_unset=True)
def delete_album_files(
    album_id: str,
    body: Optional[AlbumDeleteFilesRequest] = Body(None),
    db: Database = Depends(get_db),
    media_client: Optional[Any] = Depends(get_media_client),
    _admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    """Moves the album's files (all, or only the ``file_ids`` given) to the recycle bin and keeps the album and tracks.

    A file that was kept on disk (outside the library, in a download client's folder, ...) keeps its record and is
    listed in ``kept`` with the reason. Ids that are not files of this album are ignored and counted in ``skipped``.
    With ``unmonitor`` the tracks whose file was deleted are unmonitored (and the album too once none is left).
    """
    album = db.get_library_album(album_id)
    if album is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Album not found")

    wanted = set(body.file_ids) if body is not None and body.file_ids is not None else None
    deleted = 0
    kept: list[dict[str, str]] = []
    folders: set[str] = set()
    seen: set[str] = set()
    deleted_tracks: set[str] = set()
    for t in db.list_library_tracks(album_id=album_id, limit=10000):
        for f in db.list_library_files_for_track(t["id"]):
            fid = str(f["id"])
            seen.add(fid)
            if wanted is not None and fid not in wanted:
                continue
            if not f.get("file_path"):
                continue
            reason = _unlink_library_file(db, f)
            if reason is None:
                db.delete_library_file(fid)
                deleted += 1
                deleted_tracks.add(str(t["id"]))
                folders.add(str(Path(str(f["file_path"])).parent))
            else:
                kept.append({"path": str(f["file_path"]), "reason": reason})

    skipped = len(wanted - seen) if wanted is not None else 0
    if deleted:
        request_library_refresh(as_media_server(media_client), reason="album files deleted", paths=sorted(folders), db=db)
    unmonitored = _unmonitor_tracks(db, album_id, deleted_tracks) if body is not None and body.unmonitor else 0
    if deleted_tracks:
        album_tracks = db.list_library_tracks(album_id=album_id, limit=10000)
        tracks_with_files = {
            str(t["id"])
            for t in album_tracks
            if db.list_library_files_for_track(str(t["id"]))
        }
        unmonitored_deleted = [
            str(t["id"])
            for t in album_tracks
            if str(t["id"]) in deleted_tracks and not t.get("monitored") and str(t["id"]) not in tracks_with_files
        ]
        if unmonitored_deleted:
            db.mark_requests_files_deleted_for_tracks(unmonitored_deleted)
        if not tracks_with_files and not any(t.get("monitored") for t in album_tracks):
            db.mark_requests_files_deleted_for_albums([album_id], cascade_tracks=False)
    return {"deleted": deleted, "kept": kept, "skipped": skipped, "unmonitored": unmonitored}


@router.get(
    "/musicbrainz/unlinked",
    dependencies=[Depends(require_core_tier), Depends(native_only), Depends(track_admin_actor)],
    response_model=MbUnlinkedPage,
    response_model_exclude_unset=True,
)
def list_musicbrainz_unlinked(
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    kind: Optional[str] = Query(None),
    db: Database = Depends(get_db),
    _admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    """Lists albums without a MusicBrainz release link."""
    items, total = db.list_albums_without_mb_release(page=page, page_size=page_size, kind=kind)
    return {"items": items, "total": total, "page": page, "page_size": page_size}


@router.get(
    "/musicbrainz/suggestions",
    dependencies=[Depends(require_core_tier), Depends(native_only), Depends(track_admin_actor)],
    response_model=StoredMatchSuggestionsPage,
)
def list_stored_match_suggestions(
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    db: Database = Depends(get_db),
    _admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    """Lists the unsure matches Self-Heal stored for bulk review, most confident first."""
    items, total = db.list_match_suggestions(
        page=page, page_size=page_size, min_confidence=MIN_SUGGEST_CONFIDENCE
    )
    return {"items": items, "total": total, "page": page, "page_size": page_size}


def _album_file_ids(db: Database, album_id: str) -> list[str]:
    """Returns current library file IDs belonging to ``album_id``."""
    try:
        with db.reader() as conn:
            rows = conn.execute(
                "SELECT f.id FROM library_files f "
                "JOIN library_tracks t ON t.id = f.track_id "
                "WHERE t.album_id = ?",
                (str(album_id),),
            ).fetchall()
        return [str(row[0]) for row in rows if row[0]]
    except sqlite3.Error as exc:
        logger.warning("Could not collect file IDs for album %s before match: %s", album_id, safe_exc(exc))
        return []


@router.post(
    "/musicbrainz/suggestions/apply",
    dependencies=[Depends(require_core_tier), Depends(native_only), Depends(track_admin_actor)],
    response_model=StoredMatchApplyResponse,
)
def apply_stored_match_suggestions(
    body: StoredMatchApplyRequest,
    db: Database = Depends(get_db),
    enricher: MbidEnricherClient = Depends(get_mbid_enricher),
    plex_client: Optional[Any] = Depends(get_media_client),
    _admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    """Applies the stored suggestion of each chosen album and retags applied files in the background."""
    source_files_by_album = {str(aid): _album_file_ids(db, str(aid)) for aid in body.album_ids}
    results = match_suggestions.apply_stored_suggestions(db, enricher, body.album_ids)
    retag_ids: list[str] = []
    for entry in results:
        if entry.get("status") != "applied":
            continue
        aid = str(entry.get("album_id") or "")
        retag_ids.extend(source_files_by_album.get(aid, []))
    unique_ids = list(dict.fromkeys(retag_ids))
    if unique_ids:
        retag_files_in_background(db, unique_ids, plex_client=plex_client)
    return {"results": results}


@router.get(
    "/musicbrainz/unlinked/{album_id}/suggestions",
    dependencies=[Depends(require_core_tier), Depends(native_only), Depends(track_admin_actor)],
    response_model=MatchSuggestionsResponse,
)
def get_unlinked_album_suggestions(
    album_id: str,
    db: Database = Depends(get_db),
    enricher: MbidEnricherClient = Depends(get_mbid_enricher),
    _admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    """Suggests MusicBrainz release groups an unlinked album could be (read only)."""
    if db.get_library_album(album_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Album not found")
    return match_suggestions.suggest_matches(db, enricher, album_id)


@router.post(
    "/musicbrainz/unlinked/{album_id}/apply",
    dependencies=[Depends(require_core_tier), Depends(native_only), Depends(track_admin_actor)],
    response_model=MatchApplyResponse,
)
def apply_unlinked_album_match(
    album_id: str,
    body: MatchApplyRequest,
    db: Database = Depends(get_db),
    enricher: MbidEnricherClient = Depends(get_mbid_enricher),
    plex_client: Optional[Any] = Depends(get_media_client),
    _admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    """Links an unlinked album to the release group the admin picked and retags its files in the background."""
    album = db.get_library_album(album_id)
    if album is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Album not found")
    if str(album.get("mb_release_group_id") or "").strip():
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Album already has a MusicBrainz release group")
    source_file_ids = _album_file_ids(db, album_id)
    try:
        result = match_suggestions.apply_match(
            db, enricher, album_id, body.release_group.model_dump(), body.track_recordings
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))
    if not result.get("conflict"):
        final_album_id = str(result.get("album_id") or album_id)
        if result.get("merged") or final_album_id != str(album_id):
            retag_files_in_background(db, source_file_ids, plex_client=plex_client)
        else:
            retag_album_files_in_background(db, final_album_id, plex_client=plex_client)
    return result


@router.get(
    "/albums/{album_id}/musicbrainz-seed",
    dependencies=[Depends(require_core_tier), Depends(native_only), Depends(track_admin_actor)],
    response_model=MbReleaseSeed,
    response_model_exclude_unset=True,
)
def get_album_musicbrainz_seed(
    album_id: str,
    redirect_uri: Optional[str] = Query(None),
    db: Database = Depends(get_db),
    discovery: DiscoveryClient = Depends(get_discovery_client),
    _admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    """Builds prefilled form fields for seeding a release on MusicBrainz."""
    album = db.get_library_album(album_id)
    if album is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Album not found")

    clean_redirect: Optional[str] = None
    if redirect_uri:
        raw_uri = redirect_uri.strip()
        if len(raw_uri) <= 2048 and raw_uri.startswith(("http://", "https://")):
            clean_redirect = raw_uri

    try:
        return build_release_seed(db, discovery, album_id, redirect_uri=clean_redirect)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))


@router.post(
    "/albums/{album_id}/musicbrainz-link",
    dependencies=[Depends(require_core_tier), Depends(native_only), Depends(track_admin_actor)],
    response_model=LibraryAlbumRecord,
    response_model_exclude_unset=True,
)
def link_album_musicbrainz(
    album_id: str,
    body: MbLinkRequest,
    db: Database = Depends(get_db),
    enricher: MbidEnricherClient = Depends(get_mbid_enricher),
    plex_client: Optional[Any] = Depends(get_media_client),
    _admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    """Links an album to a MusicBrainz release MBID."""
    album = db.get_library_album(album_id)
    if album is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Album not found")

    try:
        linked = link_album_release(db, enricher, album_id, body.release_mbid)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))
    retag_album_files_in_background(db, album_id, plex_client=plex_client)
    return linked


def _edition_http_error(exc: ValueError) -> HTTPException:
    msg = str(exc)
    code = status.HTTP_404_NOT_FOUND if msg == "Album not found" else status.HTTP_422_UNPROCESSABLE_CONTENT
    return HTTPException(status_code=code, detail=msg)


@router.get(
    "/albums/{album_id}/editions",
    dependencies=[Depends(require_core_tier), Depends(native_only)],
    response_model=AlbumEditionsResponse,
    response_model_exclude_unset=True,
)
def get_album_editions(
    album_id: str,
    db: Database = Depends(get_db),
    enricher: MbidEnricherClient = Depends(get_mbid_enricher),
    _admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    """Lists MusicBrainz editions for an album, grouped by identical tracklist."""
    try:
        return album_editions_service.list_editions(db, enricher, album_id)
    except ValueError as exc:
        raise _edition_http_error(exc)


@router.get(
    "/albums/{album_id}/editions/{release_id}/preview",
    dependencies=[Depends(require_core_tier), Depends(native_only)],
    response_model=AlbumEditionPreview,
    response_model_exclude_unset=True,
)
def preview_album_edition(
    album_id: str,
    release_id: str,
    db: Database = Depends(get_db),
    enricher: MbidEnricherClient = Depends(get_mbid_enricher),
    _admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    """Previews tracklist changes for switching an album to a MusicBrainz edition."""
    try:
        return album_editions_service.preview_edition(db, enricher, album_id, release_id)
    except ValueError as exc:
        raise _edition_http_error(exc)


@router.post(
    "/albums/{album_id}/edition",
    dependencies=[Depends(require_core_tier), Depends(native_only), Depends(track_admin_actor)],
    response_model=AlbumEditionApplyResponse,
    response_model_exclude_unset=True,
)
def apply_album_edition(
    album_id: str,
    body: AlbumEditionApplyRequest,
    db: Database = Depends(get_db),
    enricher: MbidEnricherClient = Depends(get_mbid_enricher),
    plex_client: Optional[Any] = Depends(get_media_client),
    admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    """Applies a MusicBrainz edition to an album and pins it."""
    try:
        result = album_editions_service.apply_edition(
            db, enricher, album_id, body.release_id, actor_user_id=actor_id(admin)
        )
    except ValueError as exc:
        raise _edition_http_error(exc)
    matched_track_ids = result.pop("matched_track_ids", None)
    retag_album_files_in_background(
        db, album_id, plex_client=plex_client, track_ids=matched_track_ids
    )
    return result


