"""Autonomous Wanted Backlog Search & Indexer RSS Sync Workers.

- WantedBacklogWorker: Periodically sweeps unfulfilled requests and missing playlist
  tracks against all enabled indexers with pacing delays to protect API rate limits.
- RSSSyncWorker: Periodically polls indexer recent release feeds (RSS/Torznab) and
  snatches releases that fulfill monitored requests.
"""

from difflib import SequenceMatcher
import dataclasses
from dataclasses import dataclass, field
from enum import Enum
from datetime import datetime, timedelta, timezone
import logging
import sqlite3
import threading
import time
from typing import Any, Callable, Optional
import uuid

import httpx

from trackseerr import delay_gate
from trackseerr.album_titles import is_placeholder_album_title
from trackseerr.exclusions import find_exclusion
from trackseerr.indexer_status import indexer_status
from trackseerr.library_monitoring import request_unreleased_until
from trackseerr.collecting import blocks_automatic_grab, resolve_request_catalog_ids
from trackseerr.acquisition_coordinator import (
    acquisition_coordinator,
    NoClientAvailable,
    candidate_rank,
    search_unavailable_reason,
    _extract_info_hash,
    _to_quality_profile,
)
from trackseerr.clients.acquisition import (
    get_acquisition_driver,
    get_indexer_driver,
)
from trackseerr.item_history import (
    TRIGGER_ISSUE,
    TRIGGER_MANUAL,
    TRIGGER_RSS,
    TRIGGER_UPGRADE,
    TRIGGER_WANTED,
    GrabTrigger,
)
from trackseerr.models import (
    AcquisitionSearchResult,
    ActiveDownload,
    DownloadStatus,
    NotificationEvent,
    RequestStatus,
)
from trackseerr.notifications import notification_dispatcher
from trackseerr.slskd_pinned import check_pinned_users_online, retry_due_pins
from trackseerr.playlist_policy import creator_may_auto_acquire
from trackseerr.decision_engine import prepare_profile
from trackseerr.upgrade_floor import current_upgrade_floor
from trackseerr.quality import evaluate_release, parse_release_title
from trackseerr.redaction import redact_text
from trackseerr.job_tracker import tracked
from trackseerr.task_manager import TRIGGER_SCHEDULED, TRIGGER_STARTUP, record_task_run, wait_for_next_cycle
from trackseerr.library_manager import MODE_NATIVE, ModeChanged, work_guard
from trackseerr.request_catalog import seed_pending_request_catalog
from trackseerr.search_terms import release_leads_with_artist
from trackseerr.seed_rules import apply_seed_rules_at_grab
from trackseerr.storage import Database


