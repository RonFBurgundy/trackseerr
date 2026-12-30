"""Scheduled Plex sweep that turns low star ratings into media issues."""

from __future__ import annotations

import logging
import sqlite3
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Optional

import requests
from plexapi.exceptions import BadRequest, NotFound, PlexApiException, Unauthorized

from trackseerr import path_mapping
from trackseerr.clients.plex import PlexCloudCallsBlocked, music_sections
from trackseerr.config import Config
from trackseerr.media_servers import registry
from trackseerr.redaction import safe_exc
from trackseerr.scrobbling import PLEX_ADMIN_USERNAME_KEY
from trackseerr.storage import Database
from trackseerr.task_manager import TRIGGER_SCHEDULED, record_task_run, wait_for_next_cycle

logger = logging.getLogger(__name__)

_PAGE_SIZE = 500
_SKIP_USER_ERRORS = (NotFound, BadRequest, Unauthorized, PlexCloudCallsBlocked, requests.RequestException)


@dataclass
class RatedTrack:
    """A Plex track with a star rating at or below the configured threshold."""

    item_id: str
    stars: float
    title: str
    artist: str
    album: str
    path: str


def _first_part_path(track: Any) -> str:
    """Return the first media part's file path for a Plex track, or '' if absent."""
    for media in getattr(track, "media", None) or []:
        for part in getattr(media, "parts", None) or []:
            file_path = str(getattr(part, "file", "") or "")
            if file_path:
                return file_path
    return ""


def _parse_rated_track(track: Any, max_stars: int) -> Optional[RatedTrack]:
    """Validate a Plex track's userRating in Python and build a RatedTrack, or None."""
    raw_rating = getattr(track, "userRating", None)
    if raw_rating is None:
        return None
    try:
        rating_val = float(raw_rating)
    except (TypeError, ValueError):
        return None
    if not (0 < rating_val <= max_stars * 2):
        return None
    item_id = str(getattr(track, "ratingKey", "") or "")
    if not item_id:
        return None
    return RatedTrack(
        item_id=item_id,
        stars=rating_val / 2.0,
        title=str(getattr(track, "title", "") or ""),
        artist=str(getattr(track, "originalTitle", None) or getattr(track, "grandparentTitle", None) or ""),
        album=str(getattr(track, "parentTitle", None) or ""),
        path=_first_part_path(track),
    )


def read_low_ratings(server_handle: Any, music_section: str, max_stars: int) -> list[RatedTrack]:
    """Read tracks from Plex music sections rated at or below ``max_stars`` (1-5)."""
    results: list[RatedTrack] = []
    # Plex's >>= and <<= filter operators are strict (< / >), so widen the query and re-check in Python.
    filters = {"userRating>>=": 0, "userRating<<=": max_stars * 2 + 1}
    for section in music_sections(server_handle, music_section or None):
        start = 0
        while True:
            tracks = list(
                section.search(
                    libtype="track",
                    filters=filters,
                    container_start=start,
                    container_size=_PAGE_SIZE,
                )
            )
            for track in tracks:
                parsed = _parse_rated_track(track, max_stars)
                if parsed is not None:
                    results.append(parsed)
            if len(tracks) < _PAGE_SIZE:
                break
            start += len(tracks)
    return results


def match_library_track(db: Database, record: registry.ServerRecord, path: str) -> Optional[str]:
    """Map a server file path to a local library track_id, or None if unmatched."""
    if not path:
        return None
    pm = record.path_mapping
    mapping: Optional[tuple[str, str]] = None
    if pm and ("server_prefix" in pm or "local_prefix" in pm):
        mapping = (str(pm.get("server_prefix") or ""), str(pm.get("local_prefix") or ""))
    mapped = path_mapping.apply_mapping(path, mapping, relative=False, music_root="")
    row = db.get_library_file_by_path(mapped)
    if row is None and mapped != path:
        row = db.get_library_file_by_path(path)
    return str(row["track_id"]) if row and row.get("track_id") else None


