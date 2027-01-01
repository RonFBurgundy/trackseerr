"""Endpoints for track and file management and availability."""

import logging
import os
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status

import httpx

from trackseerr.item_history import HistoryPresenter
from trackseerr.api.dependencies import (
    actor_id,
    get_config,
    get_db,
    get_media_client,
    require_admin,
    require_core_tier,
    require_user,
    track_admin_actor,
)
from trackseerr.api.schemas.library import (
    AvailabilityAnnotateRequest,
    AvailabilityAnnotateResponse,
    AvailabilityResponse,
    ItemHistoryResponse,
    LibraryTrackRecord,
    RejectCurrentResponse,
    ServerLink,
    SuccessResponse,
    TracksUpdatedResponse,
)
from trackseerr.clients.core_client import CoreClient
from trackseerr.config import Config
from trackseerr.exclusions import annotate_exclusions, find_exclusion
from trackseerr.issue_autoclose import note_fix_started
from trackseerr.open_in_links import server_links
from trackseerr.library_availability import get_item_availability
from trackseerr.library_manager import MODE_NATIVE, ModeChanged, work_guard
from trackseerr.models import (
    UserPermission,
)
from trackseerr.release_reject import reject_current_release
from trackseerr.storage import Database


logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/tracks/{track_id}/server-links", dependencies=[Depends(require_core_tier)], response_model=list[ServerLink])
def get_track_server_links(
    track_id: str,
    db: Database = Depends(get_db),
    config: Config = Depends(get_config),
    _user: dict[str, Any] = Depends(require_user),
) -> list[dict[str, str]]:
    """Open-in links for a song on every connected media server that has it."""
    if db.get_library_track(track_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Track not found")
    return server_links(db, config, "track", track_id)

from ._shared import (native_only, _unlink_library_file, _enrich_tracks)
from .models import (TrackMonitoredRequest, TrackBulkEditRequest)

@router.get("/tracks", response_model=list[LibraryTrackRecord], response_model_exclude_unset=True)
def list_tracks(
    album_id: Optional[str] = None,
    artist_id: Optional[str] = None,
    monitored_only: bool = False,
    query: Optional[str] = None,
    limit: int = Query(200, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    db: Database = Depends(get_db),
    _admin: dict[str, Any] = Depends(require_admin),
) -> list[dict[str, Any]]:
    """Lists library tracks with optional filtering and joins linked library file details."""
    tracks = db.list_library_tracks(
        album_id=album_id,
        artist_id=artist_id,
        monitored_only=monitored_only,
        query=query,
        limit=limit,
        offset=offset,
    )
    enriched = _enrich_tracks(db, tracks)
    annotate_exclusions(db, "track", enriched)
    return enriched

@router.put("/tracks/{track_id}/monitored", dependencies=[Depends(require_core_tier), Depends(native_only), Depends(track_admin_actor)], response_model=LibraryTrackRecord, response_model_exclude_unset=True)
def set_track_monitored(
    track_id: str,
    body: TrackMonitoredRequest,
    db: Database = Depends(get_db),
    _admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    """Updates monitoring status for a single track."""
    track = db.get_library_track(track_id)
    if track is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Track not found")

    art = None
    alb = None
    if body.monitored:
        art = db.get_library_artist(track["artist_id"]) if track.get("artist_id") else None
        art_name = art["name"] if art else None
        alb = db.get_library_album(track["album_id"]) if track.get("album_id") else None
        alb_title = alb["title"] if alb else None
        hit = find_exclusion(
            db,
            artist=art_name,
            title=track.get("title"),
            album=alb_title,
            recording_mbid=track.get("mb_recording_id"),
        )
        if hit is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"{hit.describe()}. Remove the exclusion to monitor it.",
            )

    db.set_track_monitored(track_id=track_id, monitored=body.monitored, by_hand=True)
    if body.monitored:
        if alb and not alb.get("monitored"):
            db.set_album_monitored(str(alb["id"]), True, cascade_tracks=False)
        if art and not art.get("monitored"):
            db.set_artist_monitored(str(art["id"]), True, cascade_children=False)
    updated = db.get_library_track(track_id)
    if updated is None:  # deleted between the write and the read
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Track not found")
    annotate_exclusions(db, "track", [updated])
    return updated

def _filter_allowed_tracks_and_parents(
    db: Database,
    target_ids: list[str],
) -> tuple[list[str], int, set[str], set[str]]:
    """Filters out excluded tracks and collects unmonitored parent album/artist IDs for allowed tracks."""
    placeholders = ",".join("?" for _ in target_ids)
    rows = db.conn.execute(
        f"SELECT id, artist_id, album_id, title, mb_recording_id FROM library_tracks WHERE id IN ({placeholders})",
        target_ids,
    ).fetchall()
    track_map = {r["id"]: dict(r) for r in rows}
    artist_ids = {r["artist_id"] for r in track_map.values() if r.get("artist_id")}
    album_ids = {r["album_id"] for r in track_map.values() if r.get("album_id")}

    artists: dict[str, dict[str, Any]] = {}
    if artist_ids:
        a_placeholders = ",".join("?" for _ in artist_ids)
        a_rows = db.conn.execute(
            f"SELECT id, name, monitored FROM library_artists WHERE id IN ({a_placeholders})",
            list(artist_ids),
        ).fetchall()
        artists = {r["id"]: dict(r) for r in a_rows}

    albums: dict[str, dict[str, Any]] = {}
    if album_ids:
        alb_placeholders = ",".join("?" for _ in album_ids)
        alb_rows = db.conn.execute(
            f"SELECT id, title, monitored FROM library_albums WHERE id IN ({alb_placeholders})",
            list(album_ids),
        ).fetchall()
        albums = {r["id"]: dict(r) for r in alb_rows}

    allowed_ids: list[str] = []
    skipped_excluded = 0
    unmonitored_albums: set[str] = set()
    unmonitored_artists: set[str] = set()
    for tid in target_ids:
        t = track_map.get(tid)
        if not t:
            allowed_ids.append(tid)
            continue
        art = artists.get(t.get("artist_id") or "")
        alb = albums.get(t.get("album_id") or "")
        hit = find_exclusion(
            db,
            artist=art["name"] if art else None,
            title=t.get("title"),
            album=alb["title"] if alb else None,
            recording_mbid=t.get("mb_recording_id"),
        )
        if hit is not None:
            skipped_excluded += 1
        else:
            allowed_ids.append(tid)
            if alb and not alb.get("monitored"):
                unmonitored_albums.add(str(alb["id"]))
            if art and not art.get("monitored"):
                unmonitored_artists.add(str(art["id"]))
    return allowed_ids, skipped_excluded, unmonitored_albums, unmonitored_artists


@router.post("/tracks/bulk-edit", dependencies=[Depends(require_core_tier), Depends(native_only), Depends(track_admin_actor)], response_model=TracksUpdatedResponse, response_model_exclude_unset=True)
def bulk_edit_tracks(
    body: TrackBulkEditRequest,
    db: Database = Depends(get_db),
    _admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    """Sets ``monitored`` on many tracks at once (native mode only; 409 while Lidarr manages the library)."""
    if not body.track_ids:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="track_ids must not be empty")

    target_ids = list(body.track_ids)
    skipped_excluded = 0
    unmonitored_albums: set[str] = set()
    unmonitored_artists: set[str] = set()
    if body.monitored:
        target_ids, skipped_excluded, unmonitored_albums, unmonitored_artists = _filter_allowed_tracks_and_parents(
            db, target_ids
        )

    updated = db.bulk_set_tracks_monitored(target_ids, body.monitored, by_hand=True) if target_ids else 0
    if body.monitored and updated > 0:
        for alb_id in sorted(unmonitored_albums):
            db.set_album_monitored(alb_id, True, cascade_tracks=False)
        for art_id in sorted(unmonitored_artists):
            db.set_artist_monitored(art_id, True, cascade_children=False)

    res: dict[str, Any] = {"tracks_updated": updated}
    if skipped_excluded > 0:
        res["skipped_excluded"] = skipped_excluded
    return res

@router.delete("/tracks/{track_id}", dependencies=[Depends(require_core_tier), Depends(native_only), Depends(track_admin_actor)], response_model=SuccessResponse, response_model_exclude_unset=True)
def delete_track(
    track_id: str,
    delete_files: bool = Query(False),
    db: Database = Depends(get_db),
    _admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    """Deletes a library track and cascades to child files. Optionally moves its files to the recycle bin."""
    track = db.get_library_track(track_id)
    if track is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Track not found")

    if delete_files:
        for f in db.list_library_files_for_track(track_id):
            if f.get("file_path"):
                _unlink_library_file(db, f)

    success = db.delete_library_track(track_id)
    return {"success": success}

@router.delete("/files/{file_id}", dependencies=[Depends(require_core_tier), Depends(native_only), Depends(track_admin_actor)], response_model=SuccessResponse, response_model_exclude_unset=True)
def delete_file(
    file_id: str,
    delete_file_from_disk: bool = Query(True),
    db: Database = Depends(get_db),
    _admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    """Deletes a library file record and optionally moves the file to the recycle bin."""
    row = db.get_library_file(file_id)
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found")

    if delete_file_from_disk and row.get("file_path"):
        _unlink_library_file(db, row)

    success = db.delete_library_file(file_id)
    if success and row.get("track_id"):
        track_id = str(row["track_id"])
        track = db.get_library_track(track_id)
        if track is not None and not track.get("monitored"):
            db.mark_requests_files_deleted_for_tracks([track_id])
    return {"success": success}

_HISTORY_LOOKUPS: dict[str, str] = {
    "artist": "get_library_artist", "album": "get_library_album", "track": "get_library_track",
}


def _preexisting_file_origin(
    db: Database, entity: Literal["artist", "album", "track"], entity_id: str
) -> tuple[bool, Optional[str]]:
    """Checks whether ``entity`` has indexed files on disk and returns the earliest ``date_added`` if any."""
    if entity == "track":
        f = db.get_library_file_for_track(entity_id)
        if f is None:
            return False, None
        return True, f.get("date_added")
    col = "album_id" if entity == "album" else "artist_id"
    with db.reader() as conn:
        row = conn.execute(
            f"SELECT COUNT(*), MIN(lf.date_added) FROM library_tracks lt "
            f"LEFT JOIN library_files lf ON lf.track_id = lt.id "
            f"WHERE lt.{col} = ? AND lt.has_file = 1",
            (entity_id,),
        ).fetchone()
    if row is None or not row[0]:
        return False, None
    return True, row[1]


@router.get(
    "/{entity}/{entity_id}/history",
    dependencies=[Depends(require_core_tier)],
    summary="Audit trail of an artist, album or track",
    response_model=ItemHistoryResponse,
    response_model_exclude_unset=True,
)
def get_item_history(
    entity: Literal["artist", "album", "track"],
    entity_id: str,
    limit: int = Query(100, ge=1, le=500),
    before: Optional[int] = Query(None, ge=1, description="Return events older than this event id"),
    db: Database = Depends(get_db),
    user: dict[str, Any] = Depends(require_user),
) -> dict[str, Any]:
    """Where an item came from and everything that happened to it since, newest first (keyset paging on ``before``).

    Album history includes its tracks' events and artist history everything beneath the artist. Administrators see
    every detail; everyone else gets the same events with indexer, client, protocol, hashes, file paths and other
    users' identities removed. 404 when the id has neither a library row nor any history.
    """
    if getattr(db, _HISTORY_LOOKUPS[entity])(entity_id) is None and not db.has_item_events(entity, entity_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"{entity.capitalize()} not found")
    presenter = HistoryPresenter(db, user, _is_admin_principal(user))
    rows = db.list_item_events(entity, entity_id, limit=limit + 1, before_id=before)
    page = rows[:limit]
    earliest = db.earliest_item_event(entity, entity_id)
    has_files = False
    fallback_created_at: Optional[str] = None
    if earliest is None:
        has_files, fallback_created_at = _preexisting_file_origin(db, entity, entity_id)
    return {
        "entity": entity,
        "entity_id": entity_id,
        "origin": presenter.present_origin(
            earliest, has_files=has_files, fallback_created_at=fallback_created_at
        ),
        "events": [presenter.present(row) for row in page],
        "next_before": int(page[-1]["id"]) if len(rows) > limit and page else None,
    }

@router.post(
    "/{entity}/{entity_id}/reject-current",
    dependencies=[Depends(require_core_tier)],
    summary="Blocklist the release behind an album's or track's files and search for a replacement",
    response_model=RejectCurrentResponse,
    response_model_exclude_unset=True,
)
def reject_current(
    entity: Literal["album", "track"],
    entity_id: str,
    db: Database = Depends(get_db),
    admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    """Native mode only. The current files stay until the replacement imports (and records ``upgraded``).

    404 when the album/track does not exist, 409 when it has no files or Lidarr manages the library.
    """
    try:
        with work_guard(db, MODE_NATIVE):
            if entity == "album":
                if db.get_library_album(entity_id) is None:
                    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Album not found")
                track_ids = [str(t["id"]) for t in db.list_library_tracks(album_id=entity_id, limit=1000)]
            else:
                if db.get_library_track(entity_id) is None:
                    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Track not found")
                track_ids = [entity_id]
            if not any(db.list_library_files_for_track(t) for t in track_ids):
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This item has no files to reject")
            result = reject_current_release(db, entity, entity_id, actor_id(admin))
            note_fix_started(
                db,
                actor_id(admin),
                track_ids=track_ids,
                album_id=entity_id if entity == "album" else None,
                text="Admin blocklisted the current release and searched for a replacement.",
            )
            return result
    except ModeChanged as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Library manager is set to Lidarr"
        ) from exc


def _is_admin_principal(user: dict[str, Any]) -> bool:
    """True only for a real admin session or API key; gateway-forwarded principals never qualify."""
    if user.get("forwarded"):
        return False
    perms = int(user.get("permissions") if user.get("permissions") is not None else 0)
    return bool(user.get("is_admin") or perms & int(UserPermission.ADMIN))

@router.get("/availability", summary="Get library availability", response_model=AvailabilityResponse, response_model_exclude_unset=True)
def get_availability(
    artist_name: Optional[str] = Query(None),
    album_title: Optional[str] = Query(None),
    track_title: Optional[str] = Query(None),
    foreign_id: Optional[str] = Query(None),
    db: Database = Depends(get_db),
    config: Config = Depends(get_config),
    _user: dict[str, Any] = Depends(require_user),
) -> dict[str, Any]:
    """Resolves library presence and file availability. In gateway mode, forwards to Core."""
    role = (config.role or os.getenv("ROLE", "all-in-one")).lower().strip()
    if role == "gateway" and config.trackseerr_core_url:
        core_client = CoreClient(
            core_url=config.trackseerr_core_url,
            secret=config.internal_core_secret,
        )
        try:
            return core_client.get_availability(
                artist_name=artist_name,
                album_title=album_title,
                track_title=track_title,
                foreign_id=foreign_id,
                user_info=_user,
            )
        except httpx.HTTPStatusError as exc:
            try:
                err_detail = exc.response.json().get("detail", exc.response.text)
            except Exception:
                err_detail = exc.response.text
            raise HTTPException(status_code=exc.response.status_code, detail=err_detail) from exc
        except (httpx.RequestError, Exception) as exc:
            logger.error("Failed to forward availability request to Core: %s", exc)
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Unable to communicate with TrackSeerr Core engine",
            ) from exc

    avail = get_item_availability(
        db,
        artist_name=artist_name,
        album_title=album_title,
        track_title=track_title,
        foreign_id=foreign_id,
    )
    # The lookup carries internal keys (album_id, collecting) for in-process callers; expose only the schema.
    public = AvailabilityResponse.model_fields
    return {k: v for k, v in avail.items() if k in public}


@router.post(
    "/availability/annotate",
    summary="Batch-annotate discovery items with library availability and request status",
    dependencies=[Depends(require_core_tier)],
    response_model=AvailabilityAnnotateResponse,
)
def annotate_availability(
    payload: AvailabilityAnnotateRequest,
    db: Database = Depends(get_db),
    plex_client: Optional[Any] = Depends(get_media_client),
    config: Config = Depends(get_config),
    current_user: dict[str, Any] = Depends(require_user),
) -> dict[str, Any]:
    """Core-only batch annotation endpoint for gateway discovery parity."""
    role = (config.role or os.getenv("ROLE", "all-in-one")).lower().strip()
    if role == "gateway":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")

    from trackseerr.api.routes.discovery import annotate_item_statuses

    raw_items = [item.model_dump(exclude_none=True) for item in payload.items]
    annotated = annotate_item_statuses(raw_items, db=db, plex_client=plex_client, config=config, user=current_user)
    return {
        "items": [
            {
                "id": it.get("id"),
                "status": it.get("status") or "none",
                "request_id": it.get("request_id"),
                "request_status": it.get("request_status"),
                "quality": it.get("quality"),
            }
            for it in annotated
        ]
    }

