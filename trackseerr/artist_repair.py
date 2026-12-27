"""One-off, re-runnable repair of the native library's artist rows.

Three passes, database only (files on disk are never moved; the Rename preview offers folder moves afterwards):

1. Rows that share one MusicBrainz ID and carry the same name once case, accents, dashes and "&"/"and" are folded
   ("Jay Z" / "JAY-Z" / "JAŸ-Z") are merged into one artist.
2. IDs that do not belong to the artist (a blind top-hit lookup stored "Basement Jaxx" on "Basement") are replaced by a
   validated ID or cleared, and the albums that came from the wrong discography are dropped.
3. Artists without an ID whose name is a joined credit ("2Pac; Dr. Dre; Roger Troutman") are filed under the primary
   artist.
"""

from __future__ import annotations

import contextvars
import logging
import re
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, Optional

from trackseerr.clients.mbid_enricher import VARIOUS_ARTISTS_MBID, artist_name_key
from trackseerr.compilation_artist import reset_compilation_artist_cache_once
from trackseerr.library import primary_artist
from trackseerr.lidarr_release import titles_match
from trackseerr.media_match import split_artist_credits
from trackseerr.models import LibraryArtist
from trackseerr.redaction import safe_exc
from trackseerr.server_item_store import (
    forget_server_container_cur,
    forget_server_items_for_album_tracks_cur,
    forget_server_items_for_tracks_cur,
)

logger = logging.getLogger(__name__)

REPAIR_KV_KEY = "artist_repair_v1"

_moved_file_ids: contextvars.ContextVar[Optional[set[str]]] = contextvars.ContextVar(
    "_moved_file_ids", default=None
)


def start_move_tracking() -> contextvars.Token[Optional[set[str]]]:
    """Starts recording library_files IDs whose album changes during a Self-Heal repair pass."""
    return _moved_file_ids.set(set())


def stop_move_tracking(token: contextvars.Token[Optional[set[str]]]) -> set[str]:
    """Stops move tracking, resets the context var, and returns the collected library_files IDs."""
    collected = _moved_file_ids.get()
    _moved_file_ids.reset(token)
    return set(collected) if collected is not None else set()


def _note_moved(file_ids: Iterable[str]) -> None:
    """Records moved library_files IDs when move tracking is active."""
    target = _moved_file_ids.get()
    if target is not None:
        target.update(str(fid) for fid in file_ids)

# Tables whose plain-text columns hold a library album id (no foreign key, or a foreign key without cascade).
_ALBUM_REF_COLUMNS: tuple[tuple[str, str], ...] = (
    ("active_downloads", "album_id"),
    ("download_history", "album_id"),
    ("item_events", "album_id"),
    ("pending_releases", "album_id"),
    ("media_issues", "album_id"),
    ("search_log", "album_id"),
    ("music_requests", "catalog_album_id"),
)
_TRACK_REF_COLUMNS: tuple[tuple[str, str], ...] = (
    ("active_downloads", "track_id"),
    ("download_history", "track_id"),
    ("item_events", "track_id"),
    ("pending_releases", "track_id"),
    ("media_issues", "track_id"),
    ("search_log", "track_id"),
    ("music_requests", "catalog_track_id"),
)
# Same for library artist ids (artist_links has a unique index and is handled separately).
_ARTIST_REF_COLUMNS: tuple[tuple[str, str], ...] = (("item_events", "artist_id"),)

_ARTIST_FILL_COLUMNS = (
    "mbid", "foreign_artist_id", "image_url", "banner_url", "bio", "genres", "country", "art_version", "metadata_json",
)
_ALBUM_FILL_COLUMNS = ("mb_release_group_id", "mb_release_id", "cover_url", "art_version")

_JOIN_SEPARATOR_RE = re.compile(r", | & | [xX] ")
_X_SEPARATOR_RE = re.compile(r" [xX] ")

_HAS_FILE_SQL = (
    "EXISTS (SELECT 1 FROM library_tracks t WHERE t.album_id = a.id "
    "AND (t.has_file = 1 OR EXISTS (SELECT 1 FROM library_files f WHERE f.track_id = t.id)))"
)
_REMOVABLE_ALBUMS_SQL = f"""
    SELECT a.id FROM library_albums a
    WHERE a.artist_id = ?
      AND NOT {_HAS_FILE_SQL}
      AND NOT EXISTS (SELECT 1 FROM active_downloads d WHERE d.album_id = a.id
                      OR d.track_id IN (SELECT id FROM library_tracks WHERE album_id = a.id))
      AND NOT EXISTS (SELECT 1 FROM music_requests r WHERE r.catalog_album_id = a.id
                      OR r.catalog_track_id IN (SELECT id FROM library_tracks WHERE album_id = a.id))
"""

_COUNT_KEYS = (
    "artists_merged", "albums_merged", "ids_kept_alias", "ids_replaced", "ids_cleared",
    "wrong_albums_removed", "credits_refiled", "va_albums_pruned", "track_artists_realigned",
    "lookups_unavailable", "errors",
)

StopFn = Optional[Callable[[], bool]]
ProgressFn = Optional[Callable[[int, Optional[int]], None]]


def _empty(value: Any) -> bool:
    return value is None or str(value).strip() == ""


