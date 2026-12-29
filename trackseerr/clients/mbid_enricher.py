"""MusicBrainz (MBID) and BrainzMash metadata enrichment client with in-memory TTL caching."""

import collections
import contextlib
import contextvars
import datetime
from email.utils import parsedate_to_datetime
import logging
import os
import re
import threading
import time
from typing import TYPE_CHECKING, Any, Optional
import urllib.parse

import requests

from trackseerr import __version__
from trackseerr.storage_common import clean_library_name
from trackseerr.system_paths import is_system_folder_name
from trackseerr.text_fold import fold_text

VARIOUS_ARTISTS_MBID = "89ad4ac3-39f7-470e-963a-56509c546377"

if TYPE_CHECKING:
    from trackseerr.mb_metadata_store import MbMetadataStore

logger = logging.getLogger(__name__)

_MUSICBRAINZ_URL = "https://musicbrainz.org"
_STORE_BROWSE_PAGE_SIZE = 100
_STORE_BROWSE_MAX_PAGES = 3

# The BrainzMash mirror allowlist matches Trackseerr/<version> case-sensitively.
MB_USER_AGENT = f"Trackseerr/{__version__} (+https://github.com/RonFBurgundy/trackseerr)"

DEFAULT_HEADERS: dict[str, str] = {
    "User-Agent": MB_USER_AGENT,
    "Accept": "application/json",
}


def strip_ws2_suffix(url: str) -> str:
    """Strip whitespace, trailing slashes, and trailing /ws/2 from MusicBrainz URL."""
    val = str(url or "").strip().rstrip("/")
    if val.lower().endswith("/ws/2"):
        val = val[:-5].rstrip("/")
    return val


def probe_mirror(base_url: str, timeout: float = 5.0) -> tuple[bool, str | None]:
    """Test connectivity to a MusicBrainz mirror or API.

    Returns (True, None) on 200 with JSON containing an 'artists' key;
    (False, "<plain message>") otherwise. Never raises.
    """
    clean_base = strip_ws2_suffix(base_url)
    target_url = f"{clean_base}/ws/2/artist"
    try:
        resp = requests.get(
            target_url,
            params={"query": "artist:Radiohead", "limit": 1, "fmt": "json"},
            headers=DEFAULT_HEADERS,
            timeout=timeout,
        )
        if resp.status_code != 200:
            return (False, f"Mirror answered HTTP {resp.status_code}")
        data = resp.json()
        if not isinstance(data, dict) or "artists" not in data:
            return (False, "That address did not answer like a MusicBrainz server")
        return (True, None)
    except (requests.RequestException, ValueError) as exc:
        logger.warning("MusicBrainz probe failed for %s: %s", target_url, exc)
        return (False, f"Could not reach the mirror: {exc}")


def _sanitize_lucene_query(text: str) -> str:
    """Removes or escapes characters that disrupt Lucene query parsing."""
    if not text:
        return ""
    # Strip double quotes, backslashes, and control characters
    return re.sub(r'["\\/]', " ", text).strip()


def _credit_artist_ids(credit: Any) -> list[str]:
    """Artist MBIDs of a MusicBrainz ``artist-credit`` list (empty when absent or malformed)."""
    ids: list[str] = []
    for entry in credit if isinstance(credit, list) else []:
        artist = entry.get("artist") if isinstance(entry, dict) else None
        if isinstance(artist, dict) and artist.get("id"):
            ids.append(str(artist["id"]).strip())
    return ids


_RANKED_LIST_SERIES_RE = re.compile(
    r"\b(?:best|greatest|top|charts?|nominees?|winners?|awards?|essential|must\s+hear|decade-end|record\s+guide|all\s+time)\b"
    r"|\b\d{2,4}\s+(?:best|greatest|albums|records|collection)\b"
    r"|\bthe\s+\d{2,4}\b",
    re.IGNORECASE,
)


def _is_ranked_list_series(name: str) -> bool:
    """Returns True when a MusicBrainz series name looks like a ranked list or award."""
    return bool(_RANKED_LIST_SERIES_RE.search(name))


def _parse_rg_series(data: Any) -> list[str]:
    """Extracts unique non-empty series names from a release-group series-rels response."""
    if not isinstance(data, dict):
        return []
    seen: set[str] = set()
    series: list[str] = []
    for rel in data.get("relations") or []:
        if not isinstance(rel, dict) or rel.get("target-type") != "series":
            continue
        target = rel.get("series")
        if not isinstance(target, dict):
            continue
        rel_type = target.get("type")
        if rel_type and rel_type != "Release group series":
            continue
        name = str(target.get("name") or "").strip()
        if not name or _is_ranked_list_series(name) or name in seen:
            continue
        seen.add(name)
        series.append(name)
    return series


def _parse_rg_labels(data: Any) -> list[str]:
    """Collects label names across releases ordered by frequency descending then name."""
    if not isinstance(data, dict):
        return []
    counts: collections.Counter[str] = collections.Counter()
    for release in data.get("releases") or []:
        if not isinstance(release, dict):
            continue
        for info in release.get("label-info") or []:
            if not isinstance(info, dict):
                continue
            label = info.get("label")
            if not isinstance(label, dict):
                continue
            name = str(label.get("name") or "").strip()
            if not name:
                continue
            cf = name.casefold()
            if cf == "not on label" or "no label" in cf:
                continue
            counts[name] += 1
    return [name for name, _ in sorted(counts.items(), key=lambda item: (-item[1], item[0]))]


def _credit_text(credit: Any) -> tuple[str, list[str]]:
    """Joined credit text ('A feat. B') and the credited artist names of an ``artist-credit`` list."""
    text = ""
    names: list[str] = []
    for entry in credit if isinstance(credit, list) else []:
        if not isinstance(entry, dict):
            continue
        artist = entry.get("artist") if isinstance(entry.get("artist"), dict) else {}
        name = str(entry.get("name") or artist.get("name") or "").strip()
        if name:
            names.append(name)
        text += name + str(entry.get("joinphrase") or "")
    return text.strip(), names


def _search_release_groups(releases: Any, recording_credit_ids: list[str]) -> list[dict[str, Any]]:
    """Unique release groups of a recording-search hit; ``is_various`` comes from each release's own credit."""
    groups: dict[str, dict[str, Any]] = {}
    for release in releases if isinstance(releases, list) else []:
        rg = release.get("release-group") if isinstance(release, dict) else None
        if not isinstance(rg, dict) or not rg.get("id"):
            continue
        rg_id = str(rg["id"]).strip()
        if rg_id in groups:
            continue
        release_ids = _credit_artist_ids(release.get("artist-credit")) or recording_credit_ids
        groups[rg_id] = {
            "id": rg_id,
            "title": rg.get("title"),
            "primary_type": rg.get("primary-type"),
            "secondary_types": list(rg.get("secondary-types") or []),
            "is_various": VARIOUS_ARTISTS_MBID in release_ids,
        }
    return list(groups.values())


def _parse_search_recording(rec: dict[str, Any]) -> Optional[dict[str, Any]]:
    """One ``/ws/2/recording`` search hit in the shape ``search_recordings`` returns (None when it has no id)."""
    rec_id = str(rec.get("id") or "").strip()
    if not rec_id:
        return None
    credit = rec.get("artist-credit")
    credit_text, names = _credit_text(credit)
    artist_ids = _credit_artist_ids(credit)
    length = rec.get("length")
    try:
        score = int(rec.get("score") or 0)
    except (TypeError, ValueError):
        score = 0
    return {
        "id": rec_id,
        "title": str(rec.get("title") or ""),
        "score": score,
        "length_ms": int(length) if isinstance(length, (int, float)) else None,
        "artist_credit": credit_text,
        "artist_names": names,
        "artist_ids": artist_ids,
        "release_groups": _search_release_groups(rec.get("releases"), artist_ids),
    }


_FUZZY_MIN_TERM = 4
SEARCH_CACHE_TTL = 86400.0


def fuzzy_field_query(field: Optional[str], text: str) -> str:
    """Lucene clause matching ``text`` on ``field`` (any field when None): the exact phrase OR every term (terms of 4+
    letters fuzzy with ``~``).

    Empty string when nothing searchable is left. Only letters and digits survive in the fuzzy terms, so user input
    can never inject Lucene syntax."""
    phrase = _sanitize_lucene_query(text)
    terms = [t for t in re.findall(r"[^\W_]+", phrase) if t]
    if not terms:
        return ""
    fuzzy = " AND ".join(f"{t}~" if len(t) >= _FUZZY_MIN_TERM else t for t in terms)
    if field is None:
        return f'("{phrase}"^3 OR ({fuzzy}))'
    return f'({field}:"{phrase}"^3 OR {field}:({fuzzy}))'


def _parse_search_artist(item: dict[str, Any]) -> Optional[dict[str, Any]]:
    """One ``/ws/2/artist`` search hit (None without an id or a name)."""
    mbid = str(item.get("id") or "").strip()
    name = str(item.get("name") or "").strip()
    if not mbid or not name:
        return None
    try:
        score = int(item.get("score") or 0)
    except (TypeError, ValueError):
        score = 0
    return {
        "id": mbid,
        "name": name,
        "score": score,
        "type": item.get("type"),
        "disambiguation": str(item.get("disambiguation") or ""),
    }


def _parse_search_release_group(item: dict[str, Any]) -> Optional[dict[str, Any]]:
    """One ``/ws/2/release-group`` search hit in the shape ``search_release_groups`` returns (None without an id)."""
    rg_id = str(item.get("id") or "").strip()
    if not rg_id:
        return None
    credit = item.get("artist-credit")
    credit_text, _names = _credit_text(credit)
    artist_ids = _credit_artist_ids(credit)
    try:
        score = int(item.get("score") or 0)
    except (TypeError, ValueError):
        score = 0
    return {
        "id": rg_id,
        "title": str(item.get("title") or ""),
        "score": score,
        "primary_type": item.get("primary-type"),
        "secondary_types": list(item.get("secondary-types") or []),
        "first_release_date": item.get("first-release-date") or None,
        "artist_credit": credit_text,
        "artist_ids": artist_ids,
        "is_various": VARIOUS_ARTISTS_MBID in artist_ids,
    }


def _strip_article(text: str) -> str:
    """Drops one leading "the " or trailing ", the" ('Beatles, The'); never leaves an empty name ('The The' -> 'the')."""
    stripped = text.strip()
    for pattern in (r",\s*the$", r"^the\s+"):
        candidate = re.sub(pattern, "", stripped, count=1).strip()
        if candidate:
            stripped = candidate
    return stripped


def artist_name_key(name: str) -> str:
    """Comparison key for artist names: case, diacritics, dash style, '&'/'and' and spacing all fold away.

    'Jay Z', 'JAY-Z' and 'JA\u0178-Z' all give 'jayz'; 'Guns N\u2019 Roses' never equals 'guns'.
    """
    text = fold_text(str(name or "")).lower()
    text = re.sub("[\u2010\u2011\u2013\u2014\u2212]", "-", text)
    text = text.replace("&", " and ").replace("+", " and ").replace("\u2019", "'")
    text = _strip_article(text)
    return clean_library_name(text).replace(" ", "").replace("-", "")


