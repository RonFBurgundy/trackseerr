"""Process-wide READ_ONLY=1 guard for outbound actions."""

import logging
import os
import threading

from trackseerr.config import _parse_bool

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_blocked_actions: set[str] = set()


class ReadOnlyBlocked(RuntimeError):
    """Raised when an outbound action is attempted while READ_ONLY=1."""

    def __init__(self, message: str = "READ_ONLY=1: outbound action blocked") -> None:
        super().__init__(message)


def is_read_only() -> bool:
    """Return True when READ_ONLY is enabled in the process environment."""
    return _parse_bool(os.getenv("READ_ONLY"), False)


def log_blocked(action: str) -> None:
    """Log a warning once per action name per process when READ_ONLY=1 blocks it."""
    with _lock:
        if action in _blocked_actions:
            return
        _blocked_actions.add(action)
    logger.warning("READ_ONLY=1: blocked %s", action)
