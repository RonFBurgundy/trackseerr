"""Scheduled background tasks registry and execution API routes."""


from datetime import datetime, timedelta, timezone
import logging
from pathlib import Path
import sqlite3
import threading
from typing import Any, Callable, Optional
from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    status,
)
from pydantic import BaseModel, ConfigDict
from trackseerr.api.response_models import ApiModel
from trackseerr.api.schemas.system import (
    ActivityResponse,
    JobQueueSnapshot,
    LidarrHealthResponse,
    ResourcesResponse,
    TaskActionResult,
    TaskProgress,
    TaskRunItem,
)
from trackseerr import art_cache_cleanup, art_pipeline, artist_genre_rebuild, concert_refresh, discover_warm, discovery_relink, slskd_share_rescan, inbox, library_health, pack_scanner, process_stats, recycle_bin, seed_cleanup
from trackseerr.acquisition_worker import acquisition_worker
from trackseerr.update_check import (
    run_update_check,
)
from trackseerr.artist_refresh_worker import artist_refresh_worker
from trackseerr.api.dependencies import (
    get_active_media_server,
    get_config,
    get_db,
    get_deezer_client,
    get_lidarr_client,
    get_media_client,
    get_spotify_client,
    require_admin,
    require_core_tier,
)
from trackseerr.api.routes.sync import sync_state
from trackseerr.redaction import (
    redact_text,
    safe_exc,
)
from trackseerr.backlog_worker import backlog_worker, rss_worker
from trackseerr.clients.deezer import DeezerClient
from trackseerr.clients.lidarr import LidarrApiError, LidarrClient
from trackseerr.clients.plex import PlexClient
from trackseerr.media_servers.base import MediaServer
from trackseerr.clients.spotify import SpotifyClient
from trackseerr.config import (
    Config,
)
from trackseerr.job_tracker import job_tracker, summarize_result, track_job
from trackseerr import library_manager, task_manager
from trackseerr.library_manager import MODE_LIDARR, MODE_NATIVE, build_lidarr_client, get_library_mode
from trackseerr.library_scanner import library_scanner
from trackseerr.library_self_heal import library_self_heal_worker, run_self_heal
from trackseerr.lidarr_migration import lidarr_migration_job
from trackseerr.lidarr_queue import lidarr_worker
from trackseerr.mix_worker import mix_worker
from trackseerr.scrobble_worker import scrobble_worker
from trackseerr.storage import Database
from trackseerr.task_manager import (
    GROUP_LABELS,
    GROUP_ORDER,
    KIND_INTERVAL,
    PAUSABLE_TASKS,
    TASKS,
    TRIGGER_MANUAL,
    RunHandle,
    default_interval_seconds,
    effective_interval_seconds,
    format_interval,
    is_paused,
    next_run_at,
    parse_iso,
    record_task_run,
    schedule_disabled,
    set_interval_override,
    set_paused,
)



logger = logging.getLogger(__name__)


router = APIRouter()


class TaskResultExample(ApiModel):
    name: str
    before: str = ""
    after: str = ""


class TaskLastResult(ApiModel):
    """What the last run of a dry-run-capable task did (dry or real), for the Tasks page Results view."""

    dry_run: bool
    finished_at: Optional[str] = None
    message: str = ""
    changed: int = 0
    unchanged: int = 0
    unresolved: int = 0
    unresolved_label: str = ""
    not_looked_up: int = 0
    from_albums: int = 0  # genre rebuild: artists filled from their album genres
    from_files: int = 0  # genre rebuild: artists filled from genre tags in their files
    from_lastfm: int = 0  # genre rebuild: artists filled from Last.fm top tags
    examples: list[TaskResultExample] = []
    collections: list[str] = []  # smart collections left with a genre nobody has (genre rebuild only)
    has_collections: bool = False


class ScheduledTaskItem(ApiModel):
    id: str
    name: str
    description: str
    interval: str  # display string, e.g. "Every 24h"
    status: str  # "idle" | "running" | "paused" | "failed"
    last_run_at: Optional[str] = None
    can_trigger: bool = True
    can_cancel: bool = False
    can_pause: bool = False
    paused: bool = False
    schedule_kind: str = "manual"  # "interval" | "continuous" | "manual"
    group: str = "maintenance"
    group_label: str = "Maintenance"
    interval_seconds: Optional[int] = None  # the interval in force (override > config/env > default)
    default_interval_seconds: Optional[int] = None  # what resetting the schedule returns to
    interval_presets: list[int] = []  # allowed values for PUT /tasks/{id}/schedule; empty when not editable
    editable: bool = False
    next_run_at: Optional[str] = None  # last run end + interval, interval tasks only
    last_run_status: Optional[str] = None  # success | failed | cancelled
    last_duration_ms: Optional[int] = None
    current_run_started_at: Optional[str] = None
    progress: Optional[TaskProgress] = None
    supports_dry_run: bool = False
    last_result: Optional[TaskLastResult] = None


VALID_TASK_IDS = set(TASKS)

# Last-run result readers for the tasks that can be previewed (TaskSpec.supports_dry_run).
_DRY_RUN_RESULTS: dict[str, Callable[[], Optional[dict[str, Any]]]] = {
    "discovery_relink": discovery_relink.last_result,
    "artist_genre_rebuild": artist_genre_rebuild.last_result,
}


# Tasks an admin can start by hand (the POST /run branches below).
# pending_releases and import_list_sync stay non-runnable: pending_releases already checks every
# minute and forcing it would bypass the delay profile; import lists have per-list Sync buttons
# and a run-now here would only process lists that are already due.
_MANUAL_RUNNABLE = {
    "filesystem_scan",
    "playlist_sync",
    "wanted_backlog_sweep",
    "indexer_rss_sync",
    "lidarr_auto_trickle",
    "download_queue_monitor",
    "artist_metadata_refresh",
    "art_thumbnail_backfill",
    "unowned_art_cleanup",
    "seed_cleanup",
    "pack_index",
    "library_health",
    "recycle_bin_cleanup",
    "inbox_import",
    "concert_refresh",
    "discover_warm",
    "discovery_relink",
    "artist_genre_rebuild",
    "lidarr_request_retry",
    "scrobble_sync",
    "mix_generation",
    "backup",
    "update_check",
    "rating_issue_sweep",
    "listenbrainz_history",
    "health_check",
    "track_credits_backfill",
    "acoustid_contribute",
    "mb_release_match",
    "playlist_request_repair",
    "quality_cutoff_recheck",
    "slskd_soften_peer_blocks",
    "slskd_share_rescan",
    "library_self_heal",
    "library_retag",
}


