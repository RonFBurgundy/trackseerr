"""Tests for the per-user For Me recommendation engine and snapshot cache."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import random
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import requests

from trackseerr import for_me
from trackseerr.clients.discovery import DiscoveryClient
from trackseerr.clients.import_lists.base import ImportListItem
from trackseerr.config import Config
from trackseerr.similar_artists import SimilarArtist
from trackseerr.storage import Database


@pytest.fixture
def db(tmp_path: Path):
    database = Database(str(tmp_path / "for_me.db"))
    try:
        yield database
    finally:
        database.close()


@pytest.fixture
def config(tmp_path: Path) -> Config:
    return Config(plex_url="http://localhost:32400", plex_token="test-token", role="all-in-one")


@pytest.fixture
def user(db: Database) -> dict:
    return db.upsert_user("user-1", "alice", "alice@example.com", is_admin=False)


_RELATED_BY_DISC: dict[int, dict[str, list[dict]]] = {}


def _fake_similar(db, discovery, name, mbid=None, limit=20, config=None, cache_only=False):
    """Stand-in for similar_artists: reads the related_map given to _mock_discovery, keyed by the seed's id."""
    hit = discovery.search_artist(name)
    if not hit:
        return []
    num = str(hit["id"]).rsplit(":", 1)[-1]
    rels = _RELATED_BY_DISC.get(id(discovery), {}).get(num, [])
    return [
        SimilarArtist(
            name=r["name"], mbid=r.get("mbid"), score=1.0, source="deezer",
            picture=r.get("picture"), deezer_id=str(r["id"]) if r.get("id") else None,
            relation=r.get("relation"),
        )
        for r in rels
    ]


def _set_similar(monkeypatch, fn) -> None:
    """Route similar-artist lookups to ``fn`` for both the scorer and for_me's own helper."""
    monkeypatch.setattr(for_me, "similar_artists", fn)
    monkeypatch.setattr("trackseerr.recommend.similar_artists", fn)


@pytest.fixture(autouse=True)
def _patch_similar(monkeypatch):
    _set_similar(monkeypatch, _fake_similar)
    monkeypatch.setattr(
        for_me, "resolve_discovery_artist",
        lambda discovery, name: None,
    )
    monkeypatch.setattr(for_me, "artist_genres", lambda db, name, mbid=None, library_only=False: [])
    monkeypatch.setattr("trackseerr.taste_profile.artist_genres", lambda db, name, mbid=None: [])
    monkeypatch.setattr("trackseerr.discovery_feedback.artist_genres", lambda db, name, mbid=None, library_only=False: [])
    monkeypatch.setattr("trackseerr.recommend.listener_counts", lambda db, mbids: {})
    yield
    _RELATED_BY_DISC.clear()


def _mock_discovery(
    artist_ids: dict[str, str] | None = None,
    related_map: dict[str, list[dict]] | None = None,
    track_search: dict[str, list[dict]] | None = None,
) -> MagicMock:
    disc = MagicMock()
    ids = artist_ids or {}
    rel = related_map or {}
    tracks = track_search or {}

    def _search_artist(name: str):
        aid = ids.get(name)
        return {"id": f"deezer:artist:{aid}", "name": name} if aid else None

    disc.search_artist.side_effect = _search_artist
    _RELATED_BY_DISC[id(disc)] = rel
    disc.search.side_effect = lambda q, kind, limit=3: tracks.get(q, [])
    return disc


def test_because_rows_use_top_listened_artists(db: Database, config: Config, user: dict, monkeypatch) -> None:
    monkeypatch.setattr(for_me, "lastfm_top_tracks", lambda *_a, **_kw: [])
    monkeypatch.setattr(for_me, "listenbrainz_picks", lambda *_a, **_kw: [])

    now = datetime.now(timezone.utc)
    for i in range(5):
        db.insert_listen(user["id"], "Radiohead", f"RH {i}", played_at=now - timedelta(minutes=i * 20))
    for i in range(3):
        db.insert_listen(user["id"], "Portishead", f"PH {i}", played_at=now - timedelta(hours=1, minutes=i * 20))
    for i in range(2):
        db.insert_listen(user["id"], "Massive Attack", f"MA {i}", played_at=now - timedelta(hours=3, minutes=i * 20))
    db.insert_listen(user["id"], "Bonobo", "Cirrus", played_at=now - timedelta(hours=6))

    disc = _mock_discovery(
        artist_ids={"Radiohead": "1", "Portishead": "2", "Massive Attack": "3"},
        related_map={
            "1": [{"id": "101", "name": "Thom Yorke", "picture": "https://img/101.jpg"}],
            "2": [{"id": "102", "name": "Beth Gibbons", "picture": None}],
            "3": [{"id": "103", "name": "Tricky", "picture": None}],
        },
    )
    rows = for_me.build_rows(db, config, disc, user)
    because_rows = [r for r in rows if r["key"].startswith("because:")]
    assert [r["key"] for r in because_rows] == ["because:0", "because:1", "because:2"]
    assert [r["title"] for r in because_rows] == [
        "Because you listen to Radiohead",
        "Because you listen to Portishead",
        "Because you listen to Massive Attack",
    ]
    assert because_rows[0]["items"][0]["id"] == "deezer:artist:101"
    assert because_rows[0]["items"][0]["cover_url"] == "https://img/101.jpg"


def test_artist_rows_drop_library_seed_excluded_and_duplicates(
    db: Database, config: Config, user: dict, monkeypatch
) -> None:
    monkeypatch.setattr(for_me, "lastfm_top_tracks", lambda *_a, **_kw: [])
    monkeypatch.setattr(for_me, "listenbrainz_picks", lambda *_a, **_kw: [])

    db.upsert_library_artist({"id": "lib-1", "name": "Owned Artist"})
    db.add_exclusion("artist", "Blocked Artist")

    now = datetime.now(timezone.utc)
    db.insert_listen(user["id"], "Seed One", "T1", played_at=now - timedelta(minutes=30))
    db.insert_listen(user["id"], "Seed One", "T2", played_at=now - timedelta(minutes=60))
    db.insert_listen(user["id"], "Seed Two", "T3", played_at=now - timedelta(minutes=90))

    disc = _mock_discovery(
        artist_ids={"Seed One": "10", "Seed Two": "20"},
        related_map={
            "10": [
                {"id": "201", "name": "Owned Artist", "picture": None},
                {"id": "202", "name": "Seed Two", "picture": None},
                {"id": "203", "name": "Blocked Artist", "picture": None},
                {"id": "204", "name": "Shared Gem", "picture": None},
            ],
            "20": [
                {"id": "204", "name": "Shared Gem", "picture": None},
                {"id": "205", "name": "Unique Two", "picture": None},
            ],
        },
    )
    rows = for_me.build_rows(db, config, disc, user)
    by_key = {r["key"]: r for r in rows}
    assert [i["artist"] for i in by_key["because:0"]["items"]] == ["Shared Gem"]
    assert [i["artist"] for i in by_key["because:1"]["items"]] == ["Unique Two"]


def test_related_artists_carry_picture() -> None:
    client = DiscoveryClient()
    resp = MagicMock()
    resp.status_code = 200
    resp.json.return_value = {
        "data": [
            {"id": 55, "name": "Boards of Canada", "picture_xl": "https://cdn.deezer.com/xl.jpg"},
            {"id": 56, "name": "Autechre", "picture_big": "https://cdn.deezer.com/big.jpg"},
            {"id": 57, "name": "Squarepusher"},
        ]
    }
    client._deezer_get = MagicMock(return_value=resp)
    out = client.get_related_artists("42", limit=10)
    assert out == [
        {"id": "55", "name": "Boards of Canada", "picture": "https://cdn.deezer.com/xl.jpg"},
        {"id": "56", "name": "Autechre", "picture": "https://cdn.deezer.com/big.jpg"},
        {"id": "57", "name": "Squarepusher", "picture": None},
    ]


def test_played_row_drops_owned_and_resolves_deezer(db: Database, config: Config, user: dict, monkeypatch) -> None:
    art = db.upsert_library_artist({"id": "art-1", "name": "Owned Band"})
    alb = db.upsert_library_album({"id": "alb-1", "artist_id": art["id"], "title": "Owned Album"})
    trk = db.upsert_library_track({"id": "trk-1", "album_id": alb["id"], "artist_id": art["id"], "title": "Owned Song"})
    db.upsert_library_file(
        {"id": "file-1", "track_id": trk["id"], "file_path": "/music/owned.flac", "relative_path": "owned.flac", "codec": "FLAC"}
    )

    monkeypatch.setattr(
        for_me,
        "lastfm_top_tracks",
        lambda *_a, **_kw: [
            ImportListItem(kind="track", external_key="1", artist_name="Owned Band", track_title="Owned Song"),
            ImportListItem(kind="track", external_key="2", artist_name="Fresh Band", track_title="Fresh Song", album_title="Fresh LP"),
        ],
    )
    monkeypatch.setattr(for_me, "listenbrainz_picks", lambda *_a, **_kw: [])

    deezer_hit = {
        "id": "deezer:track:999",
        "item_type": "track",
        "title": "Fresh Song",
        "artist": "Fresh Band",
        "album": "Fresh LP",
        "cover_url": "https://img/fresh.jpg",
        "artist_discovery_id": "deezer:artist:888",
    }
    disc = _mock_discovery(track_search={"Fresh Band Fresh Song": [deezer_hit]})
    rows = for_me.build_rows(db, config, disc, user)
    played = next(r for r in rows if r["key"] == "played")
    assert played["items"] == [deezer_hit]


def test_played_row_keeps_unresolved_as_plain_item(db: Database, config: Config, user: dict, monkeypatch) -> None:
    monkeypatch.setattr(
        for_me,
        "lastfm_top_tracks",
        lambda *_a, **_kw: [
            ImportListItem(kind="track", external_key="1", artist_name="Obscure Band", track_title="Rare Cut", album_title="Demo"),
        ],
    )
    monkeypatch.setattr(for_me, "listenbrainz_picks", lambda *_a, **_kw: [])

    disc = _mock_discovery(artist_ids={"Obscure Band": "99"}, track_search={})
    rows = for_me.build_rows(db, config, disc, user)
    played = next(r for r in rows if r["key"] == "played")
    assert played["items"] == [
        {
            "id": "lastfm:obscure band:rare cut",
            "item_type": "track",
            "title": "Rare Cut",
            "artist": "Obscure Band",
            "album": "Demo",
            "artist_discovery_id": "deezer:artist:99",
        }
    ]


def test_release_rows_split_soon_and_new(db: Database, config: Config, user: dict, monkeypatch) -> None:
    monkeypatch.setattr(for_me, "lastfm_top_tracks", lambda *_a, **_kw: [])
    monkeypatch.setattr(for_me, "listenbrainz_picks", lambda *_a, **_kw: [])

    today = datetime.now(timezone.utc).date()
    art = db.upsert_library_artist({"id": "art-new", "name": "Cal Artist"})

    db.upsert_library_album(
        {
            "id": "alb-miss",
            "artist_id": art["id"],
            "title": "Missing LP",
            "release_date": (today - timedelta(days=3)).isoformat(),
            "total_tracks": 1,
        }
    )
    db.upsert_library_album(
        {
            "id": "alb-up-10",
            "artist_id": art["id"],
            "title": "Upcoming 10d",
            "release_date": (today + timedelta(days=10)).isoformat(),
            "total_tracks": 1,
        }
    )
    db.upsert_library_album(
        {
            "id": "alb-up-60",
            "artist_id": art["id"],
            "title": "Upcoming 60d",
            "release_date": (today + timedelta(days=60)).isoformat(),
            "total_tracks": 1,
        }
    )
    alb_dl = db.upsert_library_album(
        {
            "id": "alb-dl",
            "artist_id": art["id"],
            "title": "Downloaded LP",
            "release_date": (today - timedelta(days=5)).isoformat(),
            "total_tracks": 1,
        }
    )
    trk_dl = db.upsert_library_track({"id": "trk-dl", "album_id": alb_dl["id"], "artist_id": art["id"], "title": "Done"})
    db.upsert_library_file(
        {"id": "file-dl", "track_id": trk_dl["id"], "file_path": "/music/done.flac", "relative_path": "done.flac", "codec": "FLAC"}
    )

    rows = for_me.build_rows(db, config, _mock_discovery(), user)
    keys = [r["key"] for r in rows]
    assert keys.index("soon") < keys.index("new")

    soon_row = next(r for r in rows if r["key"] == "soon")
    assert [i["title"] for i in soon_row["items"]] == ["Upcoming 10d", "Upcoming 60d"]
    assert [i["release_status"] for i in soon_row["items"]] == ["upcoming", "upcoming"]

    new_row = next(r for r in rows if r["key"] == "new")
    assert [i["title"] for i in new_row["items"]] == ["Missing LP"]
    assert new_row["items"][0]["release_status"] == "missing"


