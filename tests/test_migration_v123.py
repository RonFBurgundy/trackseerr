"""v123 migration: library_albums.collecting_since."""

from pathlib import Path

from trackseerr.storage import SCHEMA_VERSION, Database


def test_schema_version_is_at_least_123() -> None:
    assert SCHEMA_VERSION >= 123


def test_migration_v123_adds_collecting_since_and_is_idempotent(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "v123.db"))
    try:
        cur = db.conn.cursor()
        cur.execute("ALTER TABLE library_albums DROP COLUMN collecting_since")
        db.conn.commit()

        db._migration_v123(cur)
        db._migration_v123(cur)
        db.conn.commit()

        cols = {row[1] for row in cur.execute("PRAGMA table_info(library_albums)").fetchall()}
        assert "collecting_since" in cols
    finally:
        db.close()


def test_fresh_schema_matches_migration_v123(tmp_path: Path) -> None:
    fresh = Database(str(tmp_path / "fresh.db"))
    migrated = Database(str(tmp_path / "migrated.db"))
    try:
        cur = migrated.conn.cursor()
        cur.execute("ALTER TABLE library_albums DROP COLUMN collecting_since")
        migrated._migration_v123(cur)
        migrated.conn.commit()

        fresh_info = [tuple(r) for r in fresh.conn.execute("PRAGMA table_info(library_albums)").fetchall()]
        mig_info = [tuple(r) for r in migrated.conn.execute("PRAGMA table_info(library_albums)").fetchall()]
        assert fresh_info == mig_info
    finally:
        fresh.close()
        migrated.close()