# Display text of the polling loops, whose period is fixed in code.
_CONTINUOUS_DISPLAY = {
    "lidarr_request_retry": "Checks every 1m",
    "pending_releases": "Checks every 1m",
    "import_list_sync": "Checks every 5m",
    "scrobble_sync": "Checks every 30s",
}


_running_tasks: set[str] = set()


_tasks_lock = threading.Lock()


def _later_iso(*values: Optional[str]) -> Optional[str]:
    """The most recent of several ISO timestamps (unparseable ones are ignored)."""
    best: Optional[tuple[datetime, str]] = None
    for value in values:
        parsed = parse_iso(value)
        if parsed is not None and (best is None or parsed > best[0]):
            best = (parsed, str(value))
    return best[1] if best else None


def _task_progress(task_id: str, running: bool) -> Optional[TaskProgress]:
    """Progress from in-memory worker state only (cheap, no external calls). None when the task cannot tell."""
    if not running:
        return None
    if task_id == "filesystem_scan":
        stat = library_scanner.get_status()
        total = int(stat.get("total_files_found") or 0)
        return TaskProgress(
            current=int(stat.get("processed_files") or 0),
            total=total or None,
            message=redact_text(str(stat["current_file"])) if stat.get("current_file") else None,
        )
    if task_id == "lidarr_auto_trickle":
        stat = lidarr_worker.get_status()
        if stat.get("is_running"):
            return TaskProgress(
                current=int(stat.get("processed_items") or 0),
                total=int(stat.get("total_items") or 0) or None,
                message=str(stat.get("message")) if stat.get("message") else None,
            )
    if task_id == "lidarr_migration" and lidarr_migration_job.is_running():
        processed, total, mig_message = lidarr_migration_job.progress_snapshot()
        return TaskProgress(current=processed, total=total or None, message=mig_message)
    if task_id == "pack_index":
        current, total = pack_scanner.get_progress()
        msg = job_tracker.running_message(task_id) or getattr(pack_scanner, "_progress_message", None)
        return TaskProgress(
            current=current if total else None,
            total=total or None,
            message=redact_text(msg) if msg else None,
        )
    if task_id == "playlist_sync":
        from trackseerr.api.routes.sync import sync_state

        prog = sync_state.progress
        if prog is not None:
            current, total, pl_name, server_name = prog
            msg = f"Syncing '{pl_name}' to {server_name}" if server_name else f"Matching '{pl_name}'"
            return TaskProgress(current=current, total=total, message=msg)
    snap = task_manager.manual_run_progress(task_id)
    if snap:
        current, total, stage = snap
        msg = job_tracker.running_message(task_id)
        if stage and msg:
            combined = f"{stage} · {msg}"
        else:
            combined = stage or msg
        return TaskProgress(
            current=current if total else None,
            total=total or None,
            message=redact_text(combined) if combined else None,
        )
    message = job_tracker.running_message(task_id)
    return TaskProgress(message=redact_text(message)) if message else None


