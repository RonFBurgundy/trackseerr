"""v134 migration: tag-writing options in media_management_settings."""

from pathlib import Path

from trackseerr.storage import SCHEMA_VERSION, Database


def test_schema_version_is_at_least_134() -> None:
    assert SCHEMA_VERSION >= 134


def test_migration_v134_adds_tag_columns_with_defaults(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "v134.db"))
    try:
        cols = {
            row[1]
            for row in db.conn.execute("PRAGMA table_info(media_management_settings)").fetchall()
        }
        assert {
            "tag_date_source",
            "id3_version",
            "tag_genre",
            "tag_sort_names",
            "tag_featured_artists",
        } <= cols

        settings = db.get_media_management_settings()
        assert settings["tag_date_source"] == "original"
        assert settings["id3_version"] == "2.4"
        assert settings["tag_genre"] == "off"
        assert settings["tag_sort_names"] is False
        assert settings["tag_featured_artists"] == "same_as_files"
    finally:
        db.close()


def test_migration_v134_is_idempotent(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "v134_idem.db"))
    try:
        cur = db.conn.cursor()
        db._migration_v134(cur)
        db.conn.commit()
    finally:
        db.close()
