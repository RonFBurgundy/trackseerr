"""v116 migration: recompute stored clean names with the shared accent/fraction fold."""

from pathlib import Path

from trackseerr.storage import SCHEMA_VERSION, Database


def test_schema_version_is_at_least_116() -> None:
    assert SCHEMA_VERSION >= 116


def test_migration_v116_recomputes_clean_names_and_is_idempotent(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "v116.db"))
    try:
        artist = db.upsert_library_artist({"name": "Beyoncé"})
        album = db.upsert_library_album({"artist_id": artist["id"], "title": "War at 33⅓"})
        track = db.upsert_library_track(
            {"album_id": album["id"], "artist_id": artist["id"], "title": "Whole Lot of B.S."}
        )
        cur = db.conn.cursor()
        cur.execute(
            "INSERT INTO library_collections (id, name, clean_name) VALUES (?, ?, ?)",
            ("col-1", "R.E.M. Hits", "r e m hits"),
        )
        cur.execute("UPDATE library_artists SET clean_name = ? WHERE id = ?", ("beyoncé", artist["id"]))
        cur.execute("UPDATE library_albums SET clean_title = ? WHERE id = ?", ("war at 33⅓", album["id"]))
        cur.execute("UPDATE library_tracks SET clean_title = ? WHERE id = ?", ("whole lot of b s", track["id"]))
        db.conn.commit()

        db._migration_v116(cur)
        db._migration_v116(cur)
        db.conn.commit()

        assert (
            cur.execute("SELECT clean_name FROM library_artists WHERE id = ?", (artist["id"],)).fetchone()[0]
            == "beyonce"
        )
        assert (
            cur.execute("SELECT clean_name FROM library_collections WHERE id = ?", ("col-1",)).fetchone()[0]
            == "rem hits"
        )
        assert (
            cur.execute("SELECT clean_title FROM library_albums WHERE id = ?", (album["id"],)).fetchone()[0]
            == "war at 33 1 3"
        )
        assert (
            cur.execute("SELECT clean_title FROM library_tracks WHERE id = ?", (track["id"],)).fetchone()[0]
            == "whole lot of bs"
        )
    finally:
        db.close()