def get_all_scheduled_tasks(
    db: Database,
    config: Optional[Config] = None,
) -> list[ScheduledTaskItem]:
    """Returns the unified registry of background tasks: schedule, last run (from the persisted run history),
    next run and live status."""
    try:
        latest = db.latest_task_runs()
        finished = db.latest_finished_task_runs()
        schedulable = db.latest_schedulable_task_runs()
    except sqlite3.Error as exc:
        logger.warning("Could not read the task run history: %s", safe_exc(exc))
        latest, finished, schedulable = {}, {}, {}

    # Worker-owned state, each read once. These are in-memory except the three that read the database.
    scan_stat = library_scanner.get_status()
    backlog_stat = backlog_worker.get_status()
    rss_stat = rss_worker.get_status()
    lidarr_stat = lidarr_worker.get_status()
    ar_stat = artist_refresh_worker.get_status()
    sc_stat = seed_cleanup.get_status(db)
    pi_stat = pack_scanner.get_status(db)
    rb_stat = recycle_bin.get_status()
    inbox_stat = inbox.get_status()
    concert_stat = concert_refresh.get_status()
    warm_stat = discover_warm.get_status()
    relink_stat = discovery_relink.get_status()
    genre_rebuild_stat = artist_genre_rebuild.get_status()
    mig_stat = lidarr_migration_job.get_status()
    try:
        lh_run = db.get_last_library_health_run() or {}
    except sqlite3.Error as exc:
        logger.warning("Could not read the last library health run: %s", safe_exc(exc))
        lh_run = {}

    lidarr_mode = get_library_mode(db) == MODE_LIDARR

    # status, last run known to the worker itself (for runs from before the history existed or not recorded), cancel
    runtime: dict[str, tuple[str, Optional[str], bool]] = {
        "lidarr_migration": (
            "running"
            if lidarr_migration_job.is_running()
            else ("failed" if mig_stat.get("status") == "failed" else "idle"),
            mig_stat.get("completed_at") or mig_stat.get("started_at"),
            True,
        ),
        "filesystem_scan": (
            "running"
            if (scan_stat.get("is_scanning") or scan_stat.get("status") == "scanning" or "filesystem_scan" in _running_tasks)
            else ("failed" if scan_stat.get("status") == "failed" else "idle"),
            scan_stat.get("completed_at") or scan_stat.get("started_at"),
            True,
        ),
        "playlist_sync": (
            "running" if (sync_state.is_syncing or "playlist_sync" in _running_tasks) else "idle",
            sync_state.last_run_at,
            False,
        ),
        "wanted_backlog_sweep": (
            "running" if "wanted_backlog_sweep" in _running_tasks else "idle",
            backlog_stat.get("last_run_at"),
            False,
        ),
        "indexer_rss_sync": (
            "running" if "indexer_rss_sync" in _running_tasks else "idle",
            rss_stat.get("last_run_at"),
            False,
        ),
        "lidarr_auto_trickle": (
            "paused"
            if lidarr_stat.get("is_paused")
            else ("running" if (lidarr_stat.get("is_running") or "lidarr_auto_trickle" in _running_tasks) else "idle"),
            lidarr_stat.get("last_processed_at") or lidarr_stat.get("started_at"),
            True,
        ),
        "download_queue_monitor": (
            "running"
            if ("download_queue_monitor" in _running_tasks or acquisition_worker.in_cycle())
            else "idle",
            None,
            False,
        ),
        "artist_metadata_refresh": (
            "running" if (ar_stat.get("in_cycle") or "artist_metadata_refresh" in _running_tasks) else "idle",
            ar_stat.get("last_run_at"),
            False,
        ),
        "art_thumbnail_backfill": ("running" if "art_thumbnail_backfill" in _running_tasks else "idle", None, False),
        "unowned_art_cleanup": ("running" if "unowned_art_cleanup" in _running_tasks else "idle", None, False),
        "track_credits_backfill": ("running" if "track_credits_backfill" in _running_tasks else "idle", None, False),
        "acoustid_contribute": ("running" if "acoustid_contribute" in _running_tasks else "idle", None, False),
        "mb_release_match": ("running" if "mb_release_match" in _running_tasks else "idle", None, False),
        "playlist_request_repair": ("running" if "playlist_request_repair" in _running_tasks else "idle", None, False),
        "quality_cutoff_recheck": ("running" if "quality_cutoff_recheck" in _running_tasks else "idle", None, False),
        "slskd_share_rescan": ("running" if "slskd_share_rescan" in _running_tasks else "idle", None, False),
        "slskd_soften_peer_blocks": ("running" if "slskd_soften_peer_blocks" in _running_tasks else "idle", None, False),
        "library_self_heal": (
            "running"
            if (
                "library_self_heal" in _running_tasks
                or (
                    library_self_heal_worker.is_running()
                    and (
                        library_self_heal_worker.has_active_run()
                        or (latest.get("library_self_heal") or {}).get("status") == "running"
                    )
                )
            )
            else "idle",
            None,
            False,
        ),
        "library_retag": ("running" if "library_retag" in _running_tasks else "idle", None, False),
        "seed_cleanup": (
            "running" if (sc_stat.get("running") or "seed_cleanup" in _running_tasks) else "idle",
            (sc_stat.get("last_run") or {}).get("finished_at"),
            False,
        ),
        "pack_index": (
            "running" if (pi_stat.get("running") or "pack_index" in _running_tasks) else "idle",
            (pi_stat.get("last_run") or {}).get("finished_at"),
            False,
        ),
        "library_health": (
            "running" if (library_health.is_running() or "library_health" in _running_tasks) else "idle",
            lh_run.get("finished_at") or lh_run.get("started_at"),
            False,
        ),
        "recycle_bin_cleanup": (
            "running" if (rb_stat.get("running") or "recycle_bin_cleanup" in _running_tasks) else "idle",
            (rb_stat.get("last_run") or {}).get("finished_at"),
            False,
        ),
        "inbox_import": (
            "running" if (inbox_stat.get("running") or "inbox_import" in _running_tasks) else "idle",
            (inbox_stat.get("last_run") or {}).get("finished_at"),
            False,
        ),
        "concert_refresh": (
            "running" if (concert_stat.get("running") or "concert_refresh" in _running_tasks) else "idle",
            (concert_stat.get("last_run") or {}).get("finished_at"),
            False,
        ),
        "discover_warm": (
            "running" if (warm_stat.get("running") or "discover_warm" in _running_tasks) else "idle",
            (warm_stat.get("last_run") or {}).get("finished_at"),
            False,
        ),
        "discovery_relink": (
            "running" if (relink_stat.get("running") or "discovery_relink" in _running_tasks) else "idle",
            (relink_stat.get("last_run") or {}).get("finished_at"),
            False,
        ),
        "artist_genre_rebuild": (
            "running" if (genre_rebuild_stat.get("running") or "artist_genre_rebuild" in _running_tasks) else "idle",
            (genre_rebuild_stat.get("last_run") or {}).get("finished_at"),
            False,
        ),
        "lidarr_request_retry": (
            "running" if "lidarr_request_retry" in _running_tasks else "idle",
            library_manager.last_retry_sweep_at,
            False,
        ),
        "scrobble_sync": (
            "running" if "scrobble_sync" in _running_tasks else "idle",
            scrobble_worker.get_status().get("last_poll_at"),
            False,
        ),
        "mix_generation": (
            "running" if "mix_generation" in _running_tasks else "idle",
            mix_worker.get_status().get("last_run_at"),
            False,
        ),
    }

    tasks: list[ScheduledTaskItem] = []
    for spec in TASKS.values():
        if spec.id == "lidarr_request_retry" and not lidarr_mode:
            continue  # Lidarr mode only
        status_val, worker_last, can_cancel = runtime.get(spec.id, ("idle", None, False))
        can_cancel = bool(can_cancel or task_manager.is_cancellable(spec.id))
        latest_row = latest.get(spec.id)
        finished_row = finished.get(spec.id)
        db_running = bool(latest_row and latest_row.get("status") == "running")
        if db_running and status_val == "idle":
            status_val = "running"
        if spec.id == "lidarr_migration" and not lidarr_mode and status_val != "running" and spec.id not in latest:
            continue  # only relevant while importing from Lidarr or once it has run

        # The persisted history is the source; the worker's own timestamp only covers a task that has no recorded run.
        last_run = (
            _later_iso((finished_row or {}).get("finished_at"), (latest_row or {}).get("started_at"))
            if latest_row
            else worker_last
        )
        schedulable_row = schedulable.get(spec.id)
        last_schedulable = (schedulable_row or {}).get("finished_at") if latest_row else worker_last
        effective = effective_interval_seconds(db, config, spec.id)
        unscheduled = schedule_disabled(config, spec.id)
        if unscheduled:
            effective = None
        if unscheduled:
            display = "Manual / On Demand"
        elif spec.kind == KIND_INTERVAL:
            display = format_interval(effective)
        elif spec.id == "download_queue_monitor":
            display = f"Every {int(getattr(acquisition_worker, 'poll_interval', 5.0))}s"
        else:
            display = _CONTINUOUS_DISPLAY.get(spec.id, "Manual / On Demand")

        description = spec.description
        if spec.id == "recycle_bin_cleanup":
            rb_days = int(db.get_media_management_settings().get("recycle_bin_cleanup_days") or 0)
            description = (
                f"Deletes recycle bin folders older than {rb_days} days." if rb_days > 0
                else "Automatic recycle bin cleanup is off (cleanup days is 0)."
            )

        can_pause = spec.id in PAUSABLE_TASKS and not unscheduled
        paused = bool(can_pause and is_paused(db, spec.id))
        if paused and status_val != "running":
            status_val = "paused"

        tasks.append(
            ScheduledTaskItem(
                id=spec.id,
                name=spec.name,
                description=description,
                interval=display,
                status=status_val,
                last_run_at=last_run,
                can_trigger=spec.id in _MANUAL_RUNNABLE,
                can_cancel=can_cancel,
                can_pause=can_pause,
                paused=paused,
                schedule_kind="manual" if unscheduled else spec.kind,
                group=spec.group,
                group_label=GROUP_LABELS.get(spec.group, "Maintenance"),
                interval_seconds=effective,
                default_interval_seconds=None if unscheduled else default_interval_seconds(db, config, spec.id),
                interval_presets=[] if unscheduled else list(spec.presets),
                editable=spec.editable and not unscheduled,
                next_run_at=None
                if (status_val in ("running", "paused") or unscheduled)
                else next_run_at(spec, effective, last_schedulable),
                last_run_status=(finished_row or {}).get("status"),
                last_duration_ms=(finished_row or {}).get("duration_ms"),
                current_run_started_at=(latest_row or {}).get("started_at") if db_running else None,
                progress=_task_progress(spec.id, status_val == "running"),
                supports_dry_run=spec.supports_dry_run,
                last_result=_DRY_RUN_RESULTS[spec.id]() if spec.supports_dry_run else None,
            )
        )

    tasks.sort(
        key=lambda t: (
            GROUP_ORDER.index(t.group) if t.group in GROUP_ORDER else 999,
            1 if t.schedule_kind == "manual" else 0,
            t.next_run_at or "~",
            t.name,
        )
    )

    return tasks


