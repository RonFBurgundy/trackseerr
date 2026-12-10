"""Download clients, indexers, active downloads, and download blocklist.

Mixed into ``storage.Database`` (uses ``self._lock`` / ``self.conn``).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import logging
import re
import sqlite3
import uuid
from typing import Any, Optional, Union

from trackseerr.models import (
    ActiveDownload,
    DownloadClientConfig,
    IndexerConfig,
)
from trackseerr.storage_common import (
    SLSKD_LADDER_MINUTES,
    _opt_float,
    _opt_int,
    clean_library_name,
)

logger = logging.getLogger(__name__)

_SLSKD_RELIABILITY_WINDOW_DAYS = 30


def _slskd_key(release_id_or_user_key: str) -> str:
    """Normalizes a Soulseek strike key (release id or ``<user>::``) to stripped lowercase."""
    return (release_id_or_user_key or "").strip().lower()


def _parse_utc_ts(raw: Any) -> Optional[datetime]:
    """Parses a SQLite or ISO-8601 UTC timestamp string into an aware UTC datetime, or None."""
    if not raw:
        return None
    text = str(raw).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _ladder_cooldown_minutes(strikes: int, cooldowns_minutes: tuple[int, ...]) -> int:
    """Returns the cooldown minutes for a 1-based strike count, clamped to the last ladder step."""
    if not cooldowns_minutes:
        return 0
    return cooldowns_minutes[min(max(strikes, 1), len(cooldowns_minutes)) - 1]

SLSKD_PEER_FAILURE_PREFIXES: tuple[str, ...] = (
    "Peer never started the transfer",
    "Transfer stalled at",
    "Transfer disappeared from slskd",
)
_FOLDER_FAILURE_PREFIX_RE = re.compile(r"^\d+ of \d+ files failed:\s*", re.IGNORECASE)
_SLSKD_PEER_FAILURE_SUBSTRINGS: tuple[str, ...] = (
    "rejected",
    "aborted",
    "errored",
    "timed out",
    "timedout",
    "cancelled",
    "canceled",
    "closed the connection",
    "not shared",
    "appears to be offline",
    "connection refused",
    "transfer failed",
)


def is_slskd_peer_failure(reason: str) -> bool:
    """True when a blocklist reason reflects peer availability rather than bad content.

    Peer-availability failures (True, case-insensitive, after stripping any leading
    ``"<n> of <m> files failed: "`` folder-download prefix):
    - Starts with any ``SLSKD_PEER_FAILURE_PREFIXES`` entry (queue timeout, stall, missing)
    - Starts with ``"soulseek transfer "`` (any slskd transfer state text)
    - Contains any of: ``rejected``, ``aborted``, ``errored``, ``timed out``, ``timedout``,
      ``cancelled``, ``canceled``, ``closed the connection``, ``not shared``,
      ``appears to be offline``, ``connection refused``, ``transfer failed``.

    Content/policy verdicts (False):
    - ``Wrong song …``, ``Different version …``, ``Bitrate check failed …``,
      ``Already own …``, ``Import security …``, ``Archive limits …``,
      ``Removed from the queue and blocklisted by an administrator``.
    """
    if not reason:
        return False
    lowered = _FOLDER_FAILURE_PREFIX_RE.sub("", reason.strip().lower())
    if any(lowered.startswith(prefix.lower()) for prefix in SLSKD_PEER_FAILURE_PREFIXES):
        return True
    if lowered.startswith("soulseek transfer "):
        return True
    return any(token in lowered for token in _SLSKD_PEER_FAILURE_SUBSTRINGS)


class DownloadStoreMixin:
    # -------------------------------------------------------------------------
    # Download Clients CRUD
    # -------------------------------------------------------------------------

    def create_download_client(
        self, client: Union[dict[str, Any], DownloadClientConfig]
    ) -> dict[str, Any]:
        """Creates or updates a download client in the database."""
        c = client.to_dict() if isinstance(client, DownloadClientConfig) else dict(client)
        cid = str(c.get("id") or "")
        name = str(c.get("name") or "")
        driver_type = str(c.get("driver_type") or "")
        host_url = str(c.get("host_url") or "")
        api_key = c.get("api_key")
        username = c.get("username")
        password = c.get("password")
        enabled = 1 if c.get("enabled", True) else 0
        priority = int(c.get("priority", 1))
        extra_settings_json = c.get("extra_settings_json")
        if isinstance(c.get("extra_settings"), dict):
            extra_settings_json = json.dumps(c["extra_settings"])

        with self._lock:
            self.conn.execute(
                """
                INSERT INTO download_clients (
                    id, name, driver_type, host_url, api_key, username, password,
                    enabled, priority, extra_settings_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(id) DO UPDATE SET
                    name = excluded.name,
                    driver_type = excluded.driver_type,
                    host_url = excluded.host_url,
                    api_key = excluded.api_key,
                    username = excluded.username,
                    password = excluded.password,
                    enabled = excluded.enabled,
                    priority = excluded.priority,
                    extra_settings_json = excluded.extra_settings_json,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (
                    cid,
                    name,
                    driver_type,
                    host_url,
                    api_key,
                    username,
                    password,
                    enabled,
                    priority,
                    extra_settings_json,
                ),
            )
            self.conn.commit()
        return self.get_download_client(cid) or {}

    def get_download_client(self, client_id: str) -> Optional[dict[str, Any]]:
        """Retrieves a single download client by ID."""
        with self.reader() as conn:
            cur = conn.execute(
                "SELECT * FROM download_clients WHERE id = ?", (str(client_id),)
            )
            row = cur.fetchone()
            if not row:
                return None
            res = dict(row)
            res["enabled"] = bool(res.get("enabled", 1))
            res["priority"] = int(res.get("priority", 1))
            return res

    def list_download_clients(self, enabled_only: bool = False) -> list[dict[str, Any]]:
        """Lists download clients, optionally filtering for enabled only."""
        with self.reader() as conn:
            if enabled_only:
                cur = conn.execute(
                    "SELECT * FROM download_clients WHERE enabled = 1 ORDER BY priority ASC, created_at ASC"
                )
            else:
                cur = conn.execute(
                    "SELECT * FROM download_clients ORDER BY priority ASC, created_at ASC"
                )
            rows = [dict(r) for r in cur.fetchall()]
        for r in rows:
            r["enabled"] = bool(r.get("enabled", 1))
            r["priority"] = int(r.get("priority", 1))
        return rows

    def update_download_client(
        self, client_id: str, updates: dict[str, Any]
    ) -> Optional[dict[str, Any]]:
        """Updates download client fields."""
        allowed = {
            "name",
            "driver_type",
            "host_url",
            "api_key",
            "username",
            "password",
            "enabled",
            "priority",
            "extra_settings_json",
        }
        filtered: dict[str, Any] = {}
        for k, v in updates.items():
            if k in allowed:
                if k == "enabled":
                    filtered[k] = 1 if v else 0
                elif k == "priority":
                    filtered[k] = int(v)
                else:
                    filtered[k] = v

        if not filtered:
            return self.get_download_client(client_id)

        set_clauses = [f"{k} = ?" for k in filtered.keys()]
        set_clauses.append("updated_at = CURRENT_TIMESTAMP")
        values = list(filtered.values())
        values.append(str(client_id))

        with self._lock:
            cur = self.conn.execute(
                f"UPDATE download_clients SET {', '.join(set_clauses)} WHERE id = ?",
                values,
            )
            self.conn.commit()
            if cur.rowcount == 0:
                return None
        return self.get_download_client(client_id)

    def delete_download_client(self, client_id: str) -> bool:
        """Deletes a download client by ID."""
        with self._lock:
            cur = self.conn.execute(
                "DELETE FROM download_clients WHERE id = ?", (str(client_id),)
            )
            self.conn.commit()
            return cur.rowcount > 0

    # -------------------------------------------------------------------------
    # Indexers CRUD
    # -------------------------------------------------------------------------

    def create_indexer(
        self, indexer: Union[dict[str, Any], IndexerConfig]
    ) -> dict[str, Any]:
        """Creates or updates an indexer."""
        idx = indexer.to_dict() if isinstance(indexer, IndexerConfig) else dict(indexer)
        iid = str(idx.get("id") or "")
        name = str(idx.get("name") or "")
        indexer_type = str(idx.get("indexer_type") or "torznab")
        host_url = str(idx.get("host_url") or "")
        api_key = idx.get("api_key")
        categories = str(idx.get("categories") or "3000,3010,3020,3030,3040")
        enabled = 1 if idx.get("enabled", True) else 0
        priority = int(idx.get("priority", 1))
        seed_ratio = _opt_float(idx.get("seed_ratio"))
        seed_time = _opt_int(idx.get("seed_time_minutes"))
        disco_time = _opt_int(idx.get("discography_seed_time_minutes"))
        min_seeders = _opt_int(idx.get("minimum_seeders"))
        raw_pack_scan = idx.get("pack_scan")
        pack_scan = str(raw_pack_scan or "off").lower()
        if pack_scan not in ("off", "auto", "all"):
            raise ValueError(f"Invalid pack_scan: {pack_scan!r}. Must be 'off', 'auto', or 'all'")

        with self._lock:
            self.conn.execute(
                """
                INSERT INTO indexers (
                    id, name, indexer_type, host_url, api_key, categories,
                    enabled, priority, seed_ratio, seed_time_minutes,
                    discography_seed_time_minutes, minimum_seeders, pack_scan, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(id) DO UPDATE SET
                    name = excluded.name,
                    indexer_type = excluded.indexer_type,
                    host_url = excluded.host_url,
                    api_key = excluded.api_key,
                    categories = excluded.categories,
                    enabled = excluded.enabled,
                    priority = excluded.priority,
                    seed_ratio = excluded.seed_ratio,
                    seed_time_minutes = excluded.seed_time_minutes,
                    discography_seed_time_minutes = excluded.discography_seed_time_minutes,
                    minimum_seeders = excluded.minimum_seeders,
                    pack_scan = excluded.pack_scan,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (
                    iid, name, indexer_type, host_url, api_key, categories, enabled, priority,
                    seed_ratio, seed_time, disco_time, min_seeders, pack_scan,
                ),
            )
            self.conn.commit()
        return self.get_indexer(iid) or {}

    def get_indexer(self, indexer_id: str) -> Optional[dict[str, Any]]:
        """Retrieves a single indexer by ID."""
        with self.reader() as conn:
            cur = conn.execute(
                "SELECT * FROM indexers WHERE id = ?", (str(indexer_id),)
            )
            row = cur.fetchone()
            if not row:
                return None
            res = dict(row)
            res["enabled"] = bool(res.get("enabled", 1))
            res["priority"] = int(res.get("priority", 1))
            res["pack_scan"] = str(res.get("pack_scan") or "off")
            return res

    def list_indexers(self, enabled_only: bool = False) -> list[dict[str, Any]]:
        """Lists indexers, optionally filtering for enabled only."""
        with self.reader() as conn:
            if enabled_only:
                cur = conn.execute(
                    "SELECT * FROM indexers WHERE enabled = 1 ORDER BY priority ASC, created_at ASC"
                )
            else:
                cur = conn.execute(
                    "SELECT * FROM indexers ORDER BY priority ASC, created_at ASC"
                )
            rows = [dict(r) for r in cur.fetchall()]
        for r in rows:
            r["enabled"] = bool(r.get("enabled", 1))
            r["priority"] = int(r.get("priority", 1))
            r["pack_scan"] = str(r.get("pack_scan") or "off")
        return rows

    def update_indexer(
        self, indexer_id: str, updates: dict[str, Any]
    ) -> Optional[dict[str, Any]]:
        """Updates indexer fields."""
        allowed = {
            "name", "indexer_type", "host_url", "api_key", "categories", "enabled", "priority",
            "seed_ratio", "seed_time_minutes", "discography_seed_time_minutes", "minimum_seeders",
            "pack_scan",
        }
        filtered: dict[str, Any] = {}
        for k, v in updates.items():
            if k in allowed:
                if k == "enabled":
                    filtered[k] = 1 if v else 0
                elif k == "priority":
                    filtered[k] = int(v)
                elif k == "seed_ratio":
                    filtered[k] = _opt_float(v)
                elif k in ("seed_time_minutes", "discography_seed_time_minutes", "minimum_seeders"):
                    filtered[k] = _opt_int(v)
                elif k == "pack_scan":
                    val = str(v).lower()
                    if val not in ("off", "auto", "all"):
                        raise ValueError(f"Invalid pack_scan: {val!r}. Must be 'off', 'auto', or 'all'")
                    filtered[k] = val
                else:
                    filtered[k] = v

        if not filtered:
            return self.get_indexer(indexer_id)

        set_clauses = [f"{k} = ?" for k in filtered.keys()]
        set_clauses.append("updated_at = CURRENT_TIMESTAMP")
        values = list(filtered.values())
        values.append(str(indexer_id))

        with self._lock:
            cur = self.conn.execute(
                f"UPDATE indexers SET {', '.join(set_clauses)} WHERE id = ?",
                values,
            )
            self.conn.commit()
            if cur.rowcount == 0:
                return None
        return self.get_indexer(indexer_id)

    def delete_indexer(self, indexer_id: str) -> bool:
        """Deletes an indexer by ID."""
        with self._lock:
            cur = self.conn.execute(
                "DELETE FROM indexers WHERE id = ?", (str(indexer_id),)
            )
            self.conn.commit()
            return cur.rowcount > 0

    # Using SQLite rowid as integer ID for Lidarr compatibility
    # (stable: the app never VACUUMs and backups use the sqlite backup API)
    def get_indexer_by_rowid(self, rowid: int) -> Optional[dict[str, Any]]:
        """Retrieves a single indexer by SQLite rowid."""
        with self.reader() as conn:
            cur = conn.execute(
                "SELECT rowid, * FROM indexers WHERE rowid = ?", (int(rowid),)
            )
            row = cur.fetchone()
            if not row:
                return None
            res = dict(row)
            res["enabled"] = bool(res.get("enabled", 1))
            res["priority"] = int(res.get("priority", 1))
            return res

    def get_indexer_rowid(self, indexer_id: str) -> Optional[int]:
        """Returns the SQLite rowid for an indexer by its UUID id."""
        with self.reader() as conn:
            cur = conn.execute(
                "SELECT rowid FROM indexers WHERE id = ?", (str(indexer_id),)
            )
            row = cur.fetchone()
            return int(row[0]) if row else None

    def list_indexers_with_rowid(self, enabled_only: bool = False) -> list[dict[str, Any]]:
        """Lists indexers with rowid included, ordered by priority ASC, created_at ASC."""
        with self.reader() as conn:
            if enabled_only:
                cur = conn.execute(
                    "SELECT rowid, * FROM indexers WHERE enabled = 1 ORDER BY priority ASC, created_at ASC"
                )
            else:
                cur = conn.execute(
                    "SELECT rowid, * FROM indexers ORDER BY priority ASC, created_at ASC"
                )
            rows = [dict(r) for r in cur.fetchall()]
        for r in rows:
            r["enabled"] = bool(r.get("enabled", 1))
            r["priority"] = int(r.get("priority", 1))
        return rows

    def delete_indexer_by_rowid(self, rowid: int) -> bool:
        """Deletes an indexer by SQLite rowid."""
        with self._lock:
            cur = self.conn.execute(
                "DELETE FROM indexers WHERE rowid = ?", (int(rowid),)
            )
            self.conn.commit()
            return cur.rowcount > 0

    # -------------------------------------------------------------------------
    # Active Downloads CRUD
    # -------------------------------------------------------------------------

    def _map_active_download(self, row: sqlite3.Row) -> dict[str, Any]:
        res = dict(row)
        res["progress"] = float(res.get("progress") or 0.0)
        res["size_bytes"] = int(res.get("size_bytes") or 0)
        res["track_id"] = res.get("track_id")
        res["album_id"] = res.get("album_id")
        res["unmatched_files"] = self._parse_unmatched_files(res.get("unmatched_files"))
        res["placed_files"], res["placed_mode"] = self._parse_placed_files(res.get("placed_files"))
        res["cleanup_attempts"] = int(res.get("cleanup_attempts") or 0)
        res["hidden_from_queue"] = bool(res.get("hidden_from_queue"))
        res["selected_files"] = self._parse_selected_files(res.get("selected_files"))
        return res

    @staticmethod
    def _parse_selected_files(raw: Any) -> Optional[list[dict[str, Any]]]:
        """The persisted JSON list of selected files {file_index, path}; missing or corrupt reads as None."""
        if not raw:
            return None
        if isinstance(raw, list):
            return raw
        try:
            data = json.loads(raw)
        except (TypeError, ValueError) as exc:
            logger.warning("Ignoring corrupt selected_files value: %s", type(exc).__name__)
            return None
        return data if isinstance(data, list) else None

    @staticmethod
    def _parse_unmatched_files(raw: Any) -> list[str]:
        """The persisted JSON list of held file paths; a missing or corrupt value reads as an empty list."""
        if not raw:
            return []
        if isinstance(raw, list):
            return [str(p) for p in raw]
        try:
            data = json.loads(raw)
        except (TypeError, ValueError) as exc:
            logger.warning("Ignoring corrupt unmatched_files value: %s", type(exc).__name__)
            return []
        return [str(p) for p in data] if isinstance(data, list) else []

    @staticmethod
    def _parse_placed_files(raw: Any) -> tuple[list[str], Optional[str]]:
        """The persisted placed-files record ``{"mode": ..., "files": [...]}``; missing or corrupt reads as ([], None)."""
        if not raw:
            return [], None
        try:
            data = json.loads(raw) if isinstance(raw, str) else raw
        except (TypeError, ValueError) as exc:
            logger.warning("Ignoring corrupt placed_files value: %s", type(exc).__name__)
            return [], None
        if not isinstance(data, dict) or not isinstance(data.get("files"), list):
            return [], None
        mode = data.get("mode")
        return [str(p) for p in data["files"]], str(mode) if mode else None

    def set_download_unmatched_files(self, download_id: str, paths: list[str]) -> bool:
        """Persists the files a native download is holding for manual import (an empty list clears them)."""
        value = json.dumps([str(p) for p in paths]) if paths else None
        with self._lock:
            cur = self.conn.execute(
                "UPDATE active_downloads SET unmatched_files = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (value, str(download_id)),
            )
            self.conn.commit()
            return cur.rowcount > 0

    def set_download_placed_files(self, download_id: str, paths: list[str], mode: Optional[str] = None) -> bool:
        """Records the library files an import placed for a download and the import mode used (seed-cleanup safety gate)."""
        value = json.dumps({"mode": mode, "files": [str(p) for p in paths]}) if paths else None
        with self._lock:
            cur = self.conn.execute(
                "UPDATE active_downloads SET placed_files = ? WHERE id = ?", (value, str(download_id))
            )
            self.conn.commit()
            return cur.rowcount > 0

    def add_download_placed_files(self, download_id: str, paths: list[str], mode: Optional[str] = None) -> bool:
        """Appends to a download's placed-file record (manual import commits in batches); no duplicates.

        A ``move`` anywhere makes the whole record ``move``; an unknown mode on either side leaves it unknown; a
        hardlink/copy mix is recorded as ``hardlink`` (the stricter check).
        """
        row = self.get_active_download(download_id)
        if row is None:
            return False
        merged = list(dict.fromkeys([*row.get("placed_files", []), *[str(p) for p in paths]]))
        old_mode = row.get("placed_mode") if row.get("placed_files") else mode
        if "move" in (old_mode, mode):
            new_mode: Optional[str] = "move"
        elif old_mode and mode:
            new_mode = old_mode if old_mode == mode else "hardlink"  # strictest of the two safe modes
        else:
            new_mode = None
        return self.set_download_placed_files(download_id, merged, new_mode)

    def record_cleanup_result(self, download_id: str, attempts: int, error: Optional[str]) -> None:
        """Stores the seed-cleanup retry counter and last error for a download (``attempts=0, error=None`` resets)."""
        with self._lock:
            self.conn.execute(
                "UPDATE active_downloads SET cleanup_attempts = ?, cleanup_error = ? WHERE id = ?",
                (int(attempts), error, str(download_id)),
            )
            self.conn.commit()

    def get_active_download_by_hash(self, download_hash: str) -> Optional[dict[str, Any]]:
        """Newest download row (any status) whose client hash matches, case-insensitively."""
        with self.reader() as conn:
            row = conn.execute(
                """
                SELECT d.*, c.name AS client_name, c.driver_type AS client_driver_type
                FROM active_downloads d
                LEFT JOIN download_clients c ON d.client_id = c.id
                WHERE lower(d.download_hash) = ?
                ORDER BY d.created_at DESC LIMIT 1
                """,
                (str(download_hash).lower(),),
            ).fetchone()
            return self._map_active_download(row) if row else None

    def list_unfinished_downloads_by_hash(
        self, download_hash: str, exclude_id: Optional[str] = None
    ) -> list[dict[str, Any]]:
        """Downloads sharing this torrent hash whose status is neither 'imported' nor 'failed'."""
        if not download_hash:
            return []
        with self.reader() as conn:
            if exclude_id:
                cur = conn.execute(
                    """
                    SELECT d.*, c.name AS client_name, c.driver_type AS client_driver_type
                    FROM active_downloads d
                    LEFT JOIN download_clients c ON d.client_id = c.id
                    WHERE lower(d.download_hash) = ?
                      AND lower(d.status) NOT IN ('imported', 'failed')
                      AND d.id != ?
                    ORDER BY d.created_at DESC
                    """,
                    (str(download_hash).lower(), str(exclude_id)),
                )
            else:
                cur = conn.execute(
                    """
                    SELECT d.*, c.name AS client_name, c.driver_type AS client_driver_type
                    FROM active_downloads d
                    LEFT JOIN download_clients c ON d.client_id = c.id
                    WHERE lower(d.download_hash) = ?
                      AND lower(d.status) NOT IN ('imported', 'failed')
                    ORDER BY d.created_at DESC
                    """,
                    (str(download_hash).lower(),),
                )
            return [self._map_active_download(r) for r in cur.fetchall()]

    def history_has_hash(self, download_hash: str) -> bool:
        """True when ``download_history`` knows a release with this torrent hash (import history match)."""
        with self.reader() as conn:
            row = conn.execute(
                "SELECT 1 FROM download_history WHERE lower(info_hash) = ? LIMIT 1", (str(download_hash).lower(),)
            ).fetchone()
        return row is not None

    def create_active_download(
        self, download: Union[dict[str, Any], ActiveDownload]
    ) -> dict[str, Any]:
        """Creates or updates an active download record."""
        d = download.to_dict() if isinstance(download, ActiveDownload) else dict(download)
        did = str(d.get("id") or "")
        req_id = d.get("request_id")
        client_id = str(d.get("client_id") or "")
        download_hash = d.get("download_hash")
        title = str(d.get("title") or "")
        artist = str(d.get("artist") or "")
        item_type = str(d.get("item_type") or "track")
        status = str(d.get("status") or "queued")
        progress = float(d.get("progress") or 0.0)
        size_bytes = int(d.get("size_bytes") or 0)
        source_path = d.get("source_path")
        target_path = d.get("target_path")
        error_message = d.get("error_message")
        track_id = d.get("track_id")
        album_id = d.get("album_id")
        selected_files = d.get("selected_files")
        if isinstance(selected_files, list):
            selected_files = json.dumps(selected_files)
        elif selected_files is not None:
            selected_files = str(selected_files)

        with self._lock:
            if not track_id and not album_id and req_id:
                req_row = self.conn.execute(
                    "SELECT catalog_track_id, catalog_album_id FROM music_requests WHERE id = ?",
                    (str(req_id),),
                ).fetchone()
                if req_row:
                    t_row = None
                    if req_row["catalog_track_id"]:
                        t_row = self.conn.execute(
                            "SELECT id, album_id FROM library_tracks WHERE id = ?",
                            (str(req_row["catalog_track_id"]),),
                        ).fetchone()
                        if t_row:
                            track_id = t_row["id"]
                    for cand_album_id in (
                        req_row["catalog_album_id"],
                        t_row["album_id"] if t_row else None,
                    ):
                        if cand_album_id:
                            a_row = self.conn.execute(
                                "SELECT id FROM library_albums WHERE id = ?",
                                (str(cand_album_id),),
                            ).fetchone()
                            if a_row:
                                album_id = a_row["id"]
                                break

            self.conn.execute(
                """
                INSERT INTO active_downloads (
                    id, request_id, client_id, download_hash, title, artist,
                    item_type, status, progress, size_bytes, source_path,
                    target_path, error_message, track_id, album_id, selected_files, updated_at, progress_updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                ON CONFLICT(id) DO UPDATE SET
                    request_id = excluded.request_id,
                    client_id = excluded.client_id,
                    download_hash = excluded.download_hash,
                    title = excluded.title,
                    artist = excluded.artist,
                    item_type = excluded.item_type,
                    status = excluded.status,
                    progress = excluded.progress,
                    size_bytes = excluded.size_bytes,
                    source_path = excluded.source_path,
                    target_path = excluded.target_path,
                    error_message = excluded.error_message,
                    track_id = excluded.track_id,
                    album_id = excluded.album_id,
                    selected_files = excluded.selected_files,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (
                    did,
                    req_id,
                    client_id,
                    download_hash,
                    title,
                    artist,
                    item_type,
                    status,
                    progress,
                    size_bytes,
                    source_path,
                    target_path,
                    error_message,
                    track_id,
                    album_id,
                    selected_files,
                ),
            )
            self.conn.commit()
        return self.get_active_download(did) or {}

    def get_active_download(self, download_id: str) -> Optional[dict[str, Any]]:
        """Retrieves active download by ID with client details joined."""
        with self.reader() as conn:
            cur = conn.execute(
                """
                SELECT d.*, c.name AS client_name, c.driver_type AS client_driver_type
                FROM active_downloads d
                LEFT JOIN download_clients c ON d.client_id = c.id
                WHERE d.id = ?
                """,
                (str(download_id),),
            )
            row = cur.fetchone()
            if not row:
                return None
            return self._map_active_download(row)

    def list_active_downloads(
        self, statuses: Optional[list[str]] = None
    ) -> list[dict[str, Any]]:
        """Lists active downloads, optionally filtered by a list of statuses."""
        with self.reader() as conn:
            if statuses:
                placeholders = ", ".join(["?"] * len(statuses))
                cur = conn.execute(
                    f"""
                    SELECT d.*, c.name AS client_name, c.driver_type AS client_driver_type
                    FROM active_downloads d
                    LEFT JOIN download_clients c ON d.client_id = c.id
                    WHERE d.status IN ({placeholders})
                    ORDER BY d.created_at DESC
                    """,
                    [str(s).lower() for s in statuses],
                )
            else:
                cur = conn.execute(
                    """
                    SELECT d.*, c.name AS client_name, c.driver_type AS client_driver_type
                    FROM active_downloads d
                    LEFT JOIN download_clients c ON d.client_id = c.id
                    ORDER BY d.created_at DESC
                    """
                )
            return [self._map_active_download(r) for r in cur.fetchall()]

    def update_download_progress(
        self, download_id: str, progress: float, size_bytes: Optional[int] = None
    ) -> bool:
        """Updates download progress and optional size."""
        with self._lock:
            if size_bytes is not None:
                cur = self.conn.execute(
                    """
                    UPDATE active_downloads
                    SET progress_updated_at = CASE WHEN progress <> ? OR progress_updated_at IS NULL
                                                   THEN CURRENT_TIMESTAMP ELSE progress_updated_at END,
                        progress = ?, size_bytes = ?, updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    (float(progress), float(progress), int(size_bytes), str(download_id)),
                )
            else:
                cur = self.conn.execute(
                    """
                    UPDATE active_downloads
                    SET progress_updated_at = CASE WHEN progress <> ? OR progress_updated_at IS NULL
                                                   THEN CURRENT_TIMESTAMP ELSE progress_updated_at END,
                        progress = ?, updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    (float(progress), float(progress), str(download_id)),
                )
            self.conn.commit()
            return cur.rowcount > 0

    def set_download_remote_state(self, download_id: str, state: Optional[str]) -> None:
        """Stores the remote peer-side transfer state (Soulseek); writes only when the value changed."""
        with self._lock:
            self.conn.execute(
                "UPDATE active_downloads SET remote_state = ? WHERE id = ? AND remote_state IS NOT ?",
                (state, str(download_id), state),
            )
            self.conn.commit()

    def update_download_status(
        self,
        download_id: str,
        status: str,
        error_message: Optional[str] = None,
        source_path: Optional[str] = None,
        target_path: Optional[str] = None,
        credit_slskd: bool = True,
        record_history: bool = True,
    ) -> bool:
        """Updates status and paths / error for an active download."""
        new_status = str(status).lower()
        updates = [
            "status = ?",
            "updated_at = CURRENT_TIMESTAMP",
            # A status change restarts the stall clock (e.g. queued -> downloading).
            "progress_updated_at = CASE WHEN status <> ? THEN CURRENT_TIMESTAMP ELSE progress_updated_at END",
        ]
        params: list[Any] = [new_status, new_status]
        if error_message is not None:
            updates.append("error_message = ?")
            params.append(error_message)
        if source_path is not None:
            updates.append("source_path = ?")
            params.append(source_path)
        if target_path is not None:
            updates.append("target_path = ?")
            params.append(target_path)

        params.append(str(download_id))
        query = f"UPDATE active_downloads SET {', '.join(updates)} WHERE id = ?"
        with self._lock:
            previous = self.conn.execute(
                "SELECT status, download_hash, track_id, request_id FROM active_downloads WHERE id = ?",
                (str(download_id),),
            ).fetchone()
            cur = self.conn.execute(query, params)
            changed = cur.rowcount > 0
            if changed and new_status == "imported" and credit_slskd and previous is not None:
                self._clear_slskd_state_on_import(
                    previous["download_hash"] or "",
                    previous["track_id"],
                    previous["request_id"],
                    record_success=previous["status"] != "imported",
                )
            self.conn.commit()
            # Every terminal transition lands in the append-only history exactly once, whichever worker path made it.
            if (
                changed
                and record_history
                and previous is not None
                and previous["status"] != new_status
                and new_status in ("failed", "imported", "warning")
            ):
                event = "held" if new_status == "warning" else new_status
                try:
                    self.record_download_event(
                        event,
                        download_id=str(download_id),
                        message=error_message,
                    )
                except sqlite3.Error as exc:
                    logger.warning("Failed to record download history for %s: %s", download_id, type(exc).__name__)
                if new_status == "failed":
                    self.record_download_item_event(
                        "download_failed", str(download_id), message=error_message or "", count_failures=True
                    )
            return changed

    def delete_active_download(self, download_id: str) -> bool:
        """Deletes an active download entry."""
        with self._lock:
            cur = self.conn.execute(
                "DELETE FROM active_downloads WHERE id = ?", (str(download_id),)
            )
            self.conn.commit()
            return cur.rowcount > 0

    def hide_active_download_from_queue(self, download_id: str) -> bool:
        """Hides a download from the queue while keeping its row (seed snapshot, placed files) for seed cleanup."""
        with self._lock:
            cur = self.conn.execute(
                "UPDATE active_downloads SET hidden_from_queue = 1, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (str(download_id),),
            )
            self.conn.commit()
            return cur.rowcount > 0

    # -------------------------------------------------------------------------
    # Download Blocklist CRUD
    # -------------------------------------------------------------------------

    def add_to_blocklist(
        self,
        source_title: str,
        artist: Optional[str] = None,
        album: Optional[str] = None,
        release_guid: Optional[str] = None,
        info_hash: Optional[str] = None,
        protocol: Optional[str] = None,
        indexer: Optional[str] = None,
        reason: Optional[str] = None,
        download_id: Optional[str] = None,
        track_id: Optional[str] = None,
        album_id: Optional[str] = None,
        scope: str = "release",
    ) -> dict[str, Any]:
        """Adds a release to the persistent download blocklist.

        ``download_id`` (the download the release came from) lets the ``blocklisted`` item event name the item;
        ``track_id`` / ``album_id`` name it directly when the download is gone (the download wins when it resolves).
        ``scope`` must be ``'release'`` (matched by hash, guid, or title) or ``'peer'`` (matched by hash or guid only).
        """
        if scope not in {"release", "peer"}:
            raise ValueError(f"Invalid blocklist scope: {scope!r}")
        item_id = f"bl-{uuid.uuid4().hex[:12]}"
        clean_hash = info_hash.strip().lower() if info_hash else None
        clean_guid = release_guid.strip() if release_guid else None
        with self._lock:
            self.conn.execute(
                """
                INSERT INTO download_blocklist (
                    id, source_title, artist, album, release_guid, info_hash,
                    protocol, indexer, reason, scope, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                """,
                (
                    item_id,
                    str(source_title).strip(),
                    str(artist).strip() if artist else None,
                    str(album).strip() if album else None,
                    clean_guid,
                    clean_hash,
                    str(protocol).strip().lower() if protocol else None,
                    str(indexer).strip() if indexer else None,
                    str(reason).strip() if reason else None,
                    scope,
                ),
            )
            self.conn.commit()
        item = self.get_blocklist_item(item_id)
        if item is None:
            raise RuntimeError(f"Failed to retrieve blocklist item {item_id}")
        try:
            self.record_download_event(
                "blocklisted",
                artist=item.get("artist"),
                album=item.get("album"),
                title=item.get("album") or item.get("source_title"),
                release_title=item.get("source_title"),
                indexer=item.get("indexer"),
                protocol=item.get("protocol"),
                info_hash=item.get("info_hash"),
                release_guid=item.get("release_guid"),
                message=item.get("reason"),
            )
        except sqlite3.Error as exc:
            logger.warning("Failed to record blocklist history event: %s", type(exc).__name__)
        details = {
            "release": item.get("source_title"), "reason": item.get("reason"), "indexer": item.get("indexer"),
            "protocol": item.get("protocol"), "info_hash": item.get("info_hash"),
            "release_guid": item.get("release_guid"),
        }
        message = f"Blocklisted '{item.get('source_title')}'"
        recorded = (
            self.record_download_item_event("blocklisted", download_id, message=message, details=details)
            if download_id else None
        )
        if recorded is None:
            try:
                ids = self.find_library_ids_by_name(item.get("artist"), item.get("album"))
                target_album = album_id or ids["album_id"]
                if track_id or target_album or ids["artist_id"]:
                    self.record_item_event(
                        "blocklisted", track_id=track_id, album_id=target_album, artist_id=ids["artist_id"],
                        message=message, details=details,
                    )
            except sqlite3.Error:
                logger.exception("Could not record the blocklisted item event")
        return item

    def get_blocklist_item(self, blocklist_id: str) -> Optional[dict[str, Any]]:
        """Retrieves a single blocklist entry by ID."""
        with self.reader() as conn:
            cur = conn.execute(
                "SELECT * FROM download_blocklist WHERE id = ?",
                (str(blocklist_id),),
            )
            row = cur.fetchone()
            return dict(row) if row else None

    def find_blocklist_entry(
        self,
        release_title: Optional[str] = None,
        release_guid: Optional[str] = None,
        info_hash: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        """The blocklist row matching a release by info_hash (case-insensitive), guid, exact title, then cleaned title."""
        cols = "id, source_title, reason, indexer, scope, created_at"
        with self.reader() as conn:
            if info_hash:
                row = conn.execute(
                    f"SELECT {cols} FROM download_blocklist WHERE LOWER(info_hash) = LOWER(?) LIMIT 1",
                    (str(info_hash).strip(),),
                ).fetchone()
                if row:
                    return dict(row)

            if release_guid:
                row = conn.execute(
                    f"SELECT {cols} FROM download_blocklist WHERE release_guid = ? LIMIT 1",
                    (str(release_guid).strip(),),
                ).fetchone()
                if row:
                    return dict(row)

            if release_title:
                clean_rt = str(release_title).strip()
                row = conn.execute(
                    f"SELECT {cols} FROM download_blocklist WHERE scope = 'release' AND LOWER(source_title) = LOWER(?) LIMIT 1",
                    (clean_rt,),
                ).fetchone()
                if row:
                    return dict(row)

                target_clean = clean_library_name(clean_rt)
                if target_clean:
                    for cand in conn.execute(
                        f"SELECT {cols} FROM download_blocklist WHERE scope = 'release' AND source_title IS NOT NULL"
                    ).fetchall():
                        if clean_library_name(cand["source_title"] or "") == target_clean:
                            return dict(cand)
        return None

    def is_blocklisted(
        self,
        release_title: Optional[str] = None,
        release_guid: Optional[str] = None,
        info_hash: Optional[str] = None,
    ) -> bool:
        """Checks if a release matches blocklist by info_hash (case-insensitive), guid, or title."""
        return self.find_blocklist_entry(release_title, release_guid, info_hash) is not None

    def find_active_download_by_release(self, title: str, info_hash: Optional[str]) -> Optional[dict[str, Any]]:
        """A live (not failed/imported) download of this release: same hash (case-insensitive), else same title."""
        with self.reader() as conn:
            row = None
            if info_hash:
                row = conn.execute(
                    "SELECT id, title, status FROM active_downloads WHERE status NOT IN ('failed', 'imported') "
                    "AND LOWER(download_hash) = LOWER(?) LIMIT 1",
                    (str(info_hash).strip(),),
                ).fetchone()
            if row is None and title:
                row = conn.execute(
                    "SELECT id, title, status FROM active_downloads WHERE status NOT IN ('failed', 'imported') "
                    "AND LOWER(title) = LOWER(?) LIMIT 1",
                    (str(title).strip(),),
                ).fetchone()
        return dict(row) if row else None

    def find_pending_release(self, title: str) -> Optional[dict[str, Any]]:
        """The delay-profile hold on a release with this title, if any (``release_at`` is when it will be grabbed)."""
        if not title:
            return None
        with self.reader() as conn:
            row = conn.execute(
                "SELECT id, release_at, reason FROM pending_releases WHERE LOWER(title) = LOWER(?) "
                "ORDER BY release_at LIMIT 1",
                (str(title).strip(),),
            ).fetchone()
        return dict(row) if row else None

    def list_blocklist(self, limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
        """Returns paginated download blocklist items ordered by created_at DESC."""
        with self.reader() as conn:
            cur = conn.execute(
                "SELECT * FROM download_blocklist ORDER BY created_at DESC LIMIT ? OFFSET ?",
                (int(limit), int(offset)),
            )
            return [dict(r) for r in cur.fetchall()]

    def remove_from_blocklist(self, blocklist_id: str) -> bool:
        """Removes a download blocklist entry by ID, clearing any Soulseek peer strike for it."""
        with self._lock:
            row = self.conn.execute(
                "SELECT release_guid, info_hash FROM download_blocklist WHERE id = ?",
                (str(blocklist_id),),
            ).fetchone()
            cur = self.conn.execute(
                "DELETE FROM download_blocklist WHERE id = ?",
                (str(blocklist_id),),
            )
            if cur.rowcount > 0 and row is not None:
                guid = row["release_guid"] or ""
                ihash = row["info_hash"] or ""
                key = guid if "::" in guid else (ihash if "::" in ihash else "")
                if key:
                    user = key.split("::", 1)[0]
                    self.conn.execute(
                        "DELETE FROM slskd_peer_strikes WHERE strike_key IN (?, ?)",
                        (_slskd_key(key), _slskd_key(f"{user}::")),
                    )
            self.conn.commit()
            return cur.rowcount > 0

    # -------------------------------------------------------------------------
    # Soulseek Peer Strikes & Cooldowns
    # -------------------------------------------------------------------------

    @staticmethod
    def slskd_strike_username(release_id: str) -> Optional[str]:
        """Extracts the Soulseek username before the first '::' in a release ID, or None if absent/empty."""
        if not release_id or "::" not in release_id:
            return None
        user = release_id.split("::", 1)[0].strip()
        return user or None

    def _clear_slskd_state_on_import(
        self,
        download_hash: str,
        track_id: Optional[str],
        request_id: Optional[str] = None,
        *,
        record_success: bool,
    ) -> None:
        """Clears file/user strikes and pinned sources on import and credits user reliability."""
        user: Optional[str] = None
        if "::" in download_hash:
            key = _slskd_key(download_hash)
            user = self.slskd_strike_username(download_hash)
            if user:
                self.conn.execute(
                    "DELETE FROM slskd_peer_strikes WHERE strike_key IN (?, ?)",
                    (key, _slskd_key(f"{user}::")),
                )
            else:
                self.conn.execute(
                    "DELETE FROM slskd_peer_strikes WHERE strike_key = ?",
                    (key,),
                )
            self.conn.execute(
                "DELETE FROM slskd_pinned_sources WHERE release_id = ?",
                (download_hash,),
            )
        if track_id:
            self.conn.execute(
                "DELETE FROM slskd_pinned_sources WHERE track_id = ?",
                (track_id,),
            )
        if request_id:
            self.conn.execute(
                "DELETE FROM slskd_pinned_sources WHERE request_id = ?",
                (request_id,),
            )
        if user and record_success:
            self.record_slskd_success(user)

    def record_slskd_strike(
        self,
        release_id: str,
        reason: str,
        *,
        limit: Optional[int] = None,
        cooldowns_minutes: tuple[int, ...] = SLSKD_LADDER_MINUTES,
        window_days: int = 30,
    ) -> dict[str, Any]:
        """Records a Soulseek transfer strike for a release key and computes its next cooldown."""
        now = datetime.now(timezone.utc)
        now_str = now.strftime("%Y-%m-%d %H:%M:%S")
        cutoff = now - timedelta(days=window_days)
        strike_key = _slskd_key(release_id)
        username = self.slskd_strike_username(release_id) or ""

        with self._lock:
            self.conn.execute(
                "DELETE FROM slskd_peer_strikes WHERE retry_after < CURRENT_TIMESTAMP AND last_strike_at < datetime('now', ?)",
                (f"-{window_days} days",),
            )
            row = self.conn.execute(
                "SELECT strikes, last_strike_at FROM slskd_peer_strikes WHERE strike_key = ?",
                (strike_key,),
            ).fetchone()
            prev_strikes = 0
            reset_window = False
            if row is not None:
                prev_strikes = int(row["strikes"] or 0)
                last_raw = row["last_strike_at"]
                if last_raw:
                    last_dt = _parse_utc_ts(last_raw)
                    if last_dt is None or last_dt < cutoff:
                        prev_strikes = 0
                        reset_window = True

            strikes = prev_strikes + 1
            cooldown_min = _ladder_cooldown_minutes(strikes, cooldowns_minutes)
            retry_after_str = (now + timedelta(minutes=cooldown_min)).strftime("%Y-%m-%d %H:%M:%S")

            self.conn.execute(
                """
                INSERT INTO slskd_peer_strikes (
                    strike_key, username, strikes, last_reason,
                    first_strike_at, last_strike_at, retry_after
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(strike_key) DO UPDATE SET
                    username = excluded.username,
                    strikes = excluded.strikes,
                    last_reason = excluded.last_reason,
                    first_strike_at = CASE
                        WHEN ? THEN excluded.first_strike_at
                        ELSE slskd_peer_strikes.first_strike_at
                    END,
                    last_strike_at = excluded.last_strike_at,
                    retry_after = excluded.retry_after
                """,
                (
                    strike_key,
                    username,
                    strikes,
                    reason,
                    now_str,
                    now_str,
                    retry_after_str,
                    1 if reset_window else 0,
                ),
            )
            self.conn.commit()

        return {
            "strikes": strikes,
            "limit": limit,
            "final": (limit is not None) and (strikes >= limit),
            "retry_after": retry_after_str,
            "cooldown_minutes": cooldown_min,
        }

    def record_slskd_user_strike(
        self,
        username: str,
        reason: str,
        *,
        cooldowns_minutes: tuple[int, ...] = SLSKD_LADDER_MINUTES,
        window_days: int = 30,
    ) -> dict[str, Any]:
        """Records a peer-wide strike on ``<username>::`` climbing the cooldown ladder."""
        return self.record_slskd_strike(
            f"{username.strip().lower()}::",
            reason,
            limit=None,
            cooldowns_minutes=cooldowns_minutes,
            window_days=window_days,
        )

    def slskd_cooldown(self, release_id: str) -> Optional[dict[str, Any]]:
        """Returns active cooldown info for the release key or peer key (release key wins), else None."""
        key = _slskd_key(release_id)
        username = self.slskd_strike_username(key)
        with self.reader() as conn:
            if username:
                peer_key = _slskd_key(f"{username}::")
                row = conn.execute(
                    """
                    SELECT last_reason, strikes, retry_after
                    FROM slskd_peer_strikes
                    WHERE strike_key IN (?, ?)
                      AND retry_after IS NOT NULL
                      AND retry_after > CURRENT_TIMESTAMP
                    ORDER BY CASE WHEN strike_key = ? THEN 0 ELSE 1 END
                    LIMIT 1
                    """,
                    (key, peer_key, key),
                ).fetchone()
            else:
                row = conn.execute(
                    """
                    SELECT last_reason, strikes, retry_after
                    FROM slskd_peer_strikes
                    WHERE strike_key = ?
                      AND retry_after IS NOT NULL
                      AND retry_after > CURRENT_TIMESTAMP
                    LIMIT 1
                    """,
                    (key,),
                ).fetchone()
        if row is None:
            return None
        return {
            "reason": row["last_reason"],
            "strikes": int(row["strikes"] or 0),
            "retry_after": row["retry_after"],
        }

    def clear_slskd_strikes(self, release_id: str) -> None:
        """Deletes the strike row for a release key after a successful transfer."""
        with self._lock:
            self.conn.execute(
                "DELETE FROM slskd_peer_strikes WHERE strike_key = ?",
                (_slskd_key(release_id),),
            )
            self.conn.commit()

    # -------------------------------------------------------------------------
    # Soulseek User Reliability Stats
    # -------------------------------------------------------------------------

    def _bump_slskd_user_stat(
        self,
        username: str,
        *,
        attempt_delta: int = 0,
        success_delta: int = 0,
    ) -> None:
        key = (username or "").strip().lower()
        if not key:
            return
        now = datetime.now(timezone.utc)
        now_str = now.strftime("%Y-%m-%d %H:%M:%S")
        cutoff = now - timedelta(days=_SLSKD_RELIABILITY_WINDOW_DAYS)

        with self._lock:
            row = self.conn.execute(
                "SELECT attempts, successes, window_started_at FROM slskd_user_stats WHERE username_lower = ?",
                (key,),
            ).fetchone()
            if row is None:
                attempts = attempt_delta
                successes = success_delta
                window_started_at = now_str
            else:
                win_dt = _parse_utc_ts(row["window_started_at"])
                if win_dt is None or win_dt < cutoff:
                    attempts = attempt_delta
                    successes = success_delta
                    window_started_at = now_str
                else:
                    attempts = int(row["attempts"] or 0) + attempt_delta
                    successes = int(row["successes"] or 0) + success_delta
                    window_started_at = str(row["window_started_at"])

            self.conn.execute(
                """
                INSERT INTO slskd_user_stats (username_lower, attempts, successes, window_started_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(username_lower) DO UPDATE SET
                    attempts = excluded.attempts,
                    successes = excluded.successes,
                    window_started_at = excluded.window_started_at
                """,
                (key, attempts, successes, window_started_at),
            )
            self.conn.commit()

    def record_slskd_attempt(self, username: str) -> None:
        """Increments a Soulseek user's attempt count in the rolling 30-day window."""
        self._bump_slskd_user_stat(username, attempt_delta=1)

    def record_slskd_success(self, username: str) -> None:
        """Increments a Soulseek user's success count in the rolling 30-day window."""
        self._bump_slskd_user_stat(username, success_delta=1)

    def slskd_user_reliability(self, username: str) -> dict[str, int]:
        """Returns ``{"attempts", "successes"}`` for a Soulseek user within the current 30-day window."""
        key = (username or "").strip().lower()
        if not key:
            return {"attempts": 0, "successes": 0}
        cutoff = datetime.now(timezone.utc) - timedelta(days=_SLSKD_RELIABILITY_WINDOW_DAYS)
        with self.reader() as conn:
            row = conn.execute(
                "SELECT attempts, successes, window_started_at FROM slskd_user_stats WHERE username_lower = ?",
                (key,),
            ).fetchone()
        if row is None:
            return {"attempts": 0, "successes": 0}
        win_dt = _parse_utc_ts(row["window_started_at"])
        if win_dt is None or win_dt < cutoff:
            return {"attempts": 0, "successes": 0}
        return {
            "attempts": int(row["attempts"] or 0),
            "successes": int(row["successes"] or 0),
        }

    # -------------------------------------------------------------------------
    # Soulseek Pinned Rare-File Sources
    # -------------------------------------------------------------------------

    def pin_slskd_source(
        self,
        *,
        release_id: str,
        track_id: Optional[str] = None,
        album_id: Optional[str] = None,
        request_id: Optional[str] = None,
        username: str,
        filename: str,
        size_bytes: int = 0,
        title: str,
        artist: Optional[str] = None,
        quality: Optional[str] = None,
        score: int = 0,
    ) -> None:
        """Upserts a pinned rare-file Soulseek source, preserving strikes and cooldown on conflict."""
        with self._lock:
            self.conn.execute(
                """
                INSERT INTO slskd_pinned_sources (
                    release_id, track_id, album_id, request_id,
                    username, filename, size_bytes, title, artist, quality, score
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(release_id) DO UPDATE SET
                    track_id = COALESCE(excluded.track_id, slskd_pinned_sources.track_id),
                    album_id = COALESCE(excluded.album_id, slskd_pinned_sources.album_id),
                    request_id = COALESCE(excluded.request_id, slskd_pinned_sources.request_id),
                    username = excluded.username,
                    filename = excluded.filename,
                    size_bytes = excluded.size_bytes,
                    title = excluded.title,
                    artist = excluded.artist,
                    quality = excluded.quality,
                    score = excluded.score
                """,
                (
                    release_id,
                    track_id,
                    album_id,
                    request_id,
                    username,
                    filename,
                    int(size_bytes),
                    title,
                    artist,
                    quality,
                    int(score),
                ),
            )
            self.conn.commit()

    def get_slskd_pin(self, release_id: str) -> Optional[dict[str, Any]]:
        """Returns a pinned Soulseek source by release ID, or None."""
        with self.reader() as conn:
            row = conn.execute(
                "SELECT * FROM slskd_pinned_sources WHERE release_id = ?",
                (release_id,),
            ).fetchone()
        return dict(row) if row is not None else None

    def list_due_slskd_pins(self, limit: int = 20) -> list[dict[str, Any]]:
        """Returns pinned Soulseek sources ready to retry, oldest last_tried_at first."""
        with self.reader() as conn:
            rows = conn.execute(
                """
                SELECT *
                FROM slskd_pinned_sources
                WHERE retry_after IS NULL OR retry_after <= CURRENT_TIMESTAMP
                ORDER BY CASE WHEN last_tried_at IS NULL THEN 0 ELSE 1 END,
                         last_tried_at ASC,
                         created_at ASC
                LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
        return [dict(r) for r in rows]

    def strike_slskd_pin(
        self,
        release_id: str,
        cooldowns_minutes: tuple[int, ...] = SLSKD_LADDER_MINUTES,
    ) -> dict[str, Any]:
        """Increments a pinned source's strike count and schedules its next retry on the ladder."""
        now = datetime.now(timezone.utc)
        now_str = now.strftime("%Y-%m-%d %H:%M:%S")
        with self._lock:
            row = self.conn.execute(
                "SELECT strikes FROM slskd_pinned_sources WHERE release_id = ?",
                (release_id,),
            ).fetchone()
            if row is None:
                logger.debug("strike_slskd_pin called for absent release_id=%s", release_id)
                return {
                    "release_id": release_id,
                    "strikes": 0,
                    "retry_after": None,
                    "last_tried_at": None,
                    "cooldown_minutes": 0,
                }
            strikes = int(row["strikes"] or 0) + 1
            cooldown_min = _ladder_cooldown_minutes(strikes, cooldowns_minutes)
            retry_after_str = (now + timedelta(minutes=cooldown_min)).strftime("%Y-%m-%d %H:%M:%S")
            self.conn.execute(
                """
                UPDATE slskd_pinned_sources
                SET strikes = ?, retry_after = ?, last_tried_at = ?
                WHERE release_id = ?
                """,
                (strikes, retry_after_str, now_str, release_id),
            )
            self.conn.commit()
        return {
            "release_id": release_id,
            "strikes": strikes,
            "retry_after": retry_after_str,
            "last_tried_at": now_str,
            "cooldown_minutes": cooldown_min,
        }

    def stamp_slskd_pin_tried(self, release_id: str) -> bool:
        """Stamps a pinned Soulseek source's last_tried_at to now (UTC) so sweeps rotate fairly."""
        now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        with self._lock:
            cur = self.conn.execute(
                "UPDATE slskd_pinned_sources SET last_tried_at = ? WHERE release_id = ?",
                (now_str, release_id),
            )
            self.conn.commit()
            return cur.rowcount > 0

    def delete_slskd_pin(self, release_id: str) -> int:
        """Deletes a single pinned Soulseek source by release ID; returns rows deleted."""
        with self._lock:
            cur = self.conn.execute(
                "DELETE FROM slskd_pinned_sources WHERE release_id = ?",
                (release_id,),
            )
            self.conn.commit()
            return int(cur.rowcount)

    def drop_slskd_pins_for_track(self, track_id: str) -> int:
        """Deletes all pinned Soulseek sources for a library track; returns rows deleted."""
        with self._lock:
            cur = self.conn.execute(
                "DELETE FROM slskd_pinned_sources WHERE track_id = ?",
                (track_id,),
            )
            self.conn.commit()
            return int(cur.rowcount)

    def slskd_pins_for_user(self, username: str) -> list[dict[str, Any]]:
        """Returns all pinned Soulseek sources belonging to a Soulseek user (case-insensitive)."""
        key = (username or "").strip()
        if not key:
            return []
        with self.reader() as conn:
            rows = conn.execute(
                """
                SELECT *
                FROM slskd_pinned_sources
                WHERE LOWER(username) = LOWER(?)
                ORDER BY created_at ASC
                """,
                (key,),
            ).fetchall()
        return [dict(r) for r in rows]

    def make_slskd_pins_due_for_user(self, username: str) -> int:
        """Clears retry_after for a user's pinned sources and drops their user/pin strikes in one transaction."""
        clean_user = (username or "").strip()
        if not clean_user:
            return 0
        user_key = _slskd_key(f"{clean_user}::")
        with self._lock:
            pin_rows = self.conn.execute(
                "SELECT release_id FROM slskd_pinned_sources WHERE LOWER(username) = LOWER(?)",
                (clean_user,),
            ).fetchall()
            cur = self.conn.execute(
                "UPDATE slskd_pinned_sources SET retry_after = NULL WHERE LOWER(username) = LOWER(?)",
                (clean_user,),
            )
            strike_keys = [user_key, *(_slskd_key(r["release_id"]) for r in pin_rows if r["release_id"])]
            placeholders = ",".join("?" for _ in strike_keys)
            self.conn.execute(
                f"DELETE FROM slskd_peer_strikes WHERE strike_key IN ({placeholders})",
                strike_keys,
            )
            self.conn.commit()
            return int(cur.rowcount)

    def convert_slskd_peer_blocks(self) -> dict[str, int]:
        """Converts Soulseek peer-availability blocklist rows (any scope) into cooldown strike rows."""
        slskd_where = "(release_guid LIKE '%::%' OR info_hash LIKE '%::%')"
        first_step_min = SLSKD_LADDER_MINUTES[0]
        now = datetime.now(timezone.utc)
        with self._lock:
            rows = self.conn.execute(
                f"SELECT id, release_guid, info_hash, reason, created_at FROM download_blocklist WHERE {slskd_where}"
            ).fetchall()
            to_delete: list[tuple[str]] = []
            for row in rows:
                reason = row["reason"] or ""
                if not is_slskd_peer_failure(reason):
                    continue
                guid = row["release_guid"] or ""
                ihash = row["info_hash"] or ""
                release_id = guid if "::" in guid else (ihash if "::" in ihash else "")
                username = self.slskd_strike_username(release_id)
                if not release_id or "::" not in release_id or not username:
                    continue
                strike_key = _slskd_key(release_id)
                created_dt = _parse_utc_ts(row["created_at"]) or now
                created_str = created_dt.strftime("%Y-%m-%d %H:%M:%S")
                retry_after_str = (created_dt + timedelta(minutes=first_step_min)).strftime("%Y-%m-%d %H:%M:%S")
                self.conn.execute(
                    """
                    INSERT INTO slskd_peer_strikes (
                        strike_key, username, strikes, last_reason,
                        first_strike_at, last_strike_at, retry_after
                    ) VALUES (?, ?, 1, ?, ?, ?, ?)
                    ON CONFLICT(strike_key) DO UPDATE SET
                        username = excluded.username,
                        strikes = MAX(slskd_peer_strikes.strikes, excluded.strikes),
                        last_reason = CASE
                            WHEN excluded.last_strike_at >= slskd_peer_strikes.last_strike_at
                            THEN excluded.last_reason
                            ELSE slskd_peer_strikes.last_reason
                        END,
                        first_strike_at = MIN(slskd_peer_strikes.first_strike_at, excluded.first_strike_at),
                        last_strike_at = MAX(slskd_peer_strikes.last_strike_at, excluded.last_strike_at),
                        retry_after = CASE
                            WHEN slskd_peer_strikes.retry_after IS NULL
                                 OR excluded.retry_after > slskd_peer_strikes.retry_after
                            THEN excluded.retry_after
                            ELSE slskd_peer_strikes.retry_after
                        END
                    """,
                    (strike_key, username, reason, created_str, created_str, retry_after_str),
                )
                to_delete.append((row["id"],))
            if to_delete:
                self.conn.executemany(
                    "DELETE FROM download_blocklist WHERE id = ?",
                    to_delete,
                )
            kept = self.conn.execute(
                f"SELECT COUNT(*) FROM download_blocklist WHERE {slskd_where}"
            ).fetchone()[0]
            self.conn.commit()
        return {"converted": len(to_delete), "kept": int(kept)}

