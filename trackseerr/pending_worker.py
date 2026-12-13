"""Pending-release tick: grabs releases whose delay window has elapsed through the normal grab path."""

from __future__ import annotations

from datetime import datetime, timedelta
import logging
import sqlite3
import threading
import time
from typing import Any, Optional

from trackseerr import delay_gate
from trackseerr.acquisition_coordinator import _extract_info_hash, _slskd_cooldown_entry, acquisition_coordinator
from trackseerr.backlog_worker import _pending_active_downloads, _warned_unplaced
from trackseerr.exclusions import find_exclusion
from trackseerr.item_history import TRIGGER_SYSTEM, TRIGGER_UPGRADE, GrabTrigger
from trackseerr.library_manager import MODE_NATIVE, ModeChanged, retry_stuck_lidarr_requests, work_guard
from trackseerr.storage import Database
from trackseerr.task_manager import TRIGGER_SCHEDULED, record_finished_run

logger = logging.getLogger(__name__)


MAX_ATTEMPTS = 5
MAX_BACKOFF_MIN = 30
MIN_TTL = timedelta(hours=24)
_DEAD_REQUEST_STATUSES = frozenset({"rejected", "denied", "cancelled", "canceled", "available", "fulfilled"})
_LIVE_DOWNLOAD_STATUSES = ["queued", "downloading", "completed", "importing", "warning"]


def backoff_minutes(attempts: int) -> int:
    """1, 2, 4, ... minutes after the 1st, 2nd, 3rd failure, capped at ``MAX_BACKOFF_MIN``."""
    return min(2 ** max(0, attempts - 1), MAX_BACKOFF_MIN)


def _drop(db: Database, row: dict[str, Any], reason: str, *, record_event: bool = False) -> bool:
    """Claims then discards a row. Never logs ``payload_json`` (download URLs can embed indexer API keys)."""
    claimed = db.claim_pending_release(row["id"])
    if claimed is None:
        return False
    logger.info(
        "Dropped pending release %s ('%s' by '%s'): %s", row["id"], row.get("title"), row.get("artist_name"), reason
    )
    if record_event:
        try:
            db.record_event(
                "pending_release_dropped",
                f"Dropped delayed release '{row.get('title')}': {reason}",
                source="PendingReleaseWorker",
                severity="warning",
                details={
                    "pending_id": row["id"],
                    "title": row.get("title"),
                    "artist": row.get("artist_name"),
                    "request_id": row.get("request_id"),
                    "reason": reason,
                },
            )
        except sqlite3.Error as exc:
            logger.warning("Could not record the pending-release drop event: %s", type(exc).__name__)
    return True


def _active_download_reason(db: Database, row: dict[str, Any], request_id: Any) -> Optional[str]:
    """Why an active download makes the parked row pointless (same request/release, or its album downloading whole)."""
    release_title = str(row.get("title") or "").strip().casefold()
    row_album = str(row.get("album_id") or "")
    for dl in _pending_active_downloads(db.list_active_downloads(_LIVE_DOWNLOAD_STATUSES)):
        if dl.get("hidden_from_queue"):
            continue
        if (
            row.get("track_id")
            and row_album
            and not dl.get("track_id")
            and str(dl.get("album_id") or "") == row_album
            and not _warned_unplaced(dl)
        ):
            return "its album is downloading as one release"
        if (request_id and dl.get("request_id") == request_id) or (
            release_title and str(dl.get("title") or "").strip().casefold() == release_title
        ):
            return "item already has an active download"
    return None


