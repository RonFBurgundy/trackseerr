"""Daily concert refresh: pull shows near saved locations, keep those by library artists."""

from __future__ import annotations

import logging
import re
import sqlite3
import threading
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Optional

from trackseerr.concert_providers import (
    ConcertProviderError,
    ProviderAuthError,
    ProviderRateLimited,
    _edm_state,
    _scrub,
    reset_mb_run_state,
    fetch_edmtrain,
    fetch_musicbrainz_artist_events,
    fetch_showpass,
    fetch_seatgeek,
    fetch_ticketmaster,
)
from trackseerr.concert_store import PROVIDER_PRIORITY, _haversine_km
from trackseerr.mb_metadata_store import MbMetadataStore
from trackseerr.read_only import is_read_only, log_blocked
from trackseerr.redaction import safe_exc
from trackseerr.storage_common import clean_library_name
from trackseerr.task_manager import (
    TRIGGER_MANUAL,
    TRIGGER_SCHEDULED,
    record_task_run,
    register_manual_run,
    unregister_manual_run,
    wait_for_next_cycle,
)

logger = logging.getLogger(__name__)

MERGE_AREA_KM = 25.0
WORKER_INTERVAL_SECONDS = 24 * 3600.0
WORKER_INITIAL_DELAY_SECONDS = 10 * 60.0
NO_LOCATIONS_MESSAGE = "No one has set a location for concerts yet"

_PROVIDER_LABELS = {"ticketmaster": "Ticketmaster", "seatgeek": "SeatGeek", "edmtrain": "Edmtrain", "showpass": "Showpass", "musicbrainz": "MusicBrainz"}
EDMTRAIN_MAX_AGE = timedelta(hours=24)  # Edmtrain terms: no showing their data >24 h after fetching
_TITLE_STOPLIST = frozenset({"various artists", "unknown artist", "the band", "orchestra", "live"})
_MIN_TITLE_NAME_LEN = 5
_TITLE_GENERIC = frozenset({"tour", "live", "presents", "night", "tickets"})
_TITLE_VENUE_SPLIT = re.compile(r"\s+@\s+")
_TITLE_ACT_SPLIT = re.compile(
    r"\s+(?:with support from|presented by|featuring|presents|feat\.|with|ft\.|b2b|w\.|w/|vs\.?|\+|&|/|\||-|\u2013|\u2014|x)\s+"
    r"|\s*[,:•·]\s*",
    re.IGNORECASE,
)

Link = tuple[str, str, str]
ProgressFn = Callable[[int, int, str, int, Optional[int]], None]  # stage, stages, label, current, total
MB_BUSY_LIMIT = 3
MB_BUSY_TOTAL_LIMIT = 10
MB_BUSY_MESSAGE = "MusicBrainz was busy; skipped the rest this run"
STAGE_COUNT = 3
STAGE_LABELS = ("Listing sources", "MusicBrainz artists", "Saving")

_run_lock = threading.Lock()
_status_lock = threading.Lock()
_running = False
_last_run: dict[str, Any] = {}


@dataclass
class RefreshResult:
    areas: int = 0
    fetched: dict[str, int] = field(default_factory=dict)
    stored: int = 0
    pruned: int = 0
    errors: dict[str, str] = field(default_factory=dict)
    skipped: dict[str, str] = field(default_factory=dict)
    message: str = ""

    def summary(self) -> str:
        if self.message:
            return self.message
        area_word = "area" if self.areas == 1 else "areas"
        parts = ", ".join(
            f"{_PROVIDER_LABELS.get(p, p)} {n}" for p, n in self.fetched.items()
        )
        line = f"{self.stored} shows by your artists near {self.areas} {area_word}"
        if parts:
            line += f" ({parts})"
        notes = [f"{_PROVIDER_LABELS.get(p, p)}: {why}" for p, why in self.skipped.items()]
        notes += [f"{_PROVIDER_LABELS.get(p, p)}: {why}" for p, why in self.errors.items()]
        if notes:
            line += "; " + "; ".join(notes)
        return line


@dataclass
class ArtistIndex:
    by_mbid: dict[str, str] = field(default_factory=dict)
    by_name: dict[str, str] = field(default_factory=dict)
    title_names: dict[str, str] = field(default_factory=dict)  # clean name -> display name


