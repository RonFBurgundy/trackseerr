"""ListenBrainz request helpers: the saved token for lookups, and a cool-down after 401/429 answers.

ListenBrainz limits anonymous calls per IP, so lookups send an admin's saved token when there is one. When it still
answers 401 or 429 the callers pause ListenBrainz for a while and use their other sources.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from typing import Any, Optional

logger = logging.getLogger(__name__)

TOKEN_MEMO_SECONDS = 10 * 60.0
COOLDOWN_SECONDS = 15 * 60.0
_COOLDOWN_STATUSES = (401, 429)

_lock = threading.Lock()
_token_memo: Optional[tuple[float, str]] = None
_cooldown_until = 0.0


def reset() -> None:
    """Forget the memoised token and any cool-down (tests, and after the token is changed)."""
    global _token_memo, _cooldown_until
    with _lock:
        _token_memo = None
        _cooldown_until = 0.0


def _find_token(db: Any) -> str:
    try:
        users = db.list_users()
    except Exception as exc:  # noqa: BLE001 - a broken user table must not break lookups; logged below
        logger.warning("listenbrainz_auth: could not list users: %s", type(exc).__name__)
        return ""
    ordered = sorted(users, key=lambda u: 0 if u.get("is_admin") else 1)
    for user in ordered:
        cfg = db.get_scrobble_config(str(user.get("id")))
        token = str((cfg or {}).get("listenbrainz_token") or "").strip()
        if token:
            return token
    return ""


def service_headers(db: Any) -> dict[str, str]:
    """``{"Authorization": "Token <t>"}`` for a saved ListenBrainz token (admins first), else ``{}``."""
    global _token_memo
    now = time.monotonic()
    with _lock:
        if _token_memo is not None and now - _token_memo[0] < TOKEN_MEMO_SECONDS:
            token = _token_memo[1]
            return {"Authorization": f"Token {token}"} if token else {}
    try:
        token = _find_token(db)
    except sqlite3.Error as exc:
        logger.warning("listenbrainz_auth: could not read the saved token: %s", type(exc).__name__)
        return {}
    with _lock:
        _token_memo = (now, token)
    return {"Authorization": f"Token {token}"} if token else {}


def note_failure(status: Optional[int]) -> None:
    """Start the cool-down when ``status`` is 401 or 429; logs one warning per cool-down."""
    global _cooldown_until
    if status not in _COOLDOWN_STATUSES:
        return
    now = time.monotonic()
    with _lock:
        already = now < _cooldown_until
        _cooldown_until = now + COOLDOWN_SECONDS
    if not already:
        logger.warning(
            "ListenBrainz answered HTTP %s; pausing ListenBrainz lookups for %d minutes (save a ListenBrainz token "
            "under Settings to avoid this)",
            status,
            int(COOLDOWN_SECONDS // 60),
        )


def cooling_down() -> bool:
    with _lock:
        return time.monotonic() < _cooldown_until
