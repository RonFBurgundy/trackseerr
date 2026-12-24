"""Trending and new releases come from ListenBrainz; Deezer/iTunes only fill in when it returns nothing."""

import time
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
    # the client hands back the whole fresh pool; chart_personal cuts it to the row size
    assert len(client.get_new_releases(limit=2)) == 4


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


# --- personal ranking, filler filter, cover fallback (chart_personal) ---------------------------------------------

from trackseerr import chart_personal  # noqa: E402


def _card(n, artist="Someone", *, listens=0, nocover=False, kind="Album", cover="https://c/x.jpg", mbid=None):
    return {
        "id": f"musicbrainz:release-group:rg-{n}", "item_type": "album", "title": f"T{n}", "album": f"T{n}",
        "artist": artist, "cover_url": cover, "status": "none",
        "artist_discovery_id": f"musicbrainz:artist:{mbid or 'm' + str(n)}",
        "_lb_listens": listens, "_lb_nocover": nocover, "_lb_type": kind, "_lb_tags": [],
    }


def _add_library_artist(db, name):
    db.upsert_library_artist({"name": name, "monitored": True})


def test_trending_personal_rank_library_first(db):
    _add_library_artist(db, "Owned Band")
    items = [_card(i, f"Other {i}") for i in range(4)] + [_card(9, "Owned Band")]
    out = chart_personal.shape_chart(db, MagicMock(spec=[]), "trending", items, "u1")
    assert out[0]["artist"] == "Owned Band"
    assert all(not k.startswith("_lb_") for k in out[0])
    # global (non-personal) keeps the ListenBrainz order
    same = chart_personal.shape_chart(db, MagicMock(spec=[]), "trending", items, "u1", personal=False)
    assert [i["artist"] for i in same] == [i["artist"] for i in items]


def test_trending_personal_rank_favourite_counts_as_owned(db):
    uid = db.upsert_user("u1", "u1", "u1@x.test", is_admin=False)["id"]
    db.add_favorite_artist(uid, "Fav Act")
    items = [_card(1, "Other"), _card(2, "Fav Act")]
    out = chart_personal.shape_chart(db, MagicMock(spec=[]), "trending", items, uid)
    assert out[0]["artist"] == "Fav Act"


def test_trending_row_title_listenbrainz(db):
    from unittest.mock import patch

    from trackseerr.api.routes import discovery as routes

    discovery = MagicMock()
    discovery.get_trending.return_value = [_card(1) | {"id": "musicbrainz:recording:r1"}]
    with patch.object(routes, "_annotate_chart_items", side_effect=lambda items, *a, **k: items):
        row = routes._build_chart_row(
            "trending", "Trending", "mixed", "get_trending", discovery, db, None, MagicMock(), {"id": "u1"}
        )
    assert row["title"] == "Top on ListenBrainz"


def _filler_set():
    good = [_card(i, f"Good {i}", listens=50) for i in range(12)]
    return good, [_card(100, "Nobody", listens=0, mbid="nobody"), _card(101, "NoArt", listens=80, nocover=True)]


def test_new_releases_drop_coverless_filler(db):
    good, filler = _filler_set()
    out = chart_personal.shape_chart(db, MagicMock(spec=[]), "new_releases", good + filler, personal=False)
    assert {i["artist"] for i in out} == {f"Good {i}" for i in range(12)}


def test_new_releases_keep_library_artist_without_cover(db):
    _add_library_artist(db, "Owned Band")
    good, _ = _filler_set()
    owned = _card(200, "Owned Band", listens=0, nocover=True)
    out = chart_personal.shape_chart(db, MagicMock(spec=[]), "new_releases", good + [owned], personal=False)
    assert "Owned Band" in {i["artist"] for i in out}


def test_new_releases_relax_when_short(db):
    items = [_card(i, f"A{i}", listens=i, nocover=True) for i in range(20)]
    out = chart_personal.shape_chart(db, MagicMock(spec=[]), "new_releases", items, personal=False)
    assert len(out) == chart_personal.MIN_ROWS
    assert [i["artist"] for i in out][0] == "A19"  # most listened first


def _store_client(db, **kw):
    return DiscoveryClient(db=db, store=MbMetadataStore(db), **kw)


def test_cover_fallback_only_when_deezer_enabled(db):
    client = _store_client(db)
    client._search_deezer = MagicMock(  # type: ignore[method-assign]
        return_value=[{"title": "T1", "cover_url": "https://dz/c.jpg"}]
    )
    assert client.deezer_cover("Band", "T1") == "https://dz/c.jpg"
    items = [_card(1, "Band", nocover=True, cover=None)]
    assert chart_personal.fill_covers(client, items)[0]["cover_url"] == "https://dz/c.jpg"  # now cached
    db.update_media_management_settings({"deezer_fallback_enabled": False})
    client2 = _store_client(db)
    client2._search_deezer = MagicMock(return_value=[{"title": "T1", "cover_url": "https://dz/c.jpg"}])  # type: ignore[method-assign]
    out2 = chart_personal.fill_covers(client2, [_card(1, "Band", nocover=True, cover=None)])
    assert out2[0]["cover_url"] is None
    client2._search_deezer.assert_not_called()


def test_fill_covers_request_path_makes_no_network_call(db):
    client = _store_client(db)
    client._search_deezer = MagicMock(return_value=[])  # type: ignore[method-assign]
    client.warm_deezer_covers = MagicMock(return_value=True)  # type: ignore[method-assign]
    items = [_card(i, "Band", nocover=True, cover=None) for i in range(15)]
    out = chart_personal.fill_covers(client, items)
    client._search_deezer.assert_not_called()
    assert all(i["cover_url"] is None for i in out)
    queued = client.warm_deezer_covers.call_args.args[0]
    assert len(queued) == chart_personal.COVER_BUDGET


