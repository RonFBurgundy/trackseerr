"""Discover event log mixin: what a user was shown and did with it, per artist, across every artist row.

Mixed into ``storage.Database`` (uses ``self._lock`` / ``self.conn``). Artists are keyed by ``clean_library_name``.
The Hidden gems row keeps its own log (``gem_event_store``); events with ``row_key == "gems"`` are ignored by the rest rule.
"""

from __future__ import annotations

import sqlite3
import time

DISCOVER_EVENTS = ("shown", "opened", "requested", "more", "hidden")
DISCOVER_EVENT_RETENTION_DAYS = 90
DISCOVER_PRUNE_INTERVAL_SECONDS = 3600.0
REST_MIN_DAYS = 3  # distinct days an artist was shown, with no interest, before it rests
REST_WINDOW_DAYS = 30  # shown days and interest are counted over this window
REST_DAYS = 14  # how long a rested artist stays out of the rows (counted from the last time it was shown)
FRESH_HOURS = 24  # artists first shown within this window get the scorer's freshness bonus


class DiscoverEventStoreMixin:
    def add_discover_event(self, user_id: str, row_key: str, artist_key: str, event: str) -> bool:
        """Record one event and prune the user's events older than 90 days. False when ``artist_key`` is empty."""
        if event not in DISCOVER_EVENTS:
            raise ValueError(f"unknown discover event: {event}")
        key = str(artist_key or "").strip()
        if not key:
            return False
        with self._lock:
            try:
                self.conn.execute(
                    "INSERT INTO user_discover_events (user_id, row_key, artist_key, event) VALUES (?, ?, ?, ?)",
                    (str(user_id), str(row_key or ""), key, event),
                )
                self._prune_discover_events(str(user_id))
                self.conn.commit()
            except sqlite3.Error:
                self.conn.rollback()
                raise
        return True

    def _prune_discover_events(self, user_id: str) -> None:
        """Delete this user's events past retention, at most once an hour per user (caller holds the lock)."""
        pruned_at: dict[str, float] = self.__dict__.setdefault("_discover_pruned_at", {})
        now = time.monotonic()
        last = pruned_at.get(user_id)
        if last is not None and now - last < DISCOVER_PRUNE_INTERVAL_SECONDS:
            return
        pruned_at[user_id] = now
        self.conn.execute(
            "DELETE FROM user_discover_events WHERE user_id = ? AND created_at < datetime('now', ?)",
            (user_id, f"-{DISCOVER_EVENT_RETENTION_DAYS} days"),
        )

    def add_discover_shown(self, user_id: str, row_key: str, artist_key: str) -> bool:
        """Record a ``shown`` event unless one exists for this artist in this row in the last 24 hours. True when recorded."""
        key = str(artist_key or "").strip()
        if not key:
            return False
        with self._lock:
            try:
                cur = self.conn.execute(
                    "INSERT INTO user_discover_events (user_id, row_key, artist_key, event) "
                    "SELECT ?, ?, ?, 'shown' WHERE NOT EXISTS ("
                    "SELECT 1 FROM user_discover_events WHERE user_id = ? AND row_key = ? AND artist_key = ? "
                    "AND event = 'shown' AND created_at >= datetime('now', '-24 hours'))",
                    (str(user_id), str(row_key or ""), key, str(user_id), str(row_key or ""), key),
                )
                recorded = cur.rowcount > 0
                if recorded:
                    self._prune_discover_events(str(user_id))
                self.conn.commit()
            except sqlite3.Error:
                self.conn.rollback()
                raise
        return recorded

    def discover_rest_state(self, user_id: str) -> tuple[set[str], set[str]]:
        """``(rested, fresh)`` artist keys from one query over the user's non-gems events.

        Rested: shown on 3+ different days in the last 30, no opened/requested/more in those 30 days, and last shown
        within the last 14 days (so the rest lifts 14 days after the last showing). Fresh: first shown in the last 24 hours.
        """
        with self._lock:
            rows = self.conn.execute(
                """
                SELECT artist_key,
                  COUNT(DISTINCT CASE WHEN event = 'shown' AND created_at >= datetime('now', ?) THEN date(created_at) END),
                  MAX(CASE WHEN event = 'shown' THEN created_at END),
                  MIN(CASE WHEN event = 'shown' THEN created_at END),
                  SUM(CASE WHEN event IN ('opened', 'requested', 'more') AND created_at >= datetime('now', ?) THEN 1 ELSE 0 END)
                FROM user_discover_events WHERE user_id = ? AND row_key != 'gems' GROUP BY artist_key
                """,
                (f"-{REST_WINDOW_DAYS} days", f"-{REST_WINDOW_DAYS} days", str(user_id)),
            ).fetchall()
            rested_cut, fresh_cut = self._discover_cutoffs()
        rested: set[str] = set()
        fresh: set[str] = set()
        for key, days, last_shown, first_shown, engaged in rows:
            if days >= REST_MIN_DAYS and not engaged and last_shown and str(last_shown) >= rested_cut:
                rested.add(str(key))
            if first_shown and str(first_shown) >= fresh_cut:
                fresh.add(str(key))
        return rested, fresh

    def _discover_cutoffs(self) -> tuple[str, str]:
        """SQLite-formatted timestamps for the end of a rest and the start of the freshness window (caller holds the lock)."""
        row = self.conn.execute(
            "SELECT datetime('now', ?), datetime('now', ?)", (f"-{REST_DAYS} days", f"-{FRESH_HOURS} hours")
        ).fetchone()
        return str(row[0]), str(row[1])
