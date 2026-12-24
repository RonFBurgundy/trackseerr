"""Hidden-gems event log mixin: what a user was shown and what they did with it, per artist.

Mixed into ``storage.Database`` (uses ``self._lock`` / ``self.conn``). Artists are keyed by ``clean_library_name``.
"""

from __future__ import annotations

import sqlite3

GEM_EVENTS = ("shown", "opened", "requested", "more", "hidden", "played")
GEM_EVENT_RETENTION_DAYS = 180


class GemEventStoreMixin:
    def add_gem_event(self, user_id: str, artist_key: str, event: str) -> bool:
        """Record one event and prune the user's events older than 180 days. False when ``artist_key`` is empty."""
        if event not in GEM_EVENTS:
            raise ValueError(f"unknown gem event: {event}")
        key = str(artist_key or "").strip()
        if not key:
            return False
        with self._lock:
            try:
                self.conn.execute(
                    "INSERT INTO user_gem_events (user_id, artist_key, event) VALUES (?, ?, ?)",
                    (str(user_id), key, event),
                )
                self.conn.execute(
                    "DELETE FROM user_gem_events WHERE created_at < datetime('now', ?)",
                    (f"-{GEM_EVENT_RETENTION_DAYS} days",),
                )
                self.conn.commit()
            except sqlite3.Error:
                self.conn.rollback()
                raise
        return True

    def gem_event_counts(self, user_id: str) -> dict[str, dict[str, int]]:
        """``{artist_key: {event: count}}`` for the user."""
        with self._lock:
            rows = self.conn.execute(
                "SELECT artist_key, event, COUNT(*) FROM user_gem_events WHERE user_id = ? GROUP BY artist_key, event",
                (str(user_id),),
            ).fetchall()
        out: dict[str, dict[str, int]] = {}
        for key, event, count in rows:
            out.setdefault(str(key), {})[str(event)] = int(count)
        return out
