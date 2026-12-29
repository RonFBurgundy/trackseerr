"""v146 migration: partial and composite indexes for unowned-art cleanup and precache queries."""

from pathlib import Path

from trackseerr.storage import SCHEMA_VERSION, Database

_V146_INDEXES = {
    "idx_lib_tracks_owned_album",
    "idx_lib_albums_monitored_id",
    "idx_lib_artists_monitored_id",
}


def test_v146_indexes_exist(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "v146.db"))
    try:
        assert SCHEMA_VERSION >= 146
        names = {
            r[0]
            for r in db.conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'").fetchall()
        }
        assert _V146_INDEXES.issubset(names)
    finally:
        db.close()


def test_migration_v146_idempotent(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "v146b.db"))
    try:
        db._migration_v146(db.conn.cursor())
        names = {
            r[0]
            for r in db.conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'").fetchall()
        }
        assert _V146_INDEXES.issubset(names)
    finally:
        db.close()


def test_unowned_album_query_plan_uses_owned_index_without_temp_btree(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "v146_plan.db"))
    try:
        stat1 = db.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name = 'sqlite_stat1'"
        ).fetchone()
        assert stat1 is None

        where = db._unowned_art_where("album")
        sql = (
            "EXPLAIN QUERY PLAN "
            "SELECT id, path, cover_url AS url, art_version, art_last_served_at "
            f"FROM library_albums WHERE {where} AND id > ? ORDER BY id LIMIT ?"
        )
        details = [str(r["detail"]) for r in db.conn.execute(sql, ("", 500)).fetchall()]
        joined = "\n".join(details)
        assert "idx_lib_tracks_owned_album" in joined
        assert "USE TEMP B-TREE" not in joined
    finally:
        db.close()