def test_release_rows_follow_artist_metadata_profile(db: Database, config: Config, user: dict, monkeypatch) -> None:
    monkeypatch.setattr(for_me, "lastfm_top_tracks", lambda *_a, **_kw: [])
    monkeypatch.setattr(for_me, "listenbrainz_picks", lambda *_a, **_kw: [])

    profile = db.create_metadata_profile(
        name="Studio Only", primary_types=["album"], secondary_types=["studio"]
    )
    art = db.upsert_library_artist(
        {"id": "art-prof", "name": "Profiled Artist", "metadata_profile_id": profile["id"]}
    )
    today = datetime.now(timezone.utc).date()
    db.upsert_library_album(
        {
            "id": "alb-studio",
            "artist_id": art["id"],
            "title": "Studio Upcoming",
            "album_type": "album",
            "secondary_types": [],
            "release_date": (today + timedelta(days=10)).isoformat(),
            "total_tracks": 1,
        }
    )
    db.upsert_library_album(
        {
            "id": "alb-live",
            "artist_id": art["id"],
            "title": "Live Upcoming",
            "album_type": "album",
            "secondary_types": ["live"],
            "release_date": (today + timedelta(days=12)).isoformat(),
            "total_tracks": 1,
        }
    )

    rows = for_me.build_rows(db, config, _mock_discovery(), user)
    soon_row = next(r for r in rows if r["key"] == "soon")
    assert [i["title"] for i in soon_row["items"]] == ["Studio Upcoming"]


def test_release_rows_no_profile_allows_everything(db: Database, config: Config, user: dict, monkeypatch) -> None:
    monkeypatch.setattr(for_me, "lastfm_top_tracks", lambda *_a, **_kw: [])
    monkeypatch.setattr(for_me, "listenbrainz_picks", lambda *_a, **_kw: [])

    art = db.upsert_library_artist({"id": "art-noprof", "name": "No Profile Artist"})
    today = datetime.now(timezone.utc).date()
    db.upsert_library_album(
        {
            "id": "alb-live-ok",
            "artist_id": art["id"],
            "title": "Live Allowed",
            "album_type": "album",
            "secondary_types": ["live"],
            "release_date": (today + timedelta(days=10)).isoformat(),
            "total_tracks": 1,
        }
    )

    rows = for_me.build_rows(db, config, _mock_discovery(), user)
    soon_row = next(r for r in rows if r["key"] == "soon")
    assert [i["title"] for i in soon_row["items"]] == ["Live Allowed"]


def test_soon_row_survives_busy_past_week(db: Database, config: Config, user: dict, monkeypatch) -> None:
    monkeypatch.setattr(for_me, "lastfm_top_tracks", lambda *_a, **_kw: [])
    monkeypatch.setattr(for_me, "listenbrainz_picks", lambda *_a, **_kw: [])

    today = datetime.now(timezone.utc).date()
    art = db.upsert_library_artist({"id": "art-busy", "name": "Busy Artist"})
    for idx in range(60):
        db.upsert_library_album(
            {
                "id": f"alb-past-{idx}",
                "artist_id": art["id"],
                "title": f"Past LP {idx:02d}",
                "release_date": (today - timedelta(days=(idx % 14) + 1)).isoformat(),
                "total_tracks": 1,
            }
        )
    db.upsert_library_album(
        {
            "id": "alb-soon-1",
            "artist_id": art["id"],
            "title": "Soonest LP",
            "release_date": (today + timedelta(days=7)).isoformat(),
            "total_tracks": 1,
        }
    )

    rows = for_me.build_rows(db, config, _mock_discovery(), user)
    soon_row = next(r for r in rows if r["key"] == "soon")
    assert [i["title"] for i in soon_row["items"]] == ["Soonest LP"]
    new_row = next(r for r in rows if r["key"] == "new")
    assert len(new_row["items"]) == for_me.ROW_LIMIT


def test_release_rows_skip_unknown_titles(db: Database, config: Config, user: dict, monkeypatch) -> None:
    monkeypatch.setattr(for_me, "lastfm_top_tracks", lambda *_a, **_kw: [])
    monkeypatch.setattr(for_me, "listenbrainz_picks", lambda *_a, **_kw: [])

    today = datetime.now(timezone.utc).date()
    art = db.upsert_library_artist({"id": "art-unk", "name": "Unknown Artist"})
    db.upsert_library_album(
        {
            "id": "alb-unk",
            "artist_id": art["id"],
            "title": "[unknown]",
            "release_date": (today + timedelta(days=20)).isoformat(),
            "total_tracks": 1,
        }
    )

    rows = for_me.build_rows(db, config, _mock_discovery(), user)
    assert all(r["key"] not in {"soon", "new"} for r in rows)


def test_release_rows_attach_deezer_album_id(db: Database, config: Config, user: dict, monkeypatch) -> None:
    monkeypatch.setattr(for_me, "lastfm_top_tracks", lambda *_a, **_kw: [])
    monkeypatch.setattr(for_me, "listenbrainz_picks", lambda *_a, **_kw: [])

    today = datetime.now(timezone.utc).date()
    art = db.upsert_library_artist({"id": "art-dz", "name": "Daft Punk"})
    db.upsert_library_album(
        {
            "id": "alb-dz",
            "artist_id": art["id"],
            "title": "Discovery",
            "release_date": (today + timedelta(days=5)).isoformat(),
            "total_tracks": 1,
        }
    )

    discovery = _mock_discovery()
    discovery.search.side_effect = None
    discovery.search.return_value = [
        {
            "id": "deezer:album:9",
            "artist": "Daft Punk",
            "title": "Discovery",
            "artist_discovery_id": "deezer:artist:27",
        }
    ]
    rows = for_me.build_rows(db, config, discovery, user)
    soon_row = next(r for r in rows if r["key"] == "soon")
    item = soon_row["items"][0]
    assert item["id"] == "deezer:album:9"
    assert item["album_discovery_id"] == "deezer:album:9"
    assert item["artist_discovery_id"] == "deezer:artist:27"
    assert "library_artist_id" not in item


def test_release_rows_skip_non_matching_album(db: Database, config: Config, user: dict, monkeypatch) -> None:
    monkeypatch.setattr(for_me, "lastfm_top_tracks", lambda *_a, **_kw: [])
    monkeypatch.setattr(for_me, "listenbrainz_picks", lambda *_a, **_kw: [])

    today = datetime.now(timezone.utc).date()
    art = db.upsert_library_artist({"id": "art-nomatch", "name": "Daft Punk"})
    db.upsert_library_album(
        {
            "id": "alb-nomatch",
            "artist_id": art["id"],
            "title": "Discovery",
            "release_date": (today + timedelta(days=5)).isoformat(),
            "total_tracks": 1,
        }
    )

    discovery = _mock_discovery(artist_ids={"Daft Punk": "27"})
    discovery.search.side_effect = None
    discovery.search.return_value = [{"id": "deezer:album:9", "artist": "Different Artist", "title": "Discovery"}]
    rows = for_me.build_rows(db, config, discovery, user)
    soon_row = next(r for r in rows if r["key"] == "soon")
    item = soon_row["items"][0]
    assert item["id"] == "library:album:alb-nomatch"
    assert "album_discovery_id" not in item
    assert item["artist_discovery_id"] == "deezer:artist:27"


def _one_calendar_album(db: Database, title: str = "Discovery", **album_extra: Any) -> None:
    today = datetime.now(timezone.utc).date()
    art = db.upsert_library_artist({"id": "art-mb", "name": "Daft Punk", "mbid": "artist-mbid-1"})
    db.upsert_library_album(
        {
            "id": "alb-mb",
            "artist_id": art["id"],
            "title": title,
            "release_date": (today + timedelta(days=5)).isoformat(),
            "total_tracks": 1,
            **album_extra,
        }
    )


def test_release_row_uses_catalog_release_group(db: Database, config: Config, user: dict, monkeypatch) -> None:
    monkeypatch.setattr(for_me, "lastfm_top_tracks", lambda *_a, **_kw: [])
    monkeypatch.setattr(for_me, "listenbrainz_picks", lambda *_a, **_kw: [])
    _one_calendar_album(db, mb_release_group_id="rg-cat")
    searched: list[tuple[str, str]] = []
    monkeypatch.setattr(for_me, "_mb_search_release_group", lambda _db, a, t: searched.append((a, t)))

    discovery = _mock_discovery()
    rows = for_me.build_rows(db, config, discovery, user)
    item = next(r for r in rows if r["key"] == "soon")["items"][0]
    assert item["id"] == "musicbrainz:release-group:rg-cat"
    assert item["album_discovery_id"] == "musicbrainz:release-group:rg-cat"
    assert item["artist_discovery_id"] == "musicbrainz:artist:artist-mbid-1"
    assert item["cover_url"] == "https://coverartarchive.org/release-group/rg-cat/front-250"
    assert "library_artist_id" not in item
    assert searched == []
    discovery.search.assert_not_called()


def test_release_row_mb_search_confident_only(db: Database, config: Config, user: dict, lb_live, monkeypatch) -> None:
    monkeypatch.setattr(for_me, "lastfm_top_tracks", lambda *_a, **_kw: [])
    monkeypatch.setattr(for_me, "listenbrainz_picks", lambda *_a, **_kw: [])
    _one_calendar_album(db)
    enricher = MagicMock()
    enricher.search_release_groups.return_value = [
        {"id": "rg-wrong-artist", "title": "Discovery", "artist_credit": "Someone Else", "artist_ids": ["x"]},
        {"id": "rg-wrong-title", "title": "Homework", "artist_credit": "Daft Punk", "artist_ids": ["y"]},
        {"id": "rg-good", "title": "Discovery", "artist_credit": "Daft Punk", "artist_ids": ["a-dp"], "is_various": False},
    ]
    from trackseerr import mb_metadata_store

    monkeypatch.setattr(mb_metadata_store, "get_shared_enricher", lambda _db: enricher)

    discovery = _mock_discovery()
    rows = for_me.build_rows(db, config, discovery, user)
    item = next(r for r in rows if r["key"] == "soon")["items"][0]
    assert item["id"] == "musicbrainz:release-group:rg-good"
    assert item["artist_discovery_id"] == "musicbrainz:artist:a-dp"
    discovery.search.assert_not_called()

    # No confident hit: the old Deezer search takes over.
    enricher.search_release_groups.return_value = [
        {"id": "rg-wrong-artist", "title": "Discovery", "artist_credit": "Someone Else", "artist_ids": ["x"]}
    ]
    assert for_me._mb_search_release_group(db, "Daft Punk", "Discovery") is None
    enricher.search_release_groups.return_value = None  # transient MusicBrainz failure
    assert for_me._mb_search_release_group(db, "Daft Punk", "Discovery") is None


def test_release_row_deezer_fallback(db: Database, config: Config, user: dict, monkeypatch) -> None:
    monkeypatch.setattr(for_me, "lastfm_top_tracks", lambda *_a, **_kw: [])
    monkeypatch.setattr(for_me, "listenbrainz_picks", lambda *_a, **_kw: [])
    _one_calendar_album(db)
    monkeypatch.setattr(for_me, "_mb_search_release_group", lambda _db, _a, _t: None)
    discovery = _mock_discovery()
    discovery.search.side_effect = None
    discovery.search.return_value = [
        {"id": "deezer:album:9", "artist": "Daft Punk", "title": "Discovery", "artist_discovery_id": "deezer:artist:27"}
    ]
    rows = for_me.build_rows(db, config, discovery, user)
    item = next(r for r in rows if r["key"] == "soon")["items"][0]
    assert item["id"] == "deezer:album:9"
    assert item["artist_discovery_id"] == "deezer:artist:27"


def test_search_artist_cached_per_artist_per_build(db: Database) -> None:
    raw_items = [
        ImportListItem(kind="track", external_key="1", artist_name="Repeat Artist", track_title="Track A"),
        ImportListItem(kind="track", external_key="2", artist_name="Repeat Artist", track_title="Track B"),
    ]
    disc = _mock_discovery(artist_ids={"Repeat Artist": "55"}, track_search={})
    row = for_me._build_track_row(db, disc, raw_items, "played", "Played", "lastfm")
    assert row is not None
    assert len(row["items"]) == 2
    assert all(it["artist_discovery_id"] == "deezer:artist:55" for it in row["items"])
    assert disc.search_artist.call_count == 1


def test_similar_row_scores_by_seed_overlap(db: Database, config: Config, user: dict, monkeypatch) -> None:
    monkeypatch.setattr(for_me, "lastfm_top_tracks", lambda *_a, **_kw: [])
    monkeypatch.setattr(for_me, "listenbrainz_picks", lambda *_a, **_kw: [])

    art1 = db.upsert_library_artist({"id": "s-1", "name": "Lib Alpha"})
    alb1 = db.upsert_library_album({"id": "la-1", "artist_id": art1["id"], "title": "A1"})
    trk1 = db.upsert_library_track({"id": "lt-1", "album_id": alb1["id"], "artist_id": art1["id"], "title": "T1"})
    db.upsert_library_file({"id": "lf-1", "track_id": trk1["id"], "file_path": "/m/1.flac", "relative_path": "1.flac", "codec": "FLAC"})

    art2 = db.upsert_library_artist({"id": "s-2", "name": "Lib Beta"})
    alb2 = db.upsert_library_album({"id": "la-2", "artist_id": art2["id"], "title": "A2"})
    trk2 = db.upsert_library_track({"id": "lt-2", "album_id": alb2["id"], "artist_id": art2["id"], "title": "T2"})
    db.upsert_library_file({"id": "lf-2", "track_id": trk2["id"], "file_path": "/m/2.flac", "relative_path": "2.flac", "codec": "FLAC"})

    disc = _mock_discovery(
        artist_ids={"Lib Alpha": "1", "Lib Beta": "2"},
        related_map={
            "1": [{"id": "501", "name": "One Seed Only"}, {"id": "502", "name": "Both Seeds"}],
            "2": [{"id": "502", "name": "Both Seeds"}, {"id": "503", "name": "Another Single"}],
        },
    )
    rows = for_me.build_rows(db, config, disc, user)
    similar = next(r for r in rows if r["key"] == "similar")
    assert [i["artist"] for i in similar["items"]] == ["Both Seeds", "Another Single", "One Seed Only"]


