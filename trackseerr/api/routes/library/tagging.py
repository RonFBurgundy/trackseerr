"""Endpoints for token preview, batch renaming, and audio retagging."""

import logging
import os
import sqlite3
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

from fastapi import APIRouter, Depends, HTTPException, status

import httpx
from mutagen import MutagenError

from trackseerr import art_pipeline
from trackseerr.file_relink import RelinkConflict, relink_file, relink_files
from trackseerr.item_history import emit
from trackseerr.media_servers import registry
from trackseerr.redaction import redact_text, safe_exc
from trackseerr.import_files import (
    prepare_file_for_tagging,
    safe_atomic_move,
    _is_safe_cover_url,
)
from trackseerr.api.dependencies import (
    get_db,
    get_media_client,
    require_admin,
    require_core_tier,
    track_admin_actor,
)
from trackseerr.api.response_models import UtcJSONResponse
from trackseerr.api.schemas.system import TaskActionResult
from trackseerr.api.schemas.library import (
    AcoustidContributionsResponse,
    RenameApplyResponse,
    RenamePreviewItem,
    RenamePreviewResponse,
    RenameRelinkBatchResponse,
    RenameRelinkBatchResult,
    RenameRelinkConflictResponse,
    RenameRelinkFile,
    RenameRelinkResponse,
    RenameSafetyResponse,
    RenameVerifyStatus,
    RetagApplyResponse,
    RetagPreviewItem,
)
from trackseerr.media_servers import as_media_server
from trackseerr.media_servers.refresh_scheduler import request_library_refresh
from trackseerr.library import (
    _extract_year,
    normalize_tag_date,
    embed_album_artwork,
    find_folder_art,
    inspect_audio_file,
    resolve_collision,
    write_audio_tags,
)
from trackseerr.read_only import is_read_only, log_blocked
from trackseerr.retag_policy import (
    VERDICT_EDITION,
    VERDICT_REVIEW,
    VERDICT_SAFE,
    VERDICT_UNCONFIRMED,
    _field_class,
    _text,
    classify_retag,
)
from trackseerr.tag_profile import id3_version_for
from trackseerr.tag_recipe import (
    catalog_tags,
    keep_credited_artist_names,
    resolve_album_artist,
    resolve_album_artist_mbid,
    resolve_track_credit,
)
from trackseerr.job_tracker import track_job
from trackseerr.task_manager import TRIGGER_MANUAL, record_task_run
from trackseerr.naming import build_track_path
from trackseerr.artist_folders import resolve_artist_folder
from trackseerr.rename_reasons import (
    AUDIO_MISMATCH,
    COLLISION,
    COPY_SUFFIX,
    SAME_SONG as SAME_SONG_REASON,
    VERIFIED as VERIFIED_REASON,
    classify_rename,
    flag_collisions,
    is_cosmetic_only,
    is_default_selected,
)
from trackseerr.rename_verification import (
    MISMATCH,
    SAME_SONG,
    VERIFIED,
    get_verification_status,
    start_verification,
    verdict_for,
)
from trackseerr.mb_metadata_store import get_shared_enricher
from trackseerr.storage import Database


logger = logging.getLogger(__name__)

router = APIRouter()

from ._shared import (validate_media_path, native_only, _album_total_discs, _album_owned_discs)
from .models import (RenamePreviewRequest, RenameApplyRequest, RenameVerifyRequest, RenameRelinkRequest, RenameRelinkBatchRequest, RetagPreviewRequest, RetagApplyRequest)

_ART_STEMS = ("cover", "folder", "front")
_ART_EXTS = (".jpg", ".jpeg", ".png", ".webp")
_RENAME_PAGE_SIZE = 1000


def _cached_artist_folder(
    db: Database,
    artist: dict[str, Any],
    media_settings: dict[str, Any],
    caches: dict[str, dict[Any, Any]],
) -> Optional[str]:
    """Resolves and memoises the artist folder name in caches["artist_folders"]."""
    folders = caches.setdefault("artist_folders", {})
    art_id = artist.get("id") or artist.get("name")
    if art_id not in folders:
        folders[art_id] = resolve_artist_folder(db, artist, media_settings)
    return folders[art_id]


def _rename_meta(
    db: Database,
    track: dict[str, Any],
    album: dict[str, Any],
    artist: dict[str, Any],
    f: dict[str, Any],
    current_path: str,
    caches: dict[str, dict[Any, Any]],
    media_settings: dict[str, Any],
) -> dict[str, Any]:
    """Builds the naming-template metadata for a track's file; discs totals are memoised per album in ``caches``.

    An artist whose folder already exists keeps it (unless ``rename_artist_folders`` is on).
    """
    alb_id = track["album_id"]
    discs = caches.setdefault("discs", {})
    if alb_id not in discs:
        discs[alb_id] = _album_owned_discs(db, alb_id)
    credits_memo = caches.setdefault("credits", {})
    if alb_id not in credits_memo:
        try:
            credits_memo[alb_id] = db.list_track_artists_for_album(alb_id)
        except sqlite3.Error as exc:
            logger.warning("Listing artist credits for album %s failed: %s", alb_id, exc)
            credits_memo[alb_id] = {}
    return {
        "artist": artist["name"],
        "album_artist": artist["name"],
        "artist_folder": _cached_artist_folder(db, artist, media_settings, caches),
        "album": album["title"],
        "title": track["title"],
        "track_number": track["track_number"],
        "disc_number": track["disc_number"],
        "total_discs": discs[alb_id],
        "year": album.get("year"),
        "release_year": album.get("year"),
        "codec": f.get("codec"),
        "bitrate": f.get("bitrate"),
        "sample_rate": f.get("sample_rate"),
        "bits_per_sample": f.get("bits_per_sample"),
        "quality_full": f.get("quality_name"),
        "file_path": current_path,
        "extension": Path(current_path).suffix,
        "track_credits": credits_memo[alb_id].get(str(track["id"]), []),
    }


def _cached_row(
    cache: dict[Any, Any], key: Any, loader: Any
) -> Optional[dict[str, Any]]:
    """Returns a memoised row for ``key``, loading it once (misses are not cached)."""
    if key not in cache:
        row = loader(key)
        if row:
            cache[key] = row
    return cache.get(key)


def _proposed_move(
    db: Database,
    t: dict[str, Any],
    f: dict[str, Any],
    album: dict[str, Any],
    artist: dict[str, Any],
    media_settings: dict[str, Any],
    caches: dict[str, dict[Any, Any]],
) -> tuple[str, list[str]]:
    """(proposed path, reason codes) for moving a track's file to its template-rendered destination."""
    current_path = f["file_path"]
    meta = _rename_meta(db, t, album, artist, f, current_path, caches, media_settings)
    proposed_path = build_track_path(meta, media_settings)
    reasons = classify_rename(
        _root_relative(current_path, media_settings), _root_relative(proposed_path, media_settings)
    )
    return proposed_path, reasons


def _is_cosmetic_move(
    db: Database, track: dict[str, Any], f: dict[str, Any], media_settings: dict[str, Any]
) -> bool:
    """True when the file's rename only drops a copy number or stray spaces."""
    album = db.get_library_album(track["album_id"])
    if not album:
        return False
    artist = db.get_library_artist(album["artist_id"])
    if not artist:
        return False
    _, reasons = _proposed_move(db, track, f, album, artist, media_settings, {})
    return is_cosmetic_only(reasons)


def _same_file(a: str, b: str) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError as exc:
        logger.debug("samefile check failed for %s vs %s: %s", a, b, exc)
        return False


def _preview_row(
    db: Database,
    t: dict[str, Any],
    f: Optional[dict[str, Any]],
    media_settings: dict[str, Any],
    caches: dict[str, dict[Any, Any]],
) -> Optional[dict[str, Any]]:
    """Builds one rename-preview row for a track's file, or None when it has no file or no catalog artist/album."""
    if not f:
        return None
    current_path = f.get("file_path")
    if not current_path:
        return None
    album = _cached_row(caches.setdefault("albums", {}), t["album_id"], db.get_library_album)
    if not album:
        return None
    artist = _cached_row(caches.setdefault("artists", {}), album["artist_id"], db.get_library_artist)
    if not artist:
        return None
    proposed_path, reasons = _proposed_move(db, t, f, album, artist, media_settings, caches)
    return {
        "file_id": f["id"],
        "track_id": t["id"],
        "current_path": current_path,
        "proposed_path": proposed_path,
        "needs_rename": os.path.normpath(current_path) != os.path.normpath(proposed_path),
        "reasons": reasons,
        "default_selected": is_default_selected(reasons),
    }


def _root_relative(path: str, media_settings: dict[str, Any]) -> str:
    """``path`` relative to the library root; a path outside the root keeps its absolute segments."""
    norm = os.path.normpath(path)
    root = os.path.normpath(str(media_settings.get("root_folder_path") or "/music"))
    try:
        return str(Path(norm).relative_to(root))
    except ValueError:
        return norm.lstrip("/")


