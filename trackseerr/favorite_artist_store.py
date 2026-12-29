"""Favourite artists mixin: the artists a user picks at onboarding, which seed For Me and mixes until listens take over.

Mixed into ``storage.Database`` (uses ``self._lock`` / ``self.conn``). Picks are the user's own and never count as plays.
"""

from __future__ import annotations

import sqlite3
from typing import Any, Optional

from trackseerr.storage_common import clean_library_name

MAX_FAVORITE_ARTISTS = 50


class FavoriteArtistStoreMixin:
    def list_favorite_artists(self, user_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT artist_name, deezer_id, image_url, rating FROM user_favorite_artists "
                "WHERE user_id = ? ORDER BY position",
                (str(user_id),),
            ).fetchall()
        return [
            {"name": r[0], "deezer_id": r[1], "image_url": r[2], "rating": int(r[3])} for r in rows
        ]

    def favorite_artist_names(self, user_id: str) -> list[str]:
        return [a["name"] for a in self.list_favorite_artists(user_id)]

    def replace_favorite_artists(self, user_id: str, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Replace the user's picks (max 50, first of each cleaned name wins) and mark onboarding done."""
        seen: set[str] = set()
        rows: list[tuple[Any, ...]] = []
        for item in items:
            name = str(item.get("name") or "").strip()
            clean = clean_library_name(name)
            if not clean or clean in seen:
                continue
            rating = int(item.get("rating") or 5)
            if not 1 <= rating <= 5:
                raise ValueError(f"rating must be between 1 and 5, got {rating}")
            seen.add(clean)
            rows.append(
                (
                    str(user_id), name, clean, str(item.get("deezer_id") or ""),
                    str(item.get("image_url") or ""), len(rows), rating,
                )
            )
            if len(rows) >= MAX_FAVORITE_ARTISTS:
                break
        with self._lock:
            try:
                self.conn.execute("DELETE FROM user_favorite_artists WHERE user_id = ?", (str(user_id),))
                self.conn.executemany(
                    "INSERT INTO user_favorite_artists "
                    "(user_id, artist_name, clean_name, deezer_id, image_url, position, rating) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    rows,
                )
                self.conn.execute(
                    "UPDATE users SET onboarding_done_at = COALESCE(onboarding_done_at, CURRENT_TIMESTAMP) WHERE id = ?",
                    (str(user_id),),
                )
                self.conn.commit()
            except sqlite3.Error:
                self.conn.rollback()
                raise
        return self.list_favorite_artists(user_id)

    def add_favorite_artist(self, user_id: str, name: str, mbid: Optional[str] = None, rating: int = 4) -> bool:
        """Add one pick without touching the rest of the list; True when it is new.

        A pick that already exists keeps its rating unless ``rating`` is higher. ``mbid`` is accepted for callers that
        have one but picks are stored by name, so it is not saved. A full list (50) refuses a new pick (returns False).
        """
        display = str(name or "").strip()
        clean = clean_library_name(display)
        if not clean:
            return False
        rating = max(1, min(5, int(rating)))
        with self._lock:
            try:
                row = self.conn.execute(
                    "SELECT rating FROM user_favorite_artists WHERE user_id = ? AND clean_name = ?", (str(user_id), clean)
                ).fetchone()
                if row is not None:
                    if rating > int(row[0]):
                        self.conn.execute(
                            "UPDATE user_favorite_artists SET rating = ? WHERE user_id = ? AND clean_name = ?",
                            (rating, str(user_id), clean),
                        )
                        self.conn.commit()
                    return False
                count, top = self.conn.execute(
                    "SELECT COUNT(*), COALESCE(MAX(position), -1) FROM user_favorite_artists WHERE user_id = ?",
                    (str(user_id),),
                ).fetchone()
                if int(count) >= MAX_FAVORITE_ARTISTS:
                    return False
                self.conn.execute(
                    "INSERT INTO user_favorite_artists "
                    "(user_id, artist_name, clean_name, deezer_id, image_url, position, rating) "
                    "VALUES (?, ?, ?, '', '', ?, ?)",
                    (str(user_id), display, clean, int(top) + 1, rating),
                )
                self.conn.commit()
            except sqlite3.Error:
                self.conn.rollback()
                raise
        return True

    def remove_favorite_artist(self, user_id: str, name: str) -> bool:
        """Drop one pick by name (server ratings already sent are never cleared); True when a row was removed."""
        clean = clean_library_name(name)
        if not clean:
            return False
        with self._lock:
            cur = self.conn.execute(
                "DELETE FROM user_favorite_artists WHERE user_id = ? AND clean_name = ?", (str(user_id), clean)
            )
            self.conn.commit()
            return cur.rowcount > 0

    def mark_onboarding_done(self, user_id: str) -> None:
        with self._lock:
            self.conn.execute(
                "UPDATE users SET onboarding_done_at = COALESCE(onboarding_done_at, CURRENT_TIMESTAMP) WHERE id = ?",
                (str(user_id),),
            )
            self.conn.commit()

    def reset_onboarding(self, user_id: str) -> None:
        """Clears the onboarding mark so the pick-artists prompt shows again; picks are kept."""
        with self._lock:
            self.conn.execute("UPDATE users SET onboarding_done_at = NULL WHERE id = ?", (str(user_id),))
            self.conn.commit()

    def onboarding_done_at(self, user_id: str) -> str | None:
        with self._lock:
            row = self.conn.execute("SELECT onboarding_done_at FROM users WHERE id = ?", (str(user_id),)).fetchone()
        return str(row[0]) if row and row[0] else None

    # -- handing picks to media servers as ratings (opt-in) ------------------------------------------------------

    def share_favorite_ratings(self, user_id: str) -> bool:
        with self._lock:
            row = self.conn.execute("SELECT share_favorite_ratings FROM users WHERE id = ?", (str(user_id),)).fetchone()
        return bool(row and row[0])

    def set_share_favorite_ratings(self, user_id: str, share: bool) -> None:
        with self._lock:
            self.conn.execute(
                "UPDATE users SET share_favorite_ratings = ? WHERE id = ?", (1 if share else 0, str(user_id))
            )
            self.conn.commit()

    def get_favorite_rating_sent(self, user_id: str, server_id: str, clean_name: str) -> Optional[dict[str, Any]]:
        with self._lock:
            row = self.conn.execute(
                "SELECT item_id, rating, status, detail FROM favorite_artist_ratings_sent "
                "WHERE user_id = ? AND server_id = ? AND clean_name = ?",
                (str(user_id), str(server_id), clean_name),
            ).fetchone()
        if row is None:
            return None
        return {"item_id": row[0], "rating": int(row[1]), "status": row[2], "detail": row[3]}

    def record_favorite_rating_sent(
        self, user_id: str, server_id: str, clean_name: str, *, item_id: str, rating: int, status: str, detail: str = ""
    ) -> None:
        with self._lock:
            self.conn.execute(
                "INSERT INTO favorite_artist_ratings_sent "
                "(user_id, server_id, clean_name, item_id, rating, status, detail, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP) "
                "ON CONFLICT(user_id, server_id, clean_name) DO UPDATE SET item_id = excluded.item_id, "
                "rating = excluded.rating, status = excluded.status, detail = excluded.detail, "
                "updated_at = CURRENT_TIMESTAMP",
                (str(user_id), str(server_id), clean_name, item_id, int(rating), status, detail[:300]),
            )
            self.conn.commit()

    def list_favorite_rating_status(self, user_id: str) -> list[dict[str, Any]]:
        """Status rows for the user's current picks, one per pick per server, in pick order."""
        with self._lock:
            rows = self.conn.execute(
                "SELECT f.artist_name, s.server_id, s.status, s.detail, s.rating, s.updated_at "
                "FROM favorite_artist_ratings_sent s "
                "JOIN user_favorite_artists f ON f.user_id = s.user_id AND f.clean_name = s.clean_name "
                "WHERE s.user_id = ? ORDER BY f.position, s.server_id",
                (str(user_id),),
            ).fetchall()
        return [
            {"artist_name": r[0], "server_id": r[1], "status": r[2], "detail": r[3], "rating": int(r[4]), "updated_at": r[5]}
            for r in rows
        ]