def test_now_row_only_within_30_minutes(db: Database, user: dict) -> None:
    now = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
    disc = _mock_discovery(
        artist_ids={"Current Artist": "77"},
        related_map={"77": [{"id": "771", "name": "Next Artist", "picture": None}]},
    )

    db.insert_listen(user["id"], "Current Artist", "Track A", played_at=now - timedelta(minutes=45))
    assert for_me.build_now_row(db, disc, user, now=now) is None

    db.insert_listen(user["id"], "Current Artist", "Track B", played_at=now - timedelta(minutes=10))
    row = for_me.build_now_row(db, disc, user, now=now)
    assert row is not None
    assert row["key"] == "now"
    assert row["title"] == "Because you're playing Current Artist"
    assert [i["artist"] for i in row["items"]] == ["Next Artist"]


def test_snapshot_roundtrip_and_staleness(db: Database, user: dict) -> None:
    assert for_me.load_snapshot(db, user["id"]) is None
    assert for_me.is_stale(None) is True

    t0 = datetime(2026, 12, 10, 0, 0, tzinfo=timezone.utc)
    rows = [{"key": "played", "title": "Songs you play but don't own", "kind": "tracks", "items": []}]
    for_me.save_snapshot(db, user["id"], rows, now=t0)

    loaded = for_me.load_snapshot(db, user["id"])
    assert loaded == {"rows": rows, "built_at": t0.isoformat(timespec="seconds"), "meta": {"version": for_me.SNAPSHOT_VERSION}}
    assert for_me.is_stale(loaded, now=t0 + timedelta(hours=6)) is False
    assert for_me.is_stale(loaded, now=t0 + timedelta(hours=13)) is True


def test_get_or_build_returns_stale_flag(db: Database, config: Config, user: dict) -> None:
    old = datetime.now(timezone.utc) - timedelta(hours=15)
    cached_rows = [{"key": "cached", "title": "Cached", "kind": "artists", "items": []}]
    for_me.save_snapshot(db, user["id"], cached_rows, now=old)

    res = for_me.get_or_build(db, config, _mock_discovery(), user)
    assert res["stale"] is True
    assert res["rows"] == cached_rows


def test_force_rebuilds(db: Database, config: Config, user: dict, monkeypatch) -> None:
    monkeypatch.setattr(for_me, "lastfm_top_tracks", lambda *_a, **_kw: [])
    monkeypatch.setattr(for_me, "listenbrainz_picks", lambda *_a, **_kw: [])

    old = datetime.now(timezone.utc) - timedelta(hours=15)
    for_me.save_snapshot(db, user["id"], [{"key": "stale-row", "title": "Old", "kind": "artists", "items": []}], now=old)

    now = datetime.now(timezone.utc)
    db.insert_listen(user["id"], "Fresh Seed", "Track", played_at=now - timedelta(hours=2))
    disc = _mock_discovery(
        artist_ids={"Fresh Seed": "99"},
        related_map={"99": [{"id": "991", "name": "Fresh Related", "picture": None}]},
    )

    res = for_me.get_or_build(db, config, disc, user, force=True)
    assert res["stale"] is False
    assert [r["key"] for r in res["rows"]] == ["because:0"]


def test_upstream_failure_gives_empty_row_not_error(
    db: Database, config: Config, user: dict, monkeypatch
) -> None:
    monkeypatch.setattr(for_me, "lastfm_top_tracks", lambda *_a, **_kw: [])
    monkeypatch.setattr(for_me, "listenbrainz_picks", lambda *_a, **_kw: [])

    db.insert_listen(user["id"], "Radiohead", "Creep", played_at=datetime.now(timezone.utc) - timedelta(hours=1))
    disc = MagicMock()
    _set_similar(monkeypatch, MagicMock(side_effect=requests.RequestException("Deezer 503")))

    rows = for_me.build_rows(db, config, disc, user)
    assert rows == []


def test_recommended_row_built_from_lb_recommendations(
    db: Database, config: Config, user: dict, monkeypatch
) -> None:
    from trackseerr.clients.import_lists.base import ImportListItem

    monkeypatch.setattr(for_me, "lastfm_top_tracks", lambda *_a, **_kw: [])
    monkeypatch.setattr(for_me, "listenbrainz_picks", lambda *_a, **_kw: [])
    monkeypatch.setattr(
        for_me,
        "listenbrainz_recommendations",
        lambda *_a, **_kw: [
            ImportListItem(
                kind="track",
                external_key="mbid-1",
                artist_name="Boards of Canada",
                track_title="Roygbiv",
                album_title="Music Has the Right to Children",
                mbid="mbid-1",
            )
        ],
    )

    rows = for_me.build_rows(db, config, _mock_discovery(), user)
    assert len(rows) == 1
    row = rows[0]
    assert row["key"] == "recommended"
    assert row["title"] == "Picked by listeners like you"
    assert row["kind"] == "tracks"
    assert len(row["items"]) == 1
    assert row["items"][0]["artist"] == "Boards of Canada"
    assert row["items"][0]["title"] == "Roygbiv"


def test_recommended_row_skips_tracks_already_in_picks(
    db: Database, config: Config, user: dict, monkeypatch
) -> None:
    from trackseerr.clients.import_lists.base import ImportListItem

    monkeypatch.setattr(for_me, "lastfm_top_tracks", lambda *_a, **_kw: [])
    monkeypatch.setattr(
        for_me,
        "listenbrainz_picks",
        lambda *_a, **_kw: [
            ImportListItem(
                kind="track",
                external_key="pick-1",
                artist_name="Boards of Canada",
                track_title="Roygbiv",
                mbid="pick-1",
            )
        ],
    )
    monkeypatch.setattr(
        for_me,
        "listenbrainz_recommendations",
        lambda *_a, **_kw: [
            ImportListItem(
                kind="track",
                external_key="rec-1",
                artist_name="Boards of Canada",
                track_title="Roygbiv",
                mbid="rec-1",
            ),
            ImportListItem(
                kind="track",
                external_key="rec-2",
                artist_name="Aphex Twin",
                track_title="Xtal",
                mbid="rec-2",
            ),
        ],
    )

    rows = for_me.build_rows(db, config, _mock_discovery(), user)
    by_key = {r["key"]: r for r in rows}
    assert [it["title"] for it in by_key["picks"]["items"]] == ["Roygbiv"]
    assert [it["title"] for it in by_key["recommended"]["items"]] == ["Xtal"]


def test_listenbrainz_recommendations_resolves_names_in_chunks(db: Database, user: dict, monkeypatch) -> None:
    from trackseerr import listening_playlists

    monkeypatch.setattr(
        listening_playlists,
        "_scrobble_config",
        lambda *_a, **_kw: {"listenbrainz_username": "alice", "listenbrainz_token": "tok"},
    )
    mbids = [f"00000000-0000-0000-0000-{i:012d}" for i in range(60)]
    meta_calls: list[list[str]] = []

    def fake_get_json(url: str, *, params=None, headers=None, ok_statuses=(200,)):
        if "/cf/recommendation/user/" in url:
            assert ok_statuses == (200, 204)
            return {"payload": {"mbids": [{"recording_mbid": m, "score": 1.0} for m in mbids]}}
        assert "/metadata/recording/" in url
        chunk = params["recording_mbids"].split(",")
        meta_calls.append(chunk)
        return {
            m: {
                "recording": {"name": f"Track {m[-2:]}"},
                "artist": {"name": "Artist"},
                "release": {"name": "Album"},
            }
            for m in chunk
        }

    monkeypatch.setattr(listening_playlists, "get_json", fake_get_json)
    items = listening_playlists.listenbrainz_recommendations(db, user["id"])
    assert len(meta_calls) == 2
    assert len(meta_calls[0]) == 50
    assert len(meta_calls[1]) == 10
    assert len(items) == 60
    assert items[0].mbid == mbids[0]
    assert items[0].track_title == "Track 00"


def test_listenbrainz_recommendations_204_returns_empty(db: Database, user: dict, monkeypatch) -> None:
    from trackseerr import listening_playlists

    monkeypatch.setattr(
        listening_playlists,
        "_scrobble_config",
        lambda *_a, **_kw: {"listenbrainz_username": "alice"},
    )
    monkeypatch.setattr(listening_playlists, "get_json", lambda *_a, **_kw: {})
    assert listening_playlists.listenbrainz_recommendations(db, user["id"]) == []


def test_spotlight_rows_use_non_top_seeds(db: Database, config: Config, user: dict, monkeypatch) -> None:
    monkeypatch.setattr(for_me, "lastfm_top_tracks", lambda *_a, **_kw: [])
    monkeypatch.setattr(for_me, "listenbrainz_picks", lambda *_a, **_kw: [])
    monkeypatch.setattr(for_me, "listenbrainz_recommendations", lambda *_a, **_kw: [])

    now = datetime.now(timezone.utc)
    for artist, count in [("Top One", 6), ("Top Two", 5), ("Top Three", 4), ("Spotlight A", 2), ("Spotlight B", 1)]:
        for i in range(count):
            db.insert_listen(user["id"], artist, f"T{i}", played_at=now - timedelta(days=i + 1))

    disc = _mock_discovery(
        artist_ids={"Top One": "1", "Top Two": "2", "Top Three": "3", "Spotlight A": "4", "Spotlight B": "5"},
        related_map={
            "1": [{"id": "101", "name": "Rel 1", "picture": None}],
            "2": [{"id": "102", "name": "Rel 2", "picture": None}],
            "3": [{"id": "103", "name": "Rel 3", "picture": None}],
            "4": [{"id": "104", "name": "Rel A", "picture": None}],
            "5": [{"id": "105", "name": "Rel B", "picture": None}],
        },
    )
    rows = for_me.build_rows(db, config, disc, user, rng=random.Random(0))
    spotlight_rows = [r for r in rows if r["key"].startswith("spotlight:")]
    assert [r["key"] for r in spotlight_rows] == ["spotlight:0", "spotlight:1"]
    titles = {r["title"] for r in spotlight_rows}
    assert titles == {
        "You like Spotlight A — check these out",
        "You like Spotlight B — check these out",
    }
    assert all(r["kind"] == "artists" for r in spotlight_rows)


def test_spotlight_downloads_only_for_admins(db: Database, user: dict) -> None:
    admin = db.upsert_user("admin-1", "admin", "admin@example.com", is_admin=True)
    now = datetime.now(timezone.utc)

    db.upsert_library_artist({"id": "ar-dl", "name": "Recent Download"})
    db.upsert_library_album({"id": "al-dl", "artist_id": "ar-dl", "title": "New Album"})
    db.upsert_library_track({"id": "tr-dl", "album_id": "al-dl", "artist_id": "ar-dl", "title": "Track 1"})
    db.upsert_library_artist({"id": "ar-both", "name": "Played And Downloaded"})
    db.upsert_library_album({"id": "al-both", "artist_id": "ar-both", "title": "Both Album"})
    db.upsert_library_track({"id": "tr-both", "album_id": "al-both", "artist_id": "ar-both", "title": "Track 2"})

    recent_iso = (now - timedelta(days=2)).isoformat(timespec="seconds")
    with db._lock, db.conn:
        db.conn.execute(
            "INSERT INTO library_files (id, track_id, file_path, relative_path, codec, quality_name, date_added) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("f-dl", "tr-dl", "/music/dl.flac", "dl.flac", "flac", "FLAC", recent_iso),
        )
        db.conn.execute(
            "INSERT INTO library_files (id, track_id, file_path, relative_path, codec, quality_name, date_added) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("f-both", "tr-both", "/music/both.flac", "both.flac", "flac", "FLAC", recent_iso),
        )

    for target_user in (user, admin):
        db.insert_listen(target_user["id"], "Played And Downloaded", "T1", played_at=now - timedelta(days=1))
        db.insert_listen(target_user["id"], "Played Only", "T2", played_at=now - timedelta(days=1))

    regular_candidates = dict(for_me._spotlight_candidates(db, user, set()))
    assert regular_candidates == {"Played And Downloaded": 1, "Played Only": 1}

    admin_candidates = dict(for_me._spotlight_candidates(db, admin, set()))
    assert admin_candidates == {
        "Played And Downloaded": 3,
        "Played Only": 1,
        "Recent Download": 2,
    }


