"""Native artwork pipeline: keep derivatives and version tokens ready *before* the browser asks.

Mirrors how Lidarr treats MediaCover: when art lands on disk (a remote cover finished downloading, the scanner found
folder art, an artist was added or refreshed) the 250/500 derivatives are generated right away in the background and
an ``art_version`` token (file mtime + size) is stored on the artist/album row. API payloads then carry
``?v=<token>`` so the response can be cached as immutable, and a request never waits on a resize or a remote fetch.
"""

from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import logging
from pathlib import Path
import sqlite3
import threading
import time
from typing import TYPE_CHECKING, Any, Callable, Optional

if TYPE_CHECKING:
    from trackseerr.task_manager import RunHandle

from trackseerr import art_thumbs, library_manager, read_only, settings_store
from trackseerr.library import find_folder_art
from trackseerr.mediacover import mediacover_service
from trackseerr.storage import Database

logger = logging.getLogger(__name__)

ARTIST_FOLDER_ART = ("artist.jpg", "artist.png", "folder.jpg")
_CATEGORY = {"artist": "artist_poster", "album": "album_cover"}
# Pre-caching one artist walks its covers one at a time on a single worker: bounded, and it never drops work the way
# the request-time pool does when 256 downloads are already queued.
_PRECACHE_DELAY_SECONDS = 0.05
# At most this many artists wait for the pre-cache worker (one per artist, deduped); beyond it work is dropped with a
# log line and heals on the next artist open / refresh / backfill.
_PRECACHE_MAX_PENDING = 256
_precache_lock = threading.Lock()
_precache_executor: Optional[ThreadPoolExecutor] = None
_precache_pending: set[str] = set()
# Set by ``shutdown``; each executor gets its own event so a restart (tests) is not poisoned by an old stop.
_precache_stop = threading.Event()


def thumb_dir() -> Path:
    return mediacover_service.base_dir / "mediacover" / "thumbs"


def _is_remote(url: Any) -> bool:
    return isinstance(url, str) and (url.startswith("http://") or url.startswith("https://"))


def cached_art_path(kind: str, item_id: str) -> Path:
    if kind == "artist":
        return mediacover_service.get_artist_poster_path(item_id)
    return mediacover_service.get_album_cover_path(item_id)


def local_folder_art(kind: str, path: Optional[str]) -> Optional[Path]:
    """The folder art file the serving route would pick for an artist/album ``path`` (None when there is none)."""
    if not path:
        return None
    p = Path(path)
    try:
        if kind == "artist":
            if p.is_dir():
                for name in ARTIST_FOLDER_ART:
                    if (p / name).is_file():
                        return p / name
            return None
        if p.is_dir():
            return find_folder_art(p)
        return p if p.is_file() else None
    except OSError as exc:
        logger.debug("Folder art lookup failed for %s: %s", path, exc)
        return None


def _row_url(kind: str, row: dict[str, Any]) -> Optional[str]:
    return row.get("image_url" if kind == "artist" else "cover_url") or row.get("url")


def _validated_folder_art(kind: str, path: Optional[str], db: Optional[Database]) -> Optional[Path]:
    """Folder art under a media-root-validated ``path`` (None when unapproved, missing, or without art)."""
    if not path:
        return None
    # Lazy: the routes module imports this one at import time.
    from fastapi import HTTPException

    from trackseerr.api.routes.library._shared import validate_media_path

    try:
        validated = validate_media_path(path, db=db)
    except (HTTPException, OSError, RuntimeError, ValueError) as exc:
        logger.debug("Folder art path '%s' rejected: %s", path, exc)
        return None
    return local_folder_art(kind, str(validated))


def resolve_served_art(
    kind: str, row: dict[str, Any], settings: Optional[dict[str, Any]], db: Optional[Database] = None
) -> Optional[Path]:
    """The one local file the artwork route serves for an artist/album ``row``, or None (remote redirect/placeholder).

    The single source of truth for "which file": the routes serve it, and the scanner, ``cache_remote_art`` and the
    backfill version exactly it, so a stored ``art_version`` can never describe a different file than the one served.
    Artists prefer folder art, then the mediacover cache. Albums follow ``prefer_local_artwork`` (default on) between
    folder art and the cache. Folder art goes through ``validate_media_path``. No network, no writes.
    """
    item_id = str(row["id"])
    local = _validated_folder_art(kind, row.get("path"), db)
    cached: Optional[Path] = cached_art_path(kind, item_id)
    if art_thumbs.art_version(cached) is None:
        cached = None
    if kind == "artist" or bool((settings or {}).get("prefer_local_artwork", True)):
        return local or cached
    return cached or local


