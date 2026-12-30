"""Media servers store mixin for TrackSeerr database.

Provides CRUD and login-server selection for the ``media_servers`` table.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import uuid
from typing import Any, Iterable, Optional

logger = logging.getLogger(__name__)

MEDIA_SERVER_KINDS = ("plex", "subsonic", "jellyfin")
_SOURCES = ("settings", "env")
_EDITABLE = (
    "name",
    "url",
    "username",
    "password",
    "api_key",
    "credentials_type",
    "music_section",
    "verify_ssl",
    "enabled",
    "use_refresh",
    "use_playlists",
    "use_users",
    "use_scrobbles",
    "use_ratings",
    "use_rating_issues",
    "rating_issue_max_stars",
    "rating_issue_existing",
    "rating_issue_clear_on_fix",
    "rating_issue_albums",
    "link_url",
    "sort_order",
)
_BOOL_COLUMNS = (
    "verify_ssl",
    "enabled",
    "use_refresh",
    "use_playlists",
    "use_users",
    "use_scrobbles",
    "use_ratings",
    "use_rating_issues",
    "rating_issue_existing",
    "rating_issue_clear_on_fix",
    "rating_issue_albums",
    "is_login",
)
_COLUMNS = (
    "id, kind, source, name, url, username, password, api_key, credentials_type, "
    "music_section, verify_ssl, enabled, use_refresh, use_playlists, use_users, "
    "use_scrobbles, use_ratings, use_rating_issues, rating_issue_max_stars, rating_issue_existing, "
    "rating_issue_clear_on_fix, rating_issue_albums, is_login, path_mapping_json, link_url, sort_order, created_at, updated_at"
)


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    """Convert a ``media_servers`` SQLite row into a typed dictionary."""
    data = dict(row)
    for col in _BOOL_COLUMNS:
        data[col] = bool(data[col])
    data["sort_order"] = int(data["sort_order"])
    data["rating_issue_max_stars"] = int(data["rating_issue_max_stars"])
    raw_mapping = data.pop("path_mapping_json", "") or ""
    mapping: Optional[dict[str, Any]] = None
    if raw_mapping:
        try:
            parsed = json.loads(raw_mapping)
            if isinstance(parsed, dict):
                mapping = parsed
            else:
                logger.warning("Ignoring non-dict path mapping for media server %s", data.get("id"))
        except json.JSONDecodeError:
            logger.warning("Ignoring invalid JSON path mapping for media server %s", data.get("id"))
    data["path_mapping"] = mapping
    return data


def _coerce_editable(key: str, value: Any) -> Any:
    """Validate and coerce an editable ``media_servers`` column value for SQLite storage."""
    if key == "name":
        cleaned = str(value or "").strip()
        if not cleaned:
            raise ValueError("Media server name must not be blank")
        return cleaned
    if key in _BOOL_COLUMNS:
        return int(bool(value))
    if key == "sort_order":
        return 0 if value is None else int(value)
    if key == "rating_issue_max_stars":
        return 1 if value is None else int(value)
    return str(value if value is not None else "")


class MediaServerStoreMixin:
    """Mixin for Database providing ``media_servers`` store operations."""

    def list_media_server_rows(self) -> list[dict[str, Any]]:
        """Return all media server rows ordered by sort_order, created_at, id."""
        with self.reader() as conn:
            rows = conn.execute(
                f"SELECT {_COLUMNS} FROM media_servers ORDER BY sort_order, created_at, id"
            ).fetchall()
        return [_row_to_dict(row) for row in rows]

    def get_media_server_row(self, server_id: str) -> Optional[dict[str, Any]]:
        """Return a single media server row by ID, or None if not found."""
        if not server_id:
            return None
        with self.reader() as conn:
            row = conn.execute(
                f"SELECT {_COLUMNS} FROM media_servers WHERE id = ?",
                (str(server_id),),
            ).fetchone()
        return _row_to_dict(row) if row else None

    def insert_media_server_row(self, values: dict[str, Any]) -> dict[str, Any]:
        """Insert a new media server row and return the stored dictionary."""
        kind = str(values.get("kind") or "").strip()
        if kind not in MEDIA_SERVER_KINDS:
            raise ValueError(f"Unsupported media server kind: {kind!r}")

        name = _coerce_editable("name", values.get("name"))

        raw_source = values.get("source")
        source = "settings" if raw_source is None else str(raw_source).strip()
        if source not in _SOURCES:
            raise ValueError(f"Unsupported media server source: {source!r}")

        raw_id = values.get("id")
        cleaned_id = str(raw_id).strip() if raw_id is not None else ""
        server_id = cleaned_id or uuid.uuid4().hex

        cols = ["id", "kind", "source", "name"]
        params: list[Any] = [server_id, kind, source, name]
        for key in _EDITABLE:
            if key != "name" and key in values and values[key] is not None:
                cols.append(key)
                params.append(_coerce_editable(key, values[key]))

        placeholders = ", ".join("?" for _ in cols)
        with self._lock:
            self.conn.execute(
                f"INSERT INTO media_servers ({', '.join(cols)}) VALUES ({placeholders})",
                params,
            )
            self.conn.commit()
            row = self.conn.execute(
                f"SELECT {_COLUMNS} FROM media_servers WHERE id = ?",
                (server_id,),
            ).fetchone()
        assert row is not None
        return _row_to_dict(row)

    def update_media_server_row(self, server_id: str, values: dict[str, Any]) -> Optional[dict[str, Any]]:
        """Update editable columns present in ``values`` and return the updated row, or None if missing."""
        if not server_id:
            return None

        set_clauses: list[str] = []
        params: list[Any] = []
        for key in _EDITABLE:
            if key in values:
                set_clauses.append(f"{key} = ?")
                params.append(_coerce_editable(key, values[key]))
        set_clauses.append("updated_at = CURRENT_TIMESTAMP")
        params.append(str(server_id))

        with self._lock:
            cur = self.conn.execute(
                f"UPDATE media_servers SET {', '.join(set_clauses)} WHERE id = ?",
                params,
            )
            self.conn.commit()
            if cur.rowcount == 0:
                return None
            row = self.conn.execute(
                f"SELECT {_COLUMNS} FROM media_servers WHERE id = ?",
                (str(server_id),),
            ).fetchone()
        return _row_to_dict(row) if row else None

    def delete_media_server_row(self, server_id: str) -> bool:
        """Delete a media server row by ID along with its rating flags and sweep rows."""
        if not server_id:
            return False
        sid = str(server_id)
        with self._lock:
            self.conn.execute("DELETE FROM media_rating_flags WHERE server_id = ?", (sid,))
            self.conn.execute("DELETE FROM media_rating_sweeps WHERE server_id = ?", (sid,))
            cur = self.conn.execute("DELETE FROM media_servers WHERE id = ?", (sid,))
            self.conn.commit()
            return cur.rowcount > 0

    def set_login_media_server(self, server_id: Optional[str]) -> None:
        """Select the unique Plex login server (or clear all when ``server_id`` is None) in one transaction."""
        with self._lock:
            if server_id is not None:
                row = self.conn.execute(
                    "SELECT kind FROM media_servers WHERE id = ?",
                    (str(server_id),),
                ).fetchone()
                if row is None:
                    raise ValueError(f"Media server {server_id!r} does not exist")
                if row["kind"] != "plex":
                    raise ValueError("Only Plex media servers can be used for login")
            try:
                self.conn.execute("UPDATE media_servers SET is_login = 0")
                if server_id is not None:
                    self.conn.execute(
                        "UPDATE media_servers SET is_login = 1 WHERE id = ?",
                        (str(server_id),),
                    )
                self.conn.commit()
            except sqlite3.Error:
                self.conn.rollback()
                raise

    def set_media_server_row_path_mapping(self, server_id: str, mapping: Optional[dict[str, Any]]) -> None:
        """Save (or with None clear) the path mapping for a media server row."""
        raw = json.dumps(mapping) if mapping else ""
        with self._lock:
            self.conn.execute(
                "UPDATE media_servers SET path_mapping_json = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (raw, str(server_id)),
            )
            self.conn.commit()

    def get_rating_flag(self, server_id: str, user_id: str, item_id: str) -> Optional[dict[str, Any]]:
        """Return a stored low-rating flag row for ``(server_id, user_id, item_id)``, or None."""
        with self.reader() as conn:
            row = conn.execute(
                "SELECT server_id, user_id, item_id, stars, track_id, issue_id, clear_requested, "
                "first_seen_at, updated_at "
                "FROM media_rating_flags WHERE server_id = ? AND user_id = ? AND item_id = ?",
                (server_id, user_id, item_id),
            ).fetchone()
        return dict(row) if row else None

    def request_rating_clear(self, issue_id: str) -> int:
        """Mark all low-rating flags tied to ``issue_id`` for rating removal on the next sweep."""
        with self._lock:
            cur = self.conn.execute(
                "UPDATE media_rating_flags SET clear_requested = 1, updated_at = CURRENT_TIMESTAMP "
                "WHERE issue_id = ?",
                (str(issue_id),),
            )
            self.conn.commit()
            return cur.rowcount

    def cancel_rating_clears(self, server_id: str, user_id: str) -> int:
        """Drop queued rating removals for ``(server_id, user_id)``, keeping the flags."""
        with self._lock:
            cur = self.conn.execute(
                "UPDATE media_rating_flags SET clear_requested = 0, updated_at = CURRENT_TIMESTAMP "
                "WHERE server_id = ? AND user_id = ? AND clear_requested = 1",
                (server_id, user_id),
            )
            self.conn.commit()
            return cur.rowcount

    def list_rating_clears(self, server_id: str, user_id: str) -> list[dict[str, Any]]:
        """Return low-rating flags for ``(server_id, user_id)`` waiting to have their Plex star cleared."""
        with self.reader() as conn:
            rows = conn.execute(
                "SELECT server_id, user_id, item_id, stars, track_id, issue_id, clear_requested, "
                "first_seen_at, updated_at "
                "FROM media_rating_flags WHERE server_id = ? AND user_id = ? AND clear_requested = 1",
                (server_id, user_id),
            ).fetchall()
        return [dict(r) for r in rows]

    def delete_rating_flag(self, server_id: str, user_id: str, item_id: str) -> None:
        """Delete a single low-rating flag row for ``(server_id, user_id, item_id)``."""
        with self._lock:
            self.conn.execute(
                "DELETE FROM media_rating_flags WHERE server_id = ? AND user_id = ? AND item_id = ?",
                (server_id, user_id, item_id),
            )
            self.conn.commit()

    def list_rating_flags_for_server(self, server_id: str) -> list[dict[str, Any]]:
        """Return all low-rating flag rows for ``server_id``."""
        with self.reader() as conn:
            rows = conn.execute(
                "SELECT server_id, user_id, item_id, stars, track_id, issue_id, clear_requested, "
                "first_seen_at, updated_at "
                "FROM media_rating_flags WHERE server_id = ?",
                (server_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def _pick_merged_issue_id(
        self, dst_issue_id: Optional[str], src_issue_id: Optional[str]
    ) -> Optional[str]:
        """Choose which issue_id to retain when merging two rating flags for the same item."""
        if not dst_issue_id:
            return src_issue_id
        if not src_issue_id or dst_issue_id == src_issue_id:
            return dst_issue_id
        rows = self.conn.execute(
            "SELECT id, status, created_at, rowid FROM media_issues WHERE id IN (?, ?)",
            (dst_issue_id, src_issue_id),
        ).fetchall()
        if len(rows) == 1:
            return str(rows[0]["id"])
        if len(rows) < 2:
            return dst_issue_id
        older, newer = sorted(rows, key=lambda r: (str(r["created_at"] or ""), int(r["rowid"])))
        if older["status"] in ("resolved", "closed") and newer["status"] not in ("resolved", "closed"):
            return str(older["id"])
        return dst_issue_id

    def reassign_rating_flag(
        self, server_id: str, from_user_id: str, to_user_id: str, item_id: str
    ) -> None:
        """Move a low-rating flag from ``from_user_id`` to ``to_user_id``, merging if target exists."""
        if from_user_id == to_user_id:
            return
        with self._lock:
            src = self.conn.execute(
                "SELECT track_id, issue_id, clear_requested FROM media_rating_flags "
                "WHERE server_id = ? AND user_id = ? AND item_id = ?",
                (server_id, from_user_id, item_id),
            ).fetchone()
            if src is None:
                return
            dst = self.conn.execute(
                "SELECT track_id, issue_id, clear_requested FROM media_rating_flags "
                "WHERE server_id = ? AND user_id = ? AND item_id = ?",
                (server_id, to_user_id, item_id),
            ).fetchone()
            if dst is None:
                self.conn.execute(
                    "UPDATE media_rating_flags SET user_id = ?, updated_at = CURRENT_TIMESTAMP "
                    "WHERE server_id = ? AND user_id = ? AND item_id = ?",
                    (to_user_id, server_id, from_user_id, item_id),
                )
            else:
                merged_clear = max(int(src["clear_requested"] or 0), int(dst["clear_requested"] or 0))
                merged_track = dst["track_id"] or src["track_id"]
                merged_issue = self._pick_merged_issue_id(dst["issue_id"], src["issue_id"])
                self.conn.execute(
                    "UPDATE media_rating_flags SET clear_requested = ?, track_id = ?, issue_id = ?, "
                    "updated_at = CURRENT_TIMESTAMP "
                    "WHERE server_id = ? AND user_id = ? AND item_id = ?",
                    (merged_clear, merged_track, merged_issue, server_id, to_user_id, item_id),
                )
                self.conn.execute(
                    "DELETE FROM media_rating_flags WHERE server_id = ? AND user_id = ? AND item_id = ?",
                    (server_id, from_user_id, item_id),
                )
            self.conn.commit()

    def find_cleared_rating_flag(
        self, server_id: str, item_id: str, user_ids: Iterable[str]
    ) -> Optional[dict[str, Any]]:
        """Return a pending-clear flag for ``(server_id, item_id)`` owned by ``user_ids`` on a resolved/closed issue."""
        uids = [str(u) for u in user_ids if u]
        if not uids:
            return None
        placeholders = ",".join("?" for _ in uids)
        with self.reader() as conn:
            row = conn.execute(
                "SELECT f.server_id, f.user_id, f.item_id, f.stars, f.track_id, f.issue_id, "
                "f.clear_requested, f.first_seen_at, f.updated_at, i.status AS issue_status "
                "FROM media_rating_flags f "
                "JOIN media_issues i ON i.id = f.issue_id "
                f"WHERE f.server_id = ? AND f.item_id = ? AND f.user_id IN ({placeholders}) "
                "AND f.clear_requested = 1 "
                "AND i.status IN ('resolved', 'closed') "
                "ORDER BY f.updated_at DESC, f.rowid DESC LIMIT 1",
                (server_id, item_id, *uids),
            ).fetchone()
        return dict(row) if row else None

    def upsert_rating_flag(
        self,
        server_id: str,
        user_id: str,
        item_id: str,
        stars: float,
        track_id: Optional[str],
        issue_id: Optional[str],
        clear_requested: Optional[int] = None,
    ) -> None:
        """Insert or update a low-rating flag, preserving non-NULL ``track_id``/``issue_id`` when None is passed."""
        clear_param = None if clear_requested is None else (1 if clear_requested else 0)
        with self._lock:
            self.conn.execute(
                "INSERT INTO media_rating_flags "
                "(server_id, user_id, item_id, stars, track_id, issue_id, clear_requested) "
                "VALUES (?, ?, ?, ?, ?, ?, COALESCE(?, 0)) "
                "ON CONFLICT(server_id, user_id, item_id) DO UPDATE SET "
                "stars = excluded.stars, "
                "updated_at = CURRENT_TIMESTAMP, "
                "track_id = COALESCE(excluded.track_id, media_rating_flags.track_id), "
                "issue_id = COALESCE(excluded.issue_id, media_rating_flags.issue_id), "
                "clear_requested = COALESCE(?, media_rating_flags.clear_requested)",
                (server_id, user_id, item_id, float(stars), track_id, issue_id, clear_param, clear_param),
            )
            self.conn.commit()

    def delete_rating_flags_except(
        self, server_id: str, user_id: str, keep_item_ids: Iterable[str]
    ) -> int:
        """Delete a user's unqueued rating flags on a server whose ``item_id`` is not in ``keep_item_ids``."""
        keep_set = set(keep_item_ids)
        with self._lock:
            if not keep_set:
                cur = self.conn.execute(
                    "DELETE FROM media_rating_flags WHERE server_id = ? AND user_id = ? AND clear_requested = 0",
                    (server_id, user_id),
                )
                self.conn.commit()
                return cur.rowcount
            if len(keep_set) <= 500:
                keep_list = sorted(keep_set)
                placeholders = ", ".join("?" for _ in keep_list)
                cur = self.conn.execute(
                    f"DELETE FROM media_rating_flags WHERE server_id = ? AND user_id = ? "
                    f"AND clear_requested = 0 AND item_id NOT IN ({placeholders})",
                    [server_id, user_id, *keep_list],
                )
                self.conn.commit()
                return cur.rowcount
            existing = [
                r[0]
                for r in self.conn.execute(
                    "SELECT item_id FROM media_rating_flags "
                    "WHERE server_id = ? AND user_id = ? AND clear_requested = 0",
                    (server_id, user_id),
                ).fetchall()
            ]
            to_delete = [item_id for item_id in existing if item_id not in keep_set]
            deleted = 0
            for i in range(0, len(to_delete), 500):
                chunk = to_delete[i : i + 500]
                placeholders = ", ".join("?" for _ in chunk)
                cur = self.conn.execute(
                    f"DELETE FROM media_rating_flags WHERE server_id = ? AND user_id = ? "
                    f"AND clear_requested = 0 AND item_id IN ({placeholders})",
                    [server_id, user_id, *chunk],
                )
                deleted += cur.rowcount
            self.conn.commit()
            return deleted

    def get_rating_sweep(self, server_id: str, user_id: str) -> Optional[dict[str, Any]]:
        """Return the sweep state row for ``(server_id, user_id)``, or None."""
        with self.reader() as conn:
            row = conn.execute(
                "SELECT server_id, user_id, seeded_at, last_swept_at "
                "FROM media_rating_sweeps WHERE server_id = ? AND user_id = ?",
                (server_id, user_id),
            ).fetchone()
        return dict(row) if row else None

    def mark_rating_sweep(self, server_id: str, user_id: str, now_iso: str) -> None:
        """Record a rating sweep timestamp, preserving ``seeded_at`` on subsequent sweeps."""
        with self._lock:
            self.conn.execute(
                "INSERT INTO media_rating_sweeps (server_id, user_id, seeded_at, last_swept_at) "
                "VALUES (?, ?, ?, ?) "
                "ON CONFLICT(server_id, user_id) DO UPDATE SET last_swept_at = excluded.last_swept_at",
                (server_id, user_id, now_iso, now_iso),
            )
            self.conn.commit()

    def copy_rating_sweep(
        self, server_id: str, user_id: str, seeded_at: str, last_swept_at: str
    ) -> None:
        """Insert an initial sweep state row for ``(server_id, user_id)`` if absent."""
        with self._lock:
            self.conn.execute(
                "INSERT OR IGNORE INTO media_rating_sweeps (server_id, user_id, seeded_at, last_swept_at) "
                "VALUES (?, ?, ?, ?)",
                (server_id, user_id, seeded_at, last_swept_at),
            )
            self.conn.commit()

    def find_open_rating_issue_for_track(self, track_id: str) -> Optional[dict[str, Any]]:
        """Return the newest open/in-progress ``low_rating`` issue for ``track_id``, or None."""
        with self.reader() as conn:
            row = conn.execute(
                "SELECT * FROM media_issues "
                "WHERE issue_type = 'low_rating' AND track_id = ? AND status IN ('open', 'in_progress') "
                "ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (track_id,),
            ).fetchone()
        return dict(row) if row else None

    def find_open_rating_issue_for_album(self, album_id: str) -> Optional[dict[str, Any]]:
        """Return the newest open/in-progress album-level ``low_rating`` issue for ``album_id``, or None."""
        with self.reader() as conn:
            row = conn.execute(
                "SELECT * FROM media_issues "
                "WHERE issue_type = 'low_rating' AND album_id = ? AND track_id IS NULL "
                "AND status IN ('open', 'in_progress') "
                "ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (album_id,),
            ).fetchone()
        return dict(row) if row else None

    def find_open_rating_issue_for_item(self, server_id: str, item_id: str) -> Optional[str]:
        """Return the newest open/in-progress issue_id linked to ``(server_id, item_id)``, or None."""
        with self.reader() as conn:
            row = conn.execute(
                "SELECT f.issue_id FROM media_rating_flags f "
                "JOIN media_issues i ON i.id = f.issue_id "
                "WHERE f.server_id = ? AND f.item_id = ? "
                "AND f.issue_id IS NOT NULL "
                "AND i.status IN ('open', 'in_progress') "
                "ORDER BY i.created_at DESC, i.rowid DESC LIMIT 1",
                (server_id, item_id),
            ).fetchone()
        return str(row["issue_id"]) if row and row["issue_id"] else None