@router.get("/tasks", response_model=list[ScheduledTaskItem], summary="List all scheduled background tasks")
def get_scheduled_tasks(
    db: Database = Depends(get_db),
    config: Config = Depends(get_config),
    _admin: dict[str, Any] = Depends(require_admin),
) -> list[ScheduledTaskItem]:
    """Returns registry of background workers, intervals, statuses, and execution metadata."""
    return get_all_scheduled_tasks(db, config)


class TaskScheduleUpdate(BaseModel):
    """Body of ``PUT /tasks/{task_id}/schedule``. ``interval_seconds`` must be one of the task's presets; null resets."""

    model_config = ConfigDict(extra="forbid")
    interval_seconds: Optional[int] = None


@router.put(
    "/tasks/{task_id}/schedule",
    response_model=ScheduledTaskItem,
    summary="Set (or reset) a task's run interval from its presets",
)
def set_task_schedule(
    task_id: str,
    body: TaskScheduleUpdate,
    db: Database = Depends(get_db),
    config: Config = Depends(get_config),
    _admin: dict[str, Any] = Depends(require_admin),
) -> ScheduledTaskItem:
    """Stores an interval override for an editable task (admin required). Workers pick it up within a second."""
    spec = TASKS.get(task_id)
    if spec is None:
        raise HTTPException(status_code=404, detail=f"Task '{task_id}' not found")
    if not spec.editable or schedule_disabled(config, task_id):
        raise HTTPException(status_code=400, detail=f"Task '{task_id}' does not have an editable schedule")
    if body.interval_seconds is not None and body.interval_seconds not in spec.presets:
        raise HTTPException(
            status_code=400,
            detail=f"interval_seconds must be one of {list(spec.presets)} for task '{task_id}'",
        )
    try:
        set_interval_override(db, task_id, body.interval_seconds)
    except sqlite3.Error as exc:
        logger.error("Could not store the schedule of '%s': %s", task_id, safe_exc(exc))
        raise HTTPException(status_code=500, detail="Could not store the schedule")
    try:
        db.record_event(
            "task_schedule_changed",
            f"Schedule of '{task_id}' " + ("reset to default" if body.interval_seconds is None else f"set to {body.interval_seconds}s"),
            source="TaskManager",
            severity="info",
            details={"task_id": task_id, "interval_seconds": body.interval_seconds},
        )
    except sqlite3.Error as ev_err:
        logger.warning("Failed to record task_schedule_changed event: %s", safe_exc(ev_err))
    return next(item for item in get_all_scheduled_tasks(db, config) if item.id == task_id)


def _record_task_event(db: Database, task_id: str, kind: str, message: str) -> None:
    try:
        db.record_event(
            kind,
            message,
            source="TaskManager",
            severity="info",
            details={"task_id": task_id},
        )
    except sqlite3.Error as exc:
        logger.warning("Failed to record %s event: %s", kind, safe_exc(exc))


class TaskPauseUpdate(BaseModel):
    """Body of ``PUT /tasks/{task_id}/pause``."""

    model_config = ConfigDict(extra="forbid")
    paused: bool


@router.put(
    "/tasks/{task_id}/pause",
    response_model=TaskActionResult,
    summary="Pause or resume a scheduled interval task",
)
def set_task_pause(
    task_id: str,
    body: TaskPauseUpdate,
    db: Database = Depends(get_db),
    _admin: dict[str, Any] = Depends(require_admin),
) -> TaskActionResult:
    """Pauses or resumes a scheduled interval task (admin required)."""
    if task_id not in TASKS:
        raise HTTPException(status_code=404, detail=f"Task '{task_id}' not found")
    if task_id not in PAUSABLE_TASKS:
        raise HTTPException(status_code=400, detail=f"Task '{task_id}' cannot be paused")
    try:
        set_paused(db, task_id, body.paused)
    except sqlite3.Error as exc:
        logger.error("Could not update pause state for '%s': %s", task_id, safe_exc(exc))
        raise HTTPException(status_code=500, detail="Could not update pause state")
    action_kind = "task_paused" if body.paused else "task_resumed"
    action_msg = f"Scheduled task '{task_id}' " + ("paused" if body.paused else "resumed") + " by admin"
    _record_task_event(db, task_id, action_kind, action_msg)
    return TaskActionResult(success=True, message="Paused" if body.paused else "Resumed")