def _native_unwanted_reason(db: Database, row: dict[str, Any]) -> Optional[str]:
    """Why a native pending row (no ``request_id``) should be dropped because its library item is gone or unmonitored."""
    track_id = row.get("track_id")
    album_id = row.get("album_id")
    artist_id: Any = None
    if track_id:
        track = db.get_library_track(str(track_id))
        if track is None:
            return "track no longer exists"
        if not track.get("monitored"):
            return "track is unmonitored"
        album_id = track.get("album_id") or album_id
        artist_id = track.get("artist_id")
    if album_id:
        album = db.get_library_album(str(album_id))
        if album is None:
            return "album no longer exists"
        if not album.get("monitored"):
            return "album is unmonitored"
        artist_id = album.get("artist_id") or artist_id
    if artist_id:
        artist = db.get_library_artist(str(artist_id))
        if artist is None:
            return "artist no longer exists"
        if not artist.get("monitored"):
            return "artist is unmonitored"
    return None


def stale_reason(db: Database, row: dict[str, Any], now: datetime) -> Optional[str]:
    """Why a due row must be dropped instead of grabbed (None when it is still wanted)."""
    try:
        added = delay_gate.parse_ts(row["added_at"])
        release = delay_gate.parse_ts(row["release_at"])
        if now > release + max(MIN_TTL, 2 * (release - added)):
            return "expired (more than max(24h, 2x delay) past release time)"
    except (KeyError, TypeError, ValueError):
        pass  # unreadable timestamps: let the grab path decide

    item_type = row.get("item_type") or "track"
    artist = row.get("artist_name") or ""
    album = row.get("album")
    payload = row.get("payload") or {}
    item_title = payload.get("item_title") or (album if item_type == "album" else row.get("title"))
    hit = find_exclusion(
        db,
        artist=artist,
        title=item_title if item_type == "track" else None,
        album=album if item_type == "track" else item_title,
    )
    if hit is not None:
        return f"excluded: {hit.describe()}"

    request_id = row.get("request_id")
    if request_id:
        req = db.get_request(str(request_id))
        if req is None:
            return "request no longer exists"
        req_status = str(req.get("status") or "").lower()
        # A fulfilled request still below cutoff keeps its delayed upgrades (they are not dead).
        live_upgrade = (
            payload.get("upgrade_floor") is not None
            and req_status in ("available", "fulfilled")
            and req.get("cutoff_met") == 0
        )
        if req_status in _DEAD_REQUEST_STATUSES and not live_upgrade:
            return f"request is {req.get('status')}"
    else:
        native_reason = _native_unwanted_reason(db, row)
        if native_reason:
            return native_reason

    upgrade = payload.get("upgrade_floor") is not None
    if not upgrade:
        item_title = payload.get("item_title") or ""
        if item_title and db.library_item_has_file(
            row.get("artist_name") or "", item_title, row.get("album"), row.get("item_type") or "track"
        ):
            return "item already has a file in the library"

    cand = payload.get("candidate") or {}
    download_reason = _active_download_reason(db, row, request_id)
    if download_reason:
        return download_reason

    try:
        candidate = delay_gate.candidate_from_dict(cand)
        if db.is_blocklisted(
            release_title=candidate.title or None,
            release_guid=candidate.download_id or None,
            info_hash=_extract_info_hash(candidate),
        ):
            return "release is blocklisted"
        if _slskd_cooldown_entry(db, candidate) is not None:
            return "Soulseek user is cooling down"
    except (TypeError, ValueError) as exc:
        logger.warning("Could not check the blocklist for pending release %s: %s", row.get("id"), exc)
    return None


