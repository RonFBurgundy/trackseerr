"""Concert listing clients: Ticketmaster, Showpass and MusicBrainz.

Each ``fetch_*`` function calls one official API and returns normalised event
dicts (the shape ``ConcertStoreMixin.upsert_concert_events`` consumes). No DB,
no matching: the refresh task calls these and does the rest.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable
from datetime import date, datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import requests

from trackseerr.clients.mbid_enricher import MB_USER_AGENT
from trackseerr.concert_store import _haversine_km, safe_http_url

logger = logging.getLogger(__name__)

TICKETMASTER_URL = "https://app.ticketmaster.com/discovery/v2/events.json"
SHOWPASS_URL = "https://www.showpass.com/api/public/discovery/"
SEATGEEK_URL = "https://api.seatgeek.com/2/events"
EDMTRAIN_URL = "https://edmtrain.com/api/events"
MUSICBRAINZ_EVENT_URL = "https://musicbrainz.org/ws/2/event"
MUSICBRAINZ_PLACE_URL = "https://musicbrainz.org/ws/2/place/"

_RETRY_STATUSES = (429, 502, 503, 504)
_TM_PAGE_SIZE = 200
_TM_DEEP_PAGE_LIMIT = 1000
_SG_PAGE_SIZE = 100

_mb_lock = threading.Lock()
_mb_last_call = 0.0
_mb_place_cache: dict[str, dict[str, Any]] = {}
_mb_place_misses: set[str] = set()  # failed lookups: not retried until reset_mb_run_state()
MB_MIN_INTERVAL = 1.1
MB_PAUSE_SECONDS = 30.0
_MB_BACKOFF = (5.0, 15.0)


class ConcertProviderError(Exception):
    """A concert provider call failed."""


class ProviderAuthError(ConcertProviderError):
    """The provider rejected the key (HTTP 401/403) or none was given."""


class ProviderRateLimited(ConcertProviderError):
    """The provider kept answering 429 after retries."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


_SECRET_PARAM_RE = re.compile(r"\b(apikey|api_key|client_id|client|key)=[^&\s'\")]*", re.IGNORECASE)


def _scrub(text: str) -> str:
    """Mask secret query-parameter values (apikey=..., key=...) in free text."""
    return _SECRET_PARAM_RE.sub(lambda m: f"{m.group(1)}=***", str(text))


def _redact(params: dict[str, Any] | None) -> dict[str, Any]:
    return {k: ("***" if k.lower() in ("apikey", "api_key", "client_id", "client") else v) for k, v in (params or {}).items()}


def _retry_after_seconds(resp: Any) -> float | None:
    raw = (getattr(resp, "headers", None) or {}).get("Retry-After")
    try:
        return max(0.0, float(raw)) if raw is not None else None
    except (TypeError, ValueError):
        return None