def _publish(db: Database, kind: str, item_id: str) -> Optional[str]:
    """Generates the served file's derivatives, then stores its version (never before the thumbnails exist)."""
    row = db.get_library_artist(item_id) if kind == "artist" else db.get_library_album(item_id)
    if row is None:
        return None
    src = resolve_served_art(kind, row, db.get_media_management_settings(), db)
    if src is None:
        return None
    art_thumbs.pregenerate(src, thumb_dir())
    version = art_thumbs.art_version(src)
    if version is None or not art_thumbs.has_all_thumbs(src, thumb_dir()):
        return None
    if version != (row.get("art_version") or None):
        db.set_library_art_version(kind, item_id, version)
    return version


def register_served_art(db: Database, kind: str, row: dict[str, Any], settings: Optional[dict[str, Any]]) -> Optional[str]:
    """Versions the file the route serves for ``row`` and makes sure its 250/500 derivatives exist.

    Thumbnails already there: the version is stored (only when it changed) and nothing is scheduled. Otherwise
    generation is queued and the version is published by its completion callback, so a payload never advertises a
    version whose derivatives are not ready; if the backlog drops the item (logged by ``art_thumbs``) the version stays
    unpublished and the next request or the backfill heals it. Returns the published version, else None.
    """
    src = resolve_served_art(kind, row, settings, db)
    if src is None:
        return None
    version = art_thumbs.art_version(src)
    if version is None:
        return None
    if art_thumbs.has_all_thumbs(src, thumb_dir()):
        if version != (row.get("art_version") or None):
            db.set_library_art_version(kind, str(row["id"]), version)
        return version
    item_id = str(row["id"])
    art_thumbs.schedule_pregenerate(src, thumb_dir(), on_done=lambda: _publish(db, kind, item_id))
    return None


def _on_cached(db: Database, kind: str, item_id: str) -> Callable[[Path], None]:
    def _cb(_path: Path) -> None:
        # Runs on the mediacover worker, which is already bounded: generate inline, then publish the version of
        # whichever file is actually served (the download may not be it when folder art is preferred).
        _publish(db, kind, item_id)

    return _cb


def cache_remote_art(db: Database, kind: str, row: dict[str, Any], settings: Optional[dict[str, Any]]) -> Optional[Path]:
    """Ingest-time cache of a remote cover: returns the cached file if present, else queues the download (derivatives
    and the served file's version follow when it lands). Never schedules thumbnail work for art that is already done."""
    item_id = str(row["id"])
    path = mediacover_service.ensure_artwork(
        _CATEGORY[kind], item_id, _row_url(kind, row), on_cached=_on_cached(db, kind, item_id)
    )
    if path is not None:
        register_served_art(db, kind, row, settings)
    return path


_SERVED_STALE_AFTER = timedelta(days=1)


def _is_serve_stale(last_served: Any, now: datetime) -> bool:
    if not last_served:
        return True
    try:
        parsed = datetime.fromisoformat(str(last_served))
    except ValueError:
        return True
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return (now - parsed) >= _SERVED_STALE_AFTER


def _note_served(db: Database, kind: str, row: dict[str, Any]) -> None:
    """Record art_last_served_at at most once per day; never let bookkeeping errors break serving."""
    if read_only.is_read_only():
        return
    now = datetime.now(timezone.utc)
    if not _is_serve_stale(row.get("art_last_served_at"), now):
        return
    try:
        db.mark_library_art_served(kind, str(row["id"]), now.isoformat())
    except sqlite3.Error as exc:
        logger.warning("Could not record art serve for %s %s: %s", kind, row["id"], exc)