@router.get(
    "/tasks/{task_id}/runs",
    response_model=list[TaskRunItem],
    summary="Run history of one task, newest first",
)
def get_task_runs(
    task_id: str,
    days: int = Query(default=7, ge=1, le=30),
    limit: int = Query(default=200, ge=1, le=1000),
    db: Database = Depends(get_db),
    _admin: dict[str, Any] = Depends(require_admin),
) -> list[dict[str, Any]]:
    """Persisted runs (scheduled, manual, startup and event) of a task; history is kept for 7 days."""
    if task_id not in TASKS:
        raise HTTPException(status_code=404, detail=f"Task '{task_id}' not found")
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    return db.list_task_runs(task_id, since, limit)


@router.get(
    "/activity",
    response_model=ActivityResponse,
    summary="Running tasks and the last finished runs (cheap; for the header activity indicator)",
)
def get_system_activity(
    db: Database = Depends(get_db),
    _admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    """Two indexed reads and in-memory progress; no external calls, so it is safe to poll every few seconds."""
    running = []
    for row in db.list_running_task_runs():
        spec = TASKS.get(str(row["task_id"]))
        running.append(
            {
                "task_id": row["task_id"],
                "name": spec.name if spec else str(row["task_id"]),
                "started_at": row["started_at"],
                "progress": _task_progress(str(row["task_id"]), True),
            }
        )
    recent = [
        {
            "task_id": row["task_id"],
            "name": TASKS[row["task_id"]].name if row["task_id"] in TASKS else str(row["task_id"]),
            "status": row["status"],
            "finished_at": row["finished_at"],
        }
        for row in db.list_recent_finished_task_runs(5)
    ]
    return {"running": running, "recent": recent}


@router.get(
    "/resources",
    response_model=ResourcesResponse,
    summary="CPU, memory, thread count and uptime of the TrackSeerr process",
)
def get_system_resources(_admin: dict[str, Any] = Depends(require_admin)) -> dict[str, Any]:
    """Process-wide numbers from /proc (null where unavailable). CPU is measured since the previous call."""
    return dict(process_stats.sample())


def _run_manual(
    db: Database,
    task_id: str,
    thread_name: str,
    body: Callable[[RunHandle], None],
    cancellable: bool = False,
) -> None:
    """Runs ``body`` on a thread under the task run history (trigger ``manual``) and the in-memory running set."""

    def _thread() -> None:
        with _tasks_lock:
            _running_tasks.add(task_id)
        try:
            with record_task_run(db, task_id, TRIGGER_MANUAL) as run:
                if cancellable:
                    task_manager.register_manual_run(task_id, run)
                try:
                    body(run)
                    if cancellable and run.should_stop():
                        run.cancelled = True
                        run.message = ((run.message or "") + " (cancelled)").strip()
                finally:
                    if cancellable:
                        task_manager.unregister_manual_run(task_id, run)
        except Exception as exc:  # the run is recorded as failed and logged by record_task_run; keep the thread quiet
            logger.debug("Manual run of '%s' ended with %s", task_id, safe_exc(exc), exc_info=True)
        finally:
            with _tasks_lock:
                _running_tasks.discard(task_id)

    threading.Thread(target=_thread, daemon=True, name=thread_name).start()


def trigger_library_retag(
    db: Database,
    plex_client: Optional[Any] = None,
) -> dict[str, Any]:
    with _tasks_lock:
        if "library_retag" in _running_tasks or task_manager.is_cancellable("library_retag"):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Task 'library_retag' is already running",
            )
        _running_tasks.add("library_retag")

    try:
        try:
            db.record_event(
                "task_triggered",
                "Scheduled task 'library_retag' triggered by admin",
                source="TaskManager",
                severity="info",
                details={"task_id": "library_retag"},
            )
        except Exception as ev_err:
            logger.warning("Failed to record task_triggered event: %s", ev_err)

        def _retag(run: RunHandle) -> None:
            from trackseerr.api.routes.library.tagging import retag_library

            counts = retag_library(db, plex_client, should_stop=run.should_stop, on_progress=run.set_progress)
            run.message = ", ".join(f"{k}={v}" for k, v in counts.items())

        _run_manual(db, "library_retag", "ManualLibraryRetagTask", _retag, cancellable=True)
        return {"success": True, "message": "Task 'library_retag' dispatched successfully"}
    except Exception:
        with _tasks_lock:
            _running_tasks.discard("library_retag")
        raise


