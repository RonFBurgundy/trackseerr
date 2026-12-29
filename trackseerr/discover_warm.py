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

from trackseerr import for_me, taste_map, taste_profile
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
HISTORY_WINDOWS = ("all", "time")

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


_ACTIVITY_SQL = (
    "SELECT MAX(j) FROM ("
    "SELECT MAX(julianday(played_at)) AS j FROM user_listens "
    "WHERE user_id = ?1 AND julianday(played_at) >= julianday('now', '-90 days') "
    "UNION ALL SELECT MAX(julianday(created_at)) FROM user_discovery_feedback WHERE user_id = ?1 "
    "UNION ALL SELECT MAX(julianday(created_at)) FROM user_discover_events WHERE user_id = ?1 "
    "UNION ALL SELECT MAX(julianday(created_at)) FROM user_gem_events WHERE user_id = ?1)"
)
_RECENT_LISTENS_SQL = (
    "SELECT 1 FROM user_listens WHERE user_id = ? AND julianday(played_at) >= julianday('now', '-90 days') LIMIT 1"
)
_FEEDBACK_SQL = "SELECT 1 FROM user_discovery_feedback WHERE user_id = ? LIMIT 1"
_EVENTS_SQL = (
    "SELECT 1 FROM user_discover_events WHERE user_id = ?1 UNION ALL "
    "SELECT 1 FROM user_gem_events WHERE user_id = ?1 LIMIT 1"
)


@dataclass
class _Candidate:
    user: dict[str, Any]
    personal: bool
    shareable: bool  # fallback taste, nothing user-specific baked into the saved rows
    activity: float


def _has_row(db: Any, sql: str, user_id: str) -> bool:
    with db.reader() as conn:
        return conn.execute(sql, (user_id,)).fetchone() is not None


def _has_personal_data(db: Any, user_id: str) -> bool:
    """Recorded listens in the last 90 days, a ListenBrainz name, favourites, saved shows or Discover feedback."""
    cfg = db.get_scrobble_config(user_id) or {}
    return bool(
        _has_row(db, _RECENT_LISTENS_SQL, user_id)
        or str(cfg.get("listenbrainz_username") or "").strip()
        or db.list_favorite_artists(user_id)
        or db.list_saved_concert_shows(user_id, from_date=datetime.now(timezone.utc).date().isoformat())
        or _has_row(db, _FEEDBACK_SQL, user_id)
    )


def _candidate(db: Any, user: dict[str, Any]) -> _Candidate:
    user_id = str(user["id"])
    try:
        personal = _has_personal_data(db, user_id)
        with db.reader() as conn:
            row = conn.execute(_ACTIVITY_SQL, (user_id,)).fetchone()
        activity = float(row[0]) if row and row[0] is not None else 0.0
        shareable = False
        if not user.get("is_admin") and not personal and not _has_row(db, _EVENTS_SQL, user_id):
            cfg = db.get_scrobble_config(user_id) or {}
            has_lastfm = bool(str(cfg.get("lastfm_username") or "").strip())
            shareable = not has_lastfm and taste_profile.profile_source(db, user_id) == "library"
    except sqlite3.Error as exc:
        logger.warning("Discover warm-up could not read activity for user %s: %s", user_id, safe_exc(exc))
        return _Candidate(user, False, False, 0.0)
    return _Candidate(user, personal, shareable, activity)


def _ordered_candidates(db: Any, users: list[dict[str, Any]]) -> list[_Candidate]:
    """Enabled users with their own listening data first (most recently active first), then everyone else."""
    cands = [_candidate(db, u) for u in users if not u.get("disabled")]
    cands.sort(key=lambda c: (not c.personal, -c.activity))  # stable: name order breaks ties
    return cands


class _SharedBuild:
    """The first fallback-taste user built in a run; later fallback users copy its Discover rows and taste map."""

    def __init__(self) -> None:
        self.donor_id: Optional[str] = None

    def share_discover(self, db: Any, user_id: str) -> bool:
        if self.donor_id is None or _discover_running(user_id):
            return False
        donor = for_me.load_snapshot(db, self.donor_id)
        if donor is None:
            return False
        prev = for_me.load_snapshot(db, user_id)
        prev_hist = ((prev or {}).get("meta") or {}).get("spotlight_history")
        donor_hist = (donor.get("meta") or {}).get("spotlight_history") or []
        history = for_me._merge_spotlight_history(list(donor_hist), prev_hist if isinstance(prev_hist, list) else None)
        for_me.save_snapshot(db, user_id, donor["rows"], meta={"spotlight_history": history})
        return True

    def share_map(self, db: Any, user_id: str) -> bool:
        return self.donor_id is not None and taste_map.share_taste_map(db, self.donor_id, user_id, MAP_WINDOW)


def _warm_discover(
    db: Any, config: Any, discovery: Any, cand: _Candidate, shared: _SharedBuild, result: WarmResult
) -> None:
    user_id = str(cand.user["id"])
    if _discover_running(user_id):
        return
    snap = for_me.load_snapshot(db, user_id)
    if snap is not None and not for_me.is_stale(snap):
        return
    if cand.shareable and shared.share_discover(db, user_id):
        result.discover_built += 1
        return
    for_me.get_or_build(db, config, discovery, cand.user, force=True)
    result.discover_built += 1
    if cand.shareable and shared.donor_id is None:
        shared.donor_id = user_id


def _warm_history(db: Any, discovery: Any, user_id: str, config: Any, result: WarmResult) -> None:
    if taste_map._listens_summary(db, user_id)[0] <= 0:
        return
    for window in HISTORY_WINDOWS:
        if taste_map.warm_taste_map(db, discovery, user_id, window, config):
            result.maps_built += 1
    taste_map.build_taste_map_timeline(db, discovery, user_id, config)


def _warm_user(
    db: Any, config: Any, discovery: Any, cand: _Candidate, shared: _SharedBuild, result: WarmResult
) -> None:
    user_id = str(cand.user["id"])
    try:
        _warm_discover(db, config, discovery, cand, shared, result)
        if cand.shareable and shared.share_map(db, user_id):
            result.maps_built += 1
        elif taste_map.warm_taste_map(db, discovery, user_id, MAP_WINDOW, config):
            result.maps_built += 1
            if cand.shareable and shared.donor_id is None:
                shared.donor_id = user_id
        _warm_history(db, discovery, user_id, config, result)
    except _WARM_ERRORS as exc:
        result.failed += 1
        logger.warning("Discover warm-up failed for user %s: %s", user_id, safe_exc(exc))


def run_discover_warm(
    db: Any, config: Any, should_stop: Optional[Callable[[], bool]] = None
) -> dict[str, int]:
    """Warms every enabled user, one at a time: people with their own listening first, then the rest.

    Users whose taste falls back to the shared library get one shared build copied to each of them.
    Returns counts (users, discover_built, maps_built, failed).
    """
    result = WarmResult()
    discovery = get_shared_discovery_client(db)
    shared = _SharedBuild()
    for cand in _ordered_candidates(db, db.list_users()):
        if should_stop is not None and should_stop():
            break
        result.users += 1
        _warm_user(db, config, discovery, cand, shared, result)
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
