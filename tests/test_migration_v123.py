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


def _defs(db: Database, table: str) -> dict[str, tuple]:
    """Column definitions by name (type, notnull, default, pk); ALTER TABLE migrations append, so order is ignored."""
    return {r[1]: (r[2], r[3], r[4], r[5]) for r in db.conn.execute(f"PRAGMA table_info({table})").fetchall()}


def test_fresh_schema_matches_migration_v123(tmp_path: Path) -> None:
    fresh = Database(str(tmp_path / "fresh.db"))
    migrated = Database(str(tmp_path / "migrated.db"))
    try:
        cur = migrated.conn.cursor()
        cur.execute("ALTER TABLE library_albums DROP COLUMN collecting_since")
        migrated._migration_v123(cur)
        migrated.conn.commit()

        fresh_defs = _defs(fresh, "library_albums")
        mig_defs = _defs(migrated, "library_albums")
        assert set(fresh_defs) == set(mig_defs)
        assert fresh_defs["collecting_since"] == mig_defs["collecting_since"]
        assert fresh_defs == mig_defs
    finally:
        fresh.close()
        migrated.close()
