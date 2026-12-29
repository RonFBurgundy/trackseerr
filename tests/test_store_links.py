"""Tests for store link classification, MusicBrainz lookup, and /api/store-links."""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from trackseerr.api.app import create_app
from trackseerr.api.dependencies import get_config, get_db, get_mbid_enricher
from trackseerr.auth import create_session_token, get_or_create_secret_key
from trackseerr.clients.mbid_enricher import MbidEnricherClient
from trackseerr.config import Config
from trackseerr.mb_metadata_store import MbMetadataStore
from trackseerr.storage import Database
from trackseerr.store_links import build_store_links, classify_store


@pytest.fixture
def db(tmp_path: Path) -> Generator[Database, None, None]:
    d = Database(str(tmp_path / "store_links.db"))
    yield d
    d.close()


@pytest.fixture
def config(tmp_path: Path) -> Config:
    return Config(plex_url="http://127.0.0.1:32400", plex_token="t", data_dir=str(tmp_path))


def _auth_headers(db: Database, config: Config, *, admin: bool = True) -> dict[str, str]:
    user = db.upsert_user(
        "a-1" if admin else "u-1",
        "admin_user" if admin else "user",
        "u@example.com",
        is_admin=admin,
    )
    secret = get_or_create_secret_key(data_dir=config.data_dir)
    token = create_session_token(
        user_id=user["id"],
        username=user["username"],
        is_admin=admin,
        secret_key=secret,
    )
    db.create_session(token, user["id"], {"auth": "test"})
    return {"Authorization": f"Bearer {token}"}


def test_classify_store_hosts() -> None:
    assert classify_store("https://royksopp.bandcamp.com/album/melody-am") == ("bandcamp", "Bandcamp")
    assert classify_store("https://www.qobuz.com/gb-en/album/melody-am/1234") == ("qobuz", "Qobuz")
    assert classify_store("https://www.amazon.co.uk/dp/B00005YW4H") == ("amazon", "Amazon")
    assert classify_store("https://music.apple.com/us/album/melody-a-m/123") == ("apple", "Apple Music")
    assert classify_store("https://bleep.com/release/123") == ("bleep.com", "bleep.com")
    assert classify_store("ftp://example.com/file") is None
    assert classify_store("not a url") is None


def test_build_store_links_ranks_and_dedupes() -> None:
    urls = [
        "https://www.amazon.co.uk/dp/B001",
        "https://artist.bandcamp.com/album/one",
        "https://www.qobuz.com/us-en/album/one/1",
        "https://artist.bandcamp.com/album/one",
        "https://bleep.com/release/1",
    ]
    links = build_store_links(urls, artist="Artist", album="One")
    direct = [link for link in links if link.kind == "direct"]
    assert [link.store for link in direct] == ["bandcamp", "qobuz", "bleep.com", "amazon"]
    assert links[0].store == "youtube_music"
    assert [link.store for link in links[1:5]] == ["bandcamp", "qobuz", "bleep.com", "amazon"]


def test_build_store_links_adds_bandcamp_search_when_missing() -> None:
    links = build_store_links(
        ["https://www.qobuz.com/us-en/album/melody/1"],
        artist="Röyksopp",
        album="Melody A.M.",
    )
    assert links[0].store == "youtube_music"
    assert links[1].store == "qobuz"
    search = next(link for link in links if link.store == "bandcamp")
    assert search.kind == "search"
    assert search.label == "Search Bandcamp"
    assert "q=R%C3%B6yksopp+Melody+A.M." in search.url
    assert "item_type=a" in search.url


def test_listen_flag_per_store() -> None:
    links = build_store_links(
        [
            "https://artist.bandcamp.com/album/one",
            "https://www.qobuz.com/us-en/album/one/1",
            "https://www.7digital.com/artist/a/release/one",
            "https://www.beatport.com/release/one/1",
            "https://www.junodownload.com/products/one/1/",
            "https://boomkat.com/products/one",
            "https://music.apple.com/us/album/one/1",
            "https://www.hdtracks.com/#/album/one",
        ],
        artist="Artist",
        album="One",
    )
    links += build_store_links(
        ["https://www.amazon.com/dp/B001", "https://bleep.com/release/1"], artist="Artist", album="One"
    )
    by_store = {link.store: link for link in links}
    for store in ("bandcamp", "qobuz", "7digital", "beatport", "juno", "boomkat", "apple", "hdtracks", "youtube_music"):
        assert by_store[store].listen is True, store
        assert by_store[store].to_dict()["listen"] is True
    assert by_store["amazon"].listen is False
    assert by_store["bleep.com"].listen is False
    assert by_store["amazon"].to_dict()["listen"] is False


