"""Native library albums, tracks, files, stats, and library collections.

Mixed into ``storage.Database`` (uses ``self._lock`` / ``self.conn``).
"""

from __future__ import annotations

import json
import logging
import sqlite3
import uuid
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any, Optional, Union

from trackseerr.album_years import is_placeholder_date, normalize_release_date, plausible_year
from trackseerr.clients.mbid_enricher import VARIOUS_ARTISTS_MBID
from trackseerr.exclusions import find_exclusion
from trackseerr.file_source import source_from_provenance
from trackseerr.item_history import current_provenance
from trackseerr.library_monitoring import (
    normalize_secondary_types,
)
from trackseerr.list_index import fold_search_text, library_sort_key
from trackseerr.models import (
    LibraryAlbum,
    LibraryCollection,
    LibraryFile,
    LibraryTrack,
)
from trackseerr.server_item_store import forget_server_items_for_album_tracks_cur, forget_server_items_for_tracks_cur
from trackseerr.storage_common import (
    _TRACK_DURATION_TOLERANCE,
    _merge_track_rows,
    _has_extra_bracket_suffix,
    _titles_near_equal,
    clean_library_name,
)
from trackseerr.track_credits import strip_trailing_feat

logger = logging.getLogger(__name__)


class LibraryCatalogStoreMixin:
    def upsert_library_album(
        self, album_data: Union[LibraryAlbum, dict[str, Any]], preserve_monitoring: bool = False
    ) -> dict[str, Any]:
        """Creates or updates a native library album (``preserve_monitoring`` keeps an existing row's flag)."""
        d = album_data.to_dict() if hasattr(album_data, "to_dict") else dict(album_data)
        album_id = str(d.get("id") or uuid.uuid4())
        artist_id = str(d.get("artist_id") or "")
        title = str(d.get("title") or "")
        clean_title = clean_library_name(d.get("clean_title") or title)
        sort_title = library_sort_key(title)
        foreign_album_id = str(d["foreign_album_id"]) if d.get("foreign_album_id") is not None else None
        release_date = normalize_release_date(d.get("release_date"))
        year = None if is_placeholder_date(d.get("year")) else int(d["year"]) if d.get("year") is not None else None
        album_type = str(d.get("album_type") or "album")
        monitored = 1 if d.get("monitored", True) else 0
        path = str(d["path"]) if d.get("path") is not None else None
        cover_url = str(d["cover_url"]) if d.get("cover_url") is not None else None
        total_tracks = int(d["total_tracks"]) if d.get("total_tracks") is not None else None
        mb_release_group_id = str(d["mb_release_group_id"]) if d.get("mb_release_group_id") is not None else None
        mb_release_id = str(d["mb_release_id"]) if d.get("mb_release_id") is not None else None
        genres = str(d["genres"]) if d.get("genres") is not None else None
        raw_secondary = d.get("secondary_types")
        normalized_secondary = normalize_secondary_types(raw_secondary)
        secondary_types = json.dumps(normalized_secondary) if normalized_secondary is not None else None
        created_at = d.get("created_at")

        artist_name = None
        if artist_id:
            artist_row = self.get_library_artist(artist_id)
            if artist_row:
                artist_name = artist_row.get("name")
        artist_name = artist_name or d.get("artist_name")

        hit = find_exclusion(
            self,
            artist=artist_name,
            album=title,
            album_mbid=mb_release_group_id,
        )
        if hit is not None:
            monitored = 0
            preserve_monitoring = False

        with self._lock:
            is_new = self.conn.execute("SELECT 1 FROM library_albums WHERE id = ?", (album_id,)).fetchone() is None
            self.conn.execute(
                """
                INSERT INTO library_albums (
                    id, artist_id, title, clean_title, sort_title, search_text, search_clean, foreign_album_id,
                    release_date, year, album_type, monitored, path, cover_url, total_tracks,
                    mb_release_group_id, mb_release_id, genres, secondary_types,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, COALESCE(?, CURRENT_TIMESTAMP), CURRENT_TIMESTAMP)
                ON CONFLICT(id) DO UPDATE SET
                    artist_id = excluded.artist_id,
                    title = excluded.title,
                    clean_title = excluded.clean_title,
                    sort_title = excluded.sort_title,
                    search_text = excluded.search_text,
                    search_clean = excluded.search_clean,
                    foreign_album_id = COALESCE(excluded.foreign_album_id, library_albums.foreign_album_id),
                    release_date = COALESCE(excluded.release_date, library_albums.release_date),
                    year = COALESCE(excluded.year, library_albums.year),
                    album_type = excluded.album_type,
                    monitored = CASE WHEN ? THEN library_albums.monitored ELSE excluded.monitored END,
                    path = COALESCE(excluded.path, library_albums.path),
                    cover_url = COALESCE(excluded.cover_url, library_albums.cover_url),
                    total_tracks = COALESCE(excluded.total_tracks, library_albums.total_tracks),
                    mb_release_group_id = COALESCE(excluded.mb_release_group_id, library_albums.mb_release_group_id),
                    mb_release_id = COALESCE(excluded.mb_release_id, library_albums.mb_release_id),
                    genres = COALESCE(excluded.genres, library_albums.genres),
                    secondary_types = COALESCE(excluded.secondary_types, library_albums.secondary_types),
                    updated_at = CURRENT_TIMESTAMP
                """,
                (
                    album_id,
                    artist_id,
                    title,
                    clean_title,
                    sort_title,
                    fold_search_text(title),
                    fold_search_text(clean_title),
                    foreign_album_id,
                    release_date,
                    year,
                    album_type,
                    monitored,
                    path,
                    cover_url,
                    total_tracks,
                    mb_release_group_id,
                    mb_release_id,
                    genres,
                    secondary_types,
                    created_at,
                    1 if preserve_monitoring else 0,
                ),
            )
            self.conn.commit()
            if is_new:
                self._safe_item_event(
                    "added_to_library", album_id=album_id, artist_id=artist_id or None, message=f"Added album '{title}'"
                )

        album = self.get_library_album(album_id)
        if album is None:
            raise RuntimeError(f"Failed to upsert library album {album_id}")
        return album

    def set_library_album_total_tracks(self, album_id: str, count: int, authoritative: bool = False) -> None:
        """Stores the release's track count (ignored when not positive).

        The stored value only grows (``max(existing, count)``): a provider can describe a shorter edition than the one
        already recorded. ``authoritative=True`` (a full MusicBrainz release with all media) replaces it outright.
        """
        if int(count) <= 0:
            return
        sql = (
            "UPDATE library_albums SET total_tracks = ? WHERE id = ?"
            if authoritative
            else "UPDATE library_albums SET total_tracks = MAX(COALESCE(total_tracks, 0), ?) WHERE id = ?"
        )
        with self._lock:
            self.conn.execute(sql, (int(count), str(album_id)))
            self.conn.commit()

    def set_library_album_cover_url(self, album_id: str, cover_url: str) -> None:
        """Updates the cover_url and updated_at timestamp for a library album."""
        with self._lock:
            self.conn.execute(
                "UPDATE library_albums SET cover_url = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (cover_url, str(album_id)),
            )
            self.conn.commit()

    def get_library_album(self, album_id: str) -> Optional[dict[str, Any]]:
        """Retrieves a single library album by ID."""
        with self.reader() as conn:
            cur = conn.execute(
                "SELECT * FROM library_albums WHERE id = ?",
                (str(album_id),),
            )
            row = cur.fetchone()
            return self._map_library_album(row) if row else None

    @staticmethod
    def _fetch_album_track_counts(conn: sqlite3.Connection, rows: list[sqlite3.Row]) -> dict[str, int]:
        ids = [str(row["id"]) for row in rows]
        placeholders = ",".join("?" for _ in ids)
        cur = conn.execute(
            f"SELECT album_id, COUNT(*) FROM library_tracks WHERE album_id IN ({placeholders}) GROUP BY album_id",
            ids,
        )
        return {str(row[0]): int(row[1]) for row in cur.fetchall()}

    @staticmethod
    def _pick_album_for_release_group(
        rows: list[sqlite3.Row],
        release_group_id: str | None,
        require_unique: bool = False,
        counts: dict[str, int] | None = None,
    ) -> sqlite3.Row | None:
        if not rows:
            return None
        if release_group_id is None:
            if require_unique and len(rows) > 1:
                return None
            track_counts = counts or {}

            def _rank(row: sqlite3.Row) -> tuple[int, int, int, int]:
                n = track_counts.get(str(row["id"]), 0)
                return (
                    0 if n > 0 else 1,
                    0 if row["album_type"] == "album" else 1,
                    0 if row["mb_release_id"] else (1 if row["mb_release_group_id"] else 2),
                    -n,
                )

            return min(rows, key=_rank)
        rg = str(release_group_id)
        same_rg = [row for row in rows if row["mb_release_group_id"] and str(row["mb_release_group_id"]) == rg]
        if same_rg:
            return None if (require_unique and len(same_rg) > 1) else same_rg[0]
        unlinked = [row for row in rows if not row["mb_release_group_id"]]
        if not unlinked or (require_unique and len(unlinked) > 1):
            return None
        return unlinked[0]

    def get_library_album_by_title(
        self, artist_id: str, title: str, release_group_id: str | None = None
    ) -> dict[str, Any] | None:
        """Retrieves a library album by artist ID and title using clean_library_name, then album_titles_match.

        When ``release_group_id`` is given, a row already linked to a different release group is never returned
        (an album and a single can share a normalised title); an exact RG match is preferred over an unlinked row.
        """
        from trackseerr.album_titles import album_titles_match

        clean = clean_library_name(title)
        with self.reader() as conn:
            rows = conn.execute(
                "SELECT * FROM library_albums WHERE artist_id = ? AND clean_title = ?",
                (str(artist_id), clean),
            ).fetchall()
            counts = self._fetch_album_track_counts(conn, rows) if (release_group_id is None and len(rows) > 1) else None
            picked = self._pick_album_for_release_group(rows, release_group_id, require_unique=False, counts=counts)
            if picked is not None:
                return self._map_library_album(picked)
            all_rows = conn.execute(
                "SELECT * FROM library_albums WHERE artist_id = ?",
                (str(artist_id),),
            ).fetchall()
        matched = [row for row in all_rows if album_titles_match(row["title"], title)]
        picked = self._pick_album_for_release_group(matched, release_group_id, require_unique=True)
        return self._map_library_album(picked) if picked is not None else None

    def get_library_album_by_foreign_id(
        self, foreign_id: str, artist_id: Optional[str] = None
    ) -> Optional[dict[str, Any]]:
        """Retrieves a library album by foreign_album_id and optional artist_id."""
        with self.reader() as conn:
            if artist_id:
                cur = conn.execute(
                    "SELECT * FROM library_albums WHERE foreign_album_id = ? AND artist_id = ? LIMIT 1",
                    (str(foreign_id), str(artist_id)),
                )
            else:
                cur = conn.execute(
                    "SELECT * FROM library_albums WHERE foreign_album_id = ? LIMIT 1",
                    (str(foreign_id),),
                )
            row = cur.fetchone()
            return self._map_library_album(row) if row else None

    def get_library_album_by_release_group_id(
        self, mb_release_group_id: str
    ) -> Optional[dict[str, Any]]:
        """Retrieves a library album by MusicBrainz release group ID."""
        with self.reader() as conn:
            cur = conn.execute(
                "SELECT * FROM library_albums WHERE mb_release_group_id = ? LIMIT 1",
                (str(mb_release_group_id),),
            )
            row = cur.fetchone()
            return self._map_library_album(row) if row else None


    def list_library_albums(
        self,
        artist_id: Optional[str] = None,
        monitored_only: bool = False,
        query: Optional[str] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """Lists library albums with optional artist filtering and pagination."""
        sql = "SELECT * FROM library_albums WHERE 1=1"
        params: list[Any] = []
        if artist_id:
            sql += " AND artist_id = ?"
            params.append(str(artist_id))
        if monitored_only:
            sql += " AND monitored = 1"
        if query:
            clean_q = clean_library_name(query)
            sql += " AND (clean_title LIKE ? OR title LIKE ?)"
            params.extend([f"%{clean_q}%", f"%{query}%"])
        sql += " ORDER BY year DESC, title COLLATE NOCASE ASC LIMIT ? OFFSET ?"
        params.extend([int(limit), int(offset)])

        with self.reader() as conn:
            cur = conn.execute(sql, params)
            return [self._map_library_album(row) for row in cur.fetchall()]

    def delete_library_album(self, album_id: str) -> bool:
        """Deletes a library album and cascades to child tracks and files (history is kept)."""
        with self._lock:
            self._emit_removed("album", str(album_id))
            forget_server_items_for_album_tracks_cur(self.conn.cursor(), album_id)
            cur = self.conn.execute(
                "DELETE FROM library_albums WHERE id = ?",
                (str(album_id),),
            )
            self.conn.commit()
            return cur.rowcount > 0

    def _cancel_pending_profile_recompute_for_albums(self, album_ids: list[str]) -> None:
        """A manual album monitor edit cancels a deferred profile recompute so it can never undo the user's choice.

        Caller holds ``self._lock``; the surrounding transaction commits.
        """
        marks = ", ".join("?" for _ in album_ids)
        self.conn.execute(
            "UPDATE library_artists SET pending_profile_recompute = 0 WHERE pending_profile_recompute = 1 "
            f"AND id IN (SELECT artist_id FROM library_albums WHERE id IN ({marks}))",
            list(album_ids),
        )

    def _cancel_pending_profile_recompute_for_tracks(self, track_ids: list[str]) -> None:
        """A manual track monitor edit cancels a deferred profile recompute (same rule as for albums).

        Caller holds ``self._lock``; the surrounding transaction commits.
        """
        marks = ", ".join("?" for _ in track_ids)
        self.conn.execute(
            "UPDATE library_artists SET pending_profile_recompute = 0 WHERE pending_profile_recompute = 1 "
            f"AND id IN (SELECT artist_id FROM library_tracks WHERE id IN ({marks}))",
            list(track_ids),
        )

    def set_library_artist_mbid(self, artist_id: str, mbid: str) -> None:
        """Stores a resolved MusicBrainz artist id."""
        with self._lock:
            self.conn.execute(
                "UPDATE library_artists SET mbid = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (str(mbid), str(artist_id)),
            )
            self.conn.commit()

    def set_pending_profile_recompute(self, artist_id: str, pending: bool) -> None:
        """Sets or clears the deferred metadata-profile recompute flag of an artist."""
        with self._lock:
            self.conn.execute(
                "UPDATE library_artists SET pending_profile_recompute = ? WHERE id = ?",
                (1 if pending else 0, str(artist_id)),
            )
            self.conn.commit()

    def _close_requests_for_unmonitored_albums(
        self, album_ids: list[str], *, cascade_tracks: bool = True
    ) -> None:
        """Marks linked open requests rejected/unmonitored when an admin unmonitors albums (caller holds ``_lock``)."""
        if not album_ids:
            return
        marks = ", ".join("?" for _ in album_ids)
        if cascade_tracks:
            self.conn.execute(
                f"""
                UPDATE music_requests
                SET status = 'rejected',
                    status_reason = 'unmonitored',
                    status_message = 'Unmonitored in library',
                    retry_attempts = 0,
                    next_attempt_at = NULL,
                    updated_at = CURRENT_TIMESTAMP
                WHERE status IN ('pending', 'approved', 'processing')
                  AND (
                      catalog_album_id IN ({marks})
                      OR catalog_track_id IN (SELECT id FROM library_tracks WHERE album_id IN ({marks}))
                  )
                """,
                [*album_ids, *album_ids],
            )
        else:
            self.conn.execute(
                f"""
                UPDATE music_requests
                SET status = 'rejected',
                    status_reason = 'unmonitored',
                    status_message = 'Unmonitored in library',
                    retry_attempts = 0,
                    next_attempt_at = NULL,
                    updated_at = CURRENT_TIMESTAMP
                WHERE status IN ('pending', 'approved', 'processing')
                  AND catalog_album_id IN ({marks})
                  AND catalog_track_id IS NULL
                """,
                list(album_ids),
            )

    def _close_requests_for_unmonitored_tracks(self, track_ids: list[str]) -> None:
        """Marks linked open track requests rejected/unmonitored when an admin unmonitors tracks (caller holds ``_lock``)."""
        if not track_ids:
            return
        marks = ", ".join("?" for _ in track_ids)
        self.conn.execute(
            f"""
            UPDATE music_requests
            SET status = 'rejected',
                status_reason = 'unmonitored',
                status_message = 'Unmonitored in library',
                retry_attempts = 0,
                next_attempt_at = NULL,
                updated_at = CURRENT_TIMESTAMP
            WHERE status IN ('pending', 'approved', 'processing')
              AND catalog_track_id IN ({marks})
            """,
            list(track_ids),
        )

    def mark_requests_files_deleted_for_albums(
        self, album_ids: list[str], *, cascade_tracks: bool = True
    ) -> int:
        """Marks fulfilled requests as files_deleted when an album is removed or unmonitored after file deletion."""
        if not album_ids:
            return 0
        ids = [str(aid) for aid in album_ids]
        marks = ", ".join("?" for _ in ids)
        with self._lock:
            if cascade_tracks:
                cur = self.conn.execute(
                    f"""
                    UPDATE music_requests
                    SET status_reason = 'files_deleted',
                        status_message = 'Files deleted',
                        retry_attempts = 0,
                        next_attempt_at = NULL,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE status IN ('available', 'completed')
                      AND (
                          catalog_album_id IN ({marks})
                          OR catalog_track_id IN (SELECT id FROM library_tracks WHERE album_id IN ({marks}))
                      )
                    """,
                    [*ids, *ids],
                )
            else:
                cur = self.conn.execute(
                    f"""
                    UPDATE music_requests
                    SET status_reason = 'files_deleted',
                        status_message = 'Files deleted',
                        retry_attempts = 0,
                        next_attempt_at = NULL,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE status IN ('available', 'completed')
                      AND catalog_album_id IN ({marks})
                      AND catalog_track_id IS NULL
                    """,
                    ids,
                )
            self.conn.commit()
            return int(cur.rowcount)

    def mark_requests_files_deleted_for_tracks(self, track_ids: list[str]) -> int:
        """Marks fulfilled track requests as files_deleted when their files are deleted and the track is unmonitored."""
        if not track_ids:
            return 0
        ids = [str(tid) for tid in track_ids]
        marks = ", ".join("?" for _ in ids)
        with self._lock:
            cur = self.conn.execute(
                f"""
                UPDATE music_requests
                SET status_reason = 'files_deleted',
                    status_message = 'Files deleted',
                    retry_attempts = 0,
                    next_attempt_at = NULL,
                    updated_at = CURRENT_TIMESTAMP
                WHERE status IN ('available', 'completed')
                  AND catalog_track_id IN ({marks})
                """,
                ids,
            )
            self.conn.commit()
            return int(cur.rowcount)

    def set_album_monitored(
        self, album_id: str, monitored: bool, cascade_tracks: bool = True, *, by_hand: bool = False
    ) -> bool:
        """Sets monitoring status for an album and optionally cascades to child tracks."""
        val = 1 if monitored else 0
        with self._lock:
            before = self.conn.execute("SELECT monitored FROM library_albums WHERE id = ?", (str(album_id),)).fetchone()
            if by_hand:
                cur = self.conn.execute(
                    "UPDATE library_albums SET monitored = ?, monitored_by_hand = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (val, val, str(album_id)),
                )
            else:
                cur = self.conn.execute(
                    "UPDATE library_albums SET monitored = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (val, str(album_id)),
                )
            if cur.rowcount == 0:
                return False
            self._cancel_pending_profile_recompute_for_albums([str(album_id)])
            if cascade_tracks:
                self.conn.execute(
                    "UPDATE library_tracks SET monitored = ?, updated_at = CURRENT_TIMESTAMP WHERE album_id = ?",
                    (val, str(album_id)),
                )
            if not monitored:
                # Unmonitoring ends "Getting it myself".
                self.conn.execute("UPDATE library_albums SET collecting_since = NULL WHERE id = ?", (str(album_id),))
            if not monitored and by_hand:
                self._close_requests_for_unmonitored_albums([str(album_id)], cascade_tracks=cascade_tracks)
            self.conn.commit()
            if before is not None and int(before["monitored"]) != val:
                self._safe_item_event(
                    "monitored" if val else "unmonitored", album_id=str(album_id),
                    details={"cascade_tracks": bool(cascade_tracks)},
                )
            return True

    def set_album_physical_plan(self, album_id: str, plan: Optional[str]) -> bool:
        """Stores an album's digital plan only; no monitoring or collecting side effects."""
        with self._lock:
            cur = self.conn.execute(
                "UPDATE library_albums SET physical_plan = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (plan, str(album_id)),
            )
            self.conn.commit()
            return cur.rowcount > 0

    def set_album_physical(
        self, album_id: str, formats: list[str], plan: Optional[str], *, apply_plan: bool = True
    ) -> bool:
        """Replaces the physical copies an album has at home and applies the digital plan.

        ``rip`` marks it "Getting it myself", ``download`` monitors it for normal grabs, ``none`` stops
        collecting and unmonitors it by hand. With no formats the plan is cleared and monitoring is left alone.
        With ``apply_plan=False`` the plan is stored but its monitoring side effects are not re-applied.
        Returns False when the album does not exist.
        """
        aid = str(album_id)
        wanted = sorted({str(f).strip().lower() for f in formats if str(f).strip()})
        if wanted and plan not in ("rip", "download", "none"):
            raise ValueError("A plan (rip, download or none) is required when an album has physical copies")
        stored_plan = plan if wanted else None
        with self._lock:
            if self.conn.execute("SELECT 1 FROM library_albums WHERE id = ?", (aid,)).fetchone() is None:
                return False
            self.conn.execute("DELETE FROM album_physical_copies WHERE album_id = ?", (aid,))
            self.conn.executemany(
                "INSERT INTO album_physical_copies (album_id, format) VALUES (?, ?)", [(aid, f) for f in wanted]
            )
            self.conn.execute(
                "UPDATE library_albums SET physical_plan = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (stored_plan, aid),
            )
            self.conn.commit()
            if not apply_plan:
                return True
            if stored_plan == "rip":
                self.set_album_collecting(aid, True)
            elif stored_plan == "download":
                self.set_album_collecting(aid, False)
                self.set_album_monitored(aid, True, cascade_tracks=True, by_hand=True)
            elif stored_plan == "none":
                self.set_album_collecting(aid, False)
                self.set_album_monitored(aid, False, cascade_tracks=True, by_hand=True)
            return True

    def get_album_physical(self, album_ids: list[str]) -> dict[str, list[str]]:
        """Returns each album's physical formats (sorted), batched; albums with none are left out."""
        ids = [str(a) for a in album_ids]
        out: dict[str, list[str]] = {}
        with self._lock:
            for start in range(0, len(ids), 500):
                chunk = ids[start : start + 500]
                marks = ",".join("?" for _ in chunk)
                rows = self.conn.execute(
                    f"SELECT album_id, format FROM album_physical_copies WHERE album_id IN ({marks}) "
                    "ORDER BY album_id, format",
                    chunk,
                ).fetchall()
                for row in rows:
                    out.setdefault(str(row[0]), []).append(str(row[1]))
        return out

    def get_album_file_sources(self, album_ids: list[str]) -> dict[str, tuple[list[str], list[str]]]:
        """Returns each album's ``(sources, stores)`` of its files (distinct, sorted), batched; unknown ones left out."""
        ids = [str(a) for a in album_ids]
        sources: dict[str, set[str]] = {}
        stores: dict[str, set[str]] = {}
        with self._lock:
            for start in range(0, len(ids), 500):
                chunk = ids[start : start + 500]
                marks = ",".join("?" for _ in chunk)
                rows = self.conn.execute(
                    "SELECT t.album_id, f.source, f.source_store FROM library_files f "
                    f"JOIN library_tracks t ON t.id = f.track_id WHERE t.album_id IN ({marks}) "
                    "AND f.source IS NOT NULL",
                    chunk,
                ).fetchall()
                for album_id, source, store in rows:
                    sources.setdefault(str(album_id), set()).add(str(source))
                    if store:
                        stores.setdefault(str(album_id), set()).add(str(store))
        return {aid: (sorted(found), sorted(stores.get(aid, set()))) for aid, found in sources.items()}

    def set_album_collecting(self, album_id: str, collecting: bool) -> bool:
        """Marks or clears an album's 'getting it myself' flag and drops parked delayed grabs when setting."""
        aid = str(album_id)
        if collecting and not self.set_album_monitored(aid, True, cascade_tracks=True, by_hand=True):
            return False
        with self._lock:
            if collecting:
                cur = self.conn.execute(
                    "UPDATE library_albums SET collecting_since = COALESCE(collecting_since, CURRENT_TIMESTAMP), "
                    "updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (aid,),
                )
            else:
                cur = self.conn.execute(
                    "UPDATE library_albums SET collecting_since = NULL, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (aid,),
                )
            if cur.rowcount == 0:
                return False
            if collecting:
                self.conn.execute(
                    "DELETE FROM pending_releases WHERE album_id = ? "
                    "OR track_id IN (SELECT id FROM library_tracks WHERE album_id = ?)",
                    (aid, aid),
                )
                self._delete_idless_pending_for_album(aid)
            self.conn.commit()
            return True

    def _delete_idless_pending_for_album(self, album_id: str) -> None:
        """Deletes parked releases without ids that match the album by artist and title (caller holds ``_lock``)."""
        from trackseerr.exclusions import exclusion_norm

        row = self.conn.execute(
            "SELECT a.title AS title, ar.name AS artist_name FROM library_albums a "
            "JOIN library_artists ar ON ar.id = a.artist_id WHERE a.id = ?",
            (album_id,),
        ).fetchone()
        if row is None:
            return
        artist_key = exclusion_norm(row["artist_name"])
        title_key = exclusion_norm(row["title"])
        if not artist_key or not title_key:
            return
        candidates = self.conn.execute(
            "SELECT id, artist_name, album, title FROM pending_releases "
            "WHERE (album_id IS NULL OR album_id = '') AND (track_id IS NULL OR track_id = '')"
        ).fetchall()
        doomed = [
            int(c["id"])
            for c in candidates
            if exclusion_norm(c["artist_name"]) == artist_key
            and title_key in (exclusion_norm(c["album"]), exclusion_norm(c["title"]))
        ]
        for pending_id in doomed:
            self.conn.execute("DELETE FROM pending_releases WHERE id = ?", (pending_id,))

    def clear_collected_albums(self) -> int:
        """Clears collecting_since on albums whose monitored tracks all have files."""
        with self._lock:
            cur = self.conn.execute(
                """
                UPDATE library_albums
                SET collecting_since = NULL
                WHERE collecting_since IS NOT NULL
                  AND EXISTS (SELECT 1 FROM library_tracks t2 WHERE t2.album_id = library_albums.id AND t2.monitored = 1)
                  AND NOT EXISTS (
                      SELECT 1 FROM library_tracks t
                      WHERE t.album_id = library_albums.id
                        AND t.monitored = 1
                        AND NOT EXISTS (SELECT 1 FROM library_files f WHERE f.track_id = t.id)
                  )
                """
            )
            self.conn.commit()
            return cur.rowcount

    def album_collecting_since(self, album_id: str) -> Optional[str]:
        """Returns the collecting_since timestamp for an album, or None if not set or missing."""
        with self._lock:
            row = self.conn.execute(
                "SELECT collecting_since FROM library_albums WHERE id = ?",
                (str(album_id),),
            ).fetchone()
            return row["collecting_since"] if row is not None else None

    def upsert_library_track(
        self, track_data: Union[LibraryTrack, dict[str, Any]], preserve_monitoring: bool = False
    ) -> dict[str, Any]:
        """Creates or updates a native library track (``preserve_monitoring`` keeps an existing row's flag)."""
        d = track_data.to_dict() if hasattr(track_data, "to_dict") else dict(track_data)
        track_id = str(d.get("id") or uuid.uuid4())
        album_id = str(d.get("album_id") or "")
        artist_id = str(d.get("artist_id") or "")
        title = str(d.get("title") or "")
        clean_title = clean_library_name(d.get("clean_title") or title)
        sort_title = library_sort_key(title)
        track_number = int(d.get("track_number", 1))
        disc_number = int(d.get("disc_number", 1))
        duration_seconds = float(d["duration_seconds"]) if d.get("duration_seconds") is not None else None
        monitored = 1 if d.get("monitored", True) else 0
        foreign_track_id = str(d["foreign_track_id"]) if d.get("foreign_track_id") is not None else None
        mb_recording_id = str(d["mb_recording_id"]) if d.get("mb_recording_id") is not None else None
        isrc = str(d["isrc"]) if d.get("isrc") is not None else None
        created_at = d.get("created_at")

        with self._lock:
            # Normal albums own their tracks; Various Artists tracks keep their performer.
            album_row = self.conn.execute(
                "SELECT a.artist_id, ar.mbid FROM library_albums a "
                "LEFT JOIN library_artists ar ON ar.id = a.artist_id WHERE a.id = ?",
                (album_id,),
            ).fetchone()
            if album_row and album_row[0] and str(album_row[1] or "").lower() != VARIOUS_ARTISTS_MBID:
                artist_id = str(album_row[0])
            if self.conn.execute("SELECT 1 FROM library_tracks WHERE id = ?", (track_id,)).fetchone() is None:
                # A new id for a track the album already holds is a duplicate, not a new track: reuse the row.
                dup = None
                if foreign_track_id:
                    dup = self.conn.execute(
                        "SELECT id FROM library_tracks WHERE album_id = ? AND foreign_track_id = ? LIMIT 1",
                        (album_id, foreign_track_id),
                    ).fetchone()
                if dup is None and clean_title and duration_seconds is not None:
                    # disc/number default to 1, so only a non-empty title AND a matching known duration prove identity.
                    dup = self.conn.execute(
                        "SELECT id FROM library_tracks WHERE album_id = ? AND disc_number = ? "
                        "AND track_number = ? AND clean_title = ? AND duration_seconds IS NOT NULL "
                        "AND ABS(duration_seconds - ?) <= ? LIMIT 1",
                        (album_id, disc_number, track_number, clean_title, duration_seconds,
                         _TRACK_DURATION_TOLERANCE),
                    ).fetchone()
                if dup is not None:
                    track_id = str(dup[0])
            self.conn.execute(
                """
                INSERT INTO library_tracks (
                    id, album_id, artist_id, title, clean_title, sort_title, search_text, search_clean,
                    track_number, disc_number, duration_seconds, monitored, foreign_track_id,
                    mb_recording_id, isrc,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, COALESCE(?, CURRENT_TIMESTAMP), CURRENT_TIMESTAMP)
                ON CONFLICT(id) DO UPDATE SET
                    album_id = excluded.album_id,
                    artist_id = excluded.artist_id,
                    title = excluded.title,
                    clean_title = excluded.clean_title,
                    sort_title = excluded.sort_title,
                    search_text = excluded.search_text,
                    search_clean = excluded.search_clean,
                    track_number = excluded.track_number,
                    disc_number = excluded.disc_number,
                    duration_seconds = COALESCE(excluded.duration_seconds, library_tracks.duration_seconds),
                    monitored = CASE WHEN ? THEN library_tracks.monitored ELSE excluded.monitored END,
                    foreign_track_id = COALESCE(excluded.foreign_track_id, library_tracks.foreign_track_id),
                    mb_recording_id = COALESCE(excluded.mb_recording_id, library_tracks.mb_recording_id),
                    isrc = COALESCE(excluded.isrc, library_tracks.isrc),
                    updated_at = CURRENT_TIMESTAMP
                """,
                (
                    track_id,
                    album_id,
                    artist_id,
                    title,
                    clean_title,
                    sort_title,
                    fold_search_text(title),
                    fold_search_text(clean_title),
                    track_number,
                    disc_number,
                    duration_seconds,
                    monitored,
                    foreign_track_id,
                    mb_recording_id,
                    isrc,
                    created_at,
                    1 if preserve_monitoring else 0,
                ),
            )
            self.conn.commit()

        track = self.get_library_track(track_id)
        if track is None:
            raise RuntimeError(f"Failed to upsert library track {track_id}")
        return track

    _CREDIT_SOURCE_RANK = {"title": 1, "tags": 2, "musicbrainz": 3}

    def replace_track_artists(self, track_id: str, credits: list[dict[str, Any]]) -> None:
        """Replaces a track's artist credits (positions 0..n in list order) in one transaction.

        Source precedence is musicbrainz > tags > title: the incoming list is ranked by its best source, and if
        the track already has rows from a higher-precedence source the call is a no-op, so MusicBrainz credits are
        never overwritten by tag- or title-derived ones. Equal or higher incoming rank replaces.
        """
        rank = self._CREDIT_SOURCE_RANK
        incoming = max((rank.get(str(c.get("source")), 0) for c in credits), default=0)
        with self._lock:
            existing_sources = [
                r[0]
                for r in self.conn.execute(
                    "SELECT DISTINCT source FROM library_track_artists WHERE track_id = ?", (str(track_id),)
                ).fetchall()
            ]
            existing = max((rank.get(str(s), 0) for s in existing_sources), default=0)
            if existing > incoming:
                return
            try:
                self.conn.execute("DELETE FROM library_track_artists WHERE track_id = ?", (str(track_id),))
                for position, credit in enumerate(credits):
                    self.conn.execute(
                        "INSERT INTO library_track_artists "
                        "(track_id, position, artist_name, artist_mbid, role, join_phrase, source) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (
                            str(track_id),
                            position,
                            str(credit["artist_name"]),
                            credit.get("artist_mbid") or None,
                            str(credit.get("role") or "primary"),
                            str(credit.get("join_phrase") or ""),
                            str(credit.get("source") or "musicbrainz"),
                        ),
                    )
                self.conn.commit()
            except sqlite3.Error:
                self.conn.rollback()
                raise

    def list_albums_needing_credits(self, after_id: Optional[str], limit: int) -> list[dict[str, Any]]:
        """Albums with a track that has a file but no artist credits, keyset-paged by album id (ascending)."""
        sql = (
            "SELECT a.id, a.title, a.mb_release_group_id, a.artist_id FROM library_albums a "
            "WHERE EXISTS (SELECT 1 FROM library_tracks t WHERE t.album_id = a.id "
            "AND EXISTS (SELECT 1 FROM library_files f WHERE f.track_id = t.id) "
            "AND NOT EXISTS (SELECT 1 FROM library_track_artists c WHERE c.track_id = t.id))"
        )
        params: list[Any] = []
        if after_id:
            sql += " AND a.id > ?"
            params.append(str(after_id))
        sql += " ORDER BY a.id LIMIT ?"
        params.append(int(limit))
        with self.reader() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [
            {"id": r[0], "title": r[1], "mb_release_group_id": r[2], "artist_id": r[3]} for r in rows
        ]

    def list_album_tracks_with_files(self, album_id: str) -> list[dict[str, Any]]:
        """Tracks of an album that have a file, with one file path each and whether credits already exist."""
        sql = (
            "SELECT t.id, t.title, t.disc_number, t.track_number, t.mb_recording_id, "
            "(SELECT MIN(f.file_path) FROM library_files f WHERE f.track_id = t.id), "
            "EXISTS (SELECT 1 FROM library_track_artists c WHERE c.track_id = t.id) "
            "FROM library_tracks t WHERE t.album_id = ? "
            "AND EXISTS (SELECT 1 FROM library_files f WHERE f.track_id = t.id) "
            "ORDER BY t.disc_number, t.track_number, t.id"
        )
        with self.reader() as conn:
            rows = conn.execute(sql, (str(album_id),)).fetchall()
        return [
            {
                "id": r[0], "title": r[1], "disc_number": r[2], "track_number": r[3],
                "mb_recording_id": r[4], "file_path": r[5], "has_credits": bool(r[6]),
            }
            for r in rows
        ]

    def max_owned_disc(self, album_id: str) -> int:
        """Highest disc number among the album's tracks that have a file, minimum 1."""
        with self.reader() as conn:
            cur = conn.execute(
                "SELECT MAX(t.disc_number) FROM library_tracks t "
                "WHERE t.album_id = ? AND (t.has_file = 1 OR EXISTS (SELECT 1 FROM library_files f WHERE f.track_id = t.id))",
                (str(album_id),),
            )
            row = cur.fetchone()
            if row and row[0] is not None:
                return max(1, int(row[0]))
            return 1

    _CREDIT_COLUMNS = "track_id, position, artist_name, artist_mbid, role, join_phrase, source"

    @staticmethod
    def _credit_row(row: Any) -> dict[str, Any]:
        return {
            "position": row[1],
            "artist_name": row[2],
            "artist_mbid": row[3],
            "role": row[4],
            "join_phrase": row[5],
            "source": row[6],
        }

    def list_track_artists(self, track_id: str) -> list[dict[str, Any]]:
        """Returns a track's artist credits ordered by position."""
        with self.reader() as conn:
            rows = conn.execute(
                f"SELECT {self._CREDIT_COLUMNS} FROM library_track_artists WHERE track_id = ? ORDER BY position",
                (str(track_id),),
            ).fetchall()
        return [self._credit_row(r) for r in rows]

    def list_track_artists_for_album(self, album_id: str) -> dict[str, list[dict[str, Any]]]:
        """Returns ``{track_id: credits}`` for every credited track of an album (one query)."""
        with self.reader() as conn:
            rows = conn.execute(
                "SELECT a.track_id, a.position, a.artist_name, a.artist_mbid, a.role, a.join_phrase, a.source "
                "FROM library_track_artists a JOIN library_tracks t ON t.id = a.track_id "
                "WHERE t.album_id = ? ORDER BY a.track_id, a.position",
                (str(album_id),),
            ).fetchall()
        out: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            out.setdefault(str(r[0]), []).append(self._credit_row(r))
        return out

    def get_monitored_track_titles_by_artists(self, clean_names: Iterable[str]) -> dict[str, list[str]]:
        """Return monitored library_tracks titles grouped by library_artists.clean_name."""
        names = sorted({n for n in clean_names if n})
        if not names:
            return {}
        grouped: dict[str, list[str]] = {}
        chunk_size = 500
        with self.reader() as conn:
            for i in range(0, len(names), chunk_size):
                chunk = names[i : i + chunk_size]
                marks = ",".join("?" for _ in chunk)
                rows = conn.execute(
                    f"""
                    SELECT la.clean_name, lt.title
                    FROM library_tracks lt
                    JOIN library_artists la ON la.id = lt.artist_id
                    WHERE lt.monitored = 1
                      AND la.clean_name IN ({marks})
                    """,
                    tuple(chunk),
                ).fetchall()
                for row in rows:
                    grouped.setdefault(str(row["clean_name"]), []).append(str(row["title"]))
        return grouped

    def get_library_track(self, track_id: str) -> Optional[dict[str, Any]]:
        """Retrieves a single library track by ID."""
        with self.reader() as conn:
            cur = conn.execute(
                "SELECT * FROM library_tracks WHERE id = ?",
                (str(track_id),),
            )
            row = cur.fetchone()
            return self._map_library_track(row) if row else None

    def get_library_track_by_mb_recording_id(
        self, mb_recording_id: str, album_id: Optional[str] = None
    ) -> Optional[dict[str, Any]]:
        """Retrieves a library track by MusicBrainz recording id (first match), or None.

        When ``album_id`` is given the match is limited to that album.
        """
        if not mb_recording_id:
            return None
        query = "SELECT * FROM library_tracks WHERE mb_recording_id = ?"
        params: list[Any] = [str(mb_recording_id)]
        if album_id is not None:
            query += " AND album_id = ?"
            params.append(str(album_id))
        with self.reader() as conn:
            cur = conn.execute(query + " LIMIT 1", params)
            row = cur.fetchone()
            return self._map_library_track(row) if row else None

    def find_library_track_by_isrc(self, isrc: str) -> Optional[dict[str, Any]]:
        """Retrieves a filed library track matching ``isrc`` (case-insensitive), or None."""
        clean_isrc = (isrc or "").strip().upper()
        if not clean_isrc:
            return None
        with self.reader() as conn:
            cur = conn.execute(
                """
                SELECT * FROM library_tracks
                WHERE UPPER(isrc) = ?
                  AND (has_file = 1 OR EXISTS (SELECT 1 FROM library_files f WHERE f.track_id = library_tracks.id))
                LIMIT 1
                """,
                (clean_isrc,),
            )
            row = cur.fetchone()
            return self._map_library_track(row) if row else None

    def get_library_track_by_foreign_id(
        self,
        foreign_id: str,
        album_id: Optional[str] = None,
        artist_id: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        """Retrieves a library track by foreign_track_id and optional album_id / artist_id."""
        clauses = ["foreign_track_id = ?"]
        params: list[Any] = [str(foreign_id)]
        if album_id:
            clauses.append("album_id = ?")
            params.append(str(album_id))
        if artist_id:
            clauses.append("artist_id = ?")
            params.append(str(artist_id))
        with self.reader() as conn:
            cur = conn.execute(
                f"SELECT * FROM library_tracks WHERE {' AND '.join(clauses)} LIMIT 1",
                params,
            )
            row = cur.fetchone()
            return self._map_library_track(row) if row else None

    def find_library_tracks_by_clean_title(
        self,
        clean_title: str,
        artist_id: Optional[str] = None,
        credited_artist: Optional[str] = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """Library tracks whose clean title is ``clean_title``, owned by ``artist_id`` or credited to ``credited_artist``.

        The credit match covers compilation tracks filed under another album artist (primary or featured credit,
        case-insensitive). Rows holding a file sort first, then those whose file meets the quality cutoff; each
        row carries ``has_file``. Without an artist filter nothing is returned.
        """
        clean = clean_library_name(clean_title)
        owners: list[str] = []
        params: list[Any] = [clean]
        if artist_id is not None:
            owners.append("t.artist_id = ?")
            params.append(str(artist_id))
        if credited_artist:
            owners.append(
                "EXISTS (SELECT 1 FROM library_track_artists a WHERE a.track_id = t.id "
                "AND lower(a.artist_name) = lower(?) AND a.role IN ('primary','featured'))"
            )
            params.append(credited_artist)
        if not clean or not owners:
            return []
        has_file = "EXISTS (SELECT 1 FROM library_files f WHERE f.track_id = t.id)"
        met = "EXISTS (SELECT 1 FROM library_files f WHERE f.track_id = t.id AND f.cutoff_met = 1)"
        query = (
            f"SELECT t.*, {has_file} AS has_file FROM library_tracks t "
            f"WHERE t.clean_title = ? AND ({' OR '.join(owners)}) "
            f"ORDER BY {has_file} DESC, {met} DESC LIMIT ?"
        )
        params.append(int(limit))
        with self.reader() as conn:
            rows = conn.execute(query, params).fetchall()
            out: list[dict[str, Any]] = []
            for row in rows:
                track = self._map_library_track(row)
                track["has_file"] = bool(row["has_file"])
                out.append(track)
            return out

    def list_filed_tracks_for_artist(
        self, artist_id: str, limit: int = 5000
    ) -> list[dict[str, Any]]:
        """Library tracks owned by ``artist_id`` that have a file on disk."""
        if not artist_id:
            return []
        met = "EXISTS (SELECT 1 FROM library_files f WHERE f.track_id = t.id AND f.cutoff_met = 1)"
        query = (
            f"SELECT t.*, {met} AS cutoff_met FROM library_tracks t "
            "WHERE t.artist_id = ? AND EXISTS (SELECT 1 FROM library_files f WHERE f.track_id = t.id) "
            "ORDER BY t.id LIMIT ?"
        )
        with self.reader() as conn:
            rows = conn.execute(query, (str(artist_id), int(limit))).fetchall()
            out: list[dict[str, Any]] = []
            for row in rows:
                track = self._map_library_track(row)
                track["has_file"] = True
                track["cutoff_met"] = bool(row["cutoff_met"])
                out.append(track)
            return out

    def list_owned_track_titles_for_artist_name(self, artist: str) -> list[str]:
        """Titles of library tracks with a file on disk whose artist matches ``artist`` by clean_name."""
        clean = clean_library_name(artist or "")
        if not clean:
            return []
        query = (
            "SELECT t.title FROM library_tracks t "
            "JOIN library_artists a ON a.id = t.artist_id "
            "WHERE a.clean_name = ? "
            "AND EXISTS (SELECT 1 FROM library_files f WHERE f.track_id = t.id) "
            "ORDER BY t.id"
        )
        with self.reader() as conn:
            rows = conn.execute(query, (clean,)).fetchall()
            return [str(row["title"]) for row in rows if row["title"]]

    def list_track_titles_by_artist_name(self, artist: str) -> list[str]:
        """Titles of all library tracks (monitored or not) whose artist matches ``artist`` by clean_name."""
        clean = clean_library_name(artist or "")
        if not clean:
            return []
        query = (
            "SELECT t.title FROM library_tracks t "
            "JOIN library_artists a ON a.id = t.artist_id "
            "WHERE a.clean_name = ? "
            "ORDER BY t.id"
        )
        with self.reader() as conn:
            rows = conn.execute(query, (clean,)).fetchall()
            return [str(row["title"]) for row in rows if row["title"]]

    def list_fileless_tracks_for_artist(
        self, artist_id: str, limit: int = 5000
    ) -> list[dict[str, Any]]:
        """Library tracks owned by ``artist_id`` that do not have a file on disk."""
        if not artist_id:
            return []
        query = (
            "SELECT t.* FROM library_tracks t "
            "WHERE t.artist_id = ? AND NOT EXISTS (SELECT 1 FROM library_files f WHERE f.track_id = t.id) "
            "ORDER BY t.id LIMIT ?"
        )
        with self.reader() as conn:
            rows = conn.execute(query, (str(artist_id), int(limit))).fetchall()
            out: list[dict[str, Any]] = []
            for row in rows:
                track = self._map_library_track(row)
                track["has_file"] = False
                track["cutoff_met"] = False
                out.append(track)
            return out


    def get_library_track_by_title(
        self,
        album_id: str,
        title: str,
        track_number: Optional[int] = None,
        disc_number: Optional[int] = None,
    ) -> Optional[dict[str, Any]]:
        """Retrieves a library track by album ID and title, with optional track-number and disc tiebreakers.

        Order: exact clean title; clean title ignoring spaces ('Nightvision' finds 'Night Vision'); then, only when
        a track number is supplied, a track holding that number whose title is near-equal. A track number alone never
        matches: untagged or differently named tracks sharing a number are different tracks.

        With ``disc_number`` the title matches prefer a row on the same disc (and number); a row from another disc is
        returned only when no track number is given, and the near-equal fallback only considers same-disc,
        same-number candidates. Without it, discs are ignored.

        A same-title row with a different track number is reused only when it has no file yet (a renumbered catalog
        track); otherwise it is a distinct track and the lookup misses.
        """
        clean = clean_library_name(title)
        has_file = "EXISTS (SELECT 1 FROM library_files f WHERE f.track_id = t.id) AS has_file"
        with self._lock:
            row = self._pick_title_match(
                self.conn.execute(
                    f"SELECT t.*, {has_file} FROM library_tracks t WHERE t.album_id = ? AND t.clean_title = ?",
                    (str(album_id), clean),
                ).fetchall(),
                track_number,
                disc_number,
            )
            if row:
                return self._map_library_track(row)
            squashed = clean.replace(" ", "")
            if squashed:
                row = self._pick_title_match(
                    self.conn.execute(
                        f"SELECT t.*, {has_file} FROM library_tracks t "
                        "WHERE t.album_id = ? AND REPLACE(t.clean_title, ' ', '') = ?",
                        (str(album_id), squashed),
                    ).fetchall(),
                    track_number,
                    disc_number,
                )
                if row:
                    return self._map_library_track(row)
            bare_title = strip_trailing_feat(title or "")
            if bare_title and bare_title != (title or "").strip():
                row = self._pick_title_match(
                    self.conn.execute(
                        f"SELECT t.*, {has_file} FROM library_tracks t WHERE t.album_id = ? AND t.clean_title = ?",
                        (str(album_id), clean_library_name(bare_title)),
                    ).fetchall(),
                    track_number,
                    disc_number,
                )
                if row:
                    return self._map_library_track(row)
            if track_number is not None and clean:
                for cand in self.conn.execute(
                    "SELECT * FROM library_tracks WHERE album_id = ? AND track_number = ?",
                    (str(album_id), int(track_number)),
                ).fetchall():
                    if disc_number is not None and int(cand["disc_number"] or 1) != int(disc_number):
                        continue
                    if _titles_near_equal(str(cand["clean_title"] or ""), clean) and not _has_extra_bracket_suffix(
                        str(cand["title"] or ""), str(title or "")
                    ):
                        return self._map_library_track(cand)
            return None

    def find_owned_title_twin(
        self,
        album_id: str,
        title: str,
        duration_seconds: Optional[float],
        mb_recording_id: Optional[str],
    ) -> Optional[dict[str, Any]]:
        """The single filed track on the album with this clean title and a matching duration, else None.

        Candidates need at least one library file, an empty or equal ``mb_recording_id`` and a known duration within
        ``_TRACK_DURATION_TOLERANCE`` of ``duration_seconds`` (unknown duration never matches). Several candidates
        are ambiguous and yield None.
        """
        clean = clean_library_name(title)
        if not clean or duration_seconds is None:
            return None
        with self.reader() as conn:
            rows = conn.execute(
                "SELECT t.* FROM library_tracks t WHERE t.album_id = ? AND t.clean_title = ? "
                "AND EXISTS (SELECT 1 FROM library_files f WHERE f.track_id = t.id) "
                "AND t.duration_seconds IS NOT NULL",
                (str(album_id), clean),
            ).fetchall()
        wanted = str(mb_recording_id or "")
        found = [
            r
            for r in rows
            if str(r["mb_recording_id"] or "") in ("", wanted)
            and abs(float(r["duration_seconds"]) - float(duration_seconds)) <= _TRACK_DURATION_TOLERANCE
        ]
        return self._map_library_track(found[0]) if len(found) == 1 else None

    def merge_album_track_twins(self, album_id: str) -> int:
        """Merges fileless renumbered twins into the one filed track of the same title; returns rows removed.

        Within a clean-title group a fileless row is a twin of a filed row when both durations are known and within
        ``_TRACK_DURATION_TOLERANCE`` and their non-empty ``mb_recording_id`` values do not conflict. Groups without
        exactly one filed row are skipped.
        """
        removed = 0
        with self._lock:
            try:
                rows = self.conn.execute(
                    "SELECT t.id, t.clean_title, t.duration_seconds, t.mb_recording_id, "
                    "EXISTS (SELECT 1 FROM library_files f WHERE f.track_id = t.id) AS has_file "
                    "FROM library_tracks t WHERE t.album_id = ? AND t.clean_title != '' "
                    "ORDER BY t.created_at, t.rowid",
                    (str(album_id),),
                ).fetchall()
                groups: dict[str, list[Any]] = {}
                for r in rows:
                    groups.setdefault(str(r["clean_title"]), []).append(r)
                cur = self.conn.cursor()
                for clean, members in groups.items():
                    filed = [m for m in members if m["has_file"]]
                    if len(filed) != 1 or len(members) < 2:
                        continue
                    keep = filed[0]
                    if keep["duration_seconds"] is None:
                        continue
                    twins = [
                        m
                        for m in members
                        if not m["has_file"]
                        and m["duration_seconds"] is not None
                        and abs(float(m["duration_seconds"]) - float(keep["duration_seconds"]))
                        <= _TRACK_DURATION_TOLERANCE
                        and (
                            not keep["mb_recording_id"]
                            or not m["mb_recording_id"]
                            or keep["mb_recording_id"] == m["mb_recording_id"]
                        )
                    ]
                    if not twins:
                        continue
                    twin_ids = [str(m["id"]) for m in twins]
                    _merge_track_rows(cur, str(keep["id"]), twin_ids)
                    removed += len(twin_ids)
                    logger.info(
                        "Merged track twins on album %s (%s): kept %s, removed %s",
                        album_id, clean, keep["id"], ", ".join(twin_ids),
                    )
                self.conn.commit()
            except sqlite3.Error as err:
                self.conn.rollback()
                logger.warning("merge_album_track_twins failed for album %s: %s", album_id, err)
                return 0
        return removed

    @staticmethod
    def _pick_title_match(
        rows: list[Any], track_number: Optional[int], disc_number: Optional[int]
    ) -> Optional[Any]:
        """Chooses among same-title rows; with a disc, prefers the same disc and crosses discs only without a number.

        With a track number, a row holding that number wins. Otherwise only a candidate without a file is returned
        (a renumbered catalog row); a row that already has a file is a different track, so the result is None.
        Rows lacking the ``has_file`` key count as having no file.
        """
        if not rows:
            return None
        if disc_number is None:
            pool = list(rows)
        else:
            pool = [r for r in rows if int(r["disc_number"] or 1) == int(disc_number)]
            if not pool:
                pool = list(rows) if track_number is None else []
        if not pool:
            return None
        if track_number is None:
            return pool[0]
        for r in pool:
            if int(r["track_number"] or 1) == int(track_number):
                return r
        for r in pool:
            if not (r["has_file"] if "has_file" in r.keys() else False):
                return r
        return None

    def list_library_tracks(
        self,
        album_id: Optional[str] = None,
        artist_id: Optional[str] = None,
        monitored_only: bool = False,
        query: Optional[str] = None,
        limit: int = 200,
        offset: int = 0,
        has_file: Optional[bool] = None,
    ) -> list[dict[str, Any]]:
        """Lists library tracks filtered by album and/or artist with pagination."""
        sql = "SELECT * FROM library_tracks WHERE 1=1"
        params: list[Any] = []
        if album_id:
            sql += " AND album_id = ?"
            params.append(str(album_id))
        if artist_id:
            sql += " AND artist_id = ?"
            params.append(str(artist_id))
        if monitored_only:
            sql += " AND monitored = 1"
        if has_file is not None:
            if has_file:
                sql += " AND (has_file = 1 OR EXISTS (SELECT 1 FROM library_files f WHERE f.track_id = library_tracks.id))"
            else:
                sql += " AND (has_file = 0 AND NOT EXISTS (SELECT 1 FROM library_files f WHERE f.track_id = library_tracks.id))"
        if query:
            clean_q = clean_library_name(query)
            sql += " AND (clean_title LIKE ? OR title LIKE ?)"
            params.extend([f"%{clean_q}%", f"%{query}%"])
        sql += " ORDER BY disc_number ASC, track_number ASC LIMIT ? OFFSET ?"
        params.extend([int(limit), int(offset)])

        with self.reader() as conn:
            cur = conn.execute(sql, params)
            return [self._map_library_track(row) for row in cur.fetchall()]

    _ALBUMS_MISSING_RELEASE_WHERE = (
        "a.mb_release_group_id IS NOT NULL AND a.mb_release_group_id != '' "
        "AND (a.mb_release_id IS NULL OR a.mb_release_id = '') "
        "AND COALESCE(a.edition_pinned, 0) = 0 "
        "AND EXISTS (SELECT 1 FROM library_tracks t WHERE t.album_id = a.id "
        "AND (t.has_file = 1 OR EXISTS (SELECT 1 FROM library_files f WHERE f.track_id = t.id)))"
    )

    def iter_albums_missing_release(
        self, batch: int = 200
    ) -> Iterator[dict[str, Any]]:
        """Yields albums that have files, a release group ID, and no release ID, keyset-paginated by id."""
        after_id: Optional[str] = None
        while True:
            sql = (
                "SELECT a.id, a.title, a.mb_release_group_id, a.total_tracks, "
                "COALESCE(a.edition_pinned, 0) AS edition_pinned "
                "FROM library_albums a "
                f"WHERE {self._ALBUMS_MISSING_RELEASE_WHERE} "
            )
            params: list[Any] = []
            if after_id is not None:
                sql += "AND a.id > ? "
                params.append(str(after_id))
            sql += "ORDER BY a.id ASC LIMIT ?"
            params.append(int(batch))

            with self._lock:
                rows = self.conn.execute(sql, params).fetchall()

            if not rows:
                return

            for row in rows:
                yield {
                    "id": str(row["id"]),
                    "title": str(row["title"] or ""),
                    "mb_release_group_id": str(row["mb_release_group_id"]),
                    "total_tracks": int(row["total_tracks"]) if row["total_tracks"] is not None else None,
                    "edition_pinned": bool(row["edition_pinned"]),
                }

            after_id = str(rows[-1]["id"])
            if len(rows) < batch:
                return

    def count_albums_missing_release(self) -> int:
        """Counts albums that have files, a release group ID, and no release ID."""
        sql = f"SELECT COUNT(*) FROM library_albums a WHERE {self._ALBUMS_MISSING_RELEASE_WHERE}"
        with self.reader() as conn:
            cur = conn.execute(sql)
            row = cur.fetchone()
            return int(row[0]) if row else 0

    def set_album_mb_release_id(self, album_id: str, release_id: str) -> None:
        """Sets library_albums.mb_release_id for an album."""
        with self._lock:
            self.conn.execute(
                "UPDATE library_albums SET mb_release_id = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (str(release_id).strip(), str(album_id)),
            )
            self.conn.commit()

    def set_album_edition(self, album_id: str, release_id: str, *, pinned: bool) -> None:
        """Sets library_albums.mb_release_id and edition_pinned for an album."""
        with self._lock:
            self.conn.execute(
                "UPDATE library_albums SET mb_release_id = ?, edition_pinned = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (str(release_id).strip(), 1 if pinned else 0, str(album_id)),
            )
            self.conn.commit()

    def set_album_mb_release_group_id(self, album_id: str, release_group_id: str) -> None:
        """Sets library_albums.mb_release_group_id for an album."""
        rg = str(release_group_id).strip()
        with self._lock:
            self.conn.execute(
                "UPDATE library_albums SET mb_release_group_id = ?, "
                "edition_pinned = CASE WHEN COALESCE(mb_release_group_id, '') != ? THEN 0 ELSE edition_pinned END, "
                "updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (rg, rg, str(album_id)),
            )
            self.conn.commit()

    def set_album_compilation_artist(self, album_id: str, compilation_artist: str) -> None:
        """Caches the resolved compilation display artist (or '' when none found) on library_albums."""
        with self._lock:
            self.conn.execute(
                "UPDATE library_albums SET compilation_artist = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (str(compilation_artist).strip(), str(album_id)),
            )
            self.conn.commit()

    def clear_album_compilation_artists(self) -> int:
        """Clears cached compilation_artist values on library_albums and returns the number of rows cleared."""
        with self._lock:
            cur = self.conn.execute(
                "UPDATE library_albums SET compilation_artist = NULL WHERE compilation_artist IS NOT NULL"
            )
            self.conn.commit()
            return int(cur.rowcount)

    def move_album_to_artist(self, album_id: str, artist_id: str) -> None:
        """Re-files an album and all its tracks under another artist in one transaction (files are not touched)."""
        with self._lock:
            try:
                self.conn.execute(
                    "UPDATE library_albums SET artist_id = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (str(artist_id), str(album_id)),
                )
                self.conn.execute(
                    "UPDATE library_tracks SET artist_id = ?, updated_at = CURRENT_TIMESTAMP WHERE album_id = ?",
                    (str(artist_id), str(album_id)),
                )
                self.conn.commit()
            except sqlite3.Error:
                self.conn.rollback()
                raise

    def list_albums_with_files_outside_artist(self, artist_id: str) -> list[dict[str, Any]]:
        """Albums with a release group and at least one filed track that do not sit under the given artist."""
        with self.reader() as conn:
            rows = conn.execute(
                "SELECT a.* FROM library_albums a "
                "WHERE a.artist_id != ? AND a.mb_release_group_id IS NOT NULL AND a.mb_release_group_id != '' "
                "AND EXISTS (SELECT 1 FROM library_tracks t WHERE t.album_id = a.id "
                "AND (t.has_file = 1 OR EXISTS (SELECT 1 FROM library_files f WHERE f.track_id = t.id))) "
                "ORDER BY a.id",
                (str(artist_id),),
            ).fetchall()
        return [dict(r) for r in rows]

    def list_albums_with_files_for_artist(self, artist_id: str) -> list[dict[str, Any]]:
        """Albums with at least one filed track that sit under the given artist."""
        with self.reader() as conn:
            rows = conn.execute(
                "SELECT a.* FROM library_albums a "
                "WHERE a.artist_id = ? "
                "AND EXISTS (SELECT 1 FROM library_tracks t WHERE t.album_id = a.id "
                "AND (t.has_file = 1 OR EXISTS (SELECT 1 FROM library_files f WHERE f.track_id = t.id))) "
                "ORDER BY a.id",
                (str(artist_id),),
            ).fetchall()
        return [dict(r) for r in rows]

    def iter_albums_without_release_group(self, batch: int = 200) -> Iterator[dict[str, Any]]:
        """Yields albums with at least one filed track and no release group ID, keyset-paginated by id."""
        after_id: Optional[str] = None
        while True:
            sql = (
                "SELECT a.id, a.title, a.artist_id FROM library_albums a "
                "WHERE (a.mb_release_group_id IS NULL OR a.mb_release_group_id = '') "
                "AND EXISTS (SELECT 1 FROM library_tracks t WHERE t.album_id = a.id "
                "AND (t.has_file = 1 OR EXISTS (SELECT 1 FROM library_files f WHERE f.track_id = t.id))) "
            )
            params: list[Any] = []
            if after_id is not None:
                sql += "AND a.id > ? "
                params.append(after_id)
            sql += "ORDER BY a.id ASC LIMIT ?"
            params.append(int(batch))
            with self._lock:
                rows = self.conn.execute(sql, params).fetchall()
            if not rows:
                return
            for row in rows:
                yield {"id": str(row["id"]), "title": str(row["title"] or ""), "artist_id": str(row["artist_id"] or "")}
            after_id = str(rows[-1]["id"])
            if len(rows) < batch:
                return

    def count_albums_without_release_group(self) -> int:
        """Counts the albums iter_albums_without_release_group yields."""
        return sum(1 for _ in self.iter_albums_without_release_group(batch=1000))

    def artist_has_release_group(self, artist_id: str, release_group_id: str, exclude_album_id: str) -> bool:
        """True when another album of the artist already holds the release group."""
        return self.album_holding_release_group(artist_id, release_group_id, exclude_album_id) is not None

    def album_holding_release_group(
        self, artist_id: str, release_group_id: str, exclude_album_id: str
    ) -> Optional[str]:
        """ID of the oldest other album of the artist that holds the release group, or None."""
        with self._lock:
            row = self.conn.execute(
                "SELECT id FROM library_albums WHERE artist_id = ? AND mb_release_group_id = ? AND id != ? "
                "ORDER BY created_at ASC, rowid ASC LIMIT 1",
                (str(artist_id), str(release_group_id), str(exclude_album_id)),
            ).fetchone()
        return str(row["id"]) if row is not None else None

    def record_merge_conflict(self, source_album_id: str, holder_album_id: str, kind: str) -> None:
        """Remembers an album merge that was blocked; a repeat refreshes kind and time and keeps ``dismissed``."""
        src_id = str(source_album_id)
        conflict_kind = str(kind)
        with self._lock:
            if conflict_kind == "ambiguous":
                has_dup = self.conn.execute(
                    "SELECT 1 FROM library_merge_conflicts WHERE source_album_id = ? AND kind = 'duplicate_files' LIMIT 1",
                    (src_id,),
                ).fetchone()
                if has_dup is not None:
                    return
            elif conflict_kind == "duplicate_files":
                self.conn.execute(
                    "DELETE FROM library_merge_conflicts WHERE source_album_id = ? AND kind = 'ambiguous'",
                    (src_id,),
                )
            self.conn.execute(
                "INSERT INTO library_merge_conflicts (source_album_id, holder_album_id, kind) VALUES (?, ?, ?) "
                "ON CONFLICT(source_album_id, holder_album_id) DO UPDATE SET kind = excluded.kind, "
                "detected_at = CURRENT_TIMESTAMP",
                (src_id, str(holder_album_id), conflict_kind),
            )
            self.conn.commit()

    _MERGE_CONFLICT_SELECT = (
        "SELECT c.id, c.source_album_id, c.holder_album_id, c.kind, c.dismissed, c.detected_at, "
        "sa.title AS source_title, sar.name AS source_artist, ha.title AS holder_title, har.name AS holder_artist "
        "FROM library_merge_conflicts c "
        "JOIN library_albums sa ON sa.id = c.source_album_id "
        "JOIN library_albums ha ON ha.id = c.holder_album_id "
        "LEFT JOIN library_artists sar ON sar.id = sa.artist_id "
        "LEFT JOIN library_artists har ON har.id = ha.artist_id "
    )

    @staticmethod
    def _map_merge_conflict(row: Any) -> dict[str, Any]:
        return {
            "id": int(row["id"]),
            "source_album_id": str(row["source_album_id"]),
            "holder_album_id": str(row["holder_album_id"]),
            "kind": str(row["kind"]),
            "dismissed": bool(row["dismissed"]),
            "detected_at": str(row["detected_at"] or ""),
            "source_title": str(row["source_title"] or ""),
            "source_artist": str(row["source_artist"] or ""),
            "holder_title": str(row["holder_title"] or ""),
            "holder_artist": str(row["holder_artist"] or ""),
        }

    def list_merge_conflicts(self, include_dismissed: bool = False) -> list[dict[str, Any]]:
        """Recorded blocked merges (both albums still present), newest first."""
        conditions = [
            "NOT (c.kind = 'ambiguous' AND EXISTS ("
            "SELECT 1 FROM library_merge_conflicts d "
            "WHERE d.source_album_id = c.source_album_id AND d.kind = 'duplicate_files'))"
        ]
        if not include_dismissed:
            conditions.append("c.dismissed = 0")
        sql = self._MERGE_CONFLICT_SELECT + "WHERE " + " AND ".join(conditions) + " ORDER BY c.detected_at DESC, c.id DESC"
        with self.reader() as conn:
            return [self._map_merge_conflict(r) for r in conn.execute(sql).fetchall()]

    def get_merge_conflict(self, conflict_id: int) -> Optional[dict[str, Any]]:
        with self.reader() as conn:
            row = conn.execute(self._MERGE_CONFLICT_SELECT + "WHERE c.id = ?", (int(conflict_id),)).fetchone()
        return self._map_merge_conflict(row) if row is not None else None

    def delete_merge_conflict(self, conflict_id: int) -> None:
        with self._lock:
            self.conn.execute("DELETE FROM library_merge_conflicts WHERE id = ?", (int(conflict_id),))
            self.conn.commit()

    def dismiss_merge_conflict(self, conflict_id: int) -> None:
        with self._lock:
            self.conn.execute("UPDATE library_merge_conflicts SET dismissed = 1 WHERE id = ?", (int(conflict_id),))
            self.conn.commit()

    def clear_merge_conflicts_for_album(self, album_id: str) -> None:
        """Drops every recorded conflict where the album is the source (it merged away or was resolved)."""
        with self._lock:
            self.conn.execute("DELETE FROM library_merge_conflicts WHERE source_album_id = ?", (str(album_id),))
            self.conn.commit()

    def save_match_suggestion(self, album_id: str, candidate: dict[str, Any], files_found: int, file_count: int) -> None:
        """Stores (or replaces) the best unsure match for an unlinked album."""
        with self._lock:
            self.conn.execute(
                "INSERT INTO library_match_suggestions (album_id, candidate_json, confidence, files_found, file_count) "
                "VALUES (?, ?, ?, ?, ?) ON CONFLICT(album_id) DO UPDATE SET candidate_json = excluded.candidate_json, "
                "confidence = excluded.confidence, files_found = excluded.files_found, "
                "file_count = excluded.file_count, computed_at = CURRENT_TIMESTAMP",
                (
                    str(album_id),
                    json.dumps(candidate),
                    int(candidate.get("confidence") or 0),
                    int(files_found),
                    int(file_count),
                ),
            )
            self.conn.commit()

    def delete_match_suggestion(self, album_id: str) -> None:
        with self._lock:
            self.conn.execute("DELETE FROM library_match_suggestions WHERE album_id = ?", (str(album_id),))
            self.conn.commit()

    _MATCH_SUGGESTION_SELECT = (
        "SELECT s.album_id, s.candidate_json, s.confidence, s.files_found, s.file_count, s.computed_at, "
        "a.title AS album_title, ar.name AS artist_name, "
        "(SELECT COUNT(*) FROM library_tracks t WHERE t.album_id = a.id) AS track_count "
        "FROM library_match_suggestions s JOIN library_albums a ON a.id = s.album_id "
        "LEFT JOIN library_artists ar ON ar.id = a.artist_id "
    )

    @staticmethod
    def _map_match_suggestion(row: Any) -> dict[str, Any]:
        return {
            "album_id": str(row["album_id"]),
            "album_title": str(row["album_title"] or ""),
            "artist_name": str(row["artist_name"] or ""),
            "track_count": int(row["track_count"] or 0),
            "confidence": int(row["confidence"]),
            "files_found": int(row["files_found"]),
            "file_count": int(row["file_count"]),
            "candidate": json.loads(row["candidate_json"]),
            "computed_at": str(row["computed_at"] or ""),
        }

    def list_match_suggestions(
        self, page: int = 1, page_size: int = 50, min_confidence: int = 0
    ) -> tuple[list[dict[str, Any]], int]:
        """Stored suggestions, highest confidence first, with album title, artist and track count."""
        offset = (max(1, int(page)) - 1) * int(page_size)
        threshold = int(min_confidence)
        with self.reader() as conn:
            total = int(
                conn.execute(
                    "SELECT COUNT(*) FROM library_match_suggestions s WHERE s.confidence >= ?",
                    (threshold,),
                ).fetchone()[0]
            )
            rows = conn.execute(
                self._MATCH_SUGGESTION_SELECT
                + "WHERE s.confidence >= ? ORDER BY s.confidence DESC, a.title ASC, s.album_id ASC LIMIT ? OFFSET ?",
                (threshold, int(page_size), offset),
            ).fetchall()
        return [self._map_match_suggestion(r) for r in rows], total

    def get_match_suggestion(self, album_id: str) -> Optional[dict[str, Any]]:
        with self.reader() as conn:
            row = conn.execute(self._MATCH_SUGGESTION_SELECT + "WHERE s.album_id = ?", (str(album_id),)).fetchone()
        return self._map_match_suggestion(row) if row is not None else None

    def list_artist_albums_with_release_group(self, artist_id: str) -> list[dict[str, Any]]:
        """Albums of the artist that hold a release group, oldest first, as ``{id, title, album_type, secondary_types}`` dicts."""
        with self._lock:
            rows = self.conn.execute(
                "SELECT id, title, album_type, secondary_types FROM library_albums WHERE artist_id = ? "
                "AND mb_release_group_id IS NOT NULL AND mb_release_group_id != '' "
                "ORDER BY created_at ASC, rowid ASC",
                (str(artist_id),),
            ).fetchall()
        return [
            {
                "id": str(r["id"]),
                "title": str(r["title"] or ""),
                "album_type": str(r["album_type"] or ""),
                "secondary_types": list(json.loads(r["secondary_types"])) if r["secondary_types"] else [],
            }
            for r in rows
        ]

    def list_albums_without_mb_release(
        self, *, page: int, page_size: int, kind: str | None = None
    ) -> tuple[list[dict[str, Any]], int]:
        """Lists albums with at least one file and missing MusicBrainz release ID, paginated."""
        page_num = max(1, int(page))
        size = max(1, min(int(page_size), 200))
        offset = (page_num - 1) * size

        where_clauses = [
            "(a.mb_release_id IS NULL OR a.mb_release_id = '')",
            "EXISTS (SELECT 1 FROM library_tracks t WHERE t.album_id = a.id AND (t.has_file = 1 OR EXISTS (SELECT 1 FROM library_files f WHERE f.track_id = t.id)))",
        ]
        params: list[Any] = []

        if kind == "no_release_group":
            where_clauses.append("(a.mb_release_group_id IS NULL OR a.mb_release_group_id = '')")
        elif kind == "no_release":
            where_clauses.append("(a.mb_release_group_id IS NOT NULL AND a.mb_release_group_id != '')")

        where_sql = " AND ".join(where_clauses)
        count_sql = f"SELECT COUNT(*) FROM library_albums a WHERE {where_sql}"
        select_sql = f"""
            SELECT
                a.id,
                a.title,
                ar.name AS artist_name,
                a.artist_id,
                a.year,
                a.release_date,
                COALESCE(a.total_tracks, (SELECT COUNT(*) FROM library_tracks t WHERE t.album_id = a.id)) AS track_count,
                (SELECT COUNT(DISTINCT t.id) FROM library_tracks t WHERE t.album_id = a.id AND (t.has_file = 1 OR EXISTS (SELECT 1 FROM library_files f WHERE f.track_id = t.id))) AS file_count,
                a.mb_release_group_id,
                a.foreign_album_id
            FROM library_albums a
            LEFT JOIN library_artists ar ON ar.id = a.artist_id
            WHERE {where_sql}
            ORDER BY COALESCE(NULLIF(ar.sort_name, ''), ar.name, '') COLLATE NOCASE ASC,
                     COALESCE(NULLIF(a.sort_title, ''), a.title, '') COLLATE NOCASE ASC,
                     a.id ASC
            LIMIT ? OFFSET ?
        """

        with self.reader() as conn:
            cur = conn.execute(count_sql, params)
            total = int(cur.fetchone()[0] or 0)

            cur = conn.execute(select_sql, params + [size, offset])
            rows = cur.fetchall()

        items = [
            {
                "id": str(r["id"]),
                "title": str(r["title"] or ""),
                "artist_name": str(r["artist_name"]) if r["artist_name"] is not None else None,
                "artist_id": str(r["artist_id"]) if r["artist_id"] is not None else None,
                "year": int(r["year"]) if r["year"] is not None else None,
                "release_date": str(r["release_date"]) if r["release_date"] is not None else None,
                "track_count": int(r["track_count"] or 0),
                "file_count": int(r["file_count"] or 0),
                "mb_release_group_id": str(r["mb_release_group_id"]) if r["mb_release_group_id"] is not None else None,
                "foreign_album_id": str(r["foreign_album_id"]) if r["foreign_album_id"] is not None else None,
            }
            for r in rows
        ]
        return items, total

    def set_track_mb_recording_id(self, track_id: str, recording_id: str) -> None:
        """Fills library_tracks.mb_recording_id for a track, only when currently empty."""
        with self._lock:
            self.conn.execute(
                "UPDATE library_tracks SET mb_recording_id = ?, updated_at = CURRENT_TIMESTAMP "
                "WHERE id = ? AND (mb_recording_id IS NULL OR mb_recording_id = '')",
                (str(recording_id).strip(), str(track_id)),
            )
            self.conn.commit()

    def set_track_position(
        self,
        track_id: str,
        *,
        title: str,
        disc_number: int,
        track_number: int,
        mb_recording_id: Optional[str] = None,
    ) -> None:
        """Updates a track's title, disc/track position, and optional MusicBrainz recording id."""
        title_str = str(title or "")
        clean_title = clean_library_name(title_str)
        sort_title = library_sort_key(title_str)
        search_text = fold_search_text(title_str)
        search_clean = fold_search_text(clean_title)
        rec_id = str(mb_recording_id).strip() if mb_recording_id else None
        with self._lock:
            self.conn.execute(
                """
                UPDATE library_tracks
                SET title = ?,
                    clean_title = ?,
                    sort_title = ?,
                    search_text = ?,
                    search_clean = ?,
                    disc_number = ?,
                    track_number = ?,
                    mb_recording_id = COALESCE(?, mb_recording_id),
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (
                    title_str,
                    clean_title,
                    sort_title,
                    search_text,
                    search_clean,
                    int(disc_number),
                    int(track_number),
                    rec_id,
                    str(track_id),
                ),
            )
            self.conn.commit()

    def iter_library_files_for_rename(
        self, batch_size: int = 1000
    ) -> Iterator[tuple[dict[str, Any], dict[str, Any]]]:
        """Yields ``(track, file)`` for every file that has a track, in artist/album/disc/track/file order.

        Keyset-paginated (no OFFSET) and driven from ``library_files`` so tracks without a file are never touched.
        ``track`` carries id, artist_id, album_id, title, track_number and disc_number.
        """
        cols = ("id", "artist_id", "album_id", "title", "track_number", "disc_number", "mb_recording_id")
        select = "SELECT f.*, " + ", ".join(f"t.{c} AS t_{c}" for c in cols)
        order = "t.artist_id, t.album_id, t.disc_number, t.track_number, f.id"
        after: Optional[tuple[Any, ...]] = None
        while True:
            where = ""
            params: list[Any] = []
            if after is not None:
                where = " WHERE (t.artist_id, t.album_id, t.disc_number, t.track_number, f.id) > (?, ?, ?, ?, ?)"
                params.extend(after)
            params.append(int(batch_size))
            with self._lock:
                rows = self.conn.execute(
                    f"{select} FROM library_files f JOIN library_tracks t ON f.track_id = t.id"
                    f"{where} ORDER BY {order} LIMIT ?",
                    params,
                ).fetchall()
            if not rows:
                return
            for row in rows:
                d = dict(row)
                track = {c: d.pop(f"t_{c}") for c in cols}
                yield track, self._map_library_file(d)  # type: ignore[arg-type]
            last = rows[-1]
            after = (last["t_artist_id"], last["t_album_id"], last["t_disc_number"], last["t_track_number"], last["id"])
            if len(rows) < batch_size:
                return

    def iter_library_files_for_cutoff(
        self, batch_size: int = 500
    ) -> Iterator[list[dict[str, Any]]]:
        """Yield batches of library files joined with track and artist quality profile info."""
        sql_base = (
            "SELECT f.id, f.cutoff_met, f.quality_name, f.codec, f.bitrate, f.size_bytes, "
            "t.artist_id, a.name AS artist_name, a.quality_profile_id "
            "FROM library_files f "
            "JOIN library_tracks t ON f.track_id = t.id "
            "JOIN library_artists a ON t.artist_id = a.id"
        )
        after: Optional[str] = None
        limit = int(batch_size)
        while True:
            where = " WHERE f.id > ?" if after is not None else ""
            params: list[Any] = [after, limit] if after is not None else [limit]
            with self.reader() as conn:
                rows = conn.execute(
                    f"{sql_base}{where} ORDER BY f.id LIMIT ?",
                    params,
                ).fetchall()
            if not rows:
                return
            yield [dict(row) for row in rows]
            after = str(rows[-1]["id"])
            if len(rows) < limit:
                return

    def set_library_file_cutoff(
        self,
        updates: list[tuple[str, bool] | tuple[str, bool, str | None]],
    ) -> int:
        """Persist updated ``cutoff_met`` (and optional ``quality_name``) for library files."""
        if not updates:
            return 0
        params = [
            (1 if item[1] else 0, item[2] if len(item) > 2 else None, str(item[0]))
            for item in updates
        ]
        with self._lock:
            try:
                with self.conn:
                    cur = self.conn.executemany(
                        "UPDATE library_files SET cutoff_met = ?, quality_name = COALESCE(?, quality_name), updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                        params,
                    )
                    return cur.rowcount if cur.rowcount is not None and cur.rowcount >= 0 else len(params)
            except sqlite3.Error as exc:
                logger.error("Failed to update library_files cutoff_met (%d row(s)): %s", len(params), exc)
                raise

    def count_library_files_with_track(self) -> int:
        """Counts library files associated with a track."""
        sql = "SELECT COUNT(*) FROM library_files f JOIN library_tracks t ON f.track_id = t.id"
        with self.reader() as conn:
            cur = conn.execute(sql)
            row = cur.fetchone()
            return int(row[0]) if row else 0

    def delete_library_track(self, track_id: str) -> bool:
        """Deletes a library track and cascades to child files (history is kept)."""
        tid = str(track_id)
        with self._lock:
            self._emit_removed("track", tid)
            self.conn.execute(
                "UPDATE active_downloads SET track_id = NULL WHERE track_id = ?",
                (tid,),
            )
            self.conn.execute(
                "UPDATE music_requests SET catalog_track_id = NULL, catalog_album_id = NULL, "
                "catalog_seeded_at = NULL, catalog_seed_status = NULL WHERE catalog_track_id = ?",
                (tid,),
            )
            self.conn.execute(
                "DELETE FROM pending_releases WHERE track_id = ?",
                (tid,),
            )
            self.conn.execute(
                "UPDATE media_issues SET track_id = NULL WHERE track_id = ?",
                (tid,),
            )
            forget_server_items_for_tracks_cur(self.conn.cursor(), [tid])
            cur = self.conn.execute(
                "DELETE FROM library_tracks WHERE id = ?",
                (tid,),
            )
            self.conn.commit()
            return cur.rowcount > 0

    def reset_requests_with_missing_catalog_track(self) -> int:
        """Clears stale catalog links on requests whose target track no longer exists."""
        with self._lock:
            cur = self.conn.execute(
                "UPDATE music_requests SET catalog_track_id = NULL, catalog_album_id = NULL, "
                "catalog_seeded_at = NULL, catalog_seed_status = NULL "
                "WHERE catalog_track_id IS NOT NULL "
                "AND catalog_track_id NOT IN (SELECT id FROM library_tracks)"
            )
            self.conn.commit()
            return int(cur.rowcount)

    def set_track_monitored(self, track_id: str, monitored: bool, *, by_hand: bool = False) -> bool:
        """Sets monitoring status for a single library track."""
        val = 1 if monitored else 0
        with self._lock:
            before = self.conn.execute("SELECT monitored FROM library_tracks WHERE id = ?", (str(track_id),)).fetchone()
            cur = self.conn.execute(
                "UPDATE library_tracks SET monitored = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (val, str(track_id)),
            )
            if cur.rowcount > 0:
                self._cancel_pending_profile_recompute_for_tracks([str(track_id)])
                if not monitored and by_hand:
                    self._close_requests_for_unmonitored_tracks([str(track_id)])
            self.conn.commit()
            if cur.rowcount > 0 and before is not None and int(before["monitored"]) != val:
                self._safe_item_event("monitored" if val else "unmonitored", track_id=str(track_id))
            return cur.rowcount > 0

    def bulk_set_tracks_monitored(
        self, track_ids: list[str], monitored: bool, *, by_hand: bool = False
    ) -> int:
        """Sets ``monitored`` on many tracks in one transaction; returns tracks updated."""
        val = 1 if monitored else 0
        unique = list(dict.fromkeys(str(i) for i in track_ids))
        updated = 0
        changed: list[str] = []
        with self._lock:
            try:
                for i in range(0, len(unique), self._BULK_CHUNK):
                    chunk = unique[i : i + self._BULK_CHUNK]
                    marks = ", ".join("?" for _ in chunk)
                    changed += [
                        r[0] for r in self.conn.execute(
                            f"SELECT id FROM library_tracks WHERE monitored <> ? AND id IN ({marks})", [val, *chunk]
                        ).fetchall()
                    ]
                    cur = self.conn.execute(
                        f"UPDATE library_tracks SET monitored = ?, updated_at = CURRENT_TIMESTAMP WHERE id IN ({marks})",
                        [val, *chunk],
                    )
                    updated += max(int(cur.rowcount), 0)
                    self._cancel_pending_profile_recompute_for_tracks(chunk)
                    if not monitored and by_hand:
                        self._close_requests_for_unmonitored_tracks(chunk)
                self.conn.commit()
            except sqlite3.Error:
                self.conn.rollback()
                logger.exception("bulk_set_tracks_monitored failed; transaction rolled back")
                raise
            self._safe_item_events_bulk(
                [{"event": "monitored" if val else "unmonitored", "track_id": track_id} for track_id in changed]
            )
        return updated

    def _file_link_is_new(self, file_id: str, track_id: str, file_path: str = "") -> bool:
        """True when this file path is being linked to a track for the first time (caller holds the lock).

        Only a path that has never been linked to ANY track counts. A rescan (same track) and a re-link of a known
        path or id to a different track (dedupe merge, re-resolve) are not new, so they never re-monitor anything
        or override a track the user unmonitored.
        """
        if not track_id:
            return False
        row = self.conn.execute(
            "SELECT 1 FROM library_files WHERE (id = ? OR (? <> '' AND file_path = ?)) "
            "AND COALESCE(track_id, '') <> '' LIMIT 1",
            (file_id, file_path, file_path),
        ).fetchone()
        return row is None

    def _monitor_track_for_new_file(self, track_id: str) -> None:
        """A newly linked file monitors its track and album when the artist's option is ``existing`` or ``existing_and_future``.

        Caller holds the lock and commits. Other options and unmonitored artists are left alone.
        """
        owner = (
            "EXISTS (SELECT 1 FROM library_artists ar WHERE ar.id = {col} "
            "AND ar.monitor_option IN ('existing', 'existing_and_future') AND ar.monitored = 1)"
        )
        self.conn.execute(
            "UPDATE library_albums SET monitored = 1, updated_at = CURRENT_TIMESTAMP "
            "WHERE monitored = 0 AND id = (SELECT album_id FROM library_tracks WHERE id = ?) AND "
            + owner.format(col="library_albums.artist_id"),
            (track_id,),
        )
        self.conn.execute(
            "UPDATE library_tracks SET monitored = 1, updated_at = CURRENT_TIMESTAMP "
            "WHERE monitored = 0 AND id = ? AND " + owner.format(col="library_tracks.artist_id"),
            (track_id,),
        )

    def upsert_library_file(
        self, file_data: Union[LibraryFile, dict[str, Any]]
    ) -> dict[str, Any]:
        """Creates or updates a native library file."""
        d = file_data.to_dict() if hasattr(file_data, "to_dict") else dict(file_data)
        file_path = str(d.get("file_path") or "")

        with self._lock:
            if not d.get("id"):
                cur = self.conn.execute(
                    "SELECT id FROM library_files WHERE file_path = ?", (file_path,)
                )
                row = cur.fetchone()
                file_id = str(row[0]) if row else str(uuid.uuid4())
            else:
                file_id = str(d["id"])

            track_id = str(d.get("track_id") or "")
            newly_linked = self._file_link_is_new(file_id, track_id, file_path)
            self._forget_changed_file_link(file_id, track_id, file_path)
            relative_path = str(d.get("relative_path") or "")
            codec = str(d.get("codec") or "")
            bitrate = int(d["bitrate"]) if d.get("bitrate") is not None else None
            sample_rate = int(d["sample_rate"]) if d.get("sample_rate") is not None else None
            bits_per_sample = int(d["bits_per_sample"]) if d.get("bits_per_sample") is not None else None
            quality_name = str(d.get("quality_name") or "Unknown")
            size_bytes = int(d.get("size_bytes", 0))
            cutoff_met = 1 if d.get("cutoff_met", True) else 0
            date_added = d.get("date_added")
            source, source_store = self._file_source_values(d)

            self.conn.execute(
                """
                INSERT INTO library_files (
                    id, track_id, file_path, relative_path, codec, bitrate,
                    sample_rate, bits_per_sample, quality_name, size_bytes,
                    cutoff_met, date_added, updated_at, source, source_store
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, COALESCE(?, CURRENT_TIMESTAMP), CURRENT_TIMESTAMP, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    track_id = excluded.track_id,
                    file_path = excluded.file_path,
                    relative_path = excluded.relative_path,
                    codec = excluded.codec,
                    bitrate = excluded.bitrate,
                    sample_rate = excluded.sample_rate,
                    bits_per_sample = excluded.bits_per_sample,
                    quality_name = excluded.quality_name,
                    size_bytes = excluded.size_bytes,
                    cutoff_met = excluded.cutoff_met,
                    source_store = CASE WHEN excluded.source IS NOT NULL THEN excluded.source_store ELSE library_files.source_store END,
                    source = COALESCE(excluded.source, library_files.source),
                    updated_at = CURRENT_TIMESTAMP
                """,
                (
                    file_id,
                    track_id,
                    file_path,
                    relative_path,
                    codec,
                    bitrate,
                    sample_rate,
                    bits_per_sample,
                    quality_name,
                    size_bytes,
                    cutoff_met,
                    date_added,
                    source,
                    source_store,
                ),
            )
            if newly_linked:
                self._monitor_track_for_new_file(track_id)
            self.conn.commit()

        fl = self.get_library_file(file_id)
        if fl is None:
            raise RuntimeError(f"Failed to upsert library file {file_id}")
        return fl

    @staticmethod
    def _file_source_values(d: dict[str, Any]) -> tuple[Optional[str], Optional[str]]:
        """Explicit source on the record wins; otherwise it comes from the ambient grab provenance."""
        if d.get("source"):
            return str(d["source"]), (str(d["source_store"]) if d.get("source_store") else None)
        return source_from_provenance(current_provenance())

    def upsert_library_files_batch(
        self, files: list[Union[LibraryFile, dict[str, Any]]]
    ) -> list[dict[str, Any]]:
        """Batched upsert for library files within a single transaction commit."""
        if not files:
            return []
        with self._lock:
            for file_data in files:
                d = file_data.to_dict() if hasattr(file_data, "to_dict") else dict(file_data)
                file_path = str(d.get("file_path") or "")

                if not d.get("id"):
                    cur = self.conn.execute(
                        "SELECT id FROM library_files WHERE file_path = ?", (file_path,)
                    )
                    row = cur.fetchone()
                    file_id = str(row[0]) if row else str(uuid.uuid4())
                else:
                    file_id = str(d["id"])

                track_id = str(d.get("track_id") or "")
                newly_linked = self._file_link_is_new(file_id, track_id, file_path)
                self._forget_changed_file_link(file_id, track_id, file_path)
                relative_path = str(d.get("relative_path") or "")
                codec = str(d.get("codec") or "")
                bitrate = int(d["bitrate"]) if d.get("bitrate") is not None else None
                sample_rate = int(d["sample_rate"]) if d.get("sample_rate") is not None else None
                bits_per_sample = int(d["bits_per_sample"]) if d.get("bits_per_sample") is not None else None
                quality_name = str(d.get("quality_name") or "Unknown")
                size_bytes = int(d.get("size_bytes", 0))
                cutoff_met = 1 if d.get("cutoff_met", True) else 0
                date_added = d.get("date_added")
                source, source_store = self._file_source_values(d)

                self.conn.execute(
                    """
                    INSERT INTO library_files (
                        id, track_id, file_path, relative_path, codec, bitrate,
                        sample_rate, bits_per_sample, quality_name, size_bytes,
                        cutoff_met, date_added, updated_at, source, source_store
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, COALESCE(?, CURRENT_TIMESTAMP), CURRENT_TIMESTAMP, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        track_id = excluded.track_id,
                        file_path = excluded.file_path,
                        relative_path = excluded.relative_path,
                        codec = excluded.codec,
                        bitrate = excluded.bitrate,
                        sample_rate = excluded.sample_rate,
                        bits_per_sample = excluded.bits_per_sample,
                        quality_name = excluded.quality_name,
                        size_bytes = excluded.size_bytes,
                        cutoff_met = excluded.cutoff_met,
                        source_store = CASE WHEN excluded.source IS NOT NULL THEN excluded.source_store ELSE library_files.source_store END,
                        source = COALESCE(excluded.source, library_files.source),
                        updated_at = CURRENT_TIMESTAMP
                    """,
                    (
                        file_id,
                        track_id,
                        file_path,
                        relative_path,
                        codec,
                        bitrate,
                        sample_rate,
                        bits_per_sample,
                        quality_name,
                        size_bytes,
                        cutoff_met,
                        date_added,
                        source,
                        source_store,
                    ),
                )
                if newly_linked:
                    self._monitor_track_for_new_file(track_id)
            self.conn.commit()
            return [f.to_dict() if hasattr(f, "to_dict") else dict(f) for f in files]

    def get_library_file(self, file_id: str) -> Optional[dict[str, Any]]:
        """Retrieves a library file by ID."""
        with self.reader() as conn:
            cur = conn.execute(
                "SELECT * FROM library_files WHERE id = ?",
                (str(file_id),),
            )
            row = cur.fetchone()
            return self._map_library_file(row) if row else None

    def get_library_file_by_path(self, file_path: str) -> Optional[dict[str, Any]]:
        """Retrieves a library file by full file path."""
        with self.reader() as conn:
            cur = conn.execute(
                "SELECT * FROM library_files WHERE file_path = ? LIMIT 1",
                (str(file_path),),
            )
            row = cur.fetchone()
            return self._map_library_file(row) if row else None

    def repoint_library_files_under(self, old_prefix: str, new_prefix: str, root_dir: str) -> int:
        """Swaps old_prefix for new_prefix on all library_files matching old_prefix exactly or starting with old_prefix + '/'."""
        old_clean = str(old_prefix).rstrip("/")
        new_clean = str(new_prefix).rstrip("/")
        prefix = old_clean + "/"
        prefix_len = len(prefix)
        root_path = Path(root_dir)

        with self._lock:
            cur = self.conn.execute(
                "SELECT id, file_path FROM library_files WHERE file_path = ? OR substr(file_path, 1, ?) = ?",
                (old_clean, prefix_len, prefix),
            )
            rows = cur.fetchall()
            if not rows:
                return 0

            updates: list[tuple[str, str, str]] = []
            for row in rows:
                fid = row[0]
                old_path = row[1]
                if old_path == old_clean:
                    new_path = new_clean
                else:
                    new_path = new_clean + "/" + old_path[prefix_len:]

                try:
                    rel_path = str(Path(new_path).relative_to(root_path))
                except ValueError:
                    try:
                        rel_path = str(Path(new_path).resolve().relative_to(root_path.resolve()))
                    except ValueError:
                        rel_path = Path(new_path).name

                updates.append((new_path, rel_path, fid))

            file_ids = [u[2] for u in updates]
            for start in range(0, len(file_ids), 500):
                chunk = file_ids[start : start + 500]
                marks = ",".join("?" * len(chunk))
                owners = self.conn.execute(
                    f"SELECT track_id FROM library_files WHERE id IN ({marks})", chunk
                ).fetchall()
                forget_server_items_for_tracks_cur(self.conn.cursor(), [r[0] for r in owners])
            self.conn.executemany(
                "UPDATE library_files SET file_path = ?, relative_path = ? WHERE id = ?",
                updates,
            )
            self.conn.executemany(
                "UPDATE file_fingerprints SET file_path = ? WHERE file_id = ?",
                [(new_path, fid) for new_path, _rel, fid in updates],
            )
            self.conn.commit()
            return len(updates)

    def get_library_file_for_track(self, track_id: str) -> Optional[dict[str, Any]]:
        """Retrieves the file associated with a specific track ID."""
        with self.reader() as conn:
            cur = conn.execute(
                "SELECT * FROM library_files WHERE track_id = ? LIMIT 1",
                (str(track_id),),
            )
            row = cur.fetchone()
            return self._map_library_file(row) if row else None

    def list_library_files_for_track(self, track_id: str) -> list[dict[str, Any]]:
        """Every file row attached to a track (a track normally has one; replacements briefly have two)."""
        with self.reader() as conn:
            rows = conn.execute(
                "SELECT * FROM library_files WHERE track_id = ?", (str(track_id),)
            ).fetchall()
            return [self._map_library_file(r) for r in rows]

    def list_library_artist_track_index(self, artist_id: str) -> list[dict[str, Any]]:
        """One artist's tracks for import matching: id, clean_title, album clean title, duration, file presence."""
        with self.reader() as conn:
            rows = conn.execute(
                """
                SELECT t.id, t.clean_title, t.track_number, t.duration_seconds,
                       COALESCE(a.clean_title, '') AS album_clean_title,
                       EXISTS (SELECT 1 FROM library_files f WHERE f.track_id = t.id) AS has_file
                FROM library_tracks t
                LEFT JOIN library_albums a ON a.id = t.album_id
                WHERE t.artist_id = ?
                """,
                (str(artist_id),),
            ).fetchall()
            return [dict(r) for r in rows]

    def list_library_file_paths(self, limit: int = 500000) -> list[tuple[str, str]]:
        """(absolute path, track id) of library files (bounded), for import path matching and mapping suggestions."""
        with self.reader() as conn:
            rows = conn.execute(
                "SELECT file_path, track_id FROM library_files LIMIT ?", (int(limit),)
            ).fetchall()
            return [(str(r["file_path"]), str(r["track_id"])) for r in rows]

    def list_artist_file_paths(self, artist_id: str, limit: int = 5000) -> list[str]:
        """File paths for an artist's tracks, bounded."""
        with self.reader() as conn:
            rows = conn.execute(
                """
                SELECT f.file_path
                FROM library_files f
                JOIN library_tracks t ON t.id = f.track_id
                WHERE t.artist_id = ?
                LIMIT ?
                """,
                (str(artist_id), int(limit)),
            ).fetchall()
            return [str(r["file_path"]) for r in rows if r["file_path"]]

    def delete_library_file(self, file_id: str) -> bool:
        """Deletes a library file record."""
        with self._lock:
            owner = self.conn.execute("SELECT track_id FROM library_files WHERE id = ?", (str(file_id),)).fetchone()
            if owner is not None:
                forget_server_items_for_tracks_cur(self.conn.cursor(), [owner[0]])
            cur = self.conn.execute(
                "DELETE FROM library_files WHERE id = ?",
                (str(file_id),),
            )
            self.conn.commit()
            return cur.rowcount > 0

    def relink_library_file(self, file_id: str, track_id: str) -> bool:
        """Points a library file row at another track. True when the row existed and was updated."""
        with self._lock:
            owner = self.conn.execute("SELECT track_id FROM library_files WHERE id = ?", (str(file_id),)).fetchone()
            forget_server_items_for_tracks_cur(self.conn.cursor(), [owner[0] if owner else None, track_id])
            cur = self.conn.execute(
                "UPDATE library_files SET track_id = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (str(track_id), str(file_id)),
            )
            self.conn.commit()
            return cur.rowcount == 1

    def list_library_files(
        self, limit: int = 500, offset: int = 0
    ) -> list[dict[str, Any]]:
        """Lists library files ordered by date added with pagination."""
        with self.reader() as conn:
            cur = conn.execute(
                "SELECT * FROM library_files ORDER BY date_added DESC LIMIT ? OFFSET ?",
                (int(limit), int(offset)),
            )
            return [self._map_library_file(row) for row in cur.fetchall()]

    def iter_library_file_rows(
        self, batch_size: int = 5000, *, full: bool = False
    ) -> Iterator[dict[str, Any]]:
        """Yields every ``library_files`` row using keyset pagination on ``id``.

        Uses one ``self.reader()`` per batch. When ``full`` is False (default),
        yields ``id, track_id, file_path, quality_name, codec``. When ``full`` is
        True, yields all columns mapped via ``_map_library_file``.
        """
        step = max(1, int(batch_size))
        cols = "*" if full else "id, track_id, file_path, quality_name, codec"
        last_id: Any = None
        while True:
            with self.reader() as conn:
                if last_id is None:
                    rows = conn.execute(
                        f"SELECT {cols} FROM library_files ORDER BY id LIMIT ?",
                        (step,),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        f"SELECT {cols} FROM library_files WHERE id > ? ORDER BY id LIMIT ?",
                        (last_id, step),
                    ).fetchall()
                batch = [
                    self._map_library_file(row) if full else dict(row)
                    for row in rows
                ]
            if not batch:
                break
            last_id = batch[-1]["id"]
            yield from batch
            if len(batch) < step:
                break

    def list_library_file_ids(self) -> list[str]:
        """Lists all library file ids ordered by date added."""
        with self.reader() as conn:
            rows = conn.execute(
                "SELECT id FROM library_files ORDER BY date_added DESC"
            ).fetchall()
            return [str(r["id"]) for r in rows]

    def get_library_stats(self) -> dict[str, Any]:
        """Calculates aggregate statistics for the native library catalog."""
        from trackseerr.library_paging import ARTIST_HAS_CONTENT_CLAUSE

        with self.reader() as conn:
            cur = conn.cursor()
            cur.execute(f"SELECT COUNT(*) FROM library_artists a WHERE {ARTIST_HAS_CONTENT_CLAUSE}")
            artist_count = int(cur.fetchone()[0] or 0)

            cur.execute("SELECT COUNT(*) FROM library_albums")
            album_count = int(cur.fetchone()[0] or 0)

            cur.execute("SELECT COUNT(*) FROM library_tracks")
            total_track_count = int(cur.fetchone()[0] or 0)

            # Lidarr semantics: track_count covers tracks on monitored albums or that already have a file.
            # has_file is trigger-maintained on library_tracks; inclusion-exclusion via three scalar subqueries
            # avoids a full table scan and correlated EXISTS subquery.
            cur.execute(
                "SELECT "
                "(SELECT COUNT(*) FROM library_tracks t JOIN library_albums al ON al.id = t.album_id WHERE al.monitored = 1), "
                "(SELECT COUNT(*) FROM library_tracks WHERE has_file = 1), "
                "(SELECT COUNT(*) FROM library_tracks t JOIN library_albums al ON al.id = t.album_id WHERE al.monitored = 1 AND t.has_file = 1)"
            )
            stats_row = cur.fetchone()
            monitored_album_tracks = int(stats_row[0] or 0) if stats_row else 0
            has_file_total = int(stats_row[1] or 0) if stats_row else 0
            has_file_on_monitored_albums = int(stats_row[2] or 0) if stats_row else 0
            track_count = monitored_album_tracks + has_file_total - has_file_on_monitored_albums

            cur.execute("SELECT COUNT(*), COALESCE(SUM(size_bytes), 0) FROM library_files")
            row = cur.fetchone()
            file_count = int(row[0] or 0) if row else 0
            total_size_bytes = int(row[1] or 0) if row else 0

            cur.execute(f"SELECT COUNT(*) FROM library_artists a WHERE a.monitored = 1 AND {ARTIST_HAS_CONTENT_CLAUSE}")
            monitored_artist_count = int(cur.fetchone()[0] or 0)

            cur.execute("SELECT COUNT(*) FROM library_tracks WHERE monitored = 1")
            monitored_track_count = int(cur.fetchone()[0] or 0)

            cur.execute("SELECT COUNT(DISTINCT track_id) FROM library_files WHERE cutoff_met = 0")
            cutoff_unmet_track_count = int(cur.fetchone()[0] or 0)

            cur.execute("SELECT COUNT(DISTINCT track_id) FROM library_files")
            track_file_count = int(cur.fetchone()[0] or 0)

            cur.execute(
                "SELECT COUNT(*) FROM library_tracks t JOIN library_albums al ON al.id = t.album_id "
                "JOIN library_artists ar ON ar.id = t.artist_id "
                "WHERE t.monitored = 1 AND al.monitored = 1 AND ar.monitored = 1 "
                "AND t.has_file = 0"
            )
            missing_track_count = int(cur.fetchone()[0] or 0)

            # IN subquery restricts grouping to albums with at least one file, avoiding a full-table GROUP BY.
            cur.execute(
                "SELECT COALESCE(SUM(files >= n), 0), COALESCE(SUM(files < n), 0) "
                "FROM (SELECT t.album_id, COUNT(*) n, SUM(t.has_file) files "
                "FROM library_tracks t "
                "WHERE t.album_id IN (SELECT album_id FROM library_tracks WHERE has_file = 1 AND album_id IS NOT NULL) "
                "GROUP BY t.album_id)"
            )
            album_stats_row = cur.fetchone()
            complete_album_count = int(album_stats_row[0] or 0) if album_stats_row else 0
            partial_album_count = int(album_stats_row[1] or 0) if album_stats_row else 0

            cur.execute(
                "SELECT COUNT(DISTINCT t.album_id) FROM library_files f "
                "JOIN library_tracks t ON t.id = f.track_id WHERE f.cutoff_met = 0"
            )
            cutoff_unmet_album_count = int(cur.fetchone()[0] or 0)

            return {
                "source": "native",
                "unmonitored_artist_count": artist_count - monitored_artist_count,
                # Native artists carry no continuing/ended status.
                "continuing_artist_count": None,
                "ended_artist_count": None,
                "total_track_count": total_track_count,
                "track_file_count": track_file_count,
                "missing_track_count": missing_track_count,
                "artist_count": artist_count,
                "album_count": album_count,
                "track_count": track_count,
                "file_count": file_count,
                "total_size_bytes": total_size_bytes,
                "monitored_artist_count": monitored_artist_count,
                "monitored_track_count": monitored_track_count,
                "cutoff_unmet_track_count": cutoff_unmet_track_count,
                "complete_album_count": complete_album_count,
                "partial_album_count": partial_album_count,
                "cutoff_unmet_album_count": cutoff_unmet_album_count,
            }

    # -------------------------------------------------------------------------
    # Library Collections CRUD
    # -------------------------------------------------------------------------

    def _map_library_collection(self, row: sqlite3.Row) -> dict[str, Any]:
        res = dict(row)
        res["monitored"] = bool(res.get("monitored", 1))
        if "album_count" in res and res["album_count"] is not None:
            res["album_count"] = int(res["album_count"])
        else:
            res["album_count"] = 0
        if "preview_covers" not in res:
            res["preview_covers"] = []
        return res

    def upsert_library_collection(
        self, collection_data: Union[LibraryCollection, dict[str, Any]]
    ) -> dict[str, Any]:
        """Creates or updates a native library collection."""
        d = collection_data.to_dict() if hasattr(collection_data, "to_dict") else dict(collection_data)
        col_id = str(d.get("id") or uuid.uuid4())
        name = str(d.get("name") or "")
        clean_name = clean_library_name(d.get("clean_name") or name)
        summary = str(d["summary"]) if d.get("summary") is not None else None
        poster_url = str(d["poster_url"]) if d.get("poster_url") is not None else None
        monitored = 1 if d.get("monitored", True) else 0
        foreign_id = str(d["foreign_id"]) if d.get("foreign_id") is not None else None
        created_at = d.get("created_at")

        with self._lock:
            self.conn.execute(
                """
                INSERT INTO library_collections (
                    id, name, clean_name, summary, poster_url, monitored, foreign_id,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, COALESCE(?, CURRENT_TIMESTAMP), CURRENT_TIMESTAMP)
                ON CONFLICT(id) DO UPDATE SET
                    name = excluded.name,
                    clean_name = excluded.clean_name,
                    summary = COALESCE(excluded.summary, library_collections.summary),
                    poster_url = COALESCE(excluded.poster_url, library_collections.poster_url),
                    monitored = excluded.monitored,
                    foreign_id = COALESCE(excluded.foreign_id, library_collections.foreign_id),
                    updated_at = CURRENT_TIMESTAMP
                """,
                (col_id, name, clean_name, summary, poster_url, monitored, foreign_id, created_at),
            )
            self.conn.commit()

        col = self.get_library_collection(col_id)
        if col is None:
            raise RuntimeError(f"Failed to upsert library collection {col_id}")
        return col

    def get_library_collection(self, collection_id: str) -> Optional[dict[str, Any]]:
        """Retrieves a single library collection by ID with album count and preview covers."""
        with self.reader() as conn:
            cur = conn.execute(
                """
                SELECT c.*, (
                    SELECT COUNT(*) FROM library_collection_albums ca WHERE ca.collection_id = c.id
                ) AS album_count
                FROM library_collections c
                WHERE c.id = ?
                """,
                (str(collection_id),),
            )
            row = cur.fetchone()
            if not row:
                return None
            col = self._map_library_collection(row)
            p_cur = conn.execute(
                """
                SELECT a.cover_url
                FROM library_albums a
                JOIN library_collection_albums ca ON a.id = ca.album_id
                WHERE ca.collection_id = ? AND a.cover_url IS NOT NULL AND a.cover_url != ''
                ORDER BY ca.order_index ASC
                LIMIT 4
                """,
                (str(collection_id),),
            )
            col["preview_covers"] = [r[0] for r in p_cur.fetchall() if r[0]]
            return col

    def list_library_collections(
        self, limit: int = 100, offset: int = 0, query: Optional[str] = None
    ) -> list[dict[str, Any]]:
        """Lists library collections with optional search query, album counts, preview covers, and pagination."""
        sql = """
            SELECT c.*, (
                SELECT COUNT(*) FROM library_collection_albums ca WHERE ca.collection_id = c.id
            ) AS album_count
            FROM library_collections c
            WHERE 1=1
        """
        params: list[Any] = []
        if query:
            clean_q = clean_library_name(query)
            sql += " AND (c.clean_name LIKE ? OR c.name LIKE ?)"
            params.extend([f"%{clean_q}%", f"%{query}%"])
        sql += " ORDER BY c.name COLLATE NOCASE ASC LIMIT ? OFFSET ?"
        params.extend([int(limit), int(offset)])

        with self.reader() as conn:
            cur = conn.execute(sql, params)
            collections = [self._map_library_collection(row) for row in cur.fetchall()]
            for col in collections:
                col_id = col["id"]
                p_cur = conn.execute(
                    """
                    SELECT a.cover_url
                    FROM library_albums a
                    JOIN library_collection_albums ca ON a.id = ca.album_id
                    WHERE ca.collection_id = ? AND a.cover_url IS NOT NULL AND a.cover_url != ''
                    ORDER BY ca.order_index ASC
                    LIMIT 4
                    """,
                    (col_id,),
                )
                col["preview_covers"] = [r[0] for r in p_cur.fetchall() if r[0]]
            return collections

    def delete_library_collection(self, collection_id: str) -> bool:
        """Deletes a library collection and cascades to collection albums."""
        with self._lock:
            cur = self.conn.execute(
                "DELETE FROM library_collections WHERE id = ?",
                (str(collection_id),),
            )
            self.conn.commit()
            return cur.rowcount > 0

    def add_album_to_collection(
        self, collection_id: str, album_id: str, order_index: int = 0
    ) -> bool:
        """Associates an album with a collection."""
        with self._lock:
            self.conn.execute(
                """
                INSERT INTO library_collection_albums (collection_id, album_id, order_index)
                VALUES (?, ?, ?)
                ON CONFLICT(collection_id, album_id) DO UPDATE SET
                    order_index = excluded.order_index
                """,
                (str(collection_id), str(album_id), int(order_index)),
            )
            self.conn.commit()
            return True

    def remove_album_from_collection(self, collection_id: str, album_id: str) -> bool:
        """Removes an album association from a collection."""
        with self._lock:
            cur = self.conn.execute(
                "DELETE FROM library_collection_albums WHERE collection_id = ? AND album_id = ?",
                (str(collection_id), str(album_id)),
            )
            self.conn.commit()
            return cur.rowcount > 0

    def get_collection_albums(self, collection_id: str) -> list[dict[str, Any]]:
        """Retrieves all albums associated with a collection, ordered by order_index, year, title."""
        with self.reader() as conn:
            cur = conn.execute(
                """
                SELECT a.*, ca.order_index
                FROM library_collection_albums ca
                JOIN library_albums a ON a.id = ca.album_id
                WHERE ca.collection_id = ?
                ORDER BY ca.order_index ASC, a.year DESC, a.title COLLATE NOCASE ASC
                """,
                (str(collection_id),),
            )
            rows = cur.fetchall()
            results = []
            for r in rows:
                d = self._map_library_album(r)
                d["order_index"] = int(r["order_index"])
                results.append(d)
            return results

