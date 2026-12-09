"""v119 migration: slskd_user_stats, slskd_pinned_sources, and slskd_challenges.surfaced."""

from pathlib import Path

from trackseerr.storage import SCHEMA_VERSION, Database


def test_schema_version_is_at_least_119() -> None:
    assert SCHEMA_VERSION >= 119


def test_migration_v119_adds_tables_indexes_and_surfaced_column_and_is_idempotent(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "v119.db"))
    try:
        cur = db.conn.cursor()
        # Simulate a v118-shaped schema without v119 tables or slskd_challenges.surfaced.
        cur.execute("DROP TABLE IF EXISTS slskd_user_stats")
        cur.execute("DROP TABLE IF EXISTS slskd_pinned_sources")
        cur.execute("DROP TABLE IF EXISTS slskd_challenges")
        cur.execute(
            """
            CREATE TABLE slskd_challenges (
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
        cur.execute(
            """
            INSERT INTO slskd_challenges (id, client_id, username, message_id, message, received_at)
            VALUES ('chal-1', 'cl-1', 'bob', 'm-1', 'say hi', '2026-01-01T00:00:00+00:00')
            """
        )
        db.conn.commit()

        db._migration_v119(cur)
        db._migration_v119(cur)
        db.conn.commit()

        stats_cols = {row[1] for row in cur.execute("PRAGMA table_info(slskd_user_stats)").fetchall()}
        assert stats_cols == {"username_lower", "attempts", "successes", "window_started_at"}

        pin_cols = {row[1] for row in cur.execute("PRAGMA table_info(slskd_pinned_sources)").fetchall()}
        assert pin_cols == {
            "release_id",
            "track_id",
            "album_id",
            "request_id",
            "username",
            "filename",
            "size_bytes",
            "title",
            "artist",
            "quality",
            "score",
            "strikes",
            "retry_after",
            "last_tried_at",
            "created_at",
        }

        idx_names = {
            row[0]
            for row in cur.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index' AND name IN ('idx_slskd_pins_track', 'idx_slskd_pins_retry')"
            ).fetchall()
        }
        assert idx_names == {"idx_slskd_pins_track", "idx_slskd_pins_retry"}

        chal_cols = {row[1] for row in cur.execute("PRAGMA table_info(slskd_challenges)").fetchall()}
        assert "surfaced" in chal_cols

        surfaced = cur.execute("SELECT surfaced FROM slskd_challenges WHERE id = 'chal-1'").fetchone()[0]
        assert surfaced == 1
    finally:
        db.close()


def test_fresh_schema_matches_migration_v119(tmp_path: Path) -> None:
    fresh = Database(str(tmp_path / "fresh.db"))
    migrated = Database(str(tmp_path / "migrated.db"))
    try:
        cur = migrated.conn.cursor()
        cur.execute("DROP TABLE slskd_user_stats")
        cur.execute("DROP TABLE slskd_pinned_sources")
        cur.execute("DROP TABLE slskd_challenges")
        cur.execute(
            """
            CREATE TABLE slskd_challenges (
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
        migrated._migration_v119(cur)
        migrated.conn.commit()

        for table in ("slskd_user_stats", "slskd_pinned_sources", "slskd_challenges"):
            fresh_info = [tuple(r) for r in fresh.conn.execute(f"PRAGMA table_info({table})").fetchall()]
            mig_info = [tuple(r) for r in migrated.conn.execute(f"PRAGMA table_info({table})").fetchall()]
            assert fresh_info == mig_info, f"schema mismatch for {table}"

        fresh_indexes = {
            row[0]
            for row in fresh.conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index' AND name NOT LIKE 'sqlite_autoindex_%'"
            ).fetchall()
        }
        mig_indexes = {
            row[0]
            for row in migrated.conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index' AND name NOT LIKE 'sqlite_autoindex_%'"
            ).fetchall()
        }
        assert fresh_indexes - {"idx_slskd_challenges_status"} == mig_indexes
        assert "idx_active_downloads_request" in mig_indexes
    finally:
        fresh.close()
        migrated.close()