def test_youtube_music_search_link_always_added() -> None:
    links = build_store_links(["https://artist.bandcamp.com/album/one"], artist="Röyksopp", album="Melody A.M.")
    yt = [link for link in links if link.store == "youtube_music"]
    assert len(yt) == 1
    assert links[0] is yt[0]
    assert yt[0].label == "Listen on YouTube Music"
    assert yt[0].kind == "search"
    assert yt[0].listen is True
    assert yt[0].url == "https://music.youtube.com/search?q=R%C3%B6yksopp+Melody+A.M."
    artist_only = build_store_links([], artist="Röyksopp", album=None)
    assert artist_only[0].url == "https://music.youtube.com/search?q=R%C3%B6yksopp"
    assert [link.store for link in artist_only][:2] == ["youtube_music", "bandcamp"]


def test_youtube_music_link_not_counted_in_cap() -> None:
    urls = [f"https://shop{i}.example.com/album/{i}" for i in range(12)]
    links = build_store_links(urls, artist="A", album="One")
    direct = [link for link in links if link.kind == "direct"]
    assert len(direct) == 8
    assert sum(1 for link in links if link.store == "youtube_music") == 1
    assert len(links) == 10  # visible cap: YouTube Music + 8 direct + the first search


def test_release_group_store_urls_parses_purchase_relations(db: Database) -> None:
    store = MbMetadataStore(db)
    client = MbidEnricherClient(base_url="https://api.brainzmash.cc", store=store)

    resp_data = {
        "releases": [
            {
                "id": "rel-1",
                "relations": [
                    {
                        "type": "purchase for download",
                        "url": {"resource": "https://artist.bandcamp.com/album/test"},
                    },
                    {
                        "type": "streaming",
                        "url": {"resource": "https://open.spotify.com/album/123"},
                    },
                    {
                        "type": "download for free",
                        "url": {"resource": "https://archive.org/details/test"},
                    },
                ],
            },
            {
                "id": "rel-2",
                "relations": [
                    {
                        "type": "purchase for download",
                        "url": {"resource": "https://artist.bandcamp.com/album/test"},
                    },
                    {
                        "type": "purchase for mail-order",
                        "url": {"resource": "https://boomkat.com/products/test"},
                    },
                ],
            },
        ]
    }

    mock_resp = MagicMock(status_code=200)
    mock_resp.json.return_value = resp_data

    with patch.object(client, "_request", return_value=mock_resp) as mock_req:
        urls = client.get_release_group_store_urls("11111111-1111-1111-1111-111111111111")
        assert urls == [
            "https://artist.bandcamp.com/album/test",
            "https://archive.org/details/test",
            "https://boomkat.com/products/test",
        ]
        mock_req.assert_called_once()


def test_release_group_store_urls_404_returns_empty(db: Database) -> None:
    store = MbMetadataStore(db)
    client = MbidEnricherClient(base_url="https://musicbrainz.org", store=store)

    mock_resp = MagicMock(status_code=404)
    rg_mbid = "22222222-2222-2222-2222-222222222222"

    with patch.object(client, "_request", return_value=mock_resp) as mock_req:
        first = client.get_release_group_store_urls(rg_mbid)
        second = client.get_release_group_store_urls(rg_mbid)
        assert first == []
        assert second == []
        mock_req.assert_called_once()  # second call served by the short in-memory cache


