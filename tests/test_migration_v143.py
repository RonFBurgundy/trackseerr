"""v143 migration: artist fame column and smart collection popularity bounds moved to the fame scale."""

import json
from pathlib import Path

from trackseerr.playlist_policy import SMART_KIND
from trackseerr.storage import SCHEMA_VERSION, Database


def test_fame_column_and_index(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "v143.db"))
    try:
        assert SCHEMA_VERSION >= 143
        cols = {r[1] for r in db.conn.execute("PRAGMA table_info(library_artists)").fetchall()}
        assert "fame" in cols
        idx = {r[1] for r in db.conn.execute("PRAGMA index_list(library_artists)").fetchall()}
        assert "idx_lib_artists_fame" in idx
    finally:
        db.close()


def test_migration_converts_smart_collection_popularity_presets(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "v143b.db"))
    try:
        cases = {
            "p1": ({"popularity_max": 10000}, (None, 30)),
            "p2": ({"popularity_min": 10000}, (40, None)),
            "p3": ({"popularity_min": 100000}, (60, None)),
            "p4": ({"popularity_min": 1000000}, (80, None)),
            "p5": ({"popularity_min": 500, "popularity_max": 7000}, (None, None)),
            "p6": ({"genres": ["rock"]}, (None, None)),
        }
        for pid, (flt, _) in cases.items():
            db.conn.execute(
                "INSERT INTO playlists (id, name, source_kind, source_ref) VALUES (?, ?, ?, ?)",
                (pid, pid, SMART_KIND, json.dumps({"filter": flt, "sort": "random", "limit": 10})),
            )
        db.conn.commit()
        cur = db.conn.cursor()
        db._convert_smart_collection_popularity(cur)
        db.conn.commit()
        for pid, (flt, want) in cases.items():
            got = json.loads(db.conn.execute("SELECT source_ref FROM playlists WHERE id = ?", (pid,)).fetchone()[0])["filter"]
            if pid == "p6":
                assert got == flt
            else:
                assert (got.get("popularity_min"), got.get("popularity_max")) == want
    finally:
        db.close()


def test_migration_v143_popularity_conversion_is_idempotent(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "v143_idem.db"))
    try:
        cases = {
            "p1": ({"popularity_max": 10000}, (None, 30)),
            "p2": ({"popularity_min": 10000}, (40, None)),
            "p3": ({"popularity_min": 100000}, (60, None)),
            "p4": ({"popularity_min": 1000000}, (80, None)),
        }
        for pid, (flt, _) in cases.items():
            db.conn.execute(
                "INSERT INTO playlists (id, name, source_kind, source_ref) VALUES (?, ?, ?, ?)",
                (pid, pid, SMART_KIND, json.dumps({"filter": flt, "sort": "random", "limit": 10})),
            )
        db.conn.commit()
        cur = db.conn.cursor()
        db._convert_smart_collection_popularity(cur)
        db._convert_smart_collection_popularity(cur)
        db.conn.commit()
        for pid, (_, want) in cases.items():
            got = json.loads(db.conn.execute("SELECT source_ref FROM playlists WHERE id = ?", (pid,)).fetchone()[0])["filter"]
            assert (got.get("popularity_min"), got.get("popularity_max")) == want
    finally:
        db.close()