def grab_pending(
    db: Database,
    row: dict[str, Any],
    *,
    count_failure: bool = True,
    trigger_override: Optional[GrabTrigger] = None,
    delay_override: bool = False,
) -> dict[str, Any]:
    """Claims one pending row (atomic delete) and grabs it now, skipping the delay gate.

    A row another path already claimed yields ``{"success": False, "claimed_elsewhere": True}``. When the grab fails
    the row is put back; with ``count_failure`` its attempt counter and backoff advance, and after ``MAX_ATTEMPTS``
    failures it is dropped for good (with a system event). ``trigger_override`` replaces the stored trigger (a manual
    "Grab now" must not replay the automatic one).
    """
    claimed = db.claim_pending_release(row["id"])
    if claimed is None:
        return {"success": False, "claimed_elsewhere": True, "message": "Pending release was already grabbed or removed"}
    payload = claimed.get("payload") or {}
    candidate = delay_gate.candidate_from_dict(payload.get("candidate") or {})

    item_type = claimed.get("item_type") or "track"
    artist = claimed.get("artist_name") or candidate.artist
    album = claimed.get("album")
    item_title = payload.get("item_title") or (album if item_type == "album" else (candidate.title or claimed.get("title")))
    hit = find_exclusion(
        db,
        artist=artist,
        title=item_title if item_type == "track" else None,
        album=album if item_type == "track" else item_title,
    )
    if hit is not None:
        logger.info(
            "Dropped pending release %s ('%s' by '%s'): %s",
            claimed["id"],
            claimed.get("title"),
            artist,
            hit.describe(),
        )
        return {"success": False, "excluded": True, "message": hit.describe()}

    failed = False
    result: dict[str, Any] = {}
    try:
        with work_guard(db, MODE_NATIVE):
            grab_kwargs: dict[str, Any] = {}
            if delay_override:
                grab_kwargs["delay_override"] = True
            result = acquisition_coordinator.grab_candidate(
                db,
                candidate,
                parsed_quality=claimed.get("quality"),
                score=int(payload.get("score") or 0),
                artist=claimed.get("artist_name") or candidate.artist,
                album=album or (item_title if item_type == "album" else None),
                item_type=item_type,
                request_id=claimed.get("request_id"),
                track_id=claimed.get("track_id"),
                album_id=claimed.get("album_id"),
                upgrade=payload.get("upgrade_floor") is not None,
                trigger=trigger_override
                or GrabTrigger.from_dict(payload.get("trigger"))
                or GrabTrigger(TRIGGER_UPGRADE if payload.get("upgrade_floor") is not None else TRIGGER_SYSTEM),
                **grab_kwargs,
            )
        if result.get("peer_unavailable"):
            from trackseerr import acquisition_worker

            peer_user = result.get("peer_username") or "unknown"
            logger.info("Dropped pending release %s: Soulseek user %s is offline", claimed["id"], peer_user)
            acquisition_worker._research_after_failure(
                db,
                {
                    "id": claimed["id"],
                    "track_id": claimed.get("track_id"),
                    "album_id": claimed.get("album_id"),
                    "request_id": claimed.get("request_id"),
                },
                "peer offline",
            )
            return result
        if result.get("collecting"):
            logger.info(
                "Dropped pending release %s ('%s' by '%s'): getting it myself",
                claimed["id"],
                claimed.get("title"),
                artist,
            )
            return result
        failed = not result.get("success")
        return result
    except ModeChanged:
        raise
    except (sqlite3.Error, ValueError, OSError):
        failed = True
        raise
    finally:
        if (failed or not result.get("success")) and not result.get("peer_unavailable") and not result.get("collecting"):
            _requeue_failed(db, claimed, count_failure and failed, result.get("message"))


def _requeue_failed(db: Database, claimed: dict[str, Any], count: bool, message: Any) -> None:
    attempts = int(claimed.get("attempts") or 0)
    if not count:
        db.restore_pending_release(claimed)
        return
    attempts += 1
    if attempts >= MAX_ATTEMPTS:
        logger.info(
            "Dropped pending release %s ('%s' by '%s'): failed %d times (last: %s)",
            claimed["id"], claimed.get("title"), claimed.get("artist_name"), attempts, message,
        )
        try:
            db.record_event(
                "pending_release_dropped",
                f"Dropped delayed release '{claimed.get('title')}' after {attempts} failed grabs",
                source="PendingReleaseWorker",
                severity="warning",
                details={
                    "pending_id": claimed["id"],
                    "title": claimed.get("title"),
                    "artist": claimed.get("artist_name"),
                    "request_id": claimed.get("request_id"),
                    "reason": f"repeated failure: {message}",
                    "attempts": attempts,
                },
            )
        except sqlite3.Error as exc:
            logger.warning("Could not record the pending-release drop event: %s", type(exc).__name__)
        return
    nxt = delay_gate._iso(delay_gate.utcnow() + timedelta(minutes=backoff_minutes(attempts)))
    db.restore_pending_release(claimed, attempts=attempts, next_attempt_at=nxt)