def pull_areas(locations: list[dict[str, Any]]) -> list[tuple[float, float, int]]:
    """Merge locations whose centres are within 25 km into one (lat, lng, radius_km) area."""
    areas: list[list[float]] = []
    for loc in locations:
        lat, lng = float(loc["latitude"]), float(loc["longitude"])
        radius = float(loc.get("radius_km") or 0)
        for area in areas:
            dist = _haversine_km(area[0], area[1], lat, lng)
            if dist <= MERGE_AREA_KM:
                area[2] = max(area[2], radius + dist)
                break
        else:
            areas.append([lat, lng, radius])
    return [(a[0], a[1], int(round(a[2]))) for a in areas]


def area_states(locations: list[dict[str, Any]], areas: list[tuple[float, float, int]]) -> list[Optional[str]]:
    """Per area, the state/province name from the first user location label inside it (Edmtrain's state param)."""
    out: list[Optional[str]] = []
    for lat, lng, _radius in areas:
        label = next(
            (
                loc.get("label")
                for loc in locations
                if _haversine_km(lat, lng, float(loc["latitude"]), float(loc["longitude"])) <= MERGE_AREA_KM
            ),
            None,
        )
        out.append(_edm_state(label))
    return out


def build_artist_index(db: Any) -> ArtistIndex:
    index = ArtistIndex()
    with db.reader() as conn:
        rows = conn.execute("SELECT id, name, clean_name, foreign_artist_id FROM library_artists").fetchall()
    name_ids: dict[str, set[str]] = {}
    display: dict[str, str] = {}
    for row in rows:
        artist_id = str(row["id"])
        if row["foreign_artist_id"]:
            index.by_mbid[str(row["foreign_artist_id"])] = artist_id
        clean = row["clean_name"] or clean_library_name(row["name"] or "")
        if clean:
            name_ids.setdefault(clean, set()).add(artist_id)
            display[clean] = str(row["name"])
    for clean, ids in name_ids.items():
        if len(ids) != 1:
            continue
        index.by_name[clean] = next(iter(ids))
        if len(clean) >= _MIN_TITLE_NAME_LEN and clean not in _TITLE_STOPLIST:
            index.title_names[clean] = display[clean]
    return index


def title_acts(name: str) -> list[str]:
    """Split an event title into its bill segments, ignoring the venue after ' @ '."""
    bill = _TITLE_VENUE_SPLIT.split(name, maxsplit=1)[0]
    acts = [seg.strip() for seg in _TITLE_ACT_SPLIT.split(bill)]
    return [a for a in acts if a and a.lower() not in _TITLE_GENERIC]


def match_event(event: dict[str, Any], index: ArtistIndex) -> list[Link]:
    links: dict[str, Link] = {}
    performers = event.get("performers") or []
    for perf in performers:
        name = str(perf.get("name") or "")
        role = perf.get("role") or "headliner"
        artist_id = index.by_mbid.get(str(perf.get("mbid") or ""))
        if artist_id is None:
            artist_id = index.by_name.get(clean_library_name(name))
        if artist_id and artist_id not in links:
            links[artist_id] = (artist_id, name, role)
    if not performers:
        bill = _TITLE_VENUE_SPLIT.split(str(event.get("name") or ""), maxsplit=1)[0].strip()
        for act in [bill, *title_acts(bill)]:
            clean = clean_library_name(act)
            display_name = index.title_names.get(clean)
            if display_name is not None:
                artist_id = index.by_name[clean]
                links.setdefault(artist_id, (artist_id, display_name, "headliner"))
    return list(links.values())


def dedupe(events_with_links: list[tuple[dict[str, Any], list[Link]]]) -> list[tuple[dict[str, Any], list[Link]]]:
    best: dict[tuple[str, str, str], tuple[dict[str, Any], list[Link]]] = {}
    for event, links in events_with_links:
        key = (links[0][0], str(event.get("local_date")), clean_library_name(str(event.get("venue_name") or "")))
        current = best.get(key)
        if current is None or _rank(event) < _rank(current[0]):
            best[key] = (event, links)
    return list(best.values())


def _rank(event: dict[str, Any]) -> tuple[int, int]:
    return (PROVIDER_PRIORITY.get(str(event.get("provider")), 99), 0 if event.get("ticket_url") else 1)


