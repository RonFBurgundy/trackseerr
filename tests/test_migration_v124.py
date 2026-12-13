"""v124 migration: inbox_folder_path and inbox_auto_import on media_management_settings."""

from pathlib import Path

from trackseerr.storage import SCHEMA_VERSION, Database


def test_schema_version_is_at_least_124() -> None:
    assert SCHEMA_VERSION >= 124


def test_migration_v124_adds_inbox_columns_and_is_idempotent(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "v124.db"))
    try:
        cur = db.conn.cursor()
        cur.execute("ALTER TABLE media_management_settings DROP COLUMN inbox_folder_path")
        cur.execute("ALTER TABLE media_management_settings DROP COLUMN inbox_auto_import")
        db.conn.commit()

        db._migration_v124(cur)
        db._migration_v124(cur)
        db.conn.commit()

        cols = {row[1] for row in cur.execute("PRAGMA table_info(media_management_settings)").fetchall()}
        assert "inbox_folder_path" in cols
        assert "inbox_auto_import" in cols
        settings = db.get_media_management_settings()
        assert settings["inbox_folder_path"] == ""
        assert settings["inbox_auto_import"] is True
    finally:
        db.close()


def _defs(db: Database, table: str) -> dict[str, tuple]:
    """Column definitions by name (type, notnull, default, pk); ALTER TABLE migrations append, so order is ignored."""
    return {r[1]: (r[2], r[3], r[4], r[5]) for r in db.conn.execute(f"PRAGMA table_info({table})").fetchall()}


def test_fresh_schema_matches_migration_v124(tmp_path: Path) -> None:
    fresh = Database(str(tmp_path / "fresh.db"))
    migrated = Database(str(tmp_path / "migrated.db"))
    try:
        cur = migrated.conn.cursor()
        cur.execute("ALTER TABLE media_management_settings DROP COLUMN inbox_folder_path")
        cur.execute("ALTER TABLE media_management_settings DROP COLUMN inbox_auto_import")
        migrated._migration_v124(cur)
        migrated.conn.commit()

        assert _defs(fresh, "media_management_settings") == _defs(migrated, "media_management_settings")
    finally:
        fresh.close()
        migrated.close()
