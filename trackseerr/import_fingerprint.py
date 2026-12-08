"""Background AcoustID fingerprinting queue for freshly imported library files."""

from __future__ import annotations

import logging
import queue
import sqlite3
import threading
import time
from typing import Any, Optional

from trackseerr.library import FingerprintUnavailable
from trackseerr.read_only import is_read_only
from trackseerr.redaction import safe_exc
from trackseerr.rename_verification import verify_file

logger = logging.getLogger(__name__)

_queue: queue.Queue[tuple[Any, str, str]] = queue.Queue()
_lock = threading.Lock()
_thread: Optional[threading.Thread] = None
_unavailable = False
_pending = 0


def _worker() -> None:
    """Process queued import fingerprint jobs one at a time."""
    global _unavailable, _pending
    while True:
        db, file_id, api_key = _queue.get()
        try:
            try:
                row = db.get_library_file(file_id)
                if row is None:
                    continue
                verify_file(db, row, api_key)
            except FingerprintUnavailable:
                with _lock:
                    if not _unavailable:
                        logger.warning(
                            "Audio fingerprinting unavailable; stopping import fingerprint worker until restart"
                        )
                    _unavailable = True
                return
            except (sqlite3.Error, OSError) as exc:
                logger.warning("Import fingerprint failed for file %s: %s", file_id, safe_exc(exc))
            finally:
                with _lock:
                    _pending = max(0, _pending - 1)
            time.sleep(0.4)
        finally:
            _queue.task_done()


def queue_import_fingerprint(
    db: Any,
    file_id: str,
    api_key: Optional[str],
    mode: Optional[str] = None,
) -> None:
    """Enqueue a freshly imported file for AcoustID fingerprinting when mode is 'all', configured, and writable."""
    global _thread, _pending
    if mode != "all" or not api_key or is_read_only():
        return
    with _lock:
        if _unavailable:
            return
        _pending += 1
        _queue.put((db, file_id, api_key))
        if _thread is None or not _thread.is_alive():
            _thread = threading.Thread(
                target=_worker,
                name="ImportFingerprintThread",
                daemon=True,
            )
            _thread.start()


def _drain_for_tests(timeout: float = 5.0) -> bool:
    """Wait until the import fingerprint queue is idle or the worker stops."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with _lock:
            t = _thread
            pending = _pending
        if pending == 0 or (t is not None and not t.is_alive()):
            return True
        time.sleep(0.01)
    return False