def _get_json(
    session: Any,
    url: str,
    params: dict[str, Any] | None,
    headers: dict[str, str] | None,
    *,
    timeout: float = 15.0,
    retries: int = 2,
    sleep: Callable[[float], None] = time.sleep,
    backoff: tuple[float, ...] | None = None,
    busy_is_rate_limit: bool = False,
) -> dict[str, Any]:
    """GET JSON with backoff on 429/502/503/504; map failures to provider errors.

    ``backoff`` replaces the default 1 s / 2 s waits; ``busy_is_rate_limit`` makes a final 503 raise
    ``ProviderRateLimited`` like a 429 (MusicBrainz answers 503 when over its rate limit).
    """
    safe = _redact(params)
    if backoff is not None:
        retries = len(backoff)
    for attempt in range(retries + 1):
        try:
            resp = session.get(url, params=params, headers=headers, timeout=timeout)
        except requests.RequestException as exc:
            logger.warning("Concert provider request failed url=%s params=%s: %s", url, safe, _scrub(str(exc)))
            raise ConcertProviderError(_scrub(f"request to {url} failed: {exc}")) from exc
        status = resp.status_code
        if status in _RETRY_STATUSES:
            retry_after = _retry_after_seconds(resp)
            # MusicBrainz "busy" answers are reported once per refresh by the caller, not per attempt.
            attempt_log = logger.debug if busy_is_rate_limit else logger.warning
            attempt_log("Concert provider %s returned %s (attempt %d)", url, status, attempt + 1)
            if attempt < retries:
                default_wait = backoff[attempt] if backoff is not None else float(2**attempt)
                sleep(retry_after if retry_after is not None else default_wait)
                continue
            if status == 429 or (status == 503 and busy_is_rate_limit):
                raise ProviderRateLimited(f"{url} rate limited ({status})", retry_after)
            raise ConcertProviderError(f"{url} returned HTTP {status}")
        if status in (401, 403):
            logger.warning("Concert provider %s rejected credentials (HTTP %s)", url, status)
            raise ProviderAuthError(f"{url} rejected the key (HTTP {status})")
        if not 200 <= status < 300:
            logger.warning("Concert provider %s returned HTTP %s params=%s", url, status, safe)
            raise ConcertProviderError(f"{url} returned HTTP {status}")
        try:
            data = resp.json()
        except ValueError as exc:
            logger.warning("Concert provider %s returned invalid JSON: %s", url, _scrub(str(exc)))
            raise ConcertProviderError(f"{url} returned invalid JSON: {_scrub(str(exc))}") from exc
        if not isinstance(data, dict):
            raise ConcertProviderError(f"{url} returned unexpected JSON type {type(data).__name__}")
        return data
    raise ConcertProviderError(f"{url} failed")  # pragma: no cover - loop always returns or raises


def _to_float(value: Any) -> float | None:
    try:
        return float(value) if value is not None and value != "" else None
    except (TypeError, ValueError):
        return None


def _event(provider: str, provider_event_id: str, local_date: str, **fields: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": f"{provider}:{provider_event_id}",
        "provider": provider,
        "provider_event_id": provider_event_id,
        "name": None,
        "starts_at": None,
        "local_date": local_date,
        "venue_name": None,
        "city": None,
        "region": None,
        "country_code": None,
        "latitude": None,
        "longitude": None,
        "ticket_url": None,
        "image_url": None,
        "performers": [],
    }
    base.update(fields)
    base["ticket_url"] = safe_http_url(base.get("ticket_url"))
    base["image_url"] = safe_http_url(base.get("image_url"))
    return base


def _performers(names: list[tuple[str, str | None]]) -> list[dict[str, Any]]:
    return [
        {"name": name, "mbid": mbid, "role": "headliner" if i == 0 else "support"}
        for i, (name, mbid) in enumerate(names)
        if name
    ]


# --------------------------------------------------------------------------- Ticketmaster


def _tm_image(images: list[dict[str, Any]]) -> str | None:
    best = max((i for i in images if i.get("url")), key=lambda i: i.get("width") or 0, default=None)
    return best["url"] if best else None