def _artist_hit_matches(hit: dict[str, Any], wanted_key: str) -> bool:
    """True when the hit's name, sort name or an alias folds to ``wanted_key``."""
    candidates: list[str] = [str(hit.get("name") or ""), str(hit.get("sort-name") or "")]
    for alias in hit.get("aliases") or []:
        if isinstance(alias, dict):
            candidates.extend((str(alias.get("name") or ""), str(alias.get("sort-name") or "")))
    for cand in list(candidates):
        if cand.count(",") == 1:
            last, first = (part.strip() for part in cand.split(","))
            candidates.append(f"{first} {last}")
    return any(c and artist_name_key(c) == wanted_key for c in candidates)


def _first_matching_artist_id(artists: list[Any], wanted_key: str) -> Optional[str]:
    """ID of the first search hit whose name matches ``wanted_key`` exactly (after folding), else None."""
    for hit in artists:
        if isinstance(hit, dict) and _artist_hit_matches(hit, wanted_key):
            return hit.get("id")
    return None


def _matching_artist_count(artists: list[Any], wanted_key: str) -> int:
    """How many search hits match ``wanted_key`` exactly (after folding)."""
    return sum(1 for hit in artists if isinstance(hit, dict) and _artist_hit_matches(hit, wanted_key))


def _year_of(value: Any) -> Optional[int]:
    """Parse leading 4-digit year from MusicBrainz date string (YYYY, YYYY-MM, YYYY-MM-DD)."""
    if value is None:
        return None
    s = str(value).strip()
    m = re.match(r"^(\d{4})(?:\D|$)", s)
    if not m:
        return None
    try:
        return int(m.group(1))
    except (ValueError, TypeError):
        return None


class _CircuitBreaker:
    """Thread-safe circuit breaker tracking consecutive failures per host."""

    def __init__(
        self,
        host: str,
        failure_threshold: int = 5,
        cooldown_seconds: float = 300.0,
    ) -> None:
        self.host = host
        self.failure_threshold = failure_threshold
        self.cooldown_seconds = cooldown_seconds
        self._state: str = "closed"  # "closed", "open", "half_open"
        self._consecutive_failures: int = 0
        self._last_failure_time: float = 0.0
        self._half_open_in_flight: bool = False
        self._lock = threading.Lock()

    @property
    def state(self) -> str:
        with self._lock:
            self._check_cooldown_locked()
            return self._state

    def _check_cooldown_locked(self) -> None:
        if self._state == "open":
            now = time.monotonic()
            if now - self._last_failure_time >= self.cooldown_seconds:
                self._state = "half_open"
                self._half_open_in_flight = False

    def can_attempt(self) -> bool:
        """Returns True if a request can be attempted under breaker policy."""
        with self._lock:
            self._check_cooldown_locked()
            if self._state == "closed":
                return True
            if self._state == "half_open":
                if not self._half_open_in_flight:
                    self._half_open_in_flight = True
                    return True
                return False
            return False

    def record_result(self, is_failure: bool) -> None:
        """Records outcome of an attempted call."""
        with self._lock:
            now = time.monotonic()
            if is_failure:
                self._consecutive_failures += 1
                self._last_failure_time = now
                if self._state == "half_open" or self._consecutive_failures >= self.failure_threshold:
                    if self._state != "open":
                        logger.warning(
                            "Circuit breaker opened for host %s after %d consecutive failures (cooldown=%ss)",
                            self.host,
                            self._consecutive_failures,
                            self.cooldown_seconds,
                        )
                    self._state = "open"
                    self._half_open_in_flight = False
            else:
                was_not_closed = (self._state != "closed")
                self._consecutive_failures = 0
                self._state = "closed"
                self._half_open_in_flight = False
                if was_not_closed:
                    logger.info("Circuit breaker closed for host %s after successful response", self.host)


def _extract_host(url: str) -> str:
    """Extracts host / netloc from URL string."""
    parsed = urllib.parse.urlparse(url)
    return parsed.netloc or url


def _is_breaker_failure(resp: Optional[requests.Response]) -> bool:
    """Returns True if response constitutes a circuit breaker failure."""
    if resp is None:
        return True
    return resp.status_code in (429, 500, 502, 503, 504)


def _get_mirror_rps() -> float:
    raw = os.getenv("MUSICBRAINZ_MIRROR_RPS")
    if raw is None or not raw.strip():
        return 10.0
    try:
        val = float(raw)
    except ValueError as exc:
        logger.warning(
            "Invalid MUSICBRAINZ_MIRROR_RPS '%s', falling back to default 10.0: %s",
            raw,
            exc,
        )
        return 10.0
    return max(0.5, min(20.0, val))


def _get_mirror_concurrency() -> int:
    raw = os.getenv("MUSICBRAINZ_MIRROR_CONCURRENCY")
    if raw is None or not raw.strip():
        return 4
    try:
        val = int(raw)
    except ValueError as exc:
        logger.warning(
            "Invalid MUSICBRAINZ_MIRROR_CONCURRENCY '%s', falling back to default 4: %s",
            raw,
            exc,
        )
        return 4
    return max(1, min(8, val))


_INTERACTIVE: contextvars.ContextVar[bool] = contextvars.ContextVar("mb_interactive", default=False)


@contextlib.contextmanager
def interactive_mb():
    """Marks MusicBrainz calls made inside the block as user-facing so they jump ahead of background work."""
    token = _INTERACTIVE.set(True)
    try:
        yield
    finally:
        _INTERACTIVE.reset(token)


class _HostGovernor:
    """Thread-safe pacing, concurrency capping, pause tracking, and hourly metrics for a single host."""

    def __init__(
        self,
        host: str,
        rps: Optional[float] = None,
        max_concurrency: Optional[int] = None,
    ) -> None:
        self.host = host
        if host == "musicbrainz.org":
            self.rate_limit_rps = 1.0 if rps is None else float(rps)
            self.max_concurrency = 1 if max_concurrency is None else int(max_concurrency)
        else:
            self.rate_limit_rps = _get_mirror_rps() if rps is None else float(rps)
            self.max_concurrency = _get_mirror_concurrency() if max_concurrency is None else int(max_concurrency)

        self.min_interval = 1.0 / self.rate_limit_rps if self.rate_limit_rps > 0 else 0.0
        self.semaphore = threading.BoundedSemaphore(self.max_concurrency)
        self._last_request_time: float = -1000.0
        self._pause_until: float = 0.0
        self._request_timestamps: collections.deque[float] = collections.deque(maxlen=100_000)
        self._lock = threading.Lock()
        self._interactive_waiting = 0

    def begin_wait(self, interactive: bool) -> None:
        """Registers an interactive caller as waiting so background callers step aside."""
        if interactive:
            with self._lock:
                self._interactive_waiting += 1

    def end_wait(self, interactive: bool) -> None:
        """Unregisters an interactive caller once it holds its permit (or gave up)."""
        if interactive:
            with self._lock:
                self._interactive_waiting = max(0, self._interactive_waiting - 1)

    def _interactive_pending(self) -> bool:
        with self._lock:
            return self._interactive_waiting > 0

    def _yield_to_interactive(self) -> None:
        while self._interactive_pending():
            time.sleep(0.01)

    def acquire_permit(self, interactive: bool) -> None:
        """Takes a concurrency permit; background callers never take one while an interactive caller waits."""
        if interactive:
            self.semaphore.acquire()
            return
        while True:
            self._yield_to_interactive()
            if self.semaphore.acquire(timeout=0.02):
                if self._interactive_pending():
                    self.semaphore.release()
                    continue
                return

    def acquire_slot(self, interactive: Optional[bool] = None) -> None:
        """Blocks until the next pacing slot is available according to rate_limit_rps.

        Background callers wait first while any interactive caller is waiting; the pacing
        interval itself is still shared, so the host rate is never exceeded.
        """
        if self.min_interval <= 0:
            return
        if interactive is None:
            interactive = _INTERACTIVE.get()
        if not interactive:
            self._yield_to_interactive()
        with self._lock:
            now = time.monotonic()
            scheduled_time = max(now, self._last_request_time + self.min_interval)
            self._last_request_time = scheduled_time
            wait_time = scheduled_time - now
        if wait_time > 0:
            time.sleep(wait_time)

    def pause_for(self, seconds: float) -> None:
        """Pauses requests to this host for the specified duration and logs a warning."""
        duration = max(0.0, float(seconds))
        with self._lock:
            now = time.monotonic()
            self._pause_until = max(self._pause_until, now + duration)
        logger.warning("Host %s paused for %.1f seconds", self.host, duration)

    def paused(self) -> bool:
        """Returns True if this host is currently paused."""
        with self._lock:
            return time.monotonic() < self._pause_until

    def pause_remaining(self) -> float:
        """Returns seconds remaining in the current pause, or 0.0 if not paused."""
        with self._lock:
            remaining = self._pause_until - time.monotonic()
            return max(0.0, remaining)

    def record_request(self) -> None:
        """Records a monotonic timestamp for an attempted request."""
        with self._lock:
            self._request_timestamps.append(time.monotonic())

    def requests_last_hour(self) -> int:
        """Returns number of requests made to this host in the last 3600 seconds."""
        with self._lock:
            now = time.monotonic()
            cutoff = now - 3600.0
            while self._request_timestamps and self._request_timestamps[0] <= cutoff:
                self._request_timestamps.popleft()
            return len(self._request_timestamps)


_GOVERNORS: dict[str, _HostGovernor] = {}
_GOVERNORS_LOCK = threading.Lock()


def _governor(host: str) -> _HostGovernor:
    """Returns the module-level _HostGovernor for the given host."""
    clean_host = _extract_host(host)
    with _GOVERNORS_LOCK:
        if clean_host not in _GOVERNORS:
            _GOVERNORS[clean_host] = _HostGovernor(clean_host)
        return _GOVERNORS[clean_host]


def _reset_governors() -> None:
    """Resets all host governors (used in tests to clear state)."""
    with _GOVERNORS_LOCK:
        _GOVERNORS.clear()


def _parse_retry_after(header_val: Any) -> float:
    """Parses Retry-After header as seconds or HTTP-date, defaulting to 30.0s and clamped to [0.0, 600.0]."""
    if header_val is None or not isinstance(header_val, (str, int, float)):
        return 30.0
    if isinstance(header_val, (int, float)):
        return max(0.0, min(600.0, float(header_val)))
    raw = str(header_val).strip()
    if not raw:
        return 30.0
    try:
        val = float(raw)
        return max(0.0, min(600.0, val))
    except (ValueError, TypeError):
        pass

    try:
        target_dt = parsedate_to_datetime(raw)
        if target_dt.tzinfo is None:
            target_dt = target_dt.replace(tzinfo=datetime.timezone.utc)
        now_dt = datetime.datetime.now(datetime.timezone.utc)
        seconds = (target_dt - now_dt).total_seconds()
        return max(0.0, min(600.0, seconds))
    except (ValueError, TypeError, IndexError) as exc:
        logger.warning(
            "Failed to parse Retry-After header '%s', defaulting to 30s: %s",
            raw,
            exc,
        )
        return 30.0


def _handle_429_503(
    host: str,
    resp: requests.Response,
    attempt: int,
    max_retries: int,
) -> bool:
    """Pauses governor and determines if musicbrainz.org request should be retried."""
    retry_hdr = resp.headers.get("Retry-After") if resp.headers else None
    retry_after = _parse_retry_after(retry_hdr)
    _governor(host).pause_for(retry_after)

    if host != "musicbrainz.org":
        # Mirror host: do not sleep and retry, return response so _request falls back
        return False

    # musicbrainz.org: keep retry behavior
    if attempt < max_retries:
        time.sleep(min(retry_after, 30.0))
        return True
    return False


