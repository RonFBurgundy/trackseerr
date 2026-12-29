"""Short-lived in-process cache for expensive native library summary queries.

Entries are keyed by database path and summary kind, and invalidated whenever
either the TTL expires or a cheap SQLite rowid/count fingerprint changes.
"""

from __future__ import annotations

import copy
import threading
import time
from typing import Any, Callable, TypeVar

from trackseerr.storage import Database

T = TypeVar("T")

_lock = threading.Lock()
# (db_key, kind) -> (fingerprint, stored_at_monotonic, value)
_cache: dict[tuple[Any, str], tuple[tuple[Any, ...], float, Any]] = {}


def _db_key(db: Database) -> Any:
    db_path = getattr(db, "db_path", None)
    if db_path is None or str(db_path) == ":memory:":
        return (":memory:", id(db))
    return str(db_path)


def library_fingerprint(db: Database) -> tuple[Any, ...]:
    """Return a cheap structural fingerprint of the native library tables."""
    with db.reader() as conn:
        row = conn.execute(
            """
            SELECT
                (SELECT MAX(rowid) FROM library_artists),
                (SELECT COUNT(*) FROM library_artists),
                (SELECT MAX(rowid) FROM library_albums),
                (SELECT COUNT(*) FROM library_albums),
                (SELECT MAX(rowid) FROM library_tracks),
                (SELECT MAX(rowid) FROM library_files),
                (SELECT COUNT(*) FROM library_files)
            """
        ).fetchone()
    return tuple(row) if row is not None else ()


def cached_summary(
    kind: str,
    db: Database,
    compute: Callable[[], T],
    ttl_seconds: float,
) -> T:
    """Return a cached summary value if fingerprint and TTL match, else recompute.

    Values are deep-copied on return so callers cannot mutate cached state.
    """
    key = (_db_key(db), kind)
    fp = library_fingerprint(db)
    now = time.monotonic()
    with _lock:
        entry = _cache.get(key)
        if entry is not None:
            cached_fp, stored_at, value = entry
            if cached_fp == fp and (now - stored_at) < ttl_seconds:
                return copy.deepcopy(value)

    value = compute()
    with _lock:
        _cache[key] = (fp, time.monotonic(), copy.deepcopy(value))
    return copy.deepcopy(value)


def clear_summary_cache() -> None:
    """Clear all cached library summaries (intended for tests)."""
    with _lock:
        _cache.clear()
