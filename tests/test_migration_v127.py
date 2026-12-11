"""v127 migration: concert locations, events, artist links, saved shows, calendar feeds, and provider keys."""

from pathlib import Path

from trackseerr.storage import SCHEMA_VERSION, Database


def _cols(db: Database, table: str) -> list[tuple]:
    return [tuple(r) for r in db.conn.execute(f"PRAGMA table_info({table})").fetchall()]


def _defs(db: Database, table: str) -> dict[str, tuple]:
    """Column definitions by name (type, notnull, default, pk); ALTER TABLE migrations append, so order is ignored."""
    return {r[1]: (r[2], r[3], r[4], r[5]) for r in db.conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _undo_v127(db: Database) -> None:
    db.conn.execute("DROP TABLE user_calendar_feeds")
    db.conn.execute("DROP TABLE user_saved_shows")
    db.conn.execute("DROP TABLE concert_event_artists")
    db.conn.execute("DROP TABLE concert_events")
    db.conn.execute("DROP TABLE user_concert_locations")
    for col in ("ticketmaster_api_key", "seatgeek_client_id", "edmtrain_api_key"):
        db.conn.execute(f"ALTER TABLE media_management_settings DROP COLUMN {col}")
    db.conn.commit()


def test_schema_version_is_at_least_127() -> None:
    assert SCHEMA_VERSION >= 127


def test_migration_v127_adds_objects_and_is_idempotent(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "v127.db"))
    try:
        _undo_v127(db)
        cur = db.conn.cursor()
        db._migration_v127(cur)
        db._migration_v127(cur)
        db.conn.commit()

        assert {"ticketmaster_api_key", "seatgeek_client_id", "edmtrain_api_key"} <= {
            c[1] for c in _cols(db, "media_management_settings")
        }
        assert {c[1] for c in _cols(db, "user_concert_locations")} == {
            "user_id",
            "label",
            "latitude",
            "longitude",
            "country_code",
            "radius_km",
            "updated_at",
        }
        assert {c[1] for c in _cols(db, "concert_events")} == {
            "id",
            "provider",
            "provider_event_id",
            "name",
            "starts_at",
            "local_date",
            "venue_name",
            "city",
            "region",
            "country_code",
            "latitude",
            "longitude",
            "ticket_url",
            "image_url",
            "performers_json",
            "fetched_at",
        }
        assert {c[1] for c in _cols(db, "concert_event_artists")} == {
            "event_id",
            "artist_id",
            "performer_name",
            "role",
        }
        assert {c[1] for c in _cols(db, "user_saved_shows")} == {"user_id", "event_id", "saved_at"}
        assert {c[1] for c in _cols(db, "user_calendar_feeds")} == {"user_id", "token_hash", "created_at"}

        ce_indexes = {r[1] for r in db.conn.execute("PRAGMA index_list(concert_events)").fetchall()}
        assert {"idx_concert_events_date", "idx_concert_events_geo"} <= ce_indexes
        cea_indexes = {r[1] for r in db.conn.execute("PRAGMA index_list(concert_event_artists)").fetchall()}
        assert "idx_concert_event_artists_artist" in cea_indexes
    finally:
        db.close()


def test_fresh_install_matches_migrated_v127(tmp_path: Path) -> None:
    fresh = Database(str(tmp_path / "fresh.db"))
    migrated = Database(str(tmp_path / "migrated.db"))
    try:
        _undo_v127(migrated)
        migrated._migration_v127(migrated.conn.cursor())
        migrated.conn.commit()
        for table in (
            "user_concert_locations",
            "concert_events",
            "concert_event_artists",
            "user_saved_shows",
            "user_calendar_feeds",
            "media_management_settings",
        ):
            assert _defs(fresh, table) == _defs(migrated, table), table
    finally:
        fresh.close()
        migrated.close()
