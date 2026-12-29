"""Weekly cleanup of cached artwork for unmonitored, unowned music not viewed in 90 days."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
from pathlib import Path
import threading
from typing import TYPE_CHECKING, Any, Callable, Optional

if TYPE_CHECKING:
    from trackseerr.task_manager import RunHandle

from trackseerr import art_pipeline, art_thumbs
from trackseerr.storage import Database

logger = logging.getLogger(__name__)

UNOWNED_ART_MAX_AGE_DAYS = 90
NEVER_VIEWED_GRACE_DAYS = 14
TASK_ID = "unowned_art_cleanup"

_cleanup_lock = threading.Lock()


def _parse_served_at(raw: str) -> Optional[datetime]:
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _unlink_file(path: Path) -> tuple[bool, int]:
    """Unlink ``path`` if present, returning ``(unlinked, bytes_freed)``."""
    try:
        size = path.stat().st_size if path.exists() else 0
    except OSError:
        size = 0
    try:
        path.unlink(missing_ok=True)
        return True, size
    except OSError as exc:
        logger.warning("Failed to remove cached art %s: %s", path, exc)
        return False, 0


def _collect_thumb_paths(src: Path, thumb_dir: Path) -> list[Path]:
    paths: list[Path] = []
    for size in art_thumbs.THUMB_SIZES:
        key = art_thumbs.thumb_key(src, size)
        if key is not None:
            stem, _ = key
            paths.append(thumb_dir / f"{stem}.jpg")
    return paths


def _clean_row(
    db: Database,
    kind: str,
    row: dict[str, Any],
    settings: Optional[dict[str, Any]],
    cutoff: datetime,
    pending_stamps: list[tuple[str, Optional[str]]],
    stats: dict[str, int],
) -> None:
    item_id = str(row["id"])
    src = art_pipeline.cached_art_path(kind, item_id)
    if art_thumbs.art_version(src) is None:
        return

    raw_served = row.get("art_last_served_at")
    if not raw_served:
        pending_stamps.append((item_id, raw_served))
        stats["stamped"] += 1
        return

    served_at = _parse_served_at(str(raw_served))
    if served_at is None:
        logger.warning("Invalid art_last_served_at %r for %s %s; queueing stamp", raw_served, kind, item_id)
        pending_stamps.append((item_id, raw_served))
        stats["stamped"] += 1
        return

    if served_at >= cutoff:
        return

    # Compute thumbnail keys before unlinking src because thumb_key depends on src.stat().
    thumb_paths = _collect_thumb_paths(src, art_pipeline.thumb_dir())
    freed = 0
    for thumb_path in thumb_paths:
        _, thumb_bytes = _unlink_file(thumb_path)
        freed += thumb_bytes

    cover_removed, cover_bytes = _unlink_file(src)
    freed += cover_bytes
    if not cover_removed:
        return

    stats["removed"] += 1
    stats["bytes_freed"] += freed
    new_src = art_pipeline.resolve_served_art(kind, row, settings, db)
    db.set_library_art_version(kind, item_id, art_thumbs.art_version(new_src) if new_src else None)


def _flush_stamps(
    db: Database, kind: str, pending_stamps: list[tuple[str, Optional[str]]], stamp_iso: str
) -> None:
    if pending_stamps:
        db.stamp_art_served_if_null(kind, pending_stamps, stamp_iso)
        pending_stamps.clear()


def cleanup(
    db: Database,
    now: Optional[datetime] = None,
    should_stop: Optional[Callable[[], bool]] = None,
    handle: Optional[RunHandle] = None,
    batch: int = 500,
) -> dict[str, int]:
    """Removes cached artwork for unmonitored, unowned artists/albums not served in ``UNOWNED_ART_MAX_AGE_DAYS``."""
    ref_now = now or datetime.now(timezone.utc)
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)
    cutoff = ref_now - timedelta(days=UNOWNED_ART_MAX_AGE_DAYS)
    stamp_iso = (ref_now - timedelta(days=UNOWNED_ART_MAX_AGE_DAYS - NEVER_VIEWED_GRACE_DAYS)).isoformat()

    stats = {"checked": 0, "removed": 0, "stamped": 0, "bytes_freed": 0}
    settings = db.get_media_management_settings()
    total = 0
    if handle is not None:
        total = db.count_unowned_art_rows("artist") + db.count_unowned_art_rows("album")
        handle.set_progress(0, total)

    for kind in ("artist", "album"):
        if handle is not None:
            handle.stage = "Artists" if kind == "artist" else "Albums"
        after = ""
        while True:
            rows = db.list_unowned_art_rows(kind, after, batch)
            if not rows:
                break
            pending_stamps: list[tuple[str, Optional[str]]] = []
            for row in rows:
                if should_stop is not None and should_stop():
                    _flush_stamps(db, kind, pending_stamps, stamp_iso)
                    return stats
                after = str(row["id"])
                stats["checked"] += 1
                _clean_row(db, kind, row, settings, cutoff, pending_stamps, stats)
                if handle is not None:
                    handle.set_progress(stats["checked"], total)
            _flush_stamps(db, kind, pending_stamps, stamp_iso)
    return stats


def run_cleanup_task(
    db: Database, trigger: str, should_stop: Optional[Callable[[], bool]] = None
) -> dict[str, int]:
    """Runs one recorded unowned artwork cleanup pass (task history + job queue)."""
    from trackseerr.job_tracker import track_job
    from trackseerr.task_manager import record_task_run, register_manual_run, unregister_manual_run

    with _cleanup_lock:
        with record_task_run(db, TASK_ID, trigger) as run, track_job(
            TASK_ID, "Unowned Artwork Cleanup"
        ) as job:
            register_manual_run(TASK_ID, run)

            def _stop() -> bool:
                return run.stop_event.is_set() or bool(should_stop is not None and should_stop())

            try:
                stats = cleanup(db, should_stop=_stop, handle=run)
            finally:
                unregister_manual_run(TASK_ID, run)

            interrupted = _stop()
            removed = stats["removed"]
            bytes_freed = stats["bytes_freed"]
            checked = stats["checked"]
            run.message = job.message = (
                f"removed {removed:,} covers ({bytes_freed / 1e6:.1f} MB), checked {checked:,}"
            )
            run.cancelled = job.cancelled = interrupted
            return stats


class ArtCacheCleanupScheduler:
    """Daemon loop that runs unowned artwork cleanup when its interval has passed since the last finished run."""

    def __init__(self) -> None:
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._lock = threading.Lock()

    def start(
        self, db: Database, interval_fn: Callable[[], float], initial_delay: float = 600.0, poll_seconds: float = 30.0
    ) -> bool:
        from trackseerr.task_manager import seconds_until_due

        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._stop_event.clear()

        def _loop() -> None:
            if self._stop_event.wait(initial_delay):
                return
            while not self._stop_event.is_set():
                paused_fn = getattr(interval_fn, "paused", None)
                if callable(paused_fn) and paused_fn():
                    if self._stop_event.wait(poll_seconds):
                        return
                    continue
                if seconds_until_due(db, TASK_ID, interval_fn()) <= 0:
                    try:
                        run_cleanup_task(db, "scheduled", should_stop=self._stop_event.is_set)
                    except Exception as exc:  # the failed run is recorded; keep the schedule alive
                        from trackseerr.redaction import safe_exc

                        logger.error("Scheduled unowned artwork cleanup failed: %s", safe_exc(exc))
                        logger.debug("Scheduled unowned artwork cleanup traceback", exc_info=True)
                        if self._stop_event.wait(poll_seconds):
                            return
                        continue
                if self._stop_event.wait(poll_seconds):
                    return

        self._thread = threading.Thread(target=_loop, daemon=True, name="ArtCacheCleanupScheduler")
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread() and thread.is_alive():
            thread.join(timeout=5.0)


art_cache_cleanup_scheduler = ArtCacheCleanupScheduler()
