"""Scheduled warm-up: build each user's Discover page and taste map ahead of time so they open ready."""

from __future__ import annotations

import logging
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Optional

import httpx
import requests

from trackseerr import for_me, taste_map
from trackseerr.clients.import_lists.base import ImportListError
from trackseerr.mb_metadata_store import get_shared_discovery_client
from trackseerr.read_only import is_read_only, log_blocked
from trackseerr.redaction import safe_exc
from trackseerr.task_manager import (
    TRIGGER_MANUAL,
    TRIGGER_SCHEDULED,
    record_task_run,
    register_manual_run,
    unregister_manual_run,
    wait_for_next_cycle,
)

logger = logging.getLogger(__name__)

WORKER_INTERVAL_SECONDS = 6 * 3600.0
WORKER_INITIAL_DELAY_SECONDS = 120.0
MAP_WINDOW = "365d"

_WARM_ERRORS = (
    requests.RequestException,
    httpx.HTTPError,
    ImportListError,
    OSError,
    sqlite3.Error,
    ValueError,
    KeyError,
    TypeError,
)

_run_lock = threading.Lock()
_status_lock = threading.Lock()
_running = False
_last_run: dict[str, Any] = {}


@dataclass
class WarmResult:
    users: int = 0
    discover_built: int = 0
    maps_built: int = 0
    failed: int = 0
    message: str = ""

    def summary(self) -> str:
        if self.message:
            return self.message
        return (
            f"{self.users} user(s): {self.discover_built} Discover page(s) and "
            f"{self.maps_built} map(s) built, {self.failed} failed"
        )


def _discover_running(user_id: str) -> bool:
    with for_me._BUILDING_LOCK:
        return user_id in for_me._BUILDING


def _warm_user(db: Any, config: Any, discovery: Any, user: dict[str, Any], result: WarmResult) -> None:
    user_id = str(user["id"])
    try:
        if not _discover_running(user_id):
            snap = for_me.load_snapshot(db, user_id)
            if snap is None or for_me.is_stale(snap):
                for_me.get_or_build(db, config, discovery, user, force=True)
                result.discover_built += 1
        if taste_map.warm_taste_map(db, discovery, user_id, MAP_WINDOW, config):
            result.maps_built += 1
    except _WARM_ERRORS as exc:
        result.failed += 1
        logger.warning("Discover warm-up failed for user %s: %s", user_id, safe_exc(exc))


def run_discover_warm(
    db: Any, config: Any, should_stop: Optional[Callable[[], bool]] = None
) -> dict[str, int]:
    """Warms every enabled user, one at a time. Returns counts (users, discover_built, maps_built, failed)."""
    result = WarmResult()
    discovery = get_shared_discovery_client(db)
    for user in db.list_users():
        if user.get("disabled"):
            continue
        if should_stop is not None and should_stop():
            break
        result.users += 1
        _warm_user(db, config, discovery, user, result)
    logger.info("Discover warm-up: %s", result.summary())
    return {
        "users": result.users,
        "discover_built": result.discover_built,
        "maps_built": result.maps_built,
        "failed": result.failed,
    }


def _summary(counts: dict[str, int]) -> str:
    return (
        f"{counts['users']} user(s): {counts['discover_built']} Discover page(s) and "
        f"{counts['maps_built']} map(s) built, {counts['failed']} failed"
    )


def get_status() -> dict[str, Any]:
    with _status_lock:
        return {"running": _running or _run_lock.locked(), "last_run": dict(_last_run) or None}


def _run_locked(db: Any, config: Any, run: Any = None) -> dict[str, Any]:
    if is_read_only():
        log_blocked("discover warm-up")
        if run is not None:
            run.discard = True
        return {"message": "Skipped: read-only mode"}
    if not _run_lock.acquire(blocking=False):
        if run is not None:
            run.discard = True
        return {"message": "A Discover warm-up is already running"}
    try:
        try:
            counts: dict[str, Any] = dict(
                run_discover_warm(db, config, should_stop=run.should_stop if run is not None else None)
            )
        except sqlite3.Error as exc:
            logger.error("Discover warm-up database error: %s", safe_exc(exc))
            return {"message": f"Database error: {safe_exc(exc)}"}
        counts["message"] = _summary(counts)
        with _status_lock:
            _last_run.update(
                finished_at=datetime.now(timezone.utc).isoformat(),
                failed=counts["failed"],
                summary=counts["message"],
            )
        return counts
    finally:
        _run_lock.release()


def _run_recorded(db: Any, trigger: str, config: Any = None) -> dict[str, Any]:
    with record_task_run(db, "discover_warm", trigger) as run:
        register_manual_run("discover_warm", run)
        try:
            result = _run_locked(db, config, run)
            run.message = str(result.get("message") or "")
            if run.should_stop() and not run.discard:
                run.cancelled = True
        finally:
            unregister_manual_run("discover_warm", run)
        return result


def start_discover_warm_async(db: Any, config: Any = None) -> bool:
    """Run one warm-up in a background thread. Returns False when one is already running."""
    global _running
    with _status_lock:
        if _running or _run_lock.locked():
            return False
        _running = True

    def _go() -> None:
        global _running
        try:
            _run_recorded(db, TRIGGER_MANUAL, config=config)
        except Exception:
            logger.exception("Discover warm-up failed")
        finally:
            with _status_lock:
                _running = False

    threading.Thread(target=_go, daemon=True, name="ManualDiscoverWarmTask").start()
    return True


class DiscoverWarmWorker:
    """Daemon thread: one warm-up 2 minutes after start, then on the configured interval."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._is_running = False

    def is_running(self) -> bool:
        with self._lock:
            return self._is_running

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
            try:
                if not self._stop_event.wait(initial_delay):
                    while not self._stop_event.is_set():
                        self.run_once(db, config=config)
                        if wait_for_next_cycle(self._stop_event, cycle_interval):
                            break
            finally:
                with self._lock:
                    self._is_running = False

        self._thread = threading.Thread(target=_loop, daemon=True, name="DiscoverWarmWorkerThread")
        self._thread.start()
        return True

    def run_once(self, db: Any, config: Any = None) -> bool:
        try:
            _run_recorded(db, TRIGGER_SCHEDULED, config=config)
            return True
        except Exception:
            logger.exception("DiscoverWarmWorker: warm-up failed")
            return False

    def stop(self) -> None:
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread() and thread.is_alive():
            thread.join(timeout=5.0)
        with self._lock:
            self._is_running = False


discover_warm_worker = DiscoverWarmWorker()
