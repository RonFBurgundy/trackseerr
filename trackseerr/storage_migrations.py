"""Schema migrations for Trackseerr storage.

Mixed into storage.Database (uses self._lock / self.conn).
BASELINE_VERSION (v71 in storage_common) is the baseline version; SCHEMA_VERSION (v72) is the head of the migration list in _migrate.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
import secrets
import sqlite3
from typing import Any, Optional

from trackseerr import library_track_index
from trackseerr.storage_common import (
    BASELINE_VERSION,
    _TRACK_DURATION_TOLERANCE,
    SCHEMA_VERSION,
    _merge_track_rows,
    clean_library_name,
)

logger = logging.getLogger("trackseerr.storage")


class MigrationsMixin:
    def _migrate(self) -> None:
        with self._lock:
            cur = self.conn.cursor()
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version INTEGER PRIMARY KEY,
                    applied_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP)
                )
                """
            )
            cur.execute("SELECT MAX(version) FROM schema_migrations")
            row = cur.fetchone()
            current_version = row[0] if (row and row[0] is not None) else 0
            self._fresh_install = current_version == 0

            if current_version == 0:
                schema_path = Path(__file__).resolve().parent / "storage_schema.sql"
                cur.executescript(schema_path.read_text(encoding="utf-8"))
                self._seed_baseline(cur)
                cur.execute(
                    "INSERT INTO schema_migrations (version) VALUES (?)",
                    (SCHEMA_VERSION,),
                )
                logger.info("[boot] migrations: initialized fresh database at baseline v%d", SCHEMA_VERSION)
                current_version = SCHEMA_VERSION
            elif 0 < current_version < BASELINE_VERSION:
                msg = (
                    f"Database schema v{current_version} predates the v{BASELINE_VERSION} baseline; "
                    "this build cannot upgrade it. Delete the database file and start fresh."
                )
                logger.error(msg)
                raise RuntimeError(msg)

            migrations: list[tuple[int, Any]] = [
                (72, self._migration_v72),
                (73, self._migration_v73),
                (74, self._migration_v74),
                (75, self._migration_v75),
                (76, self._migration_v76),
                (77, self._migration_v77),
                (78, self._migration_v78),
                (79, self._migration_v79),
                (80, self._migration_v80),
                (81, self._migration_v81),
                (82, self._migration_v82),
                (83, self._migration_v83),
                (84, self._migration_v84),
                (85, self._migration_v85),
                (86, self._migration_v86),
                (87, self._migration_v87),
                (88, self._migration_v88),
                (89, self._migration_v89),
                (90, self._migration_v90),
                (91, self._migration_v91),
                (92, self._migration_v92),
                (93, self._migration_v93),
                (94, self._migration_v94),
                (95, self._migration_v95),
                (96, self._migration_v96),
                (97, self._migration_v97),
                (98, self._migration_v98),
                (99, self._migration_v99),
                (100, self._migration_v100),
                (101, self._migration_v101),
                (102, self._migration_v102),
                (103, self._migration_v103),
                (104, self._migration_v104),
                (105, self._migration_v105),
                (106, self._migration_v106),
                (107, self._migration_v107),
                (108, self._migration_v108),
                (109, self._migration_v109),
                (110, self._migration_v110),
                (111, self._migration_v111),
                (112, self._migration_v112),
                (113, self._migration_v113),
                (114, self._migration_v114),
                (115, self._migration_v115),
                (116, self._migration_v116),
                (117, self._migration_v117),
                (118, self._migration_v118),
                (119, self._migration_v119),
                (120, self._migration_v120),
                (121, self._migration_v121),
                (122, self._migration_v122),
                (123, self._migration_v123),
                (124, self._migration_v124),
                (125, self._migration_v125),
                (126, self._migration_v126),
                (127, self._migration_v127),
                (128, self._migration_v128),
                (129, self._migration_v129),
                (130, self._migration_v130),
                (131, self._migration_v131),
                (132, self._migration_v132),
                (133, self._migration_v133),
                (134, self._migration_v134),
                (135, self._migration_v135),
                (136, self._migration_v136),
                (137, self._migration_v137),
                (138, self._migration_v138),
                (139, self._migration_v139),
                (140, self._migration_v140),
                (141, self._migration_v141),
                (142, self._migration_v142),
                (143, self._migration_v143),
                (144, self._migration_v144),
                (145, self._migration_v145),
                (146, self._migration_v146),
                (147, self._migration_v147),
                (148, self._migration_v148),
                (149, self._migration_v149),
                (150, self._migration_v150),
                (151, self._migration_v151),
                (152, self._migration_v152),
            ]

            applied = 0
            latest_version = current_version
            for version, migration_fn in migrations:
                if current_version < version:
                    migration_fn(cur)
                    cur.execute(
                        "INSERT INTO schema_migrations (version) VALUES (?)",
                        (version,),
                    )
                    applied += 1
                    latest_version = version
            if applied:
                logger.info(
                    "[boot] migrations: applied %d (schema v%d -> v%d)", applied, current_version, latest_version
                )
            elif not getattr(self, "_fresh_install", False):
                logger.info("[boot] migrations: schema up to date (v%d)", current_version)

            # Idempotent (column-existence guarded), so it is deliberately not version-numbered.
            self._ensure_naming_formats(cur)
            self.conn.commit()

    def _migration_v72(self, cur: sqlite3.Cursor) -> None:
        """v72: Add artist metadata columns and indexes to library_artists."""
        cur.execute("PRAGMA table_info(library_artists)")
        existing_cols = {row[1] for row in cur.fetchall()}
        columns = [
            ("artist_type", "TEXT"),
            ("member_count", "INTEGER"),
            ("begin_year", "INTEGER"),
            ("end_year", "INTEGER"),
            ("popularity", "INTEGER"),
        ]
        for col, col_type in columns:
            if col not in existing_cols:
                cur.execute(f"ALTER TABLE library_artists ADD COLUMN {col} {col_type}")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_lib_artists_begin_year ON library_artists(begin_year)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_lib_artists_popularity ON library_artists(popularity)")

    def _migration_v73(self, cur: sqlite3.Cursor) -> None:
        """v73: Add track_aliases (source song -> canonical song, or ignore) applied during playlist sync."""
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS track_aliases (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_title TEXT NOT NULL,
                source_artist TEXT NOT NULL,
                source_key TEXT NOT NULL UNIQUE,
                kind TEXT NOT NULL CHECK (kind IN ('alias','ignore')),
                status TEXT NOT NULL CHECK (status IN ('pending','approved','rejected')),
                target_title TEXT,
                target_artist TEXT,
                target_album TEXT,
                discovery_id TEXT,
                playlist_id TEXT,
                issue_id TEXT,
                suggested_by TEXT REFERENCES users(id) ON DELETE SET NULL,
                decided_by TEXT REFERENCES users(id) ON DELETE SET NULL,
                created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
                decided_at TEXT
            )
            """
        )
        cur.execute("CREATE INDEX IF NOT EXISTS idx_track_aliases_status ON track_aliases(status)")

    def _migration_v75(self, cur: sqlite3.Cursor) -> None:
        """v75: Clear Lidarr-local /MediaCover/ art paths stored by the Lidarr import so artist refresh refills them."""
        for table, columns in (
            ("library_artists", ("image_url", "banner_url")),
            ("library_albums", ("cover_url",)),
        ):
            cur.execute(f"PRAGMA table_info({table})")
            existing = {row[1] for row in cur.fetchall()}
            for col in columns:
                if col not in existing:
                    continue
                cur.execute(f"UPDATE {table} SET {col} = NULL WHERE {col} LIKE '/MediaCover/%'")

    def _migration_v76(self, cur: sqlite3.Cursor) -> None:
        """v76: Add media_management_settings.replace_illegal_characters (Lidarr's "Replace illegal characters")."""
        cur.execute("PRAGMA table_info(media_management_settings)")
        if "replace_illegal_characters" not in {row[1] for row in cur.fetchall()}:
            cur.execute(
                "ALTER TABLE media_management_settings ADD COLUMN replace_illegal_characters INTEGER NOT NULL DEFAULT 1"
            )

    def _migration_v85(self, cur: sqlite3.Cursor) -> None:
        """v85: AcoustID user key setting + submissions table."""
        cur.execute("PRAGMA table_info(media_management_settings)")
        if "acoustid_user_key" not in {row[1] for row in cur.fetchall()}:
            cur.execute("ALTER TABLE media_management_settings ADD COLUMN acoustid_user_key TEXT")
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS acoustid_submissions (
                file_id TEXT PRIMARY KEY REFERENCES library_files(id) ON DELETE CASCADE,
                recording_mbid TEXT NOT NULL,
                fingerprint_hash TEXT NOT NULL,
                submission_id INTEGER,
                status TEXT NOT NULL,
                reason TEXT,
                submitted_at TEXT,
                checked_at TEXT
            )
            """
        )
        cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_acoustid_submissions_status ON acoustid_submissions(status)"
        )

    def _migration_v86(self, cur: sqlite3.Cursor) -> None:
        """v86: VA naming settings and default compilation track format."""
        cur.execute("PRAGMA table_info(media_management_settings)")
        existing = {row[1] for row in cur.fetchall()}
        if "remix_credit" not in existing:
            cur.execute("ALTER TABLE media_management_settings ADD COLUMN remix_credit TEXT NOT NULL DEFAULT 'original'")
        if "featured_artists" not in existing:
            cur.execute("ALTER TABLE media_management_settings ADD COLUMN featured_artists TEXT NOT NULL DEFAULT 'in_title'")
        if "compilation_artist_folder" not in existing:
            cur.execute("ALTER TABLE media_management_settings ADD COLUMN compilation_artist_folder TEXT NOT NULL DEFAULT 'Various Artists'")
        cur.execute(
            "UPDATE media_management_settings SET compilation_track_format = '{track:00} - {Track ArtistName} - {Track Title}' "
            "WHERE compilation_track_format = ''"
        )

    def _migration_v87(self, cur: sqlite3.Cursor) -> None:
        """v87: Retire old api.brainzmash.org host in media_management_settings."""
        cur.execute(
            "UPDATE media_management_settings "
            "SET mb_mirror_url = 'https://api.brainzmash.cc' "
            "WHERE mb_mirror_url LIKE 'http%://api.brainzmash.org%'"
        )

    def _migration_v91(self, cur: sqlite3.Cursor) -> None:
        """v91: Add slskd_challenges (sharers' "human check" chat messages) and slskd_gated_peers (peers to avoid until answered)."""
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS slskd_challenges (
                id TEXT PRIMARY KEY,
                client_id TEXT NOT NULL,
                username TEXT NOT NULL,
                message_id TEXT NOT NULL,
                message TEXT NOT NULL,
                download_id TEXT,
                download_title TEXT,
                status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','replied','dismissed','expired')),
                received_at TEXT NOT NULL,
                expires_at TEXT,
                replied_at TEXT,
                reply_text TEXT,
                UNIQUE (client_id, username, message_id)
            )
            """
        )
        cur.execute("CREATE INDEX IF NOT EXISTS idx_slskd_challenges_status ON slskd_challenges(status)")
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS slskd_gated_peers (
                client_id TEXT NOT NULL,
                username_lower TEXT NOT NULL,
                state TEXT NOT NULL CHECK (state IN ('gated','unlocked')),
                until TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (client_id, username_lower)
            )
            """
        )

    def _migration_v92(self, cur: sqlite3.Cursor) -> None:
        """v92: Add health_checks and health_item_alerts tables."""
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS health_checks (
                check_key TEXT PRIMARY KEY,
                kind TEXT NOT NULL,
                label TEXT NOT NULL,
                state TEXT NOT NULL DEFAULT 'ok' CHECK (state IN ('ok','warning','error')),
                message TEXT,
                failing_since TEXT,
                last_checked_at TEXT NOT NULL,
                notified_state TEXT,
                notified_at TEXT
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS health_item_alerts (
                event TEXT NOT NULL,
                ref TEXT NOT NULL,
                notified_at TEXT NOT NULL,
                PRIMARY KEY (event, ref)
            )
            """
        )

    def _migration_v93(self, cur: sqlite3.Cursor) -> None:
        """v93: Add exclusions table and indexes."""
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS exclusions (
                id TEXT PRIMARY KEY,
                scope TEXT NOT NULL CHECK (scope IN ('artist','album','track')),
                mbid TEXT,
                artist_name TEXT NOT NULL,
                title TEXT,
                match_key TEXT NOT NULL,
                reason TEXT,
                created_by TEXT,
                created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP)
            )
            """
        )
        cur.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_exclusions_scope_key ON exclusions(scope, match_key)"
        )
        cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_exclusions_scope_mbid ON exclusions(scope, mbid)"
        )

    def _migration_v101(self, cur: sqlite3.Cursor) -> None:
        """v101: Add plex_account_token and plex_account_username to media_server_settings."""
        cur.execute("PRAGMA table_info(media_server_settings)")
        cols = {row[1] for row in cur.fetchall()}
        if "plex_account_token" not in cols:
            cur.execute(
                "ALTER TABLE media_server_settings ADD COLUMN plex_account_token TEXT NOT NULL DEFAULT ''"
            )
        if "plex_account_username" not in cols:
            cur.execute(
                "ALTER TABLE media_server_settings ADD COLUMN plex_account_username TEXT NOT NULL DEFAULT ''"
            )

    def _migration_v102(self, cur: sqlite3.Cursor) -> None:
        """v102: delay_windows_served remembers items whose delay window already elapsed."""
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS delay_windows_served (
                item_key TEXT NOT NULL,
                protocol TEXT NOT NULL,
                album_id TEXT,
                track_id TEXT,
                request_id TEXT,
                served_at TEXT NOT NULL,
                PRIMARY KEY (item_key, protocol)
            )
            """
        )
        cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_delay_served_served_at ON delay_windows_served(served_at)"
        )

    def _migration_v103(self, cur: sqlite3.Cursor) -> None:
        """v103: Add monitored_by_hand flag to library_albums."""
        cur.execute("PRAGMA table_info(library_albums)")
        existing_cols = {row[1] for row in cur.fetchall()}
        if "monitored_by_hand" not in existing_cols:
            cur.execute(
                "ALTER TABLE library_albums ADD COLUMN monitored_by_hand INTEGER NOT NULL DEFAULT 0"
            )

    def _migration_v104(self, cur: sqlite3.Cursor) -> None:
        """v104: Add keep_compilations_together flag to media_management_settings."""
        cur.execute("PRAGMA table_info(media_management_settings)")
        existing_cols = {row[1] for row in cur.fetchall()}
        if "keep_compilations_together" not in existing_cols:
            cur.execute(
                "ALTER TABLE media_management_settings ADD COLUMN keep_compilations_together INTEGER NOT NULL DEFAULT 0"
            )

    def _migration_v105(self, cur: sqlite3.Cursor) -> None:
        """v105: Add compilation_album_artist setting and library_albums.compilation_artist cache."""
        cur.execute("PRAGMA table_info(media_management_settings)")
        mm_cols = {row[1] for row in cur.fetchall()}
        if "compilation_album_artist" not in mm_cols:
            cur.execute(
                "ALTER TABLE media_management_settings ADD COLUMN compilation_album_artist TEXT NOT NULL DEFAULT 'various'"
            )
        cur.execute("PRAGMA table_info(library_albums)")
        album_cols = {row[1] for row in cur.fetchall()}
        if "compilation_artist" not in album_cols:
            cur.execute("ALTER TABLE library_albums ADD COLUMN compilation_artist TEXT")

    def _migration_v106(self, cur: sqlite3.Cursor) -> None:
        """v106: Clear cached compilation album artists so they are worked out again without ranked-list series."""
        cur.execute("UPDATE library_albums SET compilation_artist = NULL")

    def _migration_v107(self, cur: sqlite3.Cursor) -> None:
        """v107: media_servers holds any number of media servers; the one saved server is copied into it."""
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS media_servers (
                id TEXT PRIMARY KEY,
                kind TEXT NOT NULL CHECK (kind IN ('plex', 'subsonic', 'jellyfin')),
                source TEXT NOT NULL DEFAULT 'settings' CHECK (source IN ('settings', 'env')),
                name TEXT NOT NULL,
                url TEXT NOT NULL DEFAULT '',
                username TEXT NOT NULL DEFAULT '',
                password TEXT NOT NULL DEFAULT '',
                api_key TEXT NOT NULL DEFAULT '',
                credentials_type TEXT NOT NULL DEFAULT '',
                music_section TEXT NOT NULL DEFAULT '',
                verify_ssl INTEGER NOT NULL DEFAULT 1,
                enabled INTEGER NOT NULL DEFAULT 1,
                use_refresh INTEGER NOT NULL DEFAULT 1,
                use_playlists INTEGER NOT NULL DEFAULT 1,
                use_users INTEGER NOT NULL DEFAULT 1,
                use_scrobbles INTEGER NOT NULL DEFAULT 1,
                is_login INTEGER NOT NULL DEFAULT 0,
                path_mapping_json TEXT NOT NULL DEFAULT '',
                sort_order INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
                updated_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP)
            )
            """
        )
        cur.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_media_servers_login ON media_servers(is_login) WHERE is_login = 1"
        )
        cur.execute(
            """
            INSERT INTO media_servers (id, kind, name, url, username, password, api_key, credentials_type, path_mapping_json)
            SELECT lower(hex(randomblob(16))), type, CASE type WHEN 'subsonic' THEN 'Subsonic' ELSE 'Jellyfin' END, url,
                   username, password, api_key, credentials_type, path_mapping_json
            FROM media_server_settings
            WHERE id = 1 AND type IN ('subsonic', 'jellyfin') AND url != '' AND NOT EXISTS (SELECT 1 FROM media_servers)
            """
        )

    def _migration_v108(self, cur: sqlite3.Cursor) -> None:
        """v108: the saved server moved to media_servers in v107; blank its copied credentials here."""
        cur.execute(
            "UPDATE media_server_settings "
            "SET type = '', url = '', username = '', password = '', api_key = '', credentials_type = '' "
            "WHERE id = 1"
        )

    def _migration_v109(self, cur: sqlite3.Cursor) -> None:
        """v109: playlist_server_excludes and playlist_server_state for multi-server playlist fanout."""
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS playlist_server_excludes (
                playlist_id TEXT NOT NULL REFERENCES playlists(id) ON DELETE CASCADE,
                server_id TEXT NOT NULL REFERENCES media_servers(id) ON DELETE CASCADE,
                PRIMARY KEY (playlist_id, server_id)
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS playlist_server_state (
                playlist_id TEXT NOT NULL REFERENCES playlists(id) ON DELETE CASCADE,
                server_id TEXT NOT NULL REFERENCES media_servers(id) ON DELETE CASCADE,
                status TEXT NOT NULL,
                matched INTEGER NOT NULL DEFAULT 0,
                missing INTEGER NOT NULL DEFAULT 0,
                error TEXT NOT NULL DEFAULT '',
                synced_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
                PRIMARY KEY (playlist_id, server_id)
            )
            """
        )

    def _migration_v110(self, cur: sqlite3.Cursor) -> None:
        """v110: user_server_accounts for per-user encrypted media-server logins."""
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS user_server_accounts (
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                server_id TEXT NOT NULL REFERENCES media_servers(id) ON DELETE CASCADE,
                username TEXT NOT NULL,
                secret_sealed TEXT NOT NULL,
                updated_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
                PRIMARY KEY (user_id, server_id)
            )
            """
        )

    def _migration_v111(self, cur: sqlite3.Cursor) -> None:
        """v111: server_playlist_sources for adopted Subsonic/Jellyfin playlists."""
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS server_playlist_sources (
                playlist_id TEXT PRIMARY KEY REFERENCES playlists(id) ON DELETE CASCADE,
                server_id TEXT NOT NULL REFERENCES media_servers(id) ON DELETE CASCADE,
                server_playlist_id TEXT NOT NULL,
                server_user TEXT NOT NULL DEFAULT ''
            )
            """
        )

    def _migration_v112(self, cur: sqlite3.Cursor) -> None:
        """v112: server_match_overrides scopes manual track match pins to a single media server."""
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS server_match_overrides (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                server_id TEXT NOT NULL REFERENCES media_servers(id) ON DELETE CASCADE,
                source_title TEXT NOT NULL,
                source_artist TEXT NOT NULL,
                item_id TEXT NOT NULL,
                item_title TEXT NOT NULL,
                item_artist TEXT NOT NULL,
                created_by TEXT REFERENCES users(id),
                created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
                UNIQUE (server_id, source_title, source_artist)
            )
            """
        )

    def _migration_v113(self, cur: sqlite3.Cursor) -> None:
        """v113: server_user_links and server_playlist_ids for Navidrome admin user linking and per-user playlists."""
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS server_user_links (
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                server_id TEXT NOT NULL REFERENCES media_servers(id) ON DELETE CASCADE,
                server_user_id TEXT NOT NULL,
                server_username TEXT NOT NULL,
                source TEXT NOT NULL CHECK (source IN ('imported', 'manual')),
                PRIMARY KEY (user_id, server_id)
            )
            """
        )
        cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_server_user_links_server ON server_user_links(server_id, server_user_id)"
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS server_playlist_ids (
                playlist_id TEXT NOT NULL,
                server_id TEXT NOT NULL REFERENCES media_servers(id) ON DELETE CASCADE,
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                server_playlist_id TEXT NOT NULL,
                PRIMARY KEY (playlist_id, server_id, user_id)
            )
            """
        )

    def _migration_v114(self, cur: sqlite3.Cursor) -> None:
        """v114: drop adoption-added source server excludes now that sync skips only the source owner."""
        cur.execute(
            """
            DELETE FROM playlist_server_excludes
            WHERE EXISTS (
                SELECT 1
                FROM server_playlist_sources s
                WHERE s.playlist_id = playlist_server_excludes.playlist_id
                  AND s.server_id = playlist_server_excludes.server_id
            )
            """
        )

    def _migration_v115(self, cur: sqlite3.Cursor) -> None:
        """v115: library_match_pins pins playlist tracks to a library track/file across all media servers."""
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS library_match_pins (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_title TEXT NOT NULL,
                source_artist TEXT NOT NULL,
                track_id TEXT NOT NULL REFERENCES library_tracks(id) ON DELETE CASCADE,
                created_by TEXT REFERENCES users(id),
                created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
                UNIQUE (source_title, source_artist)
            )
            """
        )

    def _migration_v116(self, cur: sqlite3.Cursor) -> None:
        """v116: recompute stored clean names with the shared accent/fraction fold."""
        tables = (
            ("library_artists", "id", "name", "clean_name"),
            ("library_collections", "id", "name", "clean_name"),
            ("library_albums", "id", "title", "clean_title"),
            ("library_tracks", "id", "title", "clean_title"),
        )
        existing = {
            row[0]
            for row in cur.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        read_cur = self.conn.cursor()
        try:
            for table, id_col, src_col, clean_col in tables:
                if table not in existing:
                    continue
                changed = 0
                read_cur.execute(f"SELECT {id_col}, {src_col}, {clean_col} FROM {table}")
                while True:
                    batch = read_cur.fetchmany(5000)
                    if not batch:
                        break
                    updates = []
                    for row_id, src, old_clean in batch:
                        new_clean = clean_library_name(src or "")
                        if new_clean != old_clean:
                            updates.append((new_clean, row_id))
                    if updates:
                        cur.executemany(f"UPDATE {table} SET {clean_col} = ? WHERE {id_col} = ?", updates)
                        changed += len(updates)
                logger.info("v116: recomputed %d %s rows", changed, table)
        finally:
            read_cur.close()

    def _migration_v118(self, cur: sqlite3.Cursor) -> None:
        """v118: add scope to download_blocklist and create slskd_peer_strikes table."""
        cur.execute("PRAGMA table_info(download_blocklist)")
        bl_cols = {row[1] for row in cur.fetchall()}
        if "scope" not in bl_cols:
            cur.execute("ALTER TABLE download_blocklist ADD COLUMN scope TEXT NOT NULL DEFAULT 'release'")
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS slskd_peer_strikes (
                strike_key TEXT PRIMARY KEY,
                username TEXT NOT NULL,
                strikes INTEGER NOT NULL DEFAULT 0,
                last_reason TEXT,
                first_strike_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
                last_strike_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
                retry_after TEXT
            )
            """
        )
        cur.execute("CREATE INDEX IF NOT EXISTS idx_slskd_strikes_user ON slskd_peer_strikes(username)")

    @staticmethod
    def _normalize_slskd_strike_keys(cur: sqlite3.Cursor) -> None:
        """Lowercases ``slskd_peer_strikes.strike_key`` idempotently, merging case collisions."""
        if not cur.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'slskd_peer_strikes'"
        ).fetchone():
            return
        rows = cur.execute(
            """
            SELECT strike_key, username, strikes, last_reason,
                   first_strike_at, last_strike_at, retry_after
            FROM slskd_peer_strikes
            """
        ).fetchall()
        if not rows:
            return
        grouped: dict[str, list[tuple[Any, ...]]] = {}
        for row in rows:
            grouped.setdefault(str(row[0]).strip().lower(), []).append(tuple(row))
        for norm_key, group in grouped.items():
            if len(group) == 1 and group[0][0] == norm_key:
                continue
            winner = max(group, key=lambda r: (int(r[2] or 0), r[6] or "", r[5] or ""))
            strikes = max(int(r[2] or 0) for r in group)
            first_at = min((str(r[4]) for r in group if r[4] is not None), default="")
            last_at = max((str(r[5]) for r in group if r[5] is not None), default="")
            retry_after = max((r[6] for r in group if r[6] is not None), default=None)
            orig_keys = [r[0] for r in group]
            marks = ",".join("?" for _ in orig_keys)
            cur.execute(f"DELETE FROM slskd_peer_strikes WHERE strike_key IN ({marks})", orig_keys)
            cur.execute(
                """
                INSERT INTO slskd_peer_strikes (
                    strike_key, username, strikes, last_reason,
                    first_strike_at, last_strike_at, retry_after
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (norm_key, winner[1], strikes, winner[3], first_at, last_at, retry_after),
            )

    def _migration_v119(self, cur: sqlite3.Cursor) -> None:
        """v119: add slskd_user_stats, slskd_pinned_sources, slskd_challenges.surfaced, request index, and lowercase strike keys."""
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS slskd_user_stats (
                username_lower TEXT PRIMARY KEY,
                attempts INTEGER NOT NULL DEFAULT 0,
                successes INTEGER NOT NULL DEFAULT 0,
                window_started_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP)
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS slskd_pinned_sources (
                release_id TEXT PRIMARY KEY,
                track_id TEXT REFERENCES library_tracks(id) ON DELETE CASCADE,
                album_id TEXT,
                request_id TEXT,
                username TEXT NOT NULL,
                filename TEXT NOT NULL,
                size_bytes INTEGER NOT NULL DEFAULT 0,
                title TEXT NOT NULL,
                artist TEXT,
                quality TEXT,
                score INTEGER NOT NULL DEFAULT 0,
                strikes INTEGER NOT NULL DEFAULT 0,
                retry_after TEXT,
                last_tried_at TEXT,
                created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP)
            )
            """
        )
        cur.execute("CREATE INDEX IF NOT EXISTS idx_slskd_pins_track ON slskd_pinned_sources(track_id)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_slskd_pins_retry ON slskd_pinned_sources(retry_after)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_active_downloads_request ON active_downloads(request_id)")
        cur.execute("PRAGMA table_info(slskd_challenges)")
        chal_cols = {row[1] for row in cur.fetchall()}
        if "surfaced" not in chal_cols:
            cur.execute("ALTER TABLE slskd_challenges ADD COLUMN surfaced INTEGER NOT NULL DEFAULT 1")
        self._normalize_slskd_strike_keys(cur)

    def _migration_v120(self, cur: sqlite3.Cursor) -> None:
        """v120: add for_me_snapshots table for cached per-user For Me recommendation feeds."""
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS for_me_snapshots (
                user_id TEXT PRIMARY KEY,
                payload TEXT NOT NULL,
                built_at TEXT NOT NULL
            )
            """
        )

    def _migration_v121(self, cur: sqlite3.Cursor) -> None:
        """v121: add discover_row_prefs table for per-user Discover feed row order and visibility."""
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS discover_row_prefs (
                user_id TEXT NOT NULL,
                row_key TEXT NOT NULL,
                position INTEGER NOT NULL,
                hidden INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (user_id, row_key)
            )
            """
        )

    def _migration_v122(self, cur: sqlite3.Cursor) -> None:
        """v122: strip ISO time suffixes from release_date in library_albums and music_requests."""
        cur.execute(
            "UPDATE library_albums SET release_date = substr(release_date, 1, 10) "
            "WHERE release_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T*'"
        )
        cur.execute(
            "UPDATE music_requests SET release_date = substr(release_date, 1, 10) "
            "WHERE release_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T*'"
        )

    def _migration_v123(self, cur: sqlite3.Cursor) -> None:
        """v123: library_albums.collecting_since marks an album the admin is getting themselves (no automatic grabs)."""
        cur.execute("PRAGMA table_info(library_albums)")
        cols = {row[1] for row in cur.fetchall()}
        if "collecting_since" not in cols:
            cur.execute("ALTER TABLE library_albums ADD COLUMN collecting_since TEXT")

    def _migration_v124(self, cur: sqlite3.Cursor) -> None:
        """v124: inbox folder for rips and purchases, with an auto-import switch."""
        cur.execute("PRAGMA table_info(media_management_settings)")
        cols = {row[1] for row in cur.fetchall()}
        if "inbox_folder_path" not in cols:
            cur.execute(
                "ALTER TABLE media_management_settings ADD COLUMN inbox_folder_path TEXT NOT NULL DEFAULT ''"
            )
        if "inbox_auto_import" not in cols:
            cur.execute(
                "ALTER TABLE media_management_settings ADD COLUMN inbox_auto_import INTEGER NOT NULL DEFAULT 1"
            )

    def _migration_v127(self, cur: sqlite3.Cursor) -> None:
        """v127: concert locations, events, artist links, saved shows, calendar feeds, and provider keys."""
        cur.execute(
            "CREATE TABLE IF NOT EXISTS user_concert_locations ("
            "user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE, "
            "label TEXT NOT NULL, "
            "latitude REAL NOT NULL, "
            "longitude REAL NOT NULL, "
            "country_code TEXT, "
            "radius_km INTEGER NOT NULL DEFAULT 80, "
            "updated_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP))"
        )
        cur.execute(
            "CREATE TABLE IF NOT EXISTS concert_events ("
            "id TEXT PRIMARY KEY, "
            "provider TEXT NOT NULL, "
            "provider_event_id TEXT NOT NULL, "
            "name TEXT NOT NULL, "
            "starts_at TEXT, "
            "local_date TEXT NOT NULL, "
            "venue_name TEXT, "
            "city TEXT, "
            "region TEXT, "
            "country_code TEXT, "
            "latitude REAL, "
            "longitude REAL, "
            "ticket_url TEXT, "
            "image_url TEXT, "
            "performers_json TEXT NOT NULL DEFAULT '[]', "
            "fetched_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP), "
            "UNIQUE (provider, provider_event_id))"
        )
        cur.execute("CREATE INDEX IF NOT EXISTS idx_concert_events_date ON concert_events(local_date)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_concert_events_geo ON concert_events(latitude, longitude)")
        cur.execute(
            "CREATE TABLE IF NOT EXISTS concert_event_artists ("
            "event_id TEXT NOT NULL REFERENCES concert_events(id) ON DELETE CASCADE, "
            "artist_id TEXT NOT NULL REFERENCES library_artists(id) ON DELETE CASCADE, "
            "performer_name TEXT NOT NULL, "
            "role TEXT NOT NULL DEFAULT 'headliner' CHECK (role IN ('headliner','support')), "
            "PRIMARY KEY (event_id, artist_id))"
        )
        cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_concert_event_artists_artist ON concert_event_artists(artist_id)"
        )
        cur.execute(
            "CREATE TABLE IF NOT EXISTS user_saved_shows ("
            "user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, "
            "event_id TEXT NOT NULL REFERENCES concert_events(id) ON DELETE CASCADE, "
            "saved_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP), "
            "PRIMARY KEY (user_id, event_id))"
        )
        cur.execute(
            "CREATE TABLE IF NOT EXISTS user_calendar_feeds ("
            "user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE, "
            "token_hash TEXT NOT NULL UNIQUE, "
            "created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP))"
        )
        cur.execute("PRAGMA table_info(media_management_settings)")
        mm_cols = {row[1] for row in cur.fetchall()}
        for col in ("ticketmaster_api_key", "seatgeek_client_id", "edmtrain_api_key"):
            if col not in mm_cols:
                cur.execute(f"ALTER TABLE media_management_settings ADD COLUMN {col} TEXT")

    @staticmethod
    def _rekey_pending_releases_to_track(cur: sqlite3.Cursor) -> None:
        rows = cur.execute(
            "SELECT id, item_key, track_id FROM pending_releases ORDER BY added_at, id"
        ).fetchall()
        seen: set[str] = set()
        deletes: list[int] = []
        renames: list[tuple[str, int]] = []
        for rid, key, track_id in rows:
            target = f"track:{track_id}" if track_id else key
            if target in seen:
                deletes.append(int(rid))
                continue
            seen.add(target)
            if target != key:
                renames.append((target, int(rid)))
        for rid in deletes:
            cur.execute("DELETE FROM pending_releases WHERE id = ?", (rid,))
        for target, rid in renames:
            cur.execute("UPDATE pending_releases SET item_key = ? WHERE id = ?", (target, rid))

    @staticmethod
    def _rekey_delay_windows_served_to_track(cur: sqlite3.Cursor) -> None:
        rows = cur.execute(
            "SELECT item_key, protocol, track_id FROM delay_windows_served ORDER BY served_at DESC, item_key ASC"
        ).fetchall()
        seen: set[tuple[str, str]] = set()
        deletes: list[tuple[str, str]] = []
        renames: list[tuple[str, str, str]] = []
        for key, protocol, track_id in rows:
            target = f"track:{track_id}" if track_id else key
            pair = (target, protocol)
            if pair in seen:
                deletes.append((key, protocol))
                continue
            seen.add(pair)
            if target != key:
                renames.append((target, key, protocol))
        for key, protocol in deletes:
            cur.execute("DELETE FROM delay_windows_served WHERE item_key = ? AND protocol = ?", (key, protocol))
        for target, key, protocol in renames:
            cur.execute(
                "UPDATE delay_windows_served SET item_key = ? WHERE item_key = ? AND protocol = ?",
                (target, key, protocol),
            )

    def _migration_v128(self, cur: sqlite3.Cursor) -> None:
        """v128: re-key track pending/served rows to track:<id> and add download_history/search_log indexes."""
        self._rekey_pending_releases_to_track(cur)
        self._rekey_delay_windows_served_to_track(cur)
        cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_download_history_event_req ON download_history(event, request_id)"
        )
        cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_download_history_event_track ON download_history(event, track_id)"
        )
        cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_download_history_event_album ON download_history(event, album_id)"
        )
        cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_search_log_album_created ON search_log(album_id, created_at)"
        )

    def _migration_v129(self, cur: sqlite3.Cursor) -> None:
        """v129: add edition_pinned to library_albums so hand-picked MusicBrainz editions survive refreshes."""
        cur.execute("PRAGMA table_info(library_albums)")
        cols = {row[1] for row in cur.fetchall()}
        if "edition_pinned" not in cols:
            cur.execute("ALTER TABLE library_albums ADD COLUMN edition_pinned INTEGER NOT NULL DEFAULT 0")

    def _migration_v130(self, cur: sqlite3.Cursor) -> None:
        """v130: server_item_ids remembers which media-server item each library song/album/artist is."""
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS server_item_ids (
                server_key TEXT NOT NULL,
                entity TEXT NOT NULL CHECK (entity IN ('track', 'album', 'artist')),
                library_id TEXT NOT NULL,
                item_id TEXT NOT NULL,
                file_tail TEXT NOT NULL DEFAULT '',
                verified_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
                PRIMARY KEY (server_key, entity, library_id)
            )
            """
        )
        cur.execute("CREATE INDEX IF NOT EXISTS idx_server_item_ids_item ON server_item_ids(server_key, item_id)")

    def _migration_v131(self, cur: sqlite3.Cursor) -> None:
        """v131: media_servers.link_url is the address people open in their browser/app for "Open in" links."""
        cur.execute("PRAGMA table_info(media_servers)")
        cols = {row[1] for row in cur.fetchall()}
        if "link_url" not in cols:
            cur.execute("ALTER TABLE media_servers ADD COLUMN link_url TEXT NOT NULL DEFAULT ''")

    def _migration_v132(self, cur: sqlite3.Cursor) -> None:
        """v132: users pick favourite artists (seed For Me and mixes); users.onboarding_done_at records pick-or-skip."""
        cur.execute("PRAGMA table_info(users)")
        cols = {row[1] for row in cur.fetchall()}
        if "onboarding_done_at" not in cols:
            cur.execute("ALTER TABLE users ADD COLUMN onboarding_done_at TEXT")
        cur.execute(
            "CREATE TABLE IF NOT EXISTS user_favorite_artists ("
            "user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, "
            "artist_name TEXT NOT NULL, clean_name TEXT NOT NULL, "
            "deezer_id TEXT NOT NULL DEFAULT '', image_url TEXT NOT NULL DEFAULT '', "
            "position INTEGER NOT NULL, "
            "rating INTEGER NOT NULL DEFAULT 5 CHECK (rating BETWEEN 1 AND 5), "
            "created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP), "
            "PRIMARY KEY (user_id, clean_name))"
        )

    def _migration_v133(self, cur: sqlite3.Cursor) -> None:
        """v133: users may hand favourite-artist picks to a media server as ratings (admin role + user opt-in)."""
        cur.execute("PRAGMA table_info(media_servers)")
        if "use_ratings" not in {row[1] for row in cur.fetchall()}:
            cur.execute("ALTER TABLE media_servers ADD COLUMN use_ratings INTEGER NOT NULL DEFAULT 0")
        cur.execute("PRAGMA table_info(users)")
        if "share_favorite_ratings" not in {row[1] for row in cur.fetchall()}:
            cur.execute("ALTER TABLE users ADD COLUMN share_favorite_ratings INTEGER NOT NULL DEFAULT 0")
        cur.execute(
            "CREATE TABLE IF NOT EXISTS favorite_artist_ratings_sent ("
            "user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, "
            "server_id TEXT NOT NULL REFERENCES media_servers(id) ON DELETE CASCADE, "
            "clean_name TEXT NOT NULL, item_id TEXT NOT NULL DEFAULT '', rating INTEGER NOT NULL DEFAULT 0, "
            "status TEXT NOT NULL CHECK (status IN ('sent','not_on_server','no_account','failed')), "
            "detail TEXT NOT NULL DEFAULT '', "
            "updated_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP), "
            "PRIMARY KEY (user_id, server_id, clean_name))"
        )

    def _migration_v134(self, cur: sqlite3.Cursor) -> None:
        """v134: tag-writing options (date source, ID3 version, genre, sort names, featured artists in tags)."""
        cur.execute("PRAGMA table_info(media_management_settings)")
        cols = {row[1] for row in cur.fetchall()}
        additions = (
            ("tag_date_source", "TEXT NOT NULL DEFAULT 'original'"),
            ("id3_version", "TEXT NOT NULL DEFAULT '2.4'"),
            ("tag_genre", "TEXT NOT NULL DEFAULT 'off'"),
            ("tag_sort_names", "INTEGER NOT NULL DEFAULT 0"),
            ("tag_featured_artists", "TEXT NOT NULL DEFAULT 'same_as_files'"),
        )
        for col_name, col_def in additions:
            if col_name not in cols:
                cur.execute(f"ALTER TABLE media_management_settings ADD COLUMN {col_name} {col_def}")

    def _migration_v141(self, cur: sqlite3.Cursor) -> None:
        """v141: Deezer and iTunes fallback switches in the Metadata Sources settings (both on); safe to run twice."""
        cur.execute("PRAGMA table_info(media_management_settings)")
        cols = {r[1] for r in cur.fetchall()}
        for col in ("deezer_fallback_enabled", "itunes_fallback_enabled"):
            if col not in cols:
                cur.execute(f"ALTER TABLE media_management_settings ADD COLUMN {col} INTEGER NOT NULL DEFAULT 1")

    def _migration_v143(self, cur: sqlite3.Cursor) -> None:
        """v143: stored artist fame score (0-100, NULL = unknown) with an index for sorting; safe to run twice."""
        cur.execute("PRAGMA table_info(library_artists)")
        if "fame" not in {r[1] for r in cur.fetchall()}:
            cur.execute("ALTER TABLE library_artists ADD COLUMN fame INTEGER")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_lib_artists_fame ON library_artists(fame)")
        self._convert_smart_collection_popularity(cur)

    def _migration_v144(self, cur: sqlite3.Cursor) -> None:
        """v144: Add general_settings.display_timezone (IANA time zone override for UI timestamps)."""
        cur.execute("PRAGMA table_info(general_settings)")
        if "display_timezone" not in {row[1] for row in cur.fetchall()}:
            cur.execute("ALTER TABLE general_settings ADD COLUMN display_timezone TEXT NOT NULL DEFAULT ''")

    def _migration_v145(self, cur: sqlite3.Cursor) -> None:
        """v145: library_albums/library_artists.art_last_served_at (ISO UTC, NULL = never recorded) for the unowned-art cache cleanup."""
        for table in ("library_albums", "library_artists"):
            cur.execute(f"PRAGMA table_info({table})")
            if "art_last_served_at" not in {row[1] for row in cur.fetchall()}:
                cur.execute(f"ALTER TABLE {table} ADD COLUMN art_last_served_at TEXT")

    def _migration_v146(self, cur: sqlite3.Cursor) -> None:
        """v146: Partial/composite indexes for unowned-art cleanup and precache queries."""
        cur.execute("CREATE INDEX IF NOT EXISTS idx_lib_tracks_owned_album ON library_tracks(album_id) WHERE has_file = 1")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_lib_albums_monitored_id ON library_albums(monitored, id)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_lib_artists_monitored_id ON library_artists(monitored, id)")

    def _migration_v147(self, cur: sqlite3.Cursor) -> None:
        """v147: low-rating issues: per-server switch, star threshold, existing-ratings switch; rating flag + sweep tables."""
        cur.execute("PRAGMA table_info(media_servers)")
        cols = {row[1] for row in cur.fetchall()}
        additions = (
            ("use_rating_issues", "INTEGER NOT NULL DEFAULT 0"),
            ("rating_issue_max_stars", "INTEGER NOT NULL DEFAULT 1"),
            ("rating_issue_existing", "INTEGER NOT NULL DEFAULT 1"),
        )
        for col_name, col_def in additions:
            if col_name not in cols:
                cur.execute(f"ALTER TABLE media_servers ADD COLUMN {col_name} {col_def}")

        cur.execute(
            "CREATE TABLE IF NOT EXISTS media_rating_flags ("
            "server_id TEXT NOT NULL, "
            "user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, "
            "item_id TEXT NOT NULL, "
            "stars REAL NOT NULL, "
            "track_id TEXT, "
            "issue_id TEXT, "
            "first_seen_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP), "
            "updated_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP), "
            "PRIMARY KEY (server_id, user_id, item_id))"
        )
        cur.execute(
            "CREATE TABLE IF NOT EXISTS media_rating_sweeps ("
            "server_id TEXT NOT NULL, "
            "user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, "
            "seeded_at TEXT NOT NULL, "
            "last_swept_at TEXT NOT NULL, "
            "PRIMARY KEY (server_id, user_id))"
        )

    def _migration_v148(self, cur: sqlite3.Cursor) -> None:
        """v148: clear-on-fix switch for media servers and clear_requested flag on media_rating_flags."""
        cur.execute("PRAGMA table_info(media_servers)")
        server_cols = {row[1] for row in cur.fetchall()}
        if "rating_issue_clear_on_fix" not in server_cols:
            cur.execute(
                "ALTER TABLE media_servers ADD COLUMN rating_issue_clear_on_fix INTEGER NOT NULL DEFAULT 1"
            )

        cur.execute("PRAGMA table_info(media_rating_flags)")
        flag_cols = {row[1] for row in cur.fetchall()}
        if "clear_requested" not in flag_cols:
            cur.execute(
                "ALTER TABLE media_rating_flags ADD COLUMN clear_requested INTEGER NOT NULL DEFAULT 0"
            )

    def _migration_v149(self, cur: sqlite3.Cursor) -> None:
        """v149: add indexes on media_issues(track_id, album_id) and media_rating_flags(issue_id)."""
        cur.execute("CREATE INDEX IF NOT EXISTS idx_media_issues_track ON media_issues(track_id)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_media_issues_album ON media_issues(album_id)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_media_rating_flags_issue ON media_rating_flags(issue_id)")

    def _migration_v150(self, cur: sqlite3.Cursor) -> None:
        """v150: store per-server file counts as JSON on library_health_runs."""
        cur.execute("PRAGMA table_info(library_health_runs)")
        cols = {row[1] for row in cur.fetchall()}
        if "server_counts" not in cols:
            cur.execute("ALTER TABLE library_health_runs ADD COLUMN server_counts TEXT")

    def _migration_v151(self, cur: sqlite3.Cursor) -> None:
        """v151: per-server switch to turn low album ratings into issues."""
        cur.execute("PRAGMA table_info(media_servers)")
        server_cols = {row[1] for row in cur.fetchall()}
        if "rating_issue_albums" not in server_cols:
            cur.execute("ALTER TABLE media_servers ADD COLUMN rating_issue_albums INTEGER NOT NULL DEFAULT 0")

    def _migration_v152(self, cur: sqlite3.Cursor) -> None:
        """v152: ListenBrainz history import state and the per-user import switch."""
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS listenbrainz_history_state (
                user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
                newest_ts INTEGER,
                oldest_ts INTEGER,
                backfill_done INTEGER NOT NULL DEFAULT 0,
                last_run_at TEXT,
                last_error TEXT,
                imported_total INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        cur.execute("PRAGMA table_info(user_scrobble_configs)")
        cols = {row[1] for row in cur.fetchall()}
        if "listenbrainz_import_enabled" not in cols:
            cur.execute(
                "ALTER TABLE user_scrobble_configs ADD COLUMN listenbrainz_import_enabled INTEGER NOT NULL DEFAULT 1"
            )

    # Deezer-fan presets the filter UI offered, as (min, max) -> the same bands on the 0-100 fame score.
    _POPULARITY_PRESETS: dict[tuple[Optional[int], Optional[int]], tuple[Optional[int], Optional[int]]] = {
        (None, 10000): (None, 30),
        (10000, None): (40, None),
        (100000, None): (60, None),
        (1000000, None): (80, None),
    }

    def _convert_smart_collection_popularity(self, cur: sqlite3.Cursor) -> None:
        """Rewrites saved smart collections' popularity bounds from Deezer fans to fame; other bounds are cleared."""
        from trackseerr.playlist_policy import SMART_KIND

        rows = cur.execute("SELECT id, source_ref FROM playlists WHERE source_kind = ?", (SMART_KIND,)).fetchall()
        for pid, raw in rows:
            try:
                rules = json.loads(raw or "")
            except (TypeError, ValueError):
                logger.warning("Smart collection %s has unreadable rules; popularity bounds left alone", pid)
                continue
            flt = rules.get("filter") if isinstance(rules, dict) else None
            if not isinstance(flt, dict):
                continue
            pmin, pmax = flt.get("popularity_min"), flt.get("popularity_max")
            if (pmin is None or 0 <= pmin <= 100) and (pmax is None or 0 <= pmax <= 100):
                continue
            flt["popularity_min"], flt["popularity_max"] = self._POPULARITY_PRESETS.get((pmin, pmax), (None, None))
            cur.execute("UPDATE playlists SET source_ref = ? WHERE id = ?", (json.dumps(rules), pid))

    def _migration_v142(self, cur: sqlite3.Cursor) -> None:
        """v142: rebuild track sort indexes with album/disc/track tiebreakers and add duration index; safe to run twice."""
        cur.execute("DROP INDEX IF EXISTS idx_lib_tracks_hf_artist")
        cur.execute("DROP INDEX IF EXISTS idx_lib_tracks_hf_album")
        cur.execute("DROP INDEX IF EXISTS idx_lib_tracks_hf_date")
        library_track_index.create_track_indexes(cur)

    def _migration_v140(self, cur: sqlite3.Cursor) -> None:
        """v140: per-user Discover event log for every artist row (shown/opened/requested/more/hidden); safe to run twice."""
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS user_discover_events (
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                row_key TEXT NOT NULL,
                artist_key TEXT NOT NULL,
                event TEXT NOT NULL CHECK (event IN ('shown','opened','requested','more','hidden')),
                created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP)
            )
            """
        )
        cur.execute("CREATE INDEX IF NOT EXISTS idx_user_discover_events_user_artist ON user_discover_events(user_id, artist_key)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_user_discover_events_created ON user_discover_events(created_at)")

    def _migration_v139(self, cur: sqlite3.Cursor) -> None:
        """v139: index on user_gem_events(created_at) for retention pruning; safe to run twice."""
        cur.execute("CREATE INDEX IF NOT EXISTS idx_user_gem_events_created ON user_gem_events(created_at)")

    def _migration_v138(self, cur: sqlite3.Cursor) -> None:
        """v138: Hidden gems event log (shown/opened/requested/more/hidden/played per user and artist); safe to run twice."""
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS user_gem_events (
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                artist_key TEXT NOT NULL,
                event TEXT NOT NULL CHECK (event IN ('shown','opened','requested','more','hidden','played')),
                created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP)
            )
            """
        )
        cur.execute("CREATE INDEX IF NOT EXISTS idx_user_gem_events_user_artist ON user_gem_events(user_id, artist_key)")

    def _migration_v137(self, cur: sqlite3.Cursor) -> None:
        """v137: tailored mixes can focus on chosen genres (included_genres_json); safe to run twice."""
        cols = {row[1] for row in cur.execute("PRAGMA table_info(tailored_mix_configs)").fetchall()}
        if "included_genres_json" not in cols:
            cur.execute("ALTER TABLE tailored_mix_configs ADD COLUMN included_genres_json TEXT NOT NULL DEFAULT '[]'")

    def _migration_v136(self, cur: sqlite3.Cursor) -> None:
        """v136: per-user discovery feedback (liked/hidden genres, more-like/not-for-me artists); safe to run twice."""
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS user_discovery_feedback (
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                kind TEXT NOT NULL CHECK (kind IN ('like_genre','hide_genre','more_artist','hide_artist')),
                target_key TEXT NOT NULL,
                display_name TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
                PRIMARY KEY (user_id, kind, target_key)
            )
            """
        )

    def _migration_v135(self, cur: sqlite3.Cursor) -> None:
        """v135: findings accept kind 'edition_mismatch' (table rebuild) and Self-Heal retag setting (safe to run twice)."""
        cur.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='library_health_findings'")
        row = cur.fetchone()
        if row and row[0] and "'edition_mismatch'" not in row[0]:
            cur.execute("""
                CREATE TABLE library_health_findings_v135 (
                    id TEXT PRIMARY KEY,
                    kind TEXT NOT NULL CHECK (kind IN ('server_unindexed', 'server_stale', 'weak_match', 'orphan_torrent', 'cleanup_failed', 'long_name', 'edition_mismatch')),
                    server_kind TEXT,
                    cause TEXT NOT NULL,
                    group_key TEXT NOT NULL,
                    path TEXT NOT NULL,
                    detail_json TEXT,
                    first_seen TEXT NOT NULL,
                    last_seen TEXT NOT NULL,
                    dismissed INTEGER NOT NULL DEFAULT 0,
                    UNIQUE (kind, path)
                )
            """)
            cur.execute("""
                INSERT INTO library_health_findings_v135 (
                    id, kind, server_kind, cause, group_key, path, detail_json, first_seen, last_seen, dismissed
                )
                SELECT id, kind, server_kind, cause, group_key, path, detail_json, first_seen, last_seen, dismissed
                FROM library_health_findings
            """)
            cur.execute("DROP TABLE library_health_findings")
            cur.execute("ALTER TABLE library_health_findings_v135 RENAME TO library_health_findings")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_lib_health_findings_group ON library_health_findings(group_key)")
        cur.execute("PRAGMA table_info(media_management_settings)")
        if "self_heal_retag" not in {r[1] for r in cur.fetchall()}:
            cur.execute("ALTER TABLE media_management_settings ADD COLUMN self_heal_retag INTEGER NOT NULL DEFAULT 1")

    def _migration_v126(self, cur: sqlite3.Cursor) -> None:
        """v126: mark files that came from a recorded import with where they came from (safe to run twice).

        Manual imports (rip, purchase, inbox, by hand) are read back from the item history; files whose track has an
        ``imported`` download row become 'download'. Everything else stays unknown.
        """
        from trackseerr.file_source import source_from_provenance
        from trackseerr.item_history import TRIGGER_MANUAL_IMPORT, GrabTrigger

        cur.execute(
            "SELECT track_id, trigger_ref FROM item_events WHERE event = 'imported' AND \"trigger\" = ? "
            "AND track_id IS NOT NULL ORDER BY id DESC",
            (TRIGGER_MANUAL_IMPORT,),
        )
        done_tracks: set[str] = set()
        for track_id, ref in cur.fetchall():
            if str(track_id) in done_tracks:
                continue  # the newest manual import per track wins
            done_tracks.add(str(track_id))
            source, store = source_from_provenance(GrabTrigger(kind=TRIGGER_MANUAL_IMPORT, ref=ref))
            cur.execute(
                "UPDATE library_files SET source = ?, source_store = ? WHERE track_id = ? AND source IS NULL",
                (source, store, str(track_id)),
            )
        cur.execute(
            "UPDATE library_files SET source = 'download' WHERE source IS NULL AND track_id IN "
            "(SELECT track_id FROM download_history WHERE event = 'imported' AND track_id IS NOT NULL)"
        )

    def _migration_v125(self, cur: sqlite3.Cursor) -> None:
        """v125: physical copies per album with a digital plan, plus where each library file came from."""
        cur.execute(
            "CREATE TABLE IF NOT EXISTS album_physical_copies ("
            "album_id TEXT NOT NULL REFERENCES library_albums(id) ON DELETE CASCADE, "
            "format TEXT NOT NULL CHECK (format IN ('cd','vinyl','cassette','other')), "
            "added_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP), "
            "PRIMARY KEY (album_id, format))"
        )
        cur.execute("CREATE INDEX IF NOT EXISTS idx_album_physical_format ON album_physical_copies(format)")
        for table, column in (
            ("library_albums", "physical_plan"),
            ("library_files", "source"),
            ("library_files", "source_store"),
        ):
            cur.execute(f"PRAGMA table_info({table})")
            if column not in {row[1] for row in cur.fetchall()}:
                cur.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT")

    def _migration_v117(self, cur: sqlite3.Cursor) -> None:
        """v117: replace fingerprint_on_weak_match with three-way import_fingerprint and add import_link_musicbrainz."""
        cur.execute("PRAGMA table_info(media_management_settings)")
        mm_cols = {row[1] for row in cur.fetchall()}
        if "import_fingerprint" not in mm_cols:
            cur.execute(
                "ALTER TABLE media_management_settings ADD COLUMN import_fingerprint TEXT NOT NULL DEFAULT 'all'"
            )
        if "fingerprint_on_weak_match" in mm_cols:
            cur.execute(
                "UPDATE media_management_settings SET import_fingerprint = CASE WHEN fingerprint_on_weak_match = 1 THEN 'all' ELSE 'off' END"
            )
            cur.execute("ALTER TABLE media_management_settings DROP COLUMN fingerprint_on_weak_match")
        if "import_link_musicbrainz" not in mm_cols:
            cur.execute(
                "ALTER TABLE media_management_settings ADD COLUMN import_link_musicbrainz INTEGER NOT NULL DEFAULT 1"
            )

    def _migration_v100(self, cur: sqlite3.Cursor) -> None:
        """v100: library_match_suggestions keeps the best unsure MusicBrainz match per unlinked album."""
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS library_match_suggestions (
                album_id TEXT PRIMARY KEY REFERENCES library_albums(id) ON DELETE CASCADE,
                candidate_json TEXT NOT NULL,
                confidence INTEGER NOT NULL,
                files_found INTEGER NOT NULL,
                file_count INTEGER NOT NULL,
                computed_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP)
            )
            """
        )

    def _migration_v99(self, cur: sqlite3.Cursor) -> None:
        """v99: library_merge_conflicts records album merges blocked by duplicate files or several holders."""
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS library_merge_conflicts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_album_id TEXT NOT NULL REFERENCES library_albums(id) ON DELETE CASCADE,
                holder_album_id TEXT NOT NULL REFERENCES library_albums(id) ON DELETE CASCADE,
                kind TEXT NOT NULL,
                dismissed INTEGER NOT NULL DEFAULT 0,
                detected_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
                UNIQUE(source_album_id, holder_album_id)
            )
            """
        )
        cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_merge_conflicts_source ON library_merge_conflicts(source_album_id)"
        )

    def _migration_v98(self, cur: sqlite3.Cursor) -> None:
        """v98: Add general_settings.default_user_permissions (bitmask new non-admin users start with)."""
        cur.execute("PRAGMA table_info(general_settings)")
        if "default_user_permissions" not in {row[1] for row in cur.fetchall()}:
            cur.execute(
                "ALTER TABLE general_settings ADD COLUMN default_user_permissions INTEGER NOT NULL DEFAULT 34"
            )

    def _migration_v97(self, cur: sqlite3.Cursor) -> None:
        """v97: Expression index on the album date key so the release-date scrubber and sort read an index."""
        cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_lib_albums_date_key ON library_albums("
            "NULLIF(COALESCE(NULLIF(release_date, ''), CAST(year AS TEXT)), ''))"
        )

    def _migration_v96(self, cur: sqlite3.Cursor) -> None:
        """v96: Index library_albums.monitored so library stats count monitored albums without a full scan."""
        cur.execute("CREATE INDEX IF NOT EXISTS idx_lib_albums_monitored ON library_albums(monitored)")

    def _migration_v95(self, cur: sqlite3.Cursor) -> None:
        """v95: Add active_downloads.selected_files (JSON list of {file_index, path}; NULL = whole torrent)."""
        cur.execute("PRAGMA table_info(active_downloads)")
        if "selected_files" not in {row[1] for row in cur.fetchall()}:
            cur.execute("ALTER TABLE active_downloads ADD COLUMN selected_files TEXT")

    def _migration_v94(self, cur: sqlite3.Cursor) -> None:
        """v94: Add pack_scan column to indexers, pack_releases, pack_files, and pack_files_fts."""
        cur.execute("PRAGMA table_info(indexers)")
        if "pack_scan" not in {row[1] for row in cur.fetchall()}:
            cur.execute("ALTER TABLE indexers ADD COLUMN pack_scan TEXT NOT NULL DEFAULT 'off'")
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS pack_releases (
                id TEXT PRIMARY KEY,
                indexer_id TEXT NOT NULL REFERENCES indexers(id) ON DELETE CASCADE,
                guid TEXT NOT NULL,
                title TEXT NOT NULL,
                download_url TEXT,
                magnet_url TEXT,
                info_hash TEXT,
                size_bytes INTEGER,
                seeders INTEGER,
                published_at TEXT,
                file_count INTEGER NOT NULL DEFAULT 0,
                scan_status TEXT NOT NULL DEFAULT 'pending' CHECK (scan_status IN ('pending','scanned','failed','skipped')),
                scan_error TEXT,
                scanned_at TEXT,
                created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP)
            )
            """
        )
        cur.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_pack_releases_indexer_guid ON pack_releases(indexer_id, guid)"
        )
        cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_pack_releases_status ON pack_releases(scan_status)"
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS pack_files (
                pack_id TEXT NOT NULL REFERENCES pack_releases(id) ON DELETE CASCADE,
                file_index INTEGER NOT NULL,
                path TEXT NOT NULL,
                size_bytes INTEGER,
                ext TEXT,
                parsed_artist TEXT,
                parsed_title TEXT,
                PRIMARY KEY (pack_id, file_index)
            )
            """
        )
        cur.execute(
            "CREATE VIRTUAL TABLE IF NOT EXISTS pack_files_fts USING fts5(search, pack_id UNINDEXED, file_index UNINDEXED, tokenize = 'unicode61 remove_diacritics 2')"
        )

    def _migration_v90(self, cur: sqlite3.Cursor) -> None:
        """v90: Add active_downloads.hidden_from_queue (a seeding torrent removed from the queue keeps its row for seed cleanup)."""
        cur.execute("PRAGMA table_info(active_downloads)")
        if "hidden_from_queue" not in {row[1] for row in cur.fetchall()}:
            cur.execute(
                "ALTER TABLE active_downloads ADD COLUMN hidden_from_queue INTEGER NOT NULL DEFAULT 0"
            )

    def _migration_v89(self, cur: sqlite3.Cursor) -> None:
        """v89: Add media_management_settings.allow_multiple_editions (off: a song owned on one release is not fetched again for another)."""
        cur.execute("PRAGMA table_info(media_management_settings)")
        if "allow_multiple_editions" not in {row[1] for row in cur.fetchall()}:
            cur.execute(
                "ALTER TABLE media_management_settings ADD COLUMN allow_multiple_editions INTEGER NOT NULL DEFAULT 0"
            )

    def _migration_v88(self, cur: sqlite3.Cursor) -> None:
        """v88: library_health_findings accepts kind 'long_name' (table rebuild; SQLite cannot alter a CHECK)."""
        cur.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='library_health_findings'"
        )
        row = cur.fetchone()
        if row and row[0] and "'long_name'" in row[0]:
            return

        cur.execute("""
            CREATE TABLE library_health_findings_v88 (
                id TEXT PRIMARY KEY,
                kind TEXT NOT NULL CHECK (kind IN ('server_unindexed', 'server_stale', 'weak_match', 'orphan_torrent', 'cleanup_failed', 'long_name')),
                server_kind TEXT,
                cause TEXT NOT NULL,
                group_key TEXT NOT NULL,
                path TEXT NOT NULL,
                detail_json TEXT,
                first_seen TEXT NOT NULL,
                last_seen TEXT NOT NULL,
                dismissed INTEGER NOT NULL DEFAULT 0,
                UNIQUE (kind, path)
            )
        """)
        cur.execute("""
            INSERT INTO library_health_findings_v88 (
                id, kind, server_kind, cause, group_key, path, detail_json, first_seen, last_seen, dismissed
            )
            SELECT id, kind, server_kind, cause, group_key, path, detail_json, first_seen, last_seen, dismissed
            FROM library_health_findings
        """)
        cur.execute("DROP TABLE library_health_findings")
        cur.execute("ALTER TABLE library_health_findings_v88 RENAME TO library_health_findings")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_lib_health_findings_group ON library_health_findings(group_key)")

    def _migration_v84(self, cur: sqlite3.Cursor) -> None:
        """v84: Add catalog tracking columns to music_requests."""
        cur.execute("PRAGMA table_info(music_requests)")
        existing_cols = {row[1] for row in cur.fetchall()}
        columns = [
            ("catalog_track_id", "TEXT"),
            ("catalog_album_id", "TEXT"),
            ("catalog_seeded_at", "TEXT"),
            ("catalog_seed_status", "TEXT"),
        ]
        for col, col_type in columns:
            if col not in existing_cols:
                cur.execute(f"ALTER TABLE music_requests ADD COLUMN {col} {col_type}")
        cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_music_requests_status_catalog_seeded_at "
            "ON music_requests(status, catalog_seeded_at)"
        )

    def _migration_v83(self, cur: sqlite3.Cursor) -> None:
        """v83: Clear implausible album year and release date sentinels (e.g. Lidarr's year 1 / 0001-01-01)."""
        cur.execute("UPDATE library_albums SET year = NULL WHERE year IS NOT NULL AND year < 1000")
        cur.execute(
            "UPDATE library_albums SET release_date = NULL WHERE release_date LIKE '0001%' OR release_date LIKE '0000%'"
        )
        cur.execute("PRAGMA table_info(library_tracks)")
        if "album_date" in {row[1] for row in cur.fetchall()}:
            cur.execute(
                "UPDATE library_tracks SET album_date = NULL WHERE album_date LIKE '0001%' OR album_date LIKE '0000%'"
            )

    def _migration_v82(self, cur: sqlite3.Cursor) -> None:
        """v82: playlists.sync_fingerprint, the hash of the inputs of the last successful sync (skip-unchanged)."""
        cur.execute("PRAGMA table_info(playlists)")
        if "sync_fingerprint" not in {row[1] for row in cur.fetchall()}:
            cur.execute("ALTER TABLE playlists ADD COLUMN sync_fingerprint TEXT")

    def _migration_v81(self, cur: sqlite3.Cursor) -> None:
        """v81: Tracks list speed: has_file + denormalized sort columns, trigram search table, composite indexes.

        Backfills in rowid batches, then installs the triggers that keep it all in sync (see ``library_track_index``).
        Idempotent: columns are guarded, the FTS table is rebuilt, indexes and triggers are IF NOT EXISTS.
        """
        library_track_index.create_track_index(cur)

    def _migration_v80(self, cur: sqlite3.Cursor) -> None:
        """v80: Add file_fingerprints (AcoustID fingerprint + lookup cache per library file)."""
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS file_fingerprints (
                file_id TEXT PRIMARY KEY REFERENCES library_files(id) ON DELETE CASCADE,
                file_path TEXT NOT NULL,
                size_bytes INTEGER NOT NULL,
                mtime_ns INTEGER NOT NULL,
                duration REAL,
                fingerprint TEXT,
                status TEXT NOT NULL,          -- 'ok' | 'no_result' | 'error'
                matches_json TEXT NOT NULL DEFAULT '[]',
                error TEXT,
                looked_up_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP)
            )
            """
        )

    def _migration_v79(self, cur: sqlite3.Cursor) -> None:
        """v79: Add media_management_settings.rename_artist_folders (off: rename keeps each artist's existing folder)."""
        cur.execute("PRAGMA table_info(media_management_settings)")
        if "rename_artist_folders" not in {row[1] for row in cur.fetchall()}:
            cur.execute(
                "ALTER TABLE media_management_settings ADD COLUMN rename_artist_folders INTEGER NOT NULL DEFAULT 0"
            )

    def _migration_v78(self, cur: sqlite3.Cursor) -> None:
        """v78: Drop media_management_settings.clean_artist_names (it never affected rendered names)."""
        cur.execute("PRAGMA table_info(media_management_settings)")
        if "clean_artist_names" in {row[1] for row in cur.fetchall()}:
            cur.execute("ALTER TABLE media_management_settings DROP COLUMN clean_artist_names")

    def _migration_v77(self, cur: sqlite3.Cursor) -> None:
        """v77: Add library_track_artists (per-track artist credits: primary / featured / remixer)."""
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS library_track_artists (
                track_id TEXT NOT NULL REFERENCES library_tracks(id) ON DELETE CASCADE,
                position INTEGER NOT NULL,
                artist_name TEXT NOT NULL,
                artist_mbid TEXT,
                role TEXT NOT NULL CHECK (role IN ('primary','featured','remixer')),
                join_phrase TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL CHECK (source IN ('musicbrainz','tags','title')),
                PRIMARY KEY (track_id, position)
            )
            """
        )
        cur.execute("CREATE INDEX IF NOT EXISTS idx_lib_track_artists_mbid ON library_track_artists(artist_mbid)")
        cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_lib_track_artists_name ON library_track_artists(lower(artist_name))"
        )

    def _migration_v74(self, cur: sqlite3.Cursor) -> None:
        """v74: Add search_log (one row per indexer/slskd search with its trigger) and active_downloads.remote_state."""
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS search_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
                    source_name TEXT NOT NULL,
                    source_type TEXT NOT NULL,
                    query_artist TEXT,
                    query_title TEXT,
                    query_album TEXT,
                    rung INTEGER NOT NULL DEFAULT 1,
                    result_count INTEGER NOT NULL DEFAULT 0,
                    duration_ms INTEGER NOT NULL DEFAULT 0,
                    error TEXT,
                    trigger_kind TEXT,
                    trigger_ref TEXT,
                    trigger_label TEXT,
                    request_id TEXT,
                    track_id TEXT,
                    album_id TEXT
                );
            """
        )
        cur.execute("CREATE INDEX IF NOT EXISTS idx_search_log_created ON search_log(created_at)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_search_log_source_type ON search_log(source_type)")
        cur.execute("PRAGMA table_info(active_downloads)")
        if "remote_state" not in {row[1] for row in cur.fetchall()}:
            cur.execute("ALTER TABLE active_downloads ADD COLUMN remote_state TEXT")

    def _seed_baseline(self, cur: sqlite3.Cursor) -> None:
        """Seed reference rows and runtime settings for the v71 baseline database."""
        # 1. Native metadata profiles
        cur.executemany(
            "INSERT INTO native_metadata_profiles (id, name, primary_types, secondary_types) VALUES (?, ?, ?, ?)",
            [
                (1, "Studio Albums", '["album"]', '["studio"]'),
                (2, "Studio Albums, EPs & Singles", '["album", "ep", "single"]', '["studio"]'),
                (
                    3,
                    "Everything",
                    '["album", "ep", "single", "broadcast", "other"]',
                    '["studio", "compilation", "soundtrack", "spokenword", "interview", "audiobook", "audio drama", "live", "remix", "dj-mix", "mixtape/street", "demo", "field recording"]',
                ),
            ],
        )

        # 2. Custom formats
        cur.executemany(
            "INSERT INTO custom_formats (id, name, include_in_rename, specifications_json) VALUES (?, ?, ?, ?)",
            [
                (1, "Preferred Groups", 0, '[{"name": "DeVOiD", "implementation": "ReleaseGroupSpecification", "negate": false, "required": false, "fields": {"value": "\\\\bDeVOiD\\\\b"}}, {"name": "PERFECT", "implementation": "ReleaseGroupSpecification", "negate": false, "required": false, "fields": {"value": "\\\\bPERFECT\\\\b"}}, {"name": "ENRiCH", "implementation": "ReleaseGroupSpecification", "negate": false, "required": false, "fields": {"value": "\\\\bENRiCH\\\\b"}}, {"name": "BigFLAC", "implementation": "ReleaseGroupSpecification", "negate": false, "required": false, "fields": {"value": "\\\\bBigFLAC\\\\b"}}, {"name": "GalaxyLossless", "implementation": "ReleaseGroupSpecification", "negate": false, "required": false, "fields": {"value": "\\\\bGalaxyLossless\\\\b"}}, {"name": "MusiCHI", "implementation": "ReleaseGroupSpecification", "negate": false, "required": false, "fields": {"value": "\\\\bMusiCHI\\\\b"}}, {"name": "LoRD", "implementation": "ReleaseGroupSpecification", "negate": false, "required": false, "fields": {"value": "\\\\bLoRD\\\\b"}}]'),
                (2, "CD", 0, '[{"name": "CD", "implementation": "ReleaseTitleSpecification", "negate": false, "required": false, "fields": {"value": "\\\\bCD(?:DA|-?Rip)?\\\\b"}}]'),
                (3, "Lossless", 0, '[{"name": "Lossless", "implementation": "ReleaseTitleSpecification", "negate": false, "required": false, "fields": {"value": "\\\\b(?:FLAC|Lossless|ALAC|APE|WavPack)\\\\b"}}]'),
                (4, "Hi-Res 24bit", 0, '[{"name": "Hi-Res 24bit", "implementation": "ReleaseTitleSpecification", "negate": false, "required": false, "fields": {"value": "24.?bit|Hi.?Res"}}]'),
                (5, "WEB", 0, '[{"name": "WEB", "implementation": "ReleaseTitleSpecification", "negate": false, "required": false, "fields": {"value": "\\\\bWEB\\\\b"}}]'),
                (6, "Vinyl", 0, '[{"name": "Vinyl", "implementation": "ReleaseTitleSpecification", "negate": false, "required": false, "fields": {"value": "\\\\bVinyl\\\\b"}}]'),
                (7, "Mono", 0, '[{"name": "Mono", "implementation": "ReleaseTitleSpecification", "negate": false, "required": false, "fields": {"value": "\\\\bMono\\\\b"}}]'),
                (8, "Censored/Clean", 0, '[{"name": "Censored/Clean", "implementation": "ReleaseTitleSpecification", "negate": false, "required": false, "fields": {"value": "\\\\b(?:Censored|Clean)\\\\b"}}]'),
                (9, "Remastered", 0, '[{"name": "Remastered", "implementation": "ReleaseTitleSpecification", "negate": false, "required": false, "fields": {"value": "[Rr]emaster(?:ed)?"}}]'),
                (10, "Deluxe", 0, '[{"name": "Deluxe", "implementation": "ReleaseTitleSpecification", "negate": false, "required": false, "fields": {"value": "[Dd]eluxe"}}]'),
                (11, "Preferred: cd", 0, '[{"name": "Preferred: cd", "implementation": "ReleaseTitleSpecification", "negate": false, "required": false, "fields": {"value": "\\\\bcd\\\\b|\\\\b(?:cd|cdda|cd-?rip|retail)\\\\b"}}]'),
                (12, "Preferred: web", 0, '[{"name": "Preferred: web", "implementation": "ReleaseTitleSpecification", "negate": false, "required": false, "fields": {"value": "\\\\bweb\\\\b|\\\\b(?:web(?:-?dl|-?rip)?|qobuz|tidal|deezer|itunes|bandcamp|amazon(?:-hd)?)\\\\b"}}]'),
                (13, "Preferred: vinyl", 0, '[{"name": "Preferred: vinyl", "implementation": "ReleaseTitleSpecification", "negate": false, "required": false, "fields": {"value": "\\\\bvinyl\\\\b|\\\\b(?:vinyl|lp|12-inch|record)\\\\b"}}]'),
                (14, "Preferred: remaster", 0, '[{"name": "Preferred: remaster", "implementation": "ReleaseTitleSpecification", "negate": false, "required": false, "fields": {"value": "\\\\bremaster\\\\b|\\\\b(?:remaster(?:ed)?)\\\\b"}}]'),
            ],
        )

        # 3. Release profiles
        cur.executemany(
            "INSERT INTO release_profiles (id, name, enabled, required_json, ignored_json, indexer_ids_json, tags_json, quality_profile_ids_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (1, "Reject bad sources", 1, "[]", '["/transcode(?:d)?/", "/up[-_ ]?(?:conver\\\\w+|sampl\\\\w+)/", "/fake[-_ .]?flac/", "/lossy[-_ ]?(?:master|web|flac)/", "/\\\\bMQA\\\\b/"]', "[]", "[]", "[]"),
                (2, "Ignored tags: Lossless (FLAC)", 1, "[]", '["/\\\\blive\\\\b|\\\\b(?:live)\\\\b/", "/\\\\bbootleg\\\\b|\\\\b(?:bootleg)\\\\b/", "/\\\\btribute\\\\b|\\\\b(?:tribute)\\\\b/", "/\\\\bkaraoke\\\\b|\\\\b(?:karaoke)\\\\b/"]', "[]", "[]", '["profile-lossless"]'),
                (3, "Ignored tags: High Quality (Any)", 1, "[]", '["/\\\\blive\\\\b|\\\\b(?:live)\\\\b/", "/\\\\bbootleg\\\\b|\\\\b(?:bootleg)\\\\b/"]', "[]", "[]", '["profile-high-quality"]'),
                (4, "Ignored tags: Standard MP3", 1, "[]", '["/\\\\blive\\\\b|\\\\b(?:live)\\\\b/", "/\\\\bbootleg\\\\b|\\\\b(?:bootleg)\\\\b/"]', "[]", "[]", '["profile-standard-mp3"]'),
            ],
        )

        # 4. Delay profiles
        cur.executemany(
            "INSERT INTO delay_profiles (id, name, order_idx, preferred_protocol, usenet_delay_min, torrent_delay_min, soulseek_delay_min, bypass_if_highest_quality, bypass_if_above_score, tags_json, is_default) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (1, "Default", 0, "usenet", 0, 0, 0, 1, None, "[]", 1),
            ],
        )

        # Align custom_formats autoincrement sequence with pre-squash migration behavior
        cur.execute("UPDATE sqlite_sequence SET seq = 16 WHERE name = 'custom_formats'")

        # 5. Quality definitions
        cur.executemany(
            "INSERT INTO quality_definitions (quality, title, min_kbps, preferred_kbps, max_kbps) VALUES (?, ?, ?, ?, ?)",
            [
                ("FLAC 24bit", "FLAC 24bit", 0.0, 2000.0, 9500.0),
                ("FLAC 16bit", "FLAC 16bit", 0.0, 895.0, 1400.0),
                ("ALAC", "ALAC", 0.0, 900.0, 1600.0),
                ("WAV/AIFF", "WAV/AIFF", 1300.0, 1411.0, 5000.0),
                ("MP3 320", "MP3 320", 290.0, 320.0, 400.0),
                ("MP3 V0", "MP3 V0", 160.0, 245.0, 400.0),
                ("MP3 V1", "MP3 V1", 150.0, 225.0, 320.0),
                ("AAC 256", "AAC 256", 200.0, 256.0, 280.0),
                ("Opus", "Opus", 64.0, 160.0, 256.0),
                ("OGG Vorbis", "OGG Vorbis", 96.0, 192.0, 320.0),
                ("AAC (other)", "AAC (other)", 96.0, 192.0, 320.0),
                ("MP3 192", "MP3 192", 150.0, 192.0, 210.0),
                ("MP3 V2", "MP3 V2", 130.0, 190.0, 280.0),
                ("Unknown", "Unknown", 0.0, 195.0, 350.0),
            ],
        )

        # 6. Quality profiles (inserted in specific order to match rowid ordering in reference dump)
        cur.executemany(
            "INSERT INTO quality_profiles (id, name, cutoff, items_json, preferred_tags_json, ignored_tags_json, min_size_mb, max_size_mb, is_default, custom_formats_json, min_score, upgrade_allowed, format_items_json, min_format_score, cutoff_format_score, min_upgrade_format_score) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    "profile-lossless",
                    "Lossless (FLAC)",
                    "FLAC 16bit",
                    '[{"type": "quality", "quality": "FLAC 24bit", "allowed": true}, {"type": "quality", "quality": "FLAC 16bit", "allowed": true}, {"type": "quality", "quality": "ALAC", "allowed": true}, {"type": "quality", "quality": "MP3 320", "allowed": false}, {"type": "quality", "quality": "AAC 256", "allowed": false}, {"type": "quality", "quality": "MP3 V0", "allowed": false}, {"type": "quality", "quality": "MP3 192", "allowed": false}, {"type": "quality", "quality": "MP3 V2", "allowed": false}, {"type": "quality", "quality": "Unknown", "allowed": false}, {"type": "quality", "quality": "WAV/AIFF", "allowed": false}, {"type": "quality", "quality": "MP3 V1", "allowed": false}, {"type": "quality", "quality": "AAC (other)", "allowed": false}, {"type": "quality", "quality": "Opus", "allowed": false}, {"type": "quality", "quality": "OGG Vorbis", "allowed": false}]',
                    '["cd", "web", "vinyl", "remaster"]',
                    '["live", "bootleg", "tribute", "karaoke"]',
                    None,
                    None,
                    1,
                    None,
                    None,
                    1,
                    '[{"format_id": 1, "score": 100}, {"format_id": 2, "score": 10}, {"format_id": 3, "score": 10}, {"format_id": 4, "score": 15}, {"format_id": 5, "score": 5}, {"format_id": 6, "score": -50}, {"format_id": 7, "score": -10}, {"format_id": 8, "score": -15}, {"format_id": 9, "score": 0}, {"format_id": 10, "score": 0}, {"format_id": 11, "score": 50}, {"format_id": 12, "score": 50}, {"format_id": 13, "score": 50}, {"format_id": 14, "score": 50}]',
                    -100,
                    0,
                    1,
                ),
                (
                    "profile-high-quality",
                    "High Quality (Any)",
                    "FLAC 16bit",
                    '[{"type": "quality", "quality": "FLAC 24bit", "allowed": true}, {"type": "quality", "quality": "FLAC 16bit", "allowed": true}, {"type": "quality", "quality": "ALAC", "allowed": true}, {"type": "quality", "quality": "MP3 320", "allowed": true}, {"type": "quality", "quality": "AAC 256", "allowed": true}, {"type": "quality", "quality": "MP3 V0", "allowed": true}, {"type": "quality", "quality": "MP3 192", "allowed": false}, {"type": "quality", "quality": "MP3 V2", "allowed": false}, {"type": "quality", "quality": "Unknown", "allowed": false}, {"type": "quality", "quality": "WAV/AIFF", "allowed": false}, {"type": "quality", "quality": "MP3 V1", "allowed": false}, {"type": "quality", "quality": "AAC (other)", "allowed": false}, {"type": "quality", "quality": "Opus", "allowed": false}, {"type": "quality", "quality": "OGG Vorbis", "allowed": false}]',
                    '["cd", "web"]',
                    '["live", "bootleg"]',
                    None,
                    None,
                    0,
                    None,
                    None,
                    1,
                    '[{"format_id": 1, "score": 100}, {"format_id": 2, "score": 10}, {"format_id": 3, "score": 10}, {"format_id": 4, "score": 15}, {"format_id": 5, "score": 5}, {"format_id": 6, "score": -50}, {"format_id": 7, "score": -10}, {"format_id": 8, "score": -15}, {"format_id": 9, "score": 0}, {"format_id": 10, "score": 0}, {"format_id": 11, "score": 50}, {"format_id": 12, "score": 50}]',
                    -100,
                    0,
                    1,
                ),
                (
                    "profile-standard-mp3",
                    "Standard MP3",
                    "MP3 320",
                    '[{"type": "quality", "quality": "FLAC 24bit", "allowed": false}, {"type": "quality", "quality": "FLAC 16bit", "allowed": false}, {"type": "quality", "quality": "ALAC", "allowed": false}, {"type": "quality", "quality": "MP3 320", "allowed": true}, {"type": "quality", "quality": "MP3 V0", "allowed": true}, {"type": "quality", "quality": "AAC 256", "allowed": true}, {"type": "quality", "quality": "MP3 192", "allowed": true}, {"type": "quality", "quality": "MP3 V2", "allowed": false}, {"type": "quality", "quality": "Unknown", "allowed": false}, {"type": "quality", "quality": "WAV/AIFF", "allowed": false}, {"type": "quality", "quality": "MP3 V1", "allowed": false}, {"type": "quality", "quality": "AAC (other)", "allowed": false}, {"type": "quality", "quality": "Opus", "allowed": false}, {"type": "quality", "quality": "OGG Vorbis", "allowed": false}]',
                    "[]",
                    '["live", "bootleg"]',
                    None,
                    None,
                    0,
                    None,
                    None,
                    1,
                    '[{"format_id": 1, "score": 100}, {"format_id": 2, "score": 10}, {"format_id": 3, "score": 10}, {"format_id": 4, "score": 15}, {"format_id": 5, "score": 5}, {"format_id": 6, "score": -50}, {"format_id": 7, "score": -10}, {"format_id": 8, "score": -15}, {"format_id": 9, "score": 0}, {"format_id": 10, "score": 0}]',
                    -100,
                    0,
                    1,
                ),
            ],
        )

        # 7. General settings
        cur.execute(
            "INSERT INTO general_settings (id, api_key) VALUES (1, ?)",
            (secrets.token_hex(16),),
        )

        # 8. Media management settings (naming formats come from the schema defaults = the Trackseerr preset)
        cur.execute(
            """
            INSERT INTO media_management_settings (
                id, mb_mirror_url, add_monitor_option, seed_complete_action
            ) VALUES (
                1,
                'https://api.brainzmash.cc',
                'existing',
                'keep'
            )
            """
        )

        # 9. Lidarr settings
        cur.execute("INSERT INTO lidarr_settings (id) VALUES (1)")

        # 10. KV store
        cur.execute("INSERT INTO kv_store (key, value) VALUES ('library_health_weekly', 'true')")

    def _dedupe_library_tracks(self, cur: sqlite3.Cursor) -> int:
        """Merges duplicate track rows into one survivor per group and returns how many rows were removed.

        Two rows are duplicates when they share an album and a non-empty foreign track id, or share album, disc,
        number and a NON-EMPTY clean title and both have a known duration within ``_TRACK_DURATION_TOLERANCE``
        seconds (disc and number default to 1 in the schema, so they alone prove nothing; an unknown duration never
        merges on the tuple). The survivor is the row that owns files, then the oldest. ``library_files`` /
        ``active_downloads`` / ``download_history`` are repointed first so nothing cascades away; a monitored
        duplicate keeps the survivor monitored, and the survivor's missing foreign_track_id / mb_recording_id /
        isrc are backfilled from the duplicates.
        """
        logger.info("[boot] migrations: scanning library_tracks for duplicate rows")
        removed = 0
        groups: list[list[str]] = []
        cur.execute(
            "SELECT GROUP_CONCAT(id, char(31)) FROM library_tracks WHERE foreign_track_id IS NOT NULL "
            "AND foreign_track_id != '' GROUP BY album_id, foreign_track_id HAVING COUNT(*) > 1"
        )
        groups += [str(r[0]).split("\x1f") for r in cur.fetchall()]
        cur.execute(
            "SELECT id, album_id, disc_number, track_number, clean_title, duration_seconds FROM library_tracks "
            "WHERE clean_title != '' AND duration_seconds IS NOT NULL "
            "ORDER BY album_id, disc_number, track_number, clean_title, duration_seconds"
        )
        cluster: list[str] = []
        anchor: Optional[tuple[Any, ...]] = None
        for tid, alb, disc, num, clean, dur in cur.fetchall() + [(None, None, None, None, None, None)]:
            same = (
                anchor is not None
                and tid is not None
                and anchor[:4] == (alb, disc, num, clean)
                and abs(float(dur) - anchor[4]) <= _TRACK_DURATION_TOLERANCE
            )
            if same:
                cluster.append(str(tid))
                continue
            if len(cluster) > 1:
                groups.append(cluster)
            cluster = [str(tid)] if tid is not None else []
            anchor = (alb, disc, num, clean, float(dur)) if tid is not None else None
        gone: set[str] = set()
        for ids in groups:
            ids = [i for i in ids if i not in gone]
            if len(ids) < 2:
                continue
            marks = ",".join("?" for _ in ids)
            cur.execute(
                f"SELECT t.id, "
                f"(SELECT COUNT(*) FROM library_files f WHERE f.track_id = t.id) AS nfiles "
                f"FROM library_tracks t WHERE t.id IN ({marks}) ORDER BY nfiles DESC, t.created_at ASC, t.rowid ASC",
                ids,
            )
            rows = cur.fetchall()
            keep = str(rows[0][0])
            dupes = [str(r[0]) for r in rows[1:]]
            _merge_track_rows(cur, keep, dupes)
            gone.update(dupes)
            removed += len(dupes)
        return removed

    @staticmethod
    def _seed_download_history(cur: sqlite3.Cursor) -> int:
        """Backfills ``download_history`` from terminal ``active_downloads`` rows (grab + terminal event).

        Idempotent: seeded ids are deterministic (``seed-<download id>-<event>``) and inserted with
        ``INSERT OR IGNORE``, so running it again adds nothing. Returns the number of rows inserted.
        """
        before = cur.execute("SELECT COUNT(*) FROM download_history").fetchone()[0]
        cur.execute(
            """
            INSERT OR IGNORE INTO download_history (
                id, event, download_id, request_id, track_id, album_id, item_type, artist, title, release_title,
                quality, indexer, protocol, client, info_hash, message, created_at
            )
            SELECT 'seed-' || d.id || '-grabbed', 'grabbed', d.id, d.request_id, d.track_id, d.album_id, d.item_type,
                   d.artist, d.title, d.title, d.quality, d.indexer, d.protocol, c.name, d.download_hash,
                   'Grabbed (backfilled)', COALESCE(d.created_at, CURRENT_TIMESTAMP)
            FROM active_downloads d LEFT JOIN download_clients c ON c.id = d.client_id
            WHERE d.status IN ('failed', 'imported')
            """
        )
        cur.execute(
            """
            INSERT OR IGNORE INTO download_history (
                id, event, download_id, request_id, track_id, album_id, item_type, artist, title, release_title,
                quality, indexer, protocol, client, info_hash, message, created_at
            )
            SELECT 'seed-' || d.id || '-' || d.status,
                   CASE d.status WHEN 'imported' THEN 'imported' ELSE 'failed' END,
                   d.id, d.request_id, d.track_id, d.album_id, d.item_type,
                   d.artist, d.title, d.title, d.quality, d.indexer, d.protocol, c.name, d.download_hash,
                   COALESCE(d.error_message, CASE d.status WHEN 'imported' THEN 'Imported (backfilled)' END),
                   COALESCE(d.updated_at, d.created_at, CURRENT_TIMESTAMP)
            FROM active_downloads d LEFT JOIN download_clients c ON c.id = d.client_id
            WHERE d.status IN ('failed', 'imported')
            """
        )
        after = cur.execute("SELECT COUNT(*) FROM download_history").fetchone()[0]
        return int(after - before)

    def seed_download_history(self) -> int:
        """Public, idempotent re-run of the history backfill (see ``_seed_download_history``)."""
        with self._lock:
            cur = self.conn.cursor()
            inserted = self._seed_download_history(cur)
            self.conn.commit()
            return inserted
