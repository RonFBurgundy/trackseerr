"""Gateway-side cache for settings owned by Core (display_timezone and fallback switches)."""

from __future__ import annotations

import logging
import os
import threading
import time
from typing import Any

from trackseerr.clients.core_client import CoreClient
from trackseerr.config import Config

logger = logging.getLogger(__name__)

CACHE_SECONDS = 60.0
FAILURE_BACKOFF_SECONDS = 15.0

_lock = threading.Lock()
_cache_expires_at: float = 0.0
_last_good: dict[str, Any] | None = None
_last_error_logged_at: float | None = None


def clear_cache() -> None:
    """Reset the shared-settings cache and error-log throttle (used by tests)."""
    global _cache_expires_at, _last_good, _last_error_logged_at
    with _lock:
        _cache_expires_at = 0.0
        _last_good = None
        _last_error_logged_at = None


def _is_gateway(config: Config | None) -> bool:
    role = ((config.role if config is not None else None) or os.getenv("ROLE", "all-in-one")).lower().strip()
    return role == "gateway"


def _core_credentials(config: Config | None) -> tuple[str | None, str | None]:
    if config is not None:
        return config.trackseerr_core_url, config.internal_core_secret
    url = os.getenv("TRACKSEERR_CORE_URL", "").rstrip("/") or None
    secret = os.getenv("INTERNAL_CORE_SECRET", "").strip() or None
    return url, secret


def _log_failure(msg: str, *args: Any) -> None:
    global _last_error_logged_at
    now = time.monotonic()
    with _lock:
        if _last_error_logged_at is not None and (now - _last_error_logged_at) < CACHE_SECONDS:
            return
        _last_error_logged_at = now
    logger.warning(msg, *args)


def _record_failure_and_last_good() -> dict[str, Any] | None:
    global _cache_expires_at
    with _lock:
        _cache_expires_at = time.monotonic() + FAILURE_BACKOFF_SECONDS
        return dict(_last_good) if _last_good is not None else None


def get_shared_settings(config: Config | None = None) -> dict[str, Any] | None:
    """Fetch Core's shared settings on the gateway, cached for 60 s.

    Returns ``None`` on non-gateway roles, or on failure when no prior value exists.
    Never raises: on failure logs at most once per minute, backs off for 15 s,
    and returns the last good value if any.
    """
    global _cache_expires_at, _last_good
    if not _is_gateway(config):
        return None

    now = time.monotonic()
    with _lock:
        if _cache_expires_at > now:
            return dict(_last_good) if _last_good is not None else None

    core_url, secret = _core_credentials(config)
    if not core_url or not secret:
        _log_failure("Gateway cannot fetch shared settings: TRACKSEERR_CORE_URL / INTERNAL_CORE_SECRET not set")
        return _record_failure_and_last_good()

    try:
        code, body = CoreClient(core_url=core_url, secret=secret).shared_settings()
    except Exception as exc:  # noqa: BLE001 - shared settings must fail open to local defaults
        _log_failure("Gateway shared-settings fetch failed (%s): %s", type(exc).__name__, exc)
        return _record_failure_and_last_good()

    if code != 200 or not isinstance(body, dict) or not body:
        _log_failure("Core returned unexpected status %s for shared-settings", code)
        return _record_failure_and_last_good()

    with _lock:
        _last_good = dict(body)
        _cache_expires_at = time.monotonic() + CACHE_SECONDS
    return dict(body)
