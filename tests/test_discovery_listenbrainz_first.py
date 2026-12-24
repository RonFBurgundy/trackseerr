"""Trending and new releases come from ListenBrainz; Deezer/iTunes only fill in when it returns nothing."""

from unittest.mock import MagicMock

import pytest

from trackseerr import listenbrainz_auth
from trackseerr.clients.discovery import DiscoveryClient
from trackseerr.mb_metadata_store import MbMetadataStore
from trackseerr.storage import Database


@pytest.fixture
def db():
    database = Database(":memory:")
    yield database
    database.close()


@pytest.fixture(autouse=True)
def _reset_lb_auth():
    listenbrainz_auth.reset()
    yield
    listenbrainz_auth.reset()


def _fresh(**over):
    row = {
        "artist_credit_name": "Artist",
        "artist_mbids": ["a-1"],
        "caa_id": 777,
        "caa_release_mbid": "rel-1",
        "release_date": "2026-12-20",
        "release_group_mbid": "rg-1",
        "release_group_primary_type": "Album",
        "release_mbid": "rel-1",
        "release_name": "Album One",
        "listen_count": 10,
    }
    row.update(over)
    return row


def test_trending_from_listenbrainz():
    client = DiscoveryClient()
    client._lb_sitewide = lambda kind: (  # type: ignore[method-assign]
        [
            {
                "recording_mbid": "rec-1",
                "track_name": "Song",
                "artist_name": "Band",
                "release_name": "LP",
                "artist_mbids": ["art-1"],
                "caa_release_mbid": "rel-9",
                "caa_id": 5,
            }
        ]
        if kind == "recordings"
        else [{"release_group_mbid": "rg-9", "release_group_name": "LP", "artist_name": "Band", "caa_release_mbid": "rel-9"}]
    )
    client._fallback_trending = MagicMock(side_effect=AssertionError("Deezer must not be called"))  # type: ignore[method-assign]
    items = client.get_trending(limit=10)
    assert [i["id"] for i in items] == ["musicbrainz:recording:rec-1", "musicbrainz:release-group:rg-9"]
    assert items[0]["item_type"] == "track"
    assert items[0]["cover_url"] == "https://coverartarchive.org/release/rel-9/5-250.jpg"
    assert items[0]["artist_discovery_id"] == "musicbrainz:artist:art-1"
    assert items[1]["cover_url"] == "https://coverartarchive.org/release/rel-9/front-250"


def test_trending_falls_back_to_deezer_when_empty():
    client = DiscoveryClient()
    client._lb_sitewide = lambda kind: []  # type: ignore[method-assign]
    fallback = [{"id": "deezer:track:1", "item_type": "track", "title": "T", "artist": "A"}]
    client._fallback_trending = MagicMock(return_value=fallback)  # type: ignore[method-assign]
    assert client.get_trending(limit=5) == fallback
    client._fallback_trending.assert_called_once()


def test_new_releases_from_fresh_releases():
    client = DiscoveryClient()
    rows = [
        _fresh(release_group_mbid="rg-single", release_name="Single", release_group_primary_type="Single", listen_count=999),
        _fresh(release_group_mbid="rg-low", release_name="Low", listen_count=1),
        _fresh(release_group_mbid="rg-high", release_name="High", listen_count=50, caa_id=None),
        _fresh(release_group_mbid="rg-ep", release_name="Mini", release_group_primary_type="EP", listen_count=20),
        _fresh(release_group_mbid="", release_name="No group"),
    ]
    client._lb_fresh_releases = lambda: rows  # type: ignore[method-assign]
    client._fetch_itunes_top_albums = MagicMock(side_effect=AssertionError("iTunes must not be called"))  # type: ignore[method-assign]
    items = client.get_new_releases(limit=10)
    assert [i["title"] for i in items] == ["High", "Mini", "Low", "Single"]
    assert items[0]["id"] == "musicbrainz:release-group:rg-high"
    assert items[0]["cover_url"] == "https://coverartarchive.org/release/rel-1/front-250"
    assert items[1]["cover_url"] == "https://coverartarchive.org/release/rel-1/777-250.jpg"
    assert items[0]["release_date"] == "2026-12-20"
    assert len(client.get_new_releases(limit=2)) == 2


def test_new_releases_cached(db):
    store = MbMetadataStore(db)
    calls = []

    def fetch():
        calls.append(1)
        return [_fresh()]

    first = DiscoveryClient(store=store)
    first._lb_fresh_releases = fetch  # type: ignore[method-assign]
    assert [i["title"] for i in first.get_new_releases()] == ["Album One"]
    second = DiscoveryClient(store=store)  # fresh in-memory cache, same persistent store
    second._lb_fresh_releases = fetch  # type: ignore[method-assign]
    assert [i["title"] for i in second.get_new_releases()] == ["Album One"]
    assert len(calls) == 1


def test_new_releases_fall_back_to_itunes_when_empty():
    client = DiscoveryClient()
    client._lb_fresh_releases = lambda: []  # type: ignore[method-assign]
    fallback = [{"id": "itunes:album:1", "item_type": "album", "title": "X", "artist": "Y"}]
    client._fetch_itunes_top_albums = MagicMock(return_value=fallback)  # type: ignore[method-assign]
    assert client.get_new_releases(limit=5) == fallback


def test_fresh_releases_request_sends_token_and_honours_cooldown(db, lb_live, monkeypatch):
    monkeypatch.setattr(listenbrainz_auth, "service_headers", lambda _db: {"Authorization": "Token t"})
    client = DiscoveryClient(store=MbMetadataStore(db))
    resp = MagicMock(status_code=200)
    resp.json.return_value = {"payload": {"releases": [_fresh(), "junk"]}}
    client.session.get = MagicMock(return_value=resp)  # type: ignore[method-assign]
    assert len(client._lb_fresh_releases()) == 1
    assert client.session.get.call_args.kwargs["headers"] == {"Authorization": "Token t"}

    limited = MagicMock(status_code=429)
    client.session.get = MagicMock(return_value=limited)  # type: ignore[method-assign]
    assert client._lb_fresh_releases() == []
    assert listenbrainz_auth.cooling_down()
    client.session.get.reset_mock()
    assert client._lb_fresh_releases() == []
    client.session.get.assert_not_called()
