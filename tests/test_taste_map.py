"""Tests for the taste map builder and its endpoint."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import math
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from trackseerr import taste_map, taste_profile
from trackseerr.api.app import create_app
from trackseerr.api.dependencies import get_config, get_db, get_discovery_client, get_media_client
from trackseerr.auth import create_session_token, get_or_create_secret_key
from trackseerr.config import Config
from trackseerr.similar_artists import SimilarArtist
from trackseerr.storage import Database

NOW = datetime.now(timezone.utc)
GENRES = {
    "Alpha": ["Rock"],
    "Beta": ["Rock", "Pop"],
    "Gamma": ["Jazz"],
    "Delta": ["Jazz"],
    "New Rock": ["Rock"],
    "New Jazz": ["Jazz"],
    "New Metal": ["Metal"],
    "Old Jazz": ["Jazz"],
}
SIMILAR = {
    "Alpha": [("New Rock", 0.9), ("Gamma", 0.5), ("New Metal", 0.8), ("Beta", 0.7)],
    "Gamma": [("New Jazz", 0.6), ("Old Jazz", 0.4)],
}


def _genres(_db, name, mbid=None, **_kw):
    return list(GENRES.get(name, []))


def _similar(_db, _discovery, name, mbid=None, limit=20, config=None):
    return [SimilarArtist(n, f"mbid-{n.split()[-1].lower()}", s, "test") for n, s in SIMILAR.get(name, [])][:limit]


@pytest.fixture(autouse=True)
def _patched():
    with (
        patch.object(taste_map, "artist_genres", _genres),
        patch.object(taste_profile, "artist_genres", _genres),
        patch.object(taste_map, "similar_artists", _similar),
        patch("trackseerr.artist_genres.artist_genres", _genres),
    ):
        yield


@pytest.fixture
def db(tmp_path: Path):
    database = Database(str(tmp_path / "map.db"))
    try:
        yield database
    finally:
        database.close()


def _user(db: Database, uid: str) -> str:
    return db.upsert_user(uid, uid, f"{uid}@x.test", is_admin=False)["id"]


def _listen(db: Database, uid: str, artist: str, count: int, days_ago: float) -> None:
    for i in range(count):
        db.insert_listen(uid, artist, f"T{i}", played_at=NOW - timedelta(days=days_ago, minutes=i))


def _seed(db: Database, uid: str) -> None:
    _listen(db, uid, "Alpha", 8, 3)
    _listen(db, uid, "Beta", 4, 5)
    _listen(db, uid, "Gamma", 6, 100)
    _listen(db, uid, "Delta", 2, 120)


def _library(db: Database, aid: str, name: str) -> None:
    from trackseerr.storage_common import clean_library_name

    db.conn.execute(
        "INSERT INTO library_artists (id, name, clean_name) VALUES (?, ?, ?)", (aid, name, clean_library_name(name))
    )
    db.conn.commit()


def _by_key(result: dict) -> dict[str, dict]:
    return {a["key"]: a for a in result["artists"]}


def test_genres_on_spiral_and_hidden_excluded(db: Database) -> None:
    uid = _user(db, "u1")
    _seed(db, uid)
    db.add_discovery_feedback(uid, "hide_genre", "Jazz")
    result = taste_map.build_taste_map(db, MagicMock(), uid, "all")
    names = [g["name"] for g in result["genres"]]
    assert "Jazz" not in names and "Rock" in names
    rock = next(g for g in result["genres"] if g["name"] == "Rock")
    # Rock is the all-time top genre: spiral index 0 sits at the origin.
    assert (rock["x"], rock["y"]) == (0.0, 0.0)
    assert rock["radius"] == pytest.approx(130.0)
    assert 40.0 <= min(g["radius"] for g in result["genres"])
    assert not any(a["genre"] == "Jazz" for a in result["artists"])
    assert taste_map._spiral_point(3) == (
        pytest.approx(110 * math.sqrt(3) * math.cos(3 * math.radians(137.508)), abs=0.01),
        pytest.approx(110 * math.sqrt(3) * math.sin(3 * math.radians(137.508)), abs=0.01),
    )


def test_positions_stable_between_calls_and_windows(db: Database) -> None:
    uid = _user(db, "u1")
    _seed(db, uid)
    assert taste_map.build_taste_map(db, MagicMock(), uid, "all") == taste_map.build_taste_map(
        db, MagicMock(), uid, "all"
    )
    first = taste_map.build_taste_map(db, MagicMock(), uid, "365d")
    again = taste_map.build_taste_map(db, MagicMock(), uid, "365d")
    recent = taste_map.build_taste_map(db, MagicMock(), uid, "30d")
    assert first == again
    all_genres = {g["name"]: (g["x"], g["y"]) for g in first["genres"]}
    for g in recent["genres"]:
        assert all_genres[g["name"]] == (g["x"], g["y"])
    all_pos = {k: (a["x"], a["y"]) for k, a in _by_key(first).items()}
    for key, art in _by_key(recent).items():
        assert all_pos[key] == (art["x"], art["y"])
    assert "Rock" in {g["name"] for g in recent["genres"]}


def test_familiar_in_core_discover_at_edges(db: Database) -> None:
    uid = _user(db, "u1")
    _seed(db, uid)
    result = taste_map.build_taste_map(db, MagicMock(), uid, "365d")
    islands = {g["name"]: g for g in result["genres"]}
    for art in result["artists"]:
        island = islands[art["genre"]]
        dist = math.hypot(art["x"] - island["x"], art["y"] - island["y"])
        if art["reason"] is None:
            assert dist <= 0.75 * island["radius"] + 0.05
        else:
            assert 0.7 * island["radius"] - 0.05 <= dist <= island["radius"] + 0.05
    arts = _by_key(result)
    assert arts["alpha"]["reason"] is None and arts["alpha"]["weight"] == pytest.approx(1.0)
    assert arts["new rock"]["reason"] == "Like Alpha"
    assert arts["new rock"]["discovery_id"] == "musicbrainz:artist:mbid-rock"
    assert "new metal" not in arts  # Metal is not an island


def test_owned_flag_and_library_id(db: Database) -> None:
    uid = _user(db, "u1")
    _seed(db, uid)
    _library(db, "lib-alpha", "Alpha")
    arts = _by_key(taste_map.build_taste_map(db, MagicMock(), uid, "all"))
    assert arts["alpha"]["owned"] is True and arts["alpha"]["library_artist_id"] == "lib-alpha"
    assert arts["beta"]["owned"] is False and arts["beta"]["library_artist_id"] is None


def test_discover_excludes_library_and_hidden(db: Database) -> None:
    uid = _user(db, "u1")
    _seed(db, uid)
    _library(db, "lib-newrock", "New Rock")
    db.add_discovery_feedback(uid, "hide_artist", "New Jazz")
    arts = _by_key(taste_map.build_taste_map(db, MagicMock(), uid, "365d"))
    assert "new rock" not in arts and "new jazz" not in arts
    assert arts["old jazz"]["reason"] == "Like Gamma" and arts["old jazz"]["owned"] is False
    # Familiar artists are never repeated as discoveries.
    assert arts["beta"]["reason"] is None and arts["gamma"]["reason"] is None


def test_links_only_between_map_artists(db: Database) -> None:
    uid = _user(db, "u1")
    _seed(db, uid)
    result = taste_map.build_taste_map(db, MagicMock(), uid, "365d")
    keys = set(_by_key(result))
    assert result["links"], "expected links from Alpha's similar list"
    for link in result["links"]:
        assert link["a"] in keys and link["b"] in keys
    pairs = {(link["a"], link["b"]): link["score"] for link in result["links"]}
    assert pairs[("alpha", "new rock")] == pytest.approx(0.9)
    assert pairs[("alpha", "beta")] == pytest.approx(0.7)
    assert not any("new metal" in p for p in pairs)
    scores = [link["score"] for link in result["links"]]
    assert scores == sorted(scores, reverse=True)


def test_cache_busted_by_feedback(db: Database) -> None:
    uid = _user(db, "u1")
    _seed(db, uid)
    calls = []

    def counting(*args, **kwargs):
        calls.append(1)
        return _similar(*args, **kwargs)

    with patch.object(taste_map, "similar_artists", counting):
        taste_map.build_taste_map(db, MagicMock(), uid, "365d")
        n = len(calls)
        assert n > 0
        taste_map.build_taste_map(db, MagicMock(), uid, "365d")
        assert len(calls) == n  # served from the cache
        db.add_discovery_feedback(uid, "hide_artist", "New Rock")
        result = taste_map.build_taste_map(db, MagicMock(), uid, "365d")
        assert len(calls) > n
    assert "new rock" not in _by_key(result)


def test_map_is_per_user(db: Database) -> None:
    u1, u2 = _user(db, "u1"), _user(db, "u2")
    _listen(db, u1, "Alpha", 5, 2)
    _listen(db, u2, "Gamma", 5, 2)
    m1 = taste_map.build_taste_map(db, MagicMock(), u1, "all")
    m2 = taste_map.build_taste_map(db, MagicMock(), u2, "all")
    assert [g["name"] for g in m1["genres"]] == ["Rock"]
    assert [g["name"] for g in m2["genres"]] == ["Jazz"]
    assert "gamma" not in _by_key(m1) and "alpha" not in _by_key(m2)


def _auth(user: dict, db: Database, config: Config) -> dict[str, str]:
    token = create_session_token(
        user_id=user["id"],
        username=user["username"],
        is_admin=user["is_admin"],
        secret_key=get_or_create_secret_key(data_dir=config.data_dir),
    )
    db.create_session(token, user["id"], {"auth": "test"})
    return {"Authorization": f"Bearer {token}"}


def test_route_requires_user_and_validates_window(db: Database, tmp_path: Path) -> None:
    config = Config(plex_url="http://127.0.0.1:32400", plex_token="t", data_dir=str(tmp_path))
    app = create_app(db=db, config=config)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_config] = lambda: config
    app.dependency_overrides[get_discovery_client] = lambda: MagicMock()
    app.dependency_overrides[get_media_client] = lambda: None
    client = TestClient(app)
    user = db.upsert_user("u1", "u1", "u1@x.test", is_admin=False)
    _seed(db, user["id"])
    assert client.get("/api/discovery/map").status_code == 401
    headers = _auth(user, db, config)
    assert client.get("/api/discovery/map?window=bogus", headers=headers).status_code == 422
    ok = client.get("/api/discovery/map?window=30d", headers=headers)
    assert ok.status_code == 200
    body = ok.json()
    assert body["window"] == "30d" and {"genres", "artists", "links", "built_at"} <= set(body)
    assert client.get("/api/discovery/map", headers=headers).json()["window"] == "365d"


class _FakeThread:
    started: list = []

    def __init__(self, target, **_kw):
        self.target = target

    def start(self):
        type(self).started.append(self.target)


def test_cold_map_returns_building_then_ready(db: Database) -> None:
    uid = _user(db, "u1")
    _seed(db, uid)
    _FakeThread.started = []
    with patch.object(taste_map.threading, "Thread", _FakeThread):
        first = taste_map.get_taste_map(db, MagicMock(), uid, "all")
        assert first["status"] == "building" and first["artists"] == [] and first["genres"] == []
        assert len(_FakeThread.started) == 1
        _FakeThread.started[0]()  # the background build finishes
        ready = taste_map.get_taste_map(db, MagicMock(), uid, "all")
    assert ready["status"] == "ready" and ready["genres"]


def test_map_single_flight(db: Database) -> None:
    uid = _user(db, "u1")
    _seed(db, uid)
    _FakeThread.started = []
    with patch.object(taste_map.threading, "Thread", _FakeThread):
        taste_map.get_taste_map(db, MagicMock(), uid, "all")
        taste_map.get_taste_map(db, MagicMock(), uid, "all")
        taste_map.get_taste_map(db, MagicMock(), uid, "30d")
        assert len(_FakeThread.started) == 2  # one per (user, window)
        for target in _FakeThread.started:
            target()
    assert taste_map._BUILDING == set()


def test_degraded_map_cached_for_fifteen_minutes(db: Database) -> None:
    uid = _user(db, "u1")
    _seed(db, uid)
    with patch.object(taste_map, "similar_artists", lambda *a, **k: []), patch.object(
        taste_map.MbMetadataStore, "put"
    ) as put:
        taste_map.build_taste_map(db, MagicMock(), uid, "365d")
    assert put.call_args.args[3] == taste_map.DEGRADED_TTL_SECONDS


def test_map_refuses_bare_api_key(db: Database, tmp_path: Path) -> None:
    from trackseerr.api.dependencies import get_current_user_or_api_key

    config = Config(plex_url="http://127.0.0.1:32400", plex_token="t", data_dir=str(tmp_path))
    app = create_app(db=db, config=config)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_config] = lambda: config
    app.dependency_overrides[get_discovery_client] = lambda: MagicMock()
    app.dependency_overrides[get_current_user_or_api_key] = lambda: {"id": "admin1", "via_api_key": True}
    client = TestClient(app)
    assert client.get("/api/discovery/map").status_code == 403


def test_audit_11_discover_deezer_fallback_and_familiar_discovery_id(db: Database) -> None:
    uid = _user(db, "u1")
    _seed(db, uid)
    db.upsert_library_artist({"id": "lib-alpha", "name": "Alpha", "mbid": "mb-alpha"})
    db.upsert_library_artist({"id": "lib-beta", "name": "Beta", "foreign_artist_id": "deezer:artist:77"})

    def sim(_db, _d, name, mbid=None, limit=20, config=None):
        if name == "Alpha":
            return [SimilarArtist("New Rock", None, 0.9, "t", deezer_id="42")]
        return []

    with patch.object(taste_map, "similar_artists", sim):
        arts = _by_key(taste_map.build_taste_map(db, MagicMock(), uid, "365d"))
    assert arts["new rock"]["discovery_id"] == "deezer:artist:42"
    assert arts["alpha"]["discovery_id"] == "musicbrainz:artist:mb-alpha"
    assert arts["beta"]["discovery_id"] == "deezer:artist:77"


def test_audit_13_build_error_types_clear_flight(db: Database) -> None:
    import httpx

    from trackseerr.clients.import_lists.base import ImportListError

    uid = _user(db, "u1")
    for exc in (httpx.ConnectError("x"), ImportListError("x"), OSError("x")):
        with patch.object(taste_map, "_build_and_store", side_effect=exc):
            taste_map.get_taste_map(db, MagicMock(), uid, "all")
            for _ in range(100):
                if not taste_map._BUILDING:
                    break
                time.sleep(0.02)
        assert taste_map._BUILDING == set()


def test_audit_17_stamp_tracks_feedback_and_favorites(db: Database) -> None:
    uid = _user(db, "u1")
    base = taste_map._feedback_stamp(db, uid)
    assert len(base) == 12
    db.add_discovery_feedback(uid, "like_genre", "Rock")
    liked = taste_map._feedback_stamp(db, uid)
    assert liked != base
    db.replace_favorite_artists(uid, [{"name": "Alpha", "rating": 5}])
    fav = taste_map._feedback_stamp(db, uid)
    assert fav != liked
    db.replace_favorite_artists(uid, [{"name": "Alpha", "rating": 3}])
    assert taste_map._feedback_stamp(db, uid) != fav


def test_audit_19_config_reaches_similar_and_library_lookup(db: Database) -> None:
    uid = _user(db, "u1")
    _seed(db, uid)
    cfg = object()
    seen: list[object] = []

    def sim(_db, _d, name, mbid=None, limit=20, config=None):
        seen.append(config)
        return []

    with patch.object(taste_map, "similar_artists", sim), patch(
        "trackseerr.for_me._library_clean_names", return_value=set()
    ) as lookup:
        taste_map.build_taste_map(db, MagicMock(), uid, "365d", cfg)
    assert seen and all(c is cfg for c in seen)
    assert all(call.kwargs.get("config") is cfg for call in lookup.call_args_list)


def test_audit_9_genres_shared_across_one_build(db: Database) -> None:
    uid = _user(db, "u1")
    _seed(db, uid)
    calls: list[str] = []

    def genres(_db, name, mbid=None):
        calls.append(name)
        return list(GENRES.get(name, []))

    with patch.object(taste_map, "artist_genres", genres):
        taste_map._compute(db, MagicMock(), uid, "all")
    assert len(calls) == len(set(calls))


def test_start_build_false_when_cached_or_running(db: Database) -> None:
    uid = _user(db, "u1")
    _seed(db, uid)
    _FakeThread.started = []
    with patch.object(taste_map.threading, "Thread", _FakeThread):
        assert taste_map.start_taste_map_build(db, MagicMock(), uid, "all") is True
        assert taste_map.start_taste_map_build(db, MagicMock(), uid, "all") is False  # single flight
        _FakeThread.started[0]()
        assert taste_map.start_taste_map_build(db, MagicMock(), uid, "all") is False  # cached


def test_warm_builds_once_and_skips_when_cached_or_building(db: Database) -> None:
    uid = _user(db, "u1")
    _seed(db, uid)
    assert taste_map.warm_taste_map(db, MagicMock(), uid, "all") is True
    assert taste_map.warm_taste_map(db, MagicMock(), uid, "all") is False  # cached
    uid2 = _user(db, "u2")
    _seed(db, uid2)
    taste_map._BUILDING.add((uid2, "all"))
    try:
        assert taste_map.warm_taste_map(db, MagicMock(), uid2, "all") is False
    finally:
        taste_map._BUILDING.discard((uid2, "all"))
    assert taste_map._BUILDING == set()


def test_feedback_rebuild_warms_map_for_new_stamp(db: Database, monkeypatch) -> None:
    from trackseerr import for_me
    from trackseerr.api.routes import account

    uid = _user(db, "u1")
    _seed(db, uid)
    monkeypatch.setattr(for_me, "get_or_build", lambda *a, **k: None)
    computed: list[int] = []
    monkeypatch.setattr(taste_map, "_compute", lambda *a, **k: computed.append(1) or taste_map._empty_map("365d"))
    db.add_discovery_feedback(uid, "hide_artist", "New Rock")
    account._rebuild_for_me(db, MagicMock(), MagicMock(), {"id": uid})
    assert computed == [1]
    hit, cached = taste_map.MbMetadataStore(db).get(taste_map._cache_key(db, uid, "365d"))
    assert hit and isinstance(cached, dict)


def test_more_like_artist_marked_liked(db: Database) -> None:
    uid = _user(db, "u1")
    _seed(db, uid)
    db.add_discovery_feedback(uid, "more_artist", "New Rock")
    by = _by_key(taste_map.build_taste_map(db, MagicMock(), uid, "365d"))
    assert by["new rock"]["liked"] is True
    assert by["alpha"]["liked"] is False


def test_favourite_artist_marked_liked(db: Database) -> None:
    uid = _user(db, "u1")
    _seed(db, uid)
    db.replace_favorite_artists(uid, [{"name": "Alpha", "rating": 4}])
    by = _by_key(taste_map.build_taste_map(db, MagicMock(), uid, "all"))
    assert by["alpha"]["liked"] is True
    assert by["beta"]["liked"] is False


def test_liked_genre_island_marked(db: Database) -> None:
    uid = _user(db, "u1")
    _seed(db, uid)
    db.add_discovery_feedback(uid, "like_genre", "Rock")
    genres = {g["name"]: g for g in taste_map.build_taste_map(db, MagicMock(), uid, "all")["genres"]}
    assert genres["Rock"]["liked"] is True
    assert genres["Jazz"]["liked"] is False


def test_feedback_read_error_marks_nothing(db: Database) -> None:
    import sqlite3

    uid = _user(db, "u1")
    _seed(db, uid)
    db.add_discovery_feedback(uid, "like_genre", "Rock")
    view = taste_map.load_feedback(db, uid)
    with patch.object(db, "list_discovery_feedback", side_effect=sqlite3.Error("boom")):
        assert taste_map._liked_keys(db, uid, view) == (set(), set())


def test_map_cache_key_v6(db: Database) -> None:
    uid = _user(db, "u1")
    all_key_before = taste_map._cache_key(db, uid, "all")
    time_key_before = taste_map._cache_key(db, uid, "time")
    assert all_key_before.startswith("taste_map:v6:")
    assert time_key_before.startswith("taste_map:v6:")
    _listen(db, uid, "Alpha", 1, 1)
    assert taste_map._cache_key(db, uid, "all") != all_key_before
    assert taste_map._cache_key(db, uid, "time") != time_key_before


def _pick(name: str, total: float, seeds: tuple[str, ...]):
    from trackseerr.recommend import Pick, ScoreParts

    return Pick(name, f"mbid-{name.split()[-1].lower()}", None, None, None, seeds, (), ScoreParts(0.0, 0.0, 0.0, 0.0, total))


def test_map_discover_points_follow_scorer_order(db: Database) -> None:
    uid = _user(db, "u1")
    _seed(db, uid)
    picks = [_pick("New Jazz", 90.0, ("Alpha", "Gamma")), _pick("New Rock", 45.0, ("Alpha",)), _pick("New Metal", 30.0, ("Alpha",))]
    with patch.object(taste_map, "score_candidates", return_value=picks) as scorer:
        result = taste_map.build_taste_map(db, MagicMock(), uid, "365d")
    by = _by_key(result)
    assert by["new jazz"]["weight"] == pytest.approx(taste_map.DISCOVER_FACTOR)
    assert by["new rock"]["weight"] == pytest.approx(0.5 * taste_map.DISCOVER_FACTOR)
    assert by["new jazz"]["reason"] == "Like Alpha and Gamma"
    assert by["new rock"]["reason"] == "Like Alpha"
    assert by["new jazz"]["discovery_id"] == "musicbrainz:artist:mbid-jazz"
    assert "new metal" not in by  # Metal has no island on this map
    kwargs = scorer.call_args.kwargs
    assert kwargs["mode"] == "balanced" and kwargs["limit"] == taste_map.MAX_DISCOVER * 3 and kwargs["prepool"] == 300
    assert {"alpha", "beta", "gamma", "delta"} <= set(kwargs["exclude"])
    assert set(kwargs["similar_memo"]) == {"alpha", "beta", "gamma", "delta"}


def test_map_real_scorer_keeps_owned_and_familiar_out(db: Database) -> None:
    uid = _user(db, "u1")
    _seed(db, uid)
    _library(db, "L1", "New Rock")
    by = _by_key(taste_map.build_taste_map(db, MagicMock(), uid, "365d"))
    assert "new rock" not in by or by["new rock"]["owned"] is False
    assert "new jazz" in by and by["new jazz"]["reason"].startswith("Like ")
    assert by["alpha"]["reason"] is None


def test_all_window_uses_whole_history(db: Database) -> None:
    uid = _user(db, "u1")
    for i in range(10):
        db.insert_listen(uid, "Gamma", f"Old-{i}", played_at=datetime(2019, 6, 1, 12, 0, tzinfo=timezone.utc) - timedelta(minutes=i))
    _listen(db, uid, "Alpha", 2, 3)

    all_map = taste_map.build_taste_map(db, MagicMock(), uid, "all")
    recent_map = taste_map.build_taste_map(db, MagicMock(), uid, "365d")

    assert "Jazz" in {g["name"] for g in all_map["genres"]}
    assert "gamma" in _by_key(all_map)
    assert _by_key(all_map)["gamma"]["weight"] > _by_key(all_map)["alpha"]["weight"]
    assert "Jazz" not in {g["name"] for g in recent_map["genres"]}
    assert "gamma" not in _by_key(recent_map)


def test_all_window_without_listens_keeps_fallback(db: Database) -> None:
    uid = _user(db, "u1")
    db.replace_favorite_artists(uid, [{"name": "Alpha", "rating": 5}])

    result = taste_map.build_taste_map(db, MagicMock(), uid, "all")
    assert "Rock" in {g["name"] for g in result["genres"]}
    assert "alpha" in _by_key(result)


def test_time_window_route_accepts_time(db: Database, tmp_path: Path) -> None:
    config = Config(plex_url="http://127.0.0.1:32400", plex_token="t", data_dir=str(tmp_path))
    app = create_app(db=db, config=config)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_config] = lambda: config
    app.dependency_overrides[get_discovery_client] = lambda: MagicMock()
    app.dependency_overrides[get_media_client] = lambda: None
    client = TestClient(app)
    user = db.upsert_user("u1", "u1", "u1@x.test", is_admin=False)
    _seed(db, user["id"])
    headers = _auth(user, db, config)

    resp = client.get("/api/discovery/map?window=time", headers=headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["window"] == "time"
    assert {"genres", "artists", "links", "built_at", "status", "profile_source"} <= set(body)


def test_time_map_has_no_links_or_discover(db: Database) -> None:
    uid = _user(db, "u1")
    _seed(db, uid)
    result = taste_map.build_taste_map(db, MagicMock(), uid, "time")
    assert result["window"] == "time"
    assert result["profile_source"] == "personal"
    assert result["links"] == []
    assert result["artists"]
    assert all(a["reason"] is None for a in result["artists"])


def test_lifetime_island_size_follows_total_plays(db: Database) -> None:
    uid = _user(db, "u1")
    _listen(db, uid, "Alpha", 200, 10)
    _listen(db, uid, "Beta", 100, 20)
    _listen(db, uid, "Gamma", 30, 30)

    result = taste_map.build_taste_map(db, MagicMock(), uid, "all")
    by_genre = {g["name"]: g for g in result["genres"]}
    assert by_genre["Rock"]["weight"] == pytest.approx(300.0)
    assert by_genre["Jazz"]["weight"] == pytest.approx(30.0)
    assert by_genre["Rock"]["radius"] > by_genre["Jazz"]["radius"]
    assert result["links"] == []
    assert result["profile_source"] == "personal"
    assert result["window"] == "all"
    assert all(a["reason"] is None for a in result["artists"])


def test_lifetime_counts_every_play_equally(db: Database) -> None:
    uid = _user(db, "u1")
    db.insert_listen(uid, "Alpha", "Old", played_at=datetime(2019, 6, 1, 12, 0, tzinfo=timezone.utc))
    db.insert_listen(uid, "Alpha", "New", played_at=datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc))

    result = taste_map.build_taste_map(db, MagicMock(), uid, "all")
    rock = next(g for g in result["genres"] if g["name"] == "Rock")
    assert rock["weight"] == pytest.approx(2.0)


def test_lifetime_artist_brightness_is_sqrt(db: Database) -> None:
    uid = _user(db, "u1")
    _listen(db, uid, "Alpha", 400, 5)
    _listen(db, uid, "Beta", 100, 10)

    arts = _by_key(taste_map.build_taste_map(db, MagicMock(), uid, "all"))
    assert arts["alpha"]["weight"] == pytest.approx(1.0)
    assert arts["beta"]["weight"] == pytest.approx(0.5)


def test_lifetime_beyond_lookup_rank_is_library_only(db: Database) -> None:
    uid = _user(db, "u1")
    _listen(db, uid, "Alpha", 10, 1)
    _listen(db, uid, "Gamma", 5, 2)
    seen: list[tuple[str, bool]] = []

    def spy_genres(_db, name, mbid=None, library_only=False):
        seen.append((name, library_only))
        return list(GENRES.get(name, []))

    with patch.object(taste_map, "LIFETIME_LOOKUPS", 1), patch.object(taste_map, "artist_genres", spy_genres):
        taste_map.build_taste_map(db, MagicMock(), uid, "all")

    assert seen == [("Alpha", False), ("Gamma", True)]


def test_lifetime_hidden_genre_and_artist_skipped(db: Database) -> None:
    uid = _user(db, "u1")
    _listen(db, uid, "Alpha", 10, 1)
    _listen(db, uid, "Beta", 8, 2)
    _listen(db, uid, "Gamma", 6, 3)
    db.add_discovery_feedback(uid, "hide_artist", "Alpha")
    db.add_discovery_feedback(uid, "hide_genre", "Jazz")

    result = taste_map.build_taste_map(db, MagicMock(), uid, "all")
    assert [g["name"] for g in result["genres"]] == ["Rock"]
    assert list(_by_key(result)) == ["beta"]


def test_finding_9_lifetime_sums_folded_artist_variants(db: Database) -> None:
    uid = _user(db, "u1")
    _listen(db, uid, "Beyoncé", 40, 5)
    _listen(db, uid, "Beyonce", 35, 10)
    with (
        patch.object(taste_map, "artist_genres", lambda _db, _name, _mbid=None, **_kw: ["Pop"]),
        patch("trackseerr.artist_genres.artist_genres", lambda _db, _name, _mbid=None, **_kw: ["Pop"]),
    ):
        result = taste_map.build_taste_map(db, MagicMock(), uid, "all")
    pop = next(g for g in result["genres"] if g["name"] == "Pop")
    assert pop["weight"] == pytest.approx(75.0)


def test_finding_14_listens_summary_uses_julianday(db: Database) -> None:
    uid = _user(db, "u1")
    with db._lock:
        db.conn.executemany(
            "INSERT INTO user_listens (user_id, artist, title, played_at, source) VALUES (?, ?, ?, ?, ?)",
            [
                (uid, "Alpha", "Earlier", "2024-01-01T07:00:00+00:00", "plex"),
                (uid, "Alpha", "Later", "2024-01-01 10:00:00+00:00", "plex"),
            ],
        )
        db.conn.commit()
    count, first, newest = taste_map._listens_summary(db, uid)
    assert count == 2
    assert first == "2024-01-01T07:00:00+00:00"
    assert newest == "2024-01-01 10:00:00+00:00"
