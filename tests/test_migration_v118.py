"""v118 migration: add download_blocklist.scope and slskd_peer_strikes table."""

from pathlib import Path

from trackseerr.storage import SCHEMA_VERSION, Database


def test_schema_version_is_at_least_118() -> None:
    assert SCHEMA_VERSION >= 118


def test_migration_v118_adds_scope_and_strikes_table_and_is_idempotent(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "v118.db"))
    try:
        cur = db.conn.cursor()
        # Simulate a v117-shaped schema without download_blocklist.scope or slskd_peer_strikes.
        cur.execute("DROP TABLE IF EXISTS slskd_peer_strikes")
        cur.execute("DROP TABLE download_blocklist")
        cur.execute(
            """
            CREATE TABLE download_blocklist (
                id TEXT PRIMARY KEY,
                source_title TEXT NOT NULL,
                artist TEXT,
                album TEXT,
                release_guid TEXT,
                info_hash TEXT,
                protocol TEXT,
                indexer TEXT,
                reason TEXT,
                created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP)
            )
            """
        )
        cur.execute(
            """
            INSERT INTO download_blocklist (id, source_title, release_guid, reason)
            VALUES ('bl-1', 'Existing Release [FLAC]', 'bob::%2Fa.flac', 'Wrong song')
            """
        )
        db.conn.commit()

        db._migration_v118(cur)
        db._migration_v118(cur)
        db.conn.commit()

        cols = {row[1] for row in cur.execute("PRAGMA table_info(download_blocklist)").fetchall()}
        assert "scope" in cols

        scope = cur.execute("SELECT scope FROM download_blocklist WHERE id = 'bl-1'").fetchone()[0]
        assert scope == "release"

        table_row = cur.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'slskd_peer_strikes'"
        ).fetchone()
        assert table_row is not None

        idx_row = cur.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index' AND name = 'idx_slskd_strikes_user'"
        ).fetchone()
        assert idx_row is not None
    finally:
        db.close()
