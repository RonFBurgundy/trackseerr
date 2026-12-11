"""Inbox folder watcher: auto-imports settled CD rips and store purchases."""

from __future__ import annotations

import logging
import os
import sqlite3
import threading
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from fastapi import HTTPException

from trackseerr.item_history import TRIGGER_MANUAL_IMPORT, GrabTrigger
from trackseerr.media_servers import registry
from trackseerr.redaction import safe_exc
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
_running = False
_last_run: dict[str, Any] = {}


def _is_settled(files: list[Path], now: float) -> bool:
    newest_mtime = max(p.stat().st_mtime for p in files)
    return (now - newest_mtime) >= SETTLE_SECONDS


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

    unowned = _tracks_without_file(db, [{"id": tid} for tid in track_ids])
    if len(unowned) != len(track_ids):
        return None, "tracks already have files"

    return items, ""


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
    res = commit_manual_import(
        body,
        db,
        media_client,
        actor={"id": None, "username": "Inbox"},
        trigger=GrabTrigger(TRIGGER_MANUAL_IMPORT, ref=tag, label=f"Inbox ({tag})"),
    )
    imported_count = int(res.get("imported_count") or 0)
    failed_count = int(res.get("failed_count") or 0)
    result.imported_files += imported_count

    if failed_count == 0 and imported_count == len(items):
        result.imported_folders += 1
        if folder != inbox:
            try:
                os.rmdir(folder)
            except OSError:
                pass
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
) -> None:
    """Evaluate and optionally import one folder inside the inbox."""
    if not _is_settled(files, now):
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


def run_inbox_import(db: Any, config: Any = None) -> InboxResult:
    """Scan the configured Inbox folder and auto-import settled, unambiguous album folders."""
    settings = db.get_media_management_settings()
    if str(settings.get("library_mode") or "").lower() == "lidarr":
        result = InboxResult(skip_reason="Skipped: Lidarr manages the library")
        _record_last_run(result)
        return result

    raw_inbox = str(settings.get("inbox_folder_path") or "").strip()
    if not raw_inbox:
        result = InboxResult(skip_reason="No inbox folder set")
        _record_last_run(result)
        return result

    inbox = Path(raw_inbox)
    if not inbox.is_dir():
        result = InboxResult(skip_reason="Inbox folder not found")
        _record_last_run(result)
        return result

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
            _process_folder(db, inbox, folder, by_folder[folder], auto_import, media_client, result, now)
        except (OSError, sqlite3.Error, ValueError, HTTPException) as exc:
            logger.warning("Inbox import failed for %s: %s", folder, safe_exc(exc))
            result.errors.append(f"{folder}: {safe_exc(exc)}")

    _record_last_run(result)
    return result


def get_status() -> dict[str, Any]:
    with _status_lock:
        return {"running": _running, "last_run": dict(_last_run) or None}


def _run_recorded(db: Any, trigger: str, config: Any = None) -> InboxResult:
    """``run_inbox_import`` wrapped in the task run history."""
    with record_task_run(db, "inbox_import", trigger) as run:
        result = run_inbox_import(db, config=config)
        run.message = result.summary()
        return result


def start_inbox_import_async(db: Any, config: Any = None) -> bool:
    """Run one inbox scan in a background thread. Returns False when one is already running."""
    global _running
    with _status_lock:
        if _running:
            return False
        _running = True

    def _go() -> None:
        global _running
        try:
            _run_recorded(db, TRIGGER_MANUAL, config=config)
        except (sqlite3.Error, OSError) as exc:
            logger.error("Inbox import failed: %s", safe_exc(exc))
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
            if not self._stop_event.wait(initial_delay):
                while not self._stop_event.is_set():
                    self.run_once(db, config=config)
                    if wait_for_next_cycle(self._stop_event, cycle_interval):
                        break
            with self._lock:
                self._is_running = False

        self._thread = threading.Thread(target=_loop, daemon=True, name="InboxWorkerThread")
        self._thread.start()
        return True

    def run_once(self, db: Any, config: Any = None) -> bool:
        try:
            _run_recorded(db, TRIGGER_SCHEDULED, config=config)
            return True
        except (sqlite3.Error, OSError) as exc:
            logger.error("InboxWorker: inbox import failed: %s", safe_exc(exc))
            return False

    def stop(self) -> None:
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread() and thread.is_alive():
            thread.join(timeout=5.0)
        with self._lock:
            self._is_running = False


inbox_worker = InboxWorker()