def test_release_group_store_urls_404_is_not_persisted(db: Database) -> None:
    store = MbMetadataStore(db)
    rg_mbid = "22222222-2222-2222-2222-222222222222"
    client = MbidEnricherClient(base_url="https://musicbrainz.org", store=store)
    with patch.object(client, "_request", return_value=MagicMock(status_code=404)):
        assert client.get_release_group_store_urls(rg_mbid) == []

    fresh = MbidEnricherClient(base_url="https://musicbrainz.org", store=store)
    ok = MagicMock(status_code=200)
    ok.json.return_value = {
        "releases": [
            {"relations": [{"type": "purchase for download", "url": {"resource": "https://a.bandcamp.com/album/x"}}]}
        ]
    }
    with patch.object(fresh, "_request", return_value=ok) as mock_req:
        assert fresh.get_release_group_store_urls(rg_mbid) == ["https://a.bandcamp.com/album/x"]
        mock_req.assert_called_once()


def test_release_group_store_urls_mirror_404_retries_musicbrainz(db: Database) -> None:
    client = MbidEnricherClient(base_url="https://api.brainzmash.cc", store=MbMetadataStore(db))
    ok = MagicMock(status_code=200)
    ok.json.return_value = {
        "releases": [
            {"relations": [{"type": "purchase for download", "url": {"resource": "https://a.bandcamp.com/album/x"}}]}
        ]
    }
    with patch.object(client, "_request", side_effect=[MagicMock(status_code=404), ok]) as mock_req:
        urls = client.get_release_group_store_urls("33333333-3333-3333-3333-333333333333")
    assert urls == ["https://a.bandcamp.com/album/x"]
    assert mock_req.call_count == 2
    assert mock_req.call_args_list[0].args[0].startswith("https://api.brainzmash.cc/")
    assert mock_req.call_args_list[1].args[0].startswith("https://musicbrainz.org/")


def test_release_group_store_urls_paging_stops_on_short_page(db: Database) -> None:
    client = MbidEnricherClient(base_url="https://musicbrainz.org", store=MbMetadataStore(db))

    def _page(n: int, count: int) -> MagicMock:
        resp = MagicMock(status_code=200)
        resp.json.return_value = {
            "releases": [
                {"relations": [{"type": "purchase for download", "url": {"resource": f"https://s{n}-{i}.example/x"}}]}
                for i in range(count)
            ]
        }
        return resp

    with patch.object(client, "_request", side_effect=[_page(0, 100), _page(1, 3), _page(2, 100)]) as mock_req:
        urls = client.get_release_group_store_urls("44444444-4444-4444-4444-444444444444")
    assert mock_req.call_count == 2
    assert [c.kwargs["params"]["offset"] for c in mock_req.call_args_list] == [0, 100]
    assert len(urls) == 103


def test_build_store_links_one_link_per_store() -> None:
    links = build_store_links(
        ["https://a.bandcamp.com/album/one", "https://b.bandcamp.com/album/one"], artist="A", album="One"
    )
    assert [link.store for link in links].count("bandcamp") == 1

def test_artist_store_urls_parses_relations(db: Database) -> None:
    store = MbMetadataStore(db)
    client = MbidEnricherClient(base_url="https://api.brainzmash.cc", store=store)

    resp_data = {
        "id": "33333333-3333-3333-3333-333333333333",
        "relations": [
            {
                "type": "bandcamp",
                "url": {"resource": "https://artist.bandcamp.com"},
            },
            {
                "type": "official homepage",
                "url": {"resource": "https://artist.example.com"},
            },
            {
                "type": "purchase for mail-order",
                "url": {"resource": "https://boomkat.com/artist"},
            },
        ],
    }

    mock_resp = MagicMock(status_code=200)
    mock_resp.json.return_value = resp_data

    with patch.object(client, "_request", return_value=mock_resp) as mock_req:
        urls = client.get_artist_store_urls("33333333-3333-3333-3333-333333333333")
        assert urls == [
            "https://artist.bandcamp.com",
            "https://boomkat.com/artist",
        ]
        mock_req.assert_called_once()


class _FakeEnricher:
    def get_release_group_store_urls(self, rg_mbid: str, force: bool = False) -> list[str]:
        return [
            "https://www.amazon.com/dp/B001",
            "https://www.qobuz.com/us-en/album/test/1",
        ]

    def get_artist_store_urls(self, artist_mbid: str, force: bool = False) -> list[str]:
        return ["https://artist.bandcamp.com"]