def _vote_ordered(rows: Any) -> list[str]:
    """Names from MusicBrainz ``{name, count}`` rows (or bare strings), by vote count desc then name, no repeats."""
    scored: list[tuple[int, str]] = []
    for row in rows or []:
        if isinstance(row, dict) and row.get("name"):
            try:
                count = int(row.get("count") or 0)
            except (TypeError, ValueError):
                count = 0
            scored.append((count, str(row["name"])))
        elif isinstance(row, str) and row:
            scored.append((0, row))
    scored.sort(key=lambda c: (-c[0], c[1]))
    names: list[str] = []
    for _count, name in scored:
        if name not in names:
            names.append(name)
    return names


def split_artist_genres(genres: Any, tags: Any) -> tuple[list[str], list[str], list[str]]:
    """``(official_genres, tag_genres, genres)`` for an artist: official genres by votes, free-text tags by votes
    (without the official ones), and the clean list callers read: the official genres, else the tags that are
    known genres."""
    from trackseerr.artist_genres import known_genres  # deferred: artist_genres imports this module's store

    official = _vote_ordered(genres)
    tag_names = [n for n in _vote_ordered(tags) if n not in official]
    return official, tag_names, (official or known_genres(tag_names))


ARTIST_DETAILS_KEY = "artist_details:v5:"
ARTIST_RG_GENRES_KEY = "artist_rg_genres:v1:"


def unpack_artist_entry(data: Any) -> tuple[Optional[str], Optional[int]]:
    """Splits a cached ``artist:v2:`` payload into ``(mbid, exact_hit_count)``.

    Current rows are ``{"mbid", "hits"}``; older rows are a bare MBID string with no count (None = unknown)."""
    if isinstance(data, dict):
        mbid, hits = data.get("mbid"), data.get("hits")
        return (mbid if isinstance(mbid, str) and mbid else None), (hits if isinstance(hits, int) else None)
    return (data if isinstance(data, str) and data else None), None


