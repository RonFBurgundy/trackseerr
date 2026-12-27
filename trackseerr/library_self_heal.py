"""Scheduled library self-heal task: runs safe catalog repairs, applies safe renames and fixes tags it is sure about."""

import logging
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from mutagen import MutagenError

from trackseerr.api.routes.library.tagging import apply_renames, retag_file_ids, retag_library, safe_rename_file_ids
from trackseerr.album_editions import apply_edition
from trackseerr.artist_genre_fill import fill_artist_fame, fill_artist_genres
from trackseerr.library import inspect_audio_file
from trackseerr.library_health import record_edition_mismatch_findings, resolve_confident_weak_findings
from trackseerr.library_manager import get_library_mode
from trackseerr.mb_metadata_store import get_shared_enricher
from trackseerr.media_servers import get_media_server
from trackseerr.missing_file_cleanup import prune_missing_file_records
from trackseerr.read_only import is_read_only, log_blocked
from trackseerr.redaction import redact_text, safe_exc
from trackseerr.task_manager import (
    TRIGGER_SCHEDULED,
    is_cancellable,
    is_paused,
    record_task_run,
    register_manual_run,
    unregister_manual_run,
    wait_for_next_cycle,
)

logger = logging.getLogger(__name__)

WORKER_INTERVAL_SECONDS = 7 * 86400
WORKER_INITIAL_DELAY_SECONDS = 30 * 60
WORKER_WAKE_SECONDS = 3600.0


def run_self_heal(db: Any, config: Any, run: Any) -> None:
    """Runs catalog repair + release matching, removes missing file records, then applies safe library-wide renames and
    retags files whose changes are all safe and confirmed (edition mismatches become Library Health findings)."""
    if is_read_only():
        log_blocked("library self-heal")
        return
    from trackseerr.artist_repair import REPAIR_STAGES, run_repair_and_match, start_move_tracking, stop_move_tracking

    total_stages = len(REPAIR_STAGES) + 4
    token = start_move_tracking()
    try:
        run_repair_and_match(db, run, stage_count=total_stages)
    finally:
        moved = stop_move_tracking(token)
    if run.should_stop():
        return

    lidarr_mode = get_library_mode(db) == "lidarr"
    run.set_stage(len(REPAIR_STAGES) + 1, total_stages, "Removing missing file records")
    if lidarr_mode:
        run.message = f"{run.message or ''}; missing files: skipped (Lidarr mode)"
    else:
        media_settings = db.get_media_management_settings() or {}
        root = Path(media_settings.get("root_folder_path") or "/music")
        prune_res = prune_missing_file_records(
            db,
            root=root,
            trigger=TRIGGER_SCHEDULED,
            trigger_label="Library self-heal",
        )
        if prune_res.get("skipped"):
            run.message = f"{run.message or ''}; missing files: skipped ({prune_res['skipped']})"
        else:
            run.message = f"{run.message or ''}; missing files: removed={int(prune_res.get('removed', 0))}"

    if run.should_stop():
        return

    run.set_stage(len(REPAIR_STAGES) + 2, total_stages, "Filling artist genres and popularity")
    if lidarr_mode:
        run.message = f"{run.message or ''}; genres and popularity: skipped (Lidarr mode)"
    else:
        genres_filled = fill_artist_genres(db, should_stop=run.should_stop)
        popularity_stored = fill_artist_fame(db, should_stop=run.should_stop)
        run.message = f"{run.message or ''}; genres filled={genres_filled}, popularity={popularity_stored}"
    if run.should_stop():
        return

    run.set_stage(total_stages - 1, total_stages, "Renaming files")
    if lidarr_mode:
        run.message = f"{run.message or ''}; renames: skipped (Lidarr mode)"
        run.set_stage(total_stages, total_stages, "Fixing tags")
        run.message = f"{run.message or ''}; retags: skipped (Lidarr mode)"
        return

    ids = safe_rename_file_ids(db)
    media_server = get_media_server(config) if config is not None else None
    res = apply_renames(db, ids, media_server)
    renamed = int(res.get("renamed_count", 0))
    blocked = int(res.get("blocked_count", 0))
    errors = list(res.get("errors") or [])
    run.message = (
        f"{run.message or ''}; renames: renamed={renamed} blocked={blocked} errors={len(errors)}"
    )
    weak_resolved = resolve_confident_weak_findings(db)
    if weak_resolved > 0:
        run.message = f"{run.message}; weak matches resolved={weak_resolved}"
    for err in errors[:5]:
        logger.warning("LibrarySelfHeal rename error: %s", redact_text(str(err)))
    if run.should_stop():
        return
    _run_retag_stage(db, config, run, total_stages, total_stages, moved_file_ids=moved)