@router.post("/tasks/{task_id}/run", response_model=TaskActionResult, response_model_exclude_unset=True, summary="Trigger a scheduled task manually")
def run_scheduled_task(  # noqa: C901, PLR0915
    task_id: str,
    dry_run: bool = False,
    db: Database = Depends(get_db),
    config: Config = Depends(get_config),
    plex_client: Optional[Any] = Depends(get_media_client),
    spotify_client: Optional[SpotifyClient] = Depends(get_spotify_client),
    deezer_client: Optional[DeezerClient] = Depends(get_deezer_client),
    lidarr_client: Optional[LidarrClient] = Depends(get_lidarr_client),
    media_server: Optional[MediaServer] = Depends(get_active_media_server),
    _admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    """Dispatches the specified background task asynchronously (admin required)."""
    if task_id not in VALID_TASK_IDS:
        raise HTTPException(status_code=404, detail=f"Task '{task_id}' not found")

    if task_id not in _MANUAL_RUNNABLE:
        raise HTTPException(status_code=400, detail=f"Task '{task_id}' runs continuously and cannot be started manually")

    if task_id == "lidarr_auto_trickle" and get_library_mode(db) != MODE_LIDARR:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Library manager is set to TrackSeerr; the Lidarr trickle is disabled.",
        )

    if task_id == "lidarr_request_retry" and get_library_mode(db) != MODE_LIDARR:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Library manager is set to TrackSeerr; there are no Lidarr requests to retry.",
        )

    if task_id == "library_retag":
        return trigger_library_retag(db, plex_client)

    # The three tasks below record their own run (trigger manual) inside the function that starts them.
    if task_id == "seed_cleanup":
        if get_library_mode(db) == MODE_LIDARR:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Library manager is Lidarr; seed cleanup is disabled.")
        if not seed_cleanup.start_sweep_async(db):
            return {"success": True, "message": "Task 'seed_cleanup' is already running"}
    elif task_id == "pack_index":
        if not pack_scanner.start_sweep_async(db):
            return {"success": True, "message": "Task 'pack_index' is already running"}
    elif task_id == "recycle_bin_cleanup":
        if not recycle_bin.start_cleanup_async(db):
            return {"success": True, "message": "Task 'recycle_bin_cleanup' is already running"}
    elif task_id == "inbox_import":
        if not inbox.start_inbox_import_async(db, config):
            return {"success": True, "message": "Task 'inbox_import' is already running"}
    elif task_id == "discover_warm":
        if not discover_warm.start_discover_warm_async(db, config):
            return {"success": True, "message": "Task 'discover_warm' is already running"}
    elif task_id == "discovery_relink":
        if not discovery_relink.start_discovery_relink_async(db, config, dry_run=dry_run):
            return {"success": True, "message": "Task 'discovery_relink' is already running"}
    elif task_id == "artist_genre_rebuild":
        if not artist_genre_rebuild.start_artist_genre_rebuild_async(db, dry_run=dry_run):
            return {"success": True, "message": "Task 'artist_genre_rebuild' is already running"}
    elif task_id == "concert_refresh":
        if not concert_refresh.start_concert_refresh_async(db, config):
            return {"success": True, "message": "Task 'concert_refresh' is already running"}
    elif task_id == "library_health":
        music_root = Path(db.get_media_management_settings().get("root_folder_path") or "/music")
        if not library_health.start_check_async(db, media_server, music_root=music_root):
            return {"success": True, "message": "Task 'library_health' is already running"}

    try:
        db.record_event(
            "task_triggered",
            f"Scheduled task '{task_id}' triggered by admin",
            source="TaskManager",
            severity="info",
            details={"task_id": task_id},
        )
    except Exception as ev_err:
        logger.warning("Failed to record task_triggered event: %s", ev_err)

    if task_id == "filesystem_scan":
        def _scan_thread():
            with _tasks_lock:
                _running_tasks.add("filesystem_scan")
            try:
                # The scanner records its own run (trigger manual) from the scan thread it starts.
                library_scanner.start_scan(db=db, plex_client=plex_client)
            finally:
                with _tasks_lock:
                    _running_tasks.discard("filesystem_scan")

        threading.Thread(target=_scan_thread, daemon=True, name="ManualScanTask").start()

    elif task_id == "playlist_sync":
        def _sync(run: RunHandle) -> None:
            run.apply_result(
                sync_state.execute_sync(
                    db=db,
                    config=config,
                    plex_client=plex_client,
                    spotify_client=spotify_client,
                    deezer_client=deezer_client,
                    force=True,
                )
            )

        _run_manual(db, "playlist_sync", "ManualSyncTask", _sync)

    elif task_id == "wanted_backlog_sweep":
        _run_manual(db, task_id, "ManualBacklogTask", lambda run: run.apply_result(backlog_worker.poll_once(db=db)))

    elif task_id == "indexer_rss_sync":
        _run_manual(db, task_id, "ManualRSSTask", lambda run: run.apply_result(rss_worker.poll_once(db=db)))

    elif task_id == "lidarr_auto_trickle":
        def _lidarr_thread():
            with _tasks_lock:
                _running_tasks.add("lidarr_auto_trickle")
            try:
                if lidarr_client:
                    all_missing = db.get_missing_tracks()
                    unmonitored = [t for t in all_missing if t.get("lidarr_status") != "monitored"]
                    items_to_push = unmonitored if unmonitored else all_missing
                    if items_to_push:
                        lidarr_settings = db.get_lidarr_settings()
                        batch_size = int(lidarr_settings.get("trickle_batch_size") or config.lidarr_trickle_batch_size or 25)
                        delay_sec = float(lidarr_settings.get("trickle_rate_seconds") or config.lidarr_trickle_rate_seconds or 3.0)
                        auto_srch = bool(lidarr_settings.get("auto_search", config.lidarr_auto_search))
                        # The trickle thread records its own run (trigger manual).
                        lidarr_worker.start_trickle(
                            items=items_to_push,
                            client=lidarr_client,
                            db=db,
                            delay_seconds=delay_sec,
                            auto_search=auto_srch,
                            batch_size=batch_size,
                            trigger=TRIGGER_MANUAL,
                        )
            finally:
                with _tasks_lock:
                    _running_tasks.discard("lidarr_auto_trickle")

        threading.Thread(target=_lidarr_thread, daemon=True, name="ManualLidarrTask").start()

    elif task_id == "lidarr_request_retry":
        def _retry(run: RunHandle) -> None:
            resent = library_manager.retry_stuck_lidarr_requests(db, config, ignore_schedule=True)
            run.message = f"resent={resent}"

        _run_manual(db, task_id, "ManualRequestRetryTask", _retry)

    elif task_id == "download_queue_monitor":
        def _acq(run: RunHandle) -> None:
            with track_job("download_queue_monitor", "Acquisition Worker") as job:
                job.message = run.message = summarize_result(acquisition_worker.poll_once(db=db, plex_client=plex_client))

        _run_manual(db, task_id, "ManualAcquisitionTask", _acq)

    elif task_id == "artist_metadata_refresh":
        def _refresh(run: RunHandle) -> None:
            res = artist_refresh_worker.refresh_once(db=db, should_stop=run.should_stop)
            run.apply_result(res)

        _run_manual(db, task_id, "ManualArtistRefreshTask", _refresh, cancellable=True)

    elif task_id == "art_thumbnail_backfill":
        with _tasks_lock:
            if "art_thumbnail_backfill" in _running_tasks:
                return {"success": True, "message": "Task 'art_thumbnail_backfill' is already running"}
            if art_pipeline.ART_MAINTENANCE_LOCK.locked():
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Another artwork task (thumbnail backfill or cleanup) is running; try again when it finishes.",
                )
            _running_tasks.add("art_thumbnail_backfill")

        def _art_backfill_thread():
            try:
                # Records its own run (trigger manual) and refuses to overlap another backfill.
                art_pipeline.run_backfill_task(db, TRIGGER_MANUAL)
            except Exception as exc:  # the run is recorded as failed; keep the thread from dying silently
                logger.error("Artwork thumbnail backfill failed: %s", safe_exc(exc))
            finally:
                with _tasks_lock:
                    _running_tasks.discard("art_thumbnail_backfill")

        threading.Thread(target=_art_backfill_thread, daemon=True, name="ArtBackfillTask").start()

    elif task_id == "unowned_art_cleanup":
        if get_library_mode(db) == MODE_LIDARR:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Not used in Lidarr mode.",
            )
        with _tasks_lock:
            if "unowned_art_cleanup" in _running_tasks:
                return {"success": True, "message": "Task 'unowned_art_cleanup' is already running"}
            if art_pipeline.ART_MAINTENANCE_LOCK.locked():
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Another artwork task (thumbnail backfill or cleanup) is running; try again when it finishes.",
                )
            _running_tasks.add("unowned_art_cleanup")

        def _art_cleanup_thread():
            try:
                art_cache_cleanup.run_cleanup_task(db, TRIGGER_MANUAL)
            except Exception as exc:  # the run is recorded as failed; keep the thread from dying silently
                logger.error("Unowned artwork cleanup failed: %s", safe_exc(exc))
            finally:
                with _tasks_lock:
                    _running_tasks.discard("unowned_art_cleanup")

        threading.Thread(target=_art_cleanup_thread, daemon=True, name="ManualArtCacheCleanupTask").start()

    elif task_id == "scrobble_sync":
        def _scrobble(run: RunHandle) -> None:
            outcome = scrobble_worker.run_now(db, config)
            run.message = f"ingested={outcome.get('ingested', 0)}, retried={outcome.get('retried', 0)}"

        _run_manual(db, task_id, "ManualScrobbleSyncTask", _scrobble)

    elif task_id == "mix_generation":
        def _mix(run: RunHandle) -> None:
            outcome = mix_worker.run_now(db, config)
            run.message = f"due={outcome.get('due', 0)}, generated={outcome.get('generated', 0)}, errors={outcome.get('errors', 0)}"

        _run_manual(db, task_id, "ManualMixGenerationTask", _mix)

    elif task_id == "backup":
        from trackseerr.backup import create_backup, get_backup_retention_days, prune_backups

        def _backup(run: RunHandle) -> None:
            retention = get_backup_retention_days(db)
            path = create_backup(db, kind="manual")
            pruned = prune_backups(retention_days=retention, backup_dir=path.parent)
            run.message = f"created={path.name}, pruned={len(pruned)}"

        _run_manual(db, task_id, "ManualBackupTask", _backup)

    elif task_id == "update_check":
        def _update(run: RunHandle) -> None:
            outcome = run_update_check(db, config)
            if outcome.get("error"):
                run.failed = outcome["error"]
                run.message = f"error: {outcome['error']}"
            elif outcome.get("latest_version"):
                avail = " (update available)" if outcome.get("update_available") else ""
                run.message = f"latest={outcome['latest_version']}{avail}"
            else:
                run.message = "no releases found"

        _run_manual(db, task_id, "ManualUpdateCheckTask", _update)

    elif task_id == "rating_issue_sweep":
        from trackseerr.rating_issues import run_rating_issue_sweep

        def _rating_issues(run: RunHandle) -> None:
            outcome = run_rating_issue_sweep(db, config)
            s = outcome["servers"]
            u = outcome["users"]
            r = outcome["rated"]
            i = outcome["issues"]
            c = outcome["cleared"]
            run.message = f"servers={s}, users={u}, low ratings={r}, issues={i}, cleared={c}"
            if outcome["errors"] and not (r or i or c):
                run.failed = f"{outcome['errors']} user sweep(s) failed"

        _run_manual(db, task_id, "ManualRatingIssueTask", _rating_issues)

    elif task_id == "listenbrainz_history":
        from trackseerr.listenbrainz_history import run_listenbrainz_history

        def _listenbrainz_history(run: RunHandle) -> None:
            outcome = run_listenbrainz_history(db, config)
            u = outcome["users"]
            i = outcome["imported"]
            d = outcome["duplicates"]
            b = outcome["backfilling"]
            run.message = f"users={u}, imported={i}, duplicates={d}, backfilling={b}"
            if outcome["errors"] and not i:
                run.failed = f"{outcome['errors']} user import(s) failed"

        _run_manual(db, task_id, "ManualListenBrainzHistoryTask", _listenbrainz_history)

    elif task_id == "health_check":
        from trackseerr.system_health import run_health_checks

        def _health(run: RunHandle) -> None:
            outcome = run_health_checks(db, config)
            checked = outcome.get("checked", 0)
            errors = outcome.get("errors", 0)
            alerts = outcome.get("alerts", 0)
            run.message = f"{checked} checked, {errors} failing, {alerts} alerts"

        _run_manual(db, task_id, "ManualHealthCheckTask", _health)

    elif task_id == "track_credits_backfill":
        def _credits(run: RunHandle) -> None:
            from trackseerr.mb_metadata_store import get_shared_enricher
            from trackseerr.track_credits_backfill import run_credits_backfill

            counts = run_credits_backfill(db, get_shared_enricher(db), should_stop=run.should_stop)
            run.message = ", ".join(f"{k}={v}" for k, v in counts.items())

        _run_manual(db, task_id, "ManualTrackCreditsTask", _credits, cancellable=True)

    elif task_id == "acoustid_contribute":
        def _contribute(run: RunHandle) -> None:
            from trackseerr.acoustid_contrib import run_acoustid_contribution

            counts = run_acoustid_contribution(db, should_stop=run.should_stop)
            run.message = ", ".join(f"{k}={v}" for k, v in counts.items())

        _run_manual(db, task_id, "ManualAcoustidContributeTask", _contribute, cancellable=True)

    elif task_id == "mb_release_match":
        def _match(run: RunHandle) -> None:
            from trackseerr.artist_repair import run_repair_and_match

            run_repair_and_match(db, run)

        _run_manual(db, task_id, "ManualMbReleaseMatchTask", _match, cancellable=True)

    elif task_id == "playlist_request_repair":
        def _repair(run: RunHandle) -> None:
            from trackseerr.playlist_request_cleanup import run_playlist_request_repair

            counts = run_playlist_request_repair(db, should_stop=run.should_stop)
            run.message = ", ".join(f"{k}={v}" for k, v in counts.items())

        _run_manual(db, task_id, "ManualPlaylistRequestRepairTask", _repair, cancellable=True)

    elif task_id == "quality_cutoff_recheck":
        def _recheck(run: RunHandle) -> None:
            from trackseerr.quality_cutoff import run_quality_cutoff_recheck

            counts = run_quality_cutoff_recheck(db, should_stop=run.should_stop)
            run.message = ", ".join(f"{k}={v}" for k, v in counts.items())

        _run_manual(db, task_id, "ManualQualityCutoffRecheckTask", _recheck, cancellable=True)

    elif task_id == "slskd_soften_peer_blocks":
        def _soften(run: RunHandle) -> None:
            counts = db.convert_slskd_peer_blocks()
            run.message = ", ".join(f"{k}={v}" for k, v in counts.items())

        _run_manual(db, task_id, "ManualSlskdSoftenPeerBlocksTask", _soften, cancellable=False)

    elif task_id == "slskd_share_rescan":
        def _rescan(run: RunHandle) -> None:
            ok, failed = slskd_share_rescan.run_now(db)
            run.message = f"asked={ok}, failed={failed}" if (ok or failed) else "no slskd client to rescan"

        _run_manual(db, task_id, "ManualSlskdShareRescanTask", _rescan, cancellable=False)

    elif task_id == "library_self_heal":
        with _tasks_lock:
            if "library_self_heal" in _running_tasks or task_manager.is_cancellable("library_self_heal") or library_self_heal_worker.has_active_run():
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Task 'library_self_heal' is already running")
        _run_manual(
            db,
            task_id,
            "ManualLibrarySelfHealTask",
            lambda run: run_self_heal(db, config, run),
            cancellable=True,
        )

    return {"success": True, "message": f"Task '{task_id}' dispatched successfully"}


