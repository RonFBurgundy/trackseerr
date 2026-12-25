"""One throttled, escalating reconnect shared by health checks and searches."""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Optional

logger = logging.getLogger(__name__)

RECONNECT_INTERVAL_S = 600.0

_LOCK = threading.Lock()
_ATTEMPTS: dict[str, tuple[float, int]] = {}


def maybe_reconnect(key: str, driver: Any, now: Optional[float] = None) -> bool:
    """Attempts a throttled, escalating slskd reconnect for ``key``.

    First attempt calls ``driver.reconnect()``; subsequent attempts after
    ``RECONNECT_INTERVAL_S`` call ``driver.reconnect(force=True)``.
    """
    if now is None:
        now = time.monotonic()

    with _LOCK:
        entry = _ATTEMPTS.get(key)
        if entry is not None and (now - entry[0]) < RECONNECT_INTERVAL_S:
            return False
        count = entry[1] if entry is not None else 0
        _ATTEMPTS[key] = (now, count + 1)

    force = count > 0
    logger.info(
        "Soulseek offline on %s: reconnect attempt %d%s",
        key,
        count + 1,
        " (disconnect first)" if force else "",
    )
    return bool(driver.reconnect(force=True) if force else driver.reconnect())


def clear(key: str) -> None:
    """Clears reconnect state for ``key`` once slskd is healthy again."""
    with _LOCK:
        _ATTEMPTS.pop(key, None)


def reset_for_tests() -> None:
    """Clears all tracked reconnect attempts for tests."""
    with _LOCK:
        _ATTEMPTS.clear()