def test_spotlight_avoids_recent_history(db: Database, config: Config, user: dict, monkeypatch) -> None:
    monkeypatch.setattr(for_me, "lastfm_top_tracks", lambda *_a, **_kw: [])
    monkeypatch.setattr(for_me, "listenbrainz_picks", lambda *_a, **_kw: [])
    monkeypatch.setattr(for_me, "listenbrainz_recommendations", lambda *_a, **_kw: [])

    now = datetime.now(timezone.utc)
    for artist, count in [("T1", 5), ("T2", 4), ("T3", 3), ("Obvious Seed", 2), ("Fresh Choice", 1)]:
        for i in range(count):
            db.insert_listen(user["id"], artist, f"Track {i}", played_at=now - timedelta(days=i + 1))

    disc = _mock_discovery(
        artist_ids={"T1": "1", "T2": "2", "T3": "3", "Obvious Seed": "4", "Fresh Choice": "5"},
        related_map={
            "1": [{"id": "101", "name": "R1", "picture": None}],
            "2": [{"id": "102", "name": "R2", "picture": None}],
            "3": [{"id": "103", "name": "R3", "picture": None}],
            "4": [{"id": "104", "name": "R4", "picture": None}],
            "5": [{"id": "105", "name": "R5", "picture": None}],
        },
    )
    rows, meta = for_me.build_rows_with_meta(
        db,
        config,
        disc,
        user,
        spotlight_history=["obvious seed"],
        rng=random.Random(1),
    )
    spotlight_rows = [r for r in rows if r["key"].startswith("spotlight:")]
    assert len(spotlight_rows) == 1
    assert spotlight_rows[0]["title"] == "You like Fresh Choice — check these out"
    assert meta["spotlight_history"][0] == "fresh choice"


def test_spotlight_history_saved_and_capped(db: Database, config: Config, user: dict, monkeypatch) -> None:
    monkeypatch.setattr(for_me, "lastfm_top_tracks", lambda *_a, **_kw: [])
    monkeypatch.setattr(for_me, "listenbrainz_picks", lambda *_a, **_kw: [])
    monkeypatch.setattr(for_me, "listenbrainz_recommendations", lambda *_a, **_kw: [])

    old_history = [f"prev artist {i}" for i in range(for_me._SPOTLIGHT_HISTORY)]
    old_time = datetime.now(timezone.utc) - timedelta(hours=15)
    for_me.save_snapshot(db, user["id"], [], now=old_time, meta={"spotlight_history": old_history})

    now = datetime.now(timezone.utc)
    for artist, count in [("T1", 5), ("T2", 4), ("T3", 3), ("New Spot A", 2), ("New Spot B", 1)]:
        for i in range(count):
            db.insert_listen(user["id"], artist, f"Track {i}", played_at=now - timedelta(days=i + 1))

    disc = _mock_discovery(
        artist_ids={"T1": "1", "T2": "2", "T3": "3", "New Spot A": "4", "New Spot B": "5"},
        related_map={
            "1": [{"id": "101", "name": "R1", "picture": None}],
            "2": [{"id": "102", "name": "R2", "picture": None}],
            "3": [{"id": "103", "name": "R3", "picture": None}],
            "4": [{"id": "104", "name": "R4", "picture": None}],
            "5": [{"id": "105", "name": "R5", "picture": None}],
        },
    )
    for_me.get_or_build(db, config, disc, user, force=True)
    snap = for_me.load_snapshot(db, user["id"])
    assert snap is not None
    history = snap["meta"]["spotlight_history"]
    assert len(history) == for_me._SPOTLIGHT_HISTORY
    assert set(history[:2]) == {"new spot a", "new spot b"}
    assert history[2:] == old_history[: for_me._SPOTLIGHT_HISTORY - 2]


def test_spotlight_empty_seed_retries_next(db: Database, config: Config, user: dict, monkeypatch) -> None:
    monkeypatch.setattr(for_me, "lastfm_top_tracks", lambda *_a, **_kw: [])
    monkeypatch.setattr(for_me, "listenbrainz_picks", lambda *_a, **_kw: [])
    monkeypatch.setattr(for_me, "listenbrainz_recommendations", lambda *_a, **_kw: [])

    now = datetime.now(timezone.utc)
    for artist, count in [("T1", 5), ("T2", 4), ("T3", 3), ("Empty Seed", 2), ("Working Seed", 1)]:
        for i in range(count):
            db.insert_listen(user["id"], artist, f"Track {i}", played_at=now - timedelta(days=i + 1))

    disc = _mock_discovery(
        artist_ids={"T1": "1", "T2": "2", "T3": "3", "Empty Seed": "4", "Working Seed": "5"},
        related_map={
            "1": [{"id": "101", "name": "R1", "picture": None}],
            "2": [{"id": "102", "name": "R2", "picture": None}],
            "3": [{"id": "103", "name": "R3", "picture": None}],
            "4": [],
            "5": [{"id": "105", "name": "Working Related", "picture": None}],
        },
    )
    rows = for_me.build_rows(db, config, disc, user, rng=random.Random(0))
    spotlight_rows = [r for r in rows if r["key"].startswith("spotlight:")]
    assert len(spotlight_rows) == 1
    assert spotlight_rows[0]["key"] == "spotlight:0"
    assert spotlight_rows[0]["title"] == "You like Working Seed — check these out"


def test_load_snapshot_reads_old_bare_list_payload(db: Database, user: dict) -> None:
    old_rows = [{"key": "because:0", "title": "Because", "kind": "artists", "items": []}]
    built_at = "2026-12-10T00:00:00+00:00"
    with db._lock, db.conn:
        db.conn.execute(
            "INSERT INTO for_me_snapshots (user_id, payload, built_at) VALUES (?, ?, ?)",
            (user["id"], json.dumps(old_rows), built_at),
        )

    loaded = for_me.load_snapshot(db, user["id"])
    assert loaded == {"rows": old_rows, "built_at": built_at, "meta": {}}


def test_lidarr_mode_filters_owned_artists_and_tracks_via_snapshot(
    db: Database, config: Config, user: dict, monkeypatch
) -> None:
    from trackseerr import lidarr_library

    db.update_media_management_settings({"library_mode": "lidarr"})
    db.upsert_library_artist({"id": "nat-1", "name": "Native Only Artist"})

    lidarr_artists = [lidarr_library.artist_row({"id": 1, "artistName": "Lidarr Owned Artist"})]
    lidarr_albums = [
        lidarr_library.album_row(
            {
                "id": 10,
                "title": "Owned Album",
                "artist": {"id": 2, "artistName": "Lidarr Band"},
                "statistics": {"trackCount": 10, "trackFileCount": 10},
            }
        ),
        lidarr_library.album_row(
            {
                "id": 11,
                "title": "Partial Album",
                "artist": {"id": 2, "artistName": "Lidarr Band"},
                "statistics": {"trackCount": 10, "trackFileCount": 3},
            }
        ),
    ]

    monkeypatch.setattr(for_me, "build_lidarr_client", lambda *_a, **_kw: MagicMock())
    monkeypatch.setattr(
        lidarr_library,
        "snapshot",
        lambda kind, _client: lidarr_artists if kind == "artists" else lidarr_albums,
    )

    kept_artists = for_me._filter_artist_candidates(
        db,
        _mock_discovery(),
        [
            {"deezer_id": "101", "name": "Lidarr Owned Artist"},
            {"deezer_id": "102", "name": "Native Only Artist"},
            {"deezer_id": "103", "name": "Fresh Artist"},
        ],
        seed_clean=set(),
        seen_clean=None,
        config=config,
    )
    assert [a["artist"] for a in kept_artists] == ["Native Only Artist", "Fresh Artist"]

    disc = _mock_discovery()
    track_row = for_me._build_track_row(
        db,
        disc,
        [
            ImportListItem(
                kind="track",
                external_key="1",
                artist_name="Lidarr Band",
                track_title="Owned Song",
                album_title="Owned Album",
            ),
            ImportListItem(
                kind="track",
                external_key="2",
                artist_name="Lidarr Band",
                track_title="Missing Song",
                album_title="Partial Album",
            ),
            ImportListItem(
                kind="track",
                external_key="3",
                artist_name="Other Band",
                track_title="Fresh Song",
                album_title="Unowned Album",
            ),
        ],
        key="picks",
        title="Picks",
        source_prefix="listenbrainz",
        config=config,
    )
    assert track_row is not None
    assert [t["title"] for t in track_row["items"]] == ["Missing Song", "Fresh Song"]


def test_lidarr_mode_snapshot_error_falls_back_to_empty(
    db: Database, config: Config, monkeypatch
) -> None:
    from trackseerr import lidarr_library
    from trackseerr.clients.lidarr import LidarrApiError

    db.update_media_management_settings({"library_mode": "lidarr"})
    monkeypatch.setattr(for_me, "build_lidarr_client", lambda *_a, **_kw: MagicMock())

    def _boom(_kind, _client):
        raise LidarrApiError("lidarr unreachable")

    monkeypatch.setattr(lidarr_library, "snapshot", _boom)

    assert for_me._library_clean_names(db, {"some artist"}, config=config) == set()
    disc = _mock_discovery()
    row = for_me._build_track_row(
        db,
        disc,
        [ImportListItem(kind="track", external_key="1", artist_name="Any", track_title="Track", album_title="Alb")],
        key="picks",
        title="Picks",
        source_prefix="listenbrainz",
        config=config,
    )
    assert row is not None
    assert len(row["items"]) == 1


def test_derive_release_status_rules() -> None:
    from datetime import date

    today = date(2026, 12, 10)
    assert for_me.derive_release_status("2026-12-20", "upcoming", today=today) == "upcoming"
    assert for_me.derive_release_status("2026-12-20", "monitored", today=today) == "upcoming"
    assert for_me.derive_release_status("2026-12-10", "upcoming", today=today) == "missing"
    assert for_me.derive_release_status("2026-12-09", "none", today=today) == "missing"
    assert for_me.derive_release_status("2026-12-09", "partial", today=today) == "partial"
    assert for_me.derive_release_status("2026-12-09", "available", today=today) == "downloaded"
    assert for_me.derive_release_status("bad-date", "none", today=today) is None


def test_deleted_media_request_not_globally_visible_to_other_non_admins(db: Database) -> None:
    from trackseerr.api.routes import discovery as discovery_routes
    from trackseerr.models import MusicRequest, RequestStatus

    owner = db.upsert_user("user-a", "alice", "alice@example.com", is_admin=False)
    other = db.upsert_user("user-b", "bob", "bob@example.com", is_admin=False)
    manager = db.upsert_user("user-mgr", "mgr", "mgr@example.com", is_admin=False)

    req = db.create_request(
        MusicRequest(
            id="req-del-1",
            user_id=owner["id"],
            item_type="album",
            artist="Artist A",
            title="Deleted Album",
            foreign_id="rg-deleted-1",
            status=RequestStatus.AVAILABLE,
        )
    )
    db._conn.execute(
        "UPDATE music_requests SET status_reason = 'files_deleted' WHERE id = ?",
        (req["id"],),
    )
    db._conn.commit()
    deleted_req = db.get_request(req["id"])
    assert deleted_req is not None

    assert discovery_routes._request_visible_to_user(deleted_req, owner["id"], can_manage=False) is True
    assert discovery_routes._request_visible_to_user(deleted_req, other["id"], can_manage=False) is False
    assert discovery_routes._request_visible_to_user(deleted_req, None, can_manage=False) is False
    assert discovery_routes._request_visible_to_user(deleted_req, manager["id"], can_manage=True) is True

    # Verify annotation lookup does not leak request_id or request_status="deleted" to other non-admin
    by_fid_other, by_key_other = discovery_routes._build_request_lookups(db, other)
    assert discovery_routes._match_request(
        {"type": "album", "id": "rg-deleted-1", "artist": "Artist A", "title": "Deleted Album"},
        by_fid_other,
        by_key_other,
    ) is None

    by_fid_owner, by_key_owner = discovery_routes._build_request_lookups(db, owner)
    matched_owner = discovery_routes._match_request(
        {"type": "album", "id": "rg-deleted-1", "artist": "Artist A", "title": "Deleted Album"},
        by_fid_owner,
        by_key_owner,
    )
    assert matched_owner is not None
    item: dict = {"type": "album", "id": "rg-deleted-1", "artist": "Artist A", "title": "Deleted Album"}
    discovery_routes._apply_item_status(item, None, matched_owner)
    assert item["status"] == "none"
    assert item["request_id"] == req["id"]
    assert item["request_status"] == "deleted"


# ---- similar_artists-backed candidates ----


def _sim(name, deezer_id=None, mbid=None, picture=None, relation=None):
    return SimilarArtist(
        name=name, mbid=mbid, score=1.0, source="listenbrainz", picture=picture, deezer_id=deezer_id, relation=relation
    )


def _seed_listens(db: Database, user: dict, artist: str = "Seed One") -> None:
    now = datetime.now(timezone.utc)
    db.insert_listen(user["id"], artist, "T1", played_at=now - timedelta(minutes=30))


def _no_lists(monkeypatch) -> None:
    monkeypatch.setattr(for_me, "lastfm_top_tracks", lambda *_a, **_kw: [])
    monkeypatch.setattr(for_me, "listenbrainz_picks", lambda *_a, **_kw: [])


def test_because_row_uses_similar_artists(db: Database, config: Config, user: dict, monkeypatch) -> None:
    _no_lists(monkeypatch)
    _seed_listens(db, user)
    sim = MagicMock(return_value=[_sim("Neighbour", deezer_id="77", picture="https://img/77.jpg")])
    _set_similar(monkeypatch, sim)
    rows = for_me.build_rows(db, config, MagicMock(), user)
    because = next(r for r in rows if r["key"] == "because:0")
    assert sim.call_args_list[0].args[2] == "Seed One"
    assert because["items"][0]["id"] == "deezer:artist:77"
    assert because["items"][0]["cover_url"] == "https://img/77.jpg"


