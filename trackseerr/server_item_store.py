"""Remembered media-server item ids (Plex ratingKey etc.) for library songs, albums and artists.

Mixed into ``storage.Database`` (uses ``self._lock`` / ``self.conn`` / ``self.reader``). Rows are keyed by
``server_key`` (``plex:<machineIdentifier>``) so every media server can share the table. There is no foreign key on
purpose: ids outlive library rows like ``item_events`` do, and track rows are removed explicitly when a file changes.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Iterable
from typing import Optional

logger = logging.getLogger(__name__)

_CHUNK = 500
ENTITIES = ("track", "album", "artist")


def tail_key(tail: tuple[str, str]) -> str:
    """The ``server_item_ids.file_tail`` string for an (album folder, file name) tail; shared by every media server."""
    return f"{tail[0]}/{tail[1]}"


def _chunks(values: list[str], size: int = _CHUNK) -> Iterable[list[str]]:
    for start in range(0, len(values), size):
        yield values[start : start + size]


def _clean_ids(ids: Iterable[object]) -> list[str]:
    return list(dict.fromkeys(str(i) for i in ids if i not in (None, "")))


def forget_server_items_for_tracks_cur(cur: sqlite3.Cursor, track_ids: Iterable[object]) -> int:
    """Delete every server's remembered item id for ``track_ids`` on an open cursor (caller commits)."""
    removed = 0
    for chunk in _chunks(_clean_ids(track_ids)):
        marks = ",".join("?" * len(chunk))
        removed += cur.execute(
            f"DELETE FROM server_item_ids WHERE entity = 'track' AND library_id IN ({marks})", chunk
        ).rowcount
    return removed


def forget_server_items_for_album_tracks_cur(cur: sqlite3.Cursor, album_id: object) -> int:
    """Delete remembered track ids for every track of ``album_id`` (call before deleting the tracks)."""
    removed = cur.execute(
        "DELETE FROM server_item_ids WHERE entity = 'track' "
        "AND library_id IN (SELECT id FROM library_tracks WHERE album_id = ?)",
        (str(album_id),),
    ).rowcount
    removed += forget_server_container_cur(cur, "album", album_id)
    return removed


def forget_server_container_cur(cur: sqlite3.Cursor, entity: str, library_id: object) -> int:
    """Delete every server's remembered item id for one album or artist row (call before deleting it)."""
    return cur.execute(
        "DELETE FROM server_item_ids WHERE entity = ? AND library_id = ?", (entity, str(library_id))
    ).rowcount


def forget_server_artist_items_cur(cur: sqlite3.Cursor, artist_id: object) -> int:
    """Delete remembered ids for an artist, its albums and their tracks (call before deleting the artist)."""
    removed = forget_server_container_cur(cur, "artist", artist_id)
    for (album_id,) in cur.execute("SELECT id FROM library_albums WHERE artist_id = ?", (str(artist_id),)).fetchall():
        removed += forget_server_items_for_album_tracks_cur(cur, album_id)
    return removed


