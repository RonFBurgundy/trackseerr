"""Inbox folder watcher: auto-imports settled CD rips and store purchases."""

from __future__ import annotations

import errno
import logging
import os
import sqlite3
import stat
import threading
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from fastapi import HTTPException

from trackseerr.item_history import TRIGGER_MANUAL_IMPORT, GrabTrigger, provenance
from trackseerr.media_servers import registry
from trackseerr.read_only import is_read_only, log_blocked
from trackseerr.redaction import safe_exc
from trackseerr.storage_common import clean_library_name
from trackseerr.store_links import STORE_ORDER
from trackseerr.task_manager import (
    TRIGGER_MANUAL,
    TRIGGER_SCHEDULED,
    record_task_run,
    wait_for_next_cycle,
)

logger = logging.getLogger(__name__)

SETTLE_SECONDS = 120
RIP_DIRS: frozenset[str] = frozenset({"rip", "rips", "cd", "cds", "cd rips"})
PURCHASE_DIRS: frozenset[str] = frozenset({"purchase", "purchases", "bought", "store", "stores"})
KNOWN_STORES: frozenset[str] = frozenset(STORE_ORDER) | {"apple", "amazon"}

WORKER_INTERVAL_SECONDS = 15 * 60.0
WORKER_INITIAL_DELAY_SECONDS = 60.0


def source_tag(inbox: Path, folder: Path) -> str:
    """Return a provenance ref tag for ``folder`` relative to ``inbox``."""
    try:
        parts = folder.relative_to(inbox).parts
    except ValueError:
        return "inbox"
    if not parts:
        return "inbox"
    first = parts[0].lower()
    if first in RIP_DIRS:
        return "rip"
    if first in PURCHASE_DIRS:
        if len(parts) >= 2 and parts[1].lower() in KNOWN_STORES:
            return f"purchase:{parts[1].lower()}"
        return "purchase"
    return "inbox"


@dataclass
class InboxResult:
    """Outcome summary for an inbox import pass."""

    imported_files: int = 0
    imported_folders: int = 0
    review_folders: list[str] = field(default_factory=list)
    waiting_folders: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    skip_reason: Optional[str] = None

    def summary(self) -> str:
        """Return a concise human-readable summary string."""
        if self.skip_reason:
            return self.skip_reason
        return (
            f"imported={self.imported_folders} folders ({self.imported_files} files), "
            f"needs review={len(self.review_folders)}, still copying={len(self.waiting_folders)}"
        )


_status_lock = threading.Lock()
_run_lock = threading.Lock()
_running = False
_last_run: dict[str, Any] = {}


def _newest_file_mtime(folder: Path) -> float:
    """Newest ``max(mtime, ctime)`` over every regular file directly in ``folder``."""
    newest = 0.0
    for entry in folder.iterdir():
        st = entry.lstat()
        if not stat.S_ISREG(st.st_mode):
            continue
        newest = max(newest, st.st_mtime, st.st_ctime)
    return newest


def _is_settled(folder: Path, now: float) -> bool:
    """True when the folder's files have been untouched for at least ``SETTLE_SECONDS``."""
    return (now - _newest_file_mtime(folder)) >= SETTLE_SECONDS


def _has_outside_links(inbox: Path, files: list[Path]) -> bool:
    """True when any audio file is a symlink or resolves outside the inbox."""
    inbox_real = inbox.resolve()
    for p in files:
        if p.is_symlink() or not p.resolve().is_relative_to(inbox_real):
            return True
    return False


def _has_multiple_editions(db: Any, album_id: str) -> bool:
    """True when the album's artist has several library albums with this album's (cleaned) title."""
    album = db.get_library_album(album_id)
    if not album:
        return False
    wanted = clean_library_name(str(album.get("title") or ""))
    siblings = db.list_library_albums(artist_id=album.get("artist_id"), limit=100000)
    return sum(1 for a in siblings if clean_library_name(str(a.get("title") or "")) == wanted) > 1


def _match_folder_items(db: Any, files: list[Path]) -> tuple[Optional[list[dict[str, Any]]], str]:
    """Scan all files in a folder and validate whether they cleanly match one unowned library album."""
    from trackseerr.api.routes.library.manual_import import _scan_one_file, _tracks_without_file

    items = [_scan_one_file(db, p)[1] for p in files]
    if any(
        it["confidence"] != 1.0
        or not it.get("matched_artist_id")
        or not it.get("matched_album_id")
        or not it.get("matched_track_id")
        for it in items
    ):
        return None, "no album match"

    if len({it["matched_album_id"] for it in items}) != 1:
        return None, "files match different albums"

    track_ids = [it["matched_track_id"] for it in items]
    if len(set(track_ids)) != len(track_ids):
        return None, "no album match"

    if _has_multiple_editions(db, str(items[0]["matched_album_id"])):
        return None, "more than one edition of this album is in the library"

    unowned = _tracks_without_file(db, [{"id": tid} for tid in track_ids])
    if len(unowned) != len(track_ids):
        return None, "tracks already have files"

    return items, ""


