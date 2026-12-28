"""Zero-key music discovery client wrapping iTunes and Deezer public APIs with TTL caching."""

from collections import deque
import concurrent.futures
import contextvars
import copy
import logging
import sqlite3
import threading
import time
from typing import TYPE_CHECKING, Any, Optional
import urllib.parse

import requests

from trackseerr import fallback_sources
from trackseerr.clients import discovery_mb_search
from trackseerr.album_years import normalize_release_date
from trackseerr.models import DiscoveryItem
from trackseerr.track_counts import positive_int
from trackseerr.storage_common import clean_library_name
from trackseerr.system_paths import is_system_folder_name

if TYPE_CHECKING:
    from trackseerr.mb_metadata_store import MbMetadataStore

logger = logging.getLogger(__name__)

_DEEZER_PACER_LOCK = threading.Lock()
_DEEZER_REQUEST_TIMESTAMPS: deque[float] = deque()
_DEEZER_MAX_REQUESTS_PER_WINDOW = 40
_DEEZER_WINDOW_SECONDS = 5.0

_LB_FRESH_URL = "https://api.listenbrainz.org/1/explore/fresh-releases/"
_LB_CACHE_TTL_SECONDS = 3 * 3600.0
_LB_TRENDING_KEY = "lb:trending:v2"
_LB_TRENDING_POOL = 200
_LB_NEW_RELEASES_KEY = "lb:new_releases:v1"
_CAA_RELEASE_URL = "https://coverartarchive.org/release"


def _caa_cover(entry: dict[str, Any]) -> Optional[str]:
    """Cover Art Archive thumbnail for a ListenBrainz row's ``caa_release_mbid`` (and ``caa_id`` when present)."""
    release_mbid = str(entry.get("caa_release_mbid") or "").strip()
    if not release_mbid:
        return None
    caa_id = entry.get("caa_id")
    if isinstance(caa_id, int) and not isinstance(caa_id, bool):
        return f"{_CAA_RELEASE_URL}/{release_mbid}/{caa_id}-250.jpg"
    return f"{_CAA_RELEASE_URL}/{release_mbid}/front-250"


def _lb_nocover(entry: dict[str, Any]) -> bool:
    """True when the row has no usable ``caa_id`` (a ``front-250`` URL may 404, so a cover fallback may fill it)."""
    caa_id = entry.get("caa_id")
    return not isinstance(caa_id, int) or isinstance(caa_id, bool)


def _lb_artist_ref(entry: dict[str, Any]) -> Optional[str]:
    mbids = entry.get("artist_mbids")
    if isinstance(mbids, list) and mbids and str(mbids[0]).strip():
        return f"musicbrainz:artist:{str(mbids[0]).strip()}"
    return None


def _lb_listens(entry: dict[str, Any]) -> int:
    try:
        return int(entry.get("listen_count") or 0)
    except (TypeError, ValueError):
        return 0


def _reset_deezer_pacer() -> None:
    """Resets process-wide sliding-window pacer timestamps (for testing)."""
    with _DEEZER_PACER_LOCK:
        _DEEZER_REQUEST_TIMESTAMPS.clear()


def _pace_deezer_request() -> None:
    """Enforces process-wide limit of at most 40 requests per 5-second sliding window."""
    while True:
        with _DEEZER_PACER_LOCK:
            now = time.monotonic()
            cutoff = now - _DEEZER_WINDOW_SECONDS
            while _DEEZER_REQUEST_TIMESTAMPS and _DEEZER_REQUEST_TIMESTAMPS[0] <= cutoff:
                _DEEZER_REQUEST_TIMESTAMPS.popleft()

            if len(_DEEZER_REQUEST_TIMESTAMPS) < _DEEZER_MAX_REQUESTS_PER_WINDOW:
                _DEEZER_REQUEST_TIMESTAMPS.append(now)
                return

            oldest = _DEEZER_REQUEST_TIMESTAMPS[0]
            sleep_duration = (oldest + _DEEZER_WINDOW_SECONDS) - now

        if sleep_duration > 0:
            time.sleep(sleep_duration)


def _is_deezer_quota(resp: requests.Response) -> bool:
    """Detects Deezer quota limit (HTTP 429 or 200 with error code 4)."""
    if resp.status_code == 429:
        return True
    if resp.status_code == 200:
        try:
            body = resp.json()
            if isinstance(body, dict):
                err = body.get("error")
                if isinstance(err, dict) and err.get("code") == 4:
                    return True
        except (ValueError, TypeError):
            pass
    return False


def _deezer_artist_ref(artist_obj: Any) -> Optional[str]:
    """``deezer:artist:<n>`` for a Deezer API artist object carrying an id, else None."""
    if isinstance(artist_obj, dict) and artist_obj.get("id"):
        return f"deezer:artist:{artist_obj['id']}"
    return None


class DiscoveryUpstreamError(Exception):
    """Raised when a keyless discovery provider could not be reached (distinct from 'not found')."""


def _deezer_album_ref(album_obj: Any) -> Optional[str]:
    """``deezer:album:<n>`` for a Deezer API album object carrying an id, else None."""
    if isinstance(album_obj, dict) and album_obj.get("id"):
        return f"deezer:album:{album_obj['id']}"
    return None