def _flag_collisions(rows: list[dict[str, Any]]) -> None:
    """Adds the ``collision`` reason (and clears ``default_selected``) on rows that share a proposed path."""
    flags = flag_collisions([os.path.normpath(r["proposed_path"]) for r in rows])
    for row, collides in zip(rows, flags):
        if not collides and COPY_SUFFIX in row["reasons"]:
            target = row["proposed_path"]
            collides = os.path.exists(target) and not _same_file(row["current_path"], target)
        if collides:
            row["reasons"] = [*row["reasons"], COLLISION]
            row["default_selected"] = False


def _attach_verification(db: Database, rows: list[dict[str, Any]]) -> None:
    """Adds the cached AcoustID verdict to rows that have a current cache entry, and adjusts reasons/selection."""
    cached = db.get_file_fingerprints([r["file_id"] for r in rows])
    for row in rows:
        fp_row = cached.get(row["file_id"])
        track = db.get_library_track(row["track_id"]) if fp_row else None
        if not fp_row or not track:
            continue
        size_bytes = row.get("size_bytes")
        if size_bytes is None:
            file_row = db.get_library_file(row["file_id"])
            size_bytes = file_row.get("size_bytes") if file_row else None
        verdict = verdict_for(db, fp_row, track, row["current_path"], current_size=size_bytes)
        if verdict is None:
            continue
        row["verification"] = verdict
        if verdict["status"] == VERIFIED:
            row["reasons"] = [*row["reasons"], VERIFIED_REASON]
            row["default_selected"] = COLLISION not in row["reasons"]
        elif verdict["status"] == SAME_SONG:
            row["reasons"] = [*row["reasons"], SAME_SONG_REASON]
        elif verdict["status"] == MISMATCH:
            cosmetic = is_cosmetic_only(row["reasons"]) and COLLISION not in row["reasons"]
            row["reasons"] = [*row["reasons"], AUDIO_MISMATCH]
            if not cosmetic:
                row["default_selected"] = False


def _preview_targeted_files(
    db: Database,
    file_ids: list[str],
    media_settings: dict[str, Any],
    caches: dict[str, dict[Any, Any]],
) -> list[dict[str, Any]]:
    """Builds preview rows for a specific list of file IDs, including rows that no longer need a rename."""
    rows: list[dict[str, Any]] = []
    for fid in file_ids:
        f = db.get_library_file(fid)
        if not f:
            continue
        track_id = f.get("track_id")
        t = db.get_library_track(str(track_id)) if track_id else None
        if not t:
            continue
        row = _preview_row(db, t, f, media_settings, caches)
        if row:
            rows.append(row)
    return rows


@router.post("/rename/preview", dependencies=[Depends(require_core_tier), Depends(native_only), Depends(track_admin_actor)], response_model=RenamePreviewResponse, response_model_exclude_unset=True)
def rename_preview(
    body: Optional[RenamePreviewRequest] = None,
    db: Database = Depends(get_db),
    _admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    """Previews proposed file path changes from the naming templates.

    Targeted file_ids scope returns rows only for those files, including ones already in place, with total = len(items)
    and truncated = False. Album/artist scope returns up to ``limit`` tracks, including ones already in place, along with
    the total track count and whether the results were truncated. Library-wide scope scans the whole library and returns
    only files that need a move (up to ``limit``), reporting the true total count of files needing a rename and whether
    the results were truncated.
    """
    req = body or RenamePreviewRequest()
    limit = req.limit or 200
    media_settings = db.get_media_management_settings()
    caches: dict[str, dict[Any, Any]] = {}

    target_file_ids = req.file_ids
    if target_file_ids is None and req.track_id:
        track_file = db.get_library_file_for_track(req.track_id)
        target_file_ids = [str(track_file["id"])] if track_file else []

    if target_file_ids is not None:
        preview_diffs = _preview_targeted_files(db, target_file_ids, media_settings, caches)
        _flag_collisions(preview_diffs)
        _attach_verification(db, preview_diffs)
        return {"items": preview_diffs, "total": len(preview_diffs), "truncated": False}

    preview_diffs = []

    if req.album_id or req.artist_id:
        if req.album_id:
            tracks = db.list_library_tracks(album_id=req.album_id, limit=limit)
        else:
            tracks = db.list_library_tracks(artist_id=req.artist_id, limit=limit)
        for t in tracks:
            row = _preview_row(db, t, db.get_library_file_for_track(t["id"]), media_settings, caches)
            if row:
                preview_diffs.append(row)
        _flag_collisions(preview_diffs)
        _attach_verification(db, preview_diffs)
        total = len(tracks)
        truncated = len(tracks) >= limit
        return {"items": preview_diffs, "total": total, "truncated": truncated}

    preview_diffs, total = _scan_library_rename_rows(db, limit=limit)
    return {"items": preview_diffs, "total": total, "truncated": total > len(preview_diffs)}


def _scan_library_rename_rows(
    db: Database, limit: Optional[int] = None
) -> tuple[list[dict[str, Any]], int]:
    """Scans the whole library for files needing a rename, returning (rows up to limit, total count)."""
    media_settings = db.get_media_management_settings()
    caches: dict[str, dict[Any, Any]] = {}
    rows: list[dict[str, Any]] = []
    total = 0
    for t, f in db.iter_library_files_for_rename(_RENAME_PAGE_SIZE):
        row = _preview_row(db, t, f, media_settings, caches)
        if row and row["needs_rename"]:
            total += 1
            if limit is None or len(rows) < limit:
                rows.append(row)
    _flag_collisions(rows)
    _attach_verification(db, rows)
    return rows, total


def safe_rename_file_ids(db: Database) -> list[str]:
    """Library-wide scan returning file IDs that need a rename and are marked safe (default_selected)."""
    rows, _ = _scan_library_rename_rows(db)
    return [str(r["file_id"]) for r in rows if r.get("default_selected")]



_NO_KEY_MESSAGE = "Set an AcoustID API key in Settings → Media Management first"


@router.post("/rename/verify", dependencies=[Depends(require_core_tier), Depends(native_only), Depends(track_admin_actor)], response_model=RenameVerifyStatus)
def rename_verify(
    body: RenameVerifyRequest,
    db: Database = Depends(get_db),
    _admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    """Starts a background AcoustID check of the given library files against the tracks they are linked to."""
    key = str(db.get_media_management_settings().get("acoustid_api_key") or "").strip()
    if not key:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=_NO_KEY_MESSAGE)
    if not body.file_ids:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No files selected to verify")
    if not start_verification(db, body.file_ids, key):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="A verification is already running")
    return {**get_verification_status(), "api_key_set": True}