def _pending_active_downloads(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Exclude completed downloads that have already been imported or retired from the queue (still seeding)."""
    return [
        row
        for row in rows
        if not row.get("hidden_from_queue")
        and not (row.get("status") == DownloadStatus.COMPLETED.value and row.get("placed_files"))
    ]
from trackseerr.track_matching import find_owned_for_item

logger = logging.getLogger(__name__)


def _gate_search(db: Database, worker_name: str, state: Any) -> Optional[str]:
    """Checks whether search and grab sources are ready.

    Logs ONE INFO "<worker>: <reason> — skipping" the first time the reason appears
    (or when it changes), DEBUG on repeats, and an INFO "<worker>: search sources available again"
    when it clears. Tracks last_reason on state (a worker instance or dict).
    """
    reason = search_unavailable_reason(db)
    if reason is None:
        reason = acquisition_coordinator.soulseek_offline_reason(db)
    last_reason = getattr(state, "last_reason", None) if not isinstance(state, dict) else state.get("last_reason")

    if reason:
        if reason != last_reason:
            logger.info("%s: %s — skipping", worker_name, reason)
        else:
            logger.debug("%s: %s — skipping", worker_name, reason)
    else:
        if last_reason is not None:
            logger.info("%s: search sources available again", worker_name)

    if isinstance(state, dict):
        state["last_reason"] = reason
    else:
        setattr(state, "last_reason", reason)

    return reason


def effective_playlist_modes(db: Database) -> dict[str, str]:
    """Playlist id -> the monitor mode the backlog should honour.

    A playlist whose creator may not auto-request playlist tracks (a non-admin without ``AUTO_REQUEST_PLAYLISTS``) is
    list-only (``none``) here. The stored mode is untouched, so granting the permission again restores it.
    """
    modes: dict[str, str] = {}
    creators: dict[str, bool] = {}
    blocked = 0
    for p in db.list_playlists():
        mode = str(p.get("monitor_mode") or "track")
        if mode != "none" and not creator_may_auto_acquire(db, p, creators):
            mode = "none"
            blocked += 1
        modes[str(p["id"])] = mode
    if blocked:
        logger.info(
            "WantedBacklogWorker: %d playlist(s) are list-only because their creator may not auto-request playlist tracks",
            blocked,
        )
    return modes


def _cached_artist_tags(db: Database, cache: dict[str, list[str]], artist_name: Optional[str]) -> list[str]:
    """Artist tag labels by name, looked up once per artist per ``cache`` (one cache per sweep)."""
    key = (artist_name or "").strip().lower()
    if not key:
        return []
    if key not in cache:
        cache[key] = delay_gate.artist_tags(db, artist_name)
    return cache[key]


def _matches_request(candidate: AcquisitionSearchResult, req: dict[str, Any]) -> bool:
    """Evaluates whether an indexer release matches a requested artist and title/album."""
    cand_raw = (candidate.title or "").lower()
    cand_artist = (candidate.artist or "").lower().strip()
    cand_album = (candidate.album or "").lower().strip()

    req_artist = (req.get("artist") or "").lower().strip()
    req_title = (req.get("title") or "").lower().strip()
    req_album = (req.get("album") or "").lower().strip()

    if not req_artist or not (req_title or req_album):
        return False

    if release_leads_with_artist(candidate.title, req["artist"]) is False:
        return False

    # 1. Direct substring checks against raw candidate release title
    artist_match_raw = req_artist in cand_raw
    title_match_raw = (req_title in cand_raw) or (bool(req_album) and req_album in cand_raw)

    if artist_match_raw and title_match_raw:
        return True

    # 2. Parsed title matching and fuzzy matching via SequenceMatcher
    parsed = parse_release_title(candidate.title)
    p_artist = (parsed.artist or cand_artist).lower().strip()
    p_album = (parsed.album or cand_album).lower().strip()
    p_title = (parsed.title or candidate.title).lower().strip()

    artist_ok = False
    if p_artist and req_artist:
        if req_artist in p_artist or p_artist in req_artist:
            artist_ok = True
        elif SequenceMatcher(None, p_artist, req_artist).ratio() >= 0.8:
            artist_ok = True
    elif artist_match_raw:
        artist_ok = True

    if not artist_ok:
        return False

    title_ok = False
    for cand_text in (p_album, p_title, cand_album):
        if not cand_text:
            continue
        if req_title and (req_title in cand_text or cand_text in req_title):
            title_ok = True
            break
        if req_album and (req_album in cand_text or cand_text in req_album):
            title_ok = True
            break
        if req_title and SequenceMatcher(None, cand_text, req_title).ratio() >= 0.8:
            title_ok = True
            break
        if req_album and SequenceMatcher(None, cand_text, req_album).ratio() >= 0.8:
            title_ok = True
            break

    return artist_ok and (title_ok or title_match_raw)


# A track searched this recently is not searched again by a manual Wanted search.
RECENT_SEARCH_WINDOW = timedelta(minutes=10)
BACKOFF_WINDOW_DAYS = 14
# A fully missing album is searched as one album; after this many album searches in the window, its songs are
# searched one by one again so an album nobody shares as one folder still gets filled.
ALBUM_FIRST_TRIES = 2
# ...or once the first album search is older than this, whatever the attempt count says.
ALBUM_FIRST_MAX_WAIT = timedelta(days=3)
BACKOFF_STEPS: tuple[tuple[int, timedelta], ...] = (
    (24, timedelta(hours=24)),
    (16, timedelta(hours=12)),
    (8, timedelta(hours=6)),
)


@dataclass(frozen=True)
class ReplacementSpec:
    """An admin-driven replacement search for tracks that already have files (issue fix actions and rejecting an item's current release).

    ``require_better`` keeps the "strictly better than the current file" rule (``audio_quality`` issues); otherwise a
    same-quality release is accepted (``corrupted_file`` / ``wrong_release``). ``issue_id`` is recorded on the grab so
    the import can comment on the issue.
    """

    issue_id: Optional[str] = None
    require_better: bool = False


def _missing_ref(artist: Optional[str], title: Optional[str]) -> Optional[str]:
    """Derive stable backoff ref from artist and title because missing_tracks ids change on every playlist re-sync."""
    if not artist or not title:
        return None
    a = artist.strip().lower()
    t = title.strip().lower()
    if not a or not t:
        return None
    return f"missing:{a}|{t}"


def _backoff_key(item: tuple) -> Optional[str]:
    if item[8] is not None:
        return str(item[8])
    if item[9] is not None:
        return str(item[9])
    if item[4] is not None:
        return str(item[4])
    return _missing_ref(item[0], item[1]) if item[5] is not None else None


def _is_native_missing_song(item: tuple) -> bool:
    """A native library missing-song sweep item: no request, no playlist missing row, not an upgrade, has an album."""
    return item[3] == "track" and item[4] is None and item[5] is None and item[7] is None and bool(item[9])


def _album_first_fallback(attempt: Optional[tuple[int, str]], now: datetime) -> bool:
    """True when an album's songs should be searched too: enough album searches, or the first one is too old."""
    if attempt is None:
        return False
    count, first = attempt
    if count >= ALBUM_FIRST_TRIES:
        return True
    try:
        first_dt = datetime.fromisoformat(first.strip().replace("Z", "+00:00"))
    except ValueError as exc:
        logger.debug("Unparseable first album search time %r: %s", first, exc)
        return False
    if first_dt.tzinfo is None:
        first_dt = first_dt.replace(tzinfo=timezone.utc)
    return now - first_dt > ALBUM_FIRST_MAX_WAIT


class _SweepOutcome(Enum):
    """How a sweep item's search ended, so album-first knows whether to hold the album's songs back."""

    HANDLED = "handled"  # grabbed, or parked by the delay profile
    NOT_HANDLED = "not_handled"  # searched, nothing taken (or "getting it myself")
    ERROR = "error"  # the search raised


_SWEEP_ACTIVE_STATUSES = [
    DownloadStatus.QUEUED.value,
    DownloadStatus.DOWNLOADING.value,
    DownloadStatus.IMPORTING.value,
    DownloadStatus.COMPLETED.value,
    DownloadStatus.WARNING.value,
]


def _warned_unplaced(download: dict[str, Any]) -> bool:
    """A WARNING download that placed no files: it must not block the album's songs (nothing was imported)."""
    return download.get("status") == DownloadStatus.WARNING.value and not download.get("placed_files")


def _active_album_ids_any(db: Database) -> Optional[set[str]]:
    """Albums with ANY active download (album-level or a song of it); None when the lookup failed."""
    try:
        rows = _pending_active_downloads(db.list_active_downloads(statuses=_SWEEP_ACTIVE_STATUSES))
    except sqlite3.Error as exc:
        logger.warning("Album-first skipped, could not list active downloads: %s", exc)
        return None
    return {str(d["album_id"]) for d in rows if d.get("album_id")}


def _stamp_album_searched(db: Database, album_id: str) -> None:
    """Mark the album's songs searched; a failure is logged and never undoes the grab."""
    try:
        db.mark_album_tracks_searched(album_id)
    except sqlite3.Error as exc:
        logger.warning("Failed to stamp tracks of album %s as searched: %s", album_id, exc)


def _insert_album_items(
    items: list[tuple], album_items: dict[str, tuple], album_only: set[str]
) -> tuple[list[tuple], set[str]]:
    """Insert each album item before its album's first song; every other item keeps its order."""
    out: list[tuple] = []
    inserted: set[str] = set()
    for item in items:
        if _is_native_missing_song(item):
            album_id = str(item[9])
            if album_id in album_items and album_id not in inserted:
                inserted.add(album_id)
                out.append(album_items[album_id])
        out.append(item)
    if inserted:
        logger.info(
            "Album-first: %d fully missing album(s) searched as one album (%d holding their songs back)",
            len(inserted), len(album_only),
        )
    return out, album_only


def _album_search_handled(res: dict[str, Any]) -> bool:
    """An album search took the album: grabbed, or its release is parked by the delay profile."""
    return bool(res.get("success") or res.get("delayed"))


def _search_trigger(
    replacement: Optional[ReplacementSpec], min_score: Optional[int], actor_user_id: Optional[str] = None
) -> GrabTrigger:
    """Why a Wanted search grabs: an issue's replacement, a below-cutoff upgrade, or plain wanted."""
    if replacement is not None and replacement.issue_id is None:
        return GrabTrigger(TRIGGER_MANUAL, label="Rejected release replacement", actor_user_id=actor_user_id)
    if replacement is not None:
        return GrabTrigger(TRIGGER_ISSUE, ref=replacement.issue_id, label="Issue replacement", actor_user_id=actor_user_id)
    if min_score is not None:
        return GrabTrigger(TRIGGER_UPGRADE, label="Quality upgrade", actor_user_id=actor_user_id)
    return GrabTrigger(TRIGGER_WANTED, label="Wanted search", actor_user_id=actor_user_id)


def _searched_since(value: Any, cutoff: datetime) -> bool:
    """True when ``value`` (SQLite ``YYYY-MM-DD HH:MM:SS`` UTC or ISO-8601) is at or after ``cutoff``."""
    if not value:
        return False
    try:
        parsed = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except ValueError:
        return False
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed >= cutoff


def backoff_wait(count: int) -> Optional[timedelta]:
    """First step whose threshold <= count, else None."""
    for threshold, wait in BACKOFF_STEPS:
        if count >= threshold:
            return wait
    return None


def is_backed_off(
    stats: dict[str, tuple[int, str]],
    key: Optional[str],
    now: datetime,
) -> bool:
    """True if key has reached backoff search counts and last search is within the backoff wait window."""
    if not key or key not in stats:
        return False
    count, last_str = stats[key]
    wait = backoff_wait(count)
    if wait is None:
        return False
    try:
        last = datetime.fromisoformat(str(last_str).strip().replace("Z", "+00:00"))
    except (ValueError, TypeError) as exc:
        logger.debug("Unparseable created_at in search backoff stats for key %s (%r): %s", key, last_str, exc)
        return False
    if last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return (now - last) < wait


@dataclass
class _SweepCollect:
    """Encapsulates cross-phase state during backlog sweep collection."""

    db: Database
    stats: Optional[dict[str, int]] = None
    tag_cache: dict[str, list[str]] = field(default_factory=dict)
    active_req_ids: set[str] = field(default_factory=set)
    active_track_ids: set[str] = field(default_factory=set)
    active_album_ids: set[str] = field(default_factory=set)
    active_artist_titles: set[tuple[str, str]] = field(default_factory=set)
    enable_upgrades: bool = True
    library_mode: str = "native"
    items_to_search: list[
        tuple[
            str,
            str,
            Optional[str],
            str,
            Optional[str],
            Optional[int],
            Optional[str],
            Optional[int],
            Optional[str],
            Optional[str],
        ]
    ] = field(default_factory=list)


def _record_sweep_event(db: Database, stats: dict[str, int], stopped_offline: bool) -> None:
    checked = stats.get("items_checked", 0)
    grabbed = stats.get("items_grabbed", 0)
    skipped = stats.get("items_backed_off", 0)
    excluded = stats.get("items_excluded", 0)
    if stopped_offline:
        msg = f"Backlog sweep stopped: Soulseek is not connected ({checked} items checked, {grabbed} grabbed)"
        sev = "warning"
    else:
        msg = f"Backlog sweep completed: {checked} items checked, {grabbed} grabbed"
        if skipped > 0:
            msg += f", {skipped} skipped (searched often with no luck)"
        if excluded > 0:
            msg += f", {excluded} excluded"
        sev = "info"
    try:
        db.record_event(
            "backlog_sweep",
            msg,
            source="BacklogWorker",
            severity=sev,
        )
    except Exception as ev_err:
        logger.warning("Failed to record backlog_sweep event: %s", ev_err)


class WantedBacklogWorker:
    """Autonomous worker periodically re-searching unfulfilled requests and missing tracks."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._is_running: bool = False
        self.interval_seconds: int = 3600
        self.pace_delay: float = 2.5
        self.last_run_at: Optional[str] = None
        self.items_checked: int = 0
        self.items_grabbed: int = 0
        self.errors: int = 0
        self.last_search_thread: Optional[threading.Thread] = None
        self._search_lock = threading.Lock()
        self.last_reason: Optional[str] = None

    def is_running(self) -> bool:
        with self._lock:
            return self._is_running

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "running": self._is_running,
                "interval_seconds": self.interval_seconds,
                "pace_delay": self.pace_delay,
                "last_run_at": self.last_run_at,
                "items_checked": self.items_checked,
                "items_grabbed": self.items_grabbed,
                "errors": self.errors,
            }

    def start(
        self,
        db: Database,
        interval_seconds: int = 3600,
        pace_delay: float = 2.5,
        interval_fn: Optional[Callable[[], float]] = None,
    ) -> bool:
        """Starts daemon thread executing periodic backlog sweeps. ``interval_fn`` (the task manager's effective
        interval) is re-read every second while sleeping so a schedule edit applies without a restart."""
        with self._lock:
            if self._is_running:
                logger.warning("WantedBacklogWorker is already running")
                return False

            self.interval_seconds = interval_seconds
            self.pace_delay = pace_delay
            self._stop_event.clear()
            self._is_running = True

            def _worker_loop() -> None:
                logger.info(
                    "WantedBacklogWorker loop started (interval: %ds, pace: %.1fs)",
                    self.interval_seconds,
                    self.pace_delay,
                )
                cycle_interval = interval_fn or (lambda: float(self.interval_seconds))
                trigger = TRIGGER_STARTUP
                while not self._stop_event.is_set():
                    try:
                        with record_task_run(db, "wanted_backlog_sweep", trigger) as run:
                            run.apply_result(self.poll_once(db=db))
                    except Exception as e:
                        logger.exception("Unexpected error in WantedBacklogWorker poll cycle: %s", e)
                        with self._lock:
                            self.errors += 1
                    trigger = TRIGGER_SCHEDULED

                    # Responsive sleep; the interval is re-read every second (schedule edits apply at once)
                    if wait_for_next_cycle(self._stop_event, cycle_interval):
                        break
                    self.interval_seconds = int(cycle_interval())

                with self._lock:
                    self._is_running = False
                logger.info("WantedBacklogWorker loop stopped cleanly")

            self._thread = threading.Thread(
                target=_worker_loop, daemon=True, name="WantedBacklogWorkerThread"
            )
            self._thread.start()
            return True

    def stop(self, timeout: float = 5.0) -> None:
        """Signals worker to stop and waits for completion."""
        with self._lock:
            if not self._is_running:
                return
            self._stop_event.set()

        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=timeout)

        with self._lock:
            self._is_running = False

    @tracked("wanted_backlog_sweep", "Monitored Missing & Upgrade Search Sweep")
    def poll_once(self, db: Database) -> dict[str, Any]:
        """Executes a single sweep over unfulfilled requests and missing tracks."""
        with self._lock:
            self.last_run_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

        try:
            with work_guard(db, MODE_NATIVE):
                catalog_seeded = seed_pending_request_catalog(
                    db, limit=50, should_stop=self._stop_event.is_set
                )
                reason = _gate_search(db, "WantedBacklogWorker", self)
                if reason:
                    return {
                        "items_checked": 0,
                        "items_grabbed": 0,
                        "errors": 0,
                        "items_backed_off": 0,
                        "items_excluded": 0,
                        "skipped": reason,
                        "catalog_seeded": catalog_seeded,
                    }
                acquisition_coordinator.clear_soulseek_offline_flag()
                res = self._sweep(db)
                res["catalog_seeded"] = catalog_seeded
                return res
        except ModeChanged:
            logger.debug("WantedBacklogWorker: library manager is Lidarr; skipping native backlog sweep")
            return {
                "items_checked": 0,
                "items_grabbed": 0,
                "errors": 0,
                "items_backed_off": 0,
                "items_excluded": 0,
                "skipped": "library manager is Lidarr",
            }

    def search_batch_running(self) -> bool:
        """True while a manual wanted-search batch thread is still working through its targets."""
        thread = self.last_search_thread
        return thread is not None and thread.is_alive()

    def queue_wanted_search(
        self,
        db: Database,
        targets: list[dict[str, Any]],
        replacement: Optional[ReplacementSpec] = None,
        actor_user_id: Optional[str] = None,
        song_fallback: bool = True,
        ignore_recent: bool = False,
    ) -> dict[str, Any]:
        """Queues indexer searches for Wanted rows; returns ``{"queued": n}`` plus a ``message`` when nothing/less ran.

        Only one manual batch runs at a time: while one is alive a new request queues nothing and says so. Tracks
        searched within ``RECENT_SEARCH_WINDOW`` (``last_searched_at``) are skipped, which also absorbs double clicks;
        a ``replacement`` (deliberate admin action) or ``ignore_recent=True`` (failure re-search) bypasses that guard.
        """
        with self._search_lock:
            if self.search_batch_running():
                return {"queued": 0, "message": "A search batch is already running"}
            cutoff = datetime.now(timezone.utc) - RECENT_SEARCH_WINDOW
            fresh: list[dict[str, Any]] = []
            skipped = 0
            for t in targets:
                if not ignore_recent and replacement is None and _searched_since(t.get("last_searched_at"), cutoff):
                    skipped += 1
                else:
                    fresh.append(t)
            queued = self.search_wanted_tracks(
                db, fresh, replacement=replacement, actor_user_id=actor_user_id, song_fallback=song_fallback
            )
        out: dict[str, Any] = {"queued": queued}
        if skipped and queued:
            out["message"] = f"Skipped {skipped} searched in the last 10 minutes"
        elif skipped:
            out["message"] = "All selected items were searched in the last 10 minutes"
        return out

    def search_wanted_tracks(
        self,
        db: Database,
        targets: list[dict[str, Any]],
        replacement: Optional[ReplacementSpec] = None,
        actor_user_id: Optional[str] = None,
        song_fallback: bool = True,
        inline: bool = False,
    ) -> int:
        """Queues indexer searches for the given Wanted rows and returns how many were queued.

        With ``song_fallback=False`` (a failed download's re-search) a fully missing album that was searched as one
        album but not taken does not fan out to its songs; the sweep's tries/age rule decides that later.

        The searches run on a daemon thread, paced like the periodic sweep; each one goes through
        ``acquisition_coordinator.search_and_grab`` (which takes the native work guard itself). Rows that already
        have a below-cutoff file are searched as upgrades, scored against the current quality. The caller is
        expected to hold the native ``work_guard`` while it decides to queue.

        With a ``replacement`` the tracks are searched even though their files meet the cutoff: same-quality
        releases are accepted unless ``require_better``, the delay profile is bypassed, and the grab is tagged with
        the issue id. The blocklist and quality profile still apply.
        """
        reason = _gate_search(db, "WantedBacklogWorker", self)
        if reason:
            return 0
        acquisition_coordinator.clear_soulseek_offline_flag()
        runnable = [t for t in targets if (t.get("artist") or "").strip() and (t.get("title") or "").strip()]
        if not runnable:
            return 0
        db.mark_tracks_searched([str(t["track_id"]) for t in runnable if t.get("track_id")])

        def _run() -> None:
            tag_cache: dict[str, list[str]] = {}
            album_grabbed, stop = self._wanted_album_first(db, runnable, replacement, actor_user_id, song_fallback)
            if stop:
                return
            for t in runnable:
                if t.get("album_id") and str(t["album_id"]) in album_grabbed and not t.get("current_quality"):
                    continue
                try:
                    min_score: Optional[int] = None
                    qp_id = t.get("quality_profile_id")
                    if t.get("current_quality") and (
                        (replacement.require_better if replacement is not None else t.get("cutoff_met") == 0)
                    ):
                        profile_dict = db.get_quality_profile(qp_id) if qp_id else db.get_default_quality_profile()
                        min_score = 0
                        if profile_dict:
                            min_score = current_upgrade_floor(
                                db,
                                _to_quality_profile(profile_dict),
                                t["current_quality"],
                                track_id=t.get("track_id"),
                                album_id=t.get("album_id"),
                                artist_tags=_cached_artist_tags(db, tag_cache, t.get("artist")),
                            )
                    res = acquisition_coordinator.search_and_grab(
                        artist=str(t["artist"]).strip(),
                        title=str(t["title"]).strip(),
                        album=(str(t["album"]).strip() if t.get("album") else None),
                        item_type="track",
                        db=db,
                        quality_profile_id=qp_id,
                        min_score=min_score,
                        track_id=t.get("track_id"),
                        album_id=t.get("album_id"),
                        bypass_delay=replacement is not None,
                        replacement_issue_id=replacement.issue_id if replacement is not None else None,
                        trigger=_search_trigger(replacement, min_score, actor_user_id),
                    )
                    if res.get("mode_changed"):
                        logger.info("Manual wanted search stopped: library manager switched to Lidarr")
                        return
                except Exception as e:  # one failing search must not abort the rest of the batch
                    logger.error(
                        "Manual wanted search failed for '%s - %s': %s", t.get("artist"), t.get("title"), redact_text(str(e))
                    )
                if acquisition_coordinator.soulseek_outage_blocks_search(db):
                    logger.info("Manual wanted search stopped: Soulseek is not connected")
                    return
                if self.pace_delay > 0:
                    time.sleep(min(float(self.pace_delay), 5.0))

        if inline:
            _run()
            return len(runnable)
        thread = threading.Thread(target=_run, daemon=True, name="WantedManualSearchThread")
        self.last_search_thread = thread
        thread.start()
        return len(runnable)

    def queue_album_replacement(
        self, db: Database, album_id: str, actor_user_id: Optional[str] = None
    ) -> dict[str, Any]:
        """After an admin rejected an album: search for it as one whole release, then song by song if none is taken.

        Nothing is searched while the album has any active download or another manual search batch is running. The
        search runs on a daemon thread; the grab carries the "Rejected release replacement" trigger so same-quality
        files are replaced on import.
        """
        with self._search_lock:
            if self.search_batch_running():
                return {"queued": 0, "message": "A search batch is already running"}
            reason = _gate_search(db, "WantedBacklogWorker", self)
            if reason:
                return {"queued": 0, "message": reason}
            active = _active_album_ids_any(db)
            if active is not None and str(album_id) in active:
                return {"queued": 0, "message": "This album is already downloading."}
            album = db.get_library_album(album_id)
            artist = db.get_library_artist(str(album["artist_id"])) if album and album.get("artist_id") else None
            if not album or not artist or not (artist.get("name") or "").strip() or not (album.get("title") or "").strip():
                return {"queued": 0, "message": "The album or its artist could not be found."}
            acquisition_coordinator.clear_soulseek_offline_flag()
            file_track_ids = {
                str(t["id"]) for t in db.list_library_tracks(album_id=album_id, limit=1000, has_file=True)
            }
            track_ids = [
                str(t["id"])
                for t in db.list_library_tracks(album_id=album_id, limit=1000)
                if t.get("monitored") or str(t["id"]) in file_track_ids
            ]
            info = {
                "artist": str(artist["name"]).strip(),
                "album_title": str(album["title"]).strip(),
                "quality_profile_id": artist.get("quality_profile_id"),
            }
            thread = threading.Thread(
                target=self._run_album_replacement,
                args=(db, str(album_id), info, track_ids, actor_user_id),
                daemon=True,
                name="WantedAlbumReplacementThread",
            )
            self.last_search_thread = thread
            thread.start()
        return {"queued": 1, "message": "Searching for the whole album as one release."}

    def _run_album_replacement(
        self,
        db: Database,
        album_id: str,
        info: dict[str, Any],
        track_ids: list[str],
        actor_user_id: Optional[str],
    ) -> None:
        """Thread body of ``queue_album_replacement``: one album search, else the songs one by one."""
        spec = ReplacementSpec(issue_id=None, require_better=False)
        try:
            res = acquisition_coordinator.search_and_grab(
                artist=info["artist"],
                title=info["album_title"],
                album=info["album_title"],
                item_type="album",
                db=db,
                quality_profile_id=info.get("quality_profile_id"),
                album_id=album_id,
                bypass_delay=True,
                trigger=_search_trigger(spec, None, actor_user_id),
            )
            if res.get("mode_changed"):
                logger.info("Album replacement search stopped: library manager switched to Lidarr")
                return
            if _album_search_handled(res):
                _stamp_album_searched(db, album_id)
                return
        except Exception as e:  # a failing album search must not skip the song-by-song fallback
            logger.error(
                "Album replacement search failed for '%s - %s': %s",
                info["artist"], info["album_title"], redact_text(str(e)),
            )
        if acquisition_coordinator.soulseek_outage_blocks_search(db):
            logger.info("Album replacement search stopped: Soulseek is not connected")
            return
        logger.info("No whole album found for '%s - %s'; searching its songs", info["artist"], info["album_title"])
        self.search_wanted_tracks(
            db,
            db.list_wanted_search_targets(track_ids=track_ids),
            replacement=spec,
            actor_user_id=actor_user_id,
            inline=True,
        )

    def _wanted_album_candidates(
        self, db: Database, runnable: list[dict[str, Any]]
    ) -> dict[str, dict[str, Any]]:
        """Fully missing albums whose every monitored track is selected (and that have no active download).

        Maps album id to the album's own info (artist, title, quality profile). Empty when nothing qualifies or the
        lookups fail.
        """
        selected: dict[str, set[str]] = {}
        for t in runnable:
            if t.get("album_id") and t.get("track_id") and not t.get("current_quality"):
                selected.setdefault(str(t["album_id"]), set()).add(str(t["track_id"]))
        active = _active_album_ids_any(db)
        if not selected or active is None:
            return {}
        try:
            whole = db.fully_missing_album_ids(list(selected))
            owned_by = db.monitored_track_ids_by_album(list(whole))
        except sqlite3.Error as exc:
            logger.warning("Manual wanted album-first search skipped, album lookup failed: %s", exc)
            return {}
        return {
            a: info
            for a, info in whole.items()
            if a not in active and owned_by.get(a) and owned_by[a] <= selected[a] and info.get("artist") and info.get("album_title")
            and not is_placeholder_album_title(info.get("album_title"))
        }

    def _wanted_album_first(
        self,
        db: Database,
        runnable: list[dict[str, Any]],
        replacement: Optional[ReplacementSpec],
        actor_user_id: Optional[str],
        song_fallback: bool = True,
    ) -> tuple[set[str], bool]:
        """Search each fully selected, fully missing album as one album before its songs.

        Returns the album ids whose songs are skipped (taken, or with ``song_fallback=False`` just searched) and whether the batch must stop (the
        library manager switched to Lidarr, or Soulseek is not connected). An album that is not taken falls back
        to song-by-song searching at once, since an admin asked for the search.
        """
        if replacement is not None:
            return set(), False
        grabbed: set[str] = set()
        for album_id, info in sorted(self._wanted_album_candidates(db, runnable).items()):
            try:
                res = acquisition_coordinator.search_and_grab(
                    artist=info["artist"],
                    title=info["album_title"],
                    album=info["album_title"],
                    item_type="album",
                    db=db,
                    quality_profile_id=info.get("quality_profile_id"),
                    album_id=album_id,
                    trigger=_search_trigger(None, None, actor_user_id),
                )
                if res.get("mode_changed"):
                    logger.info("Manual wanted search stopped: library manager switched to Lidarr")
                    return grabbed, True
                if _album_search_handled(res):
                    grabbed.add(album_id)
                    _stamp_album_searched(db, album_id)
                elif not song_fallback:
                    grabbed.add(album_id)
            except Exception as e:  # one failing album search must not abort the batch; its songs are searched next
                logger.error("Manual wanted album search failed for '%s - %s': %s", info["artist"], info["album_title"], redact_text(str(e)))
                if not song_fallback:
                    grabbed.add(album_id)
            if acquisition_coordinator.soulseek_outage_blocks_search(db):
                logger.info("Manual wanted search stopped: Soulseek is not connected")
                return grabbed, True
            if self.pace_delay > 0:
                time.sleep(min(float(self.pace_delay), 5.0))
        return grabbed, False

    def _collect_active_downloads(self, ctx: _SweepCollect) -> None:
        """Query active downloads to populate deduplication sets."""
        try:
            active_dls = ctx.db.list_active_downloads(statuses=_SWEEP_ACTIVE_STATUSES)
        except Exception as e:
            logger.error("WantedBacklogWorker error querying active downloads: %s", e)
            active_dls = []
            if ctx.stats is not None:
                ctx.stats["errors"] += 1

        active_dls = _pending_active_downloads(active_dls)
        ctx.active_req_ids = {d["request_id"] for d in active_dls if d.get("request_id")}
        ctx.active_track_ids = {d["track_id"] for d in active_dls if d.get("track_id")}
        ctx.active_album_ids = {
            str(d["album_id"]) for d in active_dls if d.get("album_id") and not d.get("track_id") and not _warned_unplaced(d)
        }
        ctx.active_artist_titles = {
            ((d.get("artist") or "").strip().lower(), (d.get("title") or "").strip().lower())
            for d in active_dls
        }

    def _collect_unfulfilled_requests(self, ctx: _SweepCollect) -> list[dict[str, Any]]:
        """Query unfulfilled requests and cutoff-unmet requests when upgrades enabled."""
        try:
            requests = ctx.db.list_requests()
        except Exception as e:
            logger.error("WantedBacklogWorker error querying requests: %s", e)
            requests = []
            if ctx.stats is not None:
                ctx.stats["errors"] += 1

        media_settings = ctx.db.get_media_management_settings()
        ctx.enable_upgrades = bool(media_settings.get("enable_quality_upgrades", True))
        ctx.library_mode = media_settings.get("library_mode", "native")

        paused_req_ids = {
            r.get("id") for r in requests if r.get("status_reason") == "duplicate_mismatch"
        }
        unfulfilled_requests = [
            r
            for r in requests
            if r.get("status") in ("processing", "pending")
            and r.get("status_reason") != "duplicate_mismatch"
            and r.get("id") not in ctx.active_req_ids
            and (
                (r.get("artist") or "").strip().lower(),
                (r.get("title") or "").strip().lower(),
            )
            not in ctx.active_artist_titles
        ]

        if ctx.enable_upgrades:
            try:
                cutoff_unmet = ctx.db.get_cutoff_unmet_requests()
                for r in cutoff_unmet:
                    if (
                        r.get("status_reason") != "duplicate_mismatch"
                        and r.get("id") not in paused_req_ids
                        and r.get("id") not in ctx.active_req_ids
                        and (
                            (r.get("artist") or "").strip().lower(),
                            (r.get("title") or "").strip().lower(),
                        )
                        not in ctx.active_artist_titles
                    ):
                        unfulfilled_requests.append(r)
            except Exception as e:
                logger.error("WantedBacklogWorker error querying cutoff unmet requests: %s", e)
                if ctx.stats is not None:
                    ctx.stats["errors"] += 1

        return unfulfilled_requests

    def _collect_unfulfilled_missing(self, ctx: _SweepCollect) -> list[dict[str, Any]]:
        """Query unfulfilled missing playlist tracks respecting playlist monitor modes."""
        try:
            missing_tracks = ctx.db.get_missing_tracks()
        except Exception as e:
            logger.error("WantedBacklogWorker error querying missing tracks: %s", e)
            missing_tracks = []
            if ctx.stats is not None:
                ctx.stats["errors"] += 1

        # A playlist's monitor mode decides whether its missing tracks are searched one by one: "none" never; any
        # other mode only until the list apply has taken the row over (the request, or the monitored album/artist,
        # then drives the search).
        try:
            playlist_modes = effective_playlist_modes(ctx.db)
        except Exception as e:
            logger.error("WantedBacklogWorker error reading playlist monitor modes: %s", e)
            playlist_modes = {}
            if ctx.stats is not None:
                ctx.stats["errors"] += 1

        def _searchable_as_track(t: dict[str, Any]) -> bool:
            mode = playlist_modes.get(str(t.get("playlist_id")), "track")
            if mode == "none":
                return False
            return not t.get("list_applied_at")

        unfulfilled_missing = [
            t
            for t in missing_tracks
            if _searchable_as_track(t)
            and t.get("lidarr_status") != "monitored"
            and (
                (t.get("artist") or "").strip().lower(),
                (t.get("title") or "").strip().lower(),
            )
            not in ctx.active_artist_titles
        ]
        return self._drop_owned_missing(ctx, unfulfilled_missing)

    def _drop_owned_missing(self, ctx: _SweepCollect, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Drop Missing rows whose song is already filed in the library (matched like requests are)."""
        kept: list[dict[str, Any]] = []
        for t in rows:
            try:
                owned = find_owned_for_item(ctx.db, {"artist": t.get("artist")}, t.get("title") or "")
            except sqlite3.Error as exc:
                logger.warning("Owned check failed for Missing track %s: %s", t.get("title"), exc)
                owned = None
            if owned and owned.get("cutoff_met"):
                logger.info(
                    "Missing track %s already owned as %s; skipping", t.get("title"), owned.get("title")
                )
                continue
            kept.append(t)
        return kept

    @staticmethod
    def _owned_cutoff_quality(
        db: Database, owned: dict[str, Any], fallback: Optional[str]
    ) -> Optional[str]:
        """Resolve quality_name from an owned track dict or its cutoff-met library file."""
        quality = owned.get("quality_name")
        if quality:
            return str(quality)
        track_id = owned.get("id")
        if track_id:
            try:
                for f in db.list_library_files_for_track(str(track_id)):
                    if f.get("cutoff_met") and f.get("quality_name"):
                        return str(f["quality_name"])
            except sqlite3.Error as exc:
                logger.warning("Failed to lookup files for owned track %s: %s", track_id, exc)
        return fallback

    def _owned_for_request(self, ctx: _SweepCollect, r: dict[str, Any]) -> Optional[dict[str, Any]]:
        """The owned track for a track request: its linked catalog track's file first, else a title match."""
        try:
            track_id, _album_id = ctx.db.get_request_catalog_link(str(r["id"]))
            files = ctx.db.list_library_files_for_track(track_id) if track_id else []
        except sqlite3.Error as exc:
            logger.warning("Failed to read linked track for request %s: %s", r.get("id"), exc)
            track_id, files = None, []
        if track_id and files:
            best = next((f for f in files if f.get("cutoff_met")), files[0])
            track = ctx.db.get_library_track(track_id) or {}
            return {
                "id": track_id,
                "title": track.get("title"),
                "cutoff_met": bool(best.get("cutoff_met")),
                "quality_name": best.get("quality_name"),
            }
        owned = find_owned_for_item(ctx.db, {"artist": r.get("artist")}, r.get("title") or "")
        if owned and not owned.get("quality_name") and owned.get("id"):
            try:
                owned_files = ctx.db.list_library_files_for_track(str(owned["id"]))
            except sqlite3.Error as exc:
                logger.warning("Failed to lookup files for owned track %s: %s", owned["id"], exc)
                owned_files = []
            owned = {**owned, "quality_name": next((f["quality_name"] for f in owned_files if f.get("quality_name")), None)}
        return owned

    @staticmethod
    def _request_upgrades_allowed(ctx: _SweepCollect, r: dict[str, Any]) -> bool:
        if not ctx.enable_upgrades:
            return False
        qp_id = r.get("quality_profile_id")
        try:
            profile_dict = ctx.db.get_quality_profile(qp_id) if qp_id else ctx.db.get_default_quality_profile()
        except sqlite3.Error as exc:
            logger.warning("Failed to check quality profile for request %s: %s", r.get("id"), exc)
            return True
        if profile_dict is None:
            return True
        return bool(profile_dict.get("upgrade_allowed", True))

    def _skip_owned_track_request(
        self, ctx: _SweepCollect, r: dict[str, Any], is_upgrade: bool
    ) -> bool:
        """Return True and update request state when a track request is already satisfied at cutoff.

        When the owned copy is below cutoff, records its quality on the request. If upgrades are disabled (globally
        or on the profile), marks the request available and skips searching; otherwise mutates ``r`` so the caller
        searches it as an upgrade.
        """
        if r.get("item_type", "track") != "track":
            return False
        owned = self._owned_for_request(ctx, r)
        if owned and not owned.get("cutoff_met"):
            quality = self._owned_cutoff_quality(ctx.db, owned, r.get("current_quality"))
            try:
                ctx.db.update_request_quality(r["id"], current_quality=quality, cutoff_met=0)
            except sqlite3.Error as exc:
                logger.warning("Failed to record owned quality for request %s: %s", r["id"], exc)
                return False
            r["current_quality"] = quality
            r["cutoff_met"] = 0
            if self._request_upgrades_allowed(ctx, r):
                # Owned but below cutoff: available (as get_cutoff_unmet_requests lists it), searched as an upgrade.
                try:
                    if r.get("status") != RequestStatus.AVAILABLE.value:
                        ctx.db.update_request_status(r["id"], RequestStatus.AVAILABLE)
                        r["status"] = RequestStatus.AVAILABLE.value
                except sqlite3.Error as exc:
                    logger.warning("Failed to mark request %s available: %s", r["id"], exc)
            else:
                logger.info(
                    "Request %s already owned (%s) and upgrades are disabled; marking available",
                    r.get("id"),
                    owned.get("title"),
                )
                try:
                    if r.get("status") != RequestStatus.AVAILABLE.value:
                        ctx.db.update_request_status(r["id"], RequestStatus.AVAILABLE)
                except sqlite3.Error as exc:
                    logger.warning("Failed to mark request %s available: %s", r["id"], exc)
                return True
            return False
        if not (owned and owned.get("cutoff_met")):
            return False
        if is_upgrade:
            quality = self._owned_cutoff_quality(ctx.db, owned, r.get("current_quality"))
            logger.info(
                "Request %s already at cutoff via %s",
                r.get("id"),
                owned.get("title"),
            )
            try:
                ctx.db.update_request_quality(r["id"], current_quality=quality, cutoff_met=1)
                if r.get("status") != RequestStatus.AVAILABLE.value:
                    ctx.db.update_request_status(r["id"], RequestStatus.AVAILABLE)
            except sqlite3.Error as exc:
                logger.warning("Failed to mark request %s at cutoff: %s", r["id"], exc)
            return True
        logger.info(
            "Request %s already satisfied by owned %s; marking available",
            r.get("id"),
            owned.get("title"),
        )
        try:
            ctx.db.update_request_status(r["id"], RequestStatus.AVAILABLE)
        except sqlite3.Error as exc:
            logger.warning("Failed to mark request %s available: %s", r["id"], exc)
        return True

    def _append_request_items(
        self, ctx: _SweepCollect, unfulfilled_requests: list[dict[str, Any]]
    ) -> None:
        """Convert unfulfilled requests into search tuples and append to items_to_search."""
        for r in unfulfilled_requests:
            if until := request_unreleased_until(ctx.db, r):
                req_id = r.get("id")
                msg = f"Waiting for release on {until}"
                if req_id and (r.get("status_reason") != "unreleased" or r.get("status_message") != msg):
                    try:
                        ctx.db.set_request_outcome(str(req_id), "unreleased", msg, schedule=False)
                    except sqlite3.Error as exc:
                        logger.warning("Failed to record unreleased outcome for request %s: %s", req_id, exc)
                logger.info("Skipping request %s: not released until %s", req_id, until)
                continue
            is_upgrade = (r.get("status") == "available" or r.get("cutoff_met") == 0)
            if self._skip_owned_track_request(ctx, r, is_upgrade):
                continue
            is_upgrade = is_upgrade or r.get("cutoff_met") == 0
            min_score = None
            qp_id = r.get("quality_profile_id")
            if is_upgrade:
                profile_dict = ctx.db.get_quality_profile(qp_id) if qp_id else ctx.db.get_default_quality_profile()
                if profile_dict:
                    prof = _to_quality_profile(profile_dict)
                    cur_q = r.get("current_quality")
                    if cur_q:
                        min_score = current_upgrade_floor(
                            ctx.db,
                            prof,
                            cur_q,
                            request_id=r.get("id"),
                            artist_tags=_cached_artist_tags(ctx.db, ctx.tag_cache, r.get("artist")),
                        )
                    else:
                        min_score = 0
            req_track_id, req_album_id = resolve_request_catalog_ids(ctx.db, r)
            ctx.items_to_search.append(
                (
                    r.get("artist", "").strip(),
                    r.get("title", "").strip(),
                    r.get("album", "").strip() if r.get("album") else None,
                    r.get("item_type", "track"),
                    r.get("id"),
                    None,
                    qp_id,
                    min_score,
                    req_track_id,
                    req_album_id,
                )
            )

    def _append_missing_items(
        self, ctx: _SweepCollect, unfulfilled_missing: list[dict[str, Any]]
    ) -> None:
        """Convert unfulfilled missing tracks into search tuples and append to items_to_search."""
        for t in unfulfilled_missing:
            ctx.items_to_search.append(
                (
                    t.get("artist", "").strip(),
                    t.get("title", "").strip(),
                    t.get("album", "").strip() if t.get("album") else None,
                    "track",
                    None,
                    int(t["id"]),
                    None,
                    None,
                    None,
                    None,
                )
            )

    def _append_native_missing(self, ctx: _SweepCollect) -> None:
        """Query monitored missing native catalog tracks and append to items_to_search."""
        try:
            missing_catalog = ctx.db.get_monitored_missing_catalog_tracks(limit=100)
            for t in missing_catalog:
                t_id = t["track_id"]
                t_pair = (
                    (t.get("artist_name") or "").strip().lower(),
                    (t.get("track_title") or "").strip().lower(),
                )
                if (
                    t_id in ctx.active_track_ids
                    or t_pair in ctx.active_artist_titles
                    or (t.get("album_id") and str(t["album_id"]) in ctx.active_album_ids)
                ):
                    continue
                artist_id = t.get("artist_id")
                if not artist_id:
                    trk = ctx.db.get_library_track(t_id)
                    artist_id = trk["artist_id"] if trk else None
                owned = find_owned_for_item(
                    ctx.db,
                    {"artist": t.get("artist_name"), "track_id": t_id},
                    t["track_title"],
                    t.get("duration_seconds"),
                    exclude_track_id=t_id,
                    artist_id=artist_id,
                )
                if owned is not None:
                    logger.info(
                        "Skipping wanted track %s - %s: already owned as %s",
                        t.get("artist_name"),
                        t["track_title"],
                        owned.get("title"),
                    )
                    try:
                        ctx.db.set_track_monitored(t_id, False)
                    except sqlite3.Error as exc:
                        logger.warning("Failed to unmonitor duplicate track %s: %s", t_id, exc)
                    continue
                ctx.items_to_search.append(
                    (
                        t.get("artist_name", "").strip(),
                        t.get("track_title", "").strip(),
                        t.get("album_title", "").strip() if t.get("album_title") else None,
                        "track",
                        None,
                        None,
                        t.get("quality_profile_id"),
                        None,
                        t_id,
                        t.get("album_id"),
                    )
                )
        except Exception as e:
            logger.error("WantedBacklogWorker error querying missing catalog tracks: %s", e)
            if ctx.stats is not None:
                ctx.stats["errors"] += 1

    def _append_native_cutoff_unmet(self, ctx: _SweepCollect) -> None:
        """Query cutoff-unmet native catalog tracks and append to items_to_search."""
        try:
            cutoff_unmet_catalog = ctx.db.get_cutoff_unmet_catalog_tracks(limit=100)
            for t in cutoff_unmet_catalog:
                t_id = t["track_id"]
                t_pair = (
                    (t.get("artist_name") or "").strip().lower(),
                    (t.get("track_title") or "").strip().lower(),
                )
                if (
                    t_id in ctx.active_track_ids
                    or t_pair in ctx.active_artist_titles
                    or (t.get("album_id") and str(t["album_id"]) in ctx.active_album_ids)
                ):
                    continue

                qp_id = t.get("quality_profile_id")
                profile_dict = ctx.db.get_quality_profile(qp_id) if qp_id else ctx.db.get_default_quality_profile()
                min_score = 0
                if profile_dict:
                    prof = _to_quality_profile(profile_dict)
                    cur_q = t.get("quality_name")
                    if cur_q:
                        min_score = current_upgrade_floor(
                            ctx.db,
                            prof,
                            cur_q,
                            track_id=t.get("track_id"),
                            album_id=t.get("album_id"),
                            artist_tags=_cached_artist_tags(ctx.db, ctx.tag_cache, t.get("artist_name")),
                        )

                ctx.items_to_search.append(
                    (
                        t.get("artist_name", "").strip(),
                        t.get("track_title", "").strip(),
                        t.get("album_title", "").strip() if t.get("album_title") else None,
                        "track",
                        None,
                        None,
                        qp_id,
                        min_score,
                        t_id,
                        t.get("album_id"),
                    )
                )
        except Exception as e:
            logger.error("WantedBacklogWorker error querying cutoff unmet catalog tracks: %s", e)
            if ctx.stats is not None:
                ctx.stats["errors"] += 1

    def _collect_sweep_items(
        self, db: Database, stats: Optional[dict[str, int]] = None
    ) -> Optional[list[tuple]]:
        """Collect backlog items to search across requests, missing tracks, and native catalog."""
        ctx = _SweepCollect(db=db, stats=stats)
        self._collect_active_downloads(ctx)
        unfulfilled_requests = self._collect_unfulfilled_requests(ctx)
        unfulfilled_missing = self._collect_unfulfilled_missing(ctx)
        self._append_request_items(ctx, unfulfilled_requests)
        self._append_missing_items(ctx, unfulfilled_missing)
        if ctx.library_mode == "native":
            self._append_native_missing(ctx)
            if ctx.enable_upgrades:
                self._append_native_cutoff_unmet(ctx)
        return self._dedupe_sweep_tracks(ctx.items_to_search)

    @staticmethod
    def _dedupe_sweep_tracks(items: list[tuple]) -> list[tuple]:
        """Drop duplicate track items sharing (artist, title) in a single sweep, preserving order."""
        seen_tracks: set[tuple[str, str]] = set()
        deduped: list[tuple] = []
        dropped = 0
        for item in items:
            if item[3] == "track":
                key = ((item[0] or "").strip().lower(), (item[1] or "").strip().lower())
                if key in seen_tracks:
                    dropped += 1
                    continue
                seen_tracks.add(key)
            deduped.append(item)
        if dropped > 0:
            logger.info("WantedBacklogWorker dropped %d duplicate track item(s) in sweep", dropped)
        return deduped

    @staticmethod
    def _clear_collecting_outcome(db: Database, req_id: Any) -> None:
        """Drop a stale "Getting it myself" outcome once the request has been grabbed after all."""
        try:
            req = db.get_request(str(req_id))
            if req and req.get("status_reason") == "collecting":
                db.set_request_outcome(str(req_id), None, None)
        except sqlite3.Error as exc:
            logger.warning("Failed to clear collecting outcome for request %s: %s", req_id, exc)

    def _search_sweep_item(
        self, db: Database, item: tuple, stats: dict[str, int]
    ) -> _SweepOutcome:
        """Search indexers and grab a release for a single backlog item.

        Returns HANDLED when the item was grabbed (or its release is parked by the delay profile), so the caller can
        stop searching the songs of an album that was just taken as one release; ERROR when the search raised.
        """
        (
            artist,
            title,
            album,
            item_type,
            req_id,
            missing_id,
            qp_id,
            min_score,
            track_id,
            album_id,
        ) = item

        stats["items_checked"] += 1
        outcome = _SweepOutcome.NOT_HANDLED
        searched = False
        trigger = _search_trigger(None, min_score)
        if missing_id is not None and req_id is None and track_id is None and album_id is None:
            trigger = dataclasses.replace(trigger, ref=_missing_ref(artist, title))
        try:
            res = acquisition_coordinator.search_and_grab(
                artist=artist,
                title=title,
                album=album,
                item_type=item_type,
                request_id=req_id,
                db=db,
                quality_profile_id=qp_id,
                min_score=min_score,
                track_id=track_id,
                album_id=album_id,
                trigger=trigger,
            )
            if res.get("collecting"):
                # The admin is getting this album themselves: not a search, so no "searched" mark and no pacing.
                stats["items_collecting"] = stats.get("items_collecting", 0) + 1
                logger.info("WantedBacklogWorker skipped '%s - %s': getting it myself", artist, title)
                return _SweepOutcome.NOT_HANDLED
            searched = not (res.get("mode_changed") or res.get("excluded"))
            if track_id and not acquisition_coordinator.soulseek_offline_flagged():
                db.mark_tracks_searched([str(track_id)])
            if _album_search_handled(res):
                outcome = _SweepOutcome.HANDLED
            if res.get("success"):
                stats["items_grabbed"] += 1
                logger.info(
                    "WantedBacklogWorker grabbed release for '%s - %s' (request_id=%s, missing_id=%s, track_id=%s)",
                    artist,
                    title,
                    req_id,
                    missing_id,
                    track_id,
                )
                if req_id:
                    if min_score is None:
                        db.update_request_status(req_id, RequestStatus.PROCESSING)
                    self._clear_collecting_outcome(db, req_id)
                if missing_id:
                    db.update_missing_track_lidarr_status(missing_id, "grabbed")
        except Exception as e:
            logger.error("Error during search_and_grab for '%s - %s': %s", artist, title, e)
            stats["errors"] += 1
            outcome = _SweepOutcome.ERROR
        if searched and item_type == "album" and album_id and not acquisition_coordinator.soulseek_offline_flagged():
            _stamp_album_searched(db, str(album_id))

        # Pacing delay between calls
        if self.pace_delay > 0 and not self._stop_event.is_set():
            slept = 0.0
            while slept < self.pace_delay and not self._stop_event.is_set():
                step = min(0.2, self.pace_delay - slept)
                self._stop_event.wait(step)
                slept += step
        return outcome

    @staticmethod
    def _album_first(
        db: Database, items: list[tuple], active_album_any: Optional[set[str]] = None
    ) -> tuple[list[tuple], set[str]]:
        """Put one album search before the songs of every fully missing monitored album.

        Only native missing-song items qualify (not requests, playlist missing rows or upgrades). Returns the new
        item list and the album ids whose songs wait this pass (album search first; once the album was searched
        ``ALBUM_FIRST_TRIES`` times, or its first album search is older than ``ALBUM_FIRST_MAX_WAIT``, the songs stay
        in the pass as the fallback). Albums with any active download (even of one song) are left alone, and the
        album item uses the album's own artist and quality profile (Various Artists and collab albums).
        """
        by_album: dict[str, tuple] = {}
        for item in items:
            if _is_native_missing_song(item):
                by_album.setdefault(str(item[9]), item)
        if not by_album:
            return items, set()
        try:
            whole = db.fully_missing_album_ids(list(by_album))
        except sqlite3.Error as exc:
            logger.warning("Album-first search skipped, could not check which albums are fully missing: %s", exc)
            return items, set()
        requested_albums = {str(i[9]) for i in items if i[3] == "album" and i[4] is not None and i[9]}
        album_items: dict[str, tuple] = {}
        for album_id, info in whole.items():
            if album_id in (active_album_any or ()) or not info.get("artist") or not info.get("album_title"):
                continue
            if is_placeholder_album_title(info.get("album_title")):
                continue
            album_items[album_id] = (
                info["artist"], info["album_title"], info["album_title"], "album", None, None,
                info.get("quality_profile_id"), None, None, album_id,
            )
        try:
            attempts = db.album_search_attempts(list(album_items), BACKOFF_WINDOW_DAYS)
        except sqlite3.Error as exc:
            logger.warning("Album-first attempt counts unavailable, searching songs too this pass: %s", exc)
            return _insert_album_items(items, album_items, set())
        now = datetime.now(timezone.utc)
        album_only = {a for a in album_items if not _album_first_fallback(attempts.get(a), now)}
        # An open album request already searches the album: hold its songs but add no second album search.
        for a in requested_albums & set(album_items):
            del album_items[a]
        return _insert_album_items(items, album_items, album_only)

    def _album_first_pass(self, db: Database, items: list[tuple]) -> tuple[list[tuple], set[str]]:
        """``_album_first`` guarded by the active-download lookup (no album-first when it cannot be read)."""
        active_album_any = _active_album_ids_any(db)
        if active_album_any is None:
            return items, set()
        return self._album_first(db, items, active_album_any)

    def _skip_sweep_item(
        self,
        db: Database,
        item: tuple,
        search_stats: dict[str, tuple[int, str]],
        now: datetime,
        stats: dict[str, int],
        album_only: Optional[set[str]] = None,
    ) -> bool:
        """True when the item is excluded or backed off (and counts it in ``stats``)."""
        hit = find_exclusion(
            db,
            artist=item[0],
            title=item[1] if item[3] == "track" else None,
            album=item[2] if item[3] == "track" else item[1],
        )
        if hit is not None:
            stats["items_excluded"] += 1
            return True
        if album_only and item[3] == "album" and item[4] is None and item[9] is not None and str(item[9]) in album_only:
            return False
        if is_backed_off(search_stats, _backoff_key(item), now):
            stats["items_backed_off"] += 1
            return True
        return False

    def _sweep(self, db: Database) -> dict[str, int]:
        """Perform a backlog sweep across unfulfilled requests and missing tracks."""
        stats = {
            "items_checked": 0,
            "items_grabbed": 0,
            "errors": 0,
            "items_backed_off": 0,
            "items_excluded": 0,
            "items_collecting": 0,
            "pinned_woken": 0,
            "pinned_due": 0,
            "pinned_tried": 0,
            "pinned_grabbed": 0,
            "pinned_struck": 0,
            "pinned_dropped": 0,
        }
        try:
            db.close_fulfilled_catalog_requests()
            cleared_collecting = db.clear_collected_albums()
            if cleared_collecting > 0:
                logger.info("Cleared 'getting it myself' on %d completed album(s)", cleared_collecting)
        except sqlite3.Error as exc:
            logger.warning("Failed to clear completed 'getting it myself' albums: %s", exc)
        try:
            stats["pinned_woken"] = check_pinned_users_online(db)
            pinned_counts = retry_due_pins(db)
            stats["pinned_due"] = pinned_counts["due"]
            stats["pinned_tried"] = pinned_counts["tried"]
            stats["pinned_grabbed"] = pinned_counts["grabbed"]
            stats["pinned_struck"] = pinned_counts["struck"]
            stats["pinned_dropped"] = pinned_counts["dropped"]
        except (sqlite3.Error, ValueError, RuntimeError, OSError, httpx.HTTPError) as exc:
            logger.warning("Pinned Soulseek retry failed during sweep: %s", exc)
        items = self._collect_sweep_items(db, stats)
        if items is None:
            with self._lock:
                self.items_checked += stats["items_checked"]
                self.items_grabbed += stats["items_grabbed"]
                self.errors += stats["errors"]
            return stats

        try:
            search_stats = db.recent_search_stats(BACKOFF_WINDOW_DAYS)
        except sqlite3.Error as exc:
            logger.warning("Failed to query recent search stats for backoff: %s", exc)
            search_stats = {}

        # Only native missing-song items qualify, so Lidarr mode (which collects none) passes through unchanged.
        items, album_only = self._album_first_pass(db, items)
        albums_grabbed: set[str] = set()
        now = datetime.now(timezone.utc)
        stopped_offline = False
        for item in items:
            if self._stop_event.is_set():
                logger.info("WantedBacklogWorker sweep interrupted by stop event")
                break

            artist, title = item[0], item[1]
            if not artist or not title:
                continue

            if _is_native_missing_song(item) and str(item[9]) in (albums_grabbed | album_only):
                continue
            if self._skip_sweep_item(db, item, search_stats, now, stats, album_only=album_only):
                continue

            outcome = self._search_sweep_item(db, item, stats)
            if item[3] == "album" and item[9]:
                if outcome is _SweepOutcome.HANDLED:
                    albums_grabbed.add(str(item[9]))
                elif outcome is _SweepOutcome.ERROR:
                    album_only.discard(str(item[9]))  # the album search failed: search its songs in this pass
            if acquisition_coordinator.soulseek_outage_blocks_search(db):
                logger.info("WantedBacklogWorker sweep stopped: Soulseek is not connected")
                stopped_offline = True
                break

        with self._lock:
            self.items_checked += stats["items_checked"]
            self.items_grabbed += stats["items_grabbed"]
            self.errors += stats["errors"]

        logger.info(
            "Backlog sweep stats: checked=%d grabbed=%d backed_off=%d excluded=%d errors=%d "
            "pinned_woken=%d pinned_due=%d pinned_tried=%d pinned_grabbed=%d pinned_struck=%d pinned_dropped=%d",
            stats["items_checked"],
            stats["items_grabbed"],
            stats["items_backed_off"],
            stats["items_excluded"],
            stats["errors"],
            stats["pinned_woken"],
            stats["pinned_due"],
            stats["pinned_tried"],
            stats["pinned_grabbed"],
            stats["pinned_struck"],
            stats["pinned_dropped"],
        )
        _record_sweep_event(db, stats, stopped_offline)

        return stats


def _rss_trigger(candidate: Any) -> GrabTrigger:
    """Grab trigger attributed to the indexer an RSS candidate came from."""
    indexer_name = str((candidate.extra or {}).get("indexer_name") or candidate.source or "") or None
    return GrabTrigger(TRIGGER_RSS, ref=indexer_name, label=indexer_name or "RSS")


class RSSSyncWorker:
    """Autonomous worker periodically polling indexer recent release feeds."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._is_running: bool = False
        self.interval_seconds: int = 900
        self.last_run_at: Optional[str] = None
        self.releases_scanned: int = 0
        self.grabs_triggered: int = 0
        self.errors: int = 0
        self.last_reason: Optional[str] = None
        self._collecting_memo: dict[tuple[str, str, str, str], bool] = {}

    def is_running(self) -> bool:
        with self._lock:
            return self._is_running

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "running": self._is_running,
                "interval_seconds": self.interval_seconds,
                "last_run_at": self.last_run_at,
                "releases_scanned": self.releases_scanned,
                "grabs_triggered": self.grabs_triggered,
                "errors": self.errors,
            }

    def start(
        self, db: Database, interval_seconds: int = 900, interval_fn: Optional[Callable[[], float]] = None
    ) -> bool:
        """Starts daemon thread executing periodic RSS polling (``interval_fn``: see WantedBacklogWorker.start)."""
        with self._lock:
            if self._is_running:
                logger.warning("RSSSyncWorker is already running")
                return False

            self.interval_seconds = interval_seconds
            self._stop_event.clear()
            self._is_running = True

            def _worker_loop() -> None:
                logger.info("RSSSyncWorker loop started (interval: %ds)", self.interval_seconds)
                cycle_interval = interval_fn or (lambda: float(self.interval_seconds))
                trigger = TRIGGER_STARTUP
                while not self._stop_event.is_set():
                    try:
                        with record_task_run(db, "indexer_rss_sync", trigger) as run:
                            run.apply_result(self.poll_once(db=db))
                    except Exception as e:
                        logger.exception("Unexpected error in RSSSyncWorker poll cycle: %s", e)
                        with self._lock:
                            self.errors += 1
                    trigger = TRIGGER_SCHEDULED

                    # Responsive sleep; the interval is re-read every second (schedule edits apply at once)
                    if wait_for_next_cycle(self._stop_event, cycle_interval):
                        break
                    self.interval_seconds = int(cycle_interval())

                with self._lock:
                    self._is_running = False
                logger.info("RSSSyncWorker loop stopped cleanly")

            self._thread = threading.Thread(
                target=_worker_loop, daemon=True, name="RSSSyncWorkerThread"
            )
            self._thread.start()
            return True

    def stop(self, timeout: float = 5.0) -> None:
        """Signals worker to stop and waits for completion."""
        with self._lock:
            if not self._is_running:
                return
            self._stop_event.set()

        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=timeout)

        with self._lock:
            self._is_running = False

    @tracked("indexer_rss_sync", "Torznab / Newznab RSS Sync")
    def poll_once(self, db: Database) -> dict[str, Any]:
        """Polls indexer recent feeds and triggers grabs for matching requests."""
        with self._lock:
            self.last_run_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

        try:
            with work_guard(db, MODE_NATIVE):
                reason = _gate_search(db, "RSSSyncWorker", self)
                if reason:
                    return {"releases_scanned": 0, "grabs_triggered": 0, "errors": 0, "skipped": reason}
                return self._sync(db)
        except ModeChanged:
            logger.debug("RSSSyncWorker: library manager is Lidarr; skipping native RSS sync")
            return {"releases_scanned": 0, "grabs_triggered": 0, "errors": 0, "skipped": "library manager is Lidarr"}

    def _collect_wanted_requests(
        self, db: Database, stats: Optional[dict[str, int]] = None
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], set[Any]]:
        """Gather enabled indexers, unfulfilled requests, and active request IDs."""
        # 1. Retrieve enabled indexers
        try:
            indexers = db.list_indexers(enabled_only=True)
        except Exception as e:
            logger.error("RSSSyncWorker error listing enabled indexers: %s", e)
            indexers = []
            if stats is not None:
                stats["errors"] += 1

        # 2. Gather wanted requests without active transfers
        try:
            active_dls = db.list_active_downloads(
                statuses=[
                    DownloadStatus.QUEUED.value,
                    DownloadStatus.DOWNLOADING.value,
                    DownloadStatus.IMPORTING.value,
                    DownloadStatus.COMPLETED.value,
                    DownloadStatus.WARNING.value,
                ]
            )
        except Exception as e:
            logger.error("RSSSyncWorker error querying active downloads: %s", e)
            active_dls = []
            if stats is not None:
                stats["errors"] += 1

        active_dls = _pending_active_downloads(active_dls)
        active_req_ids = {d["request_id"] for d in active_dls if d.get("request_id")}
        try:
            all_requests = db.list_requests()
        except Exception as e:
            logger.error("RSSSyncWorker error querying requests: %s", e)
            all_requests = []
            if stats is not None:
                stats["errors"] += 1

        media_settings = db.get_media_management_settings()
        enable_upgrades = bool(media_settings.get("enable_quality_upgrades", True))

        wanted_requests = [
            r
            for r in all_requests
            if r.get("status") in ("processing", "pending")
            and r.get("id") not in active_req_ids
        ]

        if enable_upgrades:
            try:
                cutoff_unmet = db.get_cutoff_unmet_requests()
                for r in cutoff_unmet:
                    if r.get("id") not in active_req_ids and r not in wanted_requests:
                        wanted_requests.append(r)
            except Exception as e:
                logger.error("RSSSyncWorker error querying cutoff unmet requests: %s", e)
                if stats is not None:
                    stats["errors"] += 1

        return indexers, wanted_requests, active_req_ids

    def _fetch_recent_releases(
        self, idx_cfg: dict[str, Any], stats: Optional[dict[str, int]] = None
    ) -> Optional[list[Any]]:
        """Fetch recent releases from an enabled indexer driver."""
        idx_id = str(idx_cfg.get("id"))
        until = indexer_status.paused_until(idx_id)
        if until is not None:
            logger.debug(
                "Indexer '%s' (%s) is paused until %s UTC; skipping RSS fetch",
                idx_cfg.get("name"),
                idx_id,
                f"{until:%H:%M}",
            )
            return None
        try:
            driver = get_indexer_driver(idx_cfg)
            if hasattr(driver, "fetch_recent"):
                return driver.fetch_recent(limit=100)
            logger.debug("Indexer driver '%s' does not implement fetch_recent", idx_cfg.get("name"))
            return None
        except Exception as e:
            logger.warning("Error fetching recent releases from indexer '%s': %s", idx_cfg.get("name"), e)
            if stats is not None:
                stats["errors"] += 1
            return None

    def _match_wanted_request(
        self,
        candidate: Any,
        wanted_requests: list[dict[str, Any]],
        active_req_ids: Optional[set[Any]] = None,
    ) -> Optional[dict[str, Any]]:
        """Find the first unfulfilled request matching the RSS candidate release."""
        active_ids = active_req_ids or set()
        for req in wanted_requests:
            if req.get("id") in active_ids:
                continue
            if _matches_request(candidate, req):
                return req
        return None

    def _rss_blocked_by_collecting(
        self, db: Database, candidate: Any, matched_req: dict[str, Any], rss_trigger: GrabTrigger
    ) -> bool:
        """True when the matched album is one the admin is getting themselves; memoised per poll."""
        artist = matched_req.get("artist") or candidate.artist
        album = matched_req.get("title") if matched_req.get("item_type") == "album" else matched_req.get("album")
        track_id, album_id = resolve_request_catalog_ids(db, matched_req)
        key = (str(artist or ""), str(album or ""), str(album_id or ""), str(track_id or ""))
        if key not in self._collecting_memo:
            hit = blocks_automatic_grab(
                db, rss_trigger, artist=artist, album=album, album_id=album_id, track_id=track_id
            )
            self._collecting_memo[key] = hit is not None
            if hit is not None:
                logger.info("RSSSyncWorker skipped '%s' for '%s - %s': getting it myself", candidate.title, artist, album)
        return self._collecting_memo[key]

    def _rss_candidate_blocked(
        self, db: Database, candidate: Any, matched_req: dict[str, Any], rss_trigger: GrabTrigger
    ) -> bool:
        """True when collecting, an exclusion, the blocklist, or a prior held event rejects this candidate."""
        if self._rss_blocked_by_collecting(db, candidate, matched_req, rss_trigger):
            return True
        item_type = str(matched_req.get("item_type") or "track")
        req_artist = str(matched_req.get("artist") or candidate.artist or "")
        req_title = str(matched_req.get("title") or "")
        req_album = matched_req.get("album")
        hit = find_exclusion(
            db,
            artist=req_artist,
            title=req_title if item_type == "track" else None,
            album=req_album if item_type == "track" else req_title,
        )
        if hit is not None:
            logger.info("RSSSyncWorker skipped '%s' for request %s: %s", candidate.title, matched_req.get("id"), hit.describe())
            return True
        btih = _extract_info_hash(candidate)
        req_id = str(matched_req["id"])
        try:
            if db.is_blocklisted(release_title=candidate.title, release_guid=candidate.download_id, info_hash=btih):
                logger.info("RSSSyncWorker skipped blocklisted release '%s' for request %s", candidate.title, req_id)
                return True
            if db.release_held_for_request(req_id, candidate.title, btih or candidate.download_id):
                logger.info(
                    "RSSSyncWorker skipped '%s' for request %s: it was already held as unmatched",
                    candidate.title,
                    req_id,
                )
                return True
        except sqlite3.Error as exc:
            logger.warning("RSS blocklist/held lookup failed for request %s: %s", req_id, exc)
        return False

    def _evaluate_rss_candidate(
        self,
        db: Database,
        candidate: Any,
        matched_req: dict[str, Any],
        default_profile: Optional[Any],
    ) -> Optional[tuple[Optional[Any], Optional[Any], list[str], GrabTrigger]]:
        """Evaluate an RSS candidate against quality profile and cutoff upgrade thresholds."""
        rss_trigger = _rss_trigger(candidate)
        if self._rss_candidate_blocked(db, candidate, matched_req, rss_trigger):
            return None
        eval_res = None
        req_profile = default_profile
        req_artist_tags: list[str] = []
        if matched_req.get("quality_profile_id"):
            try:
                p_dict = db.get_quality_profile(matched_req["quality_profile_id"])
                if p_dict:
                    req_profile = _to_quality_profile(p_dict)
            except Exception as e:
                logger.warning("Error fetching quality profile for request %s: %s", matched_req["id"], e)

        if req_profile:
            parsed = parse_release_title(candidate.title)
            req_artist_tags = delay_gate.artist_tags(db, matched_req.get("artist") or candidate.artist)
            eval_res = evaluate_release(
                release=parsed,
                profile=req_profile,
                size_bytes=candidate.size_bytes if candidate.size_bytes > 0 else None,
                artist_tags=req_artist_tags,
            )
            if not eval_res.is_acceptable:
                logger.debug(
                    "RSS candidate '%s' rejected by profile for request %s (%s)",
                    candidate.title,
                    matched_req["id"],
                    eval_res.rejection_reasons,
                )
                return None

            # If this is a cutoff-unmet request, verify candidate.score > current_score
            if matched_req.get("cutoff_met") == 0 or matched_req.get("status") == "available":
                current_quality = matched_req.get("current_quality")
                current_score = 0
                if current_quality:
                    current_score = current_upgrade_floor(
                        db,
                        req_profile,
                        current_quality,
                        request_id=matched_req.get("id"),
                        artist_tags=req_artist_tags,
                    )

                if eval_res.score <= current_score:
                    logger.debug(
                        "RSS candidate '%s' score %d does not exceed current score %d for upgrade request %s",
                        candidate.title,
                        eval_res.score,
                        current_score,
                        matched_req["id"],
                    )
                    return None

        return eval_res, req_profile, req_artist_tags, rss_trigger

    def _delay_gate_rss_candidate(
        self,
        db: Database,
        candidate: Any,
        matched_req: dict[str, Any],
        eval_res: Optional[Any],
        req_profile: Optional[Any],
        req_artist_tags: list[str],
        rss_trigger: GrabTrigger,
    ) -> tuple[bool, Optional[Any]]:
        """Apply delay-gate rules to determine if the candidate can be grabbed immediately."""
        claimed_pending = None
        if eval_res is not None and req_profile is not None:
            track_id, album_id = resolve_request_catalog_ids(db, matched_req)
            floor: Optional[int] = None
            if matched_req.get("current_quality") and (
                matched_req.get("cutoff_met") == 0 or matched_req.get("status") == "available"
            ):
                floor = current_upgrade_floor(
                    db,
                    req_profile,
                    matched_req["current_quality"],
                    request_id=matched_req.get("id"),
                    artist_tags=req_artist_tags,
                )
            delay_profile = delay_gate.resolve_delay_profile(
                db, matched_req.get("artist") or candidate.artist, tags=req_artist_tags
            )
            decision = delay_gate.apply_gate(
                db,
                profile=delay_profile,
                top_tier=delay_gate.highest_allowed_tier(prepare_profile(req_profile)),
                candidate=candidate,
                result=eval_res,
                rank=candidate_rank(candidate, eval_res, delay_profile.get("preferred_protocol")),
                artist=str(matched_req.get("artist") or candidate.artist or ""),
                item_title=str(matched_req.get("title") or ""),
                album=matched_req.get("album"),
                item_type=str(matched_req.get("item_type") or "track"),
                request_id=str(matched_req["id"]),
                album_id=album_id,
                track_id=track_id,
                quality_profile_id=matched_req.get("quality_profile_id"),
                upgrade_floor=floor,
                trigger=rss_trigger,
            )
            if not decision.grab:
                logger.info(
                    "RSS held '%s' for request %s: %s", candidate.title, matched_req["id"], decision.reason
                )
                return False, None
            claimed_pending = decision.claimed

        return True, claimed_pending

    def _grab_rss_candidate(
        self,
        db: Database,
        candidate: Any,
        matched_req: dict[str, Any],
        eval_res: Optional[Any],
        rss_trigger: GrabTrigger,
        claimed_pending: Optional[Any],
        stats: dict[str, int],
        active_req_ids: Optional[set[Any]] = None,
    ) -> None:
        """Locate a client, dispatch download, and record active download and history in database."""
        # Dispatch to the best client for the protocol, failing over to the next on client-side errors
        try:
            client, download_hash = acquisition_coordinator.dispatch_with_failover(
                db, candidate, get_acquisition_driver
            )
            client_driver = get_acquisition_driver(client)
        except NoClientAvailable:
            if claimed_pending:
                db.restore_pending_release(claimed_pending)
            logger.warning(
                "RSS matched '%s' for request %s but no client available for protocol %s",
                candidate.title,
                matched_req["id"],
                candidate.protocol,
            )
            return
        except Exception as e:
            logger.error(
                "Dispatch download failed for '%s': %s",
                candidate.title,
                e,
            )
            stats["errors"] += 1
            if claimed_pending:
                db.restore_pending_release(claimed_pending)
            return

        # Record active download in database
        download_id = f"dl-{uuid.uuid4().hex[:12]}"
        track_id, album_id = resolve_request_catalog_ids(db, matched_req)
        active_dl = ActiveDownload(
            id=download_id,
            request_id=matched_req["id"],
            client_id=str(client["id"]),
            download_hash=download_hash,
            title=candidate.title,
            artist=matched_req.get("artist", candidate.artist),
            item_type=matched_req.get("item_type", "track"),
            status=DownloadStatus.QUEUED.value,
            progress=0.0,
            size_bytes=candidate.size_bytes,
            source_path=None,
            target_path=None,
            track_id=track_id,
            album_id=album_id,
        )
        try:
            db.create_active_download(active_dl)
            apply_seed_rules_at_grab(
                db, client_driver, download_id, download_hash, candidate.title, candidate.protocol,
                candidate.extra,
            )
            try:
                db.record_download_grab(
                    download_id,
                    indexer=str((candidate.extra or {}).get("indexer_name") or candidate.source or "") or None,
                    quality=eval_res.parsed_quality if eval_res else None,
                    protocol=candidate.protocol or None,
                    upgrade=matched_req.get("cutoff_met") == 0 or matched_req.get("status") == "available",
                    trigger=rss_trigger,
                )
            except sqlite3.Error as hist_err:
                logger.warning("Failed to record grab history for %s: %s", download_id, type(hist_err).__name__)
            db.clear_pending_for_item(str(matched_req["id"]), album_id, track_id)
            if album_id and not track_id:  # an album grab makes the album's parked song releases pointless
                db.clear_track_pending_for_album(album_id)
            db.update_request_status(matched_req["id"], RequestStatus.PROCESSING)
            if active_req_ids is not None:
                active_req_ids.add(matched_req["id"])
            stats["grabs_triggered"] += 1
            try:
                notification_dispatcher.dispatch(
                    NotificationEvent.DOWNLOAD_STARTED,
                    data={
                        "artist": active_dl.artist,
                        "title": active_dl.title,
                        "release": candidate.title,
                        "client": client.get("name"),
                        "request_id": matched_req["id"],
                        "user_id": matched_req.get("user_id") or matched_req.get("requested_by"),
                        "download_id": download_id,
                        "size_bytes": candidate.size_bytes,
                    },
                    db=db,
                )
            except Exception as ex:
                logger.warning("Failed to dispatch RSS DOWNLOAD_STARTED notification: %s", ex)

            try:
                db.record_event(
                    "download_started",
                    f"Grabbed '{active_dl.title}' via {client.get('name')}",
                    source="AcquisitionWorker",
                    severity="info",
                    details={
                        "artist": active_dl.artist,
                        "title": active_dl.title,
                        "release": candidate.title,
                        "client": client.get("name"),
                        "request_id": matched_req["id"],
                        "download_id": download_id,
                        "size_bytes": candidate.size_bytes,
                    },
                )
            except Exception as ev_err:
                logger.warning("Failed to record RSS download_started event: %s", ev_err)

            logger.info(
                "RSSSyncWorker grabbed '%s' for request %s via %s (score=%s)",
                candidate.title,
                matched_req["id"],
                client.get("name"),
                eval_res.score if eval_res else "N/A",
            )
        except Exception as e:
            logger.error("Error creating active download for '%s': %s", candidate.title, e)
            stats["errors"] += 1

    def _process_rss_candidate(
        self,
        db: Database,
        idx_cfg: dict[str, Any],
        candidate: Any,
        wanted_requests: list[dict[str, Any]],
        default_profile: Optional[Any],
        stats: dict[str, int],
        active_req_ids: Optional[set[Any]] = None,
    ) -> None:
        """Process a single RSS candidate release against wanted requests."""
        matched_req = self._match_wanted_request(candidate, wanted_requests, active_req_ids)
        if not matched_req:
            return

        eval_data = self._evaluate_rss_candidate(db, candidate, matched_req, default_profile)
        if eval_data is None:
            return
        eval_res, req_profile, req_artist_tags, rss_trigger = eval_data

        can_grab, claimed_pending = self._delay_gate_rss_candidate(
            db, candidate, matched_req, eval_res, req_profile, req_artist_tags, rss_trigger
        )
        if not can_grab:
            return

        self._grab_rss_candidate(
            db,
            candidate,
            matched_req,
            eval_res,
            rss_trigger,
            claimed_pending,
            stats,
            active_req_ids,
        )

    def _sync(self, db: Database) -> dict[str, int]:
        """Poll enabled indexers for recent releases and process candidate matches."""
        self._collecting_memo = {}
        stats = {
            "releases_scanned": 0,
            "grabs_triggered": 0,
            "errors": 0,
        }

        indexers, wanted_requests, active_req_ids = self._collect_wanted_requests(db, stats)

        if not indexers or not wanted_requests:
            with self._lock:
                self.releases_scanned += stats["releases_scanned"]
                self.grabs_triggered += stats["grabs_triggered"]
                self.errors += stats["errors"]
            return stats

        # 3. Retrieve default quality profile
        try:
            profile_dict = db.get_default_quality_profile()
            profile = _to_quality_profile(profile_dict)
        except Exception as e:
            logger.warning("RSSSyncWorker failed to load default quality profile: %s", e)
            profile = None

        # 4. Iterate over indexers and recent releases
        for idx_cfg in indexers:
            if self._stop_event.is_set():
                break

            recent_releases = self._fetch_recent_releases(idx_cfg, stats)
            if recent_releases is None:
                continue

            if str(idx_cfg.get("pack_scan") or "off").lower() != "off":
                try:
                    from trackseerr.pack_scanner import collect_from_releases

                    collect_from_releases(db, idx_cfg, recent_releases)
                except sqlite3.Error as exc:
                    logger.warning(
                        "RSSSyncWorker failed to collect pack releases from %s: %s",
                        idx_cfg.get("name") or idx_cfg.get("id"),
                        exc,
                    )

            for candidate in recent_releases:
                if self._stop_event.is_set():
                    break

                stats["releases_scanned"] += 1
                self._process_rss_candidate(
                    db,
                    idx_cfg,
                    candidate,
                    wanted_requests,
                    profile,
                    stats,
                    active_req_ids,
                )

        with self._lock:
            self.releases_scanned += stats["releases_scanned"]
            self.grabs_triggered += stats["grabs_triggered"]
            self.errors += stats["errors"]

        try:
            db.record_event(
                "rss_synced",
                f"RSS sync completed: {stats['releases_scanned']} releases scanned, {stats['grabs_triggered']} grabbed",
                source="RssSyncWorker",
                severity="info",
            )
        except Exception as ev_err:
            logger.warning("Failed to record rss_synced event: %s", ev_err)

        return stats


# Singletons
backlog_worker = WantedBacklogWorker()
rss_worker = RSSSyncWorker()

__all__ = [
    "WantedBacklogWorker",
    "RSSSyncWorker",
    "backlog_worker",
    "rss_worker",
    "_matches_request",
    "BACKOFF_WINDOW_DAYS",
    "BACKOFF_STEPS",
    "backoff_wait",
    "is_backed_off",
    "_backoff_key",
]