def test_cover_warmer_fills_cache_for_next_load(db):
    client = _store_client(db)
    client._search_deezer = MagicMock(  # type: ignore[method-assign]
        side_effect=lambda q, kind, limit=25: [{"title": q.split(" ", 1)[1], "cover_url": "https://dz/c.jpg"}]
    )
    items = [_card(i, "Band", nocover=True, cover=None) for i in range(3)]
    chart_personal.fill_covers(client, items)
    for _ in range(100):
        if not getattr(client, "_cover_warming", False):
            break
        time.sleep(0.05)
    out = chart_personal.fill_covers(client, items)
    assert [i["cover_url"] for i in out] == ["https://dz/c.jpg"] * 3


def test_various_artists_in_library_not_owned_for_charts(db):
    _add_library_artist(db, "Various Artists")
    good, _ = _filler_set()
    comp = _card(300, "Various Artists", listens=500, nocover=True)
    out = chart_personal.shape_chart(db, MagicMock(spec=[]), "new_releases", good + [comp], "u1", personal=True)
    assert "Various Artists" not in {i["artist"] for i in out}
    ctx = chart_personal._Ctx(db, "u1", [comp])
    assert ctx.is_owned(comp) is False


def test_trending_coverless_marked():
    client = DiscoveryClient()
    client._lb_sitewide = MagicMock(  # type: ignore[method-assign]
        side_effect=lambda kind: [
            {"recording_mbid": "r1", "track_name": "T", "artist_name": "A", "caa_release_mbid": "rel", "caa_id": None}
            if kind == "recordings"
            else {"release_group_mbid": "g1", "release_group_name": "G", "artist_name": "A", "caa_release_mbid": "rel", "caa_id": 5}
        ]
    )
    items = client._listenbrainz_trending()
    by_id = {i["id"]: i for i in items}
    assert by_id["musicbrainz:recording:r1"]["_lb_nocover"] is True
    assert by_id["musicbrainz:release-group:g1"]["_lb_nocover"] is False


def _genre_card(n, artist, tag, listens=5):
    return _card(n, artist, listens=listens) | {"_lb_tags": [tag]}


def test_chart_caps_two_per_artist(db):
    items = [_card(i, "BTS", listens=100 - i) for i in range(6)] + [_card(10 + i, f"Other {i}") for i in range(3)]
    for key, personal in (("trending", True), ("trending", False)):
        out = chart_personal.shape_chart(db, MagicMock(spec=[]), key, items, "u1", personal=personal)
        assert [i["artist"] for i in out].count("BTS") == 2
        assert len(out) == 5


def test_rest_tier_keeps_source_order_not_fame(db):
    items = [_card(i, f"Act {i}", mbid=f"mb{i}") for i in range(5)]
    famous = chart_personal._Ctx.fame_of
    try:
        chart_personal._Ctx.fame_of = lambda self, it: 1.0 if it["artist"] == "Act 4" else 0.0  # type: ignore[method-assign]
        out = chart_personal.shape_chart(db, MagicMock(spec=[]), "trending", items, "u1")
    finally:
        chart_personal._Ctx.fame_of = famous  # type: ignore[method-assign]
    assert [i["artist"] for i in out] == [f"Act {i}" for i in range(5)]


def test_new_releases_rank_over_full_pool(db):
    # 80 items: the library artist sits at position 70, past any 50-item cut made before ranking.
    _add_library_artist(db, "Owned Band")
    items = [_card(i, f"Good {i}", listens=50) for i in range(80)]
    items[70] = _card(70, "Owned Band", listens=50)
    out = chart_personal.shape_chart(db, MagicMock(spec=[]), "new_releases", items, "u1")
    assert out[0]["artist"] == "Owned Band"
    assert len(out) == chart_personal.ROW_SIZE


def test_new_releases_drop_various_artists_compilations(db):
    good = [_card(i, f"Good {i}", listens=50) for i in range(12)]
    va = _card(100, "Various Artists", listens=500)
    comp = _card(101, "Some Act", listens=500) | {"_lb_secondary": ["Compilation"]}
    out = chart_personal.shape_chart(db, MagicMock(spec=[]), "new_releases", good + [va, comp], personal=False)
    assert {i["artist"] for i in out} == {f"Good {i}" for i in range(12)}


def test_new_releases_keep_library_compilation(db):
    _add_library_artist(db, "Some Act")
    good = [_card(i, f"Good {i}", listens=50) for i in range(12)]
    comp = _card(101, "Some Act", listens=0) | {"_lb_secondary": ["Compilation"]}
    out = chart_personal.shape_chart(db, MagicMock(spec=[]), "new_releases", good + [comp], personal=False)
    assert "Some Act" in {i["artist"] for i in out}


def test_trending_pool_deeper_than_row(db):
    from trackseerr import chart_personal

    client = DiscoveryClient()
    recs = [
        {"recording_mbid": f"rec-{i}", "track_name": f"Song {i}", "artist_name": "Hog" if i < 60 else f"Band {i}"}
        for i in range(100)
    ]
    rgs = [
        {"release_group_mbid": f"rg-{i}", "release_group_name": f"LP {i}", "artist_name": "Hog" if i < 60 else f"Act {i}"}
        for i in range(100)
    ]
    client._lb_sitewide = lambda kind: recs if kind == "recordings" else rgs  # type: ignore[method-assign]
    pool = client.get_trending(limit=10)
    assert len(pool) > 10
    row = chart_personal.shape_chart(db, MagicMock(spec=[]), "trending", pool, personal=False, limit=10)
    assert len(row) == 10
    assert sum(1 for i in row if i["artist"] == "Hog") <= chart_personal.MAX_PER_ARTIST