def _is_source_dir(inbox: Path, d: Path) -> bool:
    """True for the inbox itself and its top-level ``rips``/``purchases`` style folders, which are never removed."""
    if d == inbox:
        return True
    return d.parent == inbox and d.name.lower() in (RIP_DIRS | PURCHASE_DIRS)


def _try_rmdir(d: Path) -> bool:
    """Remove an empty folder. Returns False (after logging why) when it could not be removed."""
    try:
        os.rmdir(d)
    except OSError as exc:
        if exc.errno == errno.ENOTEMPTY:
            logger.debug("Inbox folder %s kept: it still has files in it", d)
        else:
            logger.warning("Could not remove inbox folder %s: %s", d, safe_exc(exc))
        return False
    return True


def _remove_empty_dirs(inbox: Path, folder: Path) -> None:
    """Remove ``folder`` if empty, then any now-empty parents below the inbox (never the inbox or its source folders)."""
    current = folder
    while current != inbox and inbox in current.parents and not _is_source_dir(inbox, current):
        if not _try_rmdir(current):
            return
        current = current.parent


def _import_matched_folder(
    db: Any,
    inbox: Path,
    folder: Path,
    items: list[dict[str, Any]],
    media_client: Optional[Any],
    result: InboxResult,
) -> None:
    """Commit a matched folder through Manual Import and remove it if empty."""
    from trackseerr.api.routes.library.manual_import import commit_manual_import
    from trackseerr.api.routes.library.models import ManualImportCommitRequest, ManualImportItem

    tag = source_tag(inbox, folder)
    body = ManualImportCommitRequest(
        items=[
            ManualImportItem(
                source_path=it["file_path"],
                artist_id=it["matched_artist_id"],
                album_id=it["matched_album_id"],
                track_id=it["matched_track_id"],
                mode="move",
            )
            for it in items
        ]
    )
    trigger = GrabTrigger(TRIGGER_MANUAL_IMPORT, ref=tag, label=f"Inbox ({tag})")
    # commit_manual_import sets the ambient trigger itself; the context manager resets it so it never leaks.
    with provenance(trigger):
        res = commit_manual_import(
            body, db, media_client, actor={"id": None, "username": "Inbox"}, trigger=trigger, clear_collecting=False
        )
    imported_count = int(res.get("imported_count") or 0)
    failed_count = int(res.get("failed_count") or 0)
    result.imported_files += imported_count

    if failed_count == 0 and imported_count == len(items):
        result.imported_folders += 1
        _remove_empty_dirs(inbox, folder)
    else:
        result.errors.append(f"{folder}: {failed_count} file(s) failed to import")


def _process_folder(
    db: Any,
    inbox: Path,
    folder: Path,
    files: list[Path],
    auto_import: bool,
    media_client: Optional[Any],
    result: InboxResult,
    now: float,
    *,
    settle: bool = True,
) -> None:
    """Evaluate and optionally import one folder inside the inbox."""
    if _has_outside_links(inbox, files):
        logger.info("Inbox folder %s needs review: contains links to files outside the inbox", folder)
        result.review_folders.append(str(folder))
        return

    if settle and not _is_settled(folder, now):
        result.waiting_folders.append(str(folder))
        return

    if not auto_import:
        logger.info("Inbox folder %s needs review: auto import is off", folder)
        result.review_folders.append(str(folder))
        return

    items, reason = _match_folder_items(db, files)
    if items is None:
        logger.info("Inbox folder %s needs review: %s", folder, reason)
        result.review_folders.append(str(folder))
        return

    _import_matched_folder(db, inbox, folder, items, media_client, result)


def _record_last_run(result: InboxResult) -> None:
    with _status_lock:
        _last_run.update(
            finished_at=datetime.now(timezone.utc).isoformat(),
            imported_files=result.imported_files,
            imported_folders=result.imported_folders,
            review_folders=len(result.review_folders),
            waiting_folders=len(result.waiting_folders),
            errors=len(result.errors),
            summary=result.summary(),
        )


def _overlap_reason(db: Any, settings: dict[str, Any], inbox: Path) -> Optional[str]:
    """Skip reason when the inbox overlaps the library or a download/staging folder, else ``None``."""
    from trackseerr.download_roots import allowed_roots_for_all_clients

    inbox_real = inbox.resolve()
    others: list[Path] = []
    library_raw = str(settings.get("root_folder_path") or "").strip()
    if library_raw:
        others.append(Path(library_raw).resolve())
    others.extend(r for r in allowed_roots_for_all_clients(db, settings).roots if r != inbox_real)
    for other in others:
        if inbox_real.is_relative_to(other) or other.is_relative_to(inbox_real):
            return "Inbox folder overlaps the library or a download folder; fix it in Settings"
    return None