def user_server_handles(db: Database, plex_client: Any) -> list[tuple[dict[str, Any], Any]]:
    """Resolve a Plex server handle for each TrackSeerr user who has a Plex account on it."""
    admin_username = plex_client._get_admin_username() or db.get_scrobble_state(PLEX_ADMIN_USERNAME_KEY) or None
    handles: list[tuple[dict[str, Any], Any]] = []
    for user in db.list_users():
        try:
            handle = plex_client.get_user_server(user["username"], admin_username)
        except _SKIP_USER_ERRORS as exc:
            logger.info("rating issues: skipping user %s: %s", user["username"], safe_exc(exc))
            continue
        handles.append((user, handle))
    return handles


def _format_stars(stars: float) -> str:
    """Format a 0.5-5.0 star rating as '1 star', '2 stars', or '1.5 stars'."""
    text = f"{stars:.1f}".rstrip("0").rstrip(".")
    return f"{text} star" if text == "1" else f"{text} stars"


def flag_rating(
    db: Database,
    record: registry.ServerRecord,
    user: dict[str, Any],
    rt: RatedTrack,
    *,
    create_issue: bool,
) -> Optional[str]:
    """Record a low rating flag and optionally create or attach to a media issue.

    Returns the issue id created or attached to, or None.
    """
    if db.get_rating_flag(record.id, user["id"], rt.item_id) is not None:
        db.upsert_rating_flag(record.id, user["id"], rt.item_id, rt.stars, None, None)
        return None

    track_id = match_library_track(db, record, rt.path)
    if not create_issue:
        db.upsert_rating_flag(record.id, user["id"], rt.item_id, rt.stars, track_id, None)
        return None

    stars_text = _format_stars(rt.stars)
    if track_id:
        existing = db.find_open_rating_issue_for_track(track_id)
        if existing is not None:
            issue_id = str(existing["id"])
            db.add_issue_comment(
                issue_id,
                None,
                f"Also rated {stars_text} by {user['username']} in {record.name}.",
                is_admin=False,
                is_system=True,
            )
            db.upsert_rating_flag(record.id, user["id"], rt.item_id, rt.stars, track_id, issue_id)
            return issue_id

    owner = db.library_track_owner_ids(track_id) if track_id else None
    album_id = owner[0] if owner else None
    issue_id = uuid.uuid4().hex
    details = f"Rated {stars_text} in {record.name}." + (
        f" Server file: {rt.path}" if not track_id and rt.path else ""
    )
    db.create_issue(
        {
            "id": issue_id,
            "user_id": user["id"],
            "media_title": rt.title,
            "artist": rt.artist,
            "issue_type": "low_rating",
            "problem_details": details,
            "album_id": album_id,
            "track_id": track_id,
            "item_type": "track" if track_id else None,
        }
    )
    db.upsert_rating_flag(record.id, user["id"], rt.item_id, rt.stars, track_id, issue_id)
    return issue_id


def clear_fixed_ratings(
    db: Database,
    record: registry.ServerRecord,
    user: dict[str, Any],
    handle: Any,
) -> int:
    """Clear Plex star ratings for resolved low-rating issues on ``record`` for ``user``."""
    if not record.rating_issue_clear_on_fix:
        return 0
    cleared = 0
    for flag in db.list_rating_clears(record.id, user["id"]):
        item_id = str(flag["item_id"])
        try:
            handle.fetchItem(int(item_id)).rate(None)
        except NotFound:
            db.delete_rating_flag(record.id, user["id"], item_id)
            cleared += 1
        except (PlexApiException, requests.RequestException, ValueError) as exc:
            logger.warning(
                "rating issues: failed to clear rating for %s on %s: %s",
                user["username"],
                record.name,
                type(exc).__name__,
            )
        else:
            db.delete_rating_flag(record.id, user["id"], item_id)
            cleared += 1
    return cleared


