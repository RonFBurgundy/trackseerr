"""v128 migration: track-keyed pending/served rows and download_history/search_log indexes."""

from pathlib import Path

from trackseerr.storage import SCHEMA_VERSION, Database


def _indexes(db: Database) -> dict[str, tuple[str, tuple[str, ...]]]:
    """Non-autoindex indexes as name -> (table_name, ordered indexed expressions/columns)."""
    rows = db.conn.execute(
        "SELECT name, tbl_name FROM sqlite_master WHERE type = 'index' AND name NOT LIKE 'sqlite_autoindex_%'"
    ).fetchall()
    out: dict[str, tuple[str, tuple[str, ...]]] = {}
    for name, tbl in rows:
        cols = tuple(
            str(r[2] or "") for r in db.conn.execute(f'PRAGMA index_info("{name}")').fetchall()
        )
        out[str(name)] = (str(tbl), cols)
    return out


def test_schema_version_is_at_least_128() -> None:
    assert SCHEMA_VERSION >= 128


def test_migration_v128_rekeys_legacy_pending_and_served_and_is_idempotent(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "v128.db"))
    try:
        cur = db.conn.cursor()
        # Simulate pre-v128 state: legacy album:-keyed track rows + missing new indexes.
        cur.execute(
            """
            INSERT INTO pending_releases (
                item_key, title, artist_name, album, item_type, album_id, track_id, protocol, added_at, release_at
            ) VALUES (
                'album:alb-1', 'Song One', 'Artist', 'Album', 'track', 'alb-1', 'trk-1', 'torrent',
                '2026-01-01T10:00:00Z', '2026-01-01T11:00:00Z'
            )
            """
        )
        # Newer duplicate already keyed track:trk-1 should yield to the earlier anchor.
        cur.execute(
            """
            INSERT INTO pending_releases (
                item_key, title, artist_name, album, item_type, album_id, track_id, protocol, added_at, release_at
            ) VALUES (
                'track:trk-1', 'Song One Newer', 'Artist', 'Album', 'track', 'alb-1', 'trk-1', 'torrent',
                '2026-01-01T12:00:00Z', '2026-01-01T13:00:00Z'
            )
            """
        )
        # Pure album row (track_id IS NULL) must keep album:<id>.
        cur.execute(
            """
            INSERT INTO pending_releases (
                item_key, title, artist_name, album, item_type, album_id, track_id, protocol, added_at, release_at
            ) VALUES (
                'album:alb-2', 'Whole Album', 'Artist', 'Album 2', 'album', 'alb-2', NULL, 'torrent',
                '2026-01-01T10:00:00Z', '2026-01-01T11:00:00Z'
            )
            """
        )
        cur.execute(
            """
            INSERT INTO delay_windows_served (item_key, protocol, album_id, track_id, served_at)
            VALUES ('album:alb-1', 'torrent', 'alb-1', 'trk-1', '2026-01-02T10:00:00Z')
            """
        )
        cur.execute(
            """
            INSERT INTO delay_windows_served (item_key, protocol, album_id, track_id, served_at)
            VALUES ('track:trk-1', 'torrent', 'alb-1', 'trk-1', '2026-01-01T10:00:00Z')
            """
        )
        for idx in (
            "idx_download_history_event_req",
            "idx_download_history_event_track",
            "idx_download_history_event_album",
            "idx_search_log_album_created",
        ):
            cur.execute(f"DROP INDEX IF EXISTS {idx}")
        db.conn.commit()

        db._migration_v128(cur)
        db._migration_v128(cur)
        db.conn.commit()

        pending = {r["item_key"]: r for r in db.list_pending_releases()}
        assert set(pending) == {"track:trk-1", "album:alb-2"}
        assert pending["track:trk-1"]["added_at"] == "2026-01-01T10:00:00Z"

        served = cur.execute(
            "SELECT item_key, served_at FROM delay_windows_served WHERE track_id = 'trk-1'"
        ).fetchall()
        assert [(r[0], r[1]) for r in served] == [("track:trk-1", "2026-01-02T10:00:00Z")]

        idx = _indexes(db)
        assert idx["idx_download_history_event_req"] == ("download_history", ("event", "request_id"))
        assert idx["idx_download_history_event_track"] == ("download_history", ("event", "track_id"))
        assert idx["idx_download_history_event_album"] == ("download_history", ("event", "album_id"))
        assert idx["idx_search_log_album_created"] == ("search_log", ("album_id", "created_at"))
    finally:
        db.close()


def test_upgraded_and_fresh_install_have_identical_indexes(tmp_path: Path) -> None:
    upgraded_path = tmp_path / "upgraded.db"
    seed = Database(str(upgraded_path))
    for idx in (
        "idx_download_history_event_req",
        "idx_download_history_event_track",
        "idx_download_history_event_album",
        "idx_search_log_album_created",
    ):
        seed.conn.execute(f"DROP INDEX IF EXISTS {idx}")
    seed.conn.execute("DELETE FROM schema_migrations WHERE version >= 128")
    seed.conn.execute("INSERT OR IGNORE INTO schema_migrations (version) VALUES (127)")
    seed.conn.commit()
    seed.close()

    upgraded = Database(str(upgraded_path))
    fresh = Database(str(tmp_path / "fresh.db"))
    try:
        assert _indexes(upgraded) == _indexes(fresh)
    finally:
        upgraded.close()
        fresh.close()


def test_migration_v53_prefers_track_over_album(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "v53.db"))
    try:
        cur = db.conn.cursor()
        cur.execute(
            """
            INSERT INTO pending_releases (
                item_key, title, artist_name, album, item_type, album_id, track_id, request_id,
                protocol, added_at, release_at
            ) VALUES (
                'legacy:1', 'Song', 'Artist', 'Album', 'track', 'alb-1', 'trk-1', 'req-1',
                'torrent', '2026-01-01T00:00:00Z', '2026-01-01T01:00:00Z'
            )
            """
        )
        db._migration_v53(cur)
        db.conn.commit()
        row = cur.execute("SELECT item_key FROM pending_releases WHERE track_id = 'trk-1'").fetchone()
        assert row is not None and row[0] == "track:trk-1"
    finally:
        db.close()