def _within_areas(event: dict[str, Any], areas: list[tuple[float, float, int]]) -> bool:
    lat, lng = event.get("latitude"), event.get("longitude")
    if lat is None or lng is None:
        return False
    return any(_haversine_km(a[0], a[1], float(lat), float(lng)) <= a[2] for a in areas)


def _mb_artist_mbids(db: Any, limit: int) -> list[str]:
    with db.reader() as conn:
        rows = conn.execute(
            "SELECT a.foreign_artist_id AS mbid FROM library_artists a "
            "WHERE a.foreign_artist_id IS NOT NULL AND a.foreign_artist_id != '' "
            "ORDER BY a.monitored DESC, "
            "(SELECT COUNT(*) FROM library_tracks t WHERE t.artist_id = a.id) DESC, a.name COLLATE NOCASE "
            "LIMIT ?",
            (int(limit),),
        ).fetchall()
    return [str(r["mbid"]) for r in rows]


class _Collector:
    """Runs provider calls with per-provider error handling."""

    def __init__(self, result: RefreshResult) -> None:
        self.result = result
        self.dead: set[str] = set()
        self.events: list[dict[str, Any]] = []
        self.mb_busy = 0
        self.mb_busy_total = 0
        self.mb_busy_logged = False

    def call(self, provider: str, fn: Callable[[], list[dict[str, Any]]]) -> list[dict[str, Any]]:
        if provider in self.dead:
            return []
        try:
            got = fn()
        except ProviderAuthError as exc:
            logger.warning("Concert refresh: %s key rejected: %s", provider, safe_exc(exc))
            self.result.errors[provider] = "key rejected"
            self.dead.add(provider)
            return []
        except ConcertProviderError as exc:
            self._log_failure(provider, exc)
            self.result.errors[provider] = _scrub(str(exc)) or type(exc).__name__
            self._note_outcome(provider, busy=isinstance(exc, ProviderRateLimited))
            return []
        self._note_outcome(provider, busy=False)
        self.result.fetched[provider] = self.result.fetched.get(provider, 0) + len(got)
        return got


    def _log_failure(self, provider: str, exc: ConcertProviderError) -> None:
        if provider == "musicbrainz" and isinstance(exc, ProviderRateLimited):
            if not self.mb_busy_logged:  # MusicBrainz is shared and slow to recover: say so once per refresh
                self.mb_busy_logged = True
                logger.info("Concert refresh: MusicBrainz is busy (%s); backing off for this run", safe_exc(exc))
            return
        logger.warning("Concert refresh: %s failed: %s", provider, safe_exc(exc))

    def _note_outcome(self, provider: str, busy: bool) -> None:
        """Circuit breaker: stop calling MusicBrainz after repeated consecutive busy answers."""
        if provider != "musicbrainz":
            return
        self.mb_busy = self.mb_busy + 1 if busy else 0
        if busy:
            self.mb_busy_total += 1
        consecutive = self.mb_busy >= MB_BUSY_LIMIT
        if (consecutive or self.mb_busy_total >= MB_BUSY_TOTAL_LIMIT) and provider not in self.dead:
            logger.debug(
                "Concert refresh: MusicBrainz busy (%d in a row, %d total; %s limit hit); skipping it for this run",
                self.mb_busy,
                self.mb_busy_total,
                "consecutive" if consecutive else "total",
            )
            self.dead.add(provider)
            self.result.errors[provider] = MB_BUSY_MESSAGE


def _default_fetchers() -> dict[str, Callable[..., list[dict[str, Any]]]]:
    return {
        "ticketmaster": fetch_ticketmaster,
        "seatgeek": fetch_seatgeek,
        "edmtrain": fetch_edmtrain,
        "showpass": fetch_showpass,
        "musicbrainz": fetch_musicbrainz_artist_events,
    }


MB_EVENTS_TTL_SECONDS = 7 * 86400.0  # events change slowly
MB_EVENTS_EMPTY_TTL_SECONDS = 86400.0


