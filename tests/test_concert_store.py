"""Tests for ConcertStoreMixin: locations, events, artist links, saved shows, pruning, and feed tokens."""

from collections.abc import Generator
from pathlib import Path

import pytest

from trackseerr.storage import Database


@pytest.fixture
def db(tmp_path: Path) -> Generator[Database, None, None]:
    database = Database(str(tmp_path / "concerts.db"))
    try:
        yield database
    finally:
        database.close()


def _seed_album(
    db: Database,
    *,
    artist_id: str = "art-1",
    artist_name: str = "Radiohead",
    album_id: str = "alb-1",
    album_title: str = "OK Computer",
    track_ids: tuple[str, ...] = ("trk-1", "trk-2"),
    monitored: bool = True,
) -> None:
    db.upsert_library_artist({"id": artist_id, "name": artist_name, "monitored": True})
    db.upsert_library_album(
        {
            "id": album_id,
            "artist_id": artist_id,
            "title": album_title,
            "year": 1997,
            "release_date": "1997-05-21",
            "monitored": monitored,
        }
    )
    for idx, tid in enumerate(track_ids, start=1):
        db.upsert_library_track(
            {
                "id": tid,
                "album_id": album_id,
                "artist_id": artist_id,
                "title": f"Track {idx}",
                "track_number": idx,
                "disc_number": 1,
                "monitored": monitored,
            }
        )


def _make_event(
    provider_event_id: str = "ev-1",
    *,
    provider: str = "ticketmaster",
    name: str = "Radiohead Live",
    local_date: str = "2027-06-15",
    starts_at: str | None = "2027-06-15T20:00:00Z",
    latitude: float | None = 51.05,
    longitude: float | None = -114.07,
    city: str | None = "Calgary",
    performers: list | None = None,
    venue: str = "Scotiabank Saddledome",
) -> dict:
    return {
        "provider": provider,
        "provider_event_id": provider_event_id,
        "name": name,
        "starts_at": starts_at,
        "local_date": local_date,
        "venue_name": venue,
        "city": city,
        "region": "AB",
        "country_code": "CA",
        "latitude": latitude,
        "longitude": longitude,
        "ticket_url": f"https://example.com/{provider_event_id}",
        "image_url": f"https://example.com/{provider_event_id}.jpg",
        "performers": performers if performers is not None else [{"name": "Radiohead"}],
    }


def test_location_roundtrip_and_clamp(db: Database) -> None:
    db.upsert_user("u-1", "alice", "a@example.com")
    assert db.get_concert_location("u-1") is None

    saved = db.set_concert_location("u-1", "Calgary, AB", 51.05, -114.07, "CA", 1)
    assert saved["label"] == "Calgary, AB"
    assert saved["latitude"] == pytest.approx(51.05)
    assert saved["longitude"] == pytest.approx(-114.07)
    assert saved["country_code"] == "CA"
    assert saved["radius_km"] == 5
    assert saved["updated_at"]

    updated = db.set_concert_location("u-1", "Calgary", 51.05, -114.07, None, 9999)
    assert updated["radius_km"] == 500
    assert updated["country_code"] is None

    fetched = db.get_concert_location("u-1")
    assert fetched is not None
    assert fetched["radius_km"] == 500

    all_locs = db.list_concert_locations()
    assert len(all_locs) == 1
    assert all_locs[0]["user_id"] == "u-1"

    db.clear_concert_location("u-1")
    assert db.get_concert_location("u-1") is None
    assert db.list_concert_locations() == []


def test_location_rejects_bad_coords(db: Database) -> None:
    db.upsert_user("u-1", "alice", "a@example.com")
    for lat, lon in ((-91.0, 0.0), (91.0, 0.0), (0.0, -181.0), (0.0, 181.0)):
        with pytest.raises(ValueError):
            db.set_concert_location("u-1", "Bad", lat, lon, "CA", 80)


def test_upsert_events_updates_in_place(db: Database) -> None:
    _seed_album(db)
    written = db.upsert_concert_events([_make_event("ev-1", name="Original Name")])
    assert written == 1

    written2 = db.upsert_concert_events(
        [_make_event("ev-1", name="Updated Name", performers=[{"name": "Radiohead"}, {"name": "The Smile"}])]
    )
    assert written2 == 1

    count = db.conn.execute("SELECT COUNT(*) FROM concert_events").fetchone()[0]
    assert count == 1

    db.set_concert_event_artists("ticketmaster:ev-1", [("art-1", "Radiohead", "headliner")])
    events = db.list_concert_events_for_artist("art-1", "2027-01-01")
    assert len(events) == 1
    assert events[0]["name"] == "Updated Name"
    assert len(events[0]["performers"]) == 2