class DiscoveryClient:
    """Thread-safe zero-key client for querying public trending, new release, and search APIs."""

    def __init__(
        self,
        ttl_seconds: float = 900.0,
        timeout: float = 5.0,
        store: Optional["MbMetadataStore"] = None,
        db: Optional[Any] = None,
    ) -> None:
        self._db = db  # read by the Deezer/iTunes fallback switches; None means "always allowed"
        self.ttl_seconds = float(ttl_seconds)
        self.timeout = float(timeout)
        self._store = store
        self._cache: dict[str, tuple[float, Any]] = {}
        self._lock = threading.Lock()
        self._network_requests: int = 0
        self._mb_inflight: dict[tuple[str, str, int], concurrent.futures.Future] = {}
        self._mb_pool: Optional[concurrent.futures.ThreadPoolExecutor] = None
        self._cache_hits: int = 0
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": "TrackSeerr/1.0 (ZeroKey Music Discovery; https://github.com/trackseerr)",
                "Accept": "application/json",
            }
        )

    def stats(self) -> dict[str, int]:
        """Returns thread-safe network request and cache hit counters."""
        with self._lock:
            return {
                "network_requests": self._network_requests,
                "cache_hits": self._cache_hits,
            }

    def _get_cached(self, key: str) -> Optional[Any]:
        with self._lock:
            entry = self._cache.get(key)
            if entry:
                timestamp, data = entry
                if time.time() - timestamp < self.ttl_seconds:
                    self._cache_hits += 1
                    return copy.deepcopy(data)
                del self._cache[key]
        return None

    def _set_cached(self, key: str, data: Any) -> None:
        with self._lock:
            self._cache[key] = (time.time(), copy.deepcopy(data))

    def _lookup_l2(self, cache_key: str) -> tuple[bool, Any]:
        """Looks up in persistent L2 store. Increments cache_hits on hit."""
        if self._store is None:
            return False, None
        l2_key = f"dz:{cache_key}"
        hit, data = self._store.get(l2_key)
        if hit and data is not None:
            self._set_cached(cache_key, data)
            with self._lock:
                self._cache_hits += 1
            return True, copy.deepcopy(data)
        return False, None

    def _persist_l2(self, cache_key: str, kind: str, data: Any, ttl_seconds: float) -> None:
        """Persists successful data to L2 store with jittered TTL."""
        if self._store is None or data is None:
            return
        if isinstance(data, dict) and "error" in data:
            return
        from trackseerr.mb_metadata_store import ttl_with_jitter
        l2_key = f"dz:{cache_key}"
        self._store.put(l2_key, kind, data, ttl_with_jitter(ttl_seconds))

    def _deezer_get(self, url: str, **kwargs: Any) -> Optional[requests.Response]:
        """Paced, quota-aware GET request to Deezer API with one retry on rate limit."""
        if not fallback_sources.deezer_enabled(self._db):
            logger.debug("Deezer fallback is off; skipping %s", url)
            return None
        kwargs.setdefault("timeout", self.timeout)

        for attempt in range(2):
            _pace_deezer_request()
            try:
                with self._lock:
                    self._network_requests += 1
                resp = self.session.get(url, **kwargs)
            except requests.RequestException as exc:
                logger.warning("Deezer GET failed for %s (attempt %d/2): %s", url, attempt + 1, exc)
                return None
            except Exception as exc:
                logger.warning("Deezer GET unexpected error for %s: %s", url, exc)
                return None

            if _is_deezer_quota(resp):
                if attempt == 0:
                    time.sleep(5.0)
                    continue
                logger.warning("Deezer quota still exceeded for %s after retry (status=%s)", url, resp.status_code)
                return resp

            return resp

        return None

    def clear_cache(self) -> None:
        with self._lock:
            self._cache.clear()

    # -------------------------------------------------------------------------
    # Public Methods
    # -------------------------------------------------------------------------

    def get_trending(self, limit: int = 25) -> list[dict[str, Any]]:
        """Top trending tracks and albums from ListenBrainz sitewide charts; Deezer then iTunes only as fallbacks."""
        cache_key = f"trending:{limit}"
        cached = self._get_cached(cache_key)
        if cached is not None:
            return cached

        items = self._listenbrainz_trending()
        if items:
            # Deep pool regardless of the row size: chart_personal caps per artist, re-ranks and cuts to size.
            deduped = self._deduplicate_items(items, limit=_LB_TRENDING_POOL)
        else:
            deduped = self._deduplicate_items(self._fallback_trending(limit), limit=limit)
        self._set_cached(cache_key, deduped)
        return deduped

    def _fallback_trending(self, limit: int) -> list[dict[str, Any]]:
        """Deezer charts, then the iTunes top albums RSS when Deezer returns nothing."""
        items: list[dict[str, Any]] = []

        # 1. Attempt Deezer Charts
        try:
            # Query trending tracks
            track_url = f"https://api.deezer.com/chart/0/tracks?limit={max(10, limit)}"
            resp = self._deezer_get(track_url)
            if resp is not None and resp.status_code == 200:
                data = resp.json()
                for t in data.get("data", []):
                    art = t.get("artist", {}) if isinstance(t.get("artist"), dict) else {}
                    alb = t.get("album", {}) if isinstance(t.get("album"), dict) else {}
                    cover = alb.get("cover_big") or alb.get("cover_medium") or ""
                    items.append(
                        DiscoveryItem(
                            id=f"deezer:track:{t.get('id')}",
                            item_type="track",
                            title=str(t.get("title", "")).strip(),
                            artist=str(art.get("name", "")).strip() or "Unknown Artist",
                            album=str(alb.get("title", "")).strip() or None,
                            cover_url=cover or None,
                            preview_url=t.get("preview") or None,
                            release_date=normalize_release_date(t.get("release_date")),
                            artist_discovery_id=_deezer_artist_ref(art),
                        album_discovery_id=_deezer_album_ref(alb),
                        ).to_dict()
                    )

            # Query trending albums
            album_url = f"https://api.deezer.com/chart/0/albums?limit={max(10, limit)}"
            resp_alb = self._deezer_get(album_url)
            if resp_alb is not None and resp_alb.status_code == 200:
                data_alb = resp_alb.json()
                for a in data_alb.get("data", []):
                    art = a.get("artist", {}) if isinstance(a.get("artist"), dict) else {}
                    cover = a.get("cover_big") or a.get("cover_medium") or ""
                    items.append(
                        DiscoveryItem(
                            id=f"deezer:album:{a.get('id')}",
                            item_type="album",
                            title=str(a.get("title", "")).strip(),
                            artist=str(art.get("name", "")).strip() or "Unknown Artist",
                            album=str(a.get("title", "")).strip(),
                            cover_url=cover or None,
                            preview_url=None,
                            release_date=normalize_release_date(a.get("release_date")),
                            artist_discovery_id=_deezer_artist_ref(art),
                        ).to_dict()
                    )
        except Exception as e:
            logger.warning("Deezer trending charts query failed: %s; falling back to iTunes RSS", e)

        # 2. Fallback to iTunes Top Albums RSS if Deezer returned empty
        if not items:
            items = self._fetch_itunes_top_albums(limit=limit)
        return items

    def get_new_releases(self, limit: int = 25) -> list[dict[str, Any]]:
        """Albums released in the last 14 days from ListenBrainz (the whole pool, most listened first); iTunes then Deezer as fallbacks."""
        cache_key = f"new_releases:{limit}"
        cached = self._get_cached(cache_key)
        if cached is not None:
            return cached

        items = self._listenbrainz_new_releases()
        if items:
            # The whole fresh pool: chart_personal filters and ranks it, then cuts it to the row size.
            self._set_cached(cache_key, items)
            return items

        # Fallback 1: iTunes Top Albums / New Releases RSS
        items = self._fetch_itunes_top_albums(limit=limit)

        # Fallback 2: Deezer Chart Albums
        if not items:
            try:
                album_url = f"https://api.deezer.com/chart/0/albums?limit={limit}"
                resp = self._deezer_get(album_url)
                if resp is not None and resp.status_code == 200:
                    data = resp.json()
                    for a in data.get("data", []):
                        art = a.get("artist", {}) if isinstance(a.get("artist"), dict) else {}
                        cover = a.get("cover_big") or a.get("cover_medium") or ""
                        items.append(
                            DiscoveryItem(
                                id=f"deezer:album:{a.get('id')}",
                                item_type="album",
                                title=str(a.get("title", "")).strip(),
                                artist=str(art.get("name", "")).strip() or "Unknown Artist",
                                album=str(a.get("title", "")).strip(),
                                cover_url=cover or None,
                                preview_url=None,
                                release_date=normalize_release_date(a.get("release_date")),
                                artist_discovery_id=_deezer_artist_ref(art),
                            ).to_dict()
                        )
            except Exception as e:
                logger.warning("Deezer fallback albums query failed: %s", e)

        deduped = self._deduplicate_items(items, limit=limit)
        self._set_cached(cache_key, deduped)
        return deduped

    # -------------------------------------------------------------------------
    # ListenBrainz-first charts and new releases
    # -------------------------------------------------------------------------

    def _lb_sitewide(self, kind: str) -> list[dict[str, Any]]:
        """ListenBrainz sitewide weekly chart rows (``recordings`` or ``release_groups``); [] while cooling down."""
        from trackseerr import listenbrainz_auth
        from trackseerr.discover_charts import fetch_sitewide

        if listenbrainz_auth.cooling_down():
            return []
        return fetch_sitewide(kind, db=getattr(self._store, "db", None))

    def _lb_fresh_releases(self) -> list[dict[str, Any]]:
        """Raw ListenBrainz fresh-release rows for the past 14 days; [] on any failure or while cooling down."""
        from trackseerr import listenbrainz_auth

        if listenbrainz_auth.cooling_down():
            return []
        headers: dict[str, str] = {}
        db = getattr(self._store, "db", None)
        if db is not None:
            headers = listenbrainz_auth.service_headers(db)
        try:
            with self._lock:
                self._network_requests += 1
            resp = self.session.get(
                _LB_FRESH_URL,
                params={"days": 14, "sort": "release_date", "past": "true", "future": "false"},
                headers=headers,
                timeout=max(self.timeout, 15.0),
            )
        except requests.RequestException as exc:
            logger.warning("ListenBrainz fresh releases request failed: %s", exc)
            return []
        if resp.status_code != 200:
            listenbrainz_auth.note_failure(resp.status_code)
            logger.warning("ListenBrainz fresh releases returned HTTP %s", resp.status_code)
            return []
        try:
            data = resp.json()
        except ValueError as exc:
            logger.warning("ListenBrainz fresh releases returned invalid JSON: %s", exc)
            return []
        payload = data.get("payload") if isinstance(data, dict) else None
        releases = payload.get("releases") if isinstance(payload, dict) else None
        return [r for r in releases if isinstance(r, dict)] if isinstance(releases, list) else []

    def _lb_store_get(self, key: str) -> Optional[list[dict[str, Any]]]:
        if self._store is None:
            return None
        hit, data = self._store.get(key)
        return data if hit and isinstance(data, list) and data else None

    def _lb_store_put(self, key: str, kind: str, items: list[dict[str, Any]]) -> None:
        if self._store is not None and items:
            self._store.put(key, kind, items, _LB_CACHE_TTL_SECONDS)

    def _listenbrainz_trending(self) -> list[dict[str, Any]]:
        """Trending cards (recordings and release groups, alternating) built from the ListenBrainz sitewide charts."""
        cached = self._lb_store_get(_LB_TRENDING_KEY)
        if cached is not None:
            return cached
        tracks: list[dict[str, Any]] = []
        for entry in self._lb_sitewide("recordings"):
            mbid = str(entry.get("recording_mbid") or "").strip()
            title = str(entry.get("track_name") or "").strip()
            if not mbid or not title:
                continue
            album = str(entry.get("release_name") or "").strip() or None
            card = (
                DiscoveryItem(
                    id=f"musicbrainz:recording:{mbid}",
                    item_type="track",
                    title=title,
                    artist=str(entry.get("artist_name") or "").strip() or "Unknown Artist",
                    album=album,
                    cover_url=_caa_cover(entry),
                    artist_discovery_id=_lb_artist_ref(entry),
                ).to_dict()
            )
            card["_lb_nocover"] = _lb_nocover(entry)
            tracks.append(card)
        albums: list[dict[str, Any]] = []
        for entry in self._lb_sitewide("release_groups"):
            mbid = str(entry.get("release_group_mbid") or "").strip()
            title = str(entry.get("release_group_name") or "").strip()
            if not mbid or not title:
                continue
            card = (
                DiscoveryItem(
                    id=f"musicbrainz:release-group:{mbid}",
                    item_type="album",
                    title=title,
                    artist=str(entry.get("artist_name") or "").strip() or "Unknown Artist",
                    album=title,
                    cover_url=_caa_cover(entry),
                    artist_discovery_id=_lb_artist_ref(entry),
                ).to_dict()
            )
            card["_lb_nocover"] = _lb_nocover(entry)
            albums.append(card)
        items: list[dict[str, Any]] = []
        for idx in range(max(len(tracks), len(albums))):
            if idx < len(tracks):
                items.append(tracks[idx])
            if idx < len(albums):
                items.append(albums[idx])
        self._lb_store_put(_LB_TRENDING_KEY, "lb_trending", items)
        return items

    def _listenbrainz_new_releases(self) -> list[dict[str, Any]]:
        """Fresh albums and EPs first, then other releases; each group most listened first, then newest."""
        cached = self._lb_store_get(_LB_NEW_RELEASES_KEY)
        if cached is not None:
            return cached
        rows = self._lb_fresh_releases()
        best: dict[str, dict[str, Any]] = {}
        for row in rows:
            mbid = str(row.get("release_group_mbid") or "").strip()
            title = str(row.get("release_name") or "").strip()
            if not mbid or not title:
                continue
            known = best.get(mbid)
            if known is None or _lb_listens(row) > _lb_listens(known):
                best[mbid] = row

        def sort_key(row: dict[str, Any]) -> tuple[int, int]:
            primary = str(row.get("release_group_primary_type") or "")
            return (0 if primary in ("Album", "EP") else 1, -_lb_listens(row))

        # Stable two-pass sort: newest first, then Albums/EPs first and most listened first within that.
        by_date = sorted(best.values(), key=lambda row: str(row.get("release_date") or ""), reverse=True)
        items: list[dict[str, Any]] = []
        for row in sorted(by_date, key=sort_key):
            title = str(row.get("release_name") or "").strip()
            card = (
                DiscoveryItem(
                    id=f"musicbrainz:release-group:{str(row.get('release_group_mbid')).strip()}",
                    item_type="album",
                    title=title,
                    artist=str(row.get("artist_credit_name") or "").strip() or "Unknown Artist",
                    album=title,
                    cover_url=_caa_cover(row),
                    release_date=normalize_release_date(row.get("release_date")),
                    artist_discovery_id=_lb_artist_ref(row),
                ).to_dict()
            )
            # Private ranking hints for chart_personal (stripped before the card leaves the API).
            tags = row.get("release_tags")
            card["_lb_listens"] = _lb_listens(row)
            card["_lb_nocover"] = _lb_nocover(row)
            card["_lb_type"] = str(row.get("release_group_primary_type") or "")
            secondary = row.get("release_group_secondary_type")
            if isinstance(secondary, str):
                secondary = [secondary]
            card["_lb_secondary"] = [str(t) for t in secondary] if isinstance(secondary, list) else []
            card["_lb_tags"] = [str(t) for t in tags if str(t).strip()] if isinstance(tags, list) else []
            items.append(card)
        self._lb_store_put(_LB_NEW_RELEASES_KEY, "lb_new_releases", items)
        return items

    @staticmethod
    def _cover_key(artist: str, title: str) -> str:
        return f"deezer_cover:v1:{artist.casefold()}:{title.casefold()}"

    def cached_deezer_cover(self, artist: str, title: str) -> tuple[bool, Optional[str]]:
        """Cache-only Deezer cover read for request paths: ``(known, cover)``; never makes a network call."""
        if not fallback_sources.deezer_enabled(self._db):
            return True, None
        key = self._cover_key(artist, title)
        if self._store is not None:
            hit, data = self._store.get(key)
            if hit and isinstance(data, str):
                return True, data or None
            return False, None
        cached = self._get_cached(key)
        return (True, cached or None) if cached is not None else (False, None)

    def warm_deezer_covers(self, pairs: list[tuple[str, str]], limit: int = 10) -> bool:
        """Start one background thread that resolves up to ``limit`` covers; False if one is already running."""
        todo = pairs[:limit]
        if not todo or not fallback_sources.deezer_enabled(self._db):
            return False
        with self._lock:
            if getattr(self, "_cover_warming", False):
                return False
            self._cover_warming = True

        def run() -> None:
            try:
                for artist, title in todo:
                    try:
                        self.deezer_cover(artist, title)
                    except (requests.RequestException, ValueError, sqlite3.Error) as exc:
                        logger.warning("Deezer cover warm failed for '%s - %s': %s", artist, title, exc)
            finally:
                with self._lock:
                    self._cover_warming = False

        try:
            threading.Thread(target=run, name="deezer-cover-warm", daemon=True).start()
        except RuntimeError as exc:
            logger.warning("Failed to start Deezer cover warmer: %s", exc)
            with self._lock:
                self._cover_warming = False
            return False
        return True

    def deezer_cover(self, artist: str, title: str) -> Optional[str]:
        """Album cover from a Deezer album search (network on a miss; cached 7 days, misses 1 day). Not for request paths."""
        from trackseerr.lidarr_release import titles_match

        if not fallback_sources.deezer_enabled(self._db):
            return None
        known, cached = self.cached_deezer_cover(artist, title)
        if known:
            return cached
        key = self._cover_key(artist, title)
        cover = ""
        for hit in self._search_deezer(f"{artist} {title}", "album", limit=5):
            if hit.get("cover_url") and titles_match(hit.get("title"), title):
                cover = str(hit["cover_url"])
                break
        if self._store is not None:
            self._store.put(key, "deezer_cover", cover, 7 * 86400 if cover else 86400)
        else:
            self._set_cached(key, cover)
        return cover or None

    def search(self, query: str, item_type: str = "all", limit: int = 25) -> list[dict[str, Any]]:
        """Discover search: MusicBrainz leads for artists and albums; Deezer/iTunes are blended in only when it is weak."""
        clean_q = (query or "").strip()
        if not clean_q:
            return []

        clean_type = (item_type or "all").lower().strip()
        cache_key = f"search:{clean_q}:{clean_type}:{limit}"
        cached = self._get_cached(cache_key)
        if cached is not None:
            return cached

        deduped, cacheable = self._musicbrainz_first_search(clean_q, clean_type, limit)
        if deduped is None:
            deduped = self._deduplicate_items(self._provider_search(clean_q, clean_type, limit), limit=limit)
        if cacheable and not (clean_type == "artist" and not deduped):
            self._set_cached(cache_key, deduped)
        return deduped

    def _mb_future(self, query: str, kind: str, limit: int) -> concurrent.futures.Future:
        """The in-flight MusicBrainz search for this query (single flight), started in the background if none runs."""
        key = (kind, clean_library_name(query), limit)
        with self._lock:
            future = self._mb_inflight.get(key)
            if future is not None:
                return future
            if self._mb_pool is None:
                self._mb_pool = concurrent.futures.ThreadPoolExecutor(max_workers=6, thread_name_prefix="mb-search")
            future = self._mb_pool.submit(
                contextvars.copy_context().run, discovery_mb_search.musicbrainz_results, self, query, kind, limit
            )
            self._mb_inflight[key] = future
        future.add_done_callback(lambda _f, k=key: self._mb_forget(k))
        return future

    def _mb_forget(self, key: tuple[str, str, int]) -> None:
        with self._lock:
            self._mb_inflight.pop(key, None)

    def _musicbrainz_first_search(
        self, query: str, item_type: str, limit: int
    ) -> tuple[Optional[list[dict[str, Any]]], bool]:
        """``(cards, cacheable)``; cards is None when MusicBrainz is not used (the caller runs Deezer/iTunes alone).

        MusicBrainz runs in the background while Deezer/iTunes (when enabled) answer at once. MusicBrainz gets 2 s
        with a fallback, 6 s without; a slower one is left to finish into the metadata cache for the next search and
        this answer is not cached. ``all`` asks for albums and songs."""
        if self._store is None or not discovery_mb_search.uses_musicbrainz(item_type):
            return None, True
        kinds = ["album", "track"] if item_type == "all" else [item_type]
        has_fallback = fallback_sources.deezer_enabled(self._db) or fallback_sources.itunes_enabled(self._db)
        budget = discovery_mb_search.MB_BUDGET_WITH_FALLBACK if has_fallback else discovery_mb_search.MB_BUDGET_MB_ONLY
        started = time.monotonic()
        futures = {kind: self._mb_future(query, kind, limit) for kind in kinds}
        provider: list[dict[str, Any]] = []
        if has_fallback:
            provider = self._deduplicate_items(self._provider_search(query, item_type, limit), limit=10_000)
        answers: dict[str, Optional[tuple[list[tuple[float, dict[str, Any]]], int]]] = {}
        for kind, future in futures.items():
            try:
                answers[kind] = future.result(timeout=max(0.0, budget - (time.monotonic() - started)))
            except concurrent.futures.TimeoutError:
                logger.info(
                    "Discover search: MusicBrainz still working after %.1fs for %r; answering without it", budget, query
                )
                merged = discovery_mb_search.merge([], discovery_mb_search.score_legacy(provider, query), limit)
                return merged, False
            except (OSError, sqlite3.Error, RuntimeError, KeyError, TypeError, ValueError) as exc:
                logger.warning("Discover search: MusicBrainz %s search failed for %r: %s", kind, query, exc)
                answers[kind] = None
        if all(answer is None for answer in answers.values()):
            return self._deduplicate_items(provider, limit=limit), False
        return self._blend_musicbrainz(answers, provider, query, item_type, limit)

    @staticmethod
    def _blend_musicbrainz(
        answers: dict[str, Optional[tuple[list[tuple[float, dict[str, Any]]], int]]],
        provider: list[dict[str, Any]],
        query: str,
        item_type: str,
        limit: int,
    ) -> tuple[list[dict[str, Any]], bool]:
        """Merge the MusicBrainz cards with the Deezer/iTunes ones that are still needed (a weak or silent kind)."""
        mb_scored: list[tuple[float, dict[str, Any]]] = []
        weak: dict[str, bool] = {}
        for kind, answer in answers.items():
            if answer is None:
                weak[kind] = True
                continue
            mb_scored.extend(answer[0])
            weak[kind] = discovery_mb_search.is_weak(len(answer[0]), answer[1])
        if item_type == "all":
            provider = [
                it for it in provider if weak["track" if it.get("item_type") == "track" else "album"]
            ]
        elif not weak[item_type]:
            provider = []
        cacheable = all(answer is not None for answer in answers.values())
        return discovery_mb_search.merge(mb_scored, discovery_mb_search.score_legacy(provider, query), limit), cacheable

    def _provider_search(self, query: str, item_type: str, limit: int) -> list[dict[str, Any]]:
        """Runs the Deezer and iTunes searches side by side (each is skipped when its fallback switch is off)."""
        items: list[dict[str, Any]] = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
            future_deezer = executor.submit(self._search_deezer, query, item_type, limit)
            future_itunes = executor.submit(self._search_itunes, query, item_type, limit)

            done, not_done = concurrent.futures.wait(
                [future_deezer, future_itunes], timeout=self.timeout
            )
            for future in done:
                try:
                    res = future.result()
                    if res and isinstance(res, list):
                        items.extend(res)
                except Exception as exc:
                    logger.warning("DiscoveryClient search worker failed: %s", exc)

            for future in not_done:
                logger.warning("DiscoveryClient search worker timed out after %ss", self.timeout)
                future.cancel()
        return items

    def search_artist(self, artist_name: str) -> Optional[dict[str, Any]]:
        """Queries Deezer public search API to resolve canonical artist metadata and ID."""
        clean_name = (artist_name or "").strip()
        if not clean_name:
            return None
        if is_system_folder_name(clean_name):
            logger.info("DiscoveryClient: skipping artist search for system/trash folder name %r", clean_name)
            return None

        cache_key = f"artist_search:{clean_name.lower()}"
        cached = self._get_cached(cache_key)
        if cached is not None:
            return cached
        hit, l2_data = self._lookup_l2(cache_key)
        if hit:
            return l2_data

        try:
            encoded_q = urllib.parse.quote(clean_name)
            url = f"https://api.deezer.com/search/artist?q={encoded_q}&limit=5"
            resp = self._deezer_get(url)
            if resp is not None and resp.status_code == 200:
                data = resp.json()
                if not (isinstance(data, dict) and "error" in data):
                    artists = data.get("data", []) if isinstance(data, dict) else []
                    for art in artists:
                        if not isinstance(art, dict):
                            continue
                        art_id = art.get("id")
                        name = str(art.get("name", "")).strip()
                        if art_id and (name.lower() == clean_name.lower() or clean_name.lower() in name.lower()):
                            result = {
                                "id": f"deezer:artist:{art_id}",
                                "name": name,
                                "image_url": art.get("picture_xl") or art.get("picture_big") or art.get("picture_medium") or art.get("picture"),
                                "banner_url": art.get("picture_xl") or art.get("picture_big"),
                            }
                            self._set_cached(cache_key, result)
                            from trackseerr.mb_metadata_store import TTL_DEEZER_ARTIST
                            self._persist_l2(cache_key, "deezer_artist_search", result, TTL_DEEZER_ARTIST)
                            return result
                    if artists and isinstance(artists[0], dict):
                        first = artists[0]
                        art_id = first.get("id")
                        if art_id:
                            result = {
                                "id": f"deezer:artist:{art_id}",
                                "name": str(first.get("name", "")).strip(),
                                "image_url": first.get("picture_xl") or first.get("picture_big") or first.get("picture_medium") or first.get("picture"),
                                "banner_url": first.get("picture_xl") or first.get("picture_big"),
                            }
                            self._set_cached(cache_key, result)
                            from trackseerr.mb_metadata_store import TTL_DEEZER_ARTIST
                            self._persist_l2(cache_key, "deezer_artist_search", result, TTL_DEEZER_ARTIST)
                            return result
        except Exception as exc:
            logger.warning("DiscoveryClient search_artist error for '%s': %s", clean_name, exc)

        return None

    @staticmethod
    def _numeric_artist_id(deezer_artist_id: Any) -> str:
        """Accepts ``deezer:artist:123``, ``123`` or an int and returns the bare numeric id ('' when invalid)."""
        raw = str(deezer_artist_id or "").strip()
        num = raw.rsplit(":", 1)[-1]
        return num if num.isdigit() else ""

    def get_related_artists(self, deezer_artist_id: Any, limit: int = 20) -> list[dict[str, Any]]:
        """Keyless Deezer ``/artist/{id}/related``; returns ``[{id, name, picture}]`` (id is the numeric Deezer id)."""
        num_id = self._numeric_artist_id(deezer_artist_id)
        if not num_id:
            return []
        cache_key = f"related_artists:v2:{num_id}:{limit}"
        cached = self._get_cached(cache_key)
        if cached is not None:
            return cached
        hit, l2_data = self._lookup_l2(cache_key)
        if hit:
            return l2_data

        try:
            resp = self._deezer_get(
                f"https://api.deezer.com/artist/{num_id}/related?limit={int(limit)}"
            )
            if resp is None or resp.status_code != 200:
                logger.warning("Deezer related artists for %s returned HTTP %s", num_id, resp.status_code if resp is not None else "None")
                return []
            data = resp.json()
            if isinstance(data, dict) and "error" in data:
                return []
        except (requests.RequestException, ValueError) as exc:
            logger.warning("Deezer related artists query failed for %s: %s", num_id, exc)
            return []

        results: list[dict[str, Any]] = []
        for art in data.get("data", []) if isinstance(data, dict) else []:
            if not isinstance(art, dict) or not art.get("id"):
                continue
            name = str(art.get("name", "")).strip()
            if name:
                picture = art.get("picture_xl") or art.get("picture_big") or art.get("picture_medium") or None
                results.append({"id": str(art["id"]), "name": name, "picture": picture})
        results = results[: max(0, int(limit))]
        self._set_cached(cache_key, results)
        from trackseerr.mb_metadata_store import TTL_DEEZER_TOP
        self._persist_l2(cache_key, "deezer_artist_top", results, TTL_DEEZER_TOP)
        return results

    def get_chart_artists(self, limit: int = 10) -> list[dict[str, Any]]:
        """Keyless Deezer ``/chart/0/artists``; returns ``[{id, name, picture}]`` (picture is '' when absent)."""
        cache_key = f"chart_artists:v1:{limit}"
        cached = self._get_cached(cache_key)
        if cached is not None:
            return cached
        hit, l2_data = self._lookup_l2(cache_key)
        if hit:
            return l2_data

        try:
            resp = self._deezer_get(f"https://api.deezer.com/chart/0/artists?limit={int(limit)}")
            if resp is None or resp.status_code != 200:
                logger.warning("Deezer chart artists returned HTTP %s", resp.status_code if resp is not None else "None")
                return []
            data = resp.json()
            if isinstance(data, dict) and "error" in data:
                return []
        except (requests.RequestException, ValueError) as exc:
            logger.warning("Deezer chart artists query failed: %s", exc)
            return []

        results: list[dict[str, Any]] = []
        for art in data.get("data", []) if isinstance(data, dict) else []:
            if not isinstance(art, dict) or not art.get("id"):
                continue
            name = str(art.get("name", "")).strip()
            if name:
                picture = art.get("picture_xl") or art.get("picture_big") or art.get("picture_medium") or ""
                results.append({"id": str(art["id"]), "name": name, "picture": picture})
        results = results[: max(0, int(limit))]
        self._set_cached(cache_key, results)
        from trackseerr.mb_metadata_store import TTL_DEEZER_TOP
        self._persist_l2(cache_key, "deezer_artist_top", results, TTL_DEEZER_TOP)
        return results

    def get_artist_top_tracks(self, deezer_artist_id: Any, limit: int = 10) -> list[dict[str, Any]]:
        """Keyless Deezer ``/artist/{id}/top``; returns ``[{title, artist, album}]``."""
        num_id = self._numeric_artist_id(deezer_artist_id)
        if not num_id:
            return []
        cache_key = f"artist_top:{num_id}:{limit}"
        cached = self._get_cached(cache_key)
        if cached is not None:
            return cached
        hit, l2_data = self._lookup_l2(cache_key)
        if hit:
            return l2_data

        try:
            resp = self._deezer_get(
                f"https://api.deezer.com/artist/{num_id}/top?limit={int(limit)}"
            )
            if resp is None or resp.status_code != 200:
                logger.warning("Deezer artist top for %s returned HTTP %s", num_id, resp.status_code if resp is not None else "None")
                return []
            data = resp.json()
            if isinstance(data, dict) and "error" in data:
                return []
        except (requests.RequestException, ValueError) as exc:
            logger.warning("Deezer artist top tracks query failed for %s: %s", num_id, exc)
            return []

        results: list[dict[str, Any]] = []
        for t in data.get("data", []) if isinstance(data, dict) else []:
            if not isinstance(t, dict):
                continue
            title = str(t.get("title", "")).strip()
            if not title:
                continue
            art = t.get("artist") if isinstance(t.get("artist"), dict) else {}
            alb = t.get("album") if isinstance(t.get("album"), dict) else {}
            results.append(
                {
                    "title": title,
                    "artist": str(art.get("name", "")).strip() or "Unknown Artist",
                    "album": str(alb.get("title", "")).strip() or None,
                }
            )
        results = results[: max(0, int(limit))]
        self._set_cached(cache_key, results)
        from trackseerr.mb_metadata_store import TTL_DEEZER_TOP
        self._persist_l2(cache_key, "deezer_artist_top", results, TTL_DEEZER_TOP)
        return results

    def search_artists(self, query: str, limit: int = 10) -> Optional[list[dict[str, Any]]]:
        """Keyless Deezer ``/search/artist``; returns ``[{id, name, image_url, nb_fan}]`` (``id`` is ``deezer:artist:<n>``).

        ``[]`` means Deezer answered with no artists; None means the lookup itself failed (callers must not cache it).
        """
        clean_q = (query or "").strip()
        if not clean_q:
            return []
        cache_key = f"artist_search_all:{clean_q.lower()}:{limit}"
        cached = self._get_cached(cache_key)
        if cached is not None:
            return cached
        try:
            resp = self._deezer_get(
                f"https://api.deezer.com/search/artist?q={urllib.parse.quote(clean_q)}&limit={int(limit)}"
            )
            if resp is None or resp.status_code != 200:
                logger.warning("Deezer artist search for '%s' returned HTTP %s", clean_q, resp.status_code if resp is not None else "None")
                return None
            data = resp.json()
        except (requests.RequestException, ValueError) as exc:
            logger.warning("Deezer artist search failed for '%s': %s", clean_q, exc)
            return None

        results: list[dict[str, Any]] = []
        for art in data.get("data", []) if isinstance(data, dict) else []:
            if not isinstance(art, dict) or not art.get("id"):
                continue
            name = str(art.get("name", "")).strip()
            if not name:
                continue
            try:
                nb_fan = int(art.get("nb_fan") or 0)
            except (TypeError, ValueError):
                nb_fan = 0
            results.append(
                {
                    "id": f"deezer:artist:{art['id']}",
                    "name": name,
                    "image_url": art.get("picture_xl") or art.get("picture_big") or art.get("picture_medium") or art.get("picture"),
                    "nb_fan": nb_fan,
                }
            )
        self._set_cached(cache_key, results)
        return results

    def get_artist_top_tracks_detailed(self, deezer_artist_id: Any, limit: int = 10) -> list[dict[str, Any]]:
        """Keyless Deezer ``/artist/{id}/top``; returns ``[{id, title, artist, album, duration, preview_url}]``."""
        num_id = self._numeric_artist_id(deezer_artist_id)
        if not num_id:
            return []
        cache_key = f"artist_top_detailed:{num_id}:{limit}"
        cached = self._get_cached(cache_key)
        if cached is not None:
            return cached
        hit, l2_data = self._lookup_l2(cache_key)
        if hit:
            return l2_data

        try:
            resp = self._deezer_get(
                f"https://api.deezer.com/artist/{num_id}/top?limit={int(limit)}"
            )
            if resp is None or resp.status_code != 200:
                logger.warning("Deezer artist top for %s returned HTTP %s", num_id, resp.status_code if resp is not None else "None")
                return []
            data = resp.json()
            if isinstance(data, dict) and "error" in data:
                return []
        except (requests.RequestException, ValueError) as exc:
            logger.warning("Deezer artist top tracks query failed for %s: %s", num_id, exc)
            return []

        results: list[dict[str, Any]] = []
        for t in data.get("data", []) if isinstance(data, dict) else []:
            if not isinstance(t, dict) or not t.get("id"):
                continue
            title = str(t.get("title", "")).strip()
            if not title:
                continue
            art = t.get("artist") if isinstance(t.get("artist"), dict) else {}
            alb = t.get("album") if isinstance(t.get("album"), dict) else {}
            try:
                duration = int(t.get("duration") or 0)
            except (TypeError, ValueError):
                duration = 0
            results.append(
                {
                    "id": f"deezer:track:{t['id']}",
                    "title": title,
                    "artist": str(art.get("name", "")).strip() or "Unknown Artist",
                    "album": str(alb.get("title", "")).strip() or None,
                    "duration": duration,
                    "preview_url": t.get("preview") or None,
                    **({"album_discovery_id": _deezer_album_ref(alb)} if _deezer_album_ref(alb) else {}),
                }
            )
        results = results[: max(0, int(limit))]
        self._set_cached(cache_key, results)
        from trackseerr.mb_metadata_store import TTL_DEEZER_TOP
        self._persist_l2(cache_key, "deezer_artist_top", results, TTL_DEEZER_TOP)
        return results

    def get_album_details(self, album_id: str, force: bool = False) -> Optional[dict[str, Any]]:
        """Fetches full album details, tracklist, and audio previews from Deezer or iTunes with TTL caching."""
        clean_id = (album_id or "").strip()
        if not clean_id:
            return None

        cache_key = f"album:{clean_id}"
        if not force:
            cached = self._get_cached(cache_key)
            if cached is not None:
                return cached
            hit, l2_data = self._lookup_l2(cache_key)
            if hit:
                return l2_data

        result: Optional[dict[str, Any]] = None
        if clean_id.startswith("deezer:album:"):
            num_id = clean_id.removeprefix("deezer:album:")
            result = self._get_deezer_album_details(num_id)
        elif clean_id.startswith("itunes:album:"):
            num_id = clean_id.removeprefix("itunes:album:")
            result = self._get_itunes_album_details(num_id)
        elif clean_id.startswith("musicbrainz:release-group:"):
            result = self._get_musicbrainz_album_details(clean_id.removeprefix("musicbrainz:release-group:"))
        elif clean_id.isdigit():
            result = self._get_deezer_album_details(clean_id)
            if result is None:
                result = self._get_itunes_album_details(clean_id)
        elif clean_id.startswith("deezer:"):
            num_id = clean_id.split(":")[-1]
            result = self._get_deezer_album_details(num_id)
        elif clean_id.startswith("itunes:"):
            num_id = clean_id.split(":")[-1]
            result = self._get_itunes_album_details(num_id)

        if result is not None and not (isinstance(result, dict) and "error" in result):
            self._set_cached(cache_key, result)
            from trackseerr.mb_metadata_store import TTL_DEEZER_ALBUM
            self._persist_l2(cache_key, "deezer_album", result, TTL_DEEZER_ALBUM)

        return result

    def get_track_details(self, track_id: str) -> Optional[dict[str, Any]]:
        """Fetches a single track (Deezer or iTunes) with full metadata, TTL cached. None when not found."""
        clean_id = (track_id or "").strip()
        if not clean_id:
            return None
        cache_key = f"track:{clean_id}"
        cached = self._get_cached(cache_key)
        if cached is not None:
            return cached

        result: Optional[dict[str, Any]] = None
        if clean_id.startswith("itunes:track:"):
            result = self._get_itunes_track_details(clean_id.removeprefix("itunes:track:"))
        elif clean_id.startswith("deezer:track:"):
            result = self._get_deezer_track_details(clean_id.removeprefix("deezer:track:"))
        elif clean_id.isdigit():
            result = self._get_deezer_track_details(clean_id)
        if result is not None:
            self._set_cached(cache_key, result)
        return result

    def _get_deezer_track_details(self, num_id: str) -> Optional[dict[str, Any]]:  # noqa: C901
        """Deezer ``/track/{id}``; label/genres come from the (cached) album lookup and are omitted on failure."""
        if not num_id.isdigit():
            return None
        if not fallback_sources.deezer_enabled(self._db):
            return None
        try:
            resp = self._deezer_get(f"https://api.deezer.com/track/{num_id}")
            if resp is None or resp.status_code != 200:
                logger.warning("Deezer track query returned status %s for id %s", resp.status_code if resp is not None else "None", num_id)
                if resp is None:
                    raise DiscoveryUpstreamError(f"Deezer track lookup failed for {num_id}")
                return None
            data = resp.json()
        except (requests.RequestException, ValueError) as exc:
            logger.warning("Deezer track query failed for %s: %s", num_id, exc)
            raise DiscoveryUpstreamError(f"Deezer track lookup failed: {exc}") from exc
        if not isinstance(data, dict) or "error" in data or not data.get("id"):
            return None

        art = data.get("artist") if isinstance(data.get("artist"), dict) else {}
        alb = data.get("album") if isinstance(data.get("album"), dict) else {}
        album_ref = _deezer_album_ref(alb)
        try:
            duration = int(data.get("duration") or 0)
        except (TypeError, ValueError):
            duration = 0
        result: dict[str, Any] = {
            "id": f"deezer:track:{data['id']}",
            "item_type": "track",
            "title": str(data.get("title", "")).strip(),
            "artist": str(art.get("name", "")).strip() or "Unknown Artist",
            "album": str(alb.get("title", "")).strip() or None,
            "cover_url": alb.get("cover_xl") or alb.get("cover_big") or alb.get("cover_medium") or None,
            "preview_url": data.get("preview") or None,
            "duration": duration,
            "track_position": data.get("track_position") or None,
            "disk_number": data.get("disk_number") or None,
            "release_date": normalize_release_date(data.get("release_date") or alb.get("release_date")),
            "isrc": data.get("isrc") or None,
            "explicit": bool(data.get("explicit_lyrics")),
            "contributors": [
                {"name": str(c.get("name", "")).strip(), "role": str(c.get("role") or "Main").strip()}
                for c in (data.get("contributors") or [])
                if isinstance(c, dict) and c.get("name")
            ],
        }
        artist_ref = _deezer_artist_ref(art)
        if artist_ref:
            result["artist_discovery_id"] = artist_ref
        if album_ref:
            result["album_discovery_id"] = album_ref
        try:
            if int(data.get("bpm") or 0) > 0:
                result["bpm"] = int(data["bpm"])
        except (TypeError, ValueError):
            logger.debug("Deezer track %s has non-numeric bpm %r", num_id, data.get("bpm"))
        if data.get("gain") is not None:
            result["gain"] = data["gain"]
        if album_ref:
            try:
                album_data = self.get_album_details(album_ref)
            except (requests.RequestException, ValueError) as exc:
                logger.warning("Deezer album enrichment failed for track %s: %s", num_id, exc)
                album_data = None
            if album_data:
                if album_data.get("label"):
                    result["label"] = album_data["label"]
                if album_data.get("genres"):
                    result["genres"] = list(album_data["genres"])
        return result

    def _get_itunes_track_details(self, num_id: str) -> Optional[dict[str, Any]]:
        """iTunes lookup by track id."""
        if not fallback_sources.itunes_enabled(self._db):
            return None
        if not num_id.isdigit():
            return None
        try:
            with self._lock:
                self._network_requests += 1
            resp = self.session.get(f"https://itunes.apple.com/lookup?id={num_id}&entity=song", timeout=self.timeout)
            if resp.status_code != 200:
                logger.warning("iTunes track query returned status %d for id %s", resp.status_code, num_id)
                return None
            data = resp.json()
        except (requests.RequestException, ValueError) as exc:
            logger.warning("iTunes track query failed for %s: %s", num_id, exc)
            raise DiscoveryUpstreamError(f"iTunes track lookup failed: {exc}") from exc
        results = data.get("results") if isinstance(data, dict) else None
        if not isinstance(results, list):
            return None
        r = next(
            (x for x in results if isinstance(x, dict) and (x.get("wrapperType") == "track" or x.get("kind") == "song")),
            None,
        )
        if r is None or not r.get("trackId"):
            return None
        cover = r.get("artworkUrl100") or ""
        if cover:
            cover = cover.replace("100x100bb", "600x600bb")
        millis = r.get("trackTimeMillis") or 0
        genre = r.get("primaryGenreName")
        result: dict[str, Any] = {
            "id": f"itunes:track:{r['trackId']}",
            "item_type": "track",
            "title": str(r.get("trackName", "")).strip(),
            "artist": str(r.get("artistName", "")).strip() or "Unknown Artist",
            "album": str(r.get("collectionName", "")).strip() or None,
            "cover_url": cover or None,
            "preview_url": r.get("previewUrl") or None,
            "duration": int(round(millis / 1000.0)),
            "track_position": r.get("trackNumber") or None,
            "disk_number": r.get("discNumber") or None,
            "release_date": normalize_release_date(r.get("releaseDate")),
            "isrc": None,
            "explicit": r.get("trackExplicitness") == "explicit",
            "contributors": [],
        }
        if r.get("artistId"):
            result["artist_discovery_id"] = f"itunes:artist:{r['artistId']}"
        if r.get("collectionId"):
            result["album_discovery_id"] = f"itunes:album:{r['collectionId']}"
        if genre:
            result["genres"] = [str(genre).strip()]
        return result

    def get_artist_details(self, artist_id: str, force: bool = False) -> Optional[dict[str, Any]]:
        """Fetches artist profile and discography grouped into albums, singles_eps, and compilations."""
        clean_id = (artist_id or "").strip()
        if not clean_id:
            return None

        cache_key = f"artist:{clean_id}"
        if not force:
            cached = self._get_cached(cache_key)
            if cached is not None:
                return cached
            hit, l2_data = self._lookup_l2(cache_key)
            if hit:
                return l2_data

        result: Optional[dict[str, Any]] = None
        if clean_id.startswith("musicbrainz:artist:"):
            result = self._get_musicbrainz_artist_details(clean_id.removeprefix("musicbrainz:artist:"))
        elif clean_id.startswith("deezer:artist:"):
            num_id = clean_id.removeprefix("deezer:artist:")
            result = self._get_deezer_artist_details(num_id)
        elif clean_id.startswith("itunes:artist:"):
            num_id = clean_id.removeprefix("itunes:artist:")
            result = self._get_itunes_artist_details(num_id)
        elif clean_id.isdigit():
            result = self._get_deezer_artist_details(clean_id)
            if result is None:
                result = self._get_itunes_artist_details(clean_id)
        elif clean_id.startswith("deezer:"):
            num_id = clean_id.split(":")[-1]
            result = self._get_deezer_artist_details(num_id)
        elif clean_id.startswith("itunes:"):
            num_id = clean_id.split(":")[-1]
            result = self._get_itunes_artist_details(num_id)

        if result is not None and not (isinstance(result, dict) and "error" in result):
            self._set_cached(cache_key, result)
            from trackseerr.mb_metadata_store import TTL_DEEZER_ARTIST
            self._persist_l2(cache_key, "deezer_artist", result, TTL_DEEZER_ARTIST)

        return result

    def _get_musicbrainz_artist_details(self, mbid: str) -> Optional[dict[str, Any]]:
        """Artist page data from MusicBrainz (keyless): name, discography grouped by release type, picture."""
        mbid = mbid.strip()
        if not mbid or self._store is None:
            return None
        from trackseerr.mb_metadata_store import get_shared_enricher
        from trackseerr.similar_artists import artist_picture

        db = self._store.db
        try:
            enricher = get_shared_enricher(db)
            details = enricher.get_artist_details(mbid)
            if not details or not details.get("name"):
                return None
            groups = enricher.get_artist_discography(mbid)
            name = str(details["name"]).strip()
            image_url = artist_picture(db, self, name, mbid)
        except (requests.RequestException, ValueError, TypeError, KeyError, AttributeError) as exc:
            logger.warning("Error fetching MusicBrainz artist %s: %s", mbid, exc)
            return None

        buckets: dict[str, list[dict[str, Any]]] = {"albums": [], "singles_eps": [], "compilations": []}
        for rg in groups or []:
            if not isinstance(rg, dict) or not rg.get("id") or not rg.get("title"):
                continue
            kind = str(rg.get("album_type") or "album")
            title = str(rg["title"]).strip()
            item = {
                "id": f"musicbrainz:release-group:{rg['id']}",
                "item_type": "album",
                "title": title,
                "artist": name,
                "album": title,
                "cover_url": f"https://coverartarchive.org/release-group/{rg['id']}/front-250",
                "release_date": normalize_release_date(rg.get("first_release_date")),
                "record_type": kind,
                "track_count": None,
            }
            if kind in ("single", "ep"):
                buckets["singles_eps"].append(item)
            elif kind == "compilation":
                buckets["compilations"].append(item)
            else:
                buckets["albums"].append(item)
        if not image_url:
            # No ListenBrainz picture: borrow the front cover of the first album, else the first single or EP.
            fallback = (buckets["albums"] or buckets["singles_eps"] or [None])[0]
            image_url = fallback["cover_url"] if fallback else None
        return {
            "id": f"musicbrainz:artist:{mbid}",
            "name": name,
            "image_url": image_url,
            "nb_album": sum(len(v) for v in buckets.values()),
            "nb_fan": 0,
            **buckets,
        }

    def _get_musicbrainz_album_details(self, rg_id: str) -> Optional[dict[str, Any]]:
        """Album page data from a MusicBrainz release group (keyless; no previews). None when unknown."""
        rg_id = rg_id.strip()
        if not rg_id or self._store is None:
            return None
        from trackseerr.mb_metadata_store import get_shared_enricher

        try:
            enricher = get_shared_enricher(self._store.db)
            summary = enricher.get_release_group_summary(rg_id)
            if not summary:
                return None
            raw_tracks = enricher.get_release_group_tracks(rg_id)
        except (requests.RequestException, ValueError, TypeError, KeyError, AttributeError) as exc:
            logger.warning("Error fetching MusicBrainz release group %s: %s", rg_id, exc)
            return None

        title = str(summary["title"])
        artist = str(summary.get("artist") or "").strip() or "Unknown Artist"
        artist_mbid = summary.get("artist_mbid")
        rel_date = normalize_release_date(summary.get("first_release_date"))
        album_ref = f"musicbrainz:release-group:{summary.get('id') or rg_id}"
        tracks: list[dict[str, Any]] = []
        for t in raw_tracks or []:
            if not isinstance(t, dict) or not t.get("title"):
                continue
            rec = t.get("mb_recording_id")
            tracks.append(
                {
                    "id": f"musicbrainz:recording:{rec}" if rec else f"{album_ref}:track:{len(tracks) + 1}",
                    "item_type": "track",
                    "title": str(t["title"]),
                    "artist": artist,
                    "album": title,
                    "track_number": int(t.get("track_number") or len(tracks) + 1),
                    "disc_number": int(t.get("disc_number") or 1),
                    "duration_seconds": int(t.get("duration_seconds") or 0),
                    "preview_url": None,
                    "release_date": rel_date,
                    "album_discovery_id": album_ref,
                }
            )
        return {
            "id": album_ref,
            "item_type": "album",
            "title": title,
            "artist": artist,
            "artist_id": f"musicbrainz:artist:{artist_mbid}" if artist_mbid else None,
            "cover_url": f"https://coverartarchive.org/release-group/{summary.get('id') or rg_id}/front-250",
            "release_date": rel_date,
            "label": None,
            "record_type": summary.get("primary_type"),
            "genres": [],
            "duration_seconds": sum(t["duration_seconds"] for t in tracks),
            "track_count": len(tracks),
            "tracks": tracks,
        }

    # -------------------------------------------------------------------------
    # Internal Helpers
    # -------------------------------------------------------------------------

    def _fetch_itunes_top_albums(self, limit: int = 25) -> list[dict[str, Any]]:
        """Fetches top albums from iTunes RSS JSON feed."""
        if not fallback_sources.itunes_enabled(self._db):
            return []
        url = f"https://itunes.apple.com/us/rss/topalbums/limit={limit}/json"
        try:
            with self._lock:
                self._network_requests += 1
            resp = self.session.get(url, timeout=self.timeout)
            if resp.status_code != 200:
                logger.warning("iTunes RSS returned status %d", resp.status_code)
                return []

            data = resp.json()
            feed = data.get("feed", {})
            entries = feed.get("entry", [])
            if not isinstance(entries, list):
                entries = [entries] if entries else []

            results: list[dict[str, Any]] = []
            for entry in entries:
                title = entry.get("im:name", {}).get("label", "")
                artist = entry.get("im:artist", {}).get("label", "")
                images = entry.get("im:image", [])
                cover = ""
                if isinstance(images, list) and images:
                    # Pick largest image available
                    cover = images[-1].get("label", "")
                    if cover:
                        cover = cover.replace("170x170bb", "600x600bb")

                item_id = ""
                id_obj = entry.get("id", {})
                if isinstance(id_obj, dict):
                    attrs = id_obj.get("attributes", {})
                    if isinstance(attrs, dict):
                        item_id = attrs.get("im:id", "")

                rel_date = normalize_release_date(entry.get("im:releaseDate", {}).get("label", ""))

                if title and artist:
                    results.append(
                        DiscoveryItem(
                            id=f"itunes:album:{item_id}" if item_id else f"itunes:album:{hash(title + artist)}",
                            item_type="album",
                            title=str(title).strip(),
                            artist=str(artist).strip(),
                            album=str(title).strip(),
                            cover_url=cover or None,
                            preview_url=None,
                            release_date=rel_date or None,
                        ).to_dict()
                    )
            return results
        except Exception as e:
            logger.warning("iTunes RSS query error: %s", e)
            return []

    def _search_deezer(self, query: str, item_type: str, limit: int = 25) -> list[dict[str, Any]]:
        """Queries Deezer public search API."""
        encoded_q = urllib.parse.quote(query)
        results: list[dict[str, Any]] = []

        try:
            if item_type in ("track", "all"):
                url = f"https://api.deezer.com/search/track?q={encoded_q}&limit={limit}"
                resp = self._deezer_get(url)
                if resp is not None and resp.status_code == 200:
                    for t in resp.json().get("data", []):
                        art = t.get("artist", {}) if isinstance(t.get("artist"), dict) else {}
                        alb = t.get("album", {}) if isinstance(t.get("album"), dict) else {}
                        cover = alb.get("cover_big") or alb.get("cover_medium") or ""
                        results.append(
                            DiscoveryItem(
                                id=f"deezer:track:{t.get('id')}",
                                item_type="track",
                                title=str(t.get("title", "")).strip(),
                                artist=str(art.get("name", "")).strip() or "Unknown Artist",
                                album=str(alb.get("title", "")).strip() or None,
                                cover_url=cover or None,
                                preview_url=t.get("preview") or None,
                                release_date=normalize_release_date(t.get("release_date")),
                                artist_discovery_id=_deezer_artist_ref(art),
                            album_discovery_id=_deezer_album_ref(alb),
                            ).to_dict()
                        )

            if item_type in ("album", "all"):
                url = f"https://api.deezer.com/search/album?q={encoded_q}&limit={limit}"
                resp = self._deezer_get(url)
                if resp is not None and resp.status_code == 200:
                    for a in resp.json().get("data", []):
                        art = a.get("artist", {}) if isinstance(a.get("artist"), dict) else {}
                        cover = a.get("cover_big") or a.get("cover_medium") or ""
                        results.append(
                            DiscoveryItem(
                                id=f"deezer:album:{a.get('id')}",
                                item_type="album",
                                title=str(a.get("title", "")).strip(),
                                artist=str(art.get("name", "")).strip() or "Unknown Artist",
                                album=str(a.get("title", "")).strip(),
                                cover_url=cover or None,
                                preview_url=None,
                                release_date=normalize_release_date(a.get("release_date")),
                                artist_discovery_id=_deezer_artist_ref(art),
                            ).to_dict()
                        )
            if item_type in ("artist",):
                artists = self.search_artists(query, limit)
                if artists:
                    for a in artists:
                        results.append(
                            DiscoveryItem(
                                id=a["id"],
                                item_type="artist",
                                title=a["name"],
                                artist=a["name"],
                                cover_url=a.get("image_url"),
                                artist_discovery_id=a["id"],
                            ).to_dict()
                        )
        except Exception as e:
            logger.warning("Deezer search error: %s", e)

        return results

    def _search_itunes(self, query: str, item_type: str, limit: int = 25) -> list[dict[str, Any]]:
        """Queries iTunes search API."""
        if not fallback_sources.itunes_enabled(self._db):
            return []
        encoded_q = urllib.parse.quote(query)
        results: list[dict[str, Any]] = []

        entities = []
        if item_type in ("album", "all"):
            entities.append(("album", "album"))
        if item_type in ("track", "all"):
            entities.append(("song", "track"))

        for entity_param, mapped_type in entities:
            try:
                url = f"https://itunes.apple.com/search?term={encoded_q}&entity={entity_param}&limit={limit}"
                with self._lock:
                    self._network_requests += 1
                resp = self.session.get(url, timeout=self.timeout)
                if resp.status_code == 200:
                    data = resp.json()
                    for r in data.get("results", []):
                        title = r.get("trackName") if mapped_type == "track" else r.get("collectionName")
                        artist = r.get("artistName", "")
                        album = r.get("collectionName")
                        cover = r.get("artworkUrl100", "")
                        if cover:
                            cover = cover.replace("100x100bb", "600x600bb")
                        preview = r.get("previewUrl") if mapped_type == "track" else None
                        item_id = r.get("trackId") if mapped_type == "track" else r.get("collectionId")

                        if title and artist:
                            results.append(
                                DiscoveryItem(
                                    id=f"itunes:{mapped_type}:{item_id}",
                                    item_type=mapped_type,
                                    title=str(title).strip(),
                                    artist=str(artist).strip(),
                                    album=str(album).strip() if album else None,
                                    cover_url=cover or None,
                                    preview_url=preview or None,
                                    release_date=normalize_release_date(r.get("releaseDate")),
                                    artist_discovery_id=(
                                        f"itunes:artist:{r['artistId']}" if r.get("artistId") else None
                                    ),
                                    album_discovery_id=(
                                        f"itunes:album:{r['collectionId']}"
                                        if mapped_type == "track" and r.get("collectionId")
                                        else None
                                    ),
                                ).to_dict()
                            )
            except Exception as e:
                logger.warning("iTunes search error for entity %s: %s", entity_param, e)

        return results

    def _deduplicate_items(self, items: list[dict[str, Any]], limit: int = 25) -> list[dict[str, Any]]:
        """Deduplicates items prioritizing entries with preview URLs."""
        seen: dict[tuple[str, str, str], dict[str, Any]] = {}
        for it in items:
            item_type = it.get("item_type", "")
            artist = (it.get("artist") or "").lower().strip()
            title = (it.get("title") or "").lower().strip()
            key = (item_type, artist, title)

            if key not in seen:
                seen[key] = it
            else:
                # If existing has no preview_url but new one has one, replace
                if not seen[key].get("preview_url") and it.get("preview_url"):
                    seen[key] = it

        out = list(seen.values())
        return out[:limit]

    def _get_deezer_album_details(self, num_id: str) -> Optional[dict[str, Any]]:
        """Queries Deezer album details API endpoint."""
        url = f"https://api.deezer.com/album/{num_id}"
        try:
            resp = self._deezer_get(url)
            if resp is None or resp.status_code != 200:
                status = resp.status_code if resp is not None else 0
                logger.warning("Deezer album query returned status %d for id %s", status, num_id)
                return None
            data = resp.json()
            if not isinstance(data, dict) or "error" in data:
                return None

            alb_id = data.get("id")
            if not alb_id:
                return None

            title = str(data.get("title", "")).strip()
            artist_obj = data.get("artist") if isinstance(data.get("artist"), dict) else {}
            artist_name = str(artist_obj.get("name", "")).strip() or "Unknown Artist"
            artist_id_str = f"deezer:artist:{artist_obj.get('id')}" if artist_obj.get("id") else None
            cover = (
                data.get("cover_xl")
                or data.get("cover_big")
                or data.get("cover_medium")
                or data.get("cover")
                or None
            )
            rel_date = normalize_release_date(data.get("release_date"))
            label = data.get("label") or None

            genres_obj = data.get("genres") if isinstance(data.get("genres"), dict) else {}
            genres_list = genres_obj.get("data", []) if isinstance(genres_obj.get("data"), list) else []
            genres = [
                str(g.get("name")).strip()
                for g in genres_list
                if isinstance(g, dict) and g.get("name")
            ]

            duration_sec = int(data.get("duration", 0) or 0)
            nb_tracks = int(data.get("nb_tracks", 0) or 0)

            tracks_obj = data.get("tracks") if isinstance(data.get("tracks"), dict) else {}
            tracks_raw = tracks_obj.get("data", []) if isinstance(tracks_obj.get("data"), list) else []
            parsed_tracks: list[dict[str, Any]] = []

            for idx, t in enumerate(tracks_raw, start=1):
                t_id = t.get("id")
                t_title = str(t.get("title", "")).strip()
                t_art = t.get("artist") if isinstance(t.get("artist"), dict) else {}
                t_art_name = str(t_art.get("name", "")).strip() or artist_name
                t_pos = int(t.get("track_position") or t.get("track_number") or idx)
                d_num = int(t.get("disk_number") or 1)
                t_dur = int(t.get("duration", 0) or 0)
                t_prev = t.get("preview") or None

                parsed_tracks.append(
                    {
                        "id": f"deezer:track:{t_id}",
                        "item_type": "track",
                        "title": t_title,
                        "artist": t_art_name,
                        "album": title,
                        "track_number": t_pos,
                        "disc_number": d_num,
                        "duration_seconds": t_dur,
                        "preview_url": t_prev,
                        "release_date": rel_date,
                        "album_discovery_id": f"deezer:album:{alb_id}",
                    }
                )

            if duration_sec == 0 and parsed_tracks:
                duration_sec = sum(pt["duration_seconds"] for pt in parsed_tracks)
            if nb_tracks == 0:
                nb_tracks = len(parsed_tracks)

            return {
                "id": f"deezer:album:{alb_id}",
                "item_type": "album",
                "title": title,
                "artist": artist_name,
                "artist_id": artist_id_str,
                "cover_url": cover,
                "release_date": rel_date,
                "label": label,
                "upc": data.get("upc") or None,
                "record_type": data.get("record_type") or None,
                "genres": genres,
                "duration_seconds": duration_sec,
                "track_count": nb_tracks,
                "tracks": parsed_tracks,
            }
        except Exception as e:
            logger.warning("Error fetching Deezer album %s: %s", num_id, e)
            return None

    def _get_itunes_album_details(self, num_id: str) -> Optional[dict[str, Any]]:
        """Queries iTunes lookup API endpoint for album details and songs."""
        if not fallback_sources.itunes_enabled(self._db):
            return None
        url = f"https://itunes.apple.com/lookup?id={num_id}&entity=song"
        try:
            with self._lock:
                self._network_requests += 1
            resp = self.session.get(url, timeout=self.timeout)
            if resp.status_code != 200:
                logger.warning("iTunes album query returned status %d for id %s", resp.status_code, num_id)
                return None
            data = resp.json()
            if not isinstance(data, dict):
                return None
            results = data.get("results", [])
            if not isinstance(results, list) or not results:
                return None

            col = next((r for r in results if r.get("wrapperType") == "collection"), results[0])
            col_id = col.get("collectionId")
            if not col_id:
                return None

            title = str(col.get("collectionName", "")).strip()
            artist_name = str(col.get("artistName", "")).strip() or "Unknown Artist"
            artist_id_str = f"itunes:artist:{col.get('artistId')}" if col.get("artistId") else None
            cover = col.get("artworkUrl100", "")
            if cover:
                cover = cover.replace("100x100bb", "600x600bb")
            else:
                cover = None
            rel_date = normalize_release_date(col.get("releaseDate"))
            label = col.get("copyright") or None
            primary_genre = col.get("primaryGenreName")
            genres = [str(primary_genre).strip()] if primary_genre else []
            nb_tracks = int(col.get("trackCount", 0) or 0)

            song_results = [
                r for r in results if r.get("wrapperType") == "track" or r.get("kind") == "song"
            ]
            parsed_tracks: list[dict[str, Any]] = []
            for idx, r in enumerate(song_results, start=1):
                t_id = r.get("trackId")
                t_title = str(r.get("trackName", "")).strip()
                t_artist = str(r.get("artistName", "")).strip() or artist_name
                t_pos = int(r.get("trackNumber") or idx)
                d_num = int(r.get("discNumber") or 1)
                millis = r.get("trackTimeMillis", 0) or 0
                t_dur = int(round(millis / 1000.0))
                t_prev = r.get("previewUrl") or None

                parsed_tracks.append(
                    {
                        "id": f"itunes:track:{t_id}",
                        "item_type": "track",
                        "title": t_title,
                        "artist": t_artist,
                        "album": title,
                        "track_number": t_pos,
                        "disc_number": d_num,
                        "duration_seconds": t_dur,
                        "preview_url": t_prev,
                        "release_date": normalize_release_date(r.get("releaseDate")) or rel_date,
                        "album_discovery_id": f"itunes:album:{col_id}",
                    }
                )

            duration_sec = sum(pt["duration_seconds"] for pt in parsed_tracks)
            if nb_tracks == 0:
                nb_tracks = len(parsed_tracks)

            return {
                "id": f"itunes:album:{col_id}",
                "item_type": "album",
                "title": title,
                "artist": artist_name,
                "artist_id": artist_id_str,
                "cover_url": cover,
                "release_date": rel_date,
                "label": label,
                "genres": genres,
                "duration_seconds": duration_sec,
                "track_count": nb_tracks,
                "tracks": parsed_tracks,
            }
        except Exception as e:
            logger.warning("Error fetching iTunes album %s: %s", num_id, e)
            return None

    def _get_deezer_artist_details(self, num_id: str) -> Optional[dict[str, Any]]:
        """Queries Deezer artist and discography endpoints."""
        url = f"https://api.deezer.com/artist/{num_id}"
        try:
            resp = self._deezer_get(url)
            if resp is None or resp.status_code != 200:
                status = resp.status_code if resp is not None else 0
                logger.warning("Deezer artist query returned status %d for id %s", status, num_id)
                return None
            data = resp.json()
            if not isinstance(data, dict) or "error" in data:
                return None

            art_id = data.get("id")
            if not art_id:
                return None

            name = str(data.get("name", "")).strip() or "Unknown Artist"
            image_url = (
                data.get("picture_xl")
                or data.get("picture_big")
                or data.get("picture_medium")
                or data.get("picture")
                or None
            )
            nb_album = int(data.get("nb_album", 0) or 0)
            nb_fan = int(data.get("nb_fan", 0) or 0)

            # Query albums
            albums_url = f"https://api.deezer.com/artist/{num_id}/albums?limit=100"
            resp_albs = self._deezer_get(albums_url)
            albs_data = resp_albs.json() if (resp_albs is not None and resp_albs.status_code == 200) else {}
            raw_albs = albs_data.get("data", []) if isinstance(albs_data, dict) else []

            albums: list[dict[str, Any]] = []
            singles_eps: list[dict[str, Any]] = []
            compilations: list[dict[str, Any]] = []

            for a in raw_albs:
                a_id = a.get("id")
                a_title = str(a.get("title", "")).strip()
                a_cover = (
                    a.get("cover_xl")
                    or a.get("cover_big")
                    or a.get("cover_medium")
                    or a.get("cover")
                    or None
                )
                a_rel = normalize_release_date(a.get("release_date"))
                rec_type = str(a.get("record_type", "")).lower().strip()

                item = {
                    "id": f"deezer:album:{a_id}",
                    "item_type": "album",
                    "title": a_title,
                    "artist": name,
                    "album": a_title,
                    "cover_url": a_cover,
                    "release_date": a_rel,
                    "record_type": rec_type or "album",
                    # Deezer's artist-albums listing may omit nb_tracks; None means unknown (never 0).
                    "track_count": positive_int(a.get("nb_tracks")),
                }

                if rec_type == "album":
                    albums.append(item)
                elif rec_type in ("single", "ep"):
                    singles_eps.append(item)
                elif rec_type in ("compile", "compilation"):
                    compilations.append(item)
                else:
                    if "single" in rec_type or "ep" in rec_type:
                        singles_eps.append(item)
                    elif "compile" in rec_type or "compilation" in rec_type:
                        compilations.append(item)
                    else:
                        albums.append(item)

            if nb_album == 0:
                nb_album = len(albums) + len(singles_eps) + len(compilations)

            return {
                "id": f"deezer:artist:{art_id}",
                "name": name,
                "image_url": image_url,
                "nb_album": nb_album,
                "nb_fan": nb_fan,
                "albums": albums,
                "singles_eps": singles_eps,
                "compilations": compilations,
            }
        except Exception as e:
            logger.warning("Error fetching Deezer artist %s: %s", num_id, e)
            return None

    def _get_itunes_artist_details(self, num_id: str) -> Optional[dict[str, Any]]:
        """Queries iTunes lookup API endpoint for artist and discography."""
        if not fallback_sources.itunes_enabled(self._db):
            return None
        url = f"https://itunes.apple.com/lookup?id={num_id}&entity=album&limit=100"
        try:
            with self._lock:
                self._network_requests += 1
            resp = self.session.get(url, timeout=self.timeout)
            if resp.status_code != 200:
                logger.warning("iTunes artist query returned status %d for id %s", resp.status_code, num_id)
                return None
            data = resp.json()
            if not isinstance(data, dict):
                return None
            results = data.get("results", [])
            if not isinstance(results, list) or not results:
                return None

            art_entry = next((r for r in results if r.get("wrapperType") == "artist"), None)
            if art_entry:
                name = str(art_entry.get("artistName", "")).strip()
                art_id = art_entry.get("artistId")
            else:
                name = str(results[0].get("artistName", "")).strip() or "Unknown Artist"
                art_id = results[0].get("artistId") or num_id

            col_results = [r for r in results if r.get("wrapperType") == "collection"]
            albums: list[dict[str, Any]] = []
            singles_eps: list[dict[str, Any]] = []
            compilations: list[dict[str, Any]] = []
            image_url: Optional[str] = None

            for c in col_results:
                c_id = c.get("collectionId")
                c_title = str(c.get("collectionName", "")).strip()
                c_artist = str(c.get("artistName", "")).strip() or name
                cover = c.get("artworkUrl100", "")
                if cover:
                    cover = cover.replace("100x100bb", "600x600bb")
                else:
                    cover = None

                if not image_url and cover:
                    image_url = cover

                rel_date = normalize_release_date(c.get("releaseDate"))
                track_count = positive_int(c.get("trackCount")) or 0
                col_type = str(c.get("collectionType", "")).lower()
                title_lower = c_title.lower()

                if (
                    col_type == "compilation"
                    or "compilation" in title_lower
                    or "greatest hits" in title_lower
                    or "best of" in title_lower
                ):
                    rec_type = "compilation"
                    compilations.append(
                        {
                            "id": f"itunes:album:{c_id}",
                            "item_type": "album",
                            "title": c_title,
                            "artist": c_artist,
                            "album": c_title,
                            "cover_url": cover,
                            "release_date": rel_date,
                            "record_type": rec_type,
                            "track_count": track_count or None,
                        }
                    )
                elif (
                    " - single" in title_lower
                    or " - ep" in title_lower
                    or "(single)" in title_lower
                    or "(ep)" in title_lower
                    or (0 < track_count <= 3)
                ):
                    rec_type = "single" if ("single" in title_lower or track_count <= 2) else "ep"
                    singles_eps.append(
                        {
                            "id": f"itunes:album:{c_id}",
                            "item_type": "album",
                            "title": c_title,
                            "artist": c_artist,
                            "album": c_title,
                            "cover_url": cover,
                            "release_date": rel_date,
                            "record_type": rec_type,
                            "track_count": track_count or None,
                        }
                    )
                else:
                    rec_type = "album"
                    albums.append(
                        {
                            "id": f"itunes:album:{c_id}",
                            "item_type": "album",
                            "title": c_title,
                            "artist": c_artist,
                            "album": c_title,
                            "cover_url": cover,
                            "release_date": rel_date,
                            "record_type": rec_type,
                            "track_count": track_count or None,
                        }
                    )

            total_albums = len(albums) + len(singles_eps) + len(compilations)
            return {
                "id": f"itunes:artist:{art_id}",
                "name": name,
                "image_url": image_url,
                "nb_album": total_albums,
                "nb_fan": 0,
                "albums": albums,
                "singles_eps": singles_eps,
                "compilations": compilations,
            }
        except Exception as e:
            logger.warning("Error fetching iTunes artist %s: %s", num_id, e)
            return None