def _cached_mb_events(
    db: Any, mbid: str, start: date, end: date, fetch: Callable[..., list[dict[str, Any]]]
) -> list[dict[str, Any]]:
    """One MusicBrainz event search per artist per week (a day when it found nothing); failures are not cached."""
    store = MbMetadataStore(db)
    key = f"concert_mb_events:v1:{mbid}"
    hit, cached = store.get(key)
    if hit and isinstance(cached, list):
        return [e for e in cached if start.isoformat() <= str(e.get("local_date") or "") <= end.isoformat()]
    events = fetch(mbid, start, end)
    store.put(key, "concert_mb_events", events, MB_EVENTS_TTL_SECONDS if events else MB_EVENTS_EMPTY_TTL_SECONDS)
    return events


def _pull_all(
    db: Any,
    areas: list[tuple[float, float, int]],
    start: date,
    end: date,
    mb_artist_limit: int,
    fetchers: dict[str, Callable[..., list[dict[str, Any]]]],
    result: RefreshResult,
    progress: Optional[ProgressFn] = None,
    should_stop: Optional[Callable[[], bool]] = None,
    states: Optional[list[Optional[str]]] = None,
) -> list[dict[str, Any]]:
    def report(stage: int, current: int, total: Optional[int]) -> None:
        if progress is not None:
            progress(stage, STAGE_COUNT, STAGE_LABELS[stage - 1], current, total)

    def stopping() -> bool:
        return should_stop is not None and should_stop()

    collector = _Collector(result)
    settings = db.get_media_management_settings()
    api_key = str(settings.get("ticketmaster_api_key") or "").strip()
    sg_id = str(settings.get("seatgeek_client_id") or "").strip()
    if not api_key:
        result.skipped["ticketmaster"] = "no key"
    if not sg_id:
        result.skipped["seatgeek"] = "no key"
    edm_key = str(settings.get("edmtrain_api_key") or "").strip()
    if not edm_key:
        result.skipped["edmtrain"] = "no key"
    report(1, 0, len(areas))
    for area_no, (lat, lng, radius) in enumerate(areas, start=1):
        if stopping():
            return collector.events
        if api_key:
            collector.events += collector.call(
                "ticketmaster",
                lambda: fetchers["ticketmaster"](api_key, lat, lng, radius, start, end),
            )
        if sg_id:
            collector.events += collector.call(
                "seatgeek",
                lambda: fetchers["seatgeek"](sg_id, lat, lng, radius, start, end),
            )
        if edm_key:
            state = states[area_no - 1] if states and area_no <= len(states) else None
            collector.events += collector.call(
                "edmtrain",
                lambda: fetchers["edmtrain"](edm_key, lat, lng, radius, start, end, state),
            )
        collector.events += collector.call(
            "showpass", lambda: fetchers["showpass"](lat, lng, radius, start, end)
        )
        report(1, area_no, len(areas))
    mbids = _mb_artist_mbids(db, mb_artist_limit)
    report(2, 0, len(mbids))
    for n, mbid in enumerate(mbids, start=1):
        if stopping() or "musicbrainz" in collector.dead:
            break
        got = collector.call("musicbrainz", lambda: _cached_mb_events(db, mbid, start, end, fetchers["musicbrainz"]))
        collector.events += [e for e in got if _within_areas(e, areas)]
        report(2, n, len(mbids))
    return collector.events