def _fetchall(db: Any, sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
    with db._lock:
        return list(db.conn.execute(sql, params).fetchall())


def _mb_name(enricher: Any, mbid: str) -> Optional[str]:
    """Canonical MusicBrainz name for ``mbid``; None when unknown or the lookup fails."""
    details = enricher.get_artist_details(mbid)
    if not isinstance(details, dict):
        return None
    name = details.get("name")
    return str(name) if name else None


# --- merging one artist row into another -----------------------------------------------------------------------------


def _fill_empty(cur: sqlite3.Cursor, table: str, columns: tuple[str, ...], keep_id: str, dupe: sqlite3.Row) -> None:
    """Copies the dupe's value into every column where the keeper's is empty."""
    keeper = cur.execute(f"SELECT * FROM {table} WHERE id = ?", (keep_id,)).fetchone()
    if keeper is None:
        return
    sets: list[str] = []
    params: list[Any] = []
    for col in columns:
        if _empty(keeper[col]) and not _empty(dupe[col]):
            sets.append(f"{col} = ?")
            params.append(dupe[col])
    if sets:
        params.append(keep_id)
        cur.execute(f"UPDATE {table} SET {', '.join(sets)}, updated_at = CURRENT_TIMESTAMP WHERE id = ?", params)


def _carry_album_collect_state(cur: sqlite3.Cursor, keep_album: str, dupe_album: str) -> None:
    """Moves At home copies, the digital plan and "Getting it myself" from a duplicate album to the keeper."""
    cur.execute(
        "INSERT OR IGNORE INTO album_physical_copies (album_id, format, added_at) "
        "SELECT ?, format, added_at FROM album_physical_copies WHERE album_id = ?",
        (keep_album, dupe_album),
    )
    cur.execute(
        "UPDATE library_albums SET "
        "physical_plan = COALESCE(physical_plan, (SELECT physical_plan FROM library_albums WHERE id = ?)), "
        "collecting_since = COALESCE(collecting_since, (SELECT collecting_since FROM library_albums WHERE id = ?)) "
        "WHERE id = ?",
        (dupe_album, dupe_album, keep_album),
    )


def _merge_album_rows(cur: sqlite3.Cursor, keep_album: str, dupe_album: sqlite3.Row, keep_artist: str) -> list[str]:
    """Folds one album into the keeper's album of the same title; every reference follows the keeper."""
    dupe_id = str(dupe_album["id"])
    moved_ids: list[str] = []
    if _moved_file_ids.get() is not None:
        moved_rows = cur.execute(
            "SELECT f.id FROM library_files f JOIN library_tracks t ON t.id = f.track_id WHERE t.album_id = ?",
            (dupe_id,),
        ).fetchall()
        moved_ids = [str(r["id"]) for r in moved_rows]
    cur.execute(
        "UPDATE library_tracks SET album_id = ?, artist_id = ? WHERE album_id = ?", (keep_album, keep_artist, dupe_id)
    )
    cur.execute(
        "INSERT OR IGNORE INTO library_collection_albums (collection_id, album_id, order_index) "
        "SELECT collection_id, ?, order_index FROM library_collection_albums WHERE album_id = ?",
        (keep_album, dupe_id),
    )
    cur.execute("DELETE FROM library_collection_albums WHERE album_id = ?", (dupe_id,))
    for table, column in _ALBUM_REF_COLUMNS:
        cur.execute(f"UPDATE {table} SET {column} = ? WHERE {column} = ?", (keep_album, dupe_id))
    _carry_album_collect_state(cur, keep_album, dupe_id)
    forget_server_container_cur(cur, "album", dupe_id)
    cur.execute("DELETE FROM library_albums WHERE id = ?", (dupe_id,))
    _fill_empty(cur, "library_albums", _ALBUM_FILL_COLUMNS, keep_album, dupe_album)
    if int(dupe_album["edition_pinned"] or 0):
        dupe_rel = str(dupe_album["mb_release_id"] or "").strip()
        if dupe_rel:
            row = cur.execute(
                "SELECT mb_release_id, edition_pinned FROM library_albums WHERE id = ?",
                (keep_album,),
            ).fetchone()
            if row and not int(row["edition_pinned"] or 0) and str(row["mb_release_id"] or "").strip() == dupe_rel:
                cur.execute("UPDATE library_albums SET edition_pinned = 1 WHERE id = ?", (keep_album,))
    if dupe_album["monitored"]:
        cur.execute("UPDATE library_albums SET monitored = 1 WHERE id = ?", (keep_album,))
    return moved_ids


def _find_holder_track(
    source_track: sqlite3.Row, holder_tracks: list[sqlite3.Row], used_ids: set[str]
) -> Optional[sqlite3.Row]:
    available = [ht for ht in holder_tracks if str(ht["id"]) not in used_ids]
    rec_id = str(source_track["mb_recording_id"] or "").strip()
    if rec_id:
        for ht in available:
            if str(ht["mb_recording_id"] or "").strip() == rec_id:
                return ht
    title_matches = [ht for ht in available if titles_match(ht["title"], source_track["title"])]
    return title_matches[0] if len(title_matches) == 1 else None


def _track_has_file(cur: sqlite3.Cursor, track: sqlite3.Row) -> bool:
    if int(track["has_file"] or 0):
        return True
    row = cur.execute("SELECT 1 FROM library_files WHERE track_id = ? LIMIT 1", (str(track["id"]),)).fetchone()
    return row is not None


def _merge_matched_track(cur: sqlite3.Cursor, source_track: sqlite3.Row, holder_track: sqlite3.Row) -> None:
    source_tid = str(source_track["id"])
    holder_tid = str(holder_track["id"])
    forget_server_items_for_tracks_cur(cur, [source_tid, holder_tid])
    cur.execute("UPDATE library_files SET track_id = ? WHERE track_id = ?", (holder_tid, source_tid))
    rec_id = (
        source_track["mb_recording_id"]
        if _empty(holder_track["mb_recording_id"]) and not _empty(source_track["mb_recording_id"])
        else holder_track["mb_recording_id"]
    )
    monitored = 1 if (holder_track["monitored"] or source_track["monitored"]) else 0
    cur.execute(
        "UPDATE library_tracks SET has_file = 1, mb_recording_id = ?, monitored = ?, updated_at = CURRENT_TIMESTAMP "
        "WHERE id = ?",
        (rec_id, monitored, holder_tid),
    )
    for table, column in _TRACK_REF_COLUMNS:
        cur.execute(f"UPDATE {table} SET {column} = ? WHERE {column} = ?", (holder_tid, source_tid))
    cur.execute("DELETE FROM library_tracks WHERE id = ?", (source_tid,))


def _plan_track_merges(
    cur: sqlite3.Cursor, source_tracks: list[sqlite3.Row], holder_tracks: list[sqlite3.Row]
) -> Optional[list[tuple[sqlite3.Row, Optional[sqlite3.Row]]]]:
    used_holder_ids: set[str] = set()
    plan: list[tuple[sqlite3.Row, Optional[sqlite3.Row]]] = []
    for st in source_tracks:
        ht = _find_holder_track(st, holder_tracks, used_holder_ids)
        if ht is not None:
            if _track_has_file(cur, ht) and _track_has_file(cur, st):
                return None
            used_holder_ids.add(str(ht["id"]))
        plan.append((st, ht))
    return plan


def _apply_track_merges(
    cur: sqlite3.Cursor,
    plan: list[tuple[sqlite3.Row, Optional[sqlite3.Row]]],
    holder_id: str,
    holder_artist_id: str,
) -> tuple[int, int]:
    merged_count = 0
    moved_count = 0
    for st, ht in plan:
        if ht is not None:
            _merge_matched_track(cur, st, ht)
            merged_count += 1
        else:
            cur.execute(
                "UPDATE library_tracks SET album_id = ?, artist_id = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (holder_id, holder_artist_id, str(st["id"])),
            )
            moved_count += 1
    return merged_count, moved_count


def _repoint_and_delete_source_album(cur: sqlite3.Cursor, source_id: str, holder_id: str) -> None:
    cur.execute(
        "INSERT OR IGNORE INTO library_collection_albums (collection_id, album_id, order_index) "
        "SELECT collection_id, ?, order_index FROM library_collection_albums WHERE album_id = ?",
        (holder_id, source_id),
    )
    cur.execute("DELETE FROM library_collection_albums WHERE album_id = ?", (source_id,))
    for table, column in _ALBUM_REF_COLUMNS:
        cur.execute(f"UPDATE {table} SET {column} = ? WHERE {column} = ?", (holder_id, source_id))
    _carry_album_collect_state(cur, holder_id, source_id)
    forget_server_container_cur(cur, "album", source_id)
    cur.execute("DELETE FROM library_albums WHERE id = ?", (source_id,))


_FILE_PAIR_FIELDS = (
    "id", "file_path", "codec", "bitrate", "sample_rate", "bits_per_sample", "size_bytes", "quality_name"
)


def _pair_track(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "title": str(row["title"] or ""),
        "track_number": row["track_number"],
        "disc_number": row["disc_number"],
    }


def _pair_file(f: dict[str, Any]) -> dict[str, Any]:
    return {k: f.get(k) for k in _FILE_PAIR_FIELDS}


def merge_conflict_pairs(db: Any, source_album_id: str, holder_album_id: str) -> list[dict[str, Any]]:
    """Read-only: the matched source/holder track pairs that both own a file (what blocks the merge)."""
    with db._lock:
        cur = db.conn.cursor()
        order = "ORDER BY disc_number, track_number, id"
        source_tracks = cur.execute(f"SELECT * FROM library_tracks WHERE album_id = ? {order}", (str(source_album_id),)).fetchall()
        holder_tracks = cur.execute(f"SELECT * FROM library_tracks WHERE album_id = ? {order}", (str(holder_album_id),)).fetchall()
    used: set[str] = set()
    pairs: list[dict[str, Any]] = []
    for st in source_tracks:
        ht = _find_holder_track(st, holder_tracks, used)
        if ht is None:
            continue
        used.add(str(ht["id"]))
        source_files = db.list_library_files_for_track(str(st["id"]))
        holder_files = db.list_library_files_for_track(str(ht["id"]))
        if not source_files or not holder_files:
            continue
        pairs.append({
            "source_track": _pair_track(st),
            "holder_track": _pair_track(ht),
            "source_file": _pair_file(source_files[0]),
            "holder_file": _pair_file(holder_files[0]),
        })
    return pairs


def merge_single_album_into(db: Any, source_album_id: str, holder_album_id: str) -> str:
    """Folds a playlist single album into the album that holds its release group in one transaction.

    Returns ``"merged"`` or ``"conflict"`` (when a matched holder track already owns a file).
    """
    source_id, holder_id = str(source_album_id), str(holder_album_id)
    if source_id == holder_id:
        return "conflict"
    with db._lock:
        try:
            cur = db.conn.cursor()
            source_album = cur.execute("SELECT * FROM library_albums WHERE id = ?", (source_id,)).fetchone()
            holder_album = cur.execute("SELECT * FROM library_albums WHERE id = ?", (holder_id,)).fetchone()
            if source_album is None or holder_album is None:
                db.conn.rollback()
                return "conflict"
            source_tracks = cur.execute(
                "SELECT * FROM library_tracks WHERE album_id = ? ORDER BY disc_number, track_number, id", (source_id,)
            ).fetchall()
            holder_tracks = cur.execute(
                "SELECT * FROM library_tracks WHERE album_id = ? ORDER BY disc_number, track_number, id", (holder_id,)
            ).fetchall()
            plan = _plan_track_merges(cur, source_tracks, holder_tracks)
            if plan is None:
                db.conn.rollback()
                return "conflict"
            moved_ids = (
                [
                    str(r["id"])
                    for r in cur.execute(
                        "SELECT f.id FROM library_files f JOIN library_tracks t ON t.id = f.track_id WHERE t.album_id = ?",
                        (source_id,),
                    ).fetchall()
                ]
                if _moved_file_ids.get() is not None
                else []
            )
            merged_count, moved_count = _apply_track_merges(cur, plan, holder_id, str(holder_album["artist_id"]))
            _repoint_and_delete_source_album(cur, source_id, holder_id)
            db.conn.commit()
            _note_moved(moved_ids)
        except sqlite3.Error as exc:
            db.conn.rollback()
            logger.warning("Merging album %s into %s failed: %s", source_id, holder_id, safe_exc(exc))
            raise
    logger.info(
        "Merged single album '%s' (%s) into '%s' (%s): %d tracks merged, %d moved",
        source_album["title"],
        source_id,
        holder_album["title"],
        holder_id,
        merged_count,
        moved_count,
    )
    return "merged"


def move_track_into_album(db: Any, track_id: str, holder_album_id: str) -> str:
    """Moves one track (and its files) into another album of the same artist in one transaction.

    The track folds into a matching holder track (same recording, or the only same-titled one) and otherwise
    moves as a new track. Returns ``"merged"`` or ``"conflict"`` (the matching holder track already owns a file).
    The source album is deleted only when the move leaves it with no tracks.
    """
    holder_id = str(holder_album_id)
    with db._lock:
        try:
            cur = db.conn.cursor()
            track = cur.execute("SELECT * FROM library_tracks WHERE id = ?", (str(track_id),)).fetchone()
            holder_album = cur.execute("SELECT * FROM library_albums WHERE id = ?", (holder_id,)).fetchone()
            if track is None or holder_album is None or str(track["album_id"]) == holder_id:
                db.conn.rollback()
                return "conflict"
            source_id = str(track["album_id"])
            holder_tracks = cur.execute(
                "SELECT * FROM library_tracks WHERE album_id = ? ORDER BY disc_number, track_number, id", (holder_id,)
            ).fetchall()
            plan = _plan_track_merges(cur, [track], holder_tracks)
            if plan is None:
                db.conn.rollback()
                return "conflict"
            moved_ids = (
                [
                    str(r["id"])
                    for r in cur.execute(
                        "SELECT id FROM library_files WHERE track_id = ?",
                        (str(track_id),),
                    ).fetchall()
                ]
                if _moved_file_ids.get() is not None
                else []
            )
            _apply_track_merges(cur, plan, holder_id, str(holder_album["artist_id"]))
            left = cur.execute("SELECT 1 FROM library_tracks WHERE album_id = ? LIMIT 1", (source_id,)).fetchone()
            if left is None:
                _repoint_and_delete_source_album(cur, source_id, holder_id)
            db.conn.commit()
            _note_moved(moved_ids)
        except sqlite3.Error as exc:
            db.conn.rollback()
            logger.warning("Moving track %s into album %s failed: %s", track_id, holder_id, safe_exc(exc))
            raise
    return "merged"


def _move_albums(cur: sqlite3.Cursor, keep_id: str, dupe_id: str) -> tuple[int, list[str], list[str]]:
    """Moves the dupe's albums under the keeper, folding same-title ones. Returns (folded count, albums to dedupe, moved file ids)."""
    keeper_by_title: dict[str, str] = {}
    for row in cur.execute(
        "SELECT id, clean_title FROM library_albums WHERE artist_id = ? ORDER BY created_at, rowid", (keep_id,)
    ).fetchall():
        keeper_by_title.setdefault(str(row["clean_title"]), str(row["id"]))
    folded = 0
    touched: list[str] = []
    moved_ids: list[str] = []
    for album in cur.execute("SELECT * FROM library_albums WHERE artist_id = ?", (dupe_id,)).fetchall():
        title = str(album["clean_title"])
        target = keeper_by_title.get(title) if title else None
        if target:
            moved_ids.extend(_merge_album_rows(cur, target, album, keep_id))
            touched.append(target)
            folded += 1
        else:
            cur.execute("UPDATE library_albums SET artist_id = ? WHERE id = ?", (keep_id, str(album["id"])))
            if title:
                keeper_by_title[title] = str(album["id"])
    return folded, touched, moved_ids


def _repoint_artist_refs(cur: sqlite3.Cursor, keep_id: str, dupe_id: str) -> None:
    cur.execute("UPDATE library_tracks SET artist_id = ? WHERE artist_id = ?", (keep_id, dupe_id))
    cur.execute(
        "INSERT OR IGNORE INTO artist_tags (artist_id, tag_id) SELECT ?, tag_id FROM artist_tags WHERE artist_id = ?",
        (keep_id, dupe_id),
    )
    cur.execute("DELETE FROM artist_tags WHERE artist_id = ?", (dupe_id,))
    # artist_links is unique per library artist: the keeper's own link wins, the dupe's is dropped.
    cur.execute("UPDATE OR IGNORE artist_links SET library_artist_id = ? WHERE library_artist_id = ?", (keep_id, dupe_id))
    cur.execute("DELETE FROM artist_links WHERE library_artist_id = ?", (dupe_id,))
    for table, column in _ARTIST_REF_COLUMNS:
        cur.execute(f"UPDATE {table} SET {column} = ? WHERE {column} = ?", (keep_id, dupe_id))


def _merge_artist_into(db: Any, keep_id: str, dupe_id: str) -> int:
    """Merges artist ``dupe_id`` into ``keep_id`` in one transaction and deletes the dupe; returns albums folded.

    Raises ``sqlite3.Error`` (after rolling back) when anything fails, leaving both artists untouched.
    """
    keep_id, dupe_id = str(keep_id), str(dupe_id)
    if keep_id == dupe_id:
        return 0
    with db._lock:
        try:
            cur = db.conn.cursor()
            dupe = cur.execute("SELECT * FROM library_artists WHERE id = ?", (dupe_id,)).fetchone()
            if dupe is None or cur.execute("SELECT 1 FROM library_artists WHERE id = ?", (keep_id,)).fetchone() is None:
                db.conn.rollback()
                return 0
            folded, touched, moved_ids = _move_albums(cur, keep_id, dupe_id)
            _repoint_artist_refs(cur, keep_id, dupe_id)
            _fill_empty(cur, "library_artists", _ARTIST_FILL_COLUMNS, keep_id, dupe)
            if dupe["monitored"]:
                cur.execute("UPDATE library_artists SET monitored = 1 WHERE id = ?", (keep_id,))
            forget_server_container_cur(cur, "artist", dupe_id)
            cur.execute("DELETE FROM library_artists WHERE id = ?", (dupe_id,))
            db.conn.commit()
            _note_moved(moved_ids)
            if hasattr(db, "_clear_artist_key_cache"):
                db._clear_artist_key_cache()
        except sqlite3.Error as exc:
            db.conn.rollback()
            logger.warning("Merging artist %s into %s failed: %s", dupe_id, keep_id, safe_exc(exc))
            raise
    for album_id in dict.fromkeys(touched):
        db.merge_album_track_twins(album_id)
    _record_merge(db, keep_id, str(dupe["name"]))
    return folded


def _record_merge(db: Any, keep_id: str, dupe_name: str) -> None:
    try:
        db.record_item_event("relinked", artist_id=keep_id, message=f"Merged artist '{dupe_name}' into this artist")
    except (ValueError, sqlite3.Error) as exc:
        logger.warning("Could not record the artist merge of '%s': %s", dupe_name, safe_exc(exc))


# --- pass 1: duplicates sharing an MBID ------------------------------------------------------------------------------


def _pick_keeper(rows: list[sqlite3.Row], mb_name: Optional[str], album_counts: dict[str, int]) -> sqlite3.Row:
    """Exact MusicBrainz name first, then the most albums, then the oldest row."""
    exact = [r for r in rows if mb_name and str(r["name"]) == mb_name]
    pool = exact or rows
    return min(pool, key=lambda r: (-album_counts.get(str(r["id"]), 0), str(r["created_at"] or ""), str(r["id"])))


def merge_duplicate_mbid_artists(db: Any, enricher: Any, counts: dict[str, int], should_stop: StopFn = None) -> None:
    """Pass 1: merge rows that share an MBID and are the same artist after name folding."""
    rows = _fetchall(
        db,
        "SELECT id, name, mbid, created_at FROM library_artists WHERE mbid IS NOT NULL AND TRIM(mbid) != '' "
        "ORDER BY created_at, rowid",
    )
    by_mbid: dict[str, list[sqlite3.Row]] = {}
    for row in rows:
        by_mbid.setdefault(str(row["mbid"]).strip().lower(), []).append(row)
    album_counts = {
        str(r["artist_id"]): int(r["n"])
        for r in _fetchall(db, "SELECT artist_id, COUNT(*) AS n FROM library_albums GROUP BY artist_id")
    }
    for mbid, group in by_mbid.items():
        if len(group) < 2:
            continue
        if should_stop is not None and should_stop():
            return
        clusters: dict[str, list[sqlite3.Row]] = {}
        for row in group:
            clusters.setdefault(artist_name_key(str(row["name"])), []).append(row)
        mb_name = None
        for cluster in clusters.values():
            if len(cluster) < 2:
                continue
            if mb_name is None:
                mb_name = _mb_name(enricher, mbid) or ""
            keeper = _pick_keeper(cluster, mb_name or None, album_counts)
            for dupe in cluster:
                if dupe["id"] == keeper["id"]:
                    continue
                try:
                    counts["albums_merged"] += _merge_artist_into(db, str(keeper["id"]), str(dupe["id"]))
                    counts["artists_merged"] += 1
                    album_counts[str(keeper["id"])] = album_counts.get(str(keeper["id"]), 0) + album_counts.get(
                        str(dupe["id"]), 0
                    )
                except sqlite3.Error:
                    counts["errors"] += 1


# --- pass 2: IDs that belong to someone else -------------------------------------------------------------------------


def _drop_wrong_discography(db: Any, artist_id: str) -> int:
    """Clears the artist's album links and deletes albums with no file, download or request. Returns albums deleted."""
    with db._lock:
        try:
            cur = db.conn.cursor()
            doomed = [str(r["id"]) for r in cur.execute(_REMOVABLE_ALBUMS_SQL, (artist_id,)).fetchall()]
            for album_id in doomed:
                forget_server_items_for_album_tracks_cur(cur, album_id)
                cur.execute("DELETE FROM library_tracks WHERE album_id = ?", (album_id,))
                cur.execute("DELETE FROM library_albums WHERE id = ?", (album_id,))
            cur.execute(
                "UPDATE library_albums SET mb_release_group_id = NULL, mb_release_id = NULL, "
                "edition_pinned = 0, updated_at = CURRENT_TIMESTAMP WHERE artist_id = ? "
                "AND (mb_release_group_id IS NOT NULL OR mb_release_id IS NOT NULL)",
                (artist_id,),
            )
            db.conn.commit()
        except sqlite3.Error:
            db.conn.rollback()
            raise
    return len(doomed)


def prune_various_artists_albums(db: Any, counts: dict[str, int]) -> None:
    """Deletes empty, unrequested, non-hand-monitored albums under Various Artists."""
    va_artist = db.get_library_artist_by_mbid(VARIOUS_ARTISTS_MBID)
    if not va_artist:
        return
    artist_id = str(va_artist["id"])
    sql = f"{_REMOVABLE_ALBUMS_SQL} AND COALESCE(a.monitored_by_hand, 0) = 0"
    with db._lock:
        try:
            cur = db.conn.cursor()
            doomed = [str(r["id"]) for r in cur.execute(sql, (artist_id,)).fetchall()]
            for album_id in doomed:
                forget_server_items_for_album_tracks_cur(cur, album_id)
                cur.execute("DELETE FROM library_tracks WHERE album_id = ?", (album_id,))
                cur.execute("DELETE FROM library_collection_albums WHERE album_id = ?", (album_id,))
                cur.execute("DELETE FROM library_albums WHERE id = ?", (album_id,))
            db.conn.commit()
        except sqlite3.Error:
            db.conn.rollback()
            raise
    counts["va_albums_pruned"] = counts.get("va_albums_pruned", 0) + len(doomed)


def _set_artist_mbid(db: Any, artist_id: str, mbid: Optional[str]) -> None:
    with db._lock:
        try:
            db.conn.execute(
                "UPDATE library_artists SET mbid = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?", (mbid, artist_id)
            )
            db.conn.commit()
        except sqlite3.Error:
            db.conn.rollback()
            raise


def _repair_one_mismatch(db: Any, enricher: Any, row: sqlite3.Row, counts: dict[str, int]) -> None:
    mbid = str(row["mbid"]).strip()
    mb_name = _mb_name(enricher, mbid)
    if mb_name is None or artist_name_key(str(row["name"])) == artist_name_key(mb_name):
        return  # unknown to MusicBrainz right now, or the name agrees: nothing to judge
    answered, found = enricher.resolve_artist_mbid(str(row["name"]))
    if not answered:
        counts["lookups_unavailable"] += 1
        logger.info("MusicBrainz could not be asked about %r; leaving its ID alone", row["name"])
        return
    if found and str(found).lower() == mbid.lower():
        counts["ids_kept_alias"] += 1
        return
    logger.info("Artist %r holds the MusicBrainz ID of %r; %s", row["name"], mb_name, f"using {found}" if found else "clearing it")
    _set_artist_mbid(db, str(row["id"]), str(found) if found else None)
    counts["ids_replaced" if found else "ids_cleared"] += 1
    counts["wrong_albums_removed"] += _drop_wrong_discography(db, str(row["id"]))


def clear_mismatched_mbids(
    db: Any, enricher: Any, counts: dict[str, int], should_stop: StopFn = None, on_progress: ProgressFn = None
) -> None:
    """Pass 2: replace or clear artist IDs whose MusicBrainz name does not match the artist."""
    rows = _fetchall(
        db, "SELECT id, name, mbid FROM library_artists WHERE mbid IS NOT NULL AND TRIM(mbid) != '' ORDER BY name"
    )
    total = len(rows)
    for index, row in enumerate(rows, start=1):
        if should_stop is not None and should_stop():
            return
        try:
            _repair_one_mismatch(db, enricher, row, counts)
        except sqlite3.Error as exc:
            counts["errors"] += 1
            logger.warning("Checking the MusicBrainz ID of %r failed: %s", row["name"], safe_exc(exc))
        if on_progress is not None:
            on_progress(index, total)


# --- pass 3: joined-credit artists -----------------------------------------------------------------------------------


def _artist_index(db: Any) -> dict[str, list[tuple[str, bool]]]:
    """Folded name -> [(artist id, has mbid)] for every library artist."""
    index: dict[str, list[tuple[str, bool]]] = {}
    for row in _fetchall(db, "SELECT id, name, mbid FROM library_artists"):
        index.setdefault(artist_name_key(str(row["name"])), []).append((str(row["id"]), not _empty(row["mbid"])))
    return index


def _others(index: dict[str, list[tuple[str, bool]]], key: str, source_id: str) -> list[tuple[str, bool]]:
    return [entry for entry in index.get(key, []) if entry[0] != source_id]


def primary_credit(
    name: str, known_artist: Callable[[str], bool] | None = None
) -> str | None:
    """Primary artist of a joined credit (';', ' / ', 'feat.', ', ', ' & ', ' x '); None when not split."""
    text = (name or "").strip()
    if not text:
        return None
    primary = primary_artist(text, known_artist)
    if primary and artist_name_key(primary) != artist_name_key(text):
        return primary
    for pattern in (_X_SEPARATOR_RE, _JOIN_SEPARATOR_RE):
        match = pattern.search(text)
        if match:
            head = text[: match.start()].strip()
            if head and artist_name_key(head) != artist_name_key(text):
                return head
    return None


def _joined_credit_primary(
    name: str, source_id: str, index: dict[str, list[tuple[str, bool]]]
) -> tuple[str, bool]:
    """(primary, needs_check) for a possibly joined credit; ``name`` itself when it is not one.

    ``needs_check`` marks a ", " / " & " / " x " split: it is only safe once MusicBrainz confirms the whole name is
    not an artist ("Earth, Wind & Fire", "Tyler, The Creator").
    """

    def known(candidate: str) -> bool:
        return bool(_others(index, artist_name_key(candidate), source_id))

    primary = primary_artist(name, known)
    if artist_name_key(primary) != artist_name_key(name):
        return primary, False
    head = primary_credit(name, known)
    if head and any(has_id for _, has_id in _others(index, artist_name_key(head), source_id)):
        return head, True
    name_key = artist_name_key(name)
    for part in split_artist_credits(name):
        key = artist_name_key(part)
        if not key or key == name_key:
            continue
        if any(has_id for _, has_id in _others(index, key, source_id)):
            return part, True
    return name, False


def _full_name_is_not_an_artist(enricher: Any, name: str, counts: dict[str, int]) -> bool:
    """True only when MusicBrainz answered and has no artist of exactly this name."""
    answered, found = enricher.resolve_artist_mbid(name)
    if not answered:
        counts["lookups_unavailable"] += 1
        return False
    return found is None


def _is_same_release_for_refile(
    db: Any,
    moved: sqlite3.Row,
    holder: sqlite3.Row,
    track_cache: dict[str, list[sqlite3.Row]],
) -> bool:
    """Returns True when a moved album represents the same release as a pre-existing target album."""
    moved_rg = str(moved["mb_release_group_id"] or "").strip()
    holder_rg = str(holder["mb_release_group_id"] or "").strip()
    if moved_rg and holder_rg:
        return moved_rg == holder_rg
    if moved_rg:
        return False
    if not titles_match(holder["title"], moved["title"]):
        return False
    moved_type = str(moved["album_type"] or "album").strip().lower()
    holder_type = str(holder["album_type"] or "album").strip().lower()
    if moved_type != holder_type:
        return False

    def _tracks_for(album_id: str) -> list[sqlite3.Row]:
        if album_id not in track_cache:
            track_cache[album_id] = _fetchall(
                db, "SELECT id, title FROM library_tracks WHERE album_id = ?", (album_id,)
            )
        return track_cache[album_id]

    moved_tracks = _tracks_for(str(moved["id"]))
    holder_tracks = _tracks_for(str(holder["id"]))
    if len(moved_tracks) == len(holder_tracks):
        return True
    return all(any(titles_match(ht["title"], mt["title"]) for ht in holder_tracks) for mt in moved_tracks)


def _merge_refiled_albums(
    db: Any, target_id: str, moved_ids: list[str], existing_target_ids: set[str]
) -> int:
    """Merges moved albums into matching pre-existing target albums when they are the same release."""
    if not moved_ids or not existing_target_ids:
        return 0
    albums = _fetchall(
        db,
        "SELECT id, title, album_type, mb_release_group_id FROM library_albums WHERE artist_id = ? "
        "ORDER BY CASE WHEN COALESCE(TRIM(mb_release_group_id), '') != '' THEN 0 ELSE 1 END, created_at, rowid",
        (target_id,),
    )
    holders = [a for a in albums if str(a["id"]) in existing_target_ids]
    moved_set = set(moved_ids)
    moved = [a for a in albums if str(a["id"]) in moved_set]
    if not holders or not moved:
        return 0
    track_cache: dict[str, list[sqlite3.Row]] = {}
    merged = 0
    for album in moved:
        for holder in holders:
            if _is_same_release_for_refile(db, album, holder, track_cache) and (
                merge_single_album_into(db, str(album["id"]), str(holder["id"])) == "merged"
            ):
                track_cache.pop(str(holder["id"]), None)
                merged += 1
                break
    return merged


def _refile_one(
    db: Any, enricher: Any, row: sqlite3.Row, index: dict[str, list[tuple[str, bool]]], counts: dict[str, int]
) -> bool:
    source_id = str(row["id"])
    primary, needs_check = _joined_credit_primary(str(row["name"]), source_id, index)
    key = artist_name_key(primary)
    if not key or key == artist_name_key(str(row["name"])):
        return False
    if needs_check and not _full_name_is_not_an_artist(enricher, str(row["name"]), counts):
        return False
    targets = _others(index, key, source_id)
    if targets:
        target_id = min(targets, key=lambda e: not e[1])[0]
    else:
        target_id = str(uuid.uuid4())
        db.upsert_library_artist(
            LibraryArtist(id=target_id, name=primary, monitored=bool(row["monitored"])), preserve_monitoring=False
        )
        index.setdefault(key, []).append((target_id, False))
    source_album_ids = [str(r["id"]) for r in _fetchall(db, "SELECT id FROM library_albums WHERE artist_id = ?", (source_id,))]
    existing_target_ids = {
        str(r["id"]) for r in _fetchall(db, "SELECT id FROM library_albums WHERE artist_id = ?", (target_id,))
    }
    _merge_artist_into(db, target_id, source_id)
    _merge_refiled_albums(db, target_id, source_album_ids, existing_target_ids)
    index[artist_name_key(str(row["name"]))] = [
        e for e in index.get(artist_name_key(str(row["name"])), []) if e[0] != source_id
    ]
    return True


def refile_joined_credit_artists(db: Any, enricher: Any, counts: dict[str, int], should_stop: StopFn = None) -> None:
    """Pass 3: file ID-less joined-credit artists under their primary artist."""
    rows = _fetchall(
        db, "SELECT id, name, monitored FROM library_artists WHERE mbid IS NULL OR TRIM(mbid) = '' ORDER BY name"
    )
    index = _artist_index(db)
    for row in rows:
        if should_stop is not None and should_stop():
            return
        try:
            if _refile_one(db, enricher, row, index, counts):
                counts["credits_refiled"] += 1
        except sqlite3.Error as exc:
            counts["errors"] += 1
            logger.warning("Refiling joined-credit artist %r failed: %s", row["name"], safe_exc(exc))


def _pick_same_name_keeper(
    rows: list[sqlite3.Row], mb_name: Optional[str], album_counts: dict[str, int]
) -> sqlite3.Row:
    """Prefer rows with an MBID, then exact MB name, then most albums, then oldest row."""
    with_mbid = [r for r in rows if not _empty(r["mbid"])]
    return _pick_keeper(with_mbid or rows, mb_name, album_counts)


def merge_same_name_duplicate_artists(
    db: Any, enricher: Any, counts: dict[str, int], should_stop: StopFn = None
) -> None:
    """Merges same-name duplicate rows when at most one distinct MBID exists in the cluster."""
    rows = _fetchall(
        db,
        "SELECT id, name, mbid, created_at FROM library_artists ORDER BY created_at, rowid",
    )
    by_key: dict[str, list[sqlite3.Row]] = {}
    for row in rows:
        if str(row["mbid"] or "").strip().lower() == VARIOUS_ARTISTS_MBID.lower():
            continue
        key = artist_name_key(str(row["name"]))
        if key:
            by_key.setdefault(key, []).append(row)
    album_counts = {
        str(r["artist_id"]): int(r["n"])
        for r in _fetchall(db, "SELECT artist_id, COUNT(*) AS n FROM library_albums GROUP BY artist_id")
    }
    for cluster in by_key.values():
        if len(cluster) < 2:
            continue
        if should_stop is not None and should_stop():
            return
        mbids = {str(r["mbid"]).strip().lower() for r in cluster if not _empty(r["mbid"])}
        if len(mbids) > 1:
            continue
        mb_name = (_mb_name(enricher, next(iter(mbids))) or None) if len(mbids) == 1 else None
        keeper = _pick_same_name_keeper(cluster, mb_name, album_counts)
        for dupe in cluster:
            if dupe["id"] == keeper["id"]:
                continue
            try:
                counts["albums_merged"] += _merge_artist_into(db, str(keeper["id"]), str(dupe["id"]))
                counts["artists_merged"] += 1
                album_counts[str(keeper["id"])] = album_counts.get(str(keeper["id"]), 0) + album_counts.get(
                    str(dupe["id"]), 0
                )
            except sqlite3.Error:
                counts["errors"] += 1


def realign_track_artists(db: Any, counts: dict[str, int]) -> None:
    """Realigns track artist_id values to match their parent album's artist_id (excluding Various Artists)."""
    va_artist = db.get_library_artist_by_mbid(VARIOUS_ARTISTS_MBID)
    params: tuple[Any, ...] = ()
    va_clause = ""
    if va_artist:
        va_clause = "AND album_id NOT IN (SELECT id FROM library_albums WHERE artist_id = ?) "
        params = (str(va_artist["id"]),)
    sql = (
        "UPDATE library_tracks "
        "SET artist_id = (SELECT a.artist_id FROM library_albums a WHERE a.id = library_tracks.album_id), "
        "updated_at = CURRENT_TIMESTAMP "
        "WHERE album_id IN (SELECT id FROM library_albums) "
        f"{va_clause}"
        "AND artist_id IS NOT (SELECT a.artist_id FROM library_albums a WHERE a.id = library_tracks.album_id)"
    )
    updated = 0
    with db._lock:
        try:
            cur = db.conn.execute(sql, params)
            updated = cur.rowcount or 0
            db.conn.commit()
        except sqlite3.Error:
            db.conn.rollback()
            logger.exception("Failed to realign track artists")
            counts["errors"] = counts.get("errors", 0) + 1
            return
    counts["track_artists_realigned"] = counts.get("track_artists_realigned", 0) + updated
    if updated > 0:
        logger.info("Realigned %d track artist_id(s) to their album owner", updated)


# --- entry points ----------------------------------------------------------------------------------------------------


def run_artist_repair(
    db: Any, enricher: Any, should_stop: StopFn = None, on_progress: ProgressFn = None
) -> dict[str, int]:
    """Runs the repair passes in order and returns what changed."""
    counts = dict.fromkeys(_COUNT_KEYS, 0)
    merge_duplicate_mbid_artists(db, enricher, counts, should_stop)
    if should_stop is not None and should_stop():
        return counts
    clear_mismatched_mbids(db, enricher, counts, should_stop, on_progress)
    if should_stop is not None and should_stop():
        return counts
    refile_joined_credit_artists(db, enricher, counts, should_stop)
    if should_stop is not None and should_stop():
        return counts
    merge_same_name_duplicate_artists(db, enricher, counts, should_stop)
    if should_stop is not None and should_stop():
        return counts
    realign_track_artists(db, counts)
    prune_various_artists_albums(db, counts)
    logger.info("Artist repair finished: %s", counts)
    return counts


def _format_counts(counts: dict[str, int]) -> str:
    return ", ".join(f"{k}={v}" for k, v in counts.items())


REPAIR_STAGES = (
    "Repairing artists",
    "Fingerprinting songs",
    "Searching MusicBrainz",
    "Linking albums",
    "Merging duplicates",
    "Filing compilations",
    "Moving songs out of Various Artists",
    "Matching editions",
    "Auto-matching albums",
    "Re-matching editions",
)


def run_repair_and_match(
    db: Any,
    run: Any,
    extra_stop: StopFn = None,
    stage_offset: int = 0,
    stage_count: Optional[int] = None,
) -> None:
    """Body of the ``mb_release_match`` task: back up, repair artist rows, then match albums to releases.

    ``run`` is the task's ``RunHandle``. ``extra_stop`` lets the start-up caller also stop on process shutdown.
    """
    from trackseerr.backup import create_backup
    from trackseerr.compilation_filing import refile_out_of_various, refile_various_albums
    from trackseerr.match_suggestions import auto_match_unlinked
    from trackseerr.mb_metadata_store import get_shared_discovery_client, get_shared_enricher
    from trackseerr.recording_search import fill_recordings_from_search
    from trackseerr.release_matching import (
        fill_recordings_from_fingerprints,
        link_albums_by_recording,
        match_album_releases,
        merge_title_duplicates,
        repair_placeholder_albums,
    )

    total_stages = stage_count or len(REPAIR_STAGES)

    def stop() -> bool:
        return bool(run.should_stop() or (extra_stop is not None and extra_stop()))

    try:
        create_backup(db, kind="pre_repair")
    except (OSError, sqlite3.Error) as exc:
        logger.warning("Could not take the pre-repair backup, continuing: %s", safe_exc(exc))
    enricher = get_shared_enricher(db)
    run.set_stage(stage_offset + 1, total_stages, REPAIR_STAGES[0])
    repair = run_artist_repair(db, enricher, should_stop=stop, on_progress=run.set_progress)
    run.message = f"repair: {_format_counts(repair)}"
    if stop():
        return
    run.set_stage(stage_offset + 2, total_stages, REPAIR_STAGES[1])
    api_key = str(db.get_media_management_settings().get("acoustid_api_key") or "").strip()
    if api_key:
        filled = fill_recordings_from_fingerprints(
            db, enricher, api_key, should_stop=stop, on_progress=run.set_progress
        )
        run.message = f"{run.message}; fill: {_format_counts(filled)}"
        if stop():
            return
    else:
        run.message = f"{run.message}; fill: skipped (no AcoustID key)"
    run.set_stage(stage_offset + 3, total_stages, REPAIR_STAGES[2])
    searched = fill_recordings_from_search(db, enricher, should_stop=stop, on_progress=run.set_progress)
    run.message = f"{run.message}; search: {_format_counts(searched)}"
    if stop():
        return
    run.set_stage(stage_offset + 4, total_stages, REPAIR_STAGES[3])
    placeholders = repair_placeholder_albums(db, enricher, should_stop=stop)
    run.message = f"{run.message}; placeholders: {_format_counts(placeholders)}"
    if stop():
        return
    linked = link_albums_by_recording(db, enricher, should_stop=stop, on_progress=run.set_progress)
    run.message = f"{run.message}; link: {_format_counts(linked)}"
    if stop():
        return
    run.set_stage(stage_offset + 5, total_stages, REPAIR_STAGES[4])
    dupes = merge_title_duplicates(db, should_stop=stop, on_progress=run.set_progress)
    run.message = f"{run.message}; dupes: {_format_counts(dupes)}"
    if stop():
        return
    run.set_stage(stage_offset + 6, total_stages, REPAIR_STAGES[5])
    reset_compilation_artist_cache_once(db)
    various = refile_various_albums(db, enricher, should_stop=stop, on_progress=run.set_progress)
    run.message = f"{run.message}; various: {_format_counts(various)}"
    if stop():
        return
    run.set_stage(stage_offset + 7, total_stages, REPAIR_STAGES[6])
    out_of_various = refile_out_of_various(
        db,
        enricher,
        should_stop=stop,
        on_progress=run.set_progress,
        discovery=get_shared_discovery_client(db),
    )
    run.message = f"{run.message}; out of various: {_format_counts(out_of_various)}"
    if stop():
        return
    run.set_stage(stage_offset + 8, total_stages, REPAIR_STAGES[7])
    counts = match_album_releases(db, enricher, should_stop=stop, on_progress=run.set_progress)
    run.message = f"{run.message}; match: {_format_counts(counts)}"
    if stop():
        return
    run.set_stage(stage_offset + 9, total_stages, REPAIR_STAGES[8])
    auto = auto_match_unlinked(db, enricher, should_stop=stop, on_progress=run.set_progress)
    run.message = f"{run.message}; auto: {_format_counts(auto)}"
    if stop() or not auto["applied"]:
        return
    run.set_stage(stage_offset + 10, total_stages, REPAIR_STAGES[9])
    rematch = match_album_releases(db, enricher, should_stop=stop, on_progress=run.set_progress)
    run.message = f"{run.message}; rematch: {_format_counts(rematch)}"


def run_startup_artist_repair(db: Any, stopping: StopFn = None) -> bool:
    """Runs the repair once per database (marker ``artist_repair_v1``), recorded as a start-up task run.

    Returns True when it ran to completion. A failure is logged and leaves the marker unset, so the next start retries.
    """
    from trackseerr.task_manager import TRIGGER_STARTUP, record_task_run

    if db.get_kv(REPAIR_KV_KEY) is not None:
        return False
    try:
        with record_task_run(db, "mb_release_match", TRIGGER_STARTUP) as run:
            run_repair_and_match(db, run, stopping)
            if (stopping is not None and stopping()) or run.should_stop():
                run.cancelled = True
                return False
    except Exception as exc:  # last resort for a daemon thread; record_task_run already logged and recorded the failure
        logger.error("Start-up artist repair failed, will retry next start: %s", safe_exc(exc))
        logger.debug("Artist repair traceback", exc_info=True)
        return False
    db.set_kv(REPAIR_KV_KEY, datetime.now(timezone.utc).isoformat())
    return True


def start_startup_artist_repair(db: Any, stopping: StopFn = None) -> Optional[threading.Thread]:
    """Starts the one-time repair on a daemon thread in native library mode; None when not needed."""
    from trackseerr.library_manager import get_library_mode

    if get_library_mode(db) == "lidarr" or db.get_kv(REPAIR_KV_KEY) is not None:
        return None
    thread = threading.Thread(
        target=run_startup_artist_repair, args=(db, stopping), daemon=True, name="StartupArtistRepairTask"
    )
    thread.start()
    return thread