def _relink_confirmed_editions(db: Any, findings: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """Pins the release the files already carry when every file agrees, all are confirmed and it is in the album's
    release group. Returns ``(findings still needing review, relinks done)``."""
    remaining: list[dict[str, Any]] = []
    relinked = 0
    enricher: Any = None
    group_cache: dict[str, set[str]] = {}
    for finding in findings:
        release_id = finding.get("relink_release_id")
        group_id = str(finding.get("release_group_id") or "")
        if not release_id or not group_id or finding.get("edition_pinned"):
            remaining.append(finding)
            continue
        try:
            if enricher is None:
                enricher = get_shared_enricher(db)
            if group_id not in group_cache:
                group_cache[group_id] = {
                    str(r["id"]) for r in (enricher.get_release_group_releases(group_id) or []) if r.get("id")
                }
            if release_id not in group_cache[group_id]:
                if group_cache[group_id]:
                    finding["relink_rejected"] = True
                remaining.append(finding)
                continue
            apply_edition(db, enricher, str(finding["album_id"]), str(release_id), trigger="self_heal", monitor_added=False)
        except (ValueError, sqlite3.Error, OSError) as exc:
            logger.warning("LibrarySelfHeal could not relink album %s: %s", finding.get("album_id"), safe_exc(exc))
            remaining.append(finding)
            continue
        relinked += 1
        logger.info(
            "LibrarySelfHeal relinked %r to release %s (files already carry it)", finding.get("album_title"), release_id
        )
    return remaining, relinked


def _file_sample_paths(file_row: dict[str, Any], root_dir: Path) -> set[str]:
    paths: set[str] = set()
    raw = str(file_row.get("file_path") or "")
    rel = str(file_row.get("relative_path") or "")
    if raw:
        paths.add(raw)
        try:
            resolved = Path(raw).resolve()
            paths.add(str(resolved))
            paths.add(str(resolved.relative_to(root_dir)))
        except ValueError:
            if not rel:
                paths.add(Path(raw).name)
        except OSError:
            pass
    if rel:
        paths.add(rel)
    return paths


def _retagged_sample_paths(
    db: Any, finding: dict[str, Any], stray_ids: list[str], retagged: int
) -> set[str]:
    """Path strings matching ``finding['sample'][i]['path']`` for stray files that were actually retagged."""
    if retagged <= 0:
        return set()
    media_settings = db.get_media_management_settings() or {}
    root_dir = Path(media_settings.get("root_folder_path") or "/music").resolve()
    partial = retagged < len(stray_ids)
    album = db.get_library_album(str(finding.get("album_id") or "")) if partial else None
    linked_release = str((album or {}).get("mb_release_id") or "").strip()

    paths: set[str] = set()
    for fid in stray_ids:
        row = db.get_library_file(fid)
        if not row:
            continue
        if partial:
            if not linked_release:
                continue
            try:
                meta = inspect_audio_file(str(row.get("file_path") or ""))
            except (OSError, ValueError, MutagenError):
                continue
            if str(meta.get("musicbrainz_albumid") or "").strip() != linked_release:
                continue
        paths.update(_file_sample_paths(row, root_dir))
    return paths


def _retag_stray_files(
    db: Any, media_server: Any, findings: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], int]:
    """Retags confirmed stray files back to the album's linked edition; drops findings fully resolved."""
    remaining: list[dict[str, Any]] = []
    strays_fixed = 0
    for finding in findings:
        album_id = finding.get("album_id")
        if finding.get("relink_release_id") and not finding.get("relink_rejected"):
            remaining.append(finding)
            continue
        stray_ids = list(finding.get("stray_file_ids") or [])
        if not stray_ids:
            remaining.append(finding)
            continue
        try:
            res = retag_file_ids(db, media_server, stray_ids)
        except (OSError, sqlite3.Error, ValueError) as exc:
            logger.warning("LibrarySelfHeal could not retag stray files for album %s: %s", album_id, safe_exc(exc))
            remaining.append(finding)
            continue
        retagged = int(res.get("retagged", 0))
        errors = int(res.get("errors", 0))
        skipped = int(res.get("skipped", 0))
        strays_fixed += retagged
        if retagged > 0:
            logger.info(
                "LibrarySelfHeal retagged %d stray file(s) on %r to the linked edition",
                retagged,
                finding.get("album_title"),
            )
        if retagged == finding.get("file_count") and errors == 0 and skipped == 0:
            continue
        if retagged > 0:
            finding["file_count"] = max(0, int(finding.get("file_count") or 0) - retagged)
            retagged_paths = _retagged_sample_paths(db, finding, stray_ids, retagged)
            if retagged_paths and finding.get("sample"):
                finding["sample"] = [
                    entry for entry in finding["sample"] if str(entry.get("path") or "") not in retagged_paths
                ]
        remaining.append(finding)
    return remaining, strays_fixed