def release_due(db: Database, now: Optional[datetime] = None) -> dict[str, int]:
    """One tick: grab every due pending release after re-validating it. Failures back off; stale rows are dropped."""
    now = now or delay_gate.utcnow()
    try:
        db.prune_delay_windows_served(delay_gate._iso(now - timedelta(days=30)))
    except sqlite3.Error as exc:
        logger.warning("Could not prune served delay windows: %s", exc)
    due = db.list_pending_releases(due_before=delay_gate._iso(now))
    released = failed = dropped = 0
    for row in due:
        try:
            reason = stale_reason(db, row, now)
            if reason:
                if _drop(db, row, reason):
                    dropped += 1
                continue
            try:
                db.mark_delay_window_served(
                    row["item_key"],
                    row.get("protocol") or "",
                    delay_gate._iso(now),
                    row.get("album_id"),
                    row.get("track_id"),
                    row.get("request_id"),
                )
            except sqlite3.Error as exc:
                logger.warning("Could not mark delay window served for %s: %s", row["item_key"], exc)
            result = grab_pending(db, row)
        except ModeChanged:
            logger.debug("Pending release tick: library manager is Lidarr; leaving %d item(s) queued", len(due))
            break
        except (sqlite3.Error, ValueError, OSError) as exc:
            logger.error("Pending release %s ('%s') failed: %s", row["id"], row["title"], exc)
            failed += 1
            continue
        if result.get("claimed_elsewhere"):
            continue
        if result.get("collecting"):
            dropped += 1
            continue
        if result.get("success"):
            released += 1
        else:
            failed += 1
            logger.warning(
                "Pending release %s ('%s') could not be grabbed yet: %s", row["id"], row["title"], result.get("message")
            )
    return {"due": len(due), "released": released, "failed": failed, "dropped": dropped}


class PendingReleaseWorker:
    """Daemon thread that runs ``release_due`` on a short interval."""

    def __init__(self) -> None:
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self.released = 0
        self.errors = 0

    def start(self, db: Database, interval_seconds: int = 60) -> bool:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._stop_event.clear()

            def _loop() -> None:
                while not self._stop_event.is_set():
                    try:
                        tick_started = time.monotonic()
                        stats = release_due(db)
                        self.released += stats["released"]
                        if stats["released"] or stats.get("failed") or stats.get("dropped"):  # idle ticks are not history
                            record_finished_run(
                                db,
                                "pending_releases",
                                TRIGGER_SCHEDULED,
                                tick_started,
                                f"released={stats['released']}, failed={stats.get('failed', 0)}, dropped={stats.get('dropped', 0)}",
                            )
                        retry_started = time.monotonic()
                        resent = retry_stuck_lidarr_requests(db)  # Lidarr mode only; never raises
                        if resent:
                            record_finished_run(
                                db, "lidarr_request_retry", TRIGGER_SCHEDULED, retry_started, f"resent={resent}"
                            )
                    except sqlite3.Error as exc:
                        self.errors += 1
                        logger.error("PendingReleaseWorker tick failed: %s", exc)
                    except Exception:  # keep the loop alive; logged with traceback
                        self.errors += 1
                        logger.exception("Unexpected error in PendingReleaseWorker tick")
                    slept = 0.0
                    while slept < interval_seconds and not self._stop_event.is_set():
                        step = min(1.0, interval_seconds - slept)
                        self._stop_event.wait(step)
                        slept += step

            self._thread = threading.Thread(target=_loop, daemon=True, name="PendingReleaseWorkerThread")
            self._thread.start()
            return True

    def stop(self, timeout: float = 5.0) -> None:
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)


pending_worker = PendingReleaseWorker()
