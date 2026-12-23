"""v135 migration: edition_mismatch finding kind and the Self-Heal retag setting."""

import sqlite3
from pathlib import Path

import pytest

from trackseerr.storage import SCHEMA_VERSION, Database


def test_schema_version_is_at_least_135() -> None:
    assert SCHEMA_VERSION >= 135


def test_self_heal_retag_defaults_on(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "v135.db"))
    try:
        cols = {r[1] for r in db.conn.execute("PRAGMA table_info(media_management_settings)").fetchall()}
        assert "self_heal_retag" in cols
        assert db.get_media_management_settings()["self_heal_retag"] is True
    finally:
        db.close()


def test_edition_mismatch_kind_accepted(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "v135_kind.db"))
    try:
        db.conn.execute(
            "INSERT INTO library_health_findings (id, kind, cause, group_key, path, first_seen, last_seen) "
            "VALUES ('x', 'edition_mismatch', 'edition_mismatch', 'album:1', '/m/a', 't', 't')"
        )
        with pytest.raises(sqlite3.IntegrityError):
            db.conn.execute(
                "INSERT INTO library_health_findings (id, kind, cause, group_key, path, first_seen, last_seen) "
                "VALUES ('y', 'bogus', 'c', 'g', '/m/b', 't', 't')"
            )
    finally:
        db.close()


def test_migration_rebuilds_old_table_keeping_rows_and_is_idempotent(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "v135_old.db"))
    try:
        cur = db.conn.cursor()
        cur.execute("DROP TABLE library_health_findings")
        cur.execute("""
            CREATE TABLE library_health_findings (
                id TEXT PRIMARY KEY,
                kind TEXT NOT NULL CHECK (kind IN ('server_unindexed', 'server_stale', 'weak_match', 'orphan_torrent', 'cleanup_failed', 'long_name')),
                server_kind TEXT, cause TEXT NOT NULL, group_key TEXT NOT NULL, path TEXT NOT NULL, detail_json TEXT,
                first_seen TEXT NOT NULL, last_seen TEXT NOT NULL, dismissed INTEGER NOT NULL DEFAULT 0,
                UNIQUE (kind, path)
            )
        """)
        cur.execute(
            "INSERT INTO library_health_findings (id, kind, cause, group_key, path, first_seen, last_seen, dismissed) "
            "VALUES ('keep', 'long_name', 'name_too_long', 'g', '/m/keep', 't1', 't2', 1)"
        )
        db.conn.commit()

        db._migration_v135(cur)
        db._migration_v135(cur)
        db.conn.commit()

        row = db.conn.execute("SELECT kind, path, dismissed, first_seen FROM library_health_findings").fetchall()
        assert [tuple(r) for r in row] == [("long_name", "/m/keep", 1, "t1")]
        db.conn.execute(
            "INSERT INTO library_health_findings (id, kind, cause, group_key, path, first_seen, last_seen) "
            "VALUES ('n', 'edition_mismatch', 'edition_mismatch', 'album:1', '/m/a', 't', 't')"
        )
        with pytest.raises(sqlite3.IntegrityError):
            db.conn.execute(
                "INSERT INTO library_health_findings (id, kind, cause, group_key, path, first_seen, last_seen) "
                "VALUES ('d', 'long_name', 'c', 'g', '/m/keep', 't', 't')"
            )
        idx = {r[1] for r in db.conn.execute("PRAGMA index_list(library_health_findings)").fetchall()}
        assert "idx_lib_health_findings_group" in idx
    finally:
        db.close()