def test_near_filters_by_distance(db: Database) -> None:
    _seed_album(db)
    db.upsert_concert_events(
        [
            _make_event("calgary", latitude=51.05, longitude=-114.07, city="Calgary"),
            _make_event("edmonton", venue="edmonton hall", latitude=53.55, longitude=-113.49, city="Edmonton"),
            _make_event("banff", venue="banff hall", latitude=51.18, longitude=-115.57, city="Banff"),
        ]
    )
    for eid in ("ticketmaster:calgary", "ticketmaster:edmonton", "ticketmaster:banff"):
        db.set_concert_event_artists(eid, [("art-1", "Radiohead", "headliner")])

    within_80 = db.list_concert_events_near(51.05, -114.07, 80, "2027-01-01")
    assert [e["id"] for e in within_80] == ["ticketmaster:calgary"]
    assert within_80[0]["distance_km"] == 0.0

    within_150 = db.list_concert_events_near(51.05, -114.07, 150, "2027-01-01")
    ids_150 = {e["id"]: e["distance_km"] for e in within_150}
    assert set(ids_150) == {"ticketmaster:calgary", "ticketmaster:banff"}
    assert 100.0 <= ids_150["ticketmaster:banff"] <= 115.0


def test_near_requires_linked_artist(db: Database) -> None:
    _seed_album(db)
    db.upsert_concert_events(
        [
            _make_event("linked", latitude=51.05, longitude=-114.07),
            _make_event("unlinked", latitude=51.05, longitude=-114.07),
        ]
    )
    db.set_concert_event_artists("ticketmaster:linked", [("art-1", "Radiohead", "headliner")])

    events = db.list_concert_events_near(51.05, -114.07, 80, "2027-01-01")
    assert [e["id"] for e in events] == ["ticketmaster:linked"]
    assert events[0]["artists"] == [{"artist_id": "art-1", "artist_name": "Radiohead", "role": "headliner"}]


def test_near_date_window(db: Database) -> None:
    _seed_album(db)
    db.upsert_concert_events(
        [
            _make_event("early", local_date="2027-05-01", starts_at="2027-05-01T20:00:00Z"),
            _make_event("in-window", local_date="2027-06-15", starts_at="2027-06-15T20:00:00Z"),
            _make_event("late", local_date="2027-08-01", starts_at="2027-08-01T20:00:00Z"),
        ]
    )
    for eid in ("ticketmaster:early", "ticketmaster:in-window", "ticketmaster:late"):
        db.set_concert_event_artists(eid, [("art-1", "Radiohead", "headliner")])

    events = db.list_concert_events_near(51.05, -114.07, 80, "2027-06-01", to_date="2027-06-30")
    assert [e["id"] for e in events] == ["ticketmaster:in-window"]


def test_artist_events(db: Database) -> None:
    _seed_album(db, artist_id="art-1", artist_name="Radiohead", album_id="alb-1", track_ids=("t1",))
    _seed_album(db, artist_id="art-2", artist_name="Thom Yorke", album_id="alb-2", track_ids=("t2",))
    db.upsert_concert_events(
        [
            _make_event("past", local_date="2026-01-01", starts_at="2026-01-01T20:00:00Z"),
            _make_event("future-1", local_date="2027-07-10", starts_at="2027-07-10T20:00:00Z"),
            _make_event("future-2", local_date="2027-07-20", starts_at="2027-07-20T20:00:00Z"),
        ]
    )
    db.set_concert_event_artists("ticketmaster:past", [("art-1", "Radiohead", "headliner")])
    db.set_concert_event_artists(
        "ticketmaster:future-1",
        [("art-1", "Radiohead", "headliner"), ("art-2", "Thom Yorke", "support")],
    )
    db.set_concert_event_artists("ticketmaster:future-2", [("art-2", "Thom Yorke", "headliner")])

    r_events = db.list_concert_events_for_artist("art-1", "2027-01-01")
    assert [e["id"] for e in r_events] == ["ticketmaster:future-1"]
    assert r_events[0]["distance_km"] is None
    assert len(r_events[0]["artists"]) == 2


def test_saved_shows_roundtrip(db: Database) -> None:
    _seed_album(db)
    db.upsert_user("u-1", "alice", "a@example.com")
    db.upsert_concert_events(
        [
            _make_event("ev-1", local_date="2027-05-01"),
            _make_event("ev-2", local_date="2027-07-01"),
        ]
    )
    db.set_concert_event_artists("ticketmaster:ev-1", [("art-1", "Radiohead", "headliner")])
    db.set_concert_event_artists("ticketmaster:ev-2", [("art-1", "Radiohead", "headliner")])

    assert db.save_concert_show("u-1", "ticketmaster:ev-1") is True
    assert db.save_concert_show("u-1", "ticketmaster:ev-2") is True

    saved = db.list_saved_concert_shows("u-1")
    assert [s["id"] for s in saved] == ["ticketmaster:ev-1", "ticketmaster:ev-2"]
    assert all(s["saved_at"] for s in saved)
    assert all(s["distance_km"] is None for s in saved)

    filtered = db.list_saved_concert_shows("u-1", from_date="2027-06-01")
    assert [s["id"] for s in filtered] == ["ticketmaster:ev-2"]

    db.unsave_concert_show("u-1", "ticketmaster:ev-1")
    assert [s["id"] for s in db.list_saved_concert_shows("u-1")] == ["ticketmaster:ev-2"]