class MbidEnricherClient:
    """High-speed cached MBID resolver querying MusicBrainz REST mirrors and Cover Art Archive."""

    def __init__(
        self,
        base_url: Optional[str] = None,
        timeout: float = 3.0,
        cache_ttl: float = 3600.0,
        min_interval: float = 1.0,
        store: Optional["MbMetadataStore"] = None,
    ) -> None:
        default_base = (
            os.getenv("MUSICBRAINZ_URL")
            or os.getenv("MUSICBRAINZ_MIRROR_URL")
            or "https://api.brainzmash.cc"
        )
        self.base_url = strip_ws2_suffix(base_url or default_base)
        self.timeout = float(timeout)
        self.cache_ttl = float(cache_ttl)
        self._min_interval = float(min_interval)
        self._cache: dict[str, tuple[float, Any]] = {}
        self._lock = threading.RLock()
        self._store = store
        self._network_requests: int = 0
        self._cache_hits: int = 0
        self._breakers: dict[str, _CircuitBreaker] = {}
        mirror_host = _extract_host(self.base_url)
        self._breakers[mirror_host] = _CircuitBreaker(mirror_host)
        if mirror_host != "musicbrainz.org":
            self._breakers["musicbrainz.org"] = _CircuitBreaker("musicbrainz.org")
        self._session = requests.Session()
        self._session.headers.update(DEFAULT_HEADERS)

    def _get_breaker(self, host: str) -> _CircuitBreaker:
        with self._lock:
            if host not in self._breakers:
                self._breakers[host] = _CircuitBreaker(host)
            return self._breakers[host]

    def source_available(self, host: Optional[str] = None) -> bool:
        """Returns False only when the specified host (or every usable host) has an open circuit breaker."""
        with self._lock:
            if host is not None:
                clean_host = _extract_host(host)
                if clean_host not in self._breakers:
                    self._breakers[clean_host] = _CircuitBreaker(clean_host)
                return self._breakers[clean_host].state != "open"
            mirror_host = _extract_host(self.base_url)
            usable_hosts = [mirror_host]
            if mirror_host != "musicbrainz.org":
                usable_hosts.append("musicbrainz.org")
            return any(
                self._breakers[h].state != "open"
                for h in usable_hosts
                if h in self._breakers
            )

    def stats(self) -> dict[str, Any]:
        """Returns thread-safe network request, cache hit counters, circuit breaker states, and host metrics."""
        with self._lock:
            breaker_states = {
                host: breaker.state for host, breaker in self._breakers.items()
            }
            mirror_host = _extract_host(self.base_url)
            host_roles: list[tuple[str, str]] = []
            if mirror_host != "musicbrainz.org":
                host_roles.append((mirror_host, "mirror"))
                host_roles.append(("musicbrainz.org", "fallback"))
            else:
                host_roles.append(("musicbrainz.org", "fallback"))

            hosts: dict[str, dict[str, Any]] = {}
            for host, role in host_roles:
                gov = _governor(host)
                breaker = self._get_breaker(host)
                hosts[host] = {
                    "role": role,
                    "requests_last_hour": gov.requests_last_hour(),
                    "rate_limit_rps": gov.rate_limit_rps,
                    "max_concurrency": gov.max_concurrency,
                    "paused_seconds_remaining": gov.pause_remaining(),
                    "breaker_state": breaker.state,
                }

            return {
                "network_requests": self._network_requests,
                "cache_hits": self._cache_hits,
                "breaker_state": breaker_states,
                "hosts": hosts,
            }

    def _do_http_call(
        self, url: str, params: Optional[dict[str, Any]] = None, max_retries: int = 1
    ) -> Optional[requests.Response]:
        """Executes a single HTTP request with host governance and fallback pacing."""
        host = _extract_host(url)
        gov = _governor(host)
        for attempt in range(max_retries + 1):
            interactive = _INTERACTIVE.get()
            gov.begin_wait(interactive)
            try:
                if self._min_interval > 0:
                    gov.acquire_slot(interactive)
                gov.acquire_permit(interactive)
            finally:
                gov.end_wait(interactive)
            try:
                try:
                    with self._lock:
                        self._network_requests += 1
                    resp = self._session.get(url, params=params, timeout=self.timeout)
                finally:
                    gov.semaphore.release()
            except requests.RequestException as exc:
                gov.record_request()
                logger.warning(
                    "MbidEnricherClient: Network error for %s (attempt %d/%d): %s",
                    url,
                    attempt + 1,
                    max_retries + 1,
                    exc,
                )
                if attempt < max_retries:
                    time.sleep(0.2)
                    continue
                return None
            except Exception as exc:
                gov.record_request()
                logger.warning("MbidEnricherClient: Unexpected error for %s: %s", url, exc)
                return None

            gov.record_request()
            if resp.status_code in (429, 503):
                logger.warning(
                    "MbidEnricherClient: HTTP %d received for %s (attempt %d/%d)",
                    resp.status_code,
                    url,
                    attempt + 1,
                    max_retries + 1,
                )
                if _handle_429_503(host, resp, attempt, max_retries):
                    continue
                return resp
            return resp
        return None

    def _request(
        self, url: str, params: Optional[dict[str, Any]] = None, max_retries: int = 1
    ) -> Optional[requests.Response]:
        """Executes HTTP request with circuit breakers, host pause checks, and fallback."""
        mirror_host = _extract_host(self.base_url)
        is_mirror_base = (self.base_url != "https://musicbrainz.org" and mirror_host != "musicbrainz.org")

        if not is_mirror_base:
            mb_breaker = self._get_breaker("musicbrainz.org")
            mb_gov = _governor("musicbrainz.org")
            if not mb_breaker.can_attempt() or mb_gov.paused():
                return None
            resp = self._do_http_call(url, params=params, max_retries=max_retries)
            mb_breaker.record_result(_is_breaker_failure(resp))
            return resp

        return self._request_with_mirror_fallback(url, params, max_retries, mirror_host)

    def _request_with_mirror_fallback(
        self,
        url: str,
        params: Optional[dict[str, Any]],
        max_retries: int,
        mirror_host: str,
    ) -> Optional[requests.Response]:
        """Executes mirror request, falling back to musicbrainz.org if mirror is unavailable or fails."""
        mirror_breaker = self._get_breaker(mirror_host)
        mb_breaker = self._get_breaker("musicbrainz.org")
        mirror_gov = _governor(mirror_host)
        mb_gov = _governor("musicbrainz.org")
        fallback_url = (
            "https://musicbrainz.org" + url[len(self.base_url):]
            if url.startswith(self.base_url)
            else None
        )

        mirror_available = mirror_breaker.can_attempt() and not mirror_gov.paused()
        fallback_available = (
            fallback_url is not None
            and mb_breaker.can_attempt()
            and not mb_gov.paused()
        )

        if not mirror_available:
            if not fallback_available or fallback_url is None:
                return None
            fallback_resp = self._do_http_call(fallback_url, params=params, max_retries=max_retries)
            mb_breaker.record_result(_is_breaker_failure(fallback_resp))
            return fallback_resp

        resp = self._do_http_call(url, params=params, max_retries=max_retries)
        mirror_was_open = (mirror_breaker.state == "open")
        mirror_breaker.record_result(_is_breaker_failure(resp) or (resp is not None and resp.status_code == 403))
        if not mirror_was_open and mirror_breaker.state == "open" and resp is not None and resp.status_code == 403:
            logger.warning(
                "Circuit breaker opened: mirror host %s is refusing requests (HTTP 403); using musicbrainz.org fallback",
                mirror_host,
            )

        if resp is not None and resp.status_code == 200:
            return resp

        is_error = resp is None or resp.status_code in (403, 429, 500, 502, 503, 504)
        if is_error and fallback_url is not None:
            if not mb_breaker.can_attempt() or mb_gov.paused():
                return resp
            logger.warning(
                "MbidEnricherClient: Mirror request failed (status=%s), falling back to %s",
                resp.status_code if resp is not None else "None",
                fallback_url,
            )
            fallback_resp = self._do_http_call(fallback_url, params=params, max_retries=max_retries)
            mb_breaker.record_result(_is_breaker_failure(fallback_resp))
            return fallback_resp

        return resp

    def _get_cached(self, key: str) -> tuple[bool, Any]:
        with self._lock:
            if key in self._cache:
                timestamp, data = self._cache[key]
                if time.time() - timestamp < self.cache_ttl:
                    return True, data
                del self._cache[key]
            return False, None

    def _set_cached(self, key: str, data: Any) -> None:
        with self._lock:
            self._cache[key] = (time.time(), data)

    def _lookup(self, key: str, force: bool = False) -> tuple[bool, Any]:
        """Lookup in L1 in-memory cache, then L2 persistent store. Increments cache_hits on hit."""
        if force:
            return False, None
        hit, data = self._get_cached(key)
        if hit:
            with self._lock:
                self._cache_hits += 1
            return True, data
        if self._store is not None:
            hit, data = self._store.get(key)
            if hit:
                self._set_cached(key, data)
                with self._lock:
                    self._cache_hits += 1
                return True, data
        return False, None

    def _remember(
        self, key: str, kind: str, data: Any, ttl: Optional[float] = None
    ) -> None:
        """Stores parsed 200 / 404 result in L1 and (if store present) L2 with appropriate TTL."""
        from trackseerr.mb_metadata_store import (
            TTL_ARTIST_DETAILS,
            TTL_DISCOGRAPHY,
            TTL_LOOKUP,
            TTL_REC_RGS,
            TTL_RG_LOOKUP,
            TTL_RG_RELEASES,
            TTL_RG_TRACKS,
            ttl_with_jitter,
        )

        self._set_cached(key, data)
        if self._store is not None:
            if data is None or data == []:
                self._store.put_negative(key, kind, data)
                return
            if ttl is not None:
                store_ttl = ttl_with_jitter(float(ttl))
            else:
                default_ttls = {
                    "artist_details": TTL_ARTIST_DETAILS,
                    "discography": TTL_DISCOGRAPHY,
                    "rg_tracks": TTL_RG_TRACKS,
                    "rg_lookup": TTL_RG_LOOKUP,
                    "rec_rgs": TTL_REC_RGS,
                    "rg_releases": TTL_RG_RELEASES,
                }
                base_ttl = default_ttls.get(kind, TTL_LOOKUP)
                store_ttl = ttl_with_jitter(base_ttl)
            self._store.put(key, kind, data, store_ttl)

    def lookup_track_mbids(  # noqa: C901, PLR0915
        self,
        artist: str,
        album: str,
        title: str,
        isrc: Optional[str] = None,
    ) -> Optional[dict[str, Optional[str]]]:
        """Looks up recording, artist, album, and release group MBIDs by ISRC or title/artist/album."""
        clean_artist = _sanitize_lucene_query(artist)
        clean_album = _sanitize_lucene_query(album)
        clean_title = _sanitize_lucene_query(title)
        clean_isrc = (isrc or "").strip().upper()

        cache_key = f"track:{clean_artist.lower()}:{clean_album.lower()}:{clean_title.lower()}:{clean_isrc}"
        hit, cached_data = self._lookup(cache_key)
        if hit:
            return cached_data

        try:
            recordings = None
            had_success_200 = False

            # 1. Try ISRC lookup first if present
            if clean_isrc:
                url = f"{self.base_url}/ws/2/recording"
                params = {"query": f"isrc:{clean_isrc}", "fmt": "json"}
                resp = self._request(url, params=params)
                if resp is not None and resp.status_code == 200:
                    try:
                        data = resp.json()
                        if isinstance(data, dict):
                            recordings = data.get("recordings") or []
                            had_success_200 = True
                    except ValueError as exc:
                        logger.warning(
                            "MbidEnricherClient: lookup_track_mbids JSON decode failed for %s (%s): %s",
                            url,
                            cache_key,
                            exc,
                        )
                elif resp is not None and resp.status_code == 404:
                    had_success_200 = True
                    recordings = []

            # 2. If no ISRC match, search by recording, artist, and release
            if not recordings and clean_title:
                url = f"{self.base_url}/ws/2/recording"
                query_parts = [f'recording:"{clean_title}"']
                if clean_artist:
                    query_parts.append(f'artist:"{clean_artist}"')
                if clean_album:
                    query_parts.append(f'release:"{clean_album}"')
                query_str = " AND ".join(query_parts)
                params = {"query": query_str, "fmt": "json"}
                resp = self._request(url, params=params)
                if resp is not None and resp.status_code == 200:
                    try:
                        data = resp.json()
                        if isinstance(data, dict):
                            recordings = data.get("recordings") or []
                            had_success_200 = True
                    except ValueError as exc:
                        logger.warning(
                            "MbidEnricherClient: lookup_track_mbids JSON decode failed for %s (%s): %s",
                            url,
                            cache_key,
                            exc,
                        )
                elif resp is not None and resp.status_code == 404:
                    had_success_200 = True
                    recordings = []

            if not recordings:
                if had_success_200:
                    self._remember(cache_key, "track_lookup", None)
                else:
                    self._set_cached(cache_key, None)
                return None

            rec = recordings[0]
            if not isinstance(rec, dict):
                self._set_cached(cache_key, None)
                return None

            musicbrainz_trackid = rec.get("id")

            musicbrainz_artistid: Optional[str] = None
            artist_credit = rec.get("artist-credit") or []
            if artist_credit and isinstance(artist_credit, list):
                ac0 = artist_credit[0]
                if isinstance(ac0, dict):
                    art = ac0.get("artist")
                    if isinstance(art, dict):
                        musicbrainz_artistid = art.get("id")
                    elif "id" in ac0:
                        musicbrainz_artistid = ac0.get("id")

            musicbrainz_albumid: Optional[str] = None
            musicbrainz_releasegroupid: Optional[str] = None
            releases = rec.get("releases") or []
            if releases and isinstance(releases, list):
                rel0 = releases[0]
                if isinstance(rel0, dict):
                    musicbrainz_albumid = rel0.get("id")
                    rg = rel0.get("release-group")
                    if isinstance(rg, dict):
                        musicbrainz_releasegroupid = rg.get("id")

            result = {
                "musicbrainz_artistid": musicbrainz_artistid,
                "musicbrainz_albumid": musicbrainz_albumid,
                "musicbrainz_releasegroupid": musicbrainz_releasegroupid,
                "musicbrainz_trackid": musicbrainz_trackid,
            }
            self._remember(cache_key, "track_lookup", result)
            return result

        except Exception as exc:
            logger.warning("MbidEnricherClient: lookup_track_mbids failed for '%s - %s': %s", artist, title, exc)
            self._set_cached(cache_key, None)
            return None

    def search_recordings(self, artist: str, title: str, limit: int = 10) -> Optional[list[dict[str, Any]]]:
        """Text-searches MusicBrainz recordings by artist and title, best match first.

        None on a transient failure (never cached); an empty list when MusicBrainz has no hit.
        """
        clean_artist = _sanitize_lucene_query(artist)
        clean_title = _sanitize_lucene_query(title)
        if not clean_artist or not clean_title:
            return []
        cache_key = f"rec_search:v1:{artist.lower()}:{title.lower()}"
        hit, cached_data = self._lookup(cache_key)
        if hit:
            return cached_data

        try:
            url = f"{self.base_url}/ws/2/recording"
            params = {
                "query": f'recording:"{clean_title}" AND artist:"{clean_artist}"',
                "fmt": "json",
                "limit": limit,
            }
            resp = self._request(url, params=params)
            if resp is None or (resp.status_code != 200 and resp.status_code != 404):
                logger.info(
                    "Recording search for '%s - %s' returned status %s",
                    artist,
                    title,
                    resp.status_code if resp is not None else "None",
                )
                self._set_cached(cache_key, None)
                return None
            result: list[dict[str, Any]] = []
            if resp.status_code == 200:
                data = resp.json()
                recordings = data.get("recordings") if isinstance(data, dict) else None
                for rec in recordings if isinstance(recordings, list) else []:
                    parsed = _parse_search_recording(rec) if isinstance(rec, dict) else None
                    if parsed is not None:
                        result.append(parsed)
            self._remember(cache_key, "rec_search", result)
            return result
        except (requests.RequestException, ValueError, AttributeError, TypeError) as exc:
            logger.info("MbidEnricherClient: search_recordings failed for '%s - %s': %s", artist, title, exc)
            self._set_cached(cache_key, None)
            return None

    def search_release_groups(
        self, artist: Optional[str], title: str, limit: int = 10
    ) -> Optional[list[dict[str, Any]]]:
        """Text-searches MusicBrainz release groups by title (and artist when given), best match first.

        None on a transient failure (never cached); an empty list when MusicBrainz has no hit.
        """
        clean_title = _sanitize_lucene_query(title)
        clean_artist = _sanitize_lucene_query(artist or "")
        if not clean_title:
            return []
        query = f'releasegroup:"{clean_title}"'
        if clean_artist:
            query += f' AND artist:"{clean_artist}"'
        cache_key = f"rg_search:v1:{(artist or '').lower()}:{title.lower()}"
        hit, cached_data = self._lookup(cache_key)
        if hit:
            return cached_data

        try:
            resp = self._request(
                f"{self.base_url}/ws/2/release-group", params={"query": query, "fmt": "json", "limit": limit}
            )
            if resp is None or (resp.status_code != 200 and resp.status_code != 404):
                logger.info(
                    "Release group search for '%s - %s' returned status %s",
                    artist,
                    title,
                    resp.status_code if resp is not None else "None",
                )
                self._set_cached(cache_key, None)
                return None
            result: list[dict[str, Any]] = []
            if resp.status_code == 200:
                data = resp.json()
                groups = data.get("release-groups") if isinstance(data, dict) else None
                for item in groups if isinstance(groups, list) else []:
                    parsed = _parse_search_release_group(item) if isinstance(item, dict) else None
                    if parsed is not None:
                        result.append(parsed)
            self._remember(cache_key, "rg_search", result)
            return result
        except (requests.RequestException, ValueError, AttributeError, TypeError) as exc:
            logger.info("MbidEnricherClient: search_release_groups failed for '%s - %s': %s", artist, title, exc)
            self._set_cached(cache_key, None)
            return None

    def _text_search(
        self, endpoint: str, list_key: str, query: str, limit: int, cache_key: str, parse: Any
    ) -> Optional[list[dict[str, Any]]]:
        """Shared body of the fuzzy search helpers: cached one day, None on a transient failure (never cached)."""
        hit, cached_data = self._lookup(cache_key)
        if hit:
            return cached_data
        try:
            resp = self._request(
                f"{self.base_url}/ws/2/{endpoint}", params={"query": query, "fmt": "json", "limit": limit}
            )
            if resp is None or (resp.status_code != 200 and resp.status_code != 404):
                logger.info(
                    "MusicBrainz %s search returned status %s", endpoint, resp.status_code if resp is not None else "None"
                )
                return None
            result: list[dict[str, Any]] = []
            if resp.status_code == 200:
                data = resp.json()
                rows = data.get(list_key) if isinstance(data, dict) else None
                for item in rows if isinstance(rows, list) else []:
                    parsed = parse(item) if isinstance(item, dict) else None
                    if parsed is not None:
                        result.append(parsed)
            self._remember(cache_key, f"{endpoint}_text_search", result, ttl=SEARCH_CACHE_TTL)
            return result
        except (requests.RequestException, ValueError, AttributeError, TypeError) as exc:
            logger.info("MbidEnricherClient: %s text search failed: %s", endpoint, exc)
            return None

    def search_artists(self, query: str, limit: int = 10) -> Optional[list[dict[str, Any]]]:
        """Fuzzy MusicBrainz artist search, best first, each hit carrying MusicBrainz's ``score`` (0-100).

        None on a transient failure; an empty list when nothing matched. Results are cached one day."""
        clause = fuzzy_field_query("artist", query)
        if not clause:
            return []
        key = f"artist_text:v1:{artist_name_key(query)}:{limit}"
        return self._text_search("artist", "artists", clause, limit, key, _parse_search_artist)

    def search_release_groups_text(
        self, title: str, artist: Optional[str] = None, limit: int = 10, any_field: bool = False
    ) -> Optional[list[dict[str, Any]]]:
        """Fuzzy release-group search by title (and exact artist phrase when given), best first with ``score``.

        ``any_field`` searches the text across every field, so a free-text "artist title" query matches.

        None on a transient failure; an empty list when nothing matched. Results are cached one day."""
        clause = fuzzy_field_query(None if any_field else "releasegroup", title)
        if not clause:
            return []
        clean_artist = _sanitize_lucene_query(artist or "")
        if clean_artist:
            clause += f' AND artist:"{clean_artist}"'
        key = f"rg_text:v1:{int(any_field)}:{artist_name_key(artist or '')}:{artist_name_key(title)}:{limit}"
        return self._text_search("release-group", "release-groups", clause, limit, key, _parse_search_release_group)

    def search_recordings_text(
        self, query: str, artist: Optional[str] = None, limit: int = 10
    ) -> Optional[list[dict[str, Any]]]:
        """Fuzzy free-text recording (song) search, best first, each hit carrying MusicBrainz's ``score`` (0-100).

        With ``artist`` the text is matched on the recording title and the artist as an exact phrase; without it the
        text is searched across every field, so a free-text "artist title" query matches. Each hit has the credit
        text, artist ids, length and its release groups (the first is the song's earliest album).

        None on a transient failure; an empty list when nothing matched. Results are cached one day."""
        clause = fuzzy_field_query("recording" if artist else None, query)
        if not clause:
            return []
        clean_artist = _sanitize_lucene_query(artist or "")
        if clean_artist:
            clause += f' AND artist:"{clean_artist}"'
        key = f"rec_text:v1:{artist_name_key(artist or '')}:{artist_name_key(query)}:{limit}"
        return self._text_search("recording", "recordings", clause, limit, key, _parse_search_recording)

    def lookup_artist_mbid_by_url(self, resource_url: str) -> Optional[str]:
        """Resolves the artist MBID that has a MusicBrainz URL relation to ``resource_url`` (e.g. a Deezer artist page).

        Uses ``/ws/2/url?resource=...&inc=artist-rels``; None when MusicBrainz has no such URL, no artist relation,
        or cannot be reached. Shares the client's rate limit, User-Agent, timeout and cache.
        """
        resource = (resource_url or "").strip()
        if not resource:
            return None
        cache_key = f"urlrel:{resource.lower()}"
        hit, cached_data = self._lookup(cache_key)
        if hit:
            return cached_data

        try:
            resp = self._request(
                f"{self.base_url}/ws/2/url", params={"resource": resource, "inc": "artist-rels", "fmt": "json"}
            )
            if resp is None or resp.status_code != 200:
                if resp is not None and resp.status_code == 404:
                    self._remember(cache_key, "url_lookup", None)
                else:
                    self._set_cached(cache_key, None)
                return None

            try:
                data = resp.json()
            except ValueError as exc:
                logger.warning(
                    "MbidEnricherClient: lookup_artist_mbid_by_url JSON decode failed for %s: %s",
                    cache_key,
                    exc,
                )
                self._set_cached(cache_key, None)
                return None

            if not isinstance(data, dict):
                self._set_cached(cache_key, None)
                return None

            mbid: Optional[str] = None
            for rel in data.get("relations") or []:
                artist = rel.get("artist") if isinstance(rel, dict) else None
                if isinstance(artist, dict) and artist.get("id"):
                    mbid = str(artist["id"])
                    break
            self._remember(cache_key, "url_lookup", mbid)
            return mbid
        except (ValueError, AttributeError, TypeError) as exc:
            logger.warning("MbidEnricherClient: lookup_artist_mbid_by_url failed for '%s': %s", resource, exc)
            self._set_cached(cache_key, None)
            return None
        except Exception as exc:
            logger.warning("MbidEnricherClient: lookup_artist_mbid_by_url unexpected error for '%s': %s", resource, exc)
            self._set_cached(cache_key, None)
            return None

    def lookup_artist_mbid(self, artist_name: str) -> Optional[str]:
        """Queries the mirror for the canonical artist MBID (None for no match and for an unavailable mirror)."""
        return self.resolve_artist_mbid(artist_name)[1]

    def resolve_artist_mbid(self, artist_name: str) -> tuple[bool, Optional[str]]:
        """``(answered, mbid)``: ``answered`` is True only when MusicBrainz actually replied (a parsed 200, a 404 or a
        cached answer). Any request failure, other status or unparseable body gives ``(False, None)``, so callers can
        tell "no such artist" from "could not ask"."""
        if is_system_folder_name(artist_name):
            logger.info("MbidEnricherClient: skipping artist lookup for system/trash folder name %r", artist_name)
            return True, None
        clean_name = _sanitize_lucene_query(artist_name)
        if not clean_name:
            return True, None

        cache_key = f"artist:v2:{clean_name.lower()}"
        hit, cached_data = self._lookup(cache_key)
        if hit:
            return True, unpack_artist_entry(cached_data)[0]

        try:
            url = f"{self.base_url}/ws/2/artist"
            params = {"query": f'artist:"{clean_name}"', "fmt": "json"}
            resp = self._request(url, params=params)
            if resp is None or resp.status_code != 200:
                if resp is not None and resp.status_code == 404:
                    self._remember(cache_key, "artist_lookup", None)
                    return True, None
                return False, None

            try:
                data = resp.json()
            except ValueError as exc:
                logger.warning(
                    "MbidEnricherClient: lookup_artist_mbid JSON decode failed for %s: %s",
                    cache_key,
                    exc,
                )
                return False, None

            if not isinstance(data, dict):
                return False, None

            artists = data.get("artists") or []
            if not artists:
                self._remember(cache_key, "artist_lookup", None)
                return True, None

            mbid = _first_matching_artist_id(artists, artist_name_key(artist_name))
            if mbid is None:
                top = artists[0].get("name") if isinstance(artists[0], dict) else None
                logger.info("no exact MusicBrainz artist match for %r (top hit %r)", artist_name, top)
            # The exact-name hit count rides inside the same entry (one row, one kind); old rows are bare strings.
            entry = (
                {"mbid": mbid, "hits": _matching_artist_count(artists, artist_name_key(artist_name))} if mbid else None
            )
            self._remember(cache_key, "artist_lookup", entry)
            return True, mbid

        except Exception as exc:
            logger.warning("MbidEnricherClient: lookup_artist_mbid failed for '%s': %s", artist_name, exc)
            return False, None

    def artist_exact_hit_count(self, artist_name: str) -> Optional[int]:
        """How many MusicBrainz artists share this exact name, from the last ``resolve_artist_mbid`` answer.

        None when no count is cached (callers must then treat the name as possibly shared)."""
        clean_name = _sanitize_lucene_query(artist_name)
        if not clean_name:
            return None
        hit, data = self._lookup(f"artist:v2:{clean_name.lower()}")
        count = unpack_artist_entry(data)[1] if hit else None
        return count if isinstance(count, int) else None

    def lookup_album_mbids(  # noqa: C901
        self, artist_name: str, album_title: str
    ) -> Optional[dict[str, Optional[str]]]:
        """Queries the mirror for release group and artist MBIDs."""
        if is_system_folder_name(artist_name) or is_system_folder_name(album_title):
            logger.info(
                "MbidEnricherClient: skipping album lookup for system/trash folder name %r / %r", artist_name, album_title
            )
            return None
        clean_artist = _sanitize_lucene_query(artist_name)
        clean_album = _sanitize_lucene_query(album_title)
        if not clean_album:
            return None

        cache_key = f"album:{clean_artist.lower()}:{clean_album.lower()}"
        hit, cached_data = self._lookup(cache_key)
        if hit:
            return cached_data

        try:
            url = f"{self.base_url}/ws/2/release-group"
            query_parts = [f'releasegroup:"{clean_album}"']
            if clean_artist:
                query_parts.append(f'artist:"{clean_artist}"')
            params = {"query": " AND ".join(query_parts), "fmt": "json"}
            resp = self._request(url, params=params)
            if resp is None or resp.status_code != 200:
                if resp is not None and resp.status_code == 404:
                    self._remember(cache_key, "album_lookup", None)
                else:
                    self._set_cached(cache_key, None)
                return None

            try:
                data = resp.json()
            except ValueError as exc:
                logger.warning(
                    "MbidEnricherClient: lookup_album_mbids JSON decode failed for %s: %s",
                    cache_key,
                    exc,
                )
                self._set_cached(cache_key, None)
                return None

            if not isinstance(data, dict):
                self._set_cached(cache_key, None)
                return None

            release_groups = data.get("release-groups") or []
            if not release_groups:
                self._remember(cache_key, "album_lookup", None)
                return None

            rg0 = release_groups[0]
            if not isinstance(rg0, dict):
                self._set_cached(cache_key, None)
                return None

            rg_id = rg0.get("id")
            art_id: Optional[str] = None
            artist_credit = rg0.get("artist-credit") or []
            if artist_credit and isinstance(artist_credit, list):
                ac0 = artist_credit[0]
                if isinstance(ac0, dict):
                    art = ac0.get("artist")
                    if isinstance(art, dict):
                        art_id = art.get("id")
                    elif "id" in ac0:
                        art_id = ac0.get("id")

            result = {
                "mb_release_group_id": rg_id,
                "mb_artist_id": art_id,
            }
            self._remember(cache_key, "album_lookup", result)
            return result

        except Exception as exc:
            logger.warning(
                "MbidEnricherClient: lookup_album_mbids failed for '%s - %s': %s",
                artist_name,
                album_title,
                exc,
            )
            self._set_cached(cache_key, None)
            return None

    def get_cover_art_url(
        self, release_group_id: Optional[str] = None, release_id: Optional[str] = None
    ) -> Optional[str]:
        """Resolves high-resolution 500px front cover URL from Cover Art Archive."""
        if release_group_id:
            return f"https://coverartarchive.org/release-group/{release_group_id}/front-500"
        elif release_id:
            return f"https://coverartarchive.org/release/{release_id}/front-500"
        return None

    def search_artist_mbid(self, artist_name: str) -> Optional[str]:
        """Queries the mirror for the canonical artist MBID (alias for lookup_artist_mbid)."""
        return self.lookup_artist_mbid(artist_name)

    def get_artist_details(self, mbid: str, force: bool = False) -> Optional[dict[str, Any]]:  # noqa: C901
        """Queries the mirror for artist metadata (country, disambiguation, genres, urls)."""
        if not mbid or not str(mbid).strip():
            return None

        clean_mbid = str(mbid).strip()
        if self._store is not None:
            clean_mbid = self._store.resolve_redirect(clean_mbid)

        cache_key = f"{ARTIST_DETAILS_KEY}{clean_mbid.lower()}"
        hit, cached_data = self._lookup(cache_key, force=force)
        if hit:
            return cached_data

        try:
            url = f"{self.base_url}/ws/2/artist/{clean_mbid}"
            params = {"inc": "genres+tags+url-rels+artist-rels", "fmt": "json"}
            resp = self._request(url, params=params)
            if resp is None or resp.status_code != 200:
                if resp is not None and resp.status_code == 404:
                    self._remember(cache_key, "artist_details", None)
                else:
                    self._set_cached(cache_key, None)
                return None

            try:
                data = resp.json()
            except ValueError as exc:
                logger.warning(
                    "MbidEnricherClient: get_artist_details JSON decode failed for %s: %s",
                    clean_mbid,
                    exc,
                )
                self._set_cached(cache_key, None)
                return None

            if not isinstance(data, dict):
                self._set_cached(cache_key, None)
                return None

            resp_id = data.get("id")
            if resp_id and str(resp_id).lower() != clean_mbid.lower() and self._store is not None:
                self._store.record_redirect(clean_mbid, str(resp_id), "artist")

            official_genres, tag_genres, genre_names = split_artist_genres(data.get("genres"), data.get("tags"))

            urls: dict[str, str] = {}
            current_members: set[str] = set()
            relations = data.get("relations") or []
            if isinstance(relations, list):
                for rel in relations:
                    if isinstance(rel, dict):
                        rel_type = str(rel.get("type") or "").strip().lower()
                        url_obj = rel.get("url")
                        if isinstance(url_obj, dict):
                            resource = url_obj.get("resource")
                            if resource and rel_type:
                                urls[rel_type] = str(resource)
                        direction = str(rel.get("direction") or "").strip().lower()
                        ended = rel.get("ended")
                        if rel_type == "member of band" and direction == "backward" and not ended:
                            artist_dict = rel.get("artist")
                            if isinstance(artist_dict, dict):
                                member_id = artist_dict.get("id")
                                if member_id and str(member_id).strip():
                                    current_members.add(str(member_id).strip())

            related_artists = self._collect_related_artists(relations)

            raw_type = data.get("type")
            artist_type = str(raw_type).strip().lower() if raw_type and str(raw_type).strip() else None

            if artist_type == "person":
                member_count: Optional[int] = 1
            elif artist_type in ("group", "orchestra", "choir") and len(current_members) > 0:
                member_count = len(current_members)
            else:
                member_count = None

            life_span = data.get("life-span") if isinstance(data.get("life-span"), dict) else {}
            begin_year = _year_of(life_span.get("begin"))
            end_year = _year_of(life_span.get("end"))

            result: dict[str, Any] = {
                "id": data.get("id") or clean_mbid,
                "name": data.get("name"),
                "country": data.get("country"),
                "disambiguation": data.get("disambiguation"),
                "bio": data.get("disambiguation"),
                "genres": genre_names,
                "official_genres": official_genres,
                "tag_genres": tag_genres,
                "urls": urls,
                "artist_type": artist_type,
                "member_count": member_count,
                "begin_year": begin_year,
                "end_year": end_year,
                "related_artists": related_artists,
            }
            if resp_id and str(resp_id).lower() != clean_mbid.lower():
                self._remember(f"{ARTIST_DETAILS_KEY}{str(resp_id).lower()}", "artist_details", result)
            self._remember(cache_key, "artist_details", result)
            return result

        except Exception as exc:
            logger.warning(
                "MbidEnricherClient: get_artist_details failed for '%s': %s",
                clean_mbid,
                exc,
            )

    @staticmethod
    def _collect_related_artists(relations: Any) -> list[dict[str, str]]:
        """Artist-to-artist MusicBrainz relations as ``[{mbid, name, relation}]``, deduped by mbid."""
        out: list[dict[str, str]] = []
        if not isinstance(relations, list):
            return out
        seen: set[str] = set()
        for rel in relations:
            if not isinstance(rel, dict):
                continue
            rel_type = str(rel.get("type") or "").strip().lower()
            if rel_type == "member of band":
                direction = str(rel.get("direction") or "").strip().lower()
                label = "member" if direction == "backward" else "band"
            elif rel_type in ("subgroup", "collaboration"):
                label = rel_type
            elif rel_type == "is person":
                label = "alias"
            else:
                continue
            artist = rel.get("artist")
            if not isinstance(artist, dict):
                continue
            mbid = str(artist.get("id") or "").strip()
            name = str(artist.get("name") or "").strip()
            if not mbid or not name or mbid in seen:
                continue
            seen.add(mbid)
            out.append({"mbid": mbid, "name": name, "relation": label})
        return out

    _RELEASE_STORE_REL_TYPES: frozenset[str] = frozenset(
        {"purchase for download", "download for free", "purchase for mail-order"}
    )
    _ARTIST_STORE_REL_TYPES: frozenset[str] = frozenset(
        {"bandcamp", "purchase for download", "purchase for mail-order"}
    )

    @staticmethod
    def _extract_relation_urls(
        relations: Any,
        allowed_types: frozenset[str],
        seen: set[str],
        out: list[str],
    ) -> None:
        if not isinstance(relations, list):
            return
        for rel in relations:
            if not isinstance(rel, dict):
                continue
            rel_type = str(rel.get("type") or "").strip().lower()
            if rel_type not in allowed_types:
                continue
            url_obj = rel.get("url")
            if not isinstance(url_obj, dict):
                continue
            resource = url_obj.get("resource")
            if not resource:
                continue
            url_str = str(resource).strip()
            if url_str and url_str not in seen:
                seen.add(url_str)
                out.append(url_str)

    def _is_mirror(self) -> bool:
        """True when ``base_url`` points somewhere other than musicbrainz.org."""
        return "musicbrainz.org" not in str(self.base_url).lower()

    def _fetch_store_json(
        self,
        url: str,
        params: dict[str, Any],
        cache_key: str,
        clean_mbid: str,
        op_name: str,
    ) -> Optional[dict[str, Any]]:
        try:
            resp = self._request(url, params=params)
            if resp is not None and resp.status_code in (400, 404) and self._is_mirror():
                logger.info(
                    "MbidEnricherClient: %s returned %s from the mirror for '%s'; retrying on musicbrainz.org",
                    op_name,
                    resp.status_code,
                    clean_mbid,
                )
                resp = self._request(url.replace(self.base_url, _MUSICBRAINZ_URL, 1), params=params)
        except requests.RequestException as exc:
            logger.warning(
                "MbidEnricherClient: %s failed for '%s': %s",
                op_name,
                clean_mbid,
                exc,
            )
            self._set_cached(cache_key, None)
            return None

        if resp is None or resp.status_code != 200:
            status = resp.status_code if resp is not None else "no-response"
            logger.warning(
                "MbidEnricherClient: %s returned %s for '%s'",
                op_name,
                status,
                clean_mbid,
            )
            self._set_cached(cache_key, None)
            return None

        try:
            data = resp.json()
        except ValueError as exc:
            logger.warning(
                "MbidEnricherClient: %s JSON decode failed for '%s': %s",
                op_name,
                clean_mbid,
                exc,
            )
            self._set_cached(cache_key, None)
            return None

        if not isinstance(data, dict):
            self._set_cached(cache_key, None)
            return None
        return data

    def get_artist_release_group_genres(self, mbid: str, force: bool = False) -> Optional[list[dict[str, Any]]]:
        """Genres MusicBrainz holds on an artist's release groups (one browse request, up to 100 groups), as
        ``[{"name", "count"}]`` with each genre's votes summed across the groups, most votes first (ties by name).
        Cached under ``artist_rg_genres:v1:<mbid>``; ``[]`` when the groups carry no genres, None when the request
        failed (nothing is cached then)."""
        clean = str(mbid or "").strip()
        if not clean:
            return None
        if self._store is not None:
            clean = self._store.resolve_redirect(clean)
        cache_key = f"{ARTIST_RG_GENRES_KEY}{clean.lower()}"
        hit, cached = self._lookup(cache_key, force=force)
        if hit:
            return cached if isinstance(cached, list) else None
        params = {"artist": clean, "inc": "genres", "limit": 100, "fmt": "json"}
        try:
            resp = self._request(f"{self.base_url}/ws/2/release-group", params=params)
            data = resp.json() if resp is not None and resp.status_code == 200 else None
        except (requests.RequestException, ValueError) as exc:
            logger.warning("MbidEnricherClient: release group genres failed for '%s': %s", clean, exc)
            return None
        if not isinstance(data, dict):
            return None
        totals: dict[str, int] = {}
        for group in data.get("release-groups") or []:
            for genre in (group.get("genres") or []) if isinstance(group, dict) else []:
                name = str(genre.get("name") or "").strip() if isinstance(genre, dict) else ""
                if name:
                    totals[name] = totals.get(name, 0) + max(0, int(genre.get("count") or 0))
        result = [{"name": n, "count": c} for n, c in sorted(totals.items(), key=lambda kv: (-kv[1], kv[0]))]
        self._remember(cache_key, "artist_rg_genres", result)
        return result

    def get_release_group_store_urls(self, rg_mbid: str, force: bool = False) -> list[str]:
        """Return deduplicated purchase/free-download URLs across releases of a release group."""
        if not rg_mbid or not str(rg_mbid).strip():
            return []

        clean_mbid = str(rg_mbid).strip()
        if self._store is not None:
            clean_mbid = self._store.resolve_redirect(clean_mbid)

        cache_key = f"rg_store_urls:v1:{clean_mbid.lower()}"
        hit, cached_data = self._lookup(cache_key, force=force)
        if hit:
            return list(cached_data) if isinstance(cached_data, list) else []

        urls: list[str] = []
        seen: set[str] = set()
        complete = True
        for page in range(_STORE_BROWSE_MAX_PAGES):
            data = self._fetch_store_json(
                f"{self.base_url}/ws/2/release",
                {
                    "release-group": clean_mbid,
                    "inc": "url-rels",
                    "limit": _STORE_BROWSE_PAGE_SIZE,
                    "offset": page * _STORE_BROWSE_PAGE_SIZE,
                    "fmt": "json",
                },
                cache_key,
                clean_mbid,
                "get_release_group_store_urls",
            )
            if data is None:
                if page == 0:
                    return []
                complete = False
                break
            releases = data.get("releases") or []
            if not isinstance(releases, list):
                break
            for release in releases:
                if isinstance(release, dict):
                    self._extract_relation_urls(
                        release.get("relations"),
                        self._RELEASE_STORE_REL_TYPES,
                        seen,
                        urls,
                    )
            if len(releases) < _STORE_BROWSE_PAGE_SIZE:
                break

        if not complete:
            self._set_cached(cache_key, urls)
            return urls
        self._remember(cache_key, "artist_details", urls)
        return urls

    def get_artist_store_urls(self, artist_mbid: str, force: bool = False) -> list[str]:
        """Return deduplicated Bandcamp/purchase URLs for an artist."""
        if not artist_mbid or not str(artist_mbid).strip():
            return []

        clean_mbid = str(artist_mbid).strip()
        if self._store is not None:
            clean_mbid = self._store.resolve_redirect(clean_mbid)

        cache_key = f"artist_store_urls:v1:{clean_mbid.lower()}"
        hit, cached_data = self._lookup(cache_key, force=force)
        if hit:
            return list(cached_data) if isinstance(cached_data, list) else []

        data = self._fetch_store_json(
            f"{self.base_url}/ws/2/artist/{clean_mbid}",
            {"inc": "url-rels", "fmt": "json"},
            cache_key,
            clean_mbid,
            "get_artist_store_urls",
        )
        if data is None:
            return []

        urls: list[str] = []
        seen: set[str] = set()
        self._extract_relation_urls(
            data.get("relations"),
            self._ARTIST_STORE_REL_TYPES,
            seen,
            urls,
        )

        self._remember(cache_key, "artist_details", urls)
        return urls

    def lookup_release_group_for_release(self, release_id: str) -> Optional[str]:
        """Looks up the release-group MBID for a release, returning None if not found or not yet synced."""
        if not release_id or not str(release_id).strip():
            return None

        clean_id = str(release_id).strip()
        cache_key = f"release_rg_lookup:{clean_id.lower()}"
        hit, cached_data = self._lookup(cache_key)
        if hit:
            return cached_data

        try:
            url = f"{self.base_url}/ws/2/release/{clean_id}"
            params = {"fmt": "json", "inc": "release-groups"}
            resp = self._request(url, params=params)
            if resp is None or resp.status_code != 200:
                if resp is not None and resp.status_code == 404:
                    logger.info("Release %s not found on mirror (may not be synced yet)", clean_id)
                    self._remember(cache_key, "release_rg_lookup", None)
                else:
                    logger.info("Release %s lookup returned status %s", clean_id, resp.status_code if resp else "None")
                    self._set_cached(cache_key, None)
                return None

            try:
                data = resp.json()
            except ValueError as exc:
                logger.info(
                    "MbidEnricherClient: lookup_release_group_for_release JSON decode failed for %s: %s",
                    clean_id,
                    exc,
                )
                self._set_cached(cache_key, None)
                return None

            if not isinstance(data, dict):
                self._set_cached(cache_key, None)
                return None

            rg = data.get("release-group")
            if isinstance(rg, dict) and rg.get("id"):
                rg_id = str(rg["id"]).strip()
                self._remember(cache_key, "release_rg_lookup", rg_id)
                return rg_id

            logger.info("Release %s has no release-group in response", clean_id)
            self._set_cached(cache_key, None)
            return None
        except Exception as exc:
            logger.info("MbidEnricherClient: lookup_release_group_for_release failed for '%s': %s", clean_id, exc)
            self._set_cached(cache_key, None)
            return None

    def get_recording_release_groups(self, recording_id: str) -> list[dict[str, Any]]:
        """Returns the unique release groups of the releases a recording appears on (empty when unknown)."""
        if not recording_id or not str(recording_id).strip():
            return []

        clean_id = str(recording_id).strip()
        cache_key = f"rec_rgs:v2:{clean_id.lower()}"
        hit, cached_data = self._lookup(cache_key)
        if hit:
            return cached_data or []

        try:
            url = f"{self.base_url}/ws/2/release"
            params = {"recording": clean_id, "inc": "release-groups+artist-credits", "fmt": "json", "limit": 100}
            resp = self._request(url, params=params)
            if resp is None or resp.status_code != 200:
                if resp is not None and resp.status_code == 404:
                    self._remember(cache_key, "rec_rgs", [])
                else:
                    logger.info(
                        "Recording %s release lookup returned status %s",
                        clean_id,
                        resp.status_code if resp else "None",
                    )
                    self._set_cached(cache_key, None)
                return []

            data = resp.json()
            releases = data.get("releases") if isinstance(data, dict) else None
            groups: dict[str, dict[str, Any]] = {}
            for release in releases or []:
                rg = release.get("release-group") if isinstance(release, dict) else None
                if not isinstance(rg, dict) or not rg.get("id"):
                    continue
                rg_id = str(rg["id"]).strip()
                if rg_id in groups:
                    continue
                artist_ids = _credit_artist_ids(release.get("artist-credit"))
                groups[rg_id] = {
                    "id": rg_id,
                    "title": rg.get("title"),
                    "primary_type": rg.get("primary-type"),
                    "secondary_types": list(rg.get("secondary-types") or []),
                    "first_release_date": rg.get("first-release-date"),
                    "artist_ids": artist_ids,
                    "is_various": VARIOUS_ARTISTS_MBID in artist_ids,
                }
            result = list(groups.values())
            self._remember(cache_key, "rec_rgs", result)
            return result
        except (requests.RequestException, ValueError, AttributeError, TypeError) as exc:
            logger.info("MbidEnricherClient: get_recording_release_groups failed for '%s': %s", clean_id, exc)
            self._set_cached(cache_key, None)
            return []

    def get_release_group_identity(self, rg_id: str) -> dict[str, Any]:
        """Returns MusicBrainz series, label, and secondary-type names for a release group."""
        if not rg_id or not str(rg_id).strip():
            return {"series": [], "labels": [], "secondary_types": [], "complete": True}

        clean_id = str(rg_id).strip()
        cache_key = f"rg_identity:v3:{clean_id.lower()}"
        hit, cached_data = self._lookup(cache_key)
        if hit:
            if isinstance(cached_data, dict):
                return {
                    **cached_data,
                    "secondary_types": list(cached_data.get("secondary_types") or []),
                    "complete": bool(cached_data.get("complete", True)),
                }
            return {"series": [], "labels": [], "secondary_types": [], "complete": False}

        try:
            from trackseerr.mb_metadata_store import TTL_RG_LOOKUP

            rg_resp = self._request(
                f"{self.base_url}/ws/2/release-group/{clean_id}",
                params={"inc": "series-rels", "fmt": "json"},
            )
            rel_resp = self._request(
                f"{self.base_url}/ws/2/release",
                params={"release-group": clean_id, "inc": "labels", "fmt": "json", "limit": 25},
            )

            if rg_resp is not None and rg_resp.status_code == 200:
                rg_json = rg_resp.json()
                series = _parse_rg_series(rg_json)
                raw_st = rg_json.get("secondary-types") if isinstance(rg_json, dict) else None
                secondary_types = [str(t) for t in raw_st if t is not None] if isinstance(raw_st, list) else []
            else:
                series = []
                secondary_types = []
            labels = _parse_rg_labels(rel_resp.json()) if (rel_resp is not None and rel_resp.status_code == 200) else []

            transient = any(r is None or r.status_code not in (200, 404) for r in (rg_resp, rel_resp))
            if transient:
                logger.info(
                    "Release group %s identity lookup had transient status (%s, %s)",
                    clean_id,
                    rg_resp.status_code if rg_resp else "None",
                    rel_resp.status_code if rel_resp else "None",
                )
                self._set_cached(cache_key, None)
                return {"series": series, "labels": labels, "secondary_types": secondary_types, "complete": False}

            result = {"series": series, "labels": labels, "secondary_types": secondary_types, "complete": True}
            self._remember(cache_key, "rg_identity", result, ttl=TTL_RG_LOOKUP)
            return result
        except (requests.RequestException, ValueError, AttributeError, TypeError) as exc:
            logger.info("MbidEnricherClient: get_release_group_identity failed for '%s': %s", clean_id, exc)
            self._set_cached(cache_key, None)
            return {"series": [], "labels": [], "secondary_types": [], "complete": False}

    def get_release_group_summary(self, rg_id: str) -> Optional[dict[str, Any]]:
        """Title, credited artist, first release date and primary type of a release group; None when unknown."""
        clean_id = str(rg_id or "").strip()
        if not clean_id:
            return None
        if self._store is not None:
            clean_id = self._store.resolve_redirect(clean_id)
        cache_key = f"rg_summary:v1:{clean_id.lower()}"
        hit, cached = self._lookup(cache_key)
        if hit:
            return cached if isinstance(cached, dict) else None
        try:
            resp = self._request(
                f"{self.base_url}/ws/2/release-group/{clean_id}",
                params={"inc": "artist-credits", "fmt": "json"},
            )
            if resp is None or resp.status_code != 200:
                if resp is not None and resp.status_code == 404:
                    self._remember(cache_key, "rg_lookup", None)
                else:
                    self._set_cached(cache_key, None)
                return None
            data = resp.json()
        except (requests.RequestException, ValueError) as exc:
            logger.warning("MbidEnricherClient: get_release_group_summary failed for '%s': %s", clean_id, exc)
            self._set_cached(cache_key, None)
            return None
        if not isinstance(data, dict) or not data.get("id") or not data.get("title"):
            self._set_cached(cache_key, None)
            return None
        credit = data.get("artist-credit")
        artist_text, _names = _credit_text(credit)
        artist_ids = _credit_artist_ids(credit)
        result = {
            "id": str(data["id"]).strip(),
            "title": str(data["title"]).strip(),
            "artist": artist_text,
            "artist_mbid": artist_ids[0] if artist_ids else None,
            "first_release_date": data.get("first-release-date") or None,
            "primary_type": str(data.get("primary-type") or "").strip().lower() or None,
        }
        self._remember(cache_key, "rg_lookup", result)
        return result

    def resolve_release_group(self, rg_id: str) -> Optional[str]:
        """Resolves canonical release group MBID, recording redirects if updated."""
        if not rg_id or not str(rg_id).strip():
            return None

        clean_id = str(rg_id).strip()
        if self._store is not None:
            clean_id = self._store.resolve_redirect(clean_id)

        cache_key = f"rg_lookup:{clean_id.lower()}"
        hit, cached_data = self._lookup(cache_key)
        if hit:
            return cached_data

        try:
            url = f"{self.base_url}/ws/2/release-group/{clean_id}"
            params = {"fmt": "json"}
            resp = self._request(url, params=params)
            if resp is None or resp.status_code != 200:
                if resp is not None and resp.status_code == 404:
                    self._remember(cache_key, "rg_lookup", None)
                else:
                    self._set_cached(cache_key, None)
                return None

            try:
                data = resp.json()
            except ValueError as exc:
                logger.warning(
                    "MbidEnricherClient: resolve_release_group JSON decode failed for %s: %s",
                    clean_id,
                    exc,
                )
                self._set_cached(cache_key, None)
                return None

            if not isinstance(data, dict):
                self._set_cached(cache_key, None)
                return None

            resp_id = data.get("id")
            if not resp_id:
                self._set_cached(cache_key, None)
                return None

            canonical_id = str(resp_id).strip()
            if canonical_id.lower() != clean_id.lower() and self._store is not None:
                self._store.record_redirect(clean_id, canonical_id, "release_group")
                self._remember(f"rg_lookup:{canonical_id.lower()}", "rg_lookup", canonical_id)
            self._remember(cache_key, "rg_lookup", canonical_id)
            return canonical_id
        except Exception as exc:
            logger.warning("MbidEnricherClient: resolve_release_group failed for '%s': %s", clean_id, exc)
            self._set_cached(cache_key, None)
            return None

    def get_artist_discography_result(  # noqa: C901
        self, mbid: str, limit: int = 100, force: bool = False
    ) -> tuple[list[dict[str, Any]], bool]:
        """Paginates artist release groups. Returns (release_groups, complete)."""
        if not mbid or not str(mbid).strip():
            return [], False

        clean_mbid = str(mbid).strip()
        if self._store is not None:
            clean_mbid = self._store.resolve_redirect(clean_mbid)

        cache_key = f"discography:{clean_mbid.lower()}"
        hit, cached_data = self._lookup(cache_key, force=force)
        if hit and isinstance(cached_data, list):
            return cached_data, True

        page_size = max(1, min(int(limit), 100))
        all_items: list[dict[str, Any]] = []
        max_pages = 25
        page_num = 0
        complete = False

        try:
            while page_num < max_pages:
                offset = page_num * page_size
                url = f"{self.base_url}/ws/2/release-group"
                params = {"artist": clean_mbid, "limit": page_size, "offset": offset, "fmt": "json"}
                resp = self._request(url, params=params)
                if resp is None or resp.status_code != 200:
                    if page_num == 0:
                        return [], False
                    logger.warning(
                        "MbidEnricherClient: discography page failed for artist %s at offset %d (status=%s)",
                        clean_mbid,
                        offset,
                        resp.status_code if resp is not None else "None",
                    )
                    return all_items, False

                try:
                    data = resp.json()
                except Exception as exc:
                    if page_num == 0:
                        return [], False
                    logger.warning(
                        "MbidEnricherClient: discography JSON decode failed for artist %s at offset %d: %s",
                        clean_mbid,
                        offset,
                        exc,
                    )
                    return all_items, False

                if not isinstance(data, dict):
                    if page_num == 0:
                        return [], False
                    logger.warning(
                        "MbidEnricherClient: discography non-dict JSON for artist %s at offset %d",
                        clean_mbid,
                        offset,
                    )
                    return all_items, False

                release_groups = data.get("release-groups") or []
                if not isinstance(release_groups, list) or not release_groups:
                    complete = True
                    break

                for rg in release_groups:
                    if not isinstance(rg, dict):
                        continue
                    rg_id = str(rg.get("id") or "")
                    title = str(rg.get("title") or "Unknown Album")
                    primary_type = str(rg.get("primary-type") or "Album")
                    raw_secondary = rg.get("secondary-types") or []
                    secondary_types = [str(st).lower() for st in raw_secondary if st]

                    first_release_date = rg.get("first-release-date")
                    year: Optional[int] = None
                    if first_release_date:
                        date_str = str(first_release_date).strip()
                        if len(date_str) >= 4 and date_str[:4].isdigit():
                            year = int(date_str[:4])

                    pt_lower = primary_type.lower()
                    st_set = set(secondary_types)

                    if "live" in st_set:
                        album_type = "live"
                    elif bool(st_set.intersection({"compilation", "soundtrack", "remix"})):
                        album_type = "compilation"
                    elif pt_lower in ("single", "ep"):
                        album_type = pt_lower
                    else:
                        album_type = "album"

                    cover_url = (
                        f"https://coverartarchive.org/release-group/{rg_id}/front-500"
                        if rg_id
                        else None
                    )

                    all_items.append(
                        {
                            "id": rg_id,
                            "title": title,
                            "primary_type": primary_type,
                            "secondary_types": secondary_types,
                            "first_release_date": first_release_date,
                            "year": year,
                            "album_type": album_type,
                            "cover_url": cover_url,
                        }
                    )

                rg_count_raw = data.get("release-group-count")
                if rg_count_raw is not None:
                    try:
                        total_count = int(rg_count_raw)
                    except (ValueError, TypeError):
                        total_count = len(release_groups)
                else:
                    total_count = len(release_groups)

                page_num += 1
                if (page_num * page_size) >= total_count or len(release_groups) < page_size:
                    complete = True
                    break

            if not complete and page_num >= max_pages:
                logger.warning(
                    "MbidEnricherClient: discography paging hard cap (25 pages) reached for artist %s",
                    clean_mbid,
                )

            if complete:
                self._remember(cache_key, "discography", all_items)
            return all_items, complete

        except Exception as exc:
            logger.warning(
                "MbidEnricherClient: get_artist_discography failed for '%s': %s",
                clean_mbid,
                exc,
            )
            return all_items if page_num > 0 else [], False

    def get_artist_discography(
        self, mbid: str, limit: int = 100, force: bool = False
    ) -> list[dict[str, Any]]:
        """Queries the mirror for full artist release groups and categorizes release types."""
        items, _ = self.get_artist_discography_result(mbid, limit=limit, force=force)
        return items

    def get_release_group_tracks(  # noqa: C901
        self, release_group_id: str, force: bool = False
    ) -> list[dict[str, Any]]:
        """Queries MusicBrainz / BrainzMash for canonical tracks within a release group."""
        if not release_group_id or not str(release_group_id).strip():
            return []

        clean_rg_id = str(release_group_id).strip()
        if self._store is not None:
            clean_rg_id = self._store.resolve_redirect(clean_rg_id)

        cache_key = f"tracks:rg:v2:{clean_rg_id.lower()}"
        hit, cached_data = self._lookup(cache_key, force=force)
        if hit and isinstance(cached_data, list):
            return cached_data

        try:
            url = f"{self.base_url}/ws/2/release"
            params = {
                "release-group": clean_rg_id,
                "inc": "recordings+artist-credits",
                "limit": 1,
                "fmt": "json",
            }
            resp = self._request(url, params=params)
            if resp is None or resp.status_code != 200:
                if resp is not None and resp.status_code == 404:
                    self._remember(cache_key, "rg_tracks", [])
                else:
                    self._set_cached(cache_key, [])
                return []

            try:
                data = resp.json()
            except ValueError as exc:
                logger.warning(
                    "MbidEnricherClient: get_release_group_tracks JSON decode failed for %s: %s",
                    cache_key,
                    exc,
                )
                self._set_cached(cache_key, [])
                return []

            if not isinstance(data, dict):
                self._set_cached(cache_key, [])
                return []

            releases = data.get("releases") or []
            if not releases or not isinstance(releases, list):
                self._remember(cache_key, "rg_tracks", [])
                return []

            first_release = releases[0]
            if not isinstance(first_release, dict):
                self._set_cached(cache_key, [])
                return []

            media = first_release.get("media") or []
            results: list[dict[str, Any]] = []

            for medium in media:
                if not isinstance(medium, dict):
                    continue
                try:
                    disc_number = int(medium.get("position") or 1)
                except (ValueError, TypeError):
                    disc_number = 1

                tracks = medium.get("tracks") or []
                for track in tracks:
                    if not isinstance(track, dict):
                        continue
                    try:
                        track_number = int(track.get("position") or 1)
                    except (ValueError, TypeError):
                        track_number = 1

                    title = str(track.get("title") or "Unknown Track").strip()
                    length_ms = track.get("length")
                    duration_seconds: Optional[float] = None
                    if length_ms is not None:
                        try:
                            duration_seconds = round(float(length_ms) / 1000.0, 2)
                        except (ValueError, TypeError):
                            duration_seconds = None

                    rec_obj = track.get("recording")
                    mb_recording_id: Optional[str] = None
                    if isinstance(rec_obj, dict) and rec_obj.get("id"):
                        mb_recording_id = str(rec_obj["id"]).strip() or None

                    results.append(
                        {
                            "track_number": track_number,
                            "disc_number": disc_number,
                            "title": title,
                            "duration_seconds": duration_seconds,
                            "mb_recording_id": mb_recording_id,
                            "artist_credit": track.get("artist-credit")
                            or (rec_obj if isinstance(rec_obj, dict) else {}).get("artist-credit")
                            or [],
                        }
                    )

            self._remember(cache_key, "rg_tracks", results)
            return results

        except Exception as exc:
            logger.warning(
                "MbidEnricherClient: get_release_group_tracks failed for '%s': %s",
                clean_rg_id,
                exc,
            )
            self._set_cached(cache_key, [])
            return []

    def _fetch_release_page(
        self, clean_rg_id: str, offset: int, limit: int
    ) -> tuple[Optional[dict[str, Any]], bool]:
        url = f"{self.base_url}/ws/2/release"
        params = {
            "release-group": clean_rg_id,
            "inc": "recordings+media",
            "limit": limit,
            "offset": offset,
            "fmt": "json",
        }
        resp = self._request(url, params=params)
        if resp is None or resp.status_code != 200:
            return None, (resp is not None and resp.status_code == 404)
        try:
            data = resp.json()
            return (data if isinstance(data, dict) else None), False
        except ValueError:
            return None, False

    def _fetch_all_rg_releases(
        self, clean_rg_id: str, cache_key: str
    ) -> Optional[list[dict[str, Any]]]:
        offset = 0
        limit = 100
        max_releases = 300
        all_releases: list[dict[str, Any]] = []

        while offset < max_releases:
            data, is_404 = self._fetch_release_page(clean_rg_id, offset, limit)
            if data is None:
                if is_404:
                    self._remember(cache_key, "rg_releases", [])
                else:
                    self._set_cached(cache_key, [])
                return None

            raw_releases = data.get("releases") or []
            if not isinstance(raw_releases, list):
                break

            for rel in raw_releases:
                if isinstance(rel, dict):
                    parsed = _parse_compact_release(rel)
                    if parsed:
                        all_releases.append(parsed)

            offset += len(raw_releases)
            if not raw_releases or len(all_releases) >= max_releases:
                break
            # MusicBrainz caps a page by track count, so a short page is not
            # the last page; trust release-count when it is usable.
            try:
                total_count: Optional[int] = int(data.get("release-count"))
            except (ValueError, TypeError):
                total_count = None
            if total_count is None:
                if len(raw_releases) < limit:
                    break
            elif offset >= total_count:
                break

        return all_releases[:max_releases]

    def get_release_group_releases(
        self, release_group_id: str, force: bool = False
    ) -> list[dict[str, Any]]:
        """Queries MusicBrainz / BrainzMash for all releases within a release group."""
        if not release_group_id or not str(release_group_id).strip():
            return []

        clean_rg_id = str(release_group_id).strip()
        if self._store is not None:
            clean_rg_id = self._store.resolve_redirect(clean_rg_id)

        cache_key = f"releases:rg:v3:{clean_rg_id.lower()}"
        hit, cached_data = self._lookup(cache_key, force=force)
        if hit and isinstance(cached_data, list):
            return cached_data

        try:
            all_releases = self._fetch_all_rg_releases(clean_rg_id, cache_key)
            if all_releases is not None:
                self._remember(cache_key, "rg_releases", all_releases)
                return all_releases
            return []
        except Exception as exc:
            logger.warning(
                "MbidEnricherClient: get_release_group_releases failed for '%s': %s",
                clean_rg_id,
                exc,
            )
            self._set_cached(cache_key, [])
            return []