def test_candidate_without_deezer_id_resolves_itunes(db: Database, config: Config, user: dict, monkeypatch) -> None:
    _no_lists(monkeypatch)
    _seed_listens(db, user)
    _set_similar(monkeypatch, MagicMock(return_value=[_sim("Itunes Only")]))
    resolve = MagicMock(return_value={"id": "itunes:artist:555", "picture": None})
    monkeypatch.setattr(for_me, "resolve_discovery_artist", resolve)
    rows = for_me.build_rows(db, config, MagicMock(), user)
    item = next(r for r in rows if r["key"] == "because:0")["items"][0]
    assert item["id"] == "itunes:artist:555"
    assert item["artist_discovery_id"] == "itunes:artist:555"
    assert item["cover_url"] is None


def test_card_uses_musicbrainz_id_without_search(db: Database, config: Config, user: dict, monkeypatch) -> None:
    _no_lists(monkeypatch)
    _seed_listens(db, user)
    _set_similar(monkeypatch, MagicMock(return_value=[_sim("Mb Only", mbid="m-9")]))
    resolve = MagicMock()
    monkeypatch.setattr(for_me, "resolve_discovery_artist", resolve)
    monkeypatch.setattr(for_me, "artist_picture", MagicMock(return_value="https://img/mb.jpg"))
    rows = for_me.build_rows(db, config, MagicMock(), user)
    item = next(r for r in rows if r["key"] == "because:0")["items"][0]
    assert item["id"] == "musicbrainz:artist:m-9"
    assert item["artist_discovery_id"] == "musicbrainz:artist:m-9"
    assert item["cover_url"] == "https://img/mb.jpg"
    resolve.assert_not_called()


def test_card_without_mbid_still_resolves(db: Database, config: Config, user: dict, monkeypatch) -> None:
    _no_lists(monkeypatch)
    _seed_listens(db, user)
    _set_similar(monkeypatch, MagicMock(return_value=[_sim("No Ids")]))
    resolve = MagicMock(return_value={"id": "itunes:artist:7", "picture": None})
    monkeypatch.setattr(for_me, "resolve_discovery_artist", resolve)
    rows = for_me.build_rows(db, config, MagicMock(), user)
    assert next(r for r in rows if r["key"] == "because:0")["items"][0]["id"] == "itunes:artist:7"
    resolve.assert_called_once()


def test_unresolvable_candidate_skipped(db: Database, config: Config, user: dict, monkeypatch) -> None:
    _no_lists(monkeypatch)
    _seed_listens(db, user)
    _set_similar(monkeypatch, MagicMock(return_value=[_sim("Ghost"), _sim("Real", deezer_id="9")]))
    monkeypatch.setattr(for_me, "resolve_discovery_artist", MagicMock(return_value=None))
    rows = for_me.build_rows(db, config, MagicMock(), user)
    items = next(r for r in rows if r["key"] == "because:0")["items"]
    assert [i["artist"] for i in items] == ["Real"]


def test_library_artist_by_mbid_filtered(db: Database, config: Config, user: dict, monkeypatch) -> None:
    _no_lists(monkeypatch)
    _seed_listens(db, user)
    db.upsert_library_artist({"id": "lib-mb", "name": "Totally Different Name", "foreign_artist_id": "musicbrainz:artist:mb-owned"})
    _set_similar(
        monkeypatch,
        MagicMock(return_value=[_sim("Owned Alias", deezer_id="1", mbid="mb-owned"), _sim("Fresh", deezer_id="2")]),
    )
    rows = for_me.build_rows(db, config, MagicMock(), user)
    items = next(r for r in rows if r["key"] == "because:0")["items"]
    assert [i["artist"] for i in items] == ["Fresh"]


def test_resolution_only_for_kept_candidates(db: Database, config: Config, user: dict, monkeypatch) -> None:
    _no_lists(monkeypatch)
    _seed_listens(db, user)
    db.upsert_library_artist({"id": "lib-1", "name": "Owned Artist"})
    db.add_exclusion("artist", "Blocked Artist")
    _set_similar(
        monkeypatch,
        MagicMock(return_value=[_sim("Owned Artist"), _sim("Blocked Artist"), _sim("Keeper")]),
    )
    resolve = MagicMock(return_value={"id": "itunes:artist:1", "picture": None})
    monkeypatch.setattr(for_me, "resolve_discovery_artist", resolve)
    rows = for_me.build_rows(db, config, MagicMock(), user)
    items = next(r for r in rows if r["key"] == "because:0")["items"]
    assert [i["artist"] for i in items] == ["Keeper"]
    assert [c.args[1] for c in resolve.call_args_list] == ["Keeper"]


# ---- reasons, genres on cards, genre rows ----


def _because_items(db, config, user, monkeypatch, similar, seeds=("Seed One",), extra=None):
    _no_lists(monkeypatch)
    now = datetime.now(timezone.utc)
    for n, seed in enumerate(seeds):
        db.insert_listen(user["id"], seed, "T1", played_at=now - timedelta(minutes=30 + n))
    _set_similar(monkeypatch, similar)
    return for_me.build_rows(db, config, MagicMock(), user)


def test_reason_like_seed(db: Database, config: Config, user: dict, monkeypatch) -> None:
    sim = MagicMock(return_value=[_sim("Neighbour", deezer_id="77")])
    rows = _because_items(db, config, user, monkeypatch, sim)
    assert next(r for r in rows if r["key"] == "because:0")["items"][0]["reason"] == "Like Seed One"


def test_reason_member_relation(db: Database, config: Config, user: dict, monkeypatch) -> None:
    sim = MagicMock(
        return_value=[
            _sim("A", deezer_id="1", relation="member"),
            _sim("B", deezer_id="2", relation="band"),
            _sim("C", deezer_id="3", relation="subgroup"),
            _sim("D", deezer_id="4", relation="collaboration"),
        ]
    )
    rows = _because_items(db, config, user, monkeypatch, sim)
    items = next(r for r in rows if r["key"] == "because:0")["items"]
    assert [i["reason"] for i in items] == [
        "Member of Seed One",
        "Seed One's band",
        "Related to Seed One",
        "Worked with Seed One",
    ]


def test_similar_row_reason_two_seeds(db: Database, monkeypatch) -> None:
    monkeypatch.setattr(for_me, "_similar_library_seeds", lambda _db: ["Lib One", "Lib Two"])
    _set_similar(monkeypatch, MagicMock(return_value=[_sim("Shared", deezer_id="5")]))
    row = for_me._build_similar_row(db, MagicMock(), set())
    assert row is not None
    assert row["items"][0]["reason"] == "Like Lib One and Lib Two"


def test_artist_cards_get_top3_genres(db: Database, config: Config, user: dict, monkeypatch) -> None:
    calls: list[str] = []

    def genres(_db, name, mbid=None):
        calls.append(name)
        return ["Rock", "Pop", "Jazz", "Folk"]

    monkeypatch.setattr(for_me, "artist_genres", genres)
    monkeypatch.setattr("trackseerr.artist_genres.artist_genres", genres)
    monkeypatch.setattr("trackseerr.taste_profile.artist_genres", lambda *_a, **_k: [])
    sim = MagicMock(return_value=[_sim("Neighbour", deezer_id="77")])
    rows = _because_items(db, config, user, monkeypatch, sim)
    item = next(r for r in rows if r["key"] == "because:0")["items"][0]
    assert item["genres"] == ["Rock", "Pop", "Jazz"]
    assert calls.count("Neighbour") == 1


def _genre_setup(db, user, monkeypatch, per_seed):
    _no_lists(monkeypatch)
    now = datetime.now(timezone.utc)
    for plays, seed in ((8, "Seed 1"), (7, "Seed 2"), (6, "Seed 3"), (5, "Seed 4")):
        for i in range(plays):
            db.insert_listen(user["id"], seed, f"T{i}", played_at=now - timedelta(minutes=30 + i))
    table = {"Rocker": ["Rock"], "Trippy": ["Trip Hop"], "Owned Trip": ["Trip Hop"]}
    table.update({f"Seed {n}": ["Trip Hop"] for n in range(1, 5)})
    lookup = lambda _db, name, mbid=None: list(table.get(name, []))  # noqa: E731
    monkeypatch.setattr(for_me, "artist_genres", lookup)
    monkeypatch.setattr("trackseerr.artist_genres.artist_genres", lookup)
    monkeypatch.setattr("trackseerr.taste_profile.artist_genres", lookup)
    monkeypatch.setattr("trackseerr.discovery_feedback.artist_genres", lookup)
    ids = {"Rocker": "1", "Trippy": "2", "Owned Trip": "3"}

    def fake(_db, _disc, name, mbid=None, limit=20, config=None, cache_only=False):
        return [_sim(n, deezer_id=ids[n]) for n in per_seed.get(name, [])]

    _set_similar(monkeypatch, fake)


def test_genre_rows_built_for_top_genres(db: Database, config: Config, user: dict, monkeypatch) -> None:
    monkeypatch.setattr(for_me, "_GENRE_ROW_MIN", 1)
    _genre_setup(db, user, monkeypatch, {"Seed 4": ["Rocker", "Trippy", "Owned Trip"]})
    db.upsert_library_artist({"id": "lib-o", "name": "Owned Trip"})
    rows = for_me.build_rows(db, config, MagicMock(), user)
    genre_rows = [r for r in rows if r["key"].startswith("genre:")]
    assert [r["key"] for r in genre_rows] == ["genre:0"]
    assert genre_rows[0]["title"] == "Because you listen to Trip Hop"
    assert [i["artist"] for i in genre_rows[0]["items"]] == ["Trippy"]
    assert genre_rows[0]["items"][0]["reason"] == "Trip Hop · like Seed 4"
    assert genre_rows[0]["kind"] == "artists"
    assert genre_rows[0]["items"][0]["genres"] == ["Trip Hop"]


def test_genre_rows_survive_owned_heavy_pool(db: Database, config: Config, user: dict, monkeypatch) -> None:
    monkeypatch.setattr(for_me, "_GENRE_ROW_MIN", 1)
    owned = [f"Owned {i}" for i in range(200)]
    _genre_setup(db, user, monkeypatch, {"Seed 4": []})
    table = {n: ["Rock"] for n in owned}
    table.update({"Trippy": ["Trip Hop"], **{f"Seed {n}": ["Trip Hop"] for n in range(1, 5)}})
    lookup = lambda _db, name, mbid=None: list(table.get(name, []))  # noqa: E731
    monkeypatch.setattr(for_me, "artist_genres", lookup)
    monkeypatch.setattr("trackseerr.artist_genres.artist_genres", lookup)
    monkeypatch.setattr("trackseerr.taste_profile.artist_genres", lookup)
    monkeypatch.setattr("trackseerr.discovery_feedback.artist_genres", lookup)
    for i, n in enumerate(owned):
        db.upsert_library_artist({"id": f"lib-{i}", "name": n})
    sims = [
        SimilarArtist(name=n, mbid=None, score=0.9, source="listenbrainz", deezer_id=str(100 + i))
        for i, n in enumerate(owned)
    ] + [SimilarArtist(name="Trippy", mbid=None, score=0.1, source="listenbrainz", deezer_id="2")]
    _set_similar(monkeypatch, lambda _db, _d, name, mbid=None, limit=20, config=None, cache_only=False: sims if name == "Seed 4" else [])
    rows = for_me.build_rows(db, config, MagicMock(), user)
    genre_rows = [r for r in rows if r["key"].startswith("genre:")]
    assert genre_rows and [i["artist"] for i in genre_rows[0]["items"]] == ["Trippy"]


def _genre_world(db, user, monkeypatch, exact: list[str], adjacent: list[str], adjacent_first: bool = False):
    """Seeds are Trip Hop; ``exact`` artists are Trip Hop, ``adjacent`` ones carry a graph-neighbour genre."""
    from trackseerr import artist_genres as ag

    monkeypatch.setattr(ag, "_parents", None)
    monkeypatch.setattr(ag, "_children", {})
    monkeypatch.setattr(ag, "_neighbour_cache", {})
    ag._set_graph({"trip hop": ["zed base"], "zed wave": ["zed base"]})
    _no_lists(monkeypatch)
    now = datetime.now(timezone.utc)
    for plays, seed in ((8, "Seed 1"), (7, "Seed 2"), (6, "Seed 3"), (5, "Seed 4")):
        for i in range(plays):
            db.insert_listen(user["id"], seed, f"T{i}", played_at=now - timedelta(minutes=30 + i))
    table = {n: ["Trip Hop"] for n in exact}
    table.update({n: ["Zed Wave"] for n in adjacent})
    table.update({f"Seed {n}": ["Trip Hop"] for n in range(1, 5)})
    lookup = lambda _db, name, mbid=None, **_k: list(table.get(name, []))  # noqa: E731
    monkeypatch.setattr(for_me, "artist_genres", lookup)
    monkeypatch.setattr("trackseerr.artist_genres.artist_genres", lookup)
    monkeypatch.setattr("trackseerr.taste_profile.artist_genres", lookup)
    monkeypatch.setattr("trackseerr.discovery_feedback.artist_genres", lookup)
    order = (adjacent + exact) if adjacent_first else (exact + adjacent)
    ids = {n: str(100 + i) for i, n in enumerate(order)}

    def fake(_db, _disc, name, mbid=None, limit=20, config=None, cache_only=False):
        return [_sim(n, deezer_id=ids[n]) for n in order] if name == "Seed 4" else []

    _set_similar(monkeypatch, fake)


