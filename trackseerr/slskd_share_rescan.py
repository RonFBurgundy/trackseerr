"""Keeps slskd's shared-folder index in step with the library.

slskd only rescans its shares at startup or on request, so after imports, renames, moves, deletes and retags other
Soulseek users would keep seeing stale paths. Every library-changing path already calls
``refresh_scheduler.request_library_refresh``; that hook calls :func:`request_rescan` here, which debounces the
requests (settle, cap and minimum gap below) and then asks each enabled slskd client to rescan. A daily task runs the
same rescan as a safety net (:func:`run_now`).
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from typing import Any, Callable, Optional

from trackseerr.clients.acquisition import get_acquisition_driver
from trackseerr.clients.acquisition.slskd import SlskdDriver
from trackseerr.models import DownloadDriverType
from trackseerr.read_only import is_read_only
from trackseerr.redaction import safe_exc
from trackseerr.task_manager import TRIGGER_SCHEDULED, record_task_run, wait_for_next_cycle

logger = logging.getLogger(__name__)

SETTLE_SECONDS = 15 * 60  # quiet time after the last change before a rescan
MAX_WAIT_SECONDS = 60 * 60  # a busy day still rescans this long after the first pending change
MIN_GAP_SECONDS = 30 * 60  # never rescan more often than this
SETTING_KEY = "rescan_shares_after_changes"
TASK_ID = "slskd_share_rescan"
WORKER_INITIAL_DELAY_SECONDS = 30 * 60
WORKER_INTERVAL_SECONDS = 24 * 60 * 60


class ShareRescanError(RuntimeError):
    """The rescan could not be scheduled (for example no thread could be started)."""


def _client_wants_rescan(client: dict[str, Any]) -> bool:
    """True when the slskd client has not switched ``rescan_shares_after_changes`` off (default on)."""
    raw = client.get("extra_settings_json")
    extra: Any = {}
    if isinstance(raw, dict):
        extra = raw
    elif raw:
        try:
            extra = json.loads(raw)
        except (ValueError, TypeError) as exc:
            logger.warning("Invalid extra_settings_json on slskd client %s: %s", client.get("name"), exc)
            return True
    if not isinstance(extra, dict):
        return True
    return extra.get(SETTING_KEY) is not False


def rescan_clients(db: Any) -> tuple[int, int]:
    """Asks every enabled slskd client that allows it to rescan. Returns (asked_ok, failed)."""
    ok = failed = 0
    try:
        clients = db.list_download_clients(enabled_only=True)
    except sqlite3.Error as exc:
        logger.warning("Could not list download clients for the share rescan: %s", safe_exc(exc))
        return 0, 0
    for client in clients:
        if str(client.get("driver_type", "")).lower() != DownloadDriverType.SLSKD.value:
            continue
        if not _client_wants_rescan(client):
            continue
        try:
            driver = get_acquisition_driver(client)
        except (ValueError, KeyError, TypeError) as exc:
            logger.warning("Could not build slskd driver for %s: %s", client.get("name"), safe_exc(exc))
            failed += 1
            continue
        if isinstance(driver, SlskdDriver) and driver.rescan_shares():
            ok += 1
        else:
            failed += 1
    return ok, failed


class _Debouncer:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._lock = threading.Lock()
        self._clock = clock
        self._timer: Optional[threading.Timer] = None
        self._db: Any = None
        self._first: Optional[float] = None
        self._last: Optional[float] = None
        self._last_rescan: Optional[float] = None
        self._count = 0

    def configure(self, db: Any) -> None:
        with self._lock:
            self._db = db

    def _fire_at(self) -> Optional[float]:
        if self._first is None or self._last is None:
            return None
        at = min(self._last + SETTLE_SECONDS, self._first + MAX_WAIT_SECONDS)
        if self._last_rescan is not None:
            at = max(at, self._last_rescan + MIN_GAP_SECONDS)
        return at

    def _arm_locked(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        at = self._fire_at()
        if at is None:
            return
        timer = threading.Timer(max(0.0, at - self._clock()), self.fire_if_due)
        timer.daemon = True
        timer.name = "SlskdShareRescanTimer"
        try:
            timer.start()
        except RuntimeError as exc:
            raise ShareRescanError(f"could not start the share rescan timer: {exc}") from exc
        self._timer = timer

    def request(self, reason: str, db: Any = None) -> None:
        if is_read_only():
            return
        with self._lock:
            if db is not None:
                self._db = db
            now = self._clock()
            if self._first is None:
                self._first = now
            self._last = now
            self._count += 1
            logger.debug("Soulseek share rescan requested: %s", reason)
            self._arm_locked()

    def fire_if_due(self) -> bool:
        """Runs the pending rescan when its time has come (re-arms otherwise). True when a rescan ran."""
        with self._lock:
            at = self._fire_at()
            if at is None:
                return False
            if self._clock() < at:
                self._arm_locked()
                return False
            db, count, first = self._db, self._count, self._first
            self._first = self._last = None
            self._count = 0
            self._last_rescan = self._clock()
            self._timer = None
        if db is None:
            logger.warning("Soulseek share rescan skipped: no database configured")
            return False
        ok, failed = rescan_clients(db)
        if ok or failed:
            waited = int((self._clock() - first) / 60) if first is not None else 0
            logger.info(
                "Asked Soulseek to rescan shares (%d library changes since %d min ago; %d ok, %d failed)",
                count, waited, ok, failed,
            )
        return True

    def flush_now(self) -> bool:
        """Runs a pending rescan immediately, ignoring the settle and gap rules."""
        with self._lock:
            if self._first is None:
                return False
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            self._last = self._first = self._clock() - MAX_WAIT_SECONDS
            self._last_rescan = None
        return self.fire_if_due()

    def note_rescanned(self) -> None:
        """Clears pending changes after a full rescan (the daily task) so the debouncer does not repeat it."""
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            self._first = self._last = None
            self._count = 0
            self._last_rescan = self._clock()

    def reset_for_tests(self, clock: Callable[[], float] = time.monotonic) -> None:
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
            self._timer = None
            self._db = None
            self._first = self._last = self._last_rescan = None
            self._count = 0
            self._clock = clock


_debouncer = _Debouncer()


def configure(db: Any) -> None:
    _debouncer.configure(db)


def request_rescan(reason: str, db: Any = None) -> None:
    """Notes that library files changed; a rescan follows once things settle (see module docstring)."""
    _debouncer.request(reason, db=db)


def fire_if_due() -> bool:
    return _debouncer.fire_if_due()


def flush_now() -> bool:
    return _debouncer.flush_now()


def reset_for_tests(clock: Callable[[], float] = time.monotonic) -> None:
    _debouncer.reset_for_tests(clock)


def run_now(db: Any) -> tuple[int, int]:
    """Rescans immediately on every opted-in slskd client (the daily task and the manual trigger)."""
    result = rescan_clients(db)
    _debouncer.note_rescanned()
    return result


def _run_recorded(db: Any, trigger: str) -> tuple[int, int]:
    with record_task_run(db, TASK_ID, trigger) as run:
        ok, failed = run_now(db)
        run.message = f"asked={ok}, failed={failed}" if (ok or failed) else "no slskd client to rescan"
        return ok, failed


class SlskdShareRescanWorker:
    """Daemon thread: the daily safety-net rescan."""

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
        configure(db)
        cycle_interval = interval_fn or (lambda: float(interval_seconds))

        def _loop() -> None:
            try:
                if not self._stop_event.wait(initial_delay):
                    while not self._stop_event.is_set():
                        self.run_once(db)
                        if wait_for_next_cycle(self._stop_event, cycle_interval):
                            break
            finally:
                with self._lock:
                    self._is_running = False

        self._thread = threading.Thread(target=_loop, daemon=True, name="SlskdShareRescanWorkerThread")
        self._thread.start()
        return True

    def run_once(self, db: Any) -> bool:
        try:
            _run_recorded(db, TRIGGER_SCHEDULED)
            return True
        except (sqlite3.Error, OSError, ValueError) as exc:
            logger.warning("SlskdShareRescanWorker: rescan failed: %s", safe_exc(exc))
            return False

    def stop(self) -> None:
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread() and thread.is_alive():
            thread.join(timeout=5.0)
        with self._lock:
            self._is_running = False


slskd_share_rescan_worker = SlskdShareRescanWorker()