@router.get("/rename/verify/status", dependencies=[Depends(require_core_tier), Depends(native_only), Depends(track_admin_actor)], response_model=RenameVerifyStatus)
def rename_verify_status(
    db: Database = Depends(get_db),
    _admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    """Reports the progress of the current or last AcoustID verification run."""
    key = str(db.get_media_management_settings().get("acoustid_api_key") or "").strip()
    return {**get_verification_status(), "api_key_set": bool(key)}


@router.get(
    "/acoustid/contributions",
    dependencies=[Depends(require_core_tier), Depends(native_only), Depends(track_admin_actor)],
    response_model=AcoustidContributionsResponse,
)
def acoustid_contributions(
    db: Database = Depends(get_db),
    _admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    """Summary of AcoustID fingerprint contribution submissions and user-key configuration."""
    user_key = str(db.get_media_management_settings().get("acoustid_user_key") or "").strip()
    return {
        "counts": db.count_acoustid_submissions(),
        "has_user_key": bool(user_key),
    }


@router.get("/rename/safety", dependencies=[Depends(require_core_tier), Depends(native_only), Depends(track_admin_actor)], response_model=RenameSafetyResponse)
def rename_safety(
    plex_client: Optional[Any] = Depends(get_media_client),
    _admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    """Reports warnings about media-server settings that could drop play history or ratings during a rename."""
    if registry.is_installed():
        from trackseerr.media_servers.base import MediaServerError

        servers = registry.media_servers(registry.ROLE_REFRESH)
        multi = len(servers) > 1
        warnings: list[str] = []
        for rec, adapter in servers:
            try:
                server_warnings = adapter.rename_warnings()
            except MediaServerError as e:
                logger.warning("Failed to check rename safety for %s: %s", rec.name, safe_exc(e))
                continue
            if multi:
                warnings.extend(f"{rec.name}: {w}" for w in server_warnings)
            else:
                warnings.extend(server_warnings)
        return {"warnings": warnings}

    server = as_media_server(plex_client)
    warnings = server.rename_warnings() if server else []
    return {"warnings": warnings}


@router.post(
    "/rename/relink",
    dependencies=[Depends(require_core_tier), Depends(native_only), Depends(track_admin_actor)],
    response_model=RenameRelinkResponse,
    responses={409: {"model": RenameRelinkConflictResponse}},
)
def rename_relink(
    body: RenameRelinkRequest,
    db: Database = Depends(get_db),
    plex_client: Optional[Any] = Depends(get_media_client),
    _admin: dict[str, Any] = Depends(require_admin),
) -> Any:
    """Relinks a file to the track its audio really is; a target that already has a file needs a ``conflict`` choice."""
    try:
        result = relink_file(db, body.file_id, body.target_track_id, body.conflict)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except RelinkConflict as exc:
        fields = RenameRelinkFile.model_fields
        return UtcJSONResponse(status_code=status.HTTP_409_CONFLICT, content={
            "detail": "The right track already has a file \u2014 choose which to keep",
            "existing": {k: exc.existing.get(k) for k in fields},
            "incoming": {k: exc.incoming.get(k) for k in fields},
        })
    except OSError as exc:
        logger.error("Relink of %s failed: %s", body.file_id, safe_exc(exc))
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=redact_text(str(exc)))
    if result.get("action") == "relinked":
        retag_files_in_background(db, [body.file_id], plex_client=plex_client)
    return result


@router.post(
    "/rename/relink/batch",
    dependencies=[Depends(require_core_tier), Depends(native_only), Depends(track_admin_actor)],
    response_model=RenameRelinkBatchResponse,
)
def rename_relink_batch(
    body: RenameRelinkBatchRequest,
    db: Database = Depends(get_db),
    plex_client: Optional[Any] = Depends(get_media_client),
    _admin: dict[str, Any] = Depends(require_admin),
) -> Any:
    """Batch-relinks up to 500 files to their target tracks."""
    result = relink_files(db, body.items, body.conflict)
    relinked_ids = [
        str(entry["file_id"])
        for entry in result.get("results", [])
        if entry.get("status") == "relinked" and entry.get("file_id")
    ]
    if relinked_ids:
        retag_files_in_background(db, relinked_ids, plex_client=plex_client)
    return result


def _is_art_file(p: Path) -> bool:
    return p.is_file() and p.stem.lower() in _ART_STEMS and p.suffix.lower() in _ART_EXTS


def _tidy_old_folder(old_parent: Path, new_parent: Path, root_dir: Path) -> None:
    """After a move, carries lone album artwork to the new folder and removes emptied folders under the root.

    Only moves artwork (never overwrites, never deletes files) and only rmdirs empty directories strictly
    inside ``root_dir``.
    """
    try:
        if old_parent == new_parent or not old_parent.is_dir():
            return
        entries = list(old_parent.iterdir())
        if entries and all(_is_art_file(e) for e in entries):
            for art in entries:
                dest = new_parent / art.name
                if dest.exists() or any(
                    sib.name.lower() == art.name.lower() for sib in new_parent.iterdir()
                ):
                    continue
                safe_atomic_move(art, dest)
        if root_dir not in old_parent.parents or any(old_parent.iterdir()):
            return
        old_parent.rmdir()
        grandparent = old_parent.parent
        if grandparent != root_dir and root_dir in grandparent.parents and not any(grandparent.iterdir()):
            grandparent.rmdir()
    except OSError as exc:
        logger.debug("Could not tidy old folder %s: %s", old_parent, exc)


def _mismatch_block(db: Database, fid: str, track: dict[str, Any], current_path_str: str) -> Optional[str]:
    """An error message when the cached AcoustID verdict says the file's audio is not the track it is linked to."""
    file_row = db.get_library_file(fid)
    verdict = verdict_for(
        db,
        db.get_file_fingerprint(fid),
        track,
        current_path_str,
        current_size=file_row.get("size_bytes") if file_row else None,
    )
    if not verdict or verdict["status"] != MISMATCH:
        return None
    actual = verdict.get("actual_title") or "a different track"
    return (
        f"Skipped '{Path(current_path_str).name}': the audio is {actual}, "
        f"not '{track.get('title')}' — fix the file link first"
    )


def rename_library_file(
    db: Any,
    f: dict[str, Any],
    track: dict[str, Any],
    media_settings: dict[str, Any],
    root_dir: Path | str,
) -> Optional[Path]:
    """Applies standard template rename to a library file row.

    Returns the new Path, or None if already in place.
    Raises ValueError if album or artist is missing.
    """
    album = db.get_library_album(track["album_id"])
    artist = db.get_library_artist(album["artist_id"]) if album else None
    if not album or not artist:
        raise ValueError(f"Album or artist not found for track '{track['id']}'")

    current_path = Path(f["file_path"])
    meta = _rename_meta(db, track, album, artist, f, str(current_path), {}, media_settings)
    proposed = build_track_path(meta, media_settings)
    validate_media_path(proposed, db=db)

    if current_path.resolve() == Path(proposed).resolve():
        return None  # Already matches target format

    target_path = resolve_collision(proposed, own_path=current_path)
    if current_path.resolve() == target_path.resolve():
        return None  # Already at resolved target path

    old_parent = current_path.parent
    new_path = safe_atomic_move(current_path, target_path)

    root_dir_path = Path(root_dir)
    try:
        rel_path = str(new_path.relative_to(root_dir_path))
    except ValueError:
        rel_path = new_path.name

    db.upsert_library_file({
        "id": f["id"],
        "track_id": f["track_id"],
        "file_path": str(new_path),
        "relative_path": rel_path,
        "codec": f.get("codec"),
        "bitrate": f.get("bitrate"),
        "sample_rate": f.get("sample_rate"),
        "bits_per_sample": f.get("bits_per_sample"),
        "quality_name": f.get("quality_name"),
        "size_bytes": new_path.stat().st_size if new_path.exists() else f.get("size_bytes", 0),
        "cutoff_met": f.get("cutoff_met", True),
    })
    with db._lock:
        db.conn.execute(
            "UPDATE file_fingerprints SET file_path = ? WHERE file_id = ?",
            (str(new_path), str(f["id"])),
        )
        db.conn.commit()
    emit(
        db,
        "renamed" if new_path.parent == old_parent else "moved",
        track_id=str(f["track_id"]),
        message=f"{current_path.name} -> {new_path.name}",
        details={"from": str(current_path), "to": str(new_path)},
    )
    return new_path


def apply_renames(db: Database, file_ids: list[str], media_server: Any = None) -> dict[str, Any]:
    """Applies template renames to ``file_ids``, skipping mismatches and refreshing ``media_server``."""
    renamed_count = 0
    blocked_count = 0
    errors: list[str] = []

    media_settings = db.get_media_management_settings()
    root_folder_str = media_settings.get("root_folder_path") or "/music"
    root_dir = Path(root_folder_str).resolve()
    renamed_paths: list[str] = []

    for fid in file_ids:
        f = db.get_library_file(fid)
        if not f:
            errors.append(f"Library file ID '{fid}' not found")
            continue

        current_path_str = f.get("file_path")
        if not current_path_str:
            errors.append(f"Library file '{fid}' has no recorded file path")
            continue

        try:
            current_path = validate_media_path(current_path_str, db=db)
            if not current_path.exists() or not current_path.is_file():
                errors.append(f"File '{current_path_str}' does not exist on disk")
                continue

            track = db.get_library_track(f["track_id"])
            if not track:
                errors.append(f"Track '{f['track_id']}' not found for file '{fid}'")
                continue

            blocked = None if _is_cosmetic_move(db, track, f, media_settings) else _mismatch_block(
                db, fid, track, current_path_str
            )
            if blocked:
                errors.append(blocked)
                blocked_count += 1
                continue

            old_parent = current_path.parent
            try:
                new_path = rename_library_file(db, f, track, media_settings, root_dir)
            except ValueError as exc:
                logger.warning("Rename of file ID %s refused: %s", fid, safe_exc(exc, (ValueError,)))
                errors.append(str(exc))
                continue

            if new_path is None:
                continue

            renamed_count += 1
            _tidy_old_folder(old_parent, new_path.parent, root_dir)
            renamed_paths.extend([str(new_path), str(old_parent)])

        except Exception as exc:
            logger.exception("Failed to rename file ID %s: %s", fid, redact_text(str(exc)))
            errors.append(f"Could not rename file '{fid}'. See the log for details.")

    request_library_refresh(
        as_media_server(media_server),
        reason="rename",
        paths=renamed_paths,
        db=db,
    )

    return {"renamed_count": renamed_count, "errors": errors, "blocked_count": blocked_count}


@router.post("/rename/apply", dependencies=[Depends(require_core_tier), Depends(native_only), Depends(track_admin_actor)], response_model=RenameApplyResponse, response_model_exclude_unset=True)
def rename_apply(
    body: RenameApplyRequest,
    db: Database = Depends(get_db),
    plex_client: Optional[Any] = Depends(get_media_client),
    _admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    """Applies batch renaming to specified library files, moving them to their template-rendered destinations and updating the catalog."""
    return apply_renames(db, body.file_ids, as_media_server(plex_client))

TAG_DIFF_FIELDS: tuple[tuple[str, str], ...] = (
    ("artist", "artist"),
    ("albumartist", "album_artist"),
    ("album", "album"),
    ("title", "title"),
    ("date", "date"),
    ("originaldate", "originaldate"),
    ("genre", "genre"),
    ("artistsort", "artistsort"),
    ("albumartistsort", "albumartistsort"),
    ("albumsort", "albumsort"),
    ("tracknumber", "track_number"),
    ("totaltracks", "total_tracks"),
    ("discnumber", "disc_number"),
    ("totaldiscs", "total_discs"),
    ("musicbrainz_artistid", "musicbrainz_artistid"),
    ("musicbrainz_albumartistid", "musicbrainz_albumartistid"),
    ("musicbrainz_albumid", "musicbrainz_albumid"),
    ("musicbrainz_releasegroupid", "musicbrainz_releasegroupid"),
    ("musicbrainz_trackid", "musicbrainz_trackid"),
)

_resolve_retag_album_artist_mbid = resolve_album_artist_mbid


def _inspect_retag_file(
    current_path_str: str,
    root_dir: Path,
    db: Database,
    write_tags_enabled: bool,
    keep_hardlinks: bool,
    f: dict[str, Any],
) -> tuple[Optional[Path], str, Optional[str], dict[str, Any]]:
    rel_path = f.get("relative_path") or Path(current_path_str).name
    skipped_reason: Optional[str] = None
    current_meta: dict[str, Any] = {}

    try:
        p = validate_media_path(current_path_str, db=db)
    except HTTPException:
        return None, rel_path, "Path is outside the configured media roots", {}

    try:
        rel_path = str(p.relative_to(root_dir))
    except ValueError:
        rel_path = f.get("relative_path") or p.name

    if not p.exists() or not p.is_file():
        return p, rel_path, "File does not exist on disk", {}

    if p.suffix.lower() not in (".flac", ".mp3", ".m4a", ".aac", ".mp4", ".ogg", ".opus"):
        return p, rel_path, f"unsupported format ({p.suffix.lower()})", {}

    try:
        current_meta = inspect_audio_file(p)
    except Exception as exc:
        logger.warning("Could not inspect %s for retag: %s", p, safe_exc(exc))
        skipped_reason = f"unreadable: {safe_exc(exc)}"

    if skipped_reason is None and keep_hardlinks:
        try:
            if p.stat().st_nlink > 1:
                skipped_reason = "hardlink keep"
        except OSError as exc:
            skipped_reason = f"unreadable: {safe_exc(exc)}"

    if skipped_reason is None and not write_tags_enabled:
        skipped_reason = "write_audio_tags disabled in media management settings"

    return p, rel_path, skipped_reason, current_meta


def _compute_tag_diffs(
    current_meta: dict[str, Any],
    proposed_tags: dict[str, Any],
    id3_version: Optional[str] = None,
) -> list[dict[str, Any]]:
    if not current_meta:
        return []
    diffs: list[dict[str, Any]] = []
    for tag_key, meta_key in TAG_DIFF_FIELDS:
        proposed_val = proposed_tags.get(tag_key)
        if proposed_val is None:
            continue
        current_val = current_meta.get(meta_key)
        if current_val is None and meta_key == "album_artist":
            current_val = current_meta.get("albumartist")
        if tag_key == "date" and current_val is None:
            current_val = current_meta.get("year")
        if _tags_differ(tag_key, current_val, proposed_val):
            diffs.append({
                "field": tag_key,
                "current": _format_diff_val(current_val),
                "proposed": _format_diff_val(proposed_val),
            })
    current_id3 = current_meta.get("id3_version")
    if id3_version is not None and current_id3 is not None and current_id3 != id3_version:
        diffs.append({
            "field": "id3_version",
            "current": current_id3,
            "proposed": id3_version,
        })
    return diffs


_resolve_track_credit = resolve_track_credit
_resolve_retag_album_artist = resolve_album_artist
_retag_tags = catalog_tags


def _evaluate_file_retag(
    db: Database,
    t: dict[str, Any],
    f: dict[str, Any],
    root_dir: Path,
    write_tags_enabled: bool,
    keep_hardlinks: bool,
    artist_cache: dict[str, dict[str, Any]],
    album_cache: dict[str, dict[str, Any]],
    discs_cache: Optional[dict[str, int]] = None,
    media_settings: Optional[dict[str, Any]] = None,
    enricher: Optional[Any] = None,
    edition_cache: Optional[dict[Any, Optional[str]]] = None,
    name_cache: Optional[dict[str, Optional[str]]] = None,
) -> Optional[dict[str, Any]]:
    current_path_str = f.get("file_path")
    if not current_path_str:
        return None

    alb_id = t["album_id"]
    if alb_id not in album_cache:
        alb = db.get_library_album(alb_id)
        if alb:
            album_cache[alb_id] = alb
    album = album_cache.get(alb_id)
    if not album:
        return None

    art_id = album["artist_id"]
    if art_id not in artist_cache:
        art = db.get_library_artist(art_id)
        if art:
            artist_cache[art_id] = art
    artist = artist_cache.get(art_id)

    if not artist:
        return None

    p, rel_path, skipped_reason, current_meta = _inspect_retag_file(
        current_path_str, root_dir, db, write_tags_enabled, keep_hardlinks, f
    )

    if discs_cache is not None and alb_id in discs_cache:
        total_discs = discs_cache[alb_id]
    else:
        total_discs = _album_total_discs(db, alb_id)
        if discs_cache is not None:
            discs_cache[alb_id] = total_discs

    base_mbid = _resolve_retag_album_artist_mbid(db, album, artist, artist_cache)
    album_artist_name, album_artist_mbid = _resolve_retag_album_artist(
        db, enricher, album, artist, media_settings, base_mbid
    )

    proposed_tags = _retag_tags(
        db,
        enricher,
        album,
        artist,
        t,
        media_settings,
        total_discs=total_discs,
        album_artist_name=album_artist_name,
        album_artist_mbid=album_artist_mbid,
        edition_cache=edition_cache,
    )
    proposed_tags = keep_credited_artist_names(db, current_meta, proposed_tags, name_cache=name_cache)

    target_id3 = (media_settings or {}).get("id3_version") or "2.4"
    diffs = _compute_tag_diffs(current_meta, proposed_tags, id3_version=target_id3)

    return {
        "file_id": str(f["id"]),
        "track_id": str(t["id"]),
        "path": rel_path,
        "resolved_path": p,
        "changes": diffs,
        "diffs": diffs,
        "skipped_reason": skipped_reason,
        "has_diff": bool(diffs),
        "current_meta": current_meta,
        "proposed_tags": proposed_tags,
        "album": album,
        "artist": artist,
    }

def _album_cover_bytes(album: dict[str, Any], file_path: Optional[Path] = None) -> Optional[bytes]:
    """Retrieves cover art image bytes for an album using cached, local, or remote sources."""
    album_id = str(album.get("id") or "")
    if album_id:
        try:
            cached = art_pipeline.cached_art_path("album", album_id)
            if cached.is_file():
                return cached.read_bytes()
        except OSError as exc:
            logger.debug("Retag cover lookup (cached) failed for album %s: %s", album_id, exc)

    if file_path is not None:
        try:
            folder_art = find_folder_art(file_path.parent)
            if folder_art is not None and folder_art.is_file():
                return folder_art.read_bytes()
        except OSError as exc:
            logger.debug("Retag cover lookup (folder) failed for album %s: %s", album_id, exc)

    album_path = album.get("path")
    if album_path:
        try:
            local = art_pipeline.local_folder_art("album", str(album_path))
            if local is not None and local.is_file():
                return local.read_bytes()
        except OSError as exc:
            logger.debug("Retag cover lookup (local) failed for album %s: %s", album_id, exc)

    cover_url = album.get("cover_url")
    if cover_url and _is_safe_cover_url(cover_url):
        try:
            resp = httpx.get(cover_url, timeout=5.0, follow_redirects=True)
            if resp.status_code == 200 and resp.content:
                return resp.content
        except Exception as exc:
            logger.debug("Failed fetching cover art for retag from %s: %s", cover_url, exc)

    return None

def _normalize_genre_list(val: Any) -> list[str]:
    if val is None:
        return []
    if isinstance(val, (list, tuple)):
        return [str(v).strip() for v in val if str(v).strip()]
    return [part.strip() for part in str(val).split(";") if part.strip()]


def _dates_differ(current_val: Any, proposed_val: Any) -> bool:
    c_str = str(current_val).strip()
    p_str = (normalize_tag_date(proposed_val) or "").strip()
    if c_str == p_str:
        return False
    c_year = _extract_year(c_str)
    p_year = _extract_year(p_str)
    if c_year is not None and p_year is not None and c_year == p_year:
        if len(c_str) == 4 or len(p_str) == 4:
            return False
    return True


def _tags_differ(field: str, current_val: Any, proposed_val: Any) -> bool:
    """Returns True if current and proposed tag values differ."""
    if proposed_val is None:
        return False
    if field == "genre":
        return _normalize_genre_list(current_val) != _normalize_genre_list(proposed_val)
    if proposed_val == "" and (current_val is None or current_val == ""):
        return False
    if current_val is None:
        return True

    if field in ("tracknumber", "totaltracks", "discnumber", "totaldiscs"):
        try:
            return int(current_val) != int(proposed_val)
        except (ValueError, TypeError):
            return str(current_val).strip() != str(proposed_val).strip()

    if field in ("date", "originaldate"):
        return _dates_differ(current_val, proposed_val)

    return str(current_val).strip() != str(proposed_val).strip()


def _format_diff_val(val: Any) -> Optional[str]:
    if val is None:
        return None
    if isinstance(val, (list, tuple)):
        joined = "; ".join(str(v).strip() for v in val if str(v).strip())
        return joined if joined else None
    s = str(val).strip()
    return s if s else None

@router.post(
    "/retag/preview",
    dependencies=[Depends(require_core_tier), Depends(native_only), Depends(track_admin_actor)],
    response_model=list[RetagPreviewItem],
    response_model_exclude_unset=True,
)
def retag_preview(  # noqa: C901, PLR0915
    body: Optional[RetagPreviewRequest] = None,
    db: Database = Depends(get_db),
    _admin: dict[str, Any] = Depends(require_admin),
) -> list[dict[str, Any]]:
    """Previews proposed tag changes per library file (current vs. new for each differing field)."""
    req = body or RetagPreviewRequest()
    limit = min(max(req.limit or 200, 1), 200)
    offset = max(req.offset or 0, 0)

    if req.track_id:
        single_track = db.get_library_track(req.track_id)
        tracks = [single_track] if single_track else []
    elif req.album_id:
        tracks = db.list_library_tracks(album_id=req.album_id, limit=limit, offset=offset)
    elif req.artist_id:
        tracks = db.list_library_tracks(artist_id=req.artist_id, limit=limit, offset=offset)
    else:
        tracks = db.list_library_tracks(limit=limit, offset=offset)

    media_settings = db.get_media_management_settings()
    root_folder_str = media_settings.get("root_folder_path") or "/music"
    root_dir = Path(root_folder_str).resolve()
    write_tags_enabled = bool(media_settings.get("write_audio_tags", True))
    keep_hardlinks = str(media_settings.get("torrent_hardlink_tags") or "copy_and_tag") == "keep_hardlink"

    artist_cache: dict[str, dict[str, Any]] = {}
    album_cache: dict[str, dict[str, Any]] = {}
    discs_cache: dict[str, int] = {}
    edition_cache: dict[Any, Optional[str]] = {}
    name_cache: dict[str, Optional[str]] = {}
    enricher = get_shared_enricher(db)

    preview_items: list[dict[str, Any]] = []

    for t in tracks:
        f = db.get_library_file_for_track(t["id"])
        if not f:
            continue

        res = _evaluate_file_retag(
            db=db,
            t=t,
            f=f,
            root_dir=root_dir,
            write_tags_enabled=write_tags_enabled,
            keep_hardlinks=keep_hardlinks,
            artist_cache=artist_cache,
            album_cache=album_cache,
            discs_cache=discs_cache,
            media_settings=media_settings,
            enricher=enricher,
            edition_cache=edition_cache,
            name_cache=name_cache,
        )
        if not res:
            continue

        # Files with no differences omitted; plus skipped_reason when the file will be skipped
        if res["diffs"] or (not res["current_meta"] and res["skipped_reason"] is not None):
            preview_items.append({
                "file_id": res["file_id"],
                "track_id": res["track_id"],
                "path": res["path"],
                "changes": res["diffs"],
                "diffs": res["diffs"],
                "skipped_reason": res["skipped_reason"],
            })

    return preview_items


@dataclass
class _RetagRun:
    db: Database
    plex_client: Optional[Any]
    body: RetagApplyRequest
    media_settings: dict[str, Any]
    write_tags_setting: bool
    embed_art_requested: bool
    total: int
    enricher: Optional[Any] = None
    results: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    retagged_count: int = 0
    skipped_count: int = 0
    error_count: int = 0
    album_retagged_files: dict[str, list[str]] = field(default_factory=dict)
    edition_cache: dict[Any, Optional[str]] = field(default_factory=dict)
    name_cache: dict[str, Optional[str]] = field(default_factory=dict)


def _update_retag_progress(
    run: _RetagRun,
    idx: int,
    job_handle: Optional[Any] = None,
    run_handle: Optional[Any] = None,
) -> None:
    if job_handle is not None and (idx % 5 == 0 or idx == run.total - 1):
        msg = f"Retagging: {idx + 1}/{run.total} processed ({run.retagged_count} retagged, {run.skipped_count} skipped, {run.error_count} errors)"
        job_handle.update_message(msg)
        if run_handle is not None:
            run_handle.message = msg


def _record_retag_error(run: _RetagRun, fid: str, err: str) -> None:
    run.results.append({"file_id": fid, "status": "error", "message": err, "reason": err})
    run.errors.append(err)
    run.error_count += 1


def _record_retag_skip(run: _RetagRun, fid: str, skip_msg: str) -> None:
    run.results.append({"file_id": fid, "status": "skipped", "message": skip_msg, "reason": skip_msg})
    run.skipped_count += 1


def _tags_for_write(
    run: _RetagRun,
    album: dict[str, Any],
    artist: dict[str, Any],
    track: dict[str, Any],
    p: Path,
) -> dict[str, Any]:
    try:
        current_meta: Optional[dict[str, Any]] = inspect_audio_file(p)
    except (OSError, ValueError, MutagenError) as exc:
        logger.debug("Inspect before retag write failed for %s: %s", p, safe_exc(exc))
        current_meta = None
    total_discs = _album_total_discs(run.db, track["album_id"])
    album_artist_mbid = _resolve_retag_album_artist_mbid(run.db, album, artist)
    album_artist_name, album_artist_mbid = _resolve_retag_album_artist(
        run.db, run.enricher, album, artist, run.media_settings, album_artist_mbid
    )
    tags_to_write = _retag_tags(
        run.db,
        run.enricher,
        album,
        artist,
        track,
        run.media_settings,
        total_discs=total_discs,
        album_artist_name=album_artist_name,
        album_artist_mbid=album_artist_mbid,
        edition_cache=run.edition_cache,
    )
    return keep_credited_artist_names(run.db, current_meta, tags_to_write, name_cache=run.name_cache)


def _update_retagged_file_stats(db: Database, fid: str, f: dict[str, Any], p: Path) -> None:
    """Refreshes ``library_files`` and ``file_fingerprints`` size/mtime after a successful tag write."""
    try:
        st = p.stat() if p.exists() else None
        db.upsert_library_file({
            "id": fid,
            "track_id": f["track_id"],
            "file_path": str(p),
            "relative_path": f.get("relative_path"),
            "codec": f.get("codec"),
            "bitrate": f.get("bitrate"),
            "sample_rate": f.get("sample_rate"),
            "bits_per_sample": f.get("bits_per_sample"),
            "quality_name": f.get("quality_name"),
            "size_bytes": st.st_size if st else f.get("size_bytes", 0),
            "cutoff_met": f.get("cutoff_met", True),
        })
        if st is not None:
            with db._lock:
                db.conn.execute(
                    "UPDATE file_fingerprints SET size_bytes = ?, mtime_ns = ? WHERE file_id = ?",
                    (st.st_size, st.st_mtime_ns, str(fid)),
                )
                db.conn.commit()
    except Exception as exc:
        logger.warning("Could not update library file stats after retag for %s: %s", fid, exc)


def _retag_one_file(
    run: _RetagRun,
    idx: int,
    fid: str,
    job_handle: Optional[Any] = None,
    run_handle: Optional[Any] = None,
) -> None:
    _update_retag_progress(run, idx, job_handle, run_handle)

    f = run.db.get_library_file(fid)
    if not f:
        _record_retag_error(run, fid, f"Library file ID '{fid}' not found")
        return

    current_path_str = f.get("file_path")
    if not current_path_str:
        _record_retag_error(run, fid, f"Library file '{fid}' has no recorded file path")
        return

    try:
        p = validate_media_path(current_path_str, db=run.db)
        if not p.exists() or not p.is_file():
            _record_retag_error(run, fid, f"File '{current_path_str}' does not exist on disk")
            return

        if p.suffix.lower() not in (".flac", ".mp3", ".m4a", ".aac", ".mp4", ".ogg", ".opus"):
            _record_retag_skip(run, fid, f"unsupported format ({p.suffix.lower()})")
            return

        track = run.db.get_library_track(f["track_id"])
        if not track:
            _record_retag_error(run, fid, f"Track '{f['track_id']}' not found for file '{fid}'")
            return

        album = run.db.get_library_album(track["album_id"])
        artist = run.db.get_library_artist(album["artist_id"]) if album else None
        if not album or not artist:
            _record_retag_error(run, fid, f"Album or artist not found for track '{track['id']}'")
            return

        # Check write tags vs embed art settings before splitting any seeding hardlink
        if not run.write_tags_setting and not run.embed_art_requested:
            _record_retag_skip(run, fid, "write_audio_tags disabled in media management settings")
            return

        tags_to_write = _tags_for_write(run, album, artist, track, p)

        cover_bytes = _album_cover_bytes(album, file_path=p) if run.embed_art_requested else None

        if not run.write_tags_setting and run.embed_art_requested and not cover_bytes:
            _record_retag_skip(run, fid, "no album cover art available to embed")
            return

        # Hard rule: Seeding safety check
        if not prepare_file_for_tagging(p, run.media_settings):
            _record_retag_skip(run, fid, "hardlink keep")
            return

        ok = False
        if run.write_tags_setting:
            ok = write_audio_tags(
                p,
                tags=tags_to_write,
                cover_art_bytes=cover_bytes,
                id3_version=id3_version_for(run.media_settings),
            )
        elif run.embed_art_requested and cover_bytes:
            ok = embed_album_artwork(p, cover_bytes, id3_version=id3_version_for(run.media_settings))

        if not ok:
            err = f"Failed to write audio tags to {p.name}"
            logger.warning("Retag apply failed for file %s: write_audio_tags returned False", p)
            _record_retag_error(run, fid, err)
            return

        _update_retagged_file_stats(run.db, fid, f, p)

        run.album_retagged_files.setdefault(str(album["id"]), []).append(str(p))
        run.retagged_count += 1
        run.results.append({"file_id": fid, "status": "ok", "message": None, "reason": None})

    except Exception as exc:
        logger.exception("Failed to retag file ID %s (%s): %s", fid, current_path_str, redact_text(str(exc)))
        _record_retag_error(run, fid, f"Error retagging file '{fid}': {redact_text(str(exc))}")


def _retag_eval_context(media_settings: dict[str, Any]) -> tuple[Path, bool, bool]:
    root_folder_str = media_settings.get("root_folder_path") or "/music"
    root_dir = Path(root_folder_str).resolve()
    write_tags_enabled = bool(media_settings.get("write_audio_tags", True))
    keep_hardlinks = str(media_settings.get("torrent_hardlink_tags") or "copy_and_tag") == "keep_hardlink"
    return root_dir, write_tags_enabled, keep_hardlinks


def _album_still_has_edition_diff(
    db: Database,
    album_id: str,
    fields: set[str],
    run: _RetagRun,
    root_dir: Path,
    write_tags_enabled: bool,
    keep_hardlinks: bool,
    artist_cache: dict[str, dict[str, Any]],
    album_cache: dict[str, dict[str, Any]],
    discs_cache: dict[str, int],
) -> bool:
    tracks = db.list_library_tracks(album_id=album_id, limit=10000)
    if not tracks:
        return True
    for t in tracks:
        f = db.get_library_file_for_track(str(t["id"]))
        if not f:
            continue
        res = _evaluate_file_retag(
            db=db,
            t=t,
            f=f,
            root_dir=root_dir,
            write_tags_enabled=write_tags_enabled,
            keep_hardlinks=keep_hardlinks,
            artist_cache=artist_cache,
            album_cache=album_cache,
            discs_cache=discs_cache,
            media_settings=run.media_settings,
            enricher=run.enricher,
            edition_cache=run.edition_cache,
            name_cache=run.name_cache,
        )
        if not res or res.get("skipped_reason"):
            return True
        if any(d.get("field") in fields for d in (res.get("diffs") or [])):
            return True
    return False


def _clear_fixed_edition_findings(db: Database, album_ids: set[str], run: _RetagRun) -> None:
    if not album_ids:
        return
    try:
        root_dir, write_tags_enabled, keep_hardlinks = _retag_eval_context(run.media_settings)
        artist_cache: dict[str, dict[str, Any]] = {}
        album_cache: dict[str, dict[str, Any]] = {}
        discs_cache: dict[str, int] = {}

        for album_id in album_ids:
            finding = db.get_library_health_finding_by_group("edition_mismatch", f"album:{album_id}")
            if not finding:
                continue
            detail = finding.get("detail") or {}
            fields = set(detail.get("fields") or [])
            if not fields:
                continue
            if _album_still_has_edition_diff(
                db,
                album_id,
                fields,
                run,
                root_dir,
                write_tags_enabled,
                keep_hardlinks,
                artist_cache,
                album_cache,
                discs_cache,
            ):
                continue
            db.delete_library_health_finding_by_path(finding["path"], kind="edition_mismatch")
            logger.info("Retag fixed album %s; cleared its edition finding", album_id)
    except (sqlite3.Error, OSError, ValueError) as exc:
        logger.warning("Failed to clear fixed edition findings after retag: %s", safe_exc(exc))


def _finish_retag(
    run: _RetagRun,
    run_handle: Optional[Any] = None,
    job_handle: Optional[Any] = None,
) -> dict[str, Any]:
    # Emit an item-history event per album
    for alb_id, file_paths in run.album_retagged_files.items():
        emit(
            run.db,
            "retagged",
            album_id=str(alb_id),
            message=f"Retagged {len(file_paths)} file(s)",
            details={"count": len(file_paths), "files": file_paths},
        )

    if run.retagged_count > 0:
        _clear_fixed_edition_findings(run.db, set(run.album_retagged_files), run)
        paths = [p for files in run.album_retagged_files.values() for p in files]
        request_library_refresh(
            as_media_server(run.plex_client),
            reason="retag",
            paths=paths,
            db=run.db,
        )

    summary = f"Retagged {run.retagged_count} file(s), {run.skipped_count} skipped, {run.error_count} error(s)"
    if job_handle is not None:
        job_handle.message = summary
    if run_handle is not None:
        run_handle.message = summary

    return {
        "results": run.results,
        "retagged_count": run.retagged_count,
        "applied_count": run.retagged_count,
        "skipped_count": run.skipped_count,
        "error_count": run.error_count,
        "errors": run.errors,
    }


@router.post(
    "/retag/apply",
    dependencies=[Depends(require_core_tier), Depends(native_only), Depends(track_admin_actor)],
    response_model=RetagApplyResponse,
    response_model_exclude_unset=True,
)
def retag_apply(
    body: RetagApplyRequest,
    db: Database = Depends(get_db),
    plex_client: Optional[Any] = Depends(get_media_client),
    _admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    """Applies bulk tag changes to specified library files, recomputing proposed tags server-side."""
    file_ids = body.file_ids
    if len(file_ids) > 500:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot apply retag to more than 500 files at once",
        )

    if not file_ids:
        return {
            "results": [],
            "retagged_count": 0,
            "applied_count": 0,
            "skipped_count": 0,
            "error_count": 0,
            "errors": [],
        }

    def _execute_apply(job_handle: Optional[Any] = None, run_handle: Optional[Any] = None) -> dict[str, Any]:
        media_settings = db.get_media_management_settings()
        run = _RetagRun(
            db=db,
            plex_client=plex_client,
            body=body,
            media_settings=media_settings,
            write_tags_setting=bool(media_settings.get("write_audio_tags", True)),
            embed_art_requested=bool(body.embed_art),
            total=len(file_ids),
            enricher=get_shared_enricher(db),
        )

        for idx, fid in enumerate(file_ids):
            _retag_one_file(run, idx, fid, job_handle, run_handle)

        return _finish_retag(run, run_handle, job_handle)

    if len(file_ids) > 50:
        with track_job("bulk_retag", "Bulk Retag") as job, record_task_run(db, "bulk_retag", TRIGGER_MANUAL) as run:
            return _execute_apply(job_handle=job, run_handle=run)
    else:
        return _execute_apply()


def _retag_confirmed(
    db: Database,
    f: dict[str, Any],
    t: dict[str, Any],
    diffs: list[dict[str, Any]],
    fp_row: Optional[dict[str, Any]] = None,
) -> bool:
    """True when the file is confirmed to be this track: an AcoustID VERIFIED verdict, or it already carries the
    catalog recording id. Cached fingerprint rows only; AcoustID is never called from here."""
    if fp_row is not None:
        try:
            verdict = verdict_for(db, fp_row, t, str(f.get("file_path") or ""), current_size=f.get("size_bytes"))
        except sqlite3.Error as exc:
            logger.warning("Retag confirmation lookup failed for file %s: %s", f.get("id"), exc)
            verdict = None
        if verdict is not None:
            if verdict["status"] == VERIFIED:
                return True
            if verdict["status"] in (MISMATCH, SAME_SONG):
                return False
    has_recording = bool(t.get("mb_recording_id"))
    return has_recording and not any(d.get("field") == "musicbrainz_trackid" for d in diffs)


def _library_pairs_with_fingerprints(
    db: Database, batch_size: int = 1000
) -> Iterator[tuple[dict[str, Any], dict[str, Any], Optional[dict[str, Any]]]]:
    """Yields ``(track, file, cached fingerprint row)`` with one fingerprint query per batch of files."""
    batch: list[tuple[dict[str, Any], dict[str, Any]]] = []

    def _flush() -> Iterator[tuple[dict[str, Any], dict[str, Any], Optional[dict[str, Any]]]]:
        cached = db.get_file_fingerprints([str(f["id"]) for _, f in batch])
        for t, f in batch:
            yield t, f, cached.get(str(f["id"]))
        batch.clear()

    for pair in db.iter_library_files_for_rename(batch_size):
        batch.append(pair)
        if len(batch) >= batch_size:
            yield from _flush()
    yield from _flush()


def _note_edition_hold(
    edition_albums: dict[str, dict[str, Any]],
    res: dict[str, Any],
    reason_fields: list[str],
    confirmed: bool = False,
    file_row: Optional[dict[str, Any]] = None,
    has_review: bool = False,
) -> None:
    """Groups a held file under its album for the edition-mismatch finding."""
    album = res["album"]
    artist = res["artist"]
    entry = edition_albums.get(str(album["id"]))
    if entry is None:
        resolved = res.get("resolved_path")
        folder = str(Path(resolved).parent) if resolved else str(Path(str(res["path"])).parent)
        entry = {
            "album_id": str(album["id"]),
            "album_title": album.get("title"),
            "artist_name": artist.get("name"),
            "album_path": folder,
            "release_group_id": album.get("mb_release_group_id"),
            "file_count": 0,
            "edition_pinned": bool(album.get("edition_pinned")),
            "_fields": set(),
            "_release_ids": set(),
            "_all_confirmed": True,
            "_held_files": [],
            "sample": [],
        }
        edition_albums[str(album["id"])] = entry
    entry["file_count"] += 1
    entry["_fields"].update(reason_fields)
    current_release = next(
        (str(d.get("current") or "").strip() for d in res["diffs"] if d.get("field") == "musicbrainz_albumid"), ""
    )
    entry["_release_ids"].add(current_release or None)
    entry["_all_confirmed"] = entry["_all_confirmed"] and confirmed
    if file_row is not None and file_row.get("id") is not None:
        entry["_held_files"].append(
            {
                "file_id": str(file_row["id"]),
                "confirmed": confirmed,
                "source": file_row.get("source"),
                "has_review": has_review,
            }
        )
    if len(entry["sample"]) < 3:
        wanted = next((d for d in res["diffs"] if d["field"] in reason_fields), None)
        if wanted is not None:
            entry["sample"].append(
                {
                    "path": res["path"],
                    "field": wanted["field"],
                    "current": wanted["current"],
                    "proposed": wanted["proposed"],
                }
            )


def _empty_retag_summary(safe_only: bool) -> dict[str, Any]:
    empty: dict[str, Any] = {"scanned": 0, "retagged": 0, "unchanged": 0, "skipped": 0, "errors": 0}
    if safe_only:
        empty.update({"held_edition": 0, "held_review": 0, "unconfirmed": 0, "edition_findings": []})
    return empty


def _retag_outcome(run: _RetagRun, idx: int, fid: str) -> str:
    """Retags one file and says what happened: ``retagged``, ``errors``, ``skipped`` or ``""``."""
    prev = (run.retagged_count, run.error_count, run.skipped_count)
    _retag_one_file(run, idx, fid)
    if run.retagged_count > prev[0]:
        return "retagged"
    if run.error_count > prev[1]:
        return "errors"
    return "skipped" if run.skipped_count > prev[2] else ""


_MOVED_ALBUM_FIELDS = frozenset({
    "album",
    "albumartist",
    "musicbrainz_albumartistid",
    "musicbrainz_albumid",
    "musicbrainz_releasegroupid",
    "musicbrainz_trackid",
    "date",
    "tracknumber",
    "totaltracks",
    "discnumber",
    "totaldiscs",
})


def _moved_file_writable(diffs: list[dict[str, Any]], same_release: bool) -> bool:
    """True when every non-safe diff is an album/release-level field expected after Self-Heal moved the file."""
    for diff in diffs:
        field = str(diff.get("field") or "")
        cls = _field_class(field, _text(diff.get("current")), _text(diff.get("proposed")), same_release)
        if cls != VERDICT_SAFE and field not in _MOVED_ALBUM_FIELDS:
            return False
    return True


def _safe_to_write(
    db: Database,
    t: dict[str, Any],
    f: dict[str, Any],
    fp_row: Optional[dict[str, Any]],
    res: dict[str, Any],
    held: dict[str, int],
    edition_albums: dict[str, dict[str, Any]],
    moved_file_ids: Optional[set[str]] = None,
) -> bool:
    """True when every change is safe and the song is confirmed; otherwise counts the hold (and groups edition ones)."""
    confirmed = _retag_confirmed(db, f, t, res["diffs"], fp_row)
    same_release = bool(res["album"].get("mb_release_id")) and not any(
        d.get("field") == "musicbrainz_albumid" for d in res["diffs"]
    )
    if confirmed and moved_file_ids and str(f["id"]) in moved_file_ids and _moved_file_writable(res["diffs"], same_release):
        return True
    verdict, reason_fields = classify_retag(res["diffs"], confirmed=confirmed, same_release=same_release)
    if verdict == VERDICT_SAFE:
        return True
    held[verdict] += 1
    if verdict == VERDICT_EDITION:
        has_review = any(
            _field_class(
                str(d.get("field") or ""),
                _text(d.get("current")),
                _text(d.get("proposed")),
                same_release,
            )
            == VERDICT_REVIEW
            for d in res["diffs"]
        )
        _note_edition_hold(edition_albums, res, reason_fields, confirmed, file_row=f, has_review=has_review)
    return False


def _count_album_file(album_files: dict[str, dict[str, int]], res: dict[str, Any]) -> None:
    """Counts a scanned file per album, and those already carrying the linked release."""
    album = res.get("album")
    if not album:
        return
    counts = album_files.setdefault(str(album["id"]), {"scanned": 0, "on_linked": 0})
    counts["scanned"] += 1
    current_meta = res.get("current_meta")
    linked_release = str(album.get("mb_release_id") or "").strip()
    file_release = (
        str(current_meta.get("musicbrainz_albumid") or "").strip()
        if isinstance(current_meta, dict)
        else ""
    )
    if (
        not res.get("skipped_reason")
        and current_meta
        and linked_release
        and file_release == linked_release
    ):
        counts["on_linked"] += 1


def _finalize_edition_findings(
    edition_albums: dict[str, dict[str, Any]], album_files: dict[str, dict[str, int]]
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for entry in edition_albums.values():
        item = {k: v for k, v in entry.items() if not k.startswith("_")}
        item["fields"] = sorted(entry["_fields"])
        ids = entry["_release_ids"]
        non_null = {r for r in ids if r}
        counts = album_files.get(str(entry["album_id"]), {})
        scanned_all = entry["file_count"] == counts.get("scanned", -1)
        on_linked = counts.get("on_linked", 0)
        can_relink = (
            len(ids) == 1
            and entry["_all_confirmed"]
            and None not in ids
            and not entry["edition_pinned"]
            and scanned_all
            and on_linked == 0
        )
        item["relink_release_id"] = next(iter(ids)) if can_relink else None
        album_stray = on_linked >= 1 or len(non_null) > 1 or bool(entry["edition_pinned"])
        item["stray_file_ids"] = [
            hf["file_id"]
            for hf in (entry.get("_held_files") or [])
            if hf.get("confirmed") and not hf.get("has_review") and (album_stray or hf.get("source") == "download")
        ]
        out.append(item)
    return out


def retag_library(
    db: Database,
    plex_client: Optional[Any] = None,
    should_stop: Optional[Callable[[], bool]] = None,
    on_progress: Optional[Callable[[int, Optional[int]], None]] = None,
    safe_only: bool = False,
    moved_file_ids: Optional[set[str]] = None,
) -> dict[str, Any]:
    """Iterates through all library files, computes tag diffs, and writes tags for files that differ from the catalog.

    With ``safe_only`` only files whose every change is safe and whose song is confirmed are written; files pointing at
    a different edition are returned grouped per album in ``edition_findings`` and everything else is left alone.
    """
    if is_read_only():
        log_blocked("library retag")
        return _empty_retag_summary(safe_only)
    media_settings = db.get_media_management_settings()
    root_dir, write_tags_enabled, keep_hardlinks = _retag_eval_context(media_settings)
    if not write_tags_enabled:
        logger.info("write_audio_tags disabled in media management settings; skipping library retag")
        return _empty_retag_summary(safe_only)

    total: Optional[int] = None
    if on_progress is not None:
        total = db.count_library_files_with_track()
        on_progress(0, total)

    artist_cache: dict[str, dict[str, Any]] = {}
    album_cache: dict[str, dict[str, Any]] = {}
    discs_cache: dict[str, int] = {}
    enricher = get_shared_enricher(db)

    scanned = 0
    retagged = 0
    unchanged = 0
    skipped = 0
    errors = 0
    held = {VERDICT_EDITION: 0, VERDICT_REVIEW: 0, VERDICT_UNCONFIRMED: 0}
    edition_albums: dict[str, dict[str, Any]] = {}
    album_files: dict[str, dict[str, int]] = {}

    run = _RetagRun(
        db=db,
        plex_client=plex_client,
        body=RetagApplyRequest(file_ids=[], embed_art=False),
        media_settings=media_settings,
        write_tags_setting=True,
        embed_art_requested=False,
        total=0,
        enricher=enricher,
    )

    pairs = (
        _library_pairs_with_fingerprints(db)
        if safe_only
        else ((t, f, None) for t, f in db.iter_library_files_for_rename(1000))
    )
    for t, f, fp_row in pairs:
        if should_stop is not None and should_stop():
            break

        scanned += 1
        if on_progress is not None and scanned % 100 == 0:
            on_progress(scanned, total)

        res = _evaluate_file_retag(
            db=db,
            t=t,
            f=f,
            root_dir=root_dir,
            write_tags_enabled=write_tags_enabled,
            keep_hardlinks=keep_hardlinks,
            artist_cache=artist_cache,
            album_cache=album_cache,
            discs_cache=discs_cache,
            media_settings=media_settings,
            enricher=enricher,
            edition_cache=run.edition_cache,
            name_cache=run.name_cache,
        )

        if not res:
            skipped += 1
            continue

        if safe_only:
            _count_album_file(album_files, res)

        if res["skipped_reason"]:
            skipped += 1
            continue

        if not res["has_diff"]:
            unchanged += 1
            continue

        if safe_only and not _safe_to_write(db, t, f, fp_row, res, held, edition_albums, moved_file_ids):
            continue

        if not safe_only and _mismatch_block(db, str(f["id"]), t, str(f.get("file_path") or "")):
            skipped += 1
            continue

        outcome = _retag_outcome(run, scanned - 1, str(f["id"]))
        retagged += outcome == "retagged"
        errors += outcome == "errors"
        skipped += outcome == "skipped"

    _finish_retag(run)

    if on_progress is not None:
        on_progress(scanned, total)

    summary: dict[str, Any] = {
        "scanned": scanned,
        "retagged": retagged,
        "unchanged": unchanged,
        "skipped": skipped,
        "errors": errors,
    }
    if safe_only:
        summary.update(
            {
                "held_edition": held[VERDICT_EDITION],
                "held_review": held[VERDICT_REVIEW],
                "unconfirmed": held[VERDICT_UNCONFIRMED],
                "edition_findings": _finalize_edition_findings(edition_albums, album_files),
            }
        )
    return summary


def _retag_file_has_diff(run: _RetagRun, track: dict[str, Any], p: Path) -> Optional[bool]:
    """Returns True/False when current tags can be compared to catalog tags, or None to fall back."""
    album = run.db.get_library_album(track["album_id"])
    artist = run.db.get_library_artist(album["artist_id"]) if album else None
    if not album or not artist:
        return None
    try:
        current_meta = inspect_audio_file(p)
    except (OSError, ValueError, MutagenError) as exc:
        logger.debug("Pre-check inspect failed for %s: %s", p, safe_exc(exc))
        return None
    if not current_meta:
        return None

    total_discs = _album_total_discs(run.db, track["album_id"])
    album_artist_mbid = _resolve_retag_album_artist_mbid(run.db, album, artist)
    album_artist_name, album_artist_mbid = _resolve_retag_album_artist(
        run.db, run.enricher, album, artist, run.media_settings, album_artist_mbid
    )
    tags_to_write = _retag_tags(
        run.db,
        run.enricher,
        album,
        artist,
        track,
        run.media_settings,
        total_discs=total_discs,
        album_artist_name=album_artist_name,
        album_artist_mbid=album_artist_mbid,
        edition_cache=run.edition_cache,
    )
    tags_to_write = keep_credited_artist_names(run.db, current_meta, tags_to_write, name_cache=run.name_cache)
    target_id3 = (run.media_settings or {}).get("id3_version") or "2.4"
    return bool(_compute_tag_diffs(current_meta, tags_to_write, id3_version=target_id3))


def _retag_file_precheck_skip(run: _RetagRun, fid: str) -> Optional[str]:
    """Returns a skip reason when ``retag_file_ids`` should leave the file untouched (no write, no hardlink split)."""
    f = run.db.get_library_file(fid)
    if not f or not f.get("file_path"):
        return None
    current_path_str = str(f["file_path"])
    track = run.db.get_library_track(f["track_id"])
    if not track:
        return None
    mismatch = _mismatch_block(run.db, fid, track, current_path_str)
    if mismatch:
        return mismatch
    try:
        p = validate_media_path(current_path_str, db=run.db)
    except HTTPException:
        return None
    if not p.exists() or not p.is_file():
        return None
    if p.suffix.lower() not in (".flac", ".mp3", ".m4a", ".aac", ".mp4", ".ogg", ".opus"):
        return None
    has_diff = _retag_file_has_diff(run, track, p)
    if has_diff is False:
        return "no tag changes"
    return None


def retag_file_ids(db: Database, plex_client: Optional[Any], file_ids: list[str]) -> dict[str, int]:
    """Writes full catalog tags for the given library file IDs."""
    if is_read_only():
        log_blocked("file retag")
        return {"retagged": 0, "errors": 0, "skipped": 0}
    media_settings = db.get_media_management_settings()
    if not bool(media_settings.get("write_audio_tags", True)):
        logger.info("write_audio_tags disabled in media management settings; skipping file retag")
        return {"retagged": 0, "errors": 0, "skipped": 0}

    run = _RetagRun(
        db=db,
        plex_client=plex_client,
        body=RetagApplyRequest(file_ids=file_ids, embed_art=False),
        media_settings=media_settings,
        write_tags_setting=True,
        embed_art_requested=False,
        total=len(file_ids),
        enricher=get_shared_enricher(db),
    )
    counts = {"retagged": 0, "errors": 0, "skipped": 0}
    for idx, fid in enumerate(file_ids):
        skip_reason = _retag_file_precheck_skip(run, fid)
        if skip_reason is not None:
            _record_retag_skip(run, fid, skip_reason)
            counts["skipped"] += 1
            continue
        outcome = _retag_outcome(run, idx, fid)
        if outcome in counts:
            counts[outcome] += 1
    _finish_retag(run)
    return counts


def retag_files_in_background(
    db: Database,
    file_ids: list[str],
    plex_client: Optional[Any] = None,
) -> None:
    """Writes catalog tags for the given file IDs on a daemon thread without blocking the request."""
    ids = [str(fid) for fid in file_ids if fid]
    if not ids:
        return

    def _run() -> None:
        try:
            counts = retag_file_ids(db, plex_client, ids)
            logger.info(
                "Background retag for %d file(s) finished: %d retagged, %d skipped, %d errors",
                len(ids),
                counts.get("retagged", 0),
                counts.get("skipped", 0),
                counts.get("errors", 0),
            )
        except (OSError, sqlite3.Error, ValueError) as exc:
            logger.warning("Background retag for %s failed: %s", ids, safe_exc(exc))

    threading.Thread(target=_run, daemon=True, name="retag-files").start()


def _collect_album_retag_file_ids(
    db: Database, album_id: str, track_ids: Optional[list[str]] = None
) -> list[str]:
    file_ids: list[str] = []
    with db.reader() as conn:
        if track_ids is None:
            rows = conn.execute(
                "SELECT f.id FROM library_files f "
                "JOIN library_tracks t ON t.id = f.track_id "
                "WHERE t.album_id = ?",
                (album_id,),
            ).fetchall()
            return [str(row[0]) for row in rows if row[0]]
        for start in range(0, len(track_ids), 500):
            chunk = track_ids[start : start + 500]
            placeholders = ",".join("?" for _ in chunk)
            rows = conn.execute(
                f"SELECT f.id FROM library_files f "
                f"JOIN library_tracks t ON t.id = f.track_id "
                f"WHERE t.album_id = ? AND f.track_id IN ({placeholders})",
                (album_id, *chunk),
            ).fetchall()
            file_ids.extend(str(row[0]) for row in rows if row[0])
    return file_ids


def retag_album_files_in_background(
    db: Database,
    album_id: str,
    plex_client: Optional[Any] = None,
    track_ids: Optional[list[str]] = None,
) -> None:
    """Collects an album's file IDs and retags them on a daemon thread."""
    aid = str(album_id)
    tids = [str(tid) for tid in track_ids if tid] if track_ids is not None else None
    if tids is not None and not tids:
        return

    def _run() -> None:
        try:
            file_ids = _collect_album_retag_file_ids(db, aid, tids)
            if not file_ids:
                return
            counts = retag_file_ids(db, plex_client, file_ids)
            logger.info(
                "Background retag for album %s (%d file(s)) finished: %d retagged, %d skipped, %d errors",
                aid,
                len(file_ids),
                counts.get("retagged", 0),
                counts.get("skipped", 0),
                counts.get("errors", 0),
            )
        except (OSError, sqlite3.Error, ValueError) as exc:
            logger.warning("Background retag for album %s failed: %s", aid, safe_exc(exc))

    threading.Thread(target=_run, daemon=True, name="retag-files").start()


@router.post(
    "/retag/library",
    dependencies=[Depends(require_core_tier), Depends(native_only), Depends(track_admin_actor)],
    response_model=TaskActionResult,
    response_model_exclude_unset=True,
)
def retag_library_endpoint(
    db: Database = Depends(get_db),
    plex_client: Optional[Any] = Depends(get_media_client),
    _admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    """Triggers whole-library retag as a background task."""
    from trackseerr.api.routes.system.tasks import trigger_library_retag

    return trigger_library_retag(db, plex_client)