def serve_art(db: Database, kind: str, row: dict[str, Any], settings: Optional[dict[str, Any]]) -> Optional[Path]:
    """What the artwork route serves for ``row`` (see ``resolve_served_art``), kicking off a remote download when the
    file that would be preferred is not cached yet, and keeping the stored version in step with the served file."""
    settings = settings or {}
    served = resolve_served_art(kind, row, settings, db)
    cache_missing = art_thumbs.art_version(cached_art_path(kind, str(row["id"]))) is None
    prefers_cache = kind == "album" and not bool(settings.get("prefer_local_artwork", True))
    triggered_cache = False
    if cache_missing and _is_remote(_row_url(kind, row)) and (served is None or prefers_cache):
        cache_remote_art(db, kind, row, settings)
        triggered_cache = True
        served = resolve_served_art(kind, row, settings, db)
    if served is not None:
        register_served_art(db, kind, row, settings)
        _note_served(db, kind, row)
    else:
        if triggered_cache:
            _note_served(db, kind, row)
        if kind in ("album", "artist"):
            url = _row_url(kind, row)
            if not _is_remote(url) or mediacover_service.is_known_bad(url):
                from trackseerr.art_fallback import request_album_cover_fallback, request_artist_image_fallback

                (request_album_cover_fallback if kind == "album" else request_artist_image_fallback)(db, row)
    return served


def _precache_artist(db: Database, artist_id: str, delay: float, stop: Optional[threading.Event] = None) -> int:
    """Downloads the artist image plus covers of albums that are monitored or have files; other covers download when first viewed."""
    fetched = 0
    jobs: list[tuple[str, str, str]] = []
    artist = db.get_library_artist(artist_id)
    if artist is None:
        return 0
    if _is_remote(artist.get("image_url")):
        jobs.append(("artist", artist_id, artist["image_url"]))
    for alb in db.list_precache_album_covers(artist_id):
        if _is_remote(alb.get("cover_url")):
            jobs.append(("album", str(alb["id"]), alb["cover_url"]))
    for kind, item_id, url in jobs:
        if stop is not None and stop.is_set():
            break
        target = cached_art_path(kind, item_id)
        try:
            already = target.is_file() and target.stat().st_size > 0
        except OSError:
            already = False
        try:
            if already:
                _publish(db, kind, item_id)
                continue
            if mediacover_service.cache_image(target, url):
                _publish(db, kind, item_id)
                fetched += 1
        except Exception as exc:
            logger.warning("Art pre-cache of %s %s failed: %s", kind, item_id, exc)
        if delay:
            time.sleep(delay)
    return fetched


def schedule_precache(db: Database, artist_id: str, delay: float = _PRECACHE_DELAY_SECONDS) -> Optional[Future]:
    """Queues a throttled background download of an artist's image and album covers (artist add / refresh).

    Deduped per artist and capped at ``_PRECACHE_MAX_PENDING`` waiting artists (a drop is logged at info).
    """
    global _precache_executor, _precache_stop
    with _precache_lock:
        if artist_id in _precache_pending:
            return None
        if len(_precache_pending) >= _PRECACHE_MAX_PENDING:
            logger.info("Art pre-cache backlog full (%d artists); dropping artist %s", _PRECACHE_MAX_PENDING, artist_id)
            return None
        _precache_pending.add(artist_id)
        if _precache_executor is None:
            _precache_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="art-precache")
            _precache_stop = threading.Event()
        executor, stop = _precache_executor, _precache_stop

    def _job() -> int:
        try:
            if stop.is_set():
                return 0
            return _precache_artist(db, artist_id, delay, stop)
        finally:
            with _precache_lock:
                _precache_pending.discard(artist_id)

    try:
        return executor.submit(_job)
    except RuntimeError as exc:
        with _precache_lock:
            _precache_pending.discard(artist_id)
        logger.warning("Art pre-cache pool unavailable: %s", exc)
        return None


def shutdown() -> None:
    """Stops the background pre-cache and thumbnail pools without waiting: queued work is cancelled, running work
    ends at its next item. Called from the server shutdown hook so interpreter exit never drains a long queue."""
    global _precache_executor
    with _precache_lock:
        executor, _precache_executor = _precache_executor, None
        _precache_stop.set()
        _precache_pending.clear()
    if executor is not None:
        executor.shutdown(wait=False, cancel_futures=True)
    from trackseerr import art_fallback

    art_fallback.shutdown()
    art_thumbs.shutdown()


