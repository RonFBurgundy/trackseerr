"""Scheduled import of each user's ListenBrainz listens into ``user_listens``.

Plays scrobbled from Navidrome, phones or other players then count like Plex plays. A first series of runs pages
backwards through the whole history, after which each run only asks for listens newer than the last one seen. A listen
TrackSeerr already has (same title within ten minutes) or one TrackSeerr submitted itself is not stored again.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from urllib.parse import quote

import requests

from trackseerr import listenbrainz_auth
from trackseerr.clients.import_lists.base import ImportListError, get_json
from trackseerr.lidarr_release import titles_match
from trackseerr.listenbrainz_user_stats import LB_API
from trackseerr.redaction import safe_exc
from trackseerr.spotify_history import Play, invalidate_user_discovery
from trackseerr.task_manager import TRIGGER_SCHEDULED, record_task_run, wait_for_next_cycle

logger = logging.getLogger(__name__)

SOURCE = "listenbrainz_import"
PAGE_SIZE = 1000
MAX_PAGES_PER_RUN = 50
OWN_CLIENT = "TrackSeerr"
# consecutive runs a user's import may hit a busy ListenBrainz before the run is marked failed (about 1 hour)
TRANSIENT_FAIL_AFTER = 4

_transient_streak: dict[str, int] = {}
_transient_streak_lock = threading.Lock()


class _AccountChanged(Exception):
    """The user changed or cleared their ListenBrainz account, or switched the import off, during a run."""


@dataclass
class _Progress:
    """One user's cursor and counters while a run is under way."""

    newest_ts: Optional[int] = None
    oldest_ts: Optional[int] = None
    backfill_done: bool = False
    imported: int = 0
    duplicates: int = 0
    # part of ``imported`` not yet added to the stored total
    unsaved: int = 0


def fetch_page(
    db: Any,
    username: str,
    token: Optional[str],
    *,
    min_ts: Optional[int] = None,
    max_ts: Optional[int] = None,
) -> list[dict[str, Any]]:
    """One page of a user's listens (newest first). Raises ``ImportListError`` when ListenBrainz refuses."""
    params: dict[str, Any] = {"count": PAGE_SIZE}
    if min_ts is not None:
        params["min_ts"] = int(min_ts)
    if max_ts is not None:
        params["max_ts"] = int(max_ts)
    own = str(token or "").strip()
    headers = {"Authorization": f"Token {own}"} if own else listenbrainz_auth.service_headers(db)
    try:
        data = get_json(f"{LB_API}/user/{quote(username, safe='')}/listens", params=params, headers=headers)
    except ImportListError as exc:
        # One user's rejected token must not pause ListenBrainz for everybody else.
        if not (own and exc.status == 401):
            listenbrainz_auth.note_failure(exc.status)
        raise
    payload = data.get("payload") if isinstance(data, dict) else None
    listens = payload.get("listens") if isinstance(payload, dict) else None
    if not isinstance(listens, list):
        raise ImportListError("ListenBrainz returned an unexpected response")
    return [row for row in listens if isinstance(row, dict)]


def _listen_ts(listen: dict[str, Any]) -> Optional[int]:
    value = listen.get("listened_at")
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def _text(value: Any) -> str:
    """A stripped string that SQLite can store, else ``""`` (lone surrogates cannot be encoded)."""
    if not isinstance(value, str):
        return ""
    return value.encode("utf-8", "ignore").decode("utf-8").strip()


def listen_to_play(listen: dict[str, Any]) -> Optional[Play]:
    """The listen as a ``Play``; None when it is blank, undated or was submitted by TrackSeerr itself."""
    meta = listen.get("track_metadata")
    if not isinstance(meta, dict):
        return None
    info = meta.get("additional_info")
    info = info if isinstance(info, dict) else {}
    if info.get("submission_client") == OWN_CLIENT:
        return None
    artist = _text(meta.get("artist_name"))
    title = _text(meta.get("track_name"))
    ts = _listen_ts(listen)
    if not artist or not title or ts is None:
        return None
    try:
        played_at = datetime.fromtimestamp(ts, tz=timezone.utc)
        duration_ms = max(0, int(info.get("duration_ms") or 0))
    except (TypeError, ValueError, OverflowError, OSError) as exc:
        logger.debug("Skipping an unreadable ListenBrainz listen: %s", safe_exc(exc))
        return None
    return Play(
        artist=artist,
        title=title,
        album=_text(meta.get("release_name")) or None,
        played_at=played_at,
        ms_played=duration_ms,
        source=SOURCE,
    )