def test_store_links_route_album(db: Database, config: Config) -> None:
    app = create_app(db=db, config=config)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_config] = lambda: config
    app.dependency_overrides[get_mbid_enricher] = lambda: _FakeEnricher()
    client = TestClient(app)
    headers = _auth_headers(db, config, admin=True)

    res = client.get(
        "/api/store-links",
        params={
            "release_group_mbid": "44444444-4444-4444-4444-444444444444",
            "artist": "Röyksopp",
            "album": "Melody A.M.",
        },
        headers=headers,
    )
    assert res.status_code == 200
    data = res.json()
    assert [item["store"] for item in data["links"]] == [
        "youtube_music",
        "qobuz",
        "amazon",
        "bandcamp",
        "apple",
        "beatport",
        "7digital",
        "juno",
    ]
    assert [item["listen"] for item in data["links"]] == [True, True, False, True, True, True, True, True]
    bandcamp = data["links"][3]
    assert bandcamp["kind"] == "search"
    assert "item_type=a" in bandcamp["url"]


def test_store_links_route_invalid_mbid(db: Database, config: Config) -> None:
    app = create_app(db=db, config=config)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_config] = lambda: config
    app.dependency_overrides[get_mbid_enricher] = lambda: _FakeEnricher()
    client = TestClient(app)
    headers = _auth_headers(db, config, admin=True)

    res = client.get(
        "/api/store-links",
        params={"release_group_mbid": "not-a-valid-mbid"},
        headers=headers,
    )
    assert res.status_code == 422
    assert res.json()["detail"] == "Invalid MBID"


def test_store_links_route_unauthenticated(db: Database, config: Config) -> None:
    app = create_app(db=db, config=config)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_config] = lambda: config
    app.dependency_overrides[get_mbid_enricher] = lambda: _FakeEnricher()
    client = TestClient(app)

    res = client.get("/api/store-links", params={"artist": "Röyksopp"})
    assert res.status_code == 401


def test_classify_store_matches_registered_domain_on_any_subdomain() -> None:
    assert classify_store("https://open.qobuz.com/album/abc") == ("qobuz", "Qobuz")
    assert classify_store("https://play.qobuz.com/album/abc") == ("qobuz", "Qobuz")
    assert classify_store("https://www.beatport.com/release/x/1") == ("beatport", "Beatport")
    assert classify_store("https://pro.beatport.com/release/x/1") == ("beatport", "Beatport")
    assert classify_store("https://us.7digital.com/artist/x") == ("7digital", "7digital")
    assert classify_store("https://shop.hdtracks.com/x") == ("hdtracks", "HDtracks")
    assert classify_store("https://www.junodownload.com/x") == ("juno", "Juno Download")
    assert classify_store("https://m.boomkat.com/x") == ("boomkat", "Boomkat")
    assert classify_store("https://geo.music.apple.com/us/album/x/1") == ("apple", "Apple Music")
    # A different domain that merely ends with the same letters is not the store.
    assert classify_store("https://notqobuz.com/x") == ("notqobuz.com", "notqobuz.com")


_RG = "55555555-5555-5555-5555-555555555555"
_ARTIST_MB = "66666666-6666-6666-6666-666666666666"


def test_search_fallbacks_for_missing_stores() -> None:
    links = build_store_links([], artist="Röyksopp", album="Melody A.M.")
    assert [link.store for link in links] == [
        "youtube_music",
        "bandcamp",
        "qobuz",
        "apple",
        "beatport",
        "7digital",
        "juno",
        "amazon",
    ]
    by_store = {link.store: link for link in links}
    q = "R%C3%B6yksopp+Melody+A.M."
    assert by_store["qobuz"].url == f"https://www.qobuz.com/us-en/search?q={q}"
    assert by_store["apple"].url == f"https://music.apple.com/us/search?term={q}"
    assert by_store["beatport"].url == f"https://www.beatport.com/search?q={q}"
    assert by_store["7digital"].url == f"https://us.7digital.com/search?q={q}"
    assert by_store["juno"].url == f"https://www.junodownload.com/search/?q%5Ball%5D%5B%5D={q}"
    assert by_store["amazon"].url == f"https://www.amazon.com/s?i=digital-music&k={q}"
    assert all(link.kind == "search" for link in links)
    assert by_store["qobuz"].label == "Search Qobuz"
    assert by_store["apple"].label == "Search Apple Music"