def _backfill_row(
    kind: str,
    row: dict[str, Any],
    settings: Any,
    db: Database,
    stats: dict[str, int],
    delay: float,
    keep: Optional[set[str]] = None,
    pending_versions: Optional[list[tuple[str, Optional[str]]]] = None,
) -> None:
    wanted = bool(row.get("wanted", 1))
    if not wanted:
        stats["skipped_unwanted"] = stats.get("skipped_unwanted", 0) + 1
    src = resolve_served_art(kind, row, settings, db)
    if src is None:
        return
    did_work = False
    tdir = thumb_dir()
    thumbs_ready = art_thumbs.has_all_thumbs(src, tdir)
    if wanted and not thumbs_ready:
        t0 = time.monotonic()
        art_thumbs.pregenerate(src, tdir)
        stats["generate_ms"] = stats.get("generate_ms", 0) + int((time.monotonic() - t0) * 1000)
        thumbs_ready = art_thumbs.has_all_thumbs(src, tdir)
        if thumbs_ready:
            stats["generated"] += 1
        did_work = True
    if keep is not None:
        source_key = art_thumbs.thumb_source_key(src)
        if source_key is not None:
            keep.add(source_key)
    if thumbs_ready:
        version = art_thumbs.art_version(src)
        if version and version != (row.get("art_version") or None):
            if pending_versions is not None:
                pending_versions.append((str(row["id"]), version))
            else:
                db.set_library_art_version(kind, str(row["id"]), version)
            stats["versioned"] += 1
            did_work = True
    if did_work and delay:
        time.sleep(delay)


def _flush_backfill_versions(db: Database, kind: str, pending_versions: list[tuple[str, Optional[str]]]) -> None:
    if pending_versions:
        db.set_library_art_versions(kind, pending_versions)
        pending_versions.clear()


def _prune_after_pass(
    handle: Optional[RunHandle],
    keep: set[str],
    stats: dict[str, int],
    should_stop: Optional[Callable[[], bool]] = None,
) -> None:
    if handle is not None:
        handle.stage = "Removing unused thumbnails"
    pruned, pruned_bytes = art_thumbs.prune_orphans(
        thumb_dir(), keep, ORPHAN_THUMB_MIN_AGE_SECONDS, should_stop=should_stop
    )
    stats["pruned"] = pruned
    stats["pruned_bytes"] = pruned_bytes
    if pruned > 0:
        logger.info("Art backfill removed %d unused thumbnails (%.1f MB)", pruned, pruned_bytes / (1024 * 1024))


def _backfill_kind(
    kind: str,
    db: Database,
    settings: Any,
    stats: dict[str, int],
    keep: set[str],
    total: int,
    delay: float,
    batch: int,
    should_stop: Optional[Callable[[], bool]],
    handle: Optional[RunHandle],
    on_progress: Optional[Callable[[dict[str, int], int, str], None]],
    paused: Optional[Callable[[], bool]],
) -> bool:
    """Walk one art kind (artist or album) in keyset pages. Returns False if stopped or paused early."""
    stage = "Artists" if kind == "artist" else "Albums"
    if handle is not None:
        handle.stage = stage
    after = ""
    while True:
        if paused is not None and paused():
            stats["paused"] = 1
            return False
        rows = db.list_library_art_rows(kind, after, batch)
        if not rows:
            break
        pending_versions: list[tuple[str, Optional[str]]] = []
        for row in rows:
            if should_stop is not None and should_stop():
                _flush_backfill_versions(db, kind, pending_versions)
                return False
            after = str(row["id"])
            stats["scanned"] += 1
            _backfill_row(kind, row, settings, db, stats, delay, keep=keep, pending_versions=pending_versions)
            if handle is not None:
                handle.set_progress(stats["scanned"], total)
            if on_progress is not None and stats["scanned"] % 500 == 0:
                on_progress(stats, total, stage)
        _flush_backfill_versions(db, kind, pending_versions)
    if on_progress is not None:
        on_progress(stats, total, stage)
    return True


