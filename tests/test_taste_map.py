"""Tests for the taste map builder and its endpoint."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import math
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


def _genres(_db, name, mbid=None):
    return list(GENRES.get(name, []))


def _similar(_db, _discovery, name, mbid=None, limit=20, config=None):
    return [SimilarArtist(n, f"mbid-{n.split()[-1].lower()}", s, "test") for n, s in SIMILAR.get(name, [])][:limit]


@pytest.fixture(autouse=True)
def _patched():
    with (
        patch.object(taste_map, "artist_genres", _genres),
        patch.object(taste_profile, "artist_genres", _genres),
        patch.object(taste_map, "similar_artists", _similar),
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
    first = taste_map.build_taste_map(db, MagicMock(), uid, "all")
    again = taste_map.build_taste_map(db, MagicMock(), uid, "all")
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
    result = taste_map.build_taste_map(db, MagicMock(), uid, "all")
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
    arts = _by_key(taste_map.build_taste_map(db, MagicMock(), uid, "all"))
    assert "new rock" not in arts and "new jazz" not in arts
    assert arts["old jazz"]["reason"] == "Like Gamma" and arts["old jazz"]["owned"] is False
    # Familiar artists are never repeated as discoveries.
    assert arts["beta"]["reason"] is None and arts["gamma"]["reason"] is None


def test_links_only_between_map_artists(db: Database) -> None:
    uid = _user(db, "u1")
    _seed(db, uid)
    result = taste_map.build_taste_map(db, MagicMock(), uid, "all")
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
        taste_map.build_taste_map(db, MagicMock(), uid, "all")
        n = len(calls)
        assert n > 0
        taste_map.build_taste_map(db, MagicMock(), uid, "all")
        assert len(calls) == n  # served from the cache
        db.add_discovery_feedback(uid, "hide_artist", "New Rock")
        result = taste_map.build_taste_map(db, MagicMock(), uid, "all")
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
        taste_map.build_taste_map(db, MagicMock(), uid, "all")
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