class ServerItemStoreMixin:
    def get_server_item_ids(
        self, server_key: str, entity: str, library_ids: Iterable[object]
    ) -> dict[str, tuple[str, str]]:
        """Return ``{library_id: (item_id, file_tail)}`` for the ids this server has remembered."""
        wanted = _clean_ids(library_ids)
        found: dict[str, tuple[str, str]] = {}
        if not wanted:
            return found
        with self.reader() as conn:
            for chunk in _chunks(wanted):
                marks = ",".join("?" * len(chunk))
                rows = conn.execute(
                    "SELECT library_id, item_id, file_tail FROM server_item_ids "
                    f"WHERE server_key = ? AND entity = ? AND library_id IN ({marks})",
                    [server_key, entity, *chunk],
                ).fetchall()
                for row in rows:
                    found[str(row[0])] = (str(row[1]), str(row[2] or ""))
        return found

    def save_server_item_id(
        self, server_key: str, entity: str, library_id: str, item_id: str, file_tail: str = ""
    ) -> None:
        """Remember (or refresh) the server item id for one library row."""
        if entity not in ENTITIES:
            raise ValueError(f"unknown server item entity: {entity!r}")
        with self._lock:
            self.conn.execute(
                "INSERT INTO server_item_ids (server_key, entity, library_id, item_id, file_tail, verified_at) "
                "VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP) "
                "ON CONFLICT(server_key, entity, library_id) DO UPDATE SET "
                "item_id = excluded.item_id, file_tail = excluded.file_tail, verified_at = CURRENT_TIMESTAMP",
                (server_key, entity, str(library_id), str(item_id), str(file_tail or "")),
            )
            self.conn.commit()

    def forget_server_item_ids(self, server_key: str, entity: str, library_ids: Iterable[object]) -> int:
        """Drop remembered ids for one server; returns rows removed."""
        removed = 0
        with self._lock:
            for chunk in _chunks(_clean_ids(library_ids)):
                marks = ",".join("?" * len(chunk))
                removed += self.conn.execute(
                    f"DELETE FROM server_item_ids WHERE server_key = ? AND entity = ? AND library_id IN ({marks})",
                    [server_key, entity, *chunk],
                ).rowcount
            self.conn.commit()
        return removed

    def library_track_owner_ids(self, track_id: str) -> Optional[tuple[str, str]]:
        """``(album_id, artist_id)`` for a library track (the artist is the album's), or None when it is unknown."""
        with self.reader() as conn:
            row = conn.execute(
                "SELECT t.album_id, a.artist_id FROM library_tracks t "
                "JOIN library_albums a ON a.id = t.album_id WHERE t.id = ?",
                (str(track_id),),
            ).fetchone()
        return (str(row[0]), str(row[1])) if row else None

    def library_file_track_for(self, entity: str, library_id: str) -> Optional[str]:
        """Id of one filed track inside a library album or artist (None when it has no file)."""
        if entity == "album":
            where, join = "t.album_id = ?", ""
        elif entity == "artist":
            where, join = "a.artist_id = ?", "JOIN library_albums a ON a.id = t.album_id"
        else:
            raise ValueError(f"unsupported container entity: {entity!r}")
        with self.reader() as conn:
            row = conn.execute(
                f"SELECT t.id FROM library_tracks t {join} "
                f"WHERE {where} AND EXISTS (SELECT 1 FROM library_files f WHERE f.track_id = t.id) "
                "ORDER BY t.id LIMIT 1",
                (str(library_id),),
            ).fetchone()
        return str(row[0]) if row else None

    def remember_server_containers(self, server_key: str, track_id: str, album_item: str, artist_item: str) -> None:
        """Remember the server's album and artist ids for the library track's album and its artist."""
        owners = self.library_track_owner_ids(track_id)
        if owners is None:
            return
        for entity, library_id, item_id in (("album", owners[0], album_item), ("artist", owners[1], artist_item)):
            if item_id:
                self.save_server_item_id(server_key, entity, library_id, str(item_id))

    def forget_server_items_for_tracks(self, track_ids: Iterable[object]) -> int:
        """Drop remembered ids for these songs on every server (their file moved, changed or went away)."""
        with self._lock:
            removed = forget_server_items_for_tracks_cur(self.conn.cursor(), track_ids)
            self.conn.commit()
        return removed

    def _forget_changed_file_link(self, file_id: str, track_id: str, file_path: str) -> None:
        """Before a library_files upsert: forget ids when the row's path or track is about to change (caller holds lock)."""
        row: Optional[sqlite3.Row] = self.conn.execute(
            "SELECT track_id, file_path FROM library_files WHERE id = ?", (file_id,)
        ).fetchone()
        if row is None:
            return
        old_track, old_path = str(row[0] or ""), str(row[1] or "")
        if old_path != file_path or old_track != track_id:
            forget_server_items_for_tracks_cur(self.conn.cursor(), [old_track, track_id])