def _close_fulfilled_requests(db: Any) -> None:
    try:
        db.close_fulfilled_catalog_requests()
    except sqlite3.Error as exc:
        logger.warning("Failed to close fulfilled requests after inbox import: %s", safe_exc(exc))


def _clear_collecting(db: Any) -> None:
    try:
        db.clear_collected_albums()
    except sqlite3.Error as exc:
        logger.warning("Failed to clear completed 'getting it myself' albums: %s", safe_exc(exc))


def _skip(reason: str) -> InboxResult:
    result = InboxResult(skip_reason=reason)
    _record_last_run(result)
    return result


def _scan_inbox(
    db: Any, config: Any, settings: dict[str, Any], inbox: Path, *, settle: bool = True
) -> InboxResult:
    from trackseerr.api.routes.library.manual_import import _walk_audio_files

    by_folder: dict[Path, list[Path]] = defaultdict(list)
    for audio_file in _walk_audio_files(inbox):
        by_folder[audio_file.parent].append(audio_file)

    auto_import = bool(settings.get("inbox_auto_import", True))
    media_client = registry.client_for(registry.primary_server(config)) if config is not None else None
    result = InboxResult()
    now = time.time()

    for folder in sorted(by_folder):
        try:
            _process_folder(
                db, inbox, folder, by_folder[folder], auto_import, media_client, result, now, settle=settle
            )
        except (OSError, sqlite3.Error, ValueError, HTTPException) as exc:
            logger.warning("Inbox import failed for %s: %s", folder, safe_exc(exc))
            result.errors.append(f"{folder}: {safe_exc(exc)}")

    if result.imported_files > 0:
        _close_fulfilled_requests(db)
        _clear_collecting(db)
    return result


def _run_locked(db: Any, config: Any, *, settle: bool = True) -> InboxResult:
    settings = db.get_media_management_settings()
    if str(settings.get("library_mode") or "").lower() == "lidarr":
        return _skip("Skipped: Lidarr manages the library")

    raw_inbox = str(settings.get("inbox_folder_path") or "").strip()
    if not raw_inbox:
        return _skip("No inbox folder set")

    inbox = Path(raw_inbox)
    if not inbox.is_dir():
        return _skip("Inbox folder not found")

    overlap = _overlap_reason(db, settings, inbox)
    if overlap:
        return _skip(overlap)

    result = _scan_inbox(db, config, settings, inbox, settle=settle)
    _record_last_run(result)
    return result


def run_inbox_import(db: Any, config: Any = None, *, settle: bool = True) -> InboxResult:
    """Scan the configured Inbox folder and auto-import settled, unambiguous album folders."""
    if is_read_only():
        log_blocked("inbox import")
        return _skip("Skipped: read-only mode")
    if not _run_lock.acquire(blocking=False):
        return InboxResult(skip_reason="An inbox scan is already running")
    try:
        return _run_locked(db, config, settle=settle)
    finally:
        _run_lock.release()


def get_status() -> dict[str, Any]:
    with _status_lock:
        return {"running": _running or _run_lock.locked(), "last_run": dict(_last_run) or None}


def _run_recorded(db: Any, trigger: str, config: Any = None, *, settle: bool = True) -> InboxResult:
    """``run_inbox_import`` wrapped in the task run history."""
    with record_task_run(db, "inbox_import", trigger) as run:
        result = run_inbox_import(db, config=config, settle=settle)
        run.message = result.summary()
        return result


def start_inbox_import_async(db: Any, config: Any = None, *, settle: bool = False) -> bool:
    """Run one inbox scan in a background thread. Returns False when one is already running."""
    global _running
    with _status_lock:
        if _running or _run_lock.locked():
            return False
        _running = True

    def _go() -> None:
        global _running
        try:
            _run_recorded(db, TRIGGER_MANUAL, config=config, settle=settle)
        except Exception:
            logger.exception("Inbox import failed")
        finally:
            with _status_lock:
                _running = False

    threading.Thread(target=_go, daemon=True, name="InboxImport").start()
    return True


class InboxWorker:
    """Daemon thread: one inbox scan shortly after start, then on the configured interval."""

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

        self._thread = threading.Thread(target=_loop, daemon=True, name="InboxWorkerThread")
        self._thread.start()
        return True

    def run_once(self, db: Any, config: Any = None) -> bool:
        try:
            _run_recorded(db, TRIGGER_SCHEDULED, config=config)
            return True
        except Exception:
            logger.exception("InboxWorker: inbox import failed")
            return False

    def stop(self) -> None:
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread() and thread.is_alive():
            thread.join(timeout=5.0)
        with self._lock:
            self._is_running = False


inbox_worker = InboxWorker()
