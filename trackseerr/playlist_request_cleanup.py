"""One-time startup cleanup for playlist requests closed by the wrong song version and orphaned missing tracks."""

from __future__ import annotations

import logging
import sqlite3
import threading
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

from trackseerr.library_manager import get_library_mode
from trackseerr.models import RequestStatus, Track
from trackseerr.native_match import resolve_playlist_library_hits
from trackseerr.redaction import safe_exc
from trackseerr.request_catalog import _base_title_key
from trackseerr.track_matching import _title_qualifiers

logger = logging.getLogger(__name__)

CLEANUP_KV_KEY = "playlist_request_cleanup_v1"

StopFn = Callable[[], bool] | None


def _mismatched_owned_titles(
    title: str,
    owned_titles: list[str],
    req_quals: frozenset[str],
) -> list[str]:
    """Return owned titles for the same song when none matches ``req_quals``."""
    req_base = _base_title_key(title)
    same_song = [t for t in owned_titles if _base_title_key(t) == req_base]
    if not same_song:
        return []
    if any(_title_qualifiers(t) == req_quals for t in same_song):
        return []
    return same_song


def reopen_wrong_version_requests(db: Any) -> int:
    """Reopen the newest available playlist track request per (artist, title) when only another version is owned."""
    rows = db.list_requests(status=RequestStatus.AVAILABLE)
    seen_keys: set[tuple[str, str]] = set()
    owned_cache: dict[str, list[str]] = {}
    reopened = 0

    for row in rows:
        if row.get("item_type") != "track" or row.get("trigger") != "playlist":
            continue
        artist = str(row.get("artist") or "").strip()
        title = str(row.get("title") or "").strip()
        if not artist or not title:
            continue

        key = (artist.lower(), title.lower())
        if key in seen_keys:
            continue
        seen_keys.add(key)

        req_quals = _title_qualifiers(title)
        if not req_quals:
            continue

        artist_key = artist.lower()
        if artist_key not in owned_cache:
            owned_cache[artist_key] = db.list_owned_track_titles_for_artist_name(artist)

        wrong_versions = _mismatched_owned_titles(title, owned_cache[artist_key], req_quals)
        if not wrong_versions:
            continue

        req_id = str(row["id"])
        db.update_request_status(req_id, RequestStatus.PROCESSING)
        db.reset_request_catalog(req_id)
        logger.info(
            "Reopened request %s (%s - %s): the library only has a different version (%s)",
            req_id,
            artist,
            title,
            ", ".join(wrong_versions),
        )
        reopened += 1

    return reopened


def _collect_orphaned_ids_for_playlist(
    db: Any,
    playlist_id: str,
    requested_keys: set[tuple[str, str]],
) -> list[int]:
    """Return missing_tracks IDs in ``playlist_id`` that are stamped but neither requested nor owned."""
    orphan_ids: list[int] = []
    for row in db.get_missing_tracks(playlist_id):
        if not row.get("list_applied_at"):
            continue
        artist = str(row.get("artist") or "")
        title = str(row.get("title") or "")
        if (artist.lower(), title.lower()) in requested_keys:
            continue
        hits, _ = resolve_playlist_library_hits(
            db, [Track(title=title, artist=artist, album=str(row.get("album") or ""))]
        )
        if not hits:
            orphan_ids.append(int(row["id"]))
    return orphan_ids


def unstamp_orphaned_playlist_tracks(db: Any) -> int:
    """Clear list_applied_at on track-mode playlist missing rows that have no request and no library hit."""
    requested_keys = {
        (str(r.get("artist") or "").lower(), str(r.get("title") or "").lower())
        for r in db.list_requests()
    }
    orphan_ids: list[int] = []
    for playlist in db.list_playlists():
        if playlist.get("monitor_mode") not in ("track", None):
            continue
        orphan_ids.extend(_collect_orphaned_ids_for_playlist(db, str(playlist["id"]), requested_keys))

    cleared = db.clear_missing_tracks_list_applied(orphan_ids) if orphan_ids else 0
    logger.info("Unstamped %d orphaned playlist missing track(s)", cleared)
    return cleared


def run_startup_playlist_request_cleanup(db: Any, stopping: StopFn = None) -> bool:
    """Run the one-time playlist request cleanup and record the completion marker."""
    if db.get_kv(CLEANUP_KV_KEY) is not None or get_library_mode(db) == "lidarr":
        return False
    try:
        reopened = reopen_wrong_version_requests(db)
        if stopping is not None and stopping():
            return False
        unstamped = unstamp_orphaned_playlist_tracks(db)
        if stopping is not None and stopping():
            return False
        db.set_kv(CLEANUP_KV_KEY, datetime.now(timezone.utc).isoformat())
    except sqlite3.Error as exc:
        logger.error("Startup playlist request cleanup failed, will retry next start: %s", safe_exc(exc))
        logger.debug("Playlist request cleanup traceback", exc_info=True)
        return False

    logger.info(
        "Playlist request cleanup: %d request(s) reopened, %d playlist track(s) queued to request again",
        reopened,
        unstamped,
    )
    return True


def start_startup_playlist_request_cleanup(db: Any, stopping: StopFn = None) -> threading.Thread | None:
    """Starts the one-time playlist request cleanup on a daemon thread in native mode; None when not needed."""
    if get_library_mode(db) == "lidarr" or db.get_kv(CLEANUP_KV_KEY) is not None:
        return None
    thread = threading.Thread(
        target=run_startup_playlist_request_cleanup,
        args=(db, stopping),
        daemon=True,
        name="StartupPlaylistRequestCleanup",
    )
    thread.start()
    return thread