def backfill(
    db: Database,
    delay: float = 0.02,
    batch: int = 200,
    should_stop: Optional[Callable[[], bool]] = None,
    handle: Optional[RunHandle] = None,
    on_progress: Optional[Callable[[dict[str, int], int, str], None]] = None,
    prune_orphans: bool = True,
    paused: Optional[Callable[[], bool]] = None,
) -> dict[str, int]:
    """Pass over art that already exists locally (folder art and the mediacover cache): generates missing derivatives
    for artists and for owned/monitored albums, records missing/changed version tokens, and prunes unused thumbnails.
    Unowned, unmonitored albums are skipped for thumbnail generation (their existing on-demand thumbnails are kept from
    pruning, and their version is published only if all thumbnails already exist).

    Idempotent and resumable: finished items cost two ``stat`` calls and no sleep, so re-running (or restarting after
    an interruption or pause) just skips ahead. Rows are walked by id keyset, so memory stays flat on huge libraries.
    ``paused`` is checked between pages; stopping early skips orphan pruning. ``delay`` throttles only items that
    needed work.
    """
    stats = {
        "scanned": 0,
        "generated": 0,
        "versioned": 0,
        "skipped_unwanted": 0,
        "pruned": 0,
        "pruned_bytes": 0,
        "generate_ms": 0,
    }
    keep: set[str] = set()
    settings = db.get_media_management_settings()
    total = 0
    if handle is not None or on_progress is not None:
        total = db.count_library_art_rows("artist") + db.count_library_art_rows("album")
    if handle is not None:
        handle.set_progress(0, total)
    for kind in ("artist", "album"):
        if not _backfill_kind(
            kind, db, settings, stats, keep, total, delay, batch, should_stop, handle, on_progress, paused
        ):
            return stats
    if prune_orphans:
        _prune_after_pass(handle, keep, stats, should_stop=should_stop)
    return stats


# Bump when derivatives or version tokens change shape so existing libraries are backfilled once more.
ART_PIPELINE_VERSION = 2
BACKFILL_MARKER_KEY = "art_backfill_done_version"
_startup_stop = threading.Event()
_startup_thread: Optional[threading.Thread] = None


def backfill_needed(db: Database) -> bool:
    return db.get_kv(BACKFILL_MARKER_KEY) != str(ART_PIPELINE_VERSION)


_BACKFILL_TASK = "art_thumbnail_backfill"
EVENT_DEBOUNCE_SECONDS = 300.0
ORPHAN_THUMB_MIN_AGE_SECONDS = 7 * 24 * 3600
ART_MAINTENANCE_LOCK = threading.Lock()  # shared by art backfill and cleanup: never two maintenance passes at once
_event_lock = threading.Lock()
_event_last_started: Optional[float] = None
_event_rerun = False  # an event arrived while a maintenance pass was running: go once more afterwards (new art may exist)
_backfill_running = False


def _format_backfill_message(
    stats: dict[str, int],
    user_cancelled: bool,
    shutdown_stopped: bool,
    paused_stopped: bool = False,
) -> str:
    if shutdown_stopped and not user_cancelled:
        return settings_store.INTERRUPTED_RUN_MESSAGE
    if user_cancelled:
        return "interrupted; will resume"
    if paused_stopped:
        return "paused; will resume"
    message = (
        f"scanned {stats['scanned']}, generated {stats['generated']}, "
        f"versioned {stats['versioned']}, removed {stats.get('pruned', 0)} unused thumbnails"
    )
    skipped_unwanted = stats.get("skipped_unwanted", 0)
    if skipped_unwanted > 0:
        message += f", skipped {skipped_unwanted} albums you don't have"
    if stats["generated"] > 0 and stats.get("generate_ms"):
        avg = stats["generate_ms"] // max(stats["generated"], 1)
        message += f", {avg} ms per generated item"
    return message


