"""City search for the Account concert location picker, backed by Open-Meteo's free geocoding API."""

import logging
import threading
import time
from typing import Any

import requests

logger = logging.getLogger(__name__)

_URL = "https://geocoding-api.open-meteo.com/v1/search"
_MAX_QUERY = 100
_MIN_QUERY = 2
_CACHE_TTL_SECONDS = 24 * 3600
_CACHE_MAX = 256

_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_cache_lock = threading.Lock()


class GeocodeError(Exception):
    """The geocoding provider could not be reached or answered badly."""


def _label(name: str, admin1: str | None, country: str | None) -> str:
    parts: list[str] = []
    for part in (name, admin1, country):
        if part and part not in parts:
            parts.append(part)
    return ", ".join(parts)


def _map_result(raw: dict[str, Any]) -> dict[str, Any] | None:
    name = raw.get("name")
    lat = raw.get("latitude")
    lon = raw.get("longitude")
    if not name or lat is None or lon is None:
        return None
    admin1 = raw.get("admin1") or None
    country = raw.get("country") or None
    return {
        "label": _label(str(name), admin1, country),
        "name": str(name),
        "admin1": admin1,
        "country": country,
        "country_code": raw.get("country_code") or None,
        "latitude": float(lat),
        "longitude": float(lon),
    }


def _cache_get(key: str) -> list[dict[str, Any]] | None:
    with _cache_lock:
        entry = _cache.get(key)
        if entry is None:
            return None
        stamp, value = entry
        if time.monotonic() - stamp > _CACHE_TTL_SECONDS:
            _cache.pop(key, None)
            return None
        return [dict(item) for item in value]


def _cache_put(key: str, value: list[dict[str, Any]]) -> None:
    with _cache_lock:
        _cache.pop(key, None)
        while len(_cache) >= _CACHE_MAX:
            _cache.pop(next(iter(_cache)))
        _cache[key] = (time.monotonic(), [dict(item) for item in value])


def search_places(query: str, *, count: int = 8, timeout: float = 10.0) -> list[dict[str, Any]]:
    """Return places matching a city query; empty for queries under two characters."""
    q = (query or "").strip()[:_MAX_QUERY].strip()
    if len(q) < _MIN_QUERY:
        return []
    key = f"{q.lower()}|{count}"
    cached = _cache_get(key)
    if cached is not None:
        return cached
    try:
        resp = requests.get(
            _URL,
            params={"name": q, "count": count, "language": "en", "format": "json"},
            headers={"User-Agent": "TrackSeerr"},
            timeout=timeout,
        )
        resp.raise_for_status()
        payload = resp.json()
    except (requests.RequestException, ValueError) as exc:
        logger.warning("Open-Meteo geocoding failed for %r: %s", q, exc)
        raise GeocodeError(str(exc)) from exc
    raw_results = payload.get("results") if isinstance(payload, dict) else None
    results = [m for m in (_map_result(r) for r in (raw_results or []) if isinstance(r, dict)) if m]
    _cache_put(key, results)
    return results
