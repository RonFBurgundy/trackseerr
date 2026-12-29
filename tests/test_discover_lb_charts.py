"""Tests for ListenBrainz sitewide Discover chart rows and background cache warming."""

import threading
import time
from unittest.mock import MagicMock

import pytest

from trackseerr import discover_charts
from trackseerr.clients.import_lists.base import ImportListError


@pytest.fixture(autouse=True)
def _reset_cache():
    with discover_charts._lock:
        discover_charts._cache.clear()
        discover_charts._building = False
    yield
    with discover_charts._lock:
        discover_charts._cache.clear()
        discover_charts._building = False


def test_fetch_sitewide_parses_each_kind(monkeypatch):
    calls: list[tuple[str, dict]] = []

    def fake_get_json(url: str, *, params=None, **_kwargs):
        calls.append((url, params or {}))
        if url.endswith("/stats/sitewide/recordings"):
            return {
                "payload": {
                    "recordings": [
                        {
                            "artist_name": "Radiohead",
                            "track_name": "Everything In Its Right Place",
                            "release_name": "Kid A",
                            "recording_mbid": "rec-1",
                            "caa_release_mbid": "caa-1",
                            "listen_count": 500,
                        }
                    ]
                }
            }
        if url.endswith("/stats/sitewide/release-groups"):
            return {
                "payload": {
                    "release_groups": [
                        {
                            "artist_name": "Portishead",
                            "release_group_name": "Dummy",
                            "release_group_mbid": "rg-1",
                            "caa_release_mbid": "caa-2",
                            "listen_count": 400,
                        }
                    ]
                }
            }
        if url.endswith("/stats/sitewide/artists"):
            return {
                "payload": {
                    "artists": [
                        {
                            "artist_name": "Massive Attack",
                            "artist_mbid": "art-1",
                            "listen_count": 300,
                        }
                    ]
                }
            }
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(discover_charts, "get_json", fake_get_json)

    recs = discover_charts.fetch_sitewide("recordings")
    rgs = discover_charts.fetch_sitewide("release_groups")
    arts = discover_charts.fetch_sitewide("artists")

    assert len(recs) == 1 and recs[0]["track_name"] == "Everything In Its Right Place"
    assert len(rgs) == 1 and rgs[0]["release_group_name"] == "Dummy"
    assert len(arts) == 1 and arts[0]["artist_name"] == "Massive Attack"
    assert [url.rsplit("/", 1)[-1] for url, _ in calls] == ["recordings", "release-groups", "artists"]
    assert all(p == {"range": "week", "count": 100} for _, p in calls)


def test_fetch_error_returns_empty(monkeypatch):
    def failing_get_json(*_args, **_kwargs):
        raise ImportListError("provider returned HTTP 503")

    monkeypatch.setattr(discover_charts, "get_json", failing_get_json)

    assert discover_charts.fetch_sitewide("recordings") == []
    assert discover_charts.fetch_sitewide("release_groups") == []
    assert discover_charts.fetch_sitewide("artists") == []


def test_release_group_uses_catalog_id_when_resolved_else_lb_id_with_caa_cover(monkeypatch):
    def fake_get_json(url: str, **_kwargs):
        if url.endswith("/stats/sitewide/release-groups"):
            return {
                "payload": {
                    "release_groups": [
                        {
                            "artist_name": "Portishead",
                            "release_group_name": "Dummy",
                            "release_group_mbid": "rg-resolved",
                            "caa_release_mbid": "caa-resolved",
                            "listen_count": 400,
                        },
                        {
                            "artist_name": "Unknown Artist",
                            "release_group_name": "Obscure Tape",
                            "release_group_mbid": "rg-fallback",
                            "caa_release_mbid": "caa-fallback",
                            "listen_count": 100,
                        },
                    ]
                }
            }
        return {"payload": {}}

    monkeypatch.setattr(discover_charts, "get_json", fake_get_json)

    discovery = MagicMock()
    discovery.search.side_effect = [
        [{"id": "deezer:album:999", "artist": "Portishead", "title": "Dummy"}],
        [],
    ]

    items = discover_charts._build_row_items(discovery, "lb_release_groups", "release_groups")

    assert len(items) == 2
    assert items[0]["id"] == "deezer:album:999"
    assert items[0]["album_discovery_id"] == "deezer:album:999"
    assert items[0]["cover_url"] == "https://coverartarchive.org/release/caa-resolved/front-250"

    assert items[1]["id"] == "listenbrainz:rg:rg-fallback"
    assert "album_discovery_id" not in items[1]
    assert items[1]["cover_url"] == "https://coverartarchive.org/release/caa-fallback/front-250"


