"""Discovery feedback mixin: a user's liked/hidden genres and "more like this" / "not for me" artists.

Mixed into ``storage.Database`` (uses ``self._lock`` / ``self.conn``). Everything is per user. Genres are stored by
``genre_key`` with the official MusicBrainz name for display; artists by ``clean_library_name``.
"""

from __future__ import annotations

import sqlite3
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any

from trackseerr.storage_common import clean_library_name
from trackseerr.tag_options import clean_genres
from trackseerr.text_fold import genre_key

FEEDBACK_KINDS = ("like_genre", "hide_genre", "more_artist", "hide_artist")
_OPPOSITE = {
    "like_genre": "hide_genre",
    "hide_genre": "like_genre",
    "more_artist": "hide_artist",
    "hide_artist": "more_artist",
}
_GENRE_KINDS = frozenset({"like_genre", "hide_genre"})
MAX_GENRE_PREFS = 50
_GENRE_WEIGHTS = (3, 2, 1)


def _feedback_target(kind: str, name: str) -> tuple[str, str] | None:
    """The (key, display name) a feedback row is stored under, or None when ``name`` is not usable."""
    if kind in _GENRE_KINDS:
        found = clean_genres([name], limit=1)
        return (genre_key(found[0]), found[0]) if found else None
    clean = clean_library_name(name)
    display = str(name or "").strip()
    return (clean, display) if clean and display else None


class DiscoveryFeedbackStoreMixin:
    def list_discovery_feedback(self, user_id: str) -> dict[str, list[dict[str, Any]]]:
        """Every feedback row for the user by kind, newest first: ``{"key", "name", "created_at"}``."""
        out: dict[str, list[dict[str, Any]]] = {kind: [] for kind in FEEDBACK_KINDS}
        with self._lock:
            rows = self.conn.execute(
                "SELECT kind, target_key, display_name, created_at FROM user_discovery_feedback "
                "WHERE user_id = ? ORDER BY created_at DESC, rowid DESC",
                (str(user_id),),
            ).fetchall()
        for kind, key, name, created in rows:
            out[kind].append({"key": key, "name": name, "created_at": created})
        return out

    def add_discovery_feedback(self, user_id: str, kind: str, name: str) -> bool:
        """Store one piece of feedback, replacing its opposite. False when ``name`` is not a usable target."""
        if kind not in _OPPOSITE:
            raise ValueError(f"unknown feedback kind: {kind}")
        target = _feedback_target(kind, name)
        if target is None:
            return False
        key, display = target
        with self._lock:
            try:
                self.conn.execute(
                    "DELETE FROM user_discovery_feedback WHERE user_id = ? AND kind = ? AND target_key = ?",
                    (str(user_id), _OPPOSITE[kind], key),
                )
                self.conn.execute(
                    "INSERT INTO user_discovery_feedback (user_id, kind, target_key, display_name) "
                    "VALUES (?, ?, ?, ?) ON CONFLICT(user_id, kind, target_key) DO UPDATE SET "
                    "display_name = excluded.display_name, created_at = CURRENT_TIMESTAMP",
                    (str(user_id), kind, key, display),
                )
                self.conn.commit()
            except sqlite3.Error:
                self.conn.rollback()
                raise
        return True

    def remove_discovery_feedback(self, user_id: str, kind: str, key: str) -> bool:
        """Delete one feedback row; True when a row was removed."""
        with self._lock:
            cur = self.conn.execute(
                "DELETE FROM user_discovery_feedback WHERE user_id = ? AND kind = ? AND target_key = ?",
                (str(user_id), kind, key),
            )
            self.conn.commit()
            return cur.rowcount > 0

    def replace_genre_prefs(self, user_id: str, liked: list[str], hidden: list[str]) -> None:
        """Replace the user's liked and hidden genres in one transaction (hidden wins, 50 each)."""
        hidden_names = clean_genres(list(hidden), limit=MAX_GENRE_PREFS)
        hidden_keys = {genre_key(g) for g in hidden_names}
        liked_names = [g for g in clean_genres(list(liked)) if genre_key(g) not in hidden_keys][:MAX_GENRE_PREFS]
        rows = [(str(user_id), "like_genre", genre_key(g), g) for g in liked_names]
        rows += [(str(user_id), "hide_genre", genre_key(g), g) for g in hidden_names]
        with self._lock:
            try:
                self.conn.execute(
                    "DELETE FROM user_discovery_feedback WHERE user_id = ? AND kind IN ('like_genre', 'hide_genre')",
                    (str(user_id),),
                )
                self.conn.executemany(
                    "INSERT INTO user_discovery_feedback (user_id, kind, target_key, display_name) VALUES (?, ?, ?, ?)",
                    rows,
                )
                self.conn.commit()
            except sqlite3.Error:
                self.conn.rollback()
                raise


def _library_artist_genres(db: Any, clean_name: str) -> list[str]:
    """Clean genres (top 3) from the library row for a clean artist name; never touches the network."""
    with db._lock:
        row = db.conn.execute("SELECT genres FROM library_artists WHERE clean_name = ? LIMIT 1", (clean_name,)).fetchone()
    return clean_genres(row[0], limit=3) if row and row[0] else []


def _add_scores(scores: Counter, genres: list[str], weight: int) -> None:
    for pos, genre in enumerate(genres[: len(_GENRE_WEIGHTS)]):
        scores[genre] += _GENRE_WEIGHTS[pos] * weight


def suggested_genres(db: Any, user_id: str, limit: int = 24) -> list[str]:
    """Official genre names to offer at onboarding, best first, from local data only (no network).

    Scored from the user's top listened artists (last 365 days, weighted by plays), their favourite artists
    (weighted by rating) and, as a fallback, the whole library's genres.
    """
    scores: Counter = Counter()
    since = (datetime.now(timezone.utc) - timedelta(days=365)).strftime("%Y-%m-%dT%H:%M:%SZ")
    for entry in db.top_artists(str(user_id), since, limit=50):
        _add_scores(scores, _library_artist_genres(db, clean_library_name(entry["artist"])), max(1, int(entry["plays"])))
    for fav in db.list_favorite_artists(str(user_id)):
        _add_scores(scores, _library_artist_genres(db, clean_library_name(fav["name"])), max(1, int(fav["rating"])))
    if not scores:
        with db._lock:
            rows = db.conn.execute(
                "SELECT genres FROM library_artists WHERE genres IS NOT NULL AND genres <> ''"
            ).fetchall()
        for (raw,) in rows:
            _add_scores(scores, clean_genres(raw, limit=3), 1)
    ranked = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
    return [name for name, _ in ranked[:limit]]