def _genre_row0(db, config, user):
    rows = for_me.build_rows(db, config, MagicMock(), user)
    return next((r for r in rows if r["key"] == "genre:0"), None)


def test_genre_row_fills_with_adjacent_genres(db: Database, config: Config, user: dict, monkeypatch) -> None:
    _genre_world(db, user, monkeypatch, [f"Ex{i}" for i in range(3)], [f"Ad{i}" for i in range(4)])
    row = _genre_row0(db, config, user)
    assert row is not None
    assert sorted(i["artist"] for i in row["items"]) == sorted([f"Ex{i}" for i in range(3)] + [f"Ad{i}" for i in range(4)])


def test_genre_row_exact_matches_first(db: Database, config: Config, user: dict, monkeypatch) -> None:
    _genre_world(db, user, monkeypatch, [f"Ex{i}" for i in range(4)], [f"Ad{i}" for i in range(4)], adjacent_first=True)
    row = _genre_row0(db, config, user)
    assert row is not None
    names = [i["artist"] for i in row["items"]]
    assert all(n.startswith("Ex") for n in names[:4])
    assert all(n.startswith("Ad") for n in names[4:])


def test_genre_row_adjacent_reason_line(db: Database, config: Config, user: dict, monkeypatch) -> None:
    _genre_world(db, user, monkeypatch, [f"Ex{i}" for i in range(3)], [f"Ad{i}" for i in range(3)])
    row = _genre_row0(db, config, user)
    assert row is not None
    reasons = {i["artist"]: i["reason"] for i in row["items"]}
    assert reasons["Ex0"] == "Trip Hop · like Seed 4"
    assert reasons["Ad0"] == "Zed Wave · near Trip Hop · like Seed 4"


def test_genre_row_skipped_under_six(db: Database, config: Config, user: dict, monkeypatch) -> None:
    _genre_world(db, user, monkeypatch, ["Ex0", "Ex1", "Ex2"], ["Ad0", "Ad1"])
    assert _genre_row0(db, config, user) is None


def test_hidden_genre_gets_no_row(db: Database, config: Config, user: dict, monkeypatch) -> None:
    _genre_setup(db, user, monkeypatch, {"Seed 4": ["Rocker", "Trippy"]})
    db.add_discovery_feedback(user["id"], "hide_genre", "Trip Hop")
    rows = for_me.build_rows(db, config, MagicMock(), user)
    assert not any(r["key"].startswith("genre:") for r in rows)
    assert not any(i["artist"] == "Trippy" for r in rows for i in r["items"])


def test_genre_rows_respect_library_and_seen(db: Database, config: Config, user: dict, monkeypatch) -> None:
    _genre_setup(db, user, monkeypatch, {"Seed 1": ["Trippy"], "Seed 4": ["Trippy", "Owned Trip"]})
    db.upsert_library_artist({"id": "lib-o", "name": "Owned Trip"})
    rows = for_me.build_rows(db, config, MagicMock(), user)
    because_names = [i["artist"] for r in rows if r["key"].startswith("because:") for i in r["items"]]
    assert because_names == ["Trippy"]  # shown once, in the because row
    assert not any(r["key"].startswith("genre:") for r in rows)
    assert not any(i["artist"] == "Owned Trip" for r in rows for i in r["items"])


def test_now_row_makes_no_resolution_calls(db: Database, user: dict, monkeypatch) -> None:
    """The live row runs in the request path: it uses only ids/pictures already on the candidates."""
    now = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
    db.insert_listen(user["id"], "Current Artist", "Track", played_at=now - timedelta(minutes=5))
    rels = [
        SimilarArtist(name="Has Deezer", mbid=None, score=1.0, source="x", picture="p1", deezer_id="11"),
        SimilarArtist(name="Has Mbid", mbid="mbid-2", score=1.0, source="x", picture=None, deezer_id=None),
        SimilarArtist(name="Nothing", mbid=None, score=1.0, source="x", picture=None, deezer_id=None),
    ] + [
        SimilarArtist(name=f"Extra {i}", mbid=None, score=0.5, source="x", picture="p", deezer_id=str(100 + i))
        for i in range(30)
    ]
    _set_similar(monkeypatch, lambda *a, **k: rels)
    calls: list[str] = []
    monkeypatch.setattr(for_me, "artist_picture", lambda *a, **k: calls.append("picture"))
    monkeypatch.setattr(for_me, "resolve_discovery_artist", lambda *a, **k: calls.append("resolve"))
    row = for_me.build_now_row(db, MagicMock(), user, now=now)
    assert calls == []
    assert row is not None
    names = [i["artist"] for i in row["items"]]
    assert "Has Deezer" in names and "Has Mbid" in names and "Nothing" not in names
    assert len(names) == 12


def test_audit_1_now_row_no_network(db: Database, user: dict, monkeypatch) -> None:
    now = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
    db.insert_listen(user["id"], "Current Artist", "Track", played_at=now - timedelta(minutes=5))
    db.add_discovery_feedback(user["id"], "hide_genre", "Metal")
    seen: dict[str, Any] = {"similar": None, "genre_calls": []}

    def fake_similar(*a, **k):
        seen["similar"] = k.get("cache_only")
        return [SimilarArtist(name="Has Deezer", mbid=None, score=1.0, source="x", picture="p", deezer_id="11")]

    def fake_genres(_db, name, mbid=None, library_only=False):
        seen["genre_calls"].append(library_only)
        return ["Rock"]

    _set_similar(monkeypatch, fake_similar)
    monkeypatch.setattr(for_me, "artist_genres", fake_genres)
    monkeypatch.setattr("trackseerr.discovery_feedback.artist_genres", fake_genres)
    row = for_me.build_now_row(db, MagicMock(), user, now=now)
    assert seen["similar"] is True
    assert seen["genre_calls"] and all(seen["genre_calls"])
    assert row is not None and row["items"][0]["genres"] == ["Rock"]


def test_audit_9_genre_row_prefilters_and_shares_memo(db: Database, monkeypatch) -> None:
    lookups: list[str] = []

    def fake_genres(_db, name, mbid=None, library_only=False):
        lookups.append(name)
        return ["Trippy"]

    monkeypatch.setattr(for_me, "artist_genres", fake_genres)
    pool = [{"name": "Seed Artist", "mbid": ""}, {"name": "Seen Artist", "mbid": ""}] + [
        {"name": f"Cand {i}", "mbid": f"m{i}", "deezer_id": str(i)} for i in range(for_me.ROW_LIMIT + 20)
    ]
    memo: dict[str, list[str]] = {}
    row = for_me._build_genre_row(
        db, MagicMock(), 0, "Trippy", pool, {"seed artist"}, {"seen artist"}, None, genre_memo=memo
    )
    assert row is not None and len(row["items"]) == for_me.ROW_LIMIT
    assert "Seed Artist" not in lookups and "Seen Artist" not in lookups
    assert len(lookups) == for_me.ROW_LIMIT  # stopped at the row limit
    before = len(lookups)
    for_me._build_genre_row(db, MagicMock(), 1, "Trippy", pool, {"seed artist"}, {"seen artist"}, None, genre_memo=memo)
    assert len(lookups) == before  # second row reuses the build's memo


# ---- recommendation scorer wiring ----


def test_because_row_drops_off_lane_candidate(db: Database, config: Config, user: dict, monkeypatch) -> None:
    on_lane = [_sim(f"Fit {i:02d}", deezer_id=str(200 + i)) for i in range(60)]
    table = {"Seed One": ["Punk"], "Offbeat": ["Jazz"]}
    table.update({a.name: ["Punk"] for a in on_lane})
    lookup = lambda _db, name, mbid=None, library_only=False: list(table.get(name, []))  # noqa: E731
    monkeypatch.setattr("trackseerr.artist_genres.artist_genres", lookup)
    monkeypatch.setattr(for_me, "artist_genres", lookup)
    sim = MagicMock(return_value=[_sim("Offbeat", deezer_id="9"), *on_lane])
    rows = _because_items(db, config, user, monkeypatch, sim)
    names = [i["artist"] for i in next(r for r in rows if r["key"] == "because:0")["items"]]
    assert "Offbeat" not in names
    assert len(names) == 50


def test_genre_rows_use_scored_pool_order(db: Database, user: dict, monkeypatch) -> None:
    monkeypatch.setattr(for_me, "_GENRE_ROW_MIN", 1)
    from trackseerr.taste_profile import TasteProfile

    pool = [
        {"name": "Second Pick", "mbid": "", "deezer_id": "2", "picture": None, "relation": None, "seed": "S", "seeds": ["S"]},
        {"name": "First Pick", "mbid": "", "deezer_id": "1", "picture": None, "relation": None, "seed": "S", "seeds": ["S"]},
    ]
    scored = MagicMock(return_value=pool)
    monkeypatch.setattr(for_me, "_scored_rels", scored)
    monkeypatch.setattr(for_me, "artist_genres", lambda _db, name, mbid=None, library_only=False: ["Trip Hop"])
    profile = TasteProfile(artists=(("S", 1.0),), genres=(("Trip Hop", 1.0),))
    view = for_me.FeedbackView()
    rows = for_me._build_genre_rows(db, MagicMock(), profile, view, set(), None)
    assert [i["artist"] for i in rows[0]["items"]] == ["Second Pick", "First Pick"]
    kwargs = scored.call_args_list[0].kwargs
    assert kwargs["mode"] == "balanced" and kwargs["limit"] == 150


def test_row_ctx_memo_shared_across_rows(db: Database, config: Config, user: dict, monkeypatch) -> None:
    _genre_setup(db, user, monkeypatch, {})
    calls: list[str] = []

    def counting(_db, _disc, name, mbid=None, limit=20, config=None, cache_only=False):
        calls.append(name)
        return [_sim("Trippy", deezer_id="2")]

    _set_similar(monkeypatch, counting)
    for_me.build_rows(db, config, MagicMock(), user)
    assert calls, "expected similar-artist lookups"
    assert len(calls) == len(set(calls))  # each seed fetched once even though several rows use it


def test_card_picture_from_cached_discography(db: Database, monkeypatch) -> None:
    enricher = MagicMock()
    enricher._store = None
    enricher._lookup.return_value = (
        True,
        [{"id": "rg-s", "album_type": "single"}, {"id": "rg-a", "album_type": "album"}],
    )
    monkeypatch.setattr("trackseerr.mb_metadata_store.get_shared_enricher", lambda _db: enricher)
    monkeypatch.setattr(for_me, "artist_picture", lambda *a, **k: None)
    card = for_me._candidate_card(db, MagicMock(), {"mbid": "M-1"}, "Band")
    assert card["cover_url"] == "https://coverartarchive.org/release-group/rg-a/front-250"
    enricher._lookup.assert_called_once_with("discography:m-1")
    enricher.get_artist_discography.assert_not_called()
    enricher._lookup.return_value = (False, None)
    assert for_me._candidate_card(db, MagicMock(), {"mbid": "M-1"}, "Band")["cover_url"] is None


def _no_discography(monkeypatch) -> None:
    enricher = MagicMock()
    enricher._store = None
    enricher._lookup.return_value = (False, None)
    monkeypatch.setattr("trackseerr.mb_metadata_store.get_shared_enricher", lambda _db: enricher)


def test_card_picture_prefers_cached_cover(db: Database, monkeypatch) -> None:
    enricher = MagicMock()
    enricher._store = None
    enricher._lookup.return_value = (True, [{"id": "rg-a", "album_type": "album"}])
    monkeypatch.setattr("trackseerr.mb_metadata_store.get_shared_enricher", lambda _db: enricher)
    lookup = MagicMock(return_value="https://lb/pic.jpg")
    monkeypatch.setattr(for_me, "artist_picture", lookup)
    card = for_me._candidate_card(db, MagicMock(), {"mbid": "M-1"}, "Band")
    assert card["cover_url"].endswith("rg-a/front-250")
    own = for_me._candidate_card(db, MagicMock(), {"mbid": "M-2", "picture": "https://x/p.jpg"}, "Other")
    assert own["cover_url"] == "https://x/p.jpg"
    lookup.assert_not_called()
    enricher._lookup.return_value = (False, None)  # nothing cached: only now the lookup runs
    assert for_me._candidate_card(db, MagicMock(), {"mbid": "M-3"}, "Third")["cover_url"] == "https://lb/pic.jpg"
    lookup.assert_called_once()


def test_picture_lookups_capped_per_row(db: Database, monkeypatch) -> None:
    _no_discography(monkeypatch)
    lookup = MagicMock(return_value=None)
    monkeypatch.setattr(for_me, "artist_picture", lookup)
    cands = [{"name": f"Band {i}", "mbid": f"mbid-{i}"} for i in range(40)]
    items = for_me._filter_artist_candidates(db, MagicMock(), cands, set(), set())
    assert len(items) == 40
    assert lookup.call_count == for_me.ROW_LIMIT // 2