def test_artists_unresolved_are_skipped(monkeypatch):
    def fake_get_json(url: str, **_kwargs):
        if url.endswith("/stats/sitewide/artists"):
            return {
                "payload": {
                    "artists": [
                        {"artist_name": "Massive Attack", "listen_count": 300},
                        {"artist_name": "Ghost Band", "listen_count": 200},
                        {"artist_name": "Boards of Canada", "artist_mbid": "art-3", "listen_count": 150},
                    ]
                }
            }
        return {"payload": {}}

    monkeypatch.setattr(discover_charts, "get_json", fake_get_json)
    monkeypatch.setattr(discover_charts, "artist_photo", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(discover_charts, "artist_picture", lambda *_args, **_kwargs: None)

    discovery = MagicMock()
    discovery.search_artist.side_effect = [
        {"id": "deezer:artist:42", "name": "Massive Attack", "image_url": "https://img.example/ma.jpg"},
        None,
    ]

    items = discover_charts._build_row_items(discovery, "lb_artists", "artists")

    assert len(items) == 2
    assert items[0] == {
        "id": "deezer:artist:42",
        "item_type": "artist",
        "title": "Massive Attack",
        "artist": "Massive Attack",
        "cover_url": "https://img.example/ma.jpg",
        "artist_discovery_id": "deezer:artist:42",
    }
    assert items[1] == {
        "id": "musicbrainz:artist:art-3",
        "item_type": "artist",
        "title": "Boards of Canada",
        "artist": "Boards of Canada",
        "cover_url": None,
        "artist_discovery_id": "musicbrainz:artist:art-3",
    }


def test_get_rows_cold_cache_starts_one_build_and_reports_warming(monkeypatch):
    build_started = threading.Event()
    allow_finish = threading.Event()
    build_finished = threading.Event()
    build_calls = 0

    def fake_get_json(url: str, **_kwargs):
        if url.endswith("/stats/sitewide/recordings"):
            return {"payload": {"recordings": [{"artist_name": "A", "track_name": "T"}]}}
        if url.endswith("/stats/sitewide/release-groups"):
            return {"payload": {"release_groups": [{"artist_name": "A", "release_group_name": "Alb", "release_group_mbid": "rg-1"}]}}
        if url.endswith("/stats/sitewide/artists"):
            return {"payload": {"artists": [{"artist_name": "A"}]}}
        return {"payload": {}}

    monkeypatch.setattr(discover_charts, "get_json", fake_get_json)

    orig_run_build = discover_charts._run_build

    def hooked_run_build(discovery):
        nonlocal build_calls
        build_calls += 1
        build_started.set()
        assert allow_finish.wait(timeout=5)
        try:
            orig_run_build(discovery)
        finally:
            build_finished.set()

    monkeypatch.setattr(discover_charts, "_run_build", hooked_run_build)

    discovery = MagicMock()
    discovery.search.return_value = []
    discovery.search_artist.return_value = {"id": "deezer:artist:7", "name": "A", "image_url": "https://img/a.jpg"}

    rows1, warming1 = discover_charts.get_rows(discovery)
    assert rows1 == []
    assert warming1 is True
    assert build_started.wait(timeout=5)

    rows2, warming2 = discover_charts.get_rows(discovery)
    assert rows2 == []
    assert warming2 is True
    assert build_calls == 1

    allow_finish.set()
    assert build_finished.wait(timeout=5)

    rows3, warming3 = discover_charts.get_rows(discovery)
    assert warming3 is False
    assert [r["key"] for r in rows3] == ["lb_recordings", "lb_release_groups", "lb_artists"]
    assert discover_charts.get_row(discovery, "lb_artists") is not None


def test_expired_rows_served_while_rebuilding(monkeypatch):
    old_time = time.monotonic() - (discover_charts.CACHE_TTL_SECONDS + 60)
    old_row = {"key": "lb_recordings", "title": "Top songs on ListenBrainz", "kind": "tracks", "items": [{"id": "old-1"}]}
    with discover_charts._lock:
        discover_charts._cache["lb_recordings"] = (old_time, old_row)
        discover_charts._cache["lb_release_groups"] = (
            old_time,
            {"key": "lb_release_groups", "title": "Top albums on ListenBrainz", "kind": "albums", "items": [{"id": "old-2"}]},
        )
        discover_charts._cache["lb_artists"] = (
            old_time,
            {"key": "lb_artists", "title": "Top artists on ListenBrainz", "kind": "artists", "items": [{"id": "old-3"}]},
        )

    allow_finish = threading.Event()
    build_finished = threading.Event()
    orig_run_build = discover_charts._run_build

    def hooked_run_build(discovery):
        assert allow_finish.wait(timeout=5)
        try:
            orig_run_build(discovery)
        finally:
            build_finished.set()

    monkeypatch.setattr(discover_charts, "_run_build", hooked_run_build)
    monkeypatch.setattr(discover_charts, "get_json", lambda *_a, **_kw: {"payload": {}})

    discovery = MagicMock()
    rows, warming = discover_charts.get_rows(discovery)

    assert warming is True
    assert [r["items"][0]["id"] for r in rows] == ["old-1", "old-2", "old-3"]

    allow_finish.set()
    assert build_finished.wait(timeout=5)


def test_duplicate_catalog_ids_dropped(monkeypatch):
    def fake_fetch(lb_kind: str, db=None):
        if lb_kind == "release_groups":
            return [
                {"artist_name": "Portishead", "release_group_name": "Dummy", "release_group_mbid": "rg-1"},
                {"artist_name": "Portishead", "release_group_name": "Dummy (Deluxe)", "release_group_mbid": "rg-2"},
                {"artist_name": "Massive Attack", "release_group_name": "Mezzanine", "release_group_mbid": "rg-3"},
            ]
        return []

    monkeypatch.setattr(discover_charts, "fetch_sitewide", fake_fetch)
    monkeypatch.setattr(
        discover_charts.for_me,
        "resolve_album_discovery",
        lambda _d, artist, _title: (
            {"id": "deezer:album:100"} if artist == "Portishead" else {"id": "deezer:album:200"}
        ),
    )

    items = discover_charts._build_row_items(MagicMock(), "lb_release_groups", "release_groups")
    assert [item["id"] for item in items] == ["deezer:album:100", "deezer:album:200"]
    assert [item["title"] for item in items] == ["Dummy", "Mezzanine"]


def test_at_most_two_per_artist_in_song_and_album_rows(monkeypatch):
    def fake_fetch(lb_kind: str, db=None):
        if lb_kind == "recordings":
            return [
                {"artist_name": "Radiohead", "track_name": "Track 1"},
                {"artist_name": "Radiohead", "track_name": "Track 2"},
                {"artist_name": "radiohead", "track_name": "Track 3"},
                {"artist_name": "Bjork", "track_name": "Track 4"},
            ]
        if lb_kind == "release_groups":
            return [
                {"artist_name": "Artist A", "release_group_name": "Album 1", "release_group_mbid": "rg-1"},
                {"artist_name": "Artist A", "release_group_name": "Album 2", "release_group_mbid": "rg-2"},
                {"artist_name": "Artist A", "release_group_name": "Album 3", "release_group_mbid": "rg-3"},
                {"artist_name": "Artist A & Guest", "release_group_name": "Collab", "release_group_mbid": "rg-4"},
            ]
        return []

    monkeypatch.setattr(discover_charts, "fetch_sitewide", fake_fetch)
    monkeypatch.setattr(
        discover_charts.for_me,
        "resolve_track_item",
        lambda _d, artist, title, _album, _src, _rk: {
            "id": f"track:{title}",
            "item_type": "track",
            "title": title,
            "artist": artist,
        },
    )
    monkeypatch.setattr(
        discover_charts.for_me,
        "resolve_album_discovery",
        lambda _d, _artist, _title: None,
    )

    rec_items = discover_charts._build_row_items(MagicMock(), "lb_recordings", "recordings")
    assert [item["title"] for item in rec_items] == ["Track 1", "Track 2", "Track 4"]

    rg_items = discover_charts._build_row_items(MagicMock(), "lb_release_groups", "release_groups")
    assert [item["title"] for item in rg_items] == ["Album 1", "Album 2", "Collab"]


def test_artist_row_not_capped(monkeypatch):
    def fake_fetch(lb_kind: str, db=None):
        if lb_kind == "artists":
            return [
                {"artist_name": "Artist 1"},
                {"artist_name": "Artist 1"},
                {"artist_name": "Artist 2"},
            ]
        return []

    monkeypatch.setattr(discover_charts, "fetch_sitewide", fake_fetch)
    discovery = MagicMock()
    discovery.search_artist.side_effect = [
        {"id": "deezer:artist:art-1", "name": "Artist 1"},
        {"id": "deezer:artist:art-1", "name": "Artist 1"},
        {"id": "deezer:artist:art-2", "name": "Artist 2"},
    ]

    items = discover_charts._build_row_items(discovery, "lb_artists", "artists")
    assert [item["id"] for item in items] == ["deezer:artist:art-1", "deezer:artist:art-2"]


def test_unresolved_release_group_id_uses_mbid(monkeypatch):
    monkeypatch.setattr(
        discover_charts.for_me,
        "resolve_album_discovery",
        lambda _d, _artist, _title: None,
    )

    with_mbid = discover_charts._resolve_release_group(
        MagicMock(),
        {"artist_name": "Portishead", "release_group_name": "Dummy", "release_group_mbid": "rg-mbid-123"},
    )
    assert with_mbid is not None
    assert with_mbid["id"] == "listenbrainz:rg:rg-mbid-123"

    without_mbid = discover_charts._resolve_release_group(
        MagicMock(),
        {"artist_name": "Portishead", "release_group_name": "Dummy"},
    )
    assert without_mbid is not None
    assert without_mbid["id"].startswith("listenbrainz:rg:")
    assert "portishead" in without_mbid["id"]


def test_release_group_prefers_provider_cover_over_caa():
    discovery = MagicMock()
    discovery.search.return_value = [
        {
            "id": "deezer:album:1159475301",
            "artist": "Portishead",
            "title": "Dummy",
            "cover_url": "https://cdn.deezer.com/album/dummy.jpg",
        }
    ]

    card = discover_charts._resolve_release_group(
        discovery,
        {
            "artist_name": "Portishead",
            "release_group_name": "Dummy",
            "release_group_mbid": "rg-1",
            "caa_release_mbid": "caa-1",
        },
    )

    assert card is not None
    assert card["id"] == "deezer:album:1159475301"
    assert card["cover_url"] == "https://cdn.deezer.com/album/dummy.jpg"


def test_release_group_uses_caa_when_no_provider_match():
    discovery = MagicMock()
    discovery.search.return_value = []

    card = discover_charts._resolve_release_group(
        discovery,
        {
            "artist_name": "Unknown Artist",
            "release_group_name": "Obscure Tape",
            "release_group_mbid": "rg-2",
            "caa_release_mbid": "caa-2",
        },
    )

    assert card is not None
    assert card["id"] == "listenbrainz:rg:rg-2"
    assert card["cover_url"] == "https://coverartarchive.org/release/caa-2/front-250"


def test_recording_resolved_track_missing_cover_copies_album_cover():
    discovery = MagicMock()
    discovery.search.return_value = [
        {
            "id": "deezer:track:555",
            "item_type": "track",
            "title": "Haegeum",
            "artist": "Agust D",
            "album": "D-DAY",
            "album_discovery_id": "deezer:album:42",
            "cover_url": None,
        }
    ]
    discovery.get_album_details.return_value = {
        "id": "deezer:album:42",
        "cover_url": "https://cdn.deezer.com/album/dday.jpg",
    }

    card = discover_charts._resolve_recording(
        discovery,
        {"artist_name": "Agust D", "track_name": "Haegeum", "release_name": "D-DAY"},
        "lb_recordings",
    )

    assert card is not None
    assert card["id"] == "deezer:track:555"
    assert card["cover_url"] == "https://cdn.deezer.com/album/dday.jpg"


def test_unresolved_recording_with_resolved_album_gets_cover():
    discovery = MagicMock()
    discovery.search.side_effect = [
        [],  # track search yields nothing
        [
            {
                "id": "deezer:album:777",
                "item_type": "album",
                "artist": "CODE KUNST, Jung Kook",
                "title": "Prankstar Single",
                "cover_url": "https://cdn.deezer.com/album/prankstar.jpg",
            }
        ],
    ]
    discovery.search_artist.return_value = None

    card = discover_charts._resolve_recording(
        discovery,
        {
            "artist_name": "CODE KUNST, Jung Kook",
            "track_name": "Prankstar",
            "release_name": "Prankstar Single",
        },
        "lb_recordings",
    )

    assert card is not None
    assert card["id"] == "listenbrainz:code kunst jung kook:prankstar"
    assert card["album_discovery_id"] == "deezer:album:777"
    assert card["cover_url"] == "https://cdn.deezer.com/album/prankstar.jpg"


def test_unresolved_recording_falls_back_to_track_search_cover_then_caa():
    discovery = MagicMock()
    discovery.search.return_value = [
        {
            "id": "deezer:track:888",
            "item_type": "track",
            "artist": "CODE KUNST",
            "title": "Prankstar",
            "album_discovery_id": "deezer:album:889",
            "cover_url": "https://cdn.deezer.com/album/prankstar-track.jpg",
        }
    ]
    discovery.search_artist.return_value = None

    card = discover_charts._resolve_recording(
        discovery,
        {"artist_name": "CODE KUNST, Jung Kook", "track_name": "Prankstar"},
        "lb_recordings",
    )

    assert card is not None
    assert card["cover_url"] == "https://cdn.deezer.com/album/prankstar-track.jpg"
    assert card["album_discovery_id"] == "deezer:album:889"

    discovery_empty = MagicMock()
    discovery_empty.search.return_value = []
    discovery_empty.search_artist.return_value = None

    card_caa = discover_charts._resolve_recording(
        discovery_empty,
        {"artist_name": "Unknown", "track_name": "Song", "caa_release_mbid": "caa-rec-1"},
        "lb_recordings",
    )

    assert card_caa is not None
    assert card_caa["cover_url"] == "https://coverartarchive.org/release/caa-rec-1/front-250"


def test_unresolved_recording_fallback_ignores_different_title_same_artist():
    discovery = MagicMock()
    discovery.search.return_value = [
        {
            "id": "deezer:track:999",
            "item_type": "track",
            "artist": "CODE KUNST",
            "title": "Completely Different Song",
            "album_discovery_id": "deezer:album:999",
            "cover_url": "https://cdn.deezer.com/album/other.jpg",
        }
    ]
    discovery.search_artist.return_value = None

    card = discover_charts._resolve_recording(
        discovery,
        {"artist_name": "CODE KUNST", "track_name": "Prankstar"},
        "lb_recordings",
    )

    assert card is not None
    assert not card.get("cover_url")
    assert not card.get("album_discovery_id")


def _lb_setup(monkeypatch, items):
    from trackseerr.api.routes import discovery as disc_routes
    from trackseerr import chart_personal

    row = {"key": "lb_recordings", "title": "Top songs on ListenBrainz", "kind": "tracks", "items": items}
    monkeypatch.setattr(discover_charts, "get_rows", lambda _d: ([row], False))
    monkeypatch.setattr(disc_routes, "_annotate_chart_items", lambda window, *a, **k: list(window))
    monkeypatch.setattr(chart_personal, "fill_covers", lambda _d, its, budget=0: its)
    return disc_routes


def _track(artist, title):
    return {"id": f"t:{title}", "item_type": "track", "title": title, "artist": artist}


def test_lb_chart_rows_capped_per_artist(monkeypatch):
    from trackseerr import chart_personal

    items = [_track("BTS", f"S{i}") for i in range(5)] + [_track("Bjork", "B1")]
    disc_routes = _lb_setup(monkeypatch, items)
    monkeypatch.setattr(chart_personal, "_owned_names", lambda *_: set())
    monkeypatch.setattr(chart_personal, "_top_genres", lambda *_: [])
    rows, _ = disc_routes._lb_chart_rows(MagicMock(), MagicMock(), None, MagicMock(), {"id": "u1"})
    assert [i["title"] for i in rows[0]["items"]] == ["S0", "S1", "B1"]


def test_lb_chart_rows_personal_order(monkeypatch):
    from trackseerr import chart_personal
    from trackseerr.storage_common import clean_library_name

    items = [_track("BTS", "S0"), _track("Bjork", "B1"), _track("Owned", "O1")]
    disc_routes = _lb_setup(monkeypatch, items)
    monkeypatch.setattr(chart_personal, "_owned_names", lambda *_: {clean_library_name("Owned")})
    monkeypatch.setattr(chart_personal, "_top_genres", lambda *_: [])
    rows, _ = disc_routes._lb_chart_rows(MagicMock(), MagicMock(), None, MagicMock(), {"id": "u1"})
    assert [i["title"] for i in rows[0]["items"]] == ["O1", "S0", "B1"]