def _tm_performers(attractions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    names: list[tuple[str, str | None]] = []
    for att in attractions:
        mb = (att.get("externalLinks") or {}).get("musicbrainz") or []
        mbid = mb[0].get("id") if mb and isinstance(mb[0], dict) else None
        names.append((att.get("name") or "", mbid))
    return _performers(names)


def _map_ticketmaster_event(raw: dict[str, Any]) -> dict[str, Any] | None:
    start = (raw.get("dates") or {}).get("start") or {}
    local_date = start.get("localDate")
    event_id = raw.get("id")
    if not local_date or not event_id:
        return None
    embedded = raw.get("_embedded") or {}
    venues = embedded.get("venues") or [{}]
    venue = venues[0] or {}
    state = venue.get("state") or {}
    loc = venue.get("location") or {}
    country = (venue.get("country") or {}).get("countryCode")
    return _event(
        "ticketmaster",
        str(event_id),
        local_date,
        name=raw.get("name"),
        starts_at=start.get("dateTime"),
        venue_name=venue.get("name"),
        city=(venue.get("city") or {}).get("name"),
        region=state.get("stateCode") or state.get("name"),
        country_code=country.upper() if country else None,
        latitude=_to_float(loc.get("latitude")),
        longitude=_to_float(loc.get("longitude")),
        ticket_url=raw.get("url"),
        image_url=_tm_image(raw.get("images") or []),
        performers=_tm_performers(embedded.get("attractions") or []),
    )


def fetch_ticketmaster(
    api_key: str,
    latitude: float,
    longitude: float,
    radius_km: float,
    start_date: date,
    end_date: date,
    *,
    max_pages: int = 5,
    session: Any = None,
    sleep: Callable[[float], None] = time.sleep,
) -> list[dict[str, Any]]:
    """Fetch music events around a point from the Ticketmaster Discovery API."""
    if not api_key:
        raise ProviderAuthError("Ticketmaster API key is missing")
    sess = session or requests
    events: list[dict[str, Any]] = []
    page = 0
    while page < max_pages and page * _TM_PAGE_SIZE < _TM_DEEP_PAGE_LIMIT:
        params = {
            "apikey": api_key,
            "latlong": f"{latitude},{longitude}",
            "radius": int(round(radius_km)),
            "unit": "km",
            "classificationName": "music",
            "size": _TM_PAGE_SIZE,
            "page": page,
            "sort": "date,asc",
            "startDateTime": f"{start_date.isoformat()}T00:00:00Z",
            "endDateTime": f"{end_date.isoformat()}T23:59:59Z",
        }
        data = _get_json(sess, TICKETMASTER_URL, params, None, sleep=sleep)
        for raw in (data.get("_embedded") or {}).get("events") or []:
            mapped = _map_ticketmaster_event(raw)
            if mapped:
                events.append(mapped)
        total_pages = int((data.get("page") or {}).get("totalPages") or 0)
        page += 1
        if page >= total_pages:
            break
    return events


# --------------------------------------------------------------------------- SeatGeek


def _sg_performers(performers: list[Any]) -> list[dict[str, Any]]:
    rows = [p for p in performers if isinstance(p, dict) and p.get("name")]
    rows.sort(key=lambda p: not p.get("primary"))  # stable: primary first, rest keep order
    return _performers([(str(p["name"]), None) for p in rows])


def _sg_starts_at(raw: dict[str, Any]) -> str | None:
    utc = raw.get("datetime_utc")
    if not utc or raw.get("datetime_tbd") or raw.get("time_tbd"):
        return None
    text = str(utc)
    return text if text.endswith("Z") or "+" in text[10:] else f"{text}Z"


def _map_seatgeek_event(raw: dict[str, Any]) -> dict[str, Any] | None:
    local = raw.get("datetime_local")
    event_id = raw.get("id")
    if not local or event_id is None:
        return None
    venue = raw.get("venue") if isinstance(raw.get("venue"), dict) else {}
    loc = venue.get("location") if isinstance(venue.get("location"), dict) else {}
    country = venue.get("country")
    performers = raw.get("performers") if isinstance(raw.get("performers"), list) else []
    first = next((p for p in performers if isinstance(p, dict)), None)
    return _event(
        "seatgeek",
        str(event_id),
        str(local)[:10],
        name=raw.get("title") or raw.get("short_title"),
        starts_at=_sg_starts_at(raw),
        venue_name=venue.get("name"),
        city=venue.get("city"),
        region=venue.get("state"),
        country_code=str(country).upper() if country else None,
        latitude=_to_float(loc.get("lat")),
        longitude=_to_float(loc.get("lon")),
        ticket_url=raw.get("url"),
        image_url=(first or {}).get("image"),
        performers=_sg_performers(performers),
    )


def fetch_seatgeek(
    client_id: str,
    latitude: float,
    longitude: float,
    radius_km: float,
    start_date: date,
    end_date: date,
    *,
    max_pages: int = 5,
    session: Any = None,
    sleep: Callable[[float], None] = time.sleep,
) -> list[dict[str, Any]]:
    """Fetch concerts around a point from the SeatGeek v2 events API."""
    if not client_id:
        raise ProviderAuthError("SeatGeek client id is missing")
    sess = session or requests
    events: list[dict[str, Any]] = []
    for page in range(1, max_pages + 1):
        params = {
            "client_id": client_id,
            "lat": latitude,
            "lon": longitude,
            "range": f"{int(radius_km)}km",
            "taxonomies.name": "concert",
            "datetime_utc.gte": f"{start_date.isoformat()}T00:00:00",
            "datetime_utc.lte": f"{end_date.isoformat()}T23:59:59",
            "per_page": _SG_PAGE_SIZE,
            "page": page,
            "sort": "datetime_utc.asc",
        }
        data = _get_json(sess, SEATGEEK_URL, params, None, sleep=sleep)
        raws = data.get("events") if isinstance(data.get("events"), list) else []
        events.extend(m for r in raws if isinstance(r, dict) and (m := _map_seatgeek_event(r)))
        total = _to_float((data.get("meta") or {}).get("total"))
        if len(raws) < _SG_PAGE_SIZE or (total is not None and page * _SG_PAGE_SIZE >= total):
            break
    return events


# --------------------------------------------------------------------------- Edmtrain


def _edm_performers(artists: list[Any]) -> list[dict[str, Any]]:
    return _performers([(str(a["name"]), None) for a in artists if isinstance(a, dict) and a.get("name")])


def _map_edmtrain_event(raw: dict[str, Any]) -> dict[str, Any] | None:
    local = raw.get("date")
    event_id = raw.get("id")
    if not local or event_id is None or raw.get("livestreamInd"):
        return None
    venue = raw.get("venue") if isinstance(raw.get("venue"), dict) else {}
    artists = raw.get("artistList") if isinstance(raw.get("artistList"), list) else []
    performers = _edm_performers(artists)
    name = raw.get("name") or ", ".join(p["name"] for p in performers) or None
    if not name:
        return None
    city = str(venue.get("location") or "").split(",")[0].strip() or None
    return _event(
        "edmtrain",
        str(event_id),
        str(local)[:10],
        name=name,
        starts_at=raw.get("startTime") or None,
        venue_name=venue.get("name"),
        city=city,
        region=venue.get("state"),
        latitude=_to_float(venue.get("latitude")),
        longitude=_to_float(venue.get("longitude")),
        ticket_url=raw.get("link"),  # Edmtrain's terms require showing their event link unmodified
        performers=performers,
    )


def _edm_state(location_label: str | None) -> str | None:
    parts = [p.strip() for p in str(location_label or "").split(",")]
    return parts[1] if len(parts) == 3 and parts[1] else None


def _edm_in_range(
    event: dict[str, Any], latitude: float, longitude: float, radius_km: float, start_date: date, end_date: date
) -> bool:
    if not start_date.isoformat() <= event["local_date"] <= end_date.isoformat():
        return False
    lat, lng = event.get("latitude"), event.get("longitude")
    return lat is not None and lng is not None and _haversine_km(latitude, longitude, lat, lng) <= float(radius_km)


def fetch_edmtrain(
    client_key: str,
    latitude: float,
    longitude: float,
    radius_km: float,
    start_date: date,
    end_date: date,
    state: str | None = None,
    *,
    session: Any = None,
    sleep: Callable[[float], None] = time.sleep,
) -> list[dict[str, Any]]:
    """Fetch EDM/electronic shows around a point from Edmtrain (no radius param: filtered locally).

    ``state`` is the full state/province name; the caller derives it from a three-part location label.
    """
    if not client_key:
        raise ProviderAuthError("Edmtrain client key is missing")
    params: dict[str, Any] = {
        "client": client_key,
        "latitude": latitude,
        "longitude": longitude,
        "livestreamInd": "false",
        "includeElectronicGenreInd": "true",
        "includeOtherGenreInd": "true",
    }
    if state:
        params["state"] = state
    data = _get_json(session or requests, EDMTRAIN_URL, params, None, sleep=sleep)
    if data.get("success") is False:
        message = _scrub(str(data.get("message") or "Edmtrain request failed"))
        if re.search(r"\b(client|key|auth)", message, re.IGNORECASE):
            raise ProviderAuthError(message)
        raise ConcertProviderError(message)
    raws = data.get("data")
    if not isinstance(raws, list):
        logger.debug("Edmtrain response has no event list; top-level keys=%s", sorted(data))
        return []
    mapped = (_map_edmtrain_event(r) for r in raws if isinstance(r, dict))
    return [e for e in mapped if e and _edm_in_range(e, latitude, longitude, radius_km, start_date, end_date)]


# --------------------------------------------------------------------------- Showpass


def _showpass_local_date(starts_on: str, tz_name: str | None) -> str | None:
    try:
        dt = datetime.fromisoformat(starts_on.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    if tz_name:
        try:
            return dt.astimezone(ZoneInfo(tz_name)).date().isoformat()
        except (ZoneInfoNotFoundError, ValueError, OSError):
            logger.debug("Showpass event has unknown timezone %r; using UTC date", tz_name)
    return dt.astimezone(timezone.utc).date().isoformat()


def _showpass_position(raw: dict[str, Any]) -> tuple[float, float] | None:
    pos = (raw.get("location") or {}).get("position")
    if not isinstance(pos, str) or "," not in pos:
        return None
    lat_s, _, lng_s = pos.partition(",")
    lat, lng = _to_float(lat_s.strip()), _to_float(lng_s.strip())
    return (lat, lng) if lat is not None and lng is not None else None


def _map_showpass_event(
    raw: dict[str, Any], lat: float, lng: float, start_date: date, end_date: date
) -> dict[str, Any] | None:
    event_id = raw.get("id") or raw.get("uuid")
    starts_on = raw.get("starts_on")
    local_date = _showpass_local_date(starts_on, raw.get("timezone")) if starts_on else None
    if not event_id or not local_date:
        return None
    if not start_date.isoformat() <= local_date <= end_date.isoformat():
        return None
    location = raw.get("location") or {}
    country = location.get("country")
    names = [(a.get("name") if isinstance(a, dict) else a, None) for a in (raw.get("artists") or [])]
    return _event(
        "showpass",
        str(event_id),
        local_date,
        name=raw.get("name"),
        starts_at=starts_on,
        venue_name=(raw.get("venue") or {}).get("name"),
        city=location.get("city"),
        region=location.get("province"),
        country_code=country.upper() if isinstance(country, str) and country else None,
        latitude=lat,
        longitude=lng,
        ticket_url=raw.get("frontend_details_url"),
        image_url=raw.get("image"),
        performers=_performers([(n, m) for n, m in names if isinstance(n, str)]),
    )


def fetch_showpass(
    latitude: float,
    longitude: float,
    radius_km: float,
    start_date: date,
    end_date: date,
    *,
    max_pages: int = 40,
    session: Any = None,
    sleep: Callable[[float], None] = time.sleep,
) -> list[dict[str, Any]]:
    """Page the keyless Showpass discovery feed and keep events near a point."""
    sess = session or requests
    events: list[dict[str, Any]] = []
    for page in range(1, max_pages + 1):
        params = {"categories": "music", "page_size": 50, "page": page}
        data = _get_json(sess, SHOWPASS_URL, params, None, sleep=sleep)
        for raw in data.get("results") or []:
            pos = _showpass_position(raw)
            if pos is None or _haversine_km(latitude, longitude, pos[0], pos[1]) > float(radius_km):
                continue
            mapped = _map_showpass_event(raw, pos[0], pos[1], start_date, end_date)
            if mapped:
                events.append(mapped)
        if not data.get("next"):
            break
    return events


# --------------------------------------------------------------------------- MusicBrainz


def _mb_governor() -> Any:
    """Shared per-host rate governor, so concert and metadata lookups split one MusicBrainz budget."""
    from trackseerr.clients.mbid_enricher import _governor

    return _governor("musicbrainz.org")


def _mb_get(
    session: Any, url: str, params: dict[str, Any], min_interval: float, sleep: Callable[[float], None]
) -> dict[str, Any]:
    """MusicBrainz GET, spaced at least ``min_interval`` seconds from the previous call."""
    global _mb_last_call
    gov = _mb_governor()
    if gov.paused():
        raise ProviderRateLimited("MusicBrainz is paused after rate limiting", gov.pause_remaining())
    with _mb_lock:
        wait = _mb_last_call + min_interval - time.monotonic()
        if wait > 0:
            sleep(wait)
        gov.acquire_slot()
        gov.record_request()
        try:
            return _get_json(
                session,
                url,
                params,
                {"User-Agent": MB_USER_AGENT},
                sleep=sleep,
                backoff=_MB_BACKOFF,
                busy_is_rate_limit=True,
            )
        except ProviderRateLimited as exc:
            gov.pause_for(exc.retry_after or MB_PAUSE_SECONDS)
            raise
        finally:
            _mb_last_call = time.monotonic()


def reset_mb_run_state() -> None:
    """Forget failed place lookups so a new refresh run tries them again (successes stay cached)."""
    _mb_place_misses.clear()


def _mb_place(
    session: Any, place_id: str, fallback_name: str | None, min_interval: float, sleep: Callable[[float], None]
) -> dict[str, Any]:
    cached = _mb_place_cache.get(place_id)
    if cached is not None:
        return cached
    info: dict[str, Any] = {"name": fallback_name, "latitude": None, "longitude": None, "city": None}
    if place_id in _mb_place_misses:
        return info
    try:
        data = _mb_get(session, MUSICBRAINZ_PLACE_URL + place_id, {"fmt": "json"}, min_interval, sleep)
    except ConcertProviderError as exc:
        busy = isinstance(exc, ProviderRateLimited)
        (logger.debug if busy else logger.warning)(
            "MusicBrainz place lookup failed for %s: %s", place_id, _scrub(str(exc))
        )
        _mb_place_misses.add(place_id)  # not cached across runs, but not repeated within this one
        if isinstance(exc, ProviderRateLimited):
            raise  # MusicBrainz is busy: let the caller's circuit breaker see it
        return info
    coords = data.get("coordinates") or {}
    info = {
        "name": data.get("name") or fallback_name,
        "latitude": _to_float(coords.get("latitude")),
        "longitude": _to_float(coords.get("longitude")),
        "city": (data.get("area") or {}).get("name"),
    }
    _mb_place_cache[place_id] = info
    return info


def _mb_performers(relations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    head: list[tuple[str, str | None]] = []
    support: list[tuple[str, str | None]] = []
    for rel in relations:
        artist = rel.get("artist")
        if not artist:
            continue
        pair = (artist.get("name") or "", artist.get("id"))
        if rel.get("type") == "main performer":
            head.append(pair)
        elif rel.get("type") == "support act":
            support.append(pair)
    out = _performers(head + support)
    for i, perf in enumerate(out):
        perf["role"] = "headliner" if i < len(head) else "support"
    return out


def _mb_in_window(raw: dict[str, Any], start_date: date, end_date: date) -> str | None:
    if raw.get("cancelled") is True:
        return None
    begin = (raw.get("life-span") or {}).get("begin")
    if not isinstance(begin, str) or len(begin) != 10:
        return None
    return begin if start_date.isoformat() <= begin <= end_date.isoformat() else None


def fetch_musicbrainz_artist_events(
    artist_mbid: str,
    start_date: date,
    end_date: date,
    *,
    session: Any = None,
    min_interval: float = MB_MIN_INTERVAL,
    sleep: Callable[[float], None] = time.sleep,
) -> list[dict[str, Any]]:
    """Fetch an artist's upcoming events from MusicBrainz (fallback source)."""
    sess = session or requests
    params = {"query": f"arid:{artist_mbid}", "fmt": "json", "limit": 100}
    data = _mb_get(sess, MUSICBRAINZ_EVENT_URL, params, min_interval, sleep)
    events: list[dict[str, Any]] = []
    for raw in data.get("events") or []:
        local_date = _mb_in_window(raw, start_date, end_date)
        event_id = raw.get("id")
        if not local_date or not event_id:
            continue
        relations = raw.get("relations") or []
        place = {"name": None, "latitude": None, "longitude": None, "city": None}
        for rel in relations:
            p = rel.get("place")
            if p and p.get("id"):
                place = _mb_place(sess, p["id"], p.get("name"), min_interval, sleep)
                break
        events.append(
            _event(
                "musicbrainz",
                str(event_id),
                local_date,
                name=raw.get("name"),
                venue_name=place["name"],
                city=place["city"],
                latitude=place["latitude"],
                longitude=place["longitude"],
                ticket_url=f"https://musicbrainz.org/event/{event_id}",
                performers=_mb_performers(relations),
            )
        )
    return events