def _already_played(db: Any, user_id: str, play: Play, played: str) -> bool:
    """True when the user has a row with a matching title within ten minutes. The artist credit is not compared."""
    lo = (play.played_at - timedelta(minutes=11)).isoformat(timespec="seconds")
    hi = (play.played_at + timedelta(minutes=11)).isoformat(timespec="seconds")
    rows = db.conn.execute(
        """
        SELECT title FROM user_listens
        WHERE user_id = ?
          AND (played_at BETWEEN ? AND ? OR played_at BETWEEN ? AND ?)
          AND ABS(julianday(played_at) - julianday(?)) * 1440.0 <= 10.0
        """,
        (user_id, lo, hi, lo.replace("T", " "), hi.replace("T", " "), played),
    ).fetchall()
    # The equality test covers titles that normalise to nothing (punctuation only), which never "match".
    return any(row[0] == play.title or titles_match(row[0], play.title) for row in rows)


def store_listens(db: Any, user_id: str, plays: list[Play]) -> tuple[int, int]:
    """Insert the plays not already logged, in one transaction; returns ``(imported, duplicates)``.

    Both forward statuses are ``skipped``: an imported listen is never scrobbled back out.
    """
    imported = 0
    duplicates = 0
    uid = str(user_id)
    with db._lock:
        try:
            for play in plays:
                played = play.played_at.isoformat(timespec="seconds")
                if _already_played(db, uid, play, played):
                    duplicates += 1
                    continue
                db.conn.execute(
                    """
                    INSERT INTO user_listens
                        (user_id, artist, title, album, duration_ms, played_at, source,
                         lastfm_status, listenbrainz_status)
                    VALUES (?, ?, ?, ?, ?, ?, ?, 'skipped', 'skipped')
                    """,
                    (uid, play.artist, play.title, play.album, play.ms_played or None, played, play.source),
                )
                imported += 1
            db.conn.commit()
        except sqlite3.Error as exc:
            logger.error("Storing ListenBrainz listens for %s failed; rolling back: %s", uid, safe_exc(exc))
            db.conn.rollback()
            raise
    return imported, duplicates


def _save(db: Any, user_id: str, progress: _Progress, error: Optional[str] = None) -> None:
    db.save_listenbrainz_history_state(
        user_id,
        newest_ts=progress.newest_ts,
        oldest_ts=progress.oldest_ts,
        backfill_done=progress.backfill_done,
        last_run_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        last_error=error,
        imported_delta=progress.unsaved,
    )
    progress.unsaved = 0


def _account_unchanged(db: Any, user: dict[str, Any]) -> bool:
    """True while the account this run started with is still linked and its import is still on."""
    config = db.get_scrobble_config(user["user_id"]) or {}
    username = str(config.get("listenbrainz_username") or "").strip()
    return username == user["listenbrainz_username"] and bool(config.get("listenbrainz_import_enabled"))


def _take_page(
    db: Any, user: dict[str, Any], listens: list[dict[str, Any]], progress: _Progress, *, last_of_history: bool = False
) -> None:
    """Store one page and move the cursors over it, so a later failure keeps the work already done."""
    if not _account_unchanged(db, user):
        raise _AccountChanged
    user_id = user["user_id"]
    plays = [play for play in (listen_to_play(row) for row in listens) if play is not None]
    imported, duplicates = store_listens(db, user_id, plays)
    # set only once the page is stored, so a failed write cannot mark an unfinished backfill as done
    progress.backfill_done = progress.backfill_done or last_of_history
    progress.imported += imported
    progress.unsaved += imported
    progress.duplicates += duplicates
    stamps = [ts for ts in (_listen_ts(row) for row in listens) if ts is not None]
    if stamps:
        progress.newest_ts = max([*stamps, progress.newest_ts or 0])
        progress.oldest_ts = min(stamps) if progress.oldest_ts is None else min(progress.oldest_ts, *stamps)
    _save(db, user_id, progress)


def _backfill(db: Any, user: dict[str, Any], progress: _Progress) -> None:
    for _ in range(MAX_PAGES_PER_RUN):
        before = progress.oldest_ts
        listens = fetch_page(db, user["listenbrainz_username"], user.get("listenbrainz_token"), max_ts=before)
        _take_page(db, user, listens, progress, last_of_history=len(listens) < PAGE_SIZE)
        # a page that does not move the cursor would be fetched again for ever
        if progress.backfill_done or progress.oldest_ts == before:
            return


def _follow(db: Any, user: dict[str, Any], progress: _Progress) -> None:
    """Fetch listens newer than the newest seen.

    With ``min_ts`` ListenBrainz answers with the oldest page after it, so a full page is followed by moving
    ``min_ts`` up to that page's newest listen.
    """
    for _ in range(MAX_PAGES_PER_RUN):
        # ListenBrainz reads min_ts=0 as "not given"
        after = progress.newest_ts or 1
        listens = fetch_page(db, user["listenbrainz_username"], user.get("listenbrainz_token"), min_ts=after)
        _take_page(db, user, listens, progress)
        if len(listens) < PAGE_SIZE or (progress.newest_ts or 0) <= after:
            return


