"""Discovery feedback store, v136 migration, genre suggestions and /api/account/taste routes."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from trackseerr import for_me
from trackseerr.api.app import create_app
from trackseerr.api.dependencies import get_config, get_db, get_discovery_client, get_plex_client
from trackseerr.auth import create_session_token, get_or_create_secret_key
from trackseerr.config import Config
from trackseerr.discovery_feedback_store import suggested_genres
from trackseerr.storage import SCHEMA_VERSION, Database
from trackseerr.storage_common import clean_library_name


def _headers(db: Database, cfg: Config, user: dict) -> dict[str, str]:
    token = create_session_token(
        user_id=user["id"], username=user["username"], is_admin=user["is_admin"],
        secret_key=get_or_create_secret_key(data_dir=cfg.data_dir),
    )
    db.create_session(token, user["id"], {"auth": "test"})
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    monkeypatch.setattr(for_me, "similar_artists", lambda *_a, **_kw: [])


@pytest.fixture
def db():
    d = Database(":memory:")
    d.upsert_user("u1", "alice", "alice@x", is_admin=False)
    d.upsert_user("u2", "bob", "bob@x", is_admin=False)
    yield d
    d.close()


@pytest.fixture
def env(tmp_path):
    db = Database(":memory:")
    cfg = Config(plex_url="", plex_token="", data_dir=str(tmp_path))
    discovery = MagicMock()
    app = create_app(db=db, config=cfg)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_config] = lambda: cfg
    app.dependency_overrides[get_plex_client] = lambda: None
    app.dependency_overrides[get_discovery_client] = lambda: discovery
    alice = db.upsert_user("u1", "alice", "alice@x", is_admin=False)
    return SimpleNamespace(tc=TestClient(app), db=db, cfg=cfg, alice=_headers(db, cfg, alice))


def _add_artist(db, name, genres):
    with db._lock:
        db.conn.execute(
            "INSERT INTO library_artists (id, name, clean_name, genres) VALUES (?, ?, ?, ?)",
            (f"a-{name}", name, clean_library_name(name), genres),
        )
        db.conn.commit()


def _listen(db, user, artist, n):
    for i in range(n):
        db.insert_listen(user, artist, f"song{i}", played_at=datetime.now(timezone.utc), rating_key=f"{artist}{i}")


def test_migration_creates_table_and_version_136() -> None:
    db = Database(":memory:")
    assert SCHEMA_VERSION >= 136
    db.conn.execute("DROP TABLE user_discovery_feedback")
    cur = db.conn.cursor()
    db._migration_v136(cur)
    db._migration_v136(cur)  # safe to run twice
    assert db.conn.execute("SELECT COUNT(*) FROM user_discovery_feedback").fetchone()[0] == 0


def test_fresh_schema_matches_migration() -> None:
    db = Database(":memory:")
    cols = [r[1] for r in db.conn.execute("PRAGMA table_info(user_discovery_feedback)")]
    assert cols == ["user_id", "kind", "target_key", "display_name", "created_at"]


def test_add_genre_rejects_unknown(db) -> None:
    assert db.add_discovery_feedback("u1", "like_genre", "Paris") is False
    assert db.add_discovery_feedback("u1", "like_genre", "zzz not a genre") is False
    assert db.add_discovery_feedback("u1", "like_genre", "  ") is False
    with pytest.raises(ValueError):
        db.add_discovery_feedback("u1", "bogus", "rock")
    assert db.list_discovery_feedback("u1")["like_genre"] == []


def test_like_and_hide_genre_are_exclusive(db) -> None:
    assert db.add_discovery_feedback("u1", "like_genre", "Nu-Disco")
    fb = db.list_discovery_feedback("u1")
    assert [g["name"] for g in fb["like_genre"]] == ["nu disco"] or fb["like_genre"][0]["key"] == "nu disco"
    assert db.add_discovery_feedback("u1", "hide_genre", "nu disco")
    fb = db.list_discovery_feedback("u1")
    assert fb["like_genre"] == [] and len(fb["hide_genre"]) == 1
    assert db.add_discovery_feedback("u1", "like_genre", "nu_disco")
    fb = db.list_discovery_feedback("u1")
    assert fb["hide_genre"] == [] and len(fb["like_genre"]) == 1


def test_more_and_hide_artist_exclusive(db) -> None:
    assert db.add_discovery_feedback("u1", "more_artist", "  Daft Punk ")
    assert db.add_discovery_feedback("u1", "hide_artist", "daft punk")
    fb = db.list_discovery_feedback("u1")
    assert fb["more_artist"] == [] and fb["hide_artist"][0]["name"] == "daft punk"
    assert db.add_discovery_feedback("u1", "more_artist", "Daft Punk")
    fb = db.list_discovery_feedback("u1")
    assert fb["hide_artist"] == [] and fb["more_artist"][0]["name"] == "Daft Punk"
    assert db.add_discovery_feedback("u1", "more_artist", "!!!") in (True, False)  # no crash on odd names
    assert db.remove_discovery_feedback("u1", "more_artist", fb["more_artist"][0]["key"]) is True
    assert db.remove_discovery_feedback("u1", "more_artist", "nope") is False


def test_replace_genre_prefs_hidden_wins(db) -> None:
    db.replace_genre_prefs("u1", ["rock", "pop", "jazz"], ["pop", "Paris"])
    fb = db.list_discovery_feedback("u1")
    assert {g["name"] for g in fb["like_genre"]} == {"rock", "jazz"}
    assert {g["name"] for g in fb["hide_genre"]} == {"pop"}
    db.replace_genre_prefs("u1", ["rock"], [])
    fb = db.list_discovery_feedback("u1")
    assert [g["name"] for g in fb["like_genre"]] == ["rock"] and fb["hide_genre"] == []


def test_feedback_is_per_user(db) -> None:
    db.add_discovery_feedback("u1", "like_genre", "rock")
    db.add_discovery_feedback("u2", "hide_genre", "rock")
    db.add_discovery_feedback("u2", "hide_artist", "Abba")
    a, b = db.list_discovery_feedback("u1"), db.list_discovery_feedback("u2")
    assert len(a["like_genre"]) == 1 and a["hide_genre"] == [] and a["hide_artist"] == []
    assert b["like_genre"] == [] and len(b["hide_genre"]) == 1 and len(b["hide_artist"]) == 1


def test_user_delete_cascades(db) -> None:
    db.add_discovery_feedback("u1", "like_genre", "rock")
    db.conn.execute("PRAGMA foreign_keys = ON")
    db.conn.execute("DELETE FROM users WHERE id = 'u1'")
    db.conn.commit()
    assert db.conn.execute("SELECT COUNT(*) FROM user_discovery_feedback").fetchone()[0] == 0


def test_suggested_genres_from_listens_and_favorites_no_network(db, monkeypatch) -> None:
    import requests

    def boom(*_a, **_kw):
        raise AssertionError("network used")

    monkeypatch.setattr(requests.sessions.Session, "request", boom)
    _add_artist(db, "Rocker", "rock, pop, jazz")
    _add_artist(db, "Jazzer", "jazz, blues")
    _add_artist(db, "Other", "metal")
    _listen(db, "u1", "Rocker", 5)
    db.replace_favorite_artists("u1", [{"name": "Jazzer", "rating": 1}])
    out = suggested_genres(db, "u1")
    assert out[0] == "rock"  # 3*5 = 15 vs jazz 5+3 = 8
    assert "metal" not in out  # not in the user's artists, library fallback not used
    assert out.index("jazz") < out.index("blues")
    assert suggested_genres(db, "u1", limit=2) == out[:2]


def test_suggested_genres_library_fallback(db) -> None:
    _add_artist(db, "A", "rock, pop")
    _add_artist(db, "B", "rock, Paris, junk")
    out = suggested_genres(db, "u2")
    assert out[0] == "rock" and "pop" in out and "paris" not in [g.lower() for g in out]


def test_api_get_put_post_delete_roundtrip(env) -> None:
    r = env.tc.get("/api/account/taste", headers=env.alice)
    assert r.status_code == 200 and r.json()["liked_genres"] == []
    r = env.tc.put("/api/account/taste/genres", json={"liked": ["rock", "jazz"], "hidden": ["pop"]}, headers=env.alice)
    assert r.status_code == 200
    assert set(r.json()["liked_genres"]) == {"rock", "jazz"} and r.json()["hidden_genres"] == ["pop"]
    r = env.tc.post("/api/account/taste/feedback", json={"kind": "more_artist", "name": "Abba"}, headers=env.alice)
    assert r.json()["more_artists"] == [{"key": "abba", "name": "Abba"}]
    r = env.tc.post("/api/account/taste/feedback", json={"kind": "like_genre", "name": "Paris"}, headers=env.alice)
    assert r.status_code == 400
    r = env.tc.delete("/api/account/taste/feedback/more_artist/abba", headers=env.alice)
    assert r.status_code == 200 and r.json()["more_artists"] == []


def test_api_delete_missing_404(env) -> None:
    r = env.tc.delete("/api/account/taste/feedback/more_artist/nobody", headers=env.alice)
    assert r.status_code == 404
    r = env.tc.delete("/api/account/taste/feedback/bogus/x", headers=env.alice)
    assert r.status_code == 404


def test_api_refuses_non_user_actor_403(env) -> None:
    from trackseerr.api.dependencies import get_current_user_or_api_key

    env.tc.app.dependency_overrides[get_current_user_or_api_key] = lambda: {"id": "feed_token_user"}
    assert env.tc.get("/api/account/taste").status_code == 403
    assert env.tc.put("/api/account/taste/genres", json={"liked": [], "hidden": []}).status_code == 403
    env.tc.app.dependency_overrides[get_current_user_or_api_key] = lambda: {"id": "gateway_service"}
    assert env.tc.post("/api/account/taste/feedback", json={"kind": "like_genre", "name": "rock"}).status_code == 403
    env.tc.app.dependency_overrides[get_current_user_or_api_key] = lambda: {"id": "api_key_user", "via_api_key": True}
    assert env.tc.get("/api/account/taste").status_code == 403


def test_api_write_schedules_rebuild(env, monkeypatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(for_me, "get_or_build", lambda db, cfg, disc, user, force=False: calls.append(user["id"]))
    env.tc.put("/api/account/taste/genres", json={"liked": ["rock"], "hidden": []}, headers=env.alice)
    env.tc.post("/api/account/taste/feedback", json={"kind": "hide_artist", "name": "Abba"}, headers=env.alice)
    env.tc.delete("/api/account/taste/feedback/hide_artist/abba", headers=env.alice)
    assert calls == ["u1", "u1", "u1"]


def test_rebuilds_coalesce(db, monkeypatch) -> None:
    from trackseerr.api.routes import account

    calls: list[int] = []

    def _build(*_a, **_kw):
        calls.append(1)
        if len(calls) == 1:  # taps arriving while the first build runs
            account._rebuild_for_me(db, MagicMock(), MagicMock(), {"id": "u1"})
            account._rebuild_for_me(db, MagicMock(), MagicMock(), {"id": "u1"})

    monkeypatch.setattr(for_me, "get_or_build", _build)
    account._rebuild_for_me(db, MagicMock(), MagicMock(), {"id": "u1"})
    assert len(calls) == 2  # the running build plus exactly one more
    assert account._REBUILD_RUNNING == set() and account._REBUILD_AGAIN == set()


def test_feedback_filters_snapshot_immediately(db, monkeypatch) -> None:
    from trackseerr.api.routes import account

    rows = [{"key": "r", "title": "R", "kind": "artists", "items": [
        {"id": "deezer:artist:1", "title": "Abba", "artist": "Abba", "type": "artist"},
        {"id": "deezer:artist:2", "title": "Keep", "artist": "Keep", "type": "artist"},
    ]}]
    for_me.save_snapshot(db, "u1", rows, meta={"spotlight_history": ["x"]})
    db.add_discovery_feedback("u1", "hide_artist", "Abba")
    monkeypatch.setattr(for_me, "get_or_build", lambda *a, **k: None)
    account._rebuild_for_me(db, MagicMock(), MagicMock(), {"id": "u1"})
    snap = for_me.load_snapshot(db, "u1")
    assert [i["title"] for i in snap["rows"][0]["items"]] == ["Keep"]
    assert snap["meta"] == {"spotlight_history": ["x"], "version": for_me.SNAPSHOT_VERSION}


def test_audit_24_rebuild_survives_http_and_import_errors(db, monkeypatch) -> None:
    import httpx

    from trackseerr.api.routes import account
    from trackseerr.clients.import_lists.base import ImportListError

    calls: list[int] = []

    def _build(*_a, **_kw):
        calls.append(1)
        if len(calls) == 1:
            account._rebuild_for_me(db, MagicMock(), MagicMock(), {"id": "u1"})  # queues one more pass
            raise httpx.ConnectError("down")
        if len(calls) == 2:
            raise ImportListError("down")

    monkeypatch.setattr(for_me, "get_or_build", _build)
    account._rebuild_for_me(db, MagicMock(), MagicMock(), {"id": "u1"})
    assert len(calls) == 2  # the queued pass still ran after the HTTP error
    assert account._REBUILD_RUNNING == set() and account._REBUILD_AGAIN == set()


def test_audit_24_background_build_clears_flag_on_http_error(db, monkeypatch) -> None:
    import httpx

    def boom(*_a, **_k):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(for_me, "get_or_build", boom)
    started = for_me._start_background_build(db, MagicMock(), MagicMock(), {"id": "u1"}, force=True)
    assert started is True
    import time

    for _ in range(100):
        if not for_me._BUILDING:
            break
        time.sleep(0.02)
    assert for_me._BUILDING == set()


def test_gem_event_route_records(env) -> None:
    r = env.tc.post("/api/account/discovery/gem-events", json={"artist": "Cool Band", "event": "opened"}, headers=env.alice)
    assert r.status_code == 200 and r.json() == {"ok": True}
    for _ in range(2):  # shown is deduplicated for 24 hours
        env.tc.post("/api/account/discovery/gem-events", json={"artist": "Cool Band", "event": "shown"}, headers=env.alice)
    assert env.db.gem_event_counts("u1")[clean_library_name("Cool Band")] == {"opened": 1, "shown": 1}


def test_gem_event_route_rejects_unknown_event(env) -> None:
    r = env.tc.post("/api/account/discovery/gem-events", json={"artist": "Cool Band", "event": "bogus"}, headers=env.alice)
    assert r.status_code == 422
    assert env.db.gem_event_counts("u1") == {}


def test_gem_event_requires_user(env) -> None:
    from trackseerr.api.dependencies import get_current_user_or_api_key

    env.tc.app.dependency_overrides[get_current_user_or_api_key] = lambda: {"id": "gateway_service"}
    r = env.tc.post("/api/account/discovery/gem-events", json={"artist": "Cool Band", "event": "opened"})
    assert r.status_code == 403


def test_discover_events_route_records(env) -> None:
    r = env.tc.post("/api/account/discovery/events", json={"row": "because:0", "artist": "Cool Band", "event": "opened"}, headers=env.alice)
    assert r.status_code == 200 and r.json() == {"ok": True}
    for _ in range(2):  # shown is deduplicated for 24 hours
        env.tc.post("/api/account/discovery/events", json={"row": "because:0", "artist": "Cool Band", "event": "shown"}, headers=env.alice)
    rows = env.db.conn.execute("SELECT row_key, artist_key, event FROM user_discover_events ORDER BY rowid").fetchall()
    key = clean_library_name("Cool Band")
    assert [tuple(r) for r in rows] == [("because:0", key, "opened"), ("because:0", key, "shown")]
    assert env.db.gem_event_counts("u1") == {}  # other rows never touch the gem log
    bad = env.tc.post("/api/account/discovery/events", json={"row": "x", "artist": "A", "event": "played"}, headers=env.alice)
    assert bad.status_code == 422


def test_gems_row_event_mirrors_to_gem_events(env) -> None:
    for event in ("shown", "opened"):
        env.tc.post("/api/account/discovery/events", json={"row": "gems", "artist": "Cool Band", "event": event}, headers=env.alice)
    key = clean_library_name("Cool Band")
    assert env.db.gem_event_counts("u1")[key] == {"shown": 1, "opened": 1}
    assert env.db.conn.execute("SELECT COUNT(*) FROM user_discover_events WHERE row_key = 'gems'").fetchone()[0] == 2


# -- one "likes" system: More like this = favourite = media-server rating ------------------------------------------


def _more(env, name="Never Dull"):
    return env.tc.post("/api/account/taste/feedback", json={"kind": "more_artist", "name": name}, headers=env.alice)


def test_more_like_adds_favourite(env) -> None:
    env.db.replace_favorite_artists("u1", [{"name": "Other", "rating": 5}])
    r = _more(env)
    assert r.status_code == 200 and r.json()["effect"]["favourite_added"] is True
    assert [(a["name"], a["rating"]) for a in env.db.list_favorite_artists("u1")] == [("Other", 5), ("Never Dull", 4)]


def test_more_like_keeps_higher_rating(env) -> None:
    env.db.replace_favorite_artists("u1", [{"name": "Never Dull", "rating": 5}])
    r = _more(env, "never dull")
    assert r.json()["effect"]["favourite_added"] is False
    assert [a["rating"] for a in env.db.list_favorite_artists("u1")] == [5]


def test_more_like_sends_rating_when_shared(env, monkeypatch) -> None:
    from trackseerr import favorite_ratings

    env.db.upsert_library_artist({"id": "nd", "name": "Never Dull"})
    env.db.set_share_favorite_ratings("u1", True)
    sent = MagicMock(return_value={"servers": {}, "names": {}})
    monkeypatch.setattr(favorite_ratings, "send_favorite_rating", sent)
    monkeypatch.setattr(favorite_ratings, "rating_servers", lambda _c: [{"name": "Plex"}])
    r = _more(env)
    assert r.json()["effect"]["rating_sent_to"] == ["Plex"]
    sent.assert_called_once()
    assert sent.call_args.args[2:] == ("u1", "Never Dull")


def test_more_like_no_rating_when_not_shared(env, monkeypatch) -> None:
    from trackseerr import favorite_ratings

    env.db.upsert_library_artist({"id": "nd", "name": "Never Dull"})
    sent = MagicMock()
    monkeypatch.setattr(favorite_ratings, "send_favorite_rating", sent)
    monkeypatch.setattr(favorite_ratings, "rating_servers", lambda _c: [{"name": "Plex"}])
    r = _more(env)
    assert r.json()["effect"]["rating_sent_to"] == []
    sent.assert_not_called()


def test_removing_favourite_clears_more_like(env) -> None:
    _more(env)
    _more(env, "Abba")
    r = env.tc.put("/api/account/favorite-artists", json={"artists": [{"name": "Abba", "rating": 4}]}, headers=env.alice)
    assert r.status_code == 200
    fb = env.db.list_discovery_feedback("u1")
    assert [m["name"] for m in fb["more_artist"]] == ["Abba"]


def test_not_for_me_removes_favourite(env) -> None:
    _more(env)
    r = env.tc.post("/api/account/taste/feedback", json={"kind": "hide_artist", "name": "Never Dull"}, headers=env.alice)
    assert r.status_code == 200
    assert env.db.list_favorite_artists("u1") == []
    assert env.db.list_discovery_feedback("u1")["more_artist"] == []


def test_feedback_effect_counts(env, monkeypatch) -> None:
    from trackseerr.api.routes import account

    sims = [SimpleNamespace(name=f"S{i}") for i in range(14)]
    monkeypatch.setattr(account, "similar_artists", lambda *_a, **kw: sims if kw.get("cache_only") else [])
    up = _more(env).json()["effect"]
    assert up["lifted"] == 14 and up["hidden"] == 0
    down = env.tc.post("/api/account/taste/feedback", json={"kind": "hide_artist", "name": "Abba"}, headers=env.alice).json()
    assert down["effect"]["hidden"] == 14 and down["effect"]["lifted"] == 0 and down["effect"]["favourite_added"] is False
    genre = env.tc.post("/api/account/taste/feedback", json={"kind": "like_genre", "name": "rock"}, headers=env.alice).json()
    assert genre["effect"]["lifted"] == 0 and genre["effect"]["hidden"] == 0


def test_effect_reports_full_favourites(env) -> None:
    env.db.replace_favorite_artists("u1", [{"name": f"Band {i}", "rating": 5} for i in range(50)])
    effect = _more(env).json()["effect"]
    assert effect["favourite_added"] is False and effect["favourites_full"] is True
    again = _more(env, "Band 3").json()["effect"]  # already a favourite: not "full"
    assert again["favourite_added"] is False and again["favourites_full"] is False


def test_effect_survives_rating_lookup_db_error(env, monkeypatch) -> None:
    import sqlite3

    from trackseerr import favorite_ratings

    def boom(*_a, **_kw):
        raise sqlite3.OperationalError("locked")

    monkeypatch.setattr(favorite_ratings, "servers_that_will_rate", boom)
    r = _more(env)
    assert r.status_code == 200 and r.json()["effect"]["rating_sent_to"] == []