def run_backfill_task(
    db: Database, trigger: str, should_stop: Optional[Callable[[], bool]] = None
) -> Optional[dict[str, int]]:
    """Runs one recorded backfill pass (task history + job queue). Missing-only: finished items cost two stats.

    Returns the stats, or None when read-only or another maintenance pass is already running (not counted as a run).
    A request that arrived through ``request_backfill_after_event`` while this one ran triggers one more pass.
    Exceptions propagate after being recorded as a failed run.
    """
    from trackseerr import task_manager
    from trackseerr.job_tracker import track_job
    from trackseerr.task_manager import record_task_run, register_manual_run, unregister_manual_run

    global _event_rerun, _backfill_running
    if read_only.is_read_only() or library_manager.get_library_mode(db) == library_manager.MODE_LIDARR:
        return None
    stats: Optional[dict[str, int]] = None
    while True:
        if not ART_MAINTENANCE_LOCK.acquire(blocking=False):
            return stats
        with _event_lock:
            _backfill_running = True
        cancelled = False
        try:
            with record_task_run(db, _BACKFILL_TASK, trigger) as run, track_job(
                _BACKFILL_TASK, "Artwork Thumbnail Backfill"
            ) as job:

                def _update_job(s: dict[str, int], total: int, stage: str) -> None:
                    job.update_message(f"{stage}: {s['scanned']:,} of {total:,} checked, {s['generated']:,} made")

                register_manual_run(_BACKFILL_TASK, run)

                def _shutdown_requested() -> bool:
                    return bool(should_stop is not None and should_stop())

                def _stop() -> bool:
                    return run.stop_event.is_set() or _shutdown_requested() or task_manager.is_shutting_down()

                def _paused() -> bool:
                    return task_manager.is_paused(db, _BACKFILL_TASK)

                try:
                    stats = backfill(
                        db,
                        should_stop=_stop,
                        handle=run,
                        on_progress=_update_job,
                        paused=None if trigger == "manual" else _paused,
                    )
                finally:
                    unregister_manual_run(_BACKFILL_TASK, run)
                shutdown_stopped = _shutdown_requested() or task_manager.is_shutting_down()
                user_cancelled = run.stop_event.is_set() and not task_manager.is_shutting_down()
                paused_stopped = bool(stats.get("paused")) and not shutdown_stopped and not user_cancelled
                interrupted = user_cancelled or shutdown_stopped or paused_stopped
                if interrupted:
                    stats["interrupted"] = 1
                cancelled = interrupted
                run.message = job.message = _format_backfill_message(
                    stats, user_cancelled, shutdown_stopped, paused_stopped=paused_stopped
                )
                run.cancelled = job.cancelled = interrupted
                if not interrupted:
                    db.set_kv(BACKFILL_MARKER_KEY, str(ART_PIPELINE_VERSION))
        finally:
            with _event_lock:
                _backfill_running = False
                ART_MAINTENANCE_LOCK.release()
                again = _event_rerun
                _event_rerun = False
        if not again or cancelled:
            return stats
        trigger = "event"


def _start_event_backfill_thread(db: Database, source: str) -> threading.Thread:
    def _run() -> None:
        try:
            run_backfill_task(db, "event")
        except Exception as exc:  # worker thread boundary: the failed run is recorded; log the cause
            from trackseerr.redaction import safe_exc

            logger.error("Art backfill after %s failed: %s", source, safe_exc(exc))
            logger.debug("Art backfill traceback", exc_info=True)

    thread = threading.Thread(target=_run, daemon=True, name="ArtBackfillEvent")
    thread.start()
    return thread


def request_backfill_after_event(db: Database, source: str) -> Optional[threading.Thread]:
    """Starts a backfill (trigger ``event``) after a library scan or Lidarr import finished, so a new install gets
    artwork without the user doing anything.

    Debounced (one start per ``EVENT_DEBOUNCE_SECONDS``) and never concurrent with itself: when a backfill or cleanup
    is already running the request is folded into one extra pass after it. Returns the thread, or None when nothing
    was started.
    """
    from trackseerr import task_manager

    global _event_last_started, _event_rerun
    if task_manager.is_paused(db, _BACKFILL_TASK):
        return None
    with _event_lock:
        if _backfill_running:
            _event_rerun = True
            logger.debug("Art backfill already running; one more pass queued after %s", source)
            return None
        if ART_MAINTENANCE_LOCK.locked():
            _event_rerun = True
            logger.debug("Art maintenance lock held; backfill queued after %s", source)
            return None
        now = time.monotonic()
        if _event_last_started is not None and now - _event_last_started < EVENT_DEBOUNCE_SECONDS:
            logger.debug("Art backfill after %s debounced", source)
            return None
        _event_last_started = now
    return _start_event_backfill_thread(db, source)