def sync_user(db: Any, user: dict[str, Any]) -> dict[str, Any]:
    """Continue the backfill, then pick up new listens, for one row of ``list_listenbrainz_import_users``."""
    user_id = str(user["user_id"])
    state = db.get_listenbrainz_history_state(user_id) or {}
    progress = _Progress(
        newest_ts=state.get("newest_ts"),
        oldest_ts=state.get("oldest_ts"),
        backfill_done=bool(state.get("backfill_done")),
    )
    try:
        if not progress.backfill_done:
            _backfill(db, user, progress)
        _follow(db, user, progress)
    except _AccountChanged:
        # saving would write the old account's cursors back over the state the change just reset
        logger.info("ListenBrainz settings of user %s changed during the import; stopping this run", user_id)
        return {"imported": progress.imported, "duplicates": progress.duplicates, "backfilling": False}
    except ImportListError as exc:
        if _account_unchanged(db, user):
            _save(db, user_id, progress, error=str(exc))
        raise
    except sqlite3.Error as exc:
        if _account_unchanged(db, user):
            _save(db, user_id, progress, error=f"database error ({type(exc).__name__})")
        raise
    finally:
        if progress.imported:
            invalidate_user_discovery(db, user_id)
    return {
        "imported": progress.imported,
        "duplicates": progress.duplicates,
        "backfilling": not progress.backfill_done,
    }


def _clear_streak(user_id: str) -> None:
    with _transient_streak_lock:
        _transient_streak.pop(user_id, None)


def _note_user_error(user_id: str, exc: Exception, totals: dict[str, int]) -> None:
    """Count a user's failed import, giving a busy ListenBrainz a few runs before calling it an error."""
    reason = safe_exc(exc, safe_types=(ImportListError,))
    suffix = ""
    if isinstance(exc, ImportListError) and exc.transient:
        with _transient_streak_lock:
            streak = _transient_streak.get(user_id, 0) + 1
            _transient_streak[user_id] = streak
        if streak < TRANSIENT_FAIL_AFTER:
            logger.info("ListenBrainz was busy for user %s (%s); trying again next run", user_id, reason)
            totals["retrying"] += 1
            return
        suffix = f" (failing for {streak} runs in a row)"
    else:
        _clear_streak(user_id)
    logger.warning("ListenBrainz history import for user %s failed: %s%s", user_id, reason, suffix)
    totals["errors"] += 1


def run_listenbrainz_history(db: Any, config: Any) -> dict[str, int]:
    """Import for every user who has it on. One user's failure does not stop the others."""
    totals = {"users": 0, "imported": 0, "duplicates": 0, "backfilling": 0, "errors": 0, "retrying": 0}
    for user in db.list_listenbrainz_import_users():
        if listenbrainz_auth.cooling_down():
            logger.info("ListenBrainz is cooling down; leaving the history import for a later run")
            break
        totals["users"] += 1
        try:
            result = sync_user(db, user)
        except (ImportListError, sqlite3.Error) as exc:
            _note_user_error(str(user["user_id"]), exc, totals)
            continue
        _clear_streak(str(user["user_id"]))
        totals["imported"] += result["imported"]
        totals["duplicates"] += result["duplicates"]
        totals["backfilling"] += 1 if result["backfilling"] else 0
    return totals


def summarize_run(outcome: dict[str, int]) -> tuple[str, Optional[str]]:
    """The task run message for ``run_listenbrainz_history`` totals, and the failure reason if the run failed."""
    imported = outcome["imported"]
    message = (
        f"users={outcome['users']}, imported={imported}, duplicates={outcome['duplicates']}, "
        f"backfilling={outcome['backfilling']}"
    )
    if outcome.get("retrying"):
        message += f", retrying={outcome['retrying']}"
    errors = outcome["errors"]
    failed = f"{errors} user import(s) failed" if errors and not imported else None
    return message, failed


class ListenBrainzHistoryWorker:
    """Background worker for the periodic ListenBrainz history import."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._is_running = False
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(
        self,
        db: Any,
        config: Any,
        initial_delay: float = 60.0,
        interval_seconds: float = 900.0,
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
                    try:
                        self.run_once(db, config)
                    except Exception as exc:
                        logger.exception("ListenBrainzHistoryWorker: unexpected error: %s", safe_exc(exc))
                    if wait_for_next_cycle(self._stop_event, cycle_interval):
                        break
            with self._lock:
                self._is_running = False

        self._thread = threading.Thread(target=_loop, daemon=True, name="ListenBrainzHistoryWorkerThread")
        self._thread.start()
        return True

    def run_once(self, db: Any, config: Any) -> bool:
        """Run one scheduled import under record_task_run."""
        try:
            with record_task_run(db, "listenbrainz_history", TRIGGER_SCHEDULED) as run:
                run.message, failed = summarize_run(run_listenbrainz_history(db, config))
                if failed:
                    run.failed = failed
            return True
        except (requests.RequestException, sqlite3.Error) as exc:
            logger.error("ListenBrainzHistoryWorker: import failed: %s", safe_exc(exc))
            return False

    def stop(self) -> None:
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread() and thread.is_alive():
            thread.join(timeout=5.0)
        with self._lock:
            self._is_running = False


listenbrainz_history_worker = ListenBrainzHistoryWorker()