def _parse_release_track(trk: dict[str, Any]) -> dict[str, Any]:
    try:
        trk_pos = int(trk.get("position") or 1)
    except (ValueError, TypeError):
        trk_pos = 1
    trk_num = str(trk.get("number") if trk.get("number") is not None else trk_pos)
    trk_title = str(trk.get("title") or "").strip()
    rec_obj = trk.get("recording")
    rec_id: Optional[str] = None
    if isinstance(rec_obj, dict) and rec_obj.get("id"):
        rec_id = str(rec_obj["id"]).strip() or None
    length_ms = trk.get("length")
    trk_len: Optional[int] = None
    if length_ms is not None:
        try:
            trk_len = int(length_ms)
        except (ValueError, TypeError):
            trk_len = None
    return {
        "position": trk_pos,
        "number": trk_num,
        "title": trk_title,
        "recording_id": rec_id,
        "length": trk_len,
    }


def _parse_release_media(raw_media: list[dict[str, Any]]) -> list[dict[str, Any]]:
    media_list: list[dict[str, Any]] = []
    for medium in raw_media:
        if not isinstance(medium, dict):
            continue
        try:
            med_pos = int(medium.get("position") or 1)
        except (ValueError, TypeError):
            med_pos = 1
        raw_tracks = medium.get("tracks") or []
        track_items = [
            _parse_release_track(t) for t in raw_tracks if isinstance(t, dict)
        ]
        raw_fmt = medium.get("format")
        med_fmt = str(raw_fmt).strip() if raw_fmt else None
        media_list.append({"position": med_pos, "format": med_fmt or None, "tracks": track_items})
    return media_list


def _parse_compact_release(rel: dict[str, Any]) -> Optional[dict[str, Any]]:
    rel_id = str(rel.get("id") or "").strip()
    if not rel_id:
        return None
    title = str(rel.get("title") or "").strip()
    status = str(rel["status"]).strip() if rel.get("status") is not None else None
    date = str(rel["date"]).strip() if rel.get("date") is not None else None
    country = str(rel["country"]).strip() if rel.get("country") is not None else None
    media = _parse_release_media(rel.get("media") or [])
    raw_tc = rel.get("track-count")
    if raw_tc is not None:
        try:
            track_count = int(raw_tc)
        except (ValueError, TypeError):
            track_count = sum(len(m["tracks"]) for m in media)
    else:
        track_count = sum(len(m["tracks"]) for m in media)
    return {
        "id": rel_id,
        "title": title,
        "status": status,
        "date": date,
        "country": country,
        "track_count": track_count,
        "media": media,
    }