def test_saved_show_missing_event_returns_false(db: Database) -> None:
    db.upsert_user("u-1", "alice", "a@example.com")
    assert db.save_concert_show("u-1", "ticketmaster:does-not-exist") is False


def test_prune_cascades_links_and_saves(db: Database) -> None:
    _seed_album(db)
    db.upsert_user("u-1", "alice", "a@example.com")
    db.upsert_concert_events(
        [
            _make_event("old", local_date="2026-01-01"),
            _make_event("new", local_date="2027-06-01"),
        ]
    )
    db.set_concert_event_artists("ticketmaster:old", [("art-1", "Radiohead", "headliner")])
    db.set_concert_event_artists("ticketmaster:new", [("art-1", "Radiohead", "headliner")])
    db.save_concert_show("u-1", "ticketmaster:old")
    db.save_concert_show("u-1", "ticketmaster:new")

    pruned = db.prune_past_concert_events("2027-01-01")
    assert pruned == 1

    assert db.conn.execute("SELECT COUNT(*) FROM concert_event_artists WHERE event_id = 'ticketmaster:old'").fetchone()[0] == 0
    assert db.conn.execute("SELECT COUNT(*) FROM user_saved_shows WHERE event_id = 'ticketmaster:old'").fetchone()[0] == 0
    assert [s["id"] for s in db.list_saved_concert_shows("u-1")] == ["ticketmaster:new"]


def test_prune_stale_provider_events_only_matching_provider(db) -> None:
    _seed_album(db)
    db.upsert_concert_events([
        _make_event("o", provider="edmtrain"),
        _make_event("n", provider="edmtrain"),
        _make_event("o", provider="seatgeek"),
    ])
    db.conn.execute("UPDATE concert_events SET fetched_at = '2020-01-01 00:00:00' WHERE provider_event_id = 'o'")
    db.conn.commit()
    assert db.prune_stale_provider_events("edmtrain", "2021-01-01 00:00:00") == 1
    rows = {(r[0], r[1]) for r in db.conn.execute("SELECT provider, provider_event_id FROM concert_events")}
    assert rows == {("edmtrain", "n"), ("seatgeek", "o")}


def test_user_delete_cascades_location_and_saves(db: Database) -> None:
    _seed_album(db)
    db.upsert_user("u-1", "alice", "a@example.com")
    db.set_concert_location("u-1", "Calgary", 51.05, -114.07, "CA", 80)
    db.upsert_concert_events([_make_event("ev-1")])
    db.save_concert_show("u-1", "ticketmaster:ev-1")
    db.set_calendar_feed_token_hash("u-1", "hash-abc")

    db.delete_user("u-1")

    assert db.get_concert_location("u-1") is None
    assert db.list_saved_concert_shows("u-1") == []
    assert db.get_user_id_for_feed_token_hash("hash-abc") is None


def test_feed_token_lookup(db: Database) -> None:
    db.upsert_user("u-1", "alice", "a@example.com")
    assert db.get_user_id_for_feed_token_hash("hash-1") is None

    db.set_calendar_feed_token_hash("u-1", "hash-1")
    assert db.get_user_id_for_feed_token_hash("hash-1") == "u-1"

    db.set_calendar_feed_token_hash("u-1", "hash-2")
    assert db.get_user_id_for_feed_token_hash("hash-1") is None
    assert db.get_user_id_for_feed_token_hash("hash-2") == "u-1"

    db.clear_calendar_feed("u-1")
    assert db.get_user_id_for_feed_token_hash("hash-2") is None


def test_read_time_dedupe(db: Database) -> None:
    _seed_album(db)
    db.upsert_concert_events(
        [
            _make_event("a", provider="showpass"),
            _make_event("b", provider="ticketmaster"),
            _make_event("c", provider="showpass", local_date="2027-08-01"),
        ]
    )
    for eid in ("showpass:a", "ticketmaster:b", "showpass:c"):
        db.set_concert_event_artists(eid, [("art-1", "Radiohead", "headliner")])
    rows = db.list_concert_events_for_artist("art-1", "2027-01-01")
    assert [r["id"] for r in rows] == ["ticketmaster:b", "showpass:c"]
    near = db.list_concert_events_near(51.05, -114.07, 50, "2027-01-01")
    assert [r["id"] for r in near] == ["ticketmaster:b", "showpass:c"]


def test_feed_token_lookup_uses_constant_time_compare(db: Database) -> None:
    """Regression (#11): feed token hash lookup verifies digest with hmac.compare_digest."""
    import hmac
    from unittest.mock import patch

    db.upsert_user("u-1", "alice", "a@example.com")
    db.set_calendar_feed_token_hash("u-1", "a" * 64)
    with patch("trackseerr.concert_store.hmac.compare_digest", wraps=hmac.compare_digest) as cmp_mock:
        assert db.get_user_id_for_feed_token_hash("a" * 64) == "u-1"
    cmp_mock.assert_called_once()
    with patch("trackseerr.concert_store.hmac.compare_digest", return_value=False):
        assert db.get_user_id_for_feed_token_hash("a" * 64) is None