def run_concert_refresh(
    db: Any,
    config: Any = None,
    *,
    today: Optional[date] = None,
    horizon_days: int = 180,
    mb_artist_limit: int = 200,
    fetchers: Optional[dict[str, Callable[..., list[dict[str, Any]]]]] = None,
    progress: Optional[ProgressFn] = None,
    should_stop: Optional[Callable[[], bool]] = None,
) -> RefreshResult:
    result = RefreshResult()
    reset_mb_run_state()
    locations = db.list_concert_locations()
    if not locations:
        result.message = NO_LOCATIONS_MESSAGE
        return result
    today = today or date.today()
    areas = pull_areas(locations)
    result.areas = len(areas)
    funcs = {**_default_fetchers(), **(fetchers or {})}
    events = _pull_all(
        db, areas, today, today + timedelta(days=horizon_days), mb_artist_limit, funcs, result, progress, should_stop,
        states=area_states(locations, areas),
    )
    if should_stop is not None and should_stop():
        result.message = "Cancelled before saving"
        return result
    if progress is not None:
        progress(3, STAGE_COUNT, STAGE_LABELS[2], 0, None)

    index = build_artist_index(db)
    matched = [(e, links) for e in events if (links := match_event(e, index))]
    final = dedupe(matched)
    db.upsert_concert_events([e for e, _ in final])
    for event, links in final:
        event_id = str(event.get("id") or f"{event['provider']}:{event['provider_event_id']}")
        db.set_concert_event_artists(event_id, links)
    result.stored = len(final)
    result.pruned = db.prune_past_concert_events(today.isoformat())
    keep_ids = {str(e.get("id") or f"{e['provider']}:{e['provider_event_id']}") for e, _ in final}
    for provider in sorted(set(result.fetched) - set(result.errors)):
        result.pruned += db.delete_provider_events_except(provider, keep_ids, today.isoformat())
    stale_cutoff = (datetime.now(timezone.utc) - EDMTRAIN_MAX_AGE).strftime("%Y-%m-%d %H:%M:%S")
    result.pruned += db.prune_stale_provider_events("edmtrain", stale_cutoff)
    logger.info("Concert refresh: %s", result.summary())
    return result


def _record_last_run(result: RefreshResult) -> None:
    with _status_lock:
        _last_run.update(
            finished_at=datetime.now(timezone.utc).isoformat(),
            stored=result.stored,
            errors=len(result.errors),
            summary=result.summary(),
        )


def get_status() -> dict[str, Any]:
    with _status_lock:
        return {"running": _running or _run_lock.locked(), "last_run": dict(_last_run) or None}


def _run_progress(run: Any) -> ProgressFn:
    def report(stage: int, count: int, label: str, current: int, total: Optional[int]) -> None:
        if current == 0:
            run.set_stage(stage, count, label)
        if total is not None or current:
            run.set_progress(current, total if total is not None else run.progress_total)

    return report


def _run_locked(db: Any, config: Any, run: Any = None) -> RefreshResult:
    if is_read_only():
        log_blocked("concert refresh")
        if run is not None:
            run.discard = True
        return RefreshResult(message="Skipped: read-only mode")
    if not _run_lock.acquire(blocking=False):
        if run is not None:
            run.discard = True  # a no-op, not a success: keep it out of the history and "last checked"
        return RefreshResult(message="A concert refresh is already running")
    try:
        try:
            result = run_concert_refresh(
                db,
                config,
                progress=_run_progress(run) if run is not None else None,
                should_stop=run.should_stop if run is not None else None,
            )
        except sqlite3.Error as exc:
            logger.error("Concert refresh database error: %s", safe_exc(exc))
            result = RefreshResult(message=f"Database error: {safe_exc(exc)}")
        _record_last_run(result)
        return result
    finally:
        _run_lock.release()


def _run_recorded(db: Any, trigger: str, config: Any = None) -> RefreshResult:
    with record_task_run(db, "concert_refresh", trigger) as run:
        register_manual_run("concert_refresh", run)
        try:
            result = _run_locked(db, config, run)
            run.message = result.summary()
            if run.should_stop() and not run.discard:
                run.cancelled = True
        finally:
            unregister_manual_run("concert_refresh", run)
        return result


def start_concert_refresh_async(db: Any, config: Any = None) -> bool:
    """Run one refresh in a background thread. Returns False when one is already running."""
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
            logger.exception("Concert refresh failed")
        finally:
            with _status_lock:
                _running = False

    threading.Thread(target=_go, daemon=True, name="ManualConcertRefreshTask").start()
    return True


class ConcertRefreshWorker:
    """Daemon thread: one refresh 10 minutes after start, then on the configured interval."""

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

        self._thread = threading.Thread(target=_loop, daemon=True, name="ConcertRefreshWorkerThread")
        self._thread.start()
        return True

    def run_once(self, db: Any, config: Any = None) -> bool:
        try:
            _run_recorded(db, TRIGGER_SCHEDULED, config=config)
            return True
        except Exception:
            logger.exception("ConcertRefreshWorker: concert refresh failed")
            return False

    def stop(self) -> None:
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread() and thread.is_alive():
            thread.join(timeout=5.0)
        with self._lock:
            self._is_running = False


concert_refresh_worker = ConcertRefreshWorker()