def test_direct_link_replaces_search_for_that_store() -> None:
    links = build_store_links(
        ["https://www.qobuz.com/us-en/album/x/1", "https://music.apple.com/us/album/x/1"], artist="A", album="X"
    )
    stores = [link.store for link in links]
    assert stores.count("qobuz") == 1
    assert stores.count("apple") == 1
    assert next(link for link in links if link.store == "qobuz").kind == "direct"
    assert next(link for link in links if link.store == "apple").kind == "direct"
    assert "beatport" in stores


def test_amazon_not_listen() -> None:
    links = build_store_links([], artist="A", album="X")
    by_store = {link.store: link for link in links}
    assert by_store["amazon"].listen is False
    assert all(link.listen for store, link in by_store.items() if store != "amazon")


class _SearchEnricher:
    """Fake enricher with one release-group search result and recorded store lookups."""

    def __init__(self, hits: list[dict[str, object]], rg_urls: list[str], artist_urls: list[str]) -> None:
        self.hits = hits
        self.rg_urls = rg_urls
        self.artist_urls = artist_urls
        self.rg_calls: list[str] = []
        self.artist_calls: list[str] = []

    def search_release_groups(self, artist: str | None, title: str, limit: int = 10) -> list[dict[str, object]]:
        return self.hits

    def get_release_group_store_urls(self, rg_mbid: str, force: bool = False) -> list[str]:
        self.rg_calls.append(rg_mbid)
        return self.rg_urls

    def get_artist_store_urls(self, artist_mbid: str, force: bool = False) -> list[str]:
        self.artist_calls.append(artist_mbid)
        return self.artist_urls


def _get_links(db: Database, config: Config, enricher: _SearchEnricher, **params: str) -> list[dict[str, object]]:
    app = create_app(db=db, config=config)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_config] = lambda: config
    app.dependency_overrides[get_mbid_enricher] = lambda: enricher
    res = TestClient(app).get("/api/store-links", params=params, headers=_auth_headers(db, config))
    assert res.status_code == 200
    return res.json()["links"]


def test_route_resolves_release_group_from_names(db: Database, config: Config) -> None:
    enricher = _SearchEnricher(
        [
            {"id": "77777777-7777-7777-7777-777777777777", "title": "Other Album", "artist_credit": "Röyksopp"},
            {"id": _RG, "title": "Melody A.M.", "artist_credit": "Röyksopp", "artist_ids": [_ARTIST_MB]},
        ],
        rg_urls=["https://www.qobuz.com/us-en/album/melody/1"],
        artist_urls=[],
    )
    links = _get_links(db, config, enricher, artist="Röyksopp", album="Melody A.M.")
    assert enricher.rg_calls == [_RG]
    qobuz = next(item for item in links if item["store"] == "qobuz")
    assert qobuz["kind"] == "direct"


def test_route_falls_back_to_artist_urls_when_release_group_has_none(db: Database, config: Config) -> None:
    enricher = _SearchEnricher(
        [{"id": _RG, "title": "Melody A.M.", "artist_credit": "Röyksopp", "artist_ids": [_ARTIST_MB]}],
        rg_urls=[],
        artist_urls=["https://royksopp.bandcamp.com"],
    )
    links = _get_links(db, config, enricher, artist="Röyksopp", album="Melody A.M.")
    assert enricher.artist_calls == [_ARTIST_MB]
    bandcamp = next(item for item in links if item["store"] == "bandcamp")
    assert bandcamp["kind"] == "direct"


def test_route_rejects_unconfident_match(db: Database, config: Config) -> None:
    enricher = _SearchEnricher(
        [
            {"id": _RG, "title": "Melody A.M. (Deluxe Remixes)", "artist_credit": "Röyksopp", "artist_ids": [_ARTIST_MB]},
            {"id": "77777777-7777-7777-7777-777777777777", "title": "Melody A.M.", "artist_credit": "Someone Else"},
        ],
        rg_urls=["https://www.qobuz.com/us-en/album/wrong/1"],
        artist_urls=["https://wrong.bandcamp.com"],
    )
    links = _get_links(db, config, enricher, artist="Röyksopp", album="Melody A.M.")
    assert enricher.rg_calls == []
    assert enricher.artist_calls == []
    assert all(item["kind"] == "search" for item in links)