def _run_retag_stage(
    db: Any,
    config: Any,
    run: Any,
    stage: int,
    total: int,
    moved_file_ids: Optional[set[str]] = None,
) -> None:
    """Final stage: safe, confirmed retags; edition mismatches are recorded as Library Health findings."""
    run.set_stage(stage, total, "Fixing tags")
    media_settings = db.get_media_management_settings() or {}
    if not media_settings.get("write_audio_tags", True):
        run.message = f"{run.message or ''}; retags: skipped (tag writing is off)"
        return
    if not media_settings.get("self_heal_retag", True):
        run.message = f"{run.message or ''}; retags: skipped (turned off in settings)"
        return
    media_server = get_media_server(config) if config is not None else None
    started = datetime.now(timezone.utc).isoformat()
    res = retag_library(
        db,
        media_server,
        should_stop=run.should_stop,
        safe_only=True,
        moved_file_ids=moved_file_ids,
    )
    if run.should_stop():
        run.message = f"{run.message or ''}; retags: stopped early (findings left unchanged)"
        return
    findings, relinked = _relink_confirmed_editions(db, list(res.get("edition_findings") or []))
    findings, strays_fixed = _retag_stray_files(db, media_server, findings)
    try:
        record_edition_mismatch_findings(db, findings, started)
    except sqlite3.Error as exc:
        logger.warning("LibrarySelfHeal could not record edition findings: %s", safe_exc(exc))
    moved_count = len(moved_file_ids) if moved_file_ids else 0
    run.message = (
        f"{run.message or ''}; retags: fixed={int(res.get('retagged', 0))} "
        f"held_edition={int(res.get('held_edition', 0))} held_review={int(res.get('held_review', 0))} "
        f"unconfirmed={int(res.get('unconfirmed', 0))} errors={int(res.get('errors', 0))} "
        f"relinked_editions={relinked} strays_fixed={strays_fixed} moved_files={moved_count}"
    )


def _task_running(db: Any, task_id: str) -> bool:
    """True when a manual, startup or scheduled run of ``task_id`` is currently active."""
    if is_cancellable(task_id):
        return True
    try:
        from trackseerr.api.routes.system.tasks import _running_tasks

        if task_id in _running_tasks:
            return True
    except ImportError as exc:
        logger.debug("Could not import _running_tasks: %s", safe_exc(exc))
    latest_fn = getattr(db, "latest_task_runs", None)
    if callable(latest_fn):
        try:
            row = latest_fn().get(task_id)
            if isinstance(row, dict) and not row.get("finished_at"):
                return True
        except sqlite3.Error as exc:
            logger.warning("Could not check running status of %s: %s", task_id, safe_exc(exc))
    return False


