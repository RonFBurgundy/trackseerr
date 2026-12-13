"""Music requests CRUD and lifecycle management.

Mixed into ``storage.Database`` (uses ``self._lock`` / ``self.conn``).
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Optional, Union

from trackseerr.list_index import SortDef, build_index
from trackseerr.models import (
    MusicRequest,
    RequestStatus,
)
from trackseerr.storage_common import (
    REQUEST_FAST_RETRY_REASONS,
    _RETRY_TS_FORMAT,
    request_retry_delay,
)

logger = logging.getLogger(__name__)


def summarize_files_quality(file_rows: list[dict[str, Any]]) -> tuple[Optional[str], int]:
    """Return ``(quality_name, cutoff_met)`` across a batch of library file rows."""
    if not file_rows:
        return None, 0
    cutoff_met = 1 if all(bool(r.get("cutoff_met")) for r in file_rows) else 0
    quality = (
        next((r.get("quality_name") for r in file_rows if not r.get("cutoff_met") and r.get("quality_name")), None)
        if not cutoff_met
        else None
    )
    if not quality:
        quality = next((r.get("quality_name") for r in file_rows if r.get("quality_name")), None)
    return quality, cutoff_met


class RequestStoreMixin:
    # -------------------------------------------------------------------------
    # Music Requests CRUD
    # -------------------------------------------------------------------------

    def create_request(self, request: MusicRequest) -> dict[str, Any]:
        """Creates a new music request."""
        status_val = request.status.value if isinstance(request.status, RequestStatus) else str(request.status)
        qp_id = getattr(request, "quality_profile_id", None)
        curr_q = getattr(request, "current_quality", None)
        cutoff_m = getattr(request, "cutoff_met", 1)
        cutoff_val = 1 if (cutoff_m is None or cutoff_m) else 0

        with self._lock:
            self.conn.execute(
                """
                INSERT INTO music_requests (
                    id, user_id, item_type, title, artist, album,
                    cover_url, preview_url, status, release_date, foreign_id,
                    quality_profile_id, current_quality, cutoff_met,
                    batch_id, batch_kind, "trigger", trigger_ref, trigger_label, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                """,
                (
                    str(request.id),
                    str(request.user_id),
                    str(request.item_type),
                    str(request.title),
                    str(request.artist),
                    request.album,
                    request.cover_url,
                    request.preview_url,
                    status_val,
                    request.release_date,
                    request.foreign_id,
                    qp_id,
                    curr_q,
                    cutoff_val,
                    getattr(request, "batch_id", None),
                    getattr(request, "batch_kind", None),
                    getattr(request, "trigger", None),
                    getattr(request, "trigger_ref", None),
                    getattr(request, "trigger_label", None),
                ),
            )
            self.conn.commit()
        req = self.get_request(str(request.id))
        if req is None:
            raise RuntimeError(f"Failed to retrieve created request {request.id}")
        return req

    def get_request(self, request_id: str) -> Optional[dict[str, Any]]:
        """Retrieves a single request by ID with user info joined."""
        with self.reader() as conn:
            cur = conn.execute(
                """
                SELECT r.id, r.user_id, r.item_type, r.title, r.artist, r.album,
                       r.cover_url, r.preview_url, r.status, r.release_date, r.foreign_id,
                       r.quality_profile_id, r.current_quality, r.cutoff_met,
                       r.created_at, r.updated_at, r.batch_id, r.batch_kind, r.status_reason, r.status_message,
                       r.next_attempt_at, r."trigger", r.trigger_ref, r.trigger_label, u.username
                FROM music_requests r
                LEFT JOIN users u ON r.user_id = u.id
                WHERE r.id = ?
                """,
                (str(request_id),),
            )
            row = cur.fetchone()
            return dict(row) if row else None

    def get_request_catalog_link(self, request_id: str) -> tuple[Optional[str], Optional[str]]:
        """Return (catalog_track_id, catalog_album_id) for a request, or (None, None) if missing."""
        with self.reader() as conn:
            cur = conn.execute(
                "SELECT catalog_track_id, catalog_album_id FROM music_requests WHERE id = ?",
                (str(request_id),),
            )
            row = cur.fetchone()
            if row is None:
                return (None, None)
            return (
                str(row["catalog_track_id"]) if row["catalog_track_id"] is not None else None,
                str(row["catalog_album_id"]) if row["catalog_album_id"] is not None else None,
            )

    _REQUEST_STATUS_ALIASES: dict[str, tuple[str, ...]] = {
        "pending": ("pending",),
        "approved": ("approved", "processing"),
        "fulfilled": ("available", "fulfilled"),
        "available": ("available", "fulfilled"),
        "processing": ("processing",),
        "rejected": ("rejected",),
    }

    def _build_requests_where(
        self,
        user_id: str | None = None,
        status: RequestStatus | str | None = None,
        *,
        source: str | None = None,
    ) -> tuple[str, list[Any]]:
        clauses = ["1=1"]
        params: list[Any] = []
        if user_id:
            clauses.append("r.user_id = ?")
            params.append(str(user_id))
        if status:
            status_val = status.value if hasattr(status, "value") else str(status)
            # UI tab names are not stored values: "approved" rows are stored as 'processing' and
            # "fulfilled" rows as 'available'.
            stored = self._REQUEST_STATUS_ALIASES.get(status_val.strip().lower(), (status_val,))
            clauses.append(f"r.status IN ({','.join('?' * len(stored))})")
            params.extend(stored)
        if source:
            source_val = source.strip()
            if source_val.lower() == "request":
                clauses.append('(r."trigger" IS NULL OR r."trigger" IN (?, ?))')
                params.extend(["request", "request_approved"])
            else:
                clauses.append('r."trigger" = ?')
                params.append(source_val)
        return " AND ".join(clauses), params

    def list_requests(
        self,
        user_id: str | None = None,
        status: RequestStatus | str | None = None,
        *,
        source: str | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """Lists requests filtered by user_id, status, and/or source with username joined."""
        where_sql, params = self._build_requests_where(user_id=user_id, status=status, source=source)
        query = f"""
            SELECT r.id, r.user_id, r.item_type, r.title, r.artist, r.album,
                   r.cover_url, r.preview_url, r.status, r.release_date, r.foreign_id,
                   r.quality_profile_id, r.current_quality, r.cutoff_met,
                   r.created_at, r.updated_at, r.batch_id, r.batch_kind, r.status_reason, r.status_message,
                   r.next_attempt_at, r."trigger", r.trigger_ref, r.trigger_label, u.username
            FROM music_requests r
            LEFT JOIN users u ON r.user_id = u.id
            WHERE {where_sql}
            ORDER BY r.created_at DESC, r.id DESC
        """
        if limit is not None:
            query += " LIMIT ? OFFSET ?"
            params.extend([int(limit), int(offset)])
        elif offset:
            query += " LIMIT -1 OFFSET ?"
            params.append(int(offset))

        with self.reader() as conn:
            cur = conn.execute(query, params)
            return [dict(row) for row in cur.fetchall()]

    def count_requests(
        self,
        user_id: str | None = None,
        status: RequestStatus | str | None = None,
        *,
        source: str | None = None,
    ) -> int:
        """Counts requests matching user_id, status, and/or source filters."""
        where_sql, params = self._build_requests_where(user_id=user_id, status=status, source=source)
        query = f"""
            SELECT COUNT(*)
            FROM music_requests r
            WHERE {where_sql}
        """
        with self.reader() as conn:
            cur = conn.execute(query, params)
            row = cur.fetchone()
            return int(row[0]) if row else 0

    def requests_index(
        self,
        user_id: str | None = None,
        status: RequestStatus | str | None = None,
        *,
        source: str | None = None,
        sort_dir: str = "desc",
    ) -> tuple[int, list[dict[str, Any]]]:
        """(total, groups) for music_requests ordered by created_at DESC, matching list_requests."""
        where_sql, params = self._build_requests_where(user_id=user_id, status=status, source=source)
        frm = f"FROM music_requests r WHERE {where_sql}"
        with self.reader() as conn:
            return build_index(conn, frm, params, SortDef("r.created_at", "event"), sort_dir)

    def count_request_sources(
        self, user_id: str | None = None
    ) -> list[dict[str, Any]]:
        """Counts requests grouped by source kind (normalized), scoped to user_id if provided."""
        query = """
            SELECT
                CASE
                    WHEN r."trigger" IS NULL OR r."trigger" IN ('request', 'request_approved') THEN 'request'
                    ELSE r."trigger"
                END AS source,
                COUNT(*) AS count
            FROM music_requests r
            WHERE 1=1
        """
        params: list[Any] = []
        if user_id:
            query += " AND r.user_id = ?"
            params.append(str(user_id))
        query += " GROUP BY source ORDER BY count DESC, source ASC"
        with self.reader() as conn:
            cur = conn.execute(query, params)
            return [dict(row) for row in cur.fetchall()]

    def get_cutoff_unmet_requests(self) -> list[dict[str, Any]]:
        """Returns requests where status = 'available' AND cutoff_met = 0, excluding those whose profile forbids upgrades."""
        query = """
            SELECT r.id, r.user_id, r.item_type, r.title, r.artist, r.album,
                   r.cover_url, r.preview_url, r.status, r.release_date, r.foreign_id,
                   r.quality_profile_id, r.current_quality, r.cutoff_met,
                   r.catalog_track_id, r.catalog_album_id,
                   r.created_at, r.updated_at, u.username
            FROM music_requests r
            LEFT JOIN users u ON r.user_id = u.id
            LEFT JOIN quality_profiles qp ON qp.id = r.quality_profile_id
            WHERE r.status = 'available' AND r.cutoff_met = 0
              AND COALESCE(r.status_reason, '') != 'files_deleted'
              AND COALESCE(
                    qp.upgrade_allowed,
                    (SELECT upgrade_allowed FROM quality_profiles WHERE is_default = 1 LIMIT 1),
                    1
                  ) = 1
            ORDER BY r.created_at ASC
        """
        with self.reader() as conn:
            cur = conn.execute(query)
            return [dict(row) for row in cur.fetchall()]

    def update_request_quality(
        self, request_id: str, current_quality: Optional[str], cutoff_met: int = 1
    ) -> bool:
        """Updates the current quality and cutoff_met status of a request."""
        with self._lock:
            cur = self.conn.execute(
                """
                UPDATE music_requests
                SET current_quality = ?, cutoff_met = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (current_quality, int(cutoff_met), str(request_id)),
            )
            self.conn.commit()
            return cur.rowcount > 0

    def update_request_status(
        self, request_id: str, status: Union[RequestStatus, str]
    ) -> bool:
        """Updates the status of a request."""
        status_val = status.value if isinstance(status, RequestStatus) else str(status)
        with self._lock:
            cur = self.conn.execute(
                """
                UPDATE music_requests
                SET status = ?, status_reason = NULL, status_message = NULL, retry_attempts = 0, next_attempt_at = NULL,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (status_val, str(request_id)),
            )
            self.conn.commit()
            return cur.rowcount > 0

    def reset_request_catalog(self, request_id: str) -> bool:
        """Clears catalog seeding fields on a request so it can be re-matched."""
        with self._lock:
            cur = self.conn.execute(
                """
                UPDATE music_requests
                SET catalog_track_id = NULL,
                    catalog_album_id = NULL,
                    catalog_seeded_at = NULL,
                    catalog_seed_status = NULL,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (str(request_id),),
            )
            self.conn.commit()
            return cur.rowcount > 0

    def set_request_outcome(
        self,
        request_id: str,
        reason: Optional[str],
        message: Optional[str],
        retry_after: Optional[float] = None,
        schedule: bool = True,
    ) -> bool:
        """Records (or with ``None`` clears) why a request is stuck, leaving its status as it is.

        A reason with a retry policy also bumps ``retry_attempts`` and schedules ``next_attempt_at``; clearing
        the reason clears the schedule. ``schedule=False`` records the reason only (native mode: the backlog sweep,
        not this schedule, retries those requests, so no retry time is shown).
        """
        with self._lock:
            if reason is None or not schedule:
                cur = self.conn.execute(
                    """
                    UPDATE music_requests
                    SET status_reason = ?, status_message = ?, retry_attempts = 0, next_attempt_at = NULL,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    (reason, message, str(request_id)),
                )
            else:
                row = self.conn.execute(
                    "SELECT retry_attempts FROM music_requests WHERE id = ?", (str(request_id),)
                ).fetchone()
                attempts = (int(row[0] or 0) if row else 0) + 1
                delay = request_retry_delay(reason, attempts, retry_after)
                due = (datetime.now(timezone.utc) + delay).strftime(_RETRY_TS_FORMAT) if delay else None
                cur = self.conn.execute(
                    """
                    UPDATE music_requests
                    SET status_reason = ?, status_message = ?, retry_attempts = ?, next_attempt_at = ?,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    (reason, message, attempts, due, str(request_id)),
                )
            self.conn.commit()
            return cur.rowcount > 0

    def defer_request_retry(self, request_id: str) -> bool:
        """Counts one more retry attempt and pushes ``next_attempt_at`` out, keeping the recorded reason and message."""
        with self._lock:
            row = self.conn.execute(
                "SELECT status_reason, retry_attempts FROM music_requests WHERE id = ?", (str(request_id),)
            ).fetchone()
            if not row or not row[0]:
                return False
            attempts = int(row[1] or 0) + 1
            delay = request_retry_delay(str(row[0]), attempts)
            due = (datetime.now(timezone.utc) + delay).strftime(_RETRY_TS_FORMAT) if delay else None
            cur = self.conn.execute(
                "UPDATE music_requests SET retry_attempts = ?, next_attempt_at = ? WHERE id = ?",
                (attempts, due, str(request_id)),
            )
            self.conn.commit()
            return cur.rowcount > 0

    def list_requests_due_for_retry(
        self, now: Optional[datetime] = None, limit: int = 25, ignore_schedule: bool = False
    ) -> list[dict[str, Any]]:
        """Approved requests stuck on a retryable Lidarr outcome whose ``next_attempt_at`` has passed.

        ``ignore_schedule`` (the manual "run now") returns every such request regardless of its retry time.
        """
        current = (now or datetime.now(timezone.utc)).strftime(_RETRY_TS_FORMAT)
        reasons = (*REQUEST_FAST_RETRY_REASONS, "not_in_metadata_profile")
        with self.reader() as conn:
            cur = conn.execute(
                f"""
                SELECT id, artist, album, title, item_type, status_reason, retry_attempts, next_attempt_at
                FROM music_requests
                WHERE status = 'processing' AND (? OR (next_attempt_at IS NOT NULL AND next_attempt_at <= ?))
                  AND status_reason IN ({','.join('?' * len(reasons))})
                ORDER BY next_attempt_at ASC LIMIT ?
                """,
                (1 if ignore_schedule else 0, current, *reasons, int(limit)),
            )
            return [dict(r) for r in cur.fetchall()]

    def list_requests_needing_catalog(self, limit: int = 50) -> list[dict[str, Any]]:
        """Approved requests in processing state needing catalog seeding, never-seeded first."""
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
        with self.reader() as conn:
            cur = conn.execute(
                """
                SELECT r.id, r.user_id, r.item_type, r.title, r.artist, r.album,
                       r.cover_url, r.preview_url, r.status, r.release_date, r.foreign_id,
                       r.quality_profile_id, r.current_quality, r.cutoff_met,
                       r.created_at, r.updated_at, r.batch_id, r.batch_kind, r.status_reason, r.status_message,
                       r.next_attempt_at, r."trigger", r.trigger_ref, r.trigger_label,
                       r.catalog_track_id, r.catalog_album_id, r.catalog_seeded_at, r.catalog_seed_status,
                       u.username
                FROM music_requests r
                LEFT JOIN users u ON r.user_id = u.id
                WHERE r.status = 'processing'
                  AND (
                      r.catalog_seeded_at IS NULL
                      OR (
                          r.catalog_seed_status IN ('unmatched', 'no_artist', 'error')
                          AND r.catalog_seeded_at < ?
                      )
                  )
                ORDER BY (r.catalog_seeded_at IS NOT NULL) ASC, r.created_at ASC
                LIMIT ?
                """,
                (cutoff, int(limit)),
            )
            return [dict(r) for r in cur.fetchall()]

    def set_request_catalog(
        self,
        request_id: str,
        *,
        status: str,
        track_id: Optional[str] = None,
        album_id: Optional[str] = None,
    ) -> bool:
        """Records catalog seeding outcome and timestamps it in UTC ISO format."""
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._lock:
            cur = self.conn.execute(
                """
                UPDATE music_requests
                SET catalog_track_id = ?,
                    catalog_album_id = ?,
                    catalog_seeded_at = ?,
                    catalog_seed_status = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (
                    str(track_id) if track_id is not None else None,
                    str(album_id) if album_id is not None else None,
                    now_iso,
                    str(status),
                    str(request_id),
                ),
            )
            self.conn.commit()
            return cur.rowcount > 0

    def _album_monitored_file_summary(
        self, conn: Any, album_id: str
    ) -> Optional[tuple[Optional[str], int]]:
        """Return ``(quality_name, cutoff_met)`` when every monitored track on ``album_id`` has a file, else None."""
        rows = conn.execute(
            """
            SELECT t.id AS track_id, f.id AS file_id, f.quality_name, f.cutoff_met
            FROM library_tracks t
            LEFT JOIN library_files f ON f.track_id = t.id
            WHERE t.album_id = ? AND t.monitored = 1
            ORDER BY t.id ASC, f.cutoff_met DESC, f.updated_at DESC
            """,
            (str(album_id),),
        ).fetchall()
        if not rows:
            return None
        by_track: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            bucket = by_track.setdefault(str(row["track_id"]), [])
            if row["file_id"] is not None:
                bucket.append({"quality_name": row["quality_name"], "cutoff_met": row["cutoff_met"]})
        if any(not files for files in by_track.values()):
            return None
        return summarize_files_quality([files[0] for files in by_track.values()])

    def album_monitored_file_summary(self, album_id: str) -> Optional[tuple[Optional[str], int]]:
        """Return ``(quality_name, cutoff_met)`` when every monitored track on ``album_id`` has a file, else None."""
        with self.reader() as conn:
            return self._album_monitored_file_summary(conn, album_id)

    def _track_file_summary(self, conn: Any, track_id: str) -> Optional[tuple[Optional[str], int]]:
        """Return ``(quality_name, cutoff_met)`` when ``track_id`` has a file, else None."""
        row = conn.execute(
            """
            SELECT quality_name, cutoff_met
            FROM library_files
            WHERE track_id = ?
            ORDER BY cutoff_met DESC, updated_at DESC
            LIMIT 1
            """,
            (str(track_id),),
        ).fetchone()
        if row is None:
            return None
        return row["quality_name"], 1 if row["cutoff_met"] else 0

    @staticmethod
    def _catalog_request_where(
        album_ids: Optional[Iterable[str]],
        track_ids: Optional[Iterable[str]],
    ) -> Optional[tuple[str, list[Any]]]:
        clauses = [
            "status IN ('pending', 'approved', 'processing')",
            "(catalog_album_id IS NOT NULL OR catalog_track_id IS NOT NULL)",
        ]
        params: list[Any] = []
        if album_ids is not None or track_ids is not None:
            alb_list = sorted({str(a) for a in (album_ids or ()) if a})
            trk_list = sorted({str(t) for t in (track_ids or ()) if t})
            if not alb_list and not trk_list:
                return None
            if len(alb_list) <= 400 and len(trk_list) <= 400:
                match_parts: list[str] = []
                if alb_list:
                    match_parts.append(f"catalog_album_id IN ({','.join('?' * len(alb_list))})")
                    params.extend(alb_list)
                if trk_list:
                    match_parts.append(f"catalog_track_id IN ({','.join('?' * len(trk_list))})")
                    params.extend(trk_list)
                clauses.append(f"({' OR '.join(match_parts)})")
        return " AND ".join(clauses), params

    def close_fulfilled_catalog_requests(
        self,
        *,
        album_ids: Optional[Iterable[str]] = None,
        track_ids: Optional[Iterable[str]] = None,
        exclude_request_ids: Optional[Iterable[str]] = None,
    ) -> int:
        """Close open requests whose catalog album has all monitored tracks filed or whose catalog track has a file."""
        built = self._catalog_request_where(album_ids, track_ids)
        if built is None:
            return 0
        where_sql, params = built
        excluded = {str(r) for r in (exclude_request_ids or ()) if r}
        query = (
            "SELECT id, item_type, catalog_track_id, catalog_album_id "
            f"FROM music_requests WHERE {where_sql}"
        )
        closed = 0
        with self._lock:
            candidates = self.conn.execute(query, params).fetchall()
            for req in candidates:
                req_id = str(req["id"])
                if req_id in excluded:
                    continue
                is_album = str(req["item_type"] or "") == "album" or req["catalog_track_id"] is None
                if is_album:
                    if not req["catalog_album_id"]:
                        continue
                    summary = self._album_monitored_file_summary(self.conn, str(req["catalog_album_id"]))
                else:
                    summary = self._track_file_summary(self.conn, str(req["catalog_track_id"]))
                if summary is None:
                    continue
                quality, cutoff_met = summary
                self.conn.execute(
                    """
                    UPDATE music_requests
                    SET status = ?, status_reason = NULL, status_message = NULL,
                        retry_attempts = 0, next_attempt_at = NULL,
                        current_quality = ?, cutoff_met = ?,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    (RequestStatus.AVAILABLE.value, quality, int(cutoff_met), req_id),
                )
                closed += 1
            if closed:
                self.conn.commit()
        return closed

    def get_request_linked_owned_track(self, artist: str, title: str) -> Optional[str]:
        """Return the owned catalog_track_id for the most recent matching request, or None."""
        if not artist or not title:
            return None
        with self._lock:
            cur = self.conn.execute(
                """
                SELECT r.catalog_track_id
                FROM music_requests r
                JOIN library_tracks lt ON lt.id = r.catalog_track_id
                WHERE LOWER(r.artist) = LOWER(?)
                  AND LOWER(r.title) = LOWER(?)
                  AND r.catalog_track_id IS NOT NULL
                  AND EXISTS (
                      SELECT 1 FROM library_files lf WHERE lf.track_id = lt.id
                  )
                ORDER BY r.created_at DESC, r.rowid DESC
                LIMIT 1
                """,
                (artist, title),
            )
            row = cur.fetchone()
            return str(row["catalog_track_id"]) if row is not None else None

    def get_request_monitor_lookup(self) -> tuple[set[tuple[str, str]], set[tuple[str, str]]]:
        """Return (newest_monitored_keys, open_request_keys) keyed by (casefolded artist, casefolded title)."""
        with self.reader() as conn:
            rows = conn.execute(
                """
                SELECT r.artist, r.title, r.status, COALESCE(lt.monitored, 0) AS catalog_monitored
                FROM music_requests r
                LEFT JOIN library_tracks lt ON lt.id = r.catalog_track_id
                ORDER BY r.created_at DESC, r.rowid DESC
                """
            ).fetchall()
        seen_newest: set[tuple[str, str]] = set()
        monitored_linked: set[tuple[str, str]] = set()
        open_requests: set[tuple[str, str]] = set()
        for row in rows:
            key = (
                str(row["artist"] or "").strip().casefold(),
                str(row["title"] or "").strip().casefold(),
            )
            if not key[0] or not key[1]:
                continue
            if key not in seen_newest:
                seen_newest.add(key)
                if int(row["catalog_monitored"] or 0) == 1:
                    monitored_linked.add(key)
            if str(row["status"] or "").strip().lower() in ("pending", "approved", "processing"):
                open_requests.add(key)
        return monitored_linked, open_requests

    def delete_request(self, request_id: str) -> bool:
        """Deletes a request by ID."""
        with self._lock:
            cur = self.conn.execute(
                "DELETE FROM music_requests WHERE id = ?",
                (str(request_id),),
            )
            self.conn.commit()
            return cur.rowcount > 0

    def find_matching_processing_requests(
        self, artist: str, album: Optional[str] = None, title: Optional[str] = None
    ) -> list[dict[str, Any]]:
        """Finds pending or processing requests matching an artist and optional album/title."""
        clean_artist = (artist or "").strip().lower()
        if not clean_artist:
            return []
        clean_album = (album or "").strip().lower() if album else None
        clean_title = (title or "").strip().lower() if title else None

        with self.reader() as conn:
            cur = conn.execute(
                """
                SELECT r.id, r.user_id, r.item_type, r.title, r.artist, r.album,
                       r.cover_url, r.preview_url, r.status, r.release_date, r.foreign_id,
                       r.quality_profile_id, r.current_quality, r.cutoff_met,
                       r.created_at, r.updated_at, u.username
                FROM music_requests r
                LEFT JOIN users u ON r.user_id = u.id
                WHERE r.status IN ('processing', 'pending', 'approved')
                  AND LOWER(r.artist) = ?
                """,
                (clean_artist,),
            )
            rows = [dict(r) for r in cur.fetchall()]

        matches: list[dict[str, Any]] = []
        for r in rows:
            req_item_type = r.get("item_type", "")
            req_title = (r.get("title") or "").strip().lower()
            req_album = (r.get("album") or "").strip().lower()

            if clean_album and clean_title:
                if req_item_type == "album":
                    if req_title == clean_album or req_album == clean_album:
                        matches.append(r)
                elif req_item_type == "track":
                    if req_title == clean_title and (not req_album or req_album == clean_album):
                        matches.append(r)
            elif clean_album:
                if req_item_type == "album" and (req_title == clean_album or req_album == clean_album):
                    matches.append(r)
                elif req_item_type == "track" and req_album == clean_album:
                    matches.append(r)
            elif clean_title:
                if req_title == clean_title or req_album == clean_title:
                    matches.append(r)
            else:
                matches.append(r)
        return matches

