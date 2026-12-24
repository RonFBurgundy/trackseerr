"""Favourite artists: schema, store, /api/account routes, and For Me / mix seeding."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import requests
from fastapi.testclient import TestClient

from trackseerr import for_me
from trackseerr.api.app import create_app
from trackseerr.api.dependencies import get_config, get_db, get_discovery_client, get_plex_client
from trackseerr.auth import create_session_token, get_or_create_secret_key
from trackseerr.config import Config
from trackseerr.similar_artists import SimilarArtist
from trackseerr.storage import SCHEMA_VERSION, Database
from trackseerr.tailored_mixes import InsufficientHistoryError, compile_user_mix
from tests.test_tailored_mixes import FakeDiscovery, fake_similar, fake_top, make_mix


def _headers(db: Database, cfg: Config, user: dict) -> dict[str, str]:
    token = create_session_token(
        user_id=user["id"], username=user["username"], is_admin=user["is_admin"],
        secret_key=get_or_create_secret_key(data_dir=cfg.data_dir),
    )
    db.create_session(token, user["id"], {"auth": "test"})
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture(autouse=True)
def _patch_mix_sources(monkeypatch):
    from trackseerr import tailored_mixes

    monkeypatch.setattr("trackseerr.recommend.similar_artists", fake_similar)
    monkeypatch.setattr(tailored_mixes, "artist_top_tracks", fake_top)
    # PUT /favorite-artists rebuilds For Me in the background; keep that off the real providers.
    monkeypatch.setattr(for_me, "similar_artists", lambda *_a, **_kw: [])


@pytest.fixture
def env(tmp_path):
    db = Database(":memory:")
    cfg = Config(plex_url="", plex_token="", data_dir=str(tmp_path))
    discovery = MagicMock()
    discovery.search_artists.return_value = []
    discovery.search_artist.return_value = None
    app = create_app(db=db, config=cfg)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_config] = lambda: cfg
    app.dependency_overrides[get_plex_client] = lambda: None
    app.dependency_overrides[get_discovery_client] = lambda: discovery
    alice = db.upsert_user("u1", "alice", "alice@x", is_admin=False)
    bob = db.upsert_user("u2", "bob", "bob@x", is_admin=False)
    return SimpleNamespace(
        tc=TestClient(app), db=db, discovery=discovery,
        alice=_headers(db, cfg, alice), bob=_headers(db, cfg, bob),
    )


def _put(env, headers, names, **extra):
    return env.tc.put(
        "/api/account/favorite-artists", json={"artists": [{"name": n, **extra} for n in names]}, headers=headers
    )


def test_fresh_schema_has_table_and_column() -> None:
    db = Database(":memory:")
    assert SCHEMA_VERSION >= 132
    tables = {r[0] for r in db.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "user_favorite_artists" in tables
    assert "onboarding_done_at" in {r[1] for r in db.conn.execute("PRAGMA table_info(users)")}


def test_migration_v132_adds_table_and_column_idempotently() -> None:
    db = Database(":memory:")
    db.conn.execute("DROP TABLE user_favorite_artists")
    db.conn.execute("ALTER TABLE users DROP COLUMN onboarding_done_at")
    cur = db.conn.cursor()
    db._migration_v132(cur)
    db._migration_v132(cur)
    assert "onboarding_done_at" in {r[1] for r in db.conn.execute("PRAGMA table_info(users)")}
    db.conn.execute("SELECT * FROM user_favorite_artists").fetchall()


def test_fk_cascade_on_user_delete(env) -> None:
    _put(env, env.alice, ["Radiohead"])
    env.db.conn.execute("DELETE FROM users WHERE id = 'u1'")
    env.db.conn.commit()
    assert env.db.conn.execute("SELECT COUNT(*) FROM user_favorite_artists").fetchone()[0] == 0


def test_put_replaces_dedupes_and_marks_done(env) -> None:
    assert env.tc.get("/api/account/favorite-artists", headers=env.alice).json() == {
        "artists": [], "onboarding_done": False, "share_ratings": False, "rating_servers": [],
    }
    r = _put(env, env.alice, ["Beyoncé", "beyonce", "Portishead"])
    assert r.status_code == 200, r.text
    body = env.tc.get("/api/account/favorite-artists", headers=env.alice).json()
    assert [a["name"] for a in body["artists"]] == ["Beyoncé", "Portishead"]
    assert body["artists"][0]["rating"] == 5
    assert body["onboarding_done"] is True
    _put(env, env.alice, ["Massive Attack"])
    assert [a["name"] for a in env.db.list_favorite_artists("u1")] == ["Massive Attack"]


def test_put_caps_at_50_and_validates(env) -> None:
    assert _put(env, env.alice, [f"Artist {i}" for i in range(51)]).status_code == 422
    assert _put(env, env.alice, []).status_code == 422
    assert _put(env, env.alice, ["x"], rating=6).status_code == 422
    assert _put(env, env.alice, ["x" * 201]).status_code == 422
    stored = env.db.replace_favorite_artists("u1", [{"name": f"Artist {i}"} for i in range(80)])
    assert len(stored) == 50


def test_users_are_isolated(env) -> None:
    _put(env, env.alice, ["Radiohead"])
    assert env.tc.get("/api/account/favorite-artists", headers=env.bob).json() == {
        "artists": [], "onboarding_done": False, "share_ratings": False, "rating_servers": [],
    }
    _put(env, env.bob, ["Portishead"])
    assert [a["name"] for a in env.db.list_favorite_artists("u1")] == ["Radiohead"]


def test_skip_marks_done_without_touching_picks(env) -> None:
    _put(env, env.alice, ["Radiohead"])
    assert env.tc.post("/api/account/onboarding/skip", headers=env.bob).json()["onboarding_done"] is True
    assert env.db.onboarding_done_at("u2") is not None
    assert [a["name"] for a in env.db.list_favorite_artists("u1")] == ["Radiohead"]
    assert env.db.list_favorite_artists("u2") == []


def test_put_triggers_for_me_rebuild(env, monkeypatch) -> None:
    calls = []
    monkeypatch.setattr(for_me, "get_or_build", lambda *a, **kw: calls.append(kw))
    _put(env, env.alice, ["Radiohead"])
    assert calls == [{"force": True}]


def test_suggestions_query_uses_search(env) -> None:
    env.discovery.search_artists.return_value = [
        {"id": "deezer:artist:7", "name": "Radiohead", "image_url": "http://i/7.jpg", "nb_fan": 1},
    ]
    r = env.tc.get("/api/account/favorite-artists/suggestions", params={"q": "radio"}, headers=env.alice)
    assert r.json() == [{"name": "Radiohead", "deezer_id": "deezer:artist:7", "image_url": "http://i/7.jpg"}]
    env.discovery.search_artists.assert_called_with("radio", 12)


ACCOUNT_SIMILAR = "trackseerr.api.routes.account.similar_artists"
ACCOUNT_RESOLVE = "trackseerr.api.routes.account.resolve_discovery_artist"


def _sa(name, deezer_id=None, picture=None):
    return SimilarArtist(name=name, mbid=None, score=1.0, source="deezer", picture=picture, deezer_id=deezer_id)


def test_suggestions_related_interleaved_and_filtered(env) -> None:
    _put(env, env.alice, ["A", "B"], deezer_id="")
    related = {
        "A": [_sa("A1", "10"), _sa("A2", "11"), _sa("B", "12")],
        "B": [_sa("B1", "20"), _sa("A1", "10"), _sa("B2", "21")],
    }
    with patch(ACCOUNT_SIMILAR, side_effect=lambda db, disc, name, limit=20, **_kw: related[name]):
        r = env.tc.get("/api/account/favorite-artists/suggestions", headers=env.alice)
    assert [a["name"] for a in r.json()] == ["A1", "B1", "A2", "B2"]


def test_suggestions_from_similar_artists(env) -> None:
    with patch(ACCOUNT_SIMILAR, return_value=[_sa("Rel", "9", "p")]) as sim:
        r = env.tc.get("/api/account/favorite-artists/suggestions", params={"seed": ["Zed"]}, headers=env.alice)
    assert r.json() == [{"name": "Rel", "deezer_id": "9", "image_url": "p"}]
    assert sim.call_args.args[2] == "Zed"


def test_suggestion_itunes_resolution_blank_deezer_id(env) -> None:
    with patch(ACCOUNT_SIMILAR, return_value=[_sa("Itunes Act"), _sa("Deezer Act"), _sa("Nowhere")]), patch(
        ACCOUNT_RESOLVE,
        side_effect=lambda disc, name: {
            "Itunes Act": {"id": "itunes:artist:5", "picture": None},
            "Deezer Act": {"id": "deezer:artist:8", "picture": "dp"},
        }.get(name),
    ):
        r = env.tc.get("/api/account/favorite-artists/suggestions", params={"seed": ["Zed"]}, headers=env.alice)
    assert r.json() == [
        {"name": "Itunes Act", "deezer_id": "", "image_url": ""},
        {"name": "Deezer Act", "deezer_id": "8", "image_url": "dp"},
        {"name": "Nowhere", "deezer_id": "", "image_url": ""},
    ]


def test_suggestions_trending_when_no_picks(env) -> None:
    env.discovery.get_chart_artists.return_value = [
        {"id": "1", "name": "Chart A", "picture": "p1"},
        {"id": "2", "name": "Chart B", "picture": "p2"},
    ]
    r = env.tc.get("/api/account/favorite-artists/suggestions", headers=env.alice)
    assert r.json() == [
        {"name": "Chart A", "deezer_id": "1", "image_url": "p1"},
        {"name": "Chart B", "deezer_id": "2", "image_url": "p2"},
    ]
    env.discovery.get_chart_artists.assert_called_once_with(10)


def test_suggestions_with_picks_skip_trending(env) -> None:
    _put(env, env.alice, ["A"], deezer_id="")
    with patch(ACCOUNT_SIMILAR, return_value=[_sa("A1", "10", "p")]):
        r = env.tc.get("/api/account/favorite-artists/suggestions", headers=env.alice)
    assert [a["name"] for a in r.json()] == ["A1"]
    env.discovery.get_chart_artists.assert_not_called()


def test_suggestions_trending_failure_is_empty(env) -> None:
    env.discovery.get_chart_artists.side_effect = requests.ConnectionError("down")
    r = env.tc.get("/api/account/favorite-artists/suggestions", headers=env.alice)
    assert r.status_code == 200 and r.json() == []


def test_suggestions_deezer_failure_is_empty_not_500(env) -> None:
    env.discovery.search_artists.side_effect = requests.ConnectionError("down")
    r = env.tc.get("/api/account/favorite-artists/suggestions", params={"q": "x"}, headers=env.alice)
    assert r.status_code == 200 and r.json() == []
    env.discovery.search_artists.return_value = None
    assert env.tc.get("/api/account/favorite-artists/suggestions", params={"q": "x"}, headers=env.alice).json() == []


def test_for_me_seeds_picks_without_listens(env, monkeypatch) -> None:
    monkeypatch.setattr(for_me, "lastfm_top_tracks", lambda *_a, **_kw: [])
    env.db.replace_favorite_artists("u1", [{"name": "A"}, {"name": "B"}])
    assert for_me._because_seeds(env.db, Config(plex_url="", plex_token=""), "u1") == ["A", "B"]


def test_for_me_seeds_listens_first_then_picks_capped(env, monkeypatch) -> None:
    monkeypatch.setattr(for_me, "lastfm_top_tracks", lambda *_a, **_kw: [])
    env.db.insert_listen("u1", "Listened", "t1")
    env.db.replace_favorite_artists("u1", [{"name": "listened"}, {"name": "P1"}, {"name": "P2"}, {"name": "P3"}])
    seeds = for_me._because_seeds(env.db, Config(plex_url="", plex_token=""), "u1")
    assert seeds == ["Listened", "P1", "P2"]
    assert len(seeds) == for_me._BECAUSE_LIMIT


def test_mix_builds_from_picks_without_listens() -> None:
    db = Database(":memory:")
    user = db.upsert_user("u1", "alice", "a@x", is_admin=False)
    db.replace_favorite_artists("u1", [{"name": "Seed0"}, {"name": "Seed1"}])
    mix = make_mix(db, user["id"], track_count=6)
    assert len(compile_user_mix(db, FakeDiscovery(), mix)) > 0


def test_mix_raises_with_neither() -> None:
    db = Database(":memory:")
    user = db.upsert_user("u1", "alice", "a@x", is_admin=False)
    with pytest.raises(InsufficientHistoryError):
        compile_user_mix(db, FakeDiscovery(), make_mix(db, user["id"]))
