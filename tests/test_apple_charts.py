"""Apple Music charts source for the Discover What's hot rows."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import requests

from trackseerr import apple_charts
from trackseerr.storage import Database


@pytest.fixture
def db(tmp_path: Path):
    database = Database(str(tmp_path / "apple.db"))
    try:
        yield database
    finally:
        database.close()


def _feed(n: int = 3, kind: str = "albums") -> dict:
    return {
        "feed": {
            "results": [
                {
                    "artistName": f"Artist {i}",
                    "name": f"Title {i} (Deluxe)" if i == 0 else f"Title {i}",
                    "id": str(100 + i),
                    "artworkUrl100": f"https://img.example/{i}/100x100bb.jpg",
                    "releaseDate": "2026-12-01",
                }
                for i in range(n)
            ]
        }
    }


def _resp(payload: dict) -> MagicMock:
    resp = MagicMock()
    resp.json.return_value = payload
    resp.raise_for_status.return_value = None
    return resp


def _rg_enricher(match: bool = True) -> MagicMock:
    enricher = MagicMock()

    def search(artist, title, limit=5):
        if not match:
            return []
        return [{"id": "rg-" + artist.replace(" ", ""), "title": title, "artist_credit": artist, "artist_ids": ["a-1"], "is_various": False}]

    enricher.search_release_groups.side_effect = search
    return enricher


def test_chart_parsed_and_cached(db):
    with patch("trackseerr.apple_charts.requests.get", return_value=_resp(_feed())) as get:
        first = apple_charts.chart(db, "us", "albums", enricher=_rg_enricher())
        second = apple_charts.chart(db, "us", "albums", enricher=_rg_enricher())
    assert get.call_count == 1
    assert [c["title"] for c in first] == ["Title 0 (Deluxe)", "Title 1", "Title 2"]
    assert second == first
    assert "rss.marketingtools.apple.com/api/v2/us/music/most-played/50/albums.json" in get.call_args.args[0]
    assert get.call_args.kwargs["timeout"] == 10.0
    assert get.call_args.kwargs["headers"]["User-Agent"].startswith("Trackseerr/")


def test_chart_failure_negative_cached(db):
    with patch("trackseerr.apple_charts.requests.get", side_effect=requests.ConnectionError("down")) as get:
        assert apple_charts.chart(db, "us", "albums", enricher=_rg_enricher()) == []
        assert apple_charts.chart(db, "us", "albums", enricher=_rg_enricher()) == []
    assert get.call_count == 1


def test_country_from_concert_location(db):
    user = db.upsert_user("u1", "u", "u@x", is_admin=False)
    db.set_concert_location(user["id"], "Toronto", 43.65, -79.38, "CA", 50)
    assert apple_charts.country_for_user(db, user["id"]) == "ca"


def test_country_default_us(db):
    user = db.upsert_user("u2", "u", "u@x", is_admin=False)
    assert apple_charts.country_for_user(db, user["id"]) == "us"
    db.set_concert_location(user["id"], "Nowhere", 1.0, 1.0, None, 50)
    assert apple_charts.country_for_user(db, user["id"]) == "us"
    assert apple_charts.normalize_country("../etc") == "us"


def test_entries_matched_to_musicbrainz(db):
    with patch("trackseerr.apple_charts.requests.get", return_value=_resp(_feed())):
        cards = apple_charts.chart(db, "us", "albums", enricher=_rg_enricher())
    assert cards[0]["id"] == "musicbrainz:release-group:rg-Artist0"
    assert cards[0]["album_discovery_id"] == cards[0]["id"]
    assert cards[0]["artist_discovery_id"] == "musicbrainz:artist:a-1"
    assert cards[0]["cover_url"].startswith("https://coverartarchive.org/release-group/rg-Artist0/")


def test_unmatched_entry_kept_by_name(db):
    with patch("trackseerr.apple_charts.requests.get", return_value=_resp(_feed())):
        cards = apple_charts.chart(db, "us", "albums", enricher=_rg_enricher(match=False))
    assert len(cards) == 3
    assert cards[1]["id"].startswith("apple:album:")
    assert cards[1]["cover_url"] == "https://img.example/1/300x300bb.jpg"
    assert "album_discovery_id" not in cards[1]


def test_mb_lookup_budget(db):
    enricher = _rg_enricher()
    with patch("trackseerr.apple_charts.requests.get", return_value=_resp(_feed(50))):
        cards = apple_charts.chart(db, "us", "albums", enricher=enricher)
    assert enricher.search_release_groups.call_count == apple_charts.MB_LOOKUP_BUDGET
    assert len(cards) == 50
    assert cards[-1]["id"].startswith("apple:album:")


def test_songs_matched_to_recording(db):
    enricher = MagicMock()
    enricher.search_recordings.return_value = [
        {"id": "rec-1", "title": "Title 1", "artist_credit": "Artist 1", "release_groups": [{"id": "rg-9", "title": "LP"}]}
    ]
    with patch("trackseerr.apple_charts.requests.get", return_value=_resp(_feed(2, "songs"))):
        cards = apple_charts.chart(db, "us", "songs", enricher=enricher)
    assert cards[1]["id"] == "musicbrainz:recording:rec-1"
    assert cards[1]["album_discovery_id"] == "musicbrainz:release-group:rg-9"
    assert cards[0]["id"].startswith("apple:song:")


def test_rows_for_user_cache_only(db):
    user = db.upsert_user("u3", "u", "u@x", is_admin=False)
    warm = MagicMock()
    with patch.object(apple_charts, "_warm", warm):
        assert apple_charts.rows_for_user(db, user["id"]) == []
    assert warm.call_count == 2
    with patch("trackseerr.apple_charts.requests.get", return_value=_resp(_feed())):
        apple_charts.chart(db, "us", "albums", enricher=_rg_enricher())
        apple_charts.chart(db, "us", "songs", enricher=MagicMock(search_recordings=MagicMock(return_value=[])))
    rows = apple_charts.rows_for_user(db, user["id"])
    assert [r["key"] for r in rows] == ["hot", "hot_songs"]
    assert rows[0]["title"] == "What's hot"


def _entry(artist, name):
    return {"artistName": artist, "name": name, "id": "1", "artworkUrl100": "https://i/100x100bb.jpg"}


def _tail_enricher(known: dict, calls: list):
    """Matches only exact titles in ``known`` ({title: primary_type}); records every searched title."""
    enricher = MagicMock()

    def search(artist, title, limit=5):
        calls.append(title)
        if title in known:
            return [{"id": "rg-" + title, "title": title, "artist_credit": artist, "artist_ids": ["a"],
                     "is_various": False, "primary_type": known[title]}]
        return []

    enricher.search_release_groups.side_effect = search
    return enricher


def test_apple_album_matches_after_dropping_edition_tail():
    titles = [
        "Wish (Deluxe 10th Anniversary Edition)",
        "Rudolph (Snowman Deluxe Edition)",
        "A Charlie Brown Christmas (Original 1965 TV Soundtrack) [2022 Mix]",
        "Plain Album",
    ]
    base = ["Wish", "Rudolph", "A Charlie Brown Christmas", "Plain Album"]
    calls: list = []
    enricher = _tail_enricher({t: "Album" for t in base}, calls)
    entries = [_entry("Artist", t) for t in titles]
    cards, failed = apple_charts._build_cards(None, "albums", entries, enricher)
    assert all(c["id"].startswith("musicbrainz:release-group:") for c in cards)
    assert len(cards) == 4 and failed == 0.0


def test_apple_song_matches_after_dropping_dash_tail():
    enricher = MagicMock()
    enricher.search_recordings.side_effect = lambda a, t, limit=5: (
        [{"id": "r1", "title": "Song", "artist_credit": a, "release_groups": []}] if t == "Song" else []
    )
    cards, _ = apple_charts._build_cards(None, "songs", [_entry("Artist", "Song - Single Version")], enricher)
    assert cards[0]["id"] == "musicbrainz:recording:r1"


def test_apple_retry_still_requires_artist_match():
    enricher = MagicMock()
    enricher.search_release_groups.return_value = [
        {"id": "x", "title": "Wish", "artist_credit": "Someone Else", "artist_ids": [], "is_various": False}
    ]
    cards, _ = apple_charts._build_cards(None, "albums", [_entry("Artist", "Wish (Deluxe Edition)")], enricher)
    assert cards[0]["id"].startswith("apple:album:")
    assert enricher.search_release_groups.call_count == 2


def test_apple_retry_counts_against_budget():
    calls: list = []
    enricher = _tail_enricher({}, calls)
    entries = [_entry("Artist", f"Title {i} (Deluxe)") for i in range(30)]
    apple_charts._build_cards(None, "albums", entries, enricher)
    assert len(calls) == apple_charts.MB_LOOKUP_BUDGET


def test_mb_outage_caches_chart_briefly(db):
    enricher = MagicMock()
    enricher.search_release_groups.return_value = None
    with patch("trackseerr.apple_charts.requests.get", return_value=_resp(_feed(5))):
        apple_charts.chart(db, "us", "albums", enricher=enricher)
    row = db.conn.execute("SELECT fetched_at, expires_at FROM mb_metadata_cache WHERE cache_key LIKE 'apple_chart%'").fetchone()
    from datetime import datetime
    ttl = (datetime.fromisoformat(row["expires_at"]) - datetime.fromisoformat(row["fetched_at"])).total_seconds()
    assert ttl <= apple_charts.NEGATIVE_TTL_SECONDS + 5


def test_build_failure_negative_cached(db):
    import sqlite3
    with patch("trackseerr.apple_charts.chart", side_effect=sqlite3.OperationalError("locked")):
        apple_charts._building.add(("us", "albums"))
        apple_charts._run_build(db, "us", "albums")
    assert apple_charts.cached_chart(db, "us", "albums") == []
    assert ("us", "albums") not in apple_charts._building