def _seconds_since(finished_raw: str) -> Optional[float]:
    """Seconds elapsed since an ISO timestamp, or None when empty or unparseable."""
    if not isinstance(finished_raw, str) or not finished_raw:
        return None
    try:
        finished = datetime.fromisoformat(finished_raw)
    except ValueError:
        logger.debug("LibrarySelfHealWorker: unparseable finished_at %r", finished_raw)
        return None
    if finished.tzinfo is None:
        finished = finished.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - finished).total_seconds()


class LibrarySelfHealWorker:
    """Daemon thread: runs library self-heal on a configurable interval after an initial 30-minute delay."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._is_running = False
        self._active_run = False

    def is_running(self) -> bool:
        with self._lock:
            return self._is_running

    def has_active_run(self) -> bool:
        with self._lock:
            return self._active_run

    def start(
        self,
        db: Any,
        config: Any = None,
        interval_seconds: float = WORKER_INTERVAL_SECONDS,
        initial_delay: float = WORKER_INITIAL_DELAY_SECONDS,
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
                    self.run_if_due(db, config, cycle_interval())
                    if wait_for_next_cycle(
                        self._stop_event, lambda: min(WORKER_WAKE_SECONDS, float(cycle_interval()))
                    ):
                        break
            with self._lock:
                self._is_running = False

        self._thread = threading.Thread(target=_loop, daemon=True, name="LibrarySelfHealWorkerThread")
        self._thread.start()
        return True

    def run_if_due(
        self, db: Any, config: Any = None, interval_seconds: float = WORKER_INTERVAL_SECONDS
    ) -> bool:
        if is_paused(db, "library_self_heal"):
            logger.debug("LibrarySelfHealWorker: skipping run while library_self_heal is paused")
            return False
        try:
            row = db.latest_task_runs().get("library_self_heal")
        except sqlite3.Error as exc:
            logger.warning("Could not read latest library_self_heal run: %s", safe_exc(exc))
            row = None
        # An unfinished row is a run in flight; rows orphaned by a restart are closed at startup
        # (task_manager.startup_housekeeping), so an unfinished row never blocks forever.
        if isinstance(row, dict) and not row.get("finished_at"):
            logger.debug("LibrarySelfHealWorker: skipping run while a library_self_heal run is unfinished")
            return False
        finished_raw = row.get("finished_at") if isinstance(row, dict) else ""
        elapsed = _seconds_since(finished_raw if isinstance(finished_raw, str) else "")
        if elapsed is not None and elapsed < interval_seconds:
            logger.debug(
                "LibrarySelfHealWorker: skipping run (last finished %.0fs ago, interval %.0fs)",
                elapsed,
                interval_seconds,
            )
            return False
        return self.run_once(db, config)

    def run_once(self, db: Any, config: Any = None) -> bool:
        for other in ("library_self_heal", "mb_release_match"):
            if _task_running(db, other):
                logger.info("LibrarySelfHealWorker: skipping run while %s is active", other)
                return False
        with self._lock:
            if self._active_run:
                logger.info("LibrarySelfHealWorker: skipping run while another run is active")
                return False
            self._active_run = True
        try:
            with record_task_run(db, "library_self_heal", TRIGGER_SCHEDULED) as run:
                register_manual_run("library_self_heal", run)
                try:
                    run_self_heal(db, config, run)
                finally:
                    unregister_manual_run("library_self_heal", run)
            return True
        except (sqlite3.Error, OSError) as exc:
            logger.warning("LibrarySelfHealWorker: self-heal failed: %s", safe_exc(exc))
            return False
        finally:
            with self._lock:
                self._active_run = False

    def stop(self) -> None:
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread() and thread.is_alive():
            thread.join(timeout=5.0)
        with self._lock:
            self._is_running = False
            self._active_run = False


library_self_heal_worker = LibrarySelfHealWorker()