def test_cached_pictures_not_capped(db: Database, monkeypatch) -> None:
    _no_discography(monkeypatch)
    lookup = MagicMock(return_value=None)
    monkeypatch.setattr(for_me, "artist_picture", lookup)
    monkeypatch.setattr(
        for_me, "cached_artist_picture", lambda _db, mbid: (True, f"https://lb/{mbid}.jpg") if int(mbid.split("-")[1]) < 40 else (False, None)
    )
    cands = [{"name": f"Band {i}", "mbid": f"mbid-{i}"} for i in range(100)]
    items = for_me._filter_artist_candidates(db, MagicMock(), cands, set(), set(), limit=100)
    assert len(items) == 100
    assert all(it["cover_url"] for it in items[:40])
    assert lookup.call_count == for_me.ROW_LIMIT // 2  # only uncached ones count toward the cap


def test_picture_memo_shared_across_rows(db: Database, monkeypatch) -> None:
    _no_discography(monkeypatch)
    lookup = MagicMock(return_value="https://lb/pic.jpg")
    monkeypatch.setattr(for_me, "artist_picture", lookup)
    memo: dict = {}
    cands = [{"name": "Band", "mbid": "mbid-1"}]
    first = for_me._filter_artist_candidates(db, MagicMock(), cands, set(), set(), pictures=memo)
    second = for_me._filter_artist_candidates(db, MagicMock(), cands, set(), set(), pictures=memo)
    assert first[0]["cover_url"] == second[0]["cover_url"] == "https://lb/pic.jpg"
    lookup.assert_called_once()


# ---- Hidden gems row and popularity in the similar row ----


def _gem_rel(i: int, genre: str = "Shoegaze") -> dict:
    return {
        "name": f"Gem {i}", "mbid": "", "deezer_id": str(100 + i), "picture": None, "relation": None,
        "seed": "Seed", "seeds": ["Seed"], "listeners": 500 + i, "genre_fit": 12.0, "top_genre": genre,
        "reason": f"Hidden gem · {genre} · like Seed",
    }


def _gems_profile():
    from trackseerr.taste_profile import TasteProfile

    return TasteProfile(artists=(("Seed", 1.0),), genres=(("Shoegaze", 1.0),))


def _patch_gems(monkeypatch, gems: list) -> MagicMock:
    from trackseerr import hidden_gems

    build = MagicMock(return_value=gems)
    monkeypatch.setattr(hidden_gems, "build_gems", build)
    return build


def test_hidden_gems_row_uses_engine(db: Database, monkeypatch) -> None:
    build = _patch_gems(monkeypatch, [_gem_rel(i) for i in range(1, 9)])
    ctx = for_me._RowCtx([], for_me.FeedbackView(), None)
    row = for_me._build_gems_row(db, MagicMock(), _gems_profile(), set(), None, ctx, "u1")
    assert row is not None and row["key"] == "gems" and row["title"] == "Hidden gems"
    assert [i["artist"] for i in row["items"]] == [f"Gem {i}" for i in range(1, 9)]
    assert row["items"][0]["reason"] == "Hidden gem · Shoegaze · like Seed"
    assert build.call_args.args[2] == "u1"


def test_hidden_gems_row_skipped_when_short(db: Database, monkeypatch) -> None:
    _patch_gems(monkeypatch, [_gem_rel(i) for i in range(1, 5)])
    ctx = for_me._RowCtx([], for_me.FeedbackView(), None)
    assert for_me._build_gems_row(db, MagicMock(), _gems_profile(), set(), None, ctx, "u1") is None


def test_hidden_gems_row_skips_artists_in_earlier_rows_and_records_seen(db: Database, monkeypatch) -> None:
    _patch_gems(monkeypatch, [_gem_rel(i) for i in range(1, 9)])
    ctx = for_me._RowCtx([], for_me.FeedbackView(), None)
    seen: set = set()
    row = for_me._build_gems_row(db, MagicMock(), _gems_profile(), seen, None, ctx, "u1")
    assert row is not None and for_me.clean_library_name("Gem 1") in seen


def test_similar_row_uses_popularity(db: Database, monkeypatch) -> None:
    monkeypatch.setattr(for_me, "_similar_library_seeds", lambda _db: ["Lib One"])
    scored = MagicMock(return_value=[])
    monkeypatch.setattr(for_me, "_scored_rels", scored)
    for_me._build_similar_row(db, MagicMock(), set())
    kwargs = scored.call_args.kwargs
    assert kwargs["popularity"] is True and kwargs["mode"] == "balanced"


def test_gems_failure_does_not_break_discover(db: Database, config: Config, user: dict, monkeypatch) -> None:
    import sqlite3

    monkeypatch.setattr(for_me, "listenbrainz_picks", lambda *_a, **_kw: [])

    def boom(*_a, **_kw):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(for_me, "_build_gems_row", boom)
    rows = for_me.build_rows(db, config, _mock_discovery(), user)
    assert all(r["key"] != "gems" for r in rows)


def test_listeners_like_you_row_honours_hidden(db: Database, config: Config, user: dict, monkeypatch) -> None:
    monkeypatch.setattr(for_me, "lastfm_top_tracks", lambda *_a, **_kw: [])
    monkeypatch.setattr(for_me, "listenbrainz_picks", lambda *_a, **_kw: [])
    monkeypatch.setattr(
        for_me,
        "listenbrainz_recommendations",
        lambda *_a, **_kw: [
            ImportListItem(kind="track", external_key=f"m{i}", artist_name=a, track_title=t, mbid=f"m{i}")
            for i, (a, t) in enumerate(
                [("Hidden Band", "One"), ("Metal Band", "Two"), ("Owned Band", "Three"), ("Good Band", "Four")]
            )
        ],
    )
    monkeypatch.setattr(
        for_me, "artist_genres", lambda _db, name, mbid=None, **_kw: ["metal"] if name == "Metal Band" else ["pop"]
    )
    db.add_discovery_feedback(user["id"], "hide_artist", "Hidden Band")
    db.add_discovery_feedback(user["id"], "hide_genre", "Metal")
    monkeypatch.setattr(
        for_me,
        "get_item_availability",
        lambda _db, artist_name="", track_title="", **_kw: {"in_library": artist_name == "Owned Band"},
    )
    rows = for_me.build_rows(db, config, _mock_discovery(), user)
    row = next(r for r in rows if r["key"] == "recommended")
    assert row["title"] == "Picked by listeners like you"
    assert [i["artist"] for i in row["items"]] == ["Good Band"]


def test_cf_artists_reach_the_scorer(db: Database, user: dict) -> None:
    items = [
        ImportListItem(kind="track", external_key="a", artist_name="Fave", track_title="x"),
        ImportListItem(kind="track", external_key="b", artist_name="Fave", track_title="y"),
        ImportListItem(kind="track", external_key="c", artist_name="Other", track_title="z"),
    ]
    from trackseerr import recommend

    strengths = recommend.cf_artist_strengths([i.artist_name for i in items])
    ctx = for_me._RowCtx([], for_me.load_feedback(db, user["id"]), None, cf_artists=strengths)
    with patch.object(for_me.recommend, "score_candidates", return_value=[]) as sc:
        for_me._scored_rels(db, MagicMock(), [("Seed", 1.0)], ctx, mode="balanced", exclude=set(), limit=5)
    assert sc.call_args.kwargs["cf_artists"] == {"fave": 1.0, "other": 0.5}


def _scored_pick(name: str, similarity: float, fit: float):
    from trackseerr import recommend

    parts = recommend.ScoreParts(similarity, fit, 0.0, 0.0, similarity + fit)
    return recommend.Pick(name, f"m-{name}", None, None, None, ("S",), ("rock",), parts)


def test_scored_rels_feed_orders_close_then_deeper(db: Database, monkeypatch) -> None:
    """Artist rows start with the close-mode order; later positions blend toward deeper mode (genre fit counts for more there)."""
    picks = [_scored_pick(f"Close {i:02d}", 60.0 - i * 0.5, 0.0) for i in range(30)]
    picks += [_scored_pick(f"Deep {i:02d}", 10.0, 45.0) for i in range(30)]
    monkeypatch.setattr(for_me.recommend, "score_candidates", lambda *_a, **_kw: list(picks))
    ctx = for_me._RowCtx([], for_me.FeedbackView(), None)
    plain = [r["name"] for r in for_me._scored_rels(db, MagicMock(), [("S", 1.0)], ctx, mode="balanced", exclude=set(), limit=50)]
    fed = [r["name"] for r in for_me._scored_rels(db, MagicMock(), [("S", 1.0)], ctx, mode="balanced", exclude=set(), limit=50, feed=True)]
    assert sorted(fed) == sorted(plain) and len(fed) == 60
    assert fed[0] == "Close 00"
    assert fed != plain
    assert fed.index("Deep 00") < fed.index("Close 29")  # a deeper pick leaves the close tail behind
    assert all(n.startswith("Close") for n in fed[:10])


# ---- Further out row (two-hop discovery) ----


def _hop_pick(name: str, genre: str = "shoegaze", total: float = 50.0, seed: str = "First", listeners=10_000):
    from trackseerr import recommend

    parts = recommend.ScoreParts(10.0, 10.0, 0.0, 0.0, total)
    return recommend.Pick(name, f"m-{name}", None, str(abs(hash(name)) % 100000), None, (seed,), (genre,), parts, listeners)


def _further_ctx(db: Database, first_names=("First A", "First B")):
    ctx = for_me._RowCtx([("Shoegaze", 1.0)], for_me.FeedbackView(), None)
    ctx.first_hop.extend(_hop_pick(n, total=60.0 - i) for i, n in enumerate(first_names))
    return ctx


def _further_setup(monkeypatch, second: list, seed_genres=("shoegaze",)):
    sc = MagicMock(return_value=second)
    monkeypatch.setattr(for_me.recommend, "score_candidates", sc)
    monkeypatch.setattr(for_me, "memo_artist_genres", lambda *_a, **_kw: list(seed_genres))
    monkeypatch.setattr(for_me, "_cached_mbid", lambda *_a, **_kw: None)
    monkeypatch.setattr(for_me, "_library_clean_names", lambda _db, cleans, config=None: set())
    monkeypatch.setattr(for_me, "listener_counts", lambda _db, mbids, **_kw: {})
    return sc


def test_further_row_built_from_first_hop(db: Database, monkeypatch) -> None:
    second = [_hop_pick(f"Far {i}", seed="First A") for i in range(8)]
    sc = _further_setup(monkeypatch, second)
    ctx = _further_ctx(db)
    row = for_me._build_further_row(db, MagicMock(), _gems_profile(), for_me.FeedbackView(), set(), None, ctx)
    assert row is not None and row["key"] == "further" and row["title"] == "Further out" and row["kind"] == "artists"
    assert len(row["items"]) == 8
    assert row["items"][0]["reason"] == "Via First A · shoegaze"
    kwargs = sc.call_args.kwargs
    assert kwargs["mode"] == "deeper" and kwargs["prepool"] == 200 and kwargs["popularity"] is True
    assert [n for n, _w in sc.call_args.args[2]] == ["First A", "First B"]


def test_further_row_lane_gated_to_profile(db: Database, monkeypatch) -> None:
    second = [_hop_pick(f"Far {i}") for i in range(7)] + [_hop_pick(f"Metal {i}", genre="death metal") for i in range(5)]
    _further_setup(monkeypatch, second)
    row = for_me._build_further_row(db, MagicMock(), _gems_profile(), for_me.FeedbackView(), set(), None, _further_ctx(db))
    assert row is not None
    names = [i["artist"] for i in row["items"]]
    assert len(names) == 7 and all(n.startswith("Far") for n in names)


def test_further_row_excludes_seen_and_library(db: Database, monkeypatch) -> None:
    second = [_hop_pick(f"Far {i}") for i in range(10)]
    sc = _further_setup(monkeypatch, second)
    ctx = _further_ctx(db)
    ctx.rested = frozenset({for_me.clean_library_name("Far 9")})
    seen = {for_me.clean_library_name("Far 0")}
    monkeypatch.setattr(
        for_me, "_library_clean_names", lambda _db, cleans, config=None: {for_me.clean_library_name("Far 1")} & set(cleans)
    )
    row = for_me._build_further_row(db, MagicMock(), _gems_profile(), for_me.FeedbackView(), seen, None, ctx)
    assert row is not None
    names = [i["artist"] for i in row["items"]]
    assert "Far 0" not in names and "Far 1" not in names
    excluded = sc.call_args.kwargs["exclude"]
    assert for_me.clean_library_name("Far 0") in excluded and for_me.clean_library_name("Far 9") in excluded
    assert for_me.clean_library_name("Seed") in excluded  # artists already heard
    assert for_me.clean_library_name("Far 2") in seen  # kept names are recorded as seen


def test_further_row_skipped_when_short(db: Database, monkeypatch) -> None:
    _further_setup(monkeypatch, [_hop_pick(f"Far {i}") for i in range(5)])
    seen: set = set()
    assert for_me._build_further_row(db, MagicMock(), _gems_profile(), for_me.FeedbackView(), seen, None, _further_ctx(db)) is None
    assert seen == set()
    assert for_me._build_further_row(db, MagicMock(), _gems_profile(), for_me.FeedbackView(), seen, None, for_me._RowCtx([], for_me.FeedbackView(), None)) is None


def test_further_row_drops_famous_artists(db: Database, monkeypatch) -> None:
    second = [_hop_pick(f"Far {i}") for i in range(7)] + [_hop_pick(f"Star {i}", listeners=5_000_000) for i in range(4)]
    _further_setup(monkeypatch, second)
    row = for_me._build_further_row(db, MagicMock(), _gems_profile(), for_me.FeedbackView(), set(), None, _further_ctx(db))
    assert row is not None
    names = [i["artist"] for i in row["items"]]
    assert len(names) == 7 and all(n.startswith("Far") for n in names)


