"""One gate for the Deezer and iTunes fallbacks (Settings -> Metadata Sources).

Every outbound Deezer/iTunes lookup asks here first and makes no request when the switch is off. Deezer
*playlist import* (``clients/deezer.py``) is deliberately not gated: it stays until Deezer itself breaks it.
"""

from __future__ import annotations

import logging
import os
import threading
import time
import weakref
from typing import Any, Optional

from trackseerr import core_shared_settings

logger = logging.getLogger(__name__)

CACHE_SECONDS = 60.0

FALLBACK_ENV = {"deezer_fallback_enabled": "DEEZER_FALLBACK", "itunes_fallback_enabled": "ITUNES_FALLBACK"}


def env_fallback_override(name: str) -> bool | None:
    """Return True/False when ``name`` (DEEZER_FALLBACK / ITUNES_FALLBACK) is set to a recognisable 0/1 value, else None."""
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return None
    val = raw.strip().lower()
    if val in ("1", "true", "yes", "on"):
        return True
    if val in ("0", "false", "no", "off"):
        return False
    logger.warning("Ignoring unrecognised %s=%r (use 0 or 1)", name, raw)
    return None


_lock = threading.Lock()
# db -> {setting key: (monotonic timestamp, value)}
_cache: "weakref.WeakKeyDictionary[Any, dict[str, tuple[float, bool]]]" = weakref.WeakKeyDictionary()


def reset_cache() -> None:
    """Forget cached switch values (used by tests and after a settings save)."""
    with _lock:
        _cache.clear()
    core_shared_settings.clear_cache()


def _enabled(db: Optional[Any], key: str, env_name: str) -> bool:
    forced = env_fallback_override(env_name)
    if forced is not None:
        return forced
    if os.getenv("ROLE", "").lower().strip() == "gateway":
        shared = core_shared_settings.get_shared_settings()
        if shared is not None and isinstance(shared.get(key), bool):
            return shared[key]
    if db is None:
        return True
    now = time.monotonic()
    with _lock:
        hit = _cache.get(db, {}).get(key)
        if hit is not None and now - hit[0] < CACHE_SECONDS:
            return hit[1]
    try:
        value = bool(db.get_media_management_settings().get(key, True))
    except Exception as exc:  # noqa: BLE001 - a settings read must never take discovery down; fail open and say why
        logger.warning("Could not read %s, leaving the fallback on (retrying in %ds): %s", key, int(CACHE_SECONDS), exc)
        with _lock:
            _cache.setdefault(db, {})[key] = (now, True)
        return True
    with _lock:
        _cache.setdefault(db, {})[key] = (now, value)
    return value


def deezer_enabled(db: Optional[Any]) -> bool:
    """True when Deezer lookups are allowed (DEEZER_FALLBACK wins over the saved setting)."""
    return _enabled(db, "deezer_fallback_enabled", "DEEZER_FALLBACK")


def itunes_enabled(db: Optional[Any]) -> bool:
    """True when iTunes lookups are allowed (ITUNES_FALLBACK wins over the saved setting)."""
    return _enabled(db, "itunes_fallback_enabled", "ITUNES_FALLBACK")