def drain_event_rerun(db: Database) -> Optional[threading.Thread]:
    """Starts a queued event-triggered backfill if one arrived while another maintenance pass held the lock."""
    from trackseerr import task_manager

    global _event_last_started, _event_rerun
    with _event_lock:
        if task_manager.is_paused(db, _BACKFILL_TASK):
            _event_rerun = False
            return None
        if not _event_rerun or ART_MAINTENANCE_LOCK.locked():
            return None
        _event_rerun = False
        _event_last_started = time.monotonic()
    return _start_event_backfill_thread(db, "maintenance")


def start_startup_backfill(db: Database) -> Optional[threading.Thread]:
    """Runs the art backfill once in the background after an upgrade; never blocks the caller.

    The marker is written only when a pass finishes uncancelled (and unpaused), so an interrupted or paused run is
    retried later; ``backfill`` is idempotent and skips finished items cheaply. Returns the thread, or None when the
    marker says it is already done, the backfill task is paused, or a run is in flight.
    """
    from trackseerr import task_manager

    global _startup_thread
    if library_manager.get_library_mode(db) == library_manager.MODE_LIDARR:
        return None
    if not backfill_needed(db):
        return None
    if task_manager.is_paused(db, _BACKFILL_TASK):
        return None
    if _startup_thread is not None and _startup_thread.is_alive():
        return None
    _startup_stop.clear()

    def _run() -> None:
        try:
            result = run_backfill_task(db, "startup", should_stop=_startup_stop.is_set)
            if result is None:
                return  # another backfill is running; the marker stays unset so the next boot retries
            if not _startup_stop.is_set() and not result.get("interrupted"):
                db.set_kv(BACKFILL_MARKER_KEY, str(ART_PIPELINE_VERSION))
        except Exception as exc:
            from trackseerr.redaction import safe_exc

            logger.error("Startup art backfill failed; will retry on next start: %s", safe_exc(exc))
            logger.debug("Startup art backfill traceback", exc_info=True)

    _startup_thread = threading.Thread(target=_run, daemon=True, name="ArtStartupBackfill")
    _startup_thread.start()
    return _startup_thread


def stop_startup_backfill() -> None:
    _startup_stop.set()
    thread = _startup_thread
    if thread is not None and thread is not threading.current_thread() and thread.is_alive():
        thread.join(timeout=5.0)


class ArtBackfillScheduler:
    """Daemon loop that runs the backfill when its interval has passed since the last finished run (read from the
    task history, so a restart does not re-run it). The interval is re-read every cycle, so schedule edits apply live."""

    def __init__(self) -> None:
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._lock = threading.Lock()

    def start(
        self, db: Database, interval_fn: Callable[[], float], initial_delay: float = 120.0, poll_seconds: float = 30.0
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
                if seconds_until_due(db, _BACKFILL_TASK, interval_fn()) <= 0:
                    try:
                        run_backfill_task(db, "scheduled", should_stop=self._stop_event.is_set)
                    except Exception as exc:  # the failed run is recorded; keep the schedule alive
                        from trackseerr.redaction import safe_exc

                        logger.error("Scheduled art backfill failed: %s", safe_exc(exc))
                        logger.debug("Scheduled art backfill traceback", exc_info=True)
                        if self._stop_event.wait(poll_seconds):
                            return
                        continue
                if self._stop_event.wait(poll_seconds):
                    return

        self._thread = threading.Thread(target=_loop, daemon=True, name="ArtBackfillScheduler")
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread() and thread.is_alive():
            thread.join(timeout=5.0)


art_backfill_scheduler = ArtBackfillScheduler()


def wait_idle(timeout: float = 5.0) -> bool:
    """Blocks until pre-cache and thumbnail queues are empty (tests)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with _precache_lock:
            idle = not _precache_pending
        if idle and art_thumbs.wait_idle(0.05):
            return True
        time.sleep(0.01)
    return False