@router.get(
    "/queue",
    response_model=JobQueueSnapshot, response_model_exclude_unset=True,
    summary="Running, queued and recently finished background jobs",
    dependencies=[Depends(require_core_tier)],
)
def get_job_queue(_admin: dict[str, Any] = Depends(require_admin)) -> dict[str, list[dict[str, Any]]]:
    """In-memory job list: what is running now, what is queued, and the last 50 finished runs (admin only)."""
    return job_tracker.snapshot()


@router.get(
    "/lidarr-health",
    response_model=LidarrHealthResponse, response_model_exclude_unset=True,
    summary="Lidarr reachability, version and health checks",
    dependencies=[Depends(require_core_tier)],
)
def get_lidarr_health(
    db: Database = Depends(get_db),
    config: Config = Depends(get_config),
    _admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    """Lidarr's own health checks. Native mode never contacts Lidarr. Never raises: an unreachable Lidarr is
    reported as ``reachable: false`` with the checks empty."""
    mode = get_library_mode(db)
    if mode != MODE_LIDARR:
        return {"mode": MODE_NATIVE, "reachable": None, "version": None, "health": []}
    unreachable: dict[str, Any] = {"mode": MODE_LIDARR, "reachable": False, "version": None, "health": []}
    try:
        client = build_lidarr_client(db, config)
        if client is None:
            return unreachable
        status_info = client.test_connection()
        if not status_info.get("online"):
            logger.info("Lidarr health: not reachable (%s)", redact_text(str(status_info.get("error", ""))))
            return unreachable
        return {
            "mode": MODE_LIDARR,
            "reachable": True,
            "version": status_info.get("version"),
            "health": client.get_health(),
        }
    except (LidarrApiError, sqlite3.Error) as exc:
        logger.warning("Lidarr health check failed: %s", redact_text(str(exc)))
        return unreachable


def _record_cancel_event(db: Database, task_id: str) -> None:
    _record_task_event(db, task_id, "task_cancelled", f"Scheduled task '{task_id}' cancelled by admin")


@router.post("/tasks/{task_id}/cancel", response_model=TaskActionResult, response_model_exclude_unset=True, summary="Cancel a running scheduled task")
def cancel_scheduled_task(
    task_id: str,
    db: Database = Depends(get_db),
    _admin: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    """Cancels a running task if supported (admin required)."""
    if task_id not in VALID_TASK_IDS:
        raise HTTPException(status_code=404, detail=f"Task '{task_id}' not found")

    if task_id == "filesystem_scan":
        library_scanner.cancel_scan()
        _record_cancel_event(db, task_id)
        return {"success": True, "message": "Filesystem scan cancelled"}

    elif task_id == "lidarr_auto_trickle":
        lidarr_worker.cancel()
        _record_cancel_event(db, task_id)
        return {"success": True, "message": "Lidarr trickle worker cancelled"}

    elif task_id == "backup":
        from trackseerr.backup import cancel_backup

        cancel_backup()
        _record_cancel_event(db, task_id)
        return {"success": True, "message": "Backup task cancelled"}

    elif task_id == "lidarr_migration":
        lidarr_migration_job.cancel()
        _record_cancel_event(db, task_id)
        return {"success": True, "message": "Lidarr import cancelled"}

    elif task_manager.request_cancel(task_id):
        _record_cancel_event(db, task_id)
        return {"success": True, "message": "Cancelling — stops after the current item"}

    else:
        raise HTTPException(
            status_code=400,
            detail=f"Task '{task_id}' does not support cancellation",
        )
