"""v145 migration: art_last_served_at column on library_albums and library_artists."""

from pathlib import Path

from trackseerr.storage import SCHEMA_VERSION, Database


def test_art_last_served_columns(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "v145.db"))
    try:
        assert SCHEMA_VERSION >= 145
        for table in ("library_albums", "library_artists"):
            cols = {r[1] for r in db.conn.execute(f"PRAGMA table_info({table})").fetchall()}
            assert "art_last_served_at" in cols
    finally:
        db.close()


def test_migration_v145_idempotent(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "v145b.db"))
    try:
        db._migration_v145(db.conn.cursor())
        for table in ("library_albums", "library_artists"):
            cols = {r[1] for r in db.conn.execute(f"PRAGMA table_info({table})").fetchall()}
            assert "art_last_served_at" in cols
    finally:
        db.close()