def sweep_user(
    db: Database,
    record: registry.ServerRecord,
    user: dict[str, Any],
    handle: Any,
    now_iso: str,
) -> dict[str, int]:
    """Sweep low star ratings for one user on one Plex server."""
    cleared = clear_fixed_ratings(db, record, user, handle)
    seen = db.get_rating_sweep(record.id, user["id"])
    create = seen is not None or record.rating_issue_existing
    rated = read_low_ratings(handle, record.music_section, record.rating_issue_max_stars)
    issues = 0
    for rt in rated:
        if flag_rating(db, record, user, rt, create_issue=create) is not None:
            issues += 1
    db.delete_rating_flags_except(record.id, user["id"], {rt.item_id for rt in rated})
    db.mark_rating_sweep(record.id, user["id"], now_iso)
    return {"rated": len(rated), "issues": issues, "cleared": cleared}


def run_rating_issue_sweep(db: Database, config: Config) -> dict[str, int]:
    """Sweep all enabled Plex servers with ROLE_RATING_ISSUES across all users."""
    now_iso = datetime.now(timezone.utc).isoformat()
    servers = 0
    users = 0
    rated = 0
    issues = 0
    cleared = 0
    errors = 0

    for rec, adapter in registry.media_servers(registry.ROLE_RATING_ISSUES, config):
        if rec.kind != "plex":
            logger.debug("rating issues: skipping non-plex server %s (%s)", rec.name, rec.kind)
            continue
        servers += 1
        client = adapter.plex_extras()
        if client is None:
            continue
        for user, handle in user_server_handles(db, client):
            users += 1
            try:
                res = sweep_user(db, rec, user, handle, now_iso)
            except (PlexApiException, requests.RequestException) as exc:
                errors += 1
                logger.warning("rating issues: %s on %s failed: %s", user["username"], rec.name, type(exc).__name__)
            else:
                rated += res["rated"]
                issues += res["issues"]
                cleared += res["cleared"]

    return {
        "servers": servers,
        "users": users,
        "rated": rated,
        "issues": issues,
        "cleared": cleared,
        "errors": errors,
    }


class RatingIssueWorker:
    """Background worker for periodic Plex low-rating issue sweeps."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._is_running = False
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(
        self,
        db: Any,
        config: Any,
        initial_delay: float = 60.0,
        interval_seconds: float = 3600.0,
        interval_fn: Optional[Callable[[], float]] = None,
    ) -> bool:
        with self._lock:
            if self._is_running:
                return False
            self._stop_event.clear()
            self._is_running = True

        cycle_interval = interval_fn or (lambda: float(interval_seconds))

        def _loop() -> None:
            if not self._stop_event.wait(initial_delay):
                while not self._stop_event.is_set():
                    self.run_once(db, config)
                    if wait_for_next_cycle(self._stop_event, cycle_interval):
                        break
            with self._lock:
                self._is_running = False

        self._thread = threading.Thread(target=_loop, daemon=True, name="RatingIssueWorkerThread")
        self._thread.start()
        return True

    def run_once(self, db: Any, config: Any) -> bool:
        """Run one scheduled rating issue sweep under record_task_run."""
        try:
            with record_task_run(db, "rating_issue_sweep", TRIGGER_SCHEDULED) as run:
                result = run_rating_issue_sweep(db, config)
                s = result["servers"]
                u = result["users"]
                r = result["rated"]
                i = result["issues"]
                c = result["cleared"]
                run.message = f"servers={s}, users={u}, low ratings={r}, issues={i}, cleared={c}"
                if result["errors"] and not (r or i or c):
                    run.failed = f"{result['errors']} user sweep(s) failed"
            return True
        except (PlexApiException, requests.RequestException, sqlite3.Error) as exc:
            logger.error("RatingIssueWorker: sweep failed: %s", safe_exc(exc))
            return False

    def stop(self) -> None:
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread() and thread.is_alive():
            thread.join(timeout=5.0)
        with self._lock:
            self._is_running = False


rating_issue_worker = RatingIssueWorker()
