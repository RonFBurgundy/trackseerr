"""v121 migration: discover_row_prefs table."""

from pathlib import Path

from trackseerr.storage import SCHEMA_VERSION, Database


def test_schema_version_is_at_least_121() -> None:
    assert SCHEMA_VERSION >= 121


def test_migration_v121_creates_discover_row_prefs_and_is_idempotent(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "v121.db"))
    try:
        cur = db.conn.cursor()
        cur.execute("DROP TABLE IF EXISTS discover_row_prefs")
        db.conn.commit()

        db._migration_v121(cur)
        db._migration_v121(cur)
        db.conn.commit()

        cols = {row[1] for row in cur.execute("PRAGMA table_info(discover_row_prefs)").fetchall()}
        assert cols == {"user_id", "row_key", "position", "hidden"}
    finally:
        db.close()


def test_fresh_schema_matches_migration_v121(tmp_path: Path) -> None:
    fresh = Database(str(tmp_path / "fresh.db"))
    migrated = Database(str(tmp_path / "migrated.db"))
    try:
        cur = migrated.conn.cursor()
        cur.execute("DROP TABLE discover_row_prefs")
        migrated._migration_v121(cur)
        migrated.conn.commit()

        fresh_info = [tuple(r) for r in fresh.conn.execute("PRAGMA table_info(discover_row_prefs)").fetchall()]
        mig_info = [tuple(r) for r in migrated.conn.execute("PRAGMA table_info(discover_row_prefs)").fetchall()]
        assert fresh_info == mig_info
    finally:
        fresh.close()
        migrated.close()
