"""v120 migration: for_me_snapshots table."""

from pathlib import Path

from trackseerr.storage import SCHEMA_VERSION, Database


def test_schema_version_is_at_least_120() -> None:
    assert SCHEMA_VERSION >= 120


def test_migration_v120_creates_for_me_snapshots_and_is_idempotent(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "v120.db"))
    try:
        cur = db.conn.cursor()
        cur.execute("DROP TABLE IF EXISTS for_me_snapshots")
        db.conn.commit()

        db._migration_v120(cur)
        db._migration_v120(cur)
        db.conn.commit()

        cols = {row[1] for row in cur.execute("PRAGMA table_info(for_me_snapshots)").fetchall()}
        assert cols == {"user_id", "payload", "built_at"}
    finally:
        db.close()


def test_fresh_schema_matches_migration_v120(tmp_path: Path) -> None:
    fresh = Database(str(tmp_path / "fresh.db"))
    migrated = Database(str(tmp_path / "migrated.db"))
    try:
        cur = migrated.conn.cursor()
        cur.execute("DROP TABLE for_me_snapshots")
        migrated._migration_v120(cur)
        migrated.conn.commit()

        fresh_info = [tuple(r) for r in fresh.conn.execute("PRAGMA table_info(for_me_snapshots)").fetchall()]
        mig_info = [tuple(r) for r in migrated.conn.execute("PRAGMA table_info(for_me_snapshots)").fetchall()]
        assert fresh_info == mig_info
    finally:
        fresh.close()
        migrated.close()
