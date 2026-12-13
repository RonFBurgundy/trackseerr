"""v125 migration: album_physical_copies, library_albums.physical_plan, library_files.source columns."""

from pathlib import Path

from trackseerr.storage import SCHEMA_VERSION, Database


def _cols(db: Database, table: str) -> list[tuple]:
    return [tuple(r) for r in db.conn.execute(f"PRAGMA table_info({table})").fetchall()]


def _undo_v125(db: Database) -> None:
    db.conn.execute("DROP TABLE album_physical_copies")
    db.conn.execute("ALTER TABLE library_albums DROP COLUMN physical_plan")
    db.conn.execute("ALTER TABLE library_files DROP COLUMN source")
    db.conn.execute("ALTER TABLE library_files DROP COLUMN source_store")
    db.conn.commit()


def test_schema_version_is_at_least_125() -> None:
    assert SCHEMA_VERSION >= 125


def test_migration_v125_adds_objects_and_is_idempotent(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "v125.db"))
    try:
        _undo_v125(db)
        cur = db.conn.cursor()
        db._migration_v125(cur)
        db._migration_v125(cur)
        db.conn.commit()

        assert "physical_plan" in {c[1] for c in _cols(db, "library_albums")}
        assert {"source", "source_store"} <= {c[1] for c in _cols(db, "library_files")}
        assert {c[1] for c in _cols(db, "album_physical_copies")} == {"album_id", "format", "added_at"}
        indexes = {r[1] for r in db.conn.execute("PRAGMA index_list(album_physical_copies)").fetchall()}
        assert "idx_album_physical_format" in indexes
    finally:
        db.close()


def test_format_check_constraint_and_cascade(tmp_path: Path) -> None:
    import sqlite3

    import pytest

    db = Database(str(tmp_path / "v125c.db"))
    try:
        db.upsert_library_artist({"id": "a", "name": "A"})
        db.upsert_library_album({"id": "al", "artist_id": "a", "title": "T"})
        with pytest.raises(sqlite3.IntegrityError):
            db.conn.execute("INSERT INTO album_physical_copies (album_id, format) VALUES ('al', 'minidisc')")
        db.conn.rollback()
        db.conn.execute("INSERT INTO album_physical_copies (album_id, format) VALUES ('al', 'cd')")
        db.conn.execute("DELETE FROM library_albums WHERE id = 'al'")
        db.conn.commit()
        assert db.conn.execute("SELECT COUNT(*) FROM album_physical_copies").fetchone()[0] == 0
    finally:
        db.close()


def _defs(db: Database, table: str) -> dict[str, tuple]:
    """Column definitions by name (type, notnull, default, pk); ALTER TABLE migrations append, so order is ignored."""
    return {r[1]: (r[2], r[3], r[4], r[5]) for r in db.conn.execute(f"PRAGMA table_info({table})").fetchall()}


def test_fresh_schema_matches_migration_v125(tmp_path: Path) -> None:
    fresh = Database(str(tmp_path / "fresh.db"))
    migrated = Database(str(tmp_path / "migrated.db"))
    try:
        _undo_v125(migrated)
        migrated._migration_v125(migrated.conn.cursor())
        migrated.conn.commit()
        for table in ("library_albums", "library_files", "album_physical_copies"):
            assert _defs(fresh, table) == _defs(migrated, table), table
    finally:
        fresh.close()
        migrated.close()