def test_further_ceiling_from_user_taste_clamped(db: Database, monkeypatch) -> None:
    from trackseerr.taste_profile import TasteProfile

    profile = TasteProfile(artists=tuple((f"A{i}", 1.0) for i in range(5)), genres=(("Shoegaze", 1.0),))
    monkeypatch.setattr(for_me, "_cached_mbid", lambda _db, name, _x: f"mb-{name}")
    for counts, want in (
        ([10, 20, 30, 40, 50], 5_000),
        ([1_000, 20_000, 30_000, 40_000, 90_000], 30_000),
        ([1_000_000] * 5, 80_000),
    ):
        monkeypatch.setattr(for_me, "listener_counts", lambda _db, mbids, c=counts: {f"mb-A{i}": v for i, v in enumerate(c)})
        assert for_me._further_ceiling(db, profile) == want
    monkeypatch.setattr(for_me, "listener_counts", lambda _db, mbids, **_kw: {})
    assert for_me._further_ceiling(db, profile) == 80_000


def test_further_row_unknown_listeners_dropped(db: Database, monkeypatch) -> None:
    second = [_hop_pick(f"Far {i}") for i in range(6)] + [_hop_pick("Mystery", listeners=None)]
    _further_setup(monkeypatch, second)
    row = for_me._build_further_row(db, MagicMock(), _gems_profile(), for_me.FeedbackView(), set(), None, _further_ctx(db))
    assert row is not None
    assert "Mystery" not in [i["artist"] for i in row["items"]]


def test_further_and_gems_never_overlap(db: Database, monkeypatch) -> None:
    second = [_hop_pick(f"Far {i}") for i in range(14)]
    _further_setup(monkeypatch, second)
    gems = [dict(_gem_rel(i), name=f"Far {i}") for i in range(8)]
    build = _patch_gems(monkeypatch, gems)
    seen: set = set()
    gems_row = for_me._build_gems_row(db, MagicMock(), _gems_profile(), seen, None, _further_ctx(db), "u")  # gems first
    assert gems_row is not None and build.called
    row = for_me._build_further_row(db, MagicMock(), _gems_profile(), for_me.FeedbackView(), seen, None, _further_ctx(db))
    assert row is not None
    gem_names = {i["artist"] for i in gems_row["items"]}
    further_names = {i["artist"] for i in row["items"]}
    assert gem_names and further_names and not (gem_names & further_names)


def test_row_display_order_further_before_gems(db: Database, config: Config, user: dict, monkeypatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(for_me, "listenbrainz_picks", lambda *_a, **_kw: [])
    monkeypatch.setattr(
        for_me, "_build_gems_row",
        lambda *_a, **_kw: (calls.append("gems"), {"key": "gems", "title": "Hidden gems", "kind": "artists", "items": []})[1],
    )
    monkeypatch.setattr(
        for_me, "_build_further_row",
        lambda *_a, **_kw: (calls.append("further"), {"key": "further", "title": "Further out", "kind": "artists", "items": []})[1],
    )
    rows = for_me.build_rows(db, config, _mock_discovery(), user)
    keys = [r["key"] for r in rows]
    assert calls == ["gems", "further"]
    assert keys.index("further") < keys.index("gems")


def test_further_row_failure_does_not_break_discover(db: Database, config: Config, user: dict, monkeypatch) -> None:
    import sqlite3

    monkeypatch.setattr(for_me, "listenbrainz_picks", lambda *_a, **_kw: [])

    def boom(*_a, **_kw):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(for_me, "_build_further_row", boom)
    rows = for_me.build_rows(db, config, _mock_discovery(), user)
    assert all(r["key"] != "further" for r in rows)


def test_hidden_cf_filter_makes_no_network_lookups(db: Database, monkeypatch) -> None:
    from trackseerr.discovery_feedback import FeedbackView

    calls: list[bool] = []

    def fake_genres(_db, name, mbid=None, library_only=False, **_kw):
        calls.append(library_only)
        return ["metal"] if name == "Metal Band" else []

    monkeypatch.setattr(for_me, "artist_genres", fake_genres)
    items = [
        ImportListItem(kind="track", external_key=f"k{i}", artist_name=n, track_title="t")
        for i, n in enumerate(["Metal Band", "Unknown Band"])
    ]
    kept = for_me._drop_hidden_cf(db, FeedbackView(hidden_genres=frozenset({"metal"})), items, {})
    assert [i.artist_name for i in kept] == ["Unknown Band"]
    assert calls and all(calls)


def test_cf_cache_keyed_by_username(db: Database, user: dict, monkeypatch) -> None:
    from trackseerr import listening_playlists

    cfg = {"listenbrainz_username": "alice", "listenbrainz_token": "tok"}
    monkeypatch.setattr(listening_playlists, "_scrobble_config", lambda *_a, **_kw: cfg)
    fetched: list[str] = []

    def fake_fetch(c, _uid, _limit):
        fetched.append(c["listenbrainz_username"])
        return [ImportListItem(kind="track", external_key="x", artist_name="A", track_title="T")], False

    monkeypatch.setattr(listening_playlists, "_fetch_listenbrainz_recommendations", fake_fetch)
    listening_playlists.listenbrainz_recommendations(db, user["id"])
    listening_playlists.listenbrainz_recommendations(db, user["id"])
    assert fetched == ["alice"]
    cfg["listenbrainz_username"] = "Bob"
    listening_playlists.listenbrainz_recommendations(db, user["id"])
    assert fetched == ["alice", "Bob"]


def test_further_drops_wikipedia_famous(db: Database, monkeypatch) -> None:
    from dataclasses import replace

    second = [_hop_pick(f"Far {i}") for i in range(8)]
    second += [replace(_hop_pick("Star"), wiki_langs=40), replace(_hop_pick("Loud"), fame=0.9)]
    _further_setup(monkeypatch, second)
    monkeypatch.setattr(for_me, "_further_fame_ceiling", lambda _db, _profile, *_a: 0.5)
    row = for_me._build_further_row(db, MagicMock(), _gems_profile(), for_me.FeedbackView(), set(), None, _further_ctx(db))
    assert row is not None
    names = [i["artist"] for i in row["items"]]
    assert "Star" not in names and "Loud" not in names and len(names) == 8


def test_further_fame_ceiling_is_users_60th_percentile(db: Database, monkeypatch) -> None:
    from trackseerr.artist_fame import Fame
    from trackseerr.taste_profile import TasteProfile

    profile = TasteProfile(artists=tuple((f"A{i}", 1.0) for i in range(5)), genres=(("Shoegaze", 1.0),))
    monkeypatch.setattr(for_me, "_cached_mbid", lambda _db, name, _x: f"mb-{name}")
    scores = [0.1, 0.2, 0.3, 0.4, 0.9]
    monkeypatch.setattr(for_me, "fame_of", lambda _db, mbids, **_kw: {f"mb-A{i}": Fame(None, None, s) for i, s in enumerate(scores)})
    assert for_me._further_fame_ceiling(db, profile) == 0.3
    monkeypatch.setattr(for_me, "fame_of", lambda _db, mbids, **_kw: {})
    assert for_me._further_fame_ceiling(db, profile) is None


def test_snapshot_from_older_version_is_stale(db: Database, user: dict) -> None:
    t0 = datetime(2026, 12, 10, 0, 0, tzinfo=timezone.utc)
    for_me.save_snapshot(db, user["id"], [], now=t0)
    fresh = for_me.load_snapshot(db, user["id"])
    assert for_me.is_stale(fresh, now=t0 + timedelta(hours=1)) is False
    fresh["meta"]["version"] = for_me.SNAPSHOT_VERSION - 1
    assert for_me.is_stale(fresh, now=t0 + timedelta(hours=1)) is True
    assert for_me.is_stale({"rows": [], "built_at": t0.isoformat(), "meta": {}}, now=t0) is True


def test_finding_2_resolve_album_discovery_accepts_musicbrainz_release_group() -> None:
    discovery = MagicMock()
    mb_card = {
        "id": "musicbrainz:release-group:rg-123",
        "item_type": "album",
        "artist": "Boards of Canada",
        "title": "Geogaddi",
        "cover_url": "https://coverartarchive.org/release-group/rg-123/front-250",
    }
    discovery.search.return_value = [mb_card]
    matched = for_me.resolve_album_discovery(discovery, "Boards of Canada", "Geogaddi")
    assert matched == mb_card
    assert for_me.resolve_album_discovery_id(discovery, "Boards of Canada", "Geogaddi") == "musicbrainz:release-group:rg-123"


def test_finding_8_discover_charts_honors_lb_auth_and_mbid_artist(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    from trackseerr import discover_charts, listenbrainz_auth
    from trackseerr.clients.import_lists.base import ImportListError

    monkeypatch.setattr(listenbrainz_auth, "cooling_down", lambda: True)
    called: list[str] = []
    monkeypatch.setattr(discover_charts, "get_json", lambda url, **_kw: called.append(url))
    assert discover_charts.fetch_sitewide("artists", db=db) == []
    assert called == []

    monkeypatch.setattr(listenbrainz_auth, "cooling_down", lambda: False)
    monkeypatch.setattr(listenbrainz_auth, "service_headers", lambda _db: {"Authorization": "Token abc"})
    seen_headers: list[dict] = []
    noted: list[int | None] = []
    monkeypatch.setattr(listenbrainz_auth, "note_failure", lambda status: noted.append(status))

    def boom(_url, **kwargs):
        seen_headers.append(kwargs.get("headers") or {})
        raise ImportListError("rate limited", status=429)

    monkeypatch.setattr(discover_charts, "get_json", boom)
    assert discover_charts.fetch_sitewide("artists", db=db) == []
    assert seen_headers == [{"Authorization": "Token abc"}]
    assert noted == [429]

    discovery = MagicMock()
    discovery._store = MagicMock(db=db)
    monkeypatch.setattr(discover_charts, "artist_photo", lambda *_a, **_kw: "https://img.test/rh.jpg")
    card = discover_charts._resolve_artist(discovery, {"artist_name": "Radiohead", "artist_mbid": "mbid-rh"})
    assert card is not None
    assert card["id"] == "musicbrainz:artist:mbid-rh"
    assert card["cover_url"] == "https://img.test/rh.jpg"
    discovery.search_artist.assert_not_called()


def test_finding_10_deezer_track_details_returns_none_when_disabled(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    from trackseerr import fallback_sources

    monkeypatch.setattr(fallback_sources, "deezer_enabled", lambda _db: False)
    client = DiscoveryClient(db=db)
    assert client.get_track_details("deezer:track:12345") is None


def test_finding_14_hidden_gems_uses_utc_date(db: Database, config: Config, monkeypatch: pytest.MonkeyPatch) -> None:
    import datetime as dt
    from trackseerr import hidden_gems
    from trackseerr.similar_artists import SimilarArtist
    from trackseerr.taste_profile import TasteProfile

    class _FakeDatetime(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return dt.datetime(2026, 6, 15, 23, 30, tzinfo=tz or dt.timezone.utc)

    monkeypatch.setattr(hidden_gems.datetime, "datetime", _FakeDatetime)
    seen_dates: list[dt.date] = []

    class _FakeFloor:
        def __init__(self, *_a, **_kw) -> None:
            pass

        def is_new(self, _pick, today):
            seen_dates.append(today)
            return False

    monkeypatch.setattr(hidden_gems, "_QualityFloor", _FakeFloor)
    monkeypatch.setattr(hidden_gems, "niche_seeds", lambda *_a: ([("Seed", 1.0)], {"seed": 100}))
    monkeypatch.setattr(hidden_gems, "_own_artists", lambda *_a: [("Seed", 1.0)])
    monkeypatch.setattr(hidden_gems, "listener_counts", lambda *_a: {})
    monkeypatch.setattr(hidden_gems, "_cached_mbid", lambda *_a: None)
    monkeypatch.setattr(hidden_gems, "_gem_scores", lambda *_a: [(1.0, SimilarArtist(name="Gem", mbid="m1", score=1.0, source="lb"))])
    monkeypatch.setattr(hidden_gems, "_reason", lambda _p: "reason")
    monkeypatch.setattr(hidden_gems, "_select", lambda scored, *_a: (scored, 25000))
    monkeypatch.setattr(hidden_gems, "_heard_of", lambda *_a: set())
    monkeypatch.setattr(hidden_gems, "_library_clean_names", lambda *_a, **_kw: set())
    monkeypatch.setattr(hidden_gems, "_wildcard", lambda *_a: None)
    monkeypatch.setattr(hidden_gems, "_assemble", lambda pool, _wc, _lim: pool)
    monkeypatch.setattr(hidden_gems, "_as_rel", lambda g: {"name": g.pick.name})

    profile = TasteProfile(artists=(("Seed", 1.0),), genres=(("indie", 1.0),))
    view = for_me.FeedbackView()
    ctx = for_me._RowCtx(profile_genres=[("indie", 1.0)], view=view, config=config, cache_only=True)
    hidden_gems.build_gems(db, MagicMock(), "user-1", profile, view, ctx, seen_clean=set(), limit=5)
    assert seen_dates == [dt.date(2026, 6, 15)]
