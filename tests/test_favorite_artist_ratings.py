"""Handing favourite-artist picks to media servers as ratings: migration, role flag, sending rules and the routes."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from trackseerr import favorite_ratings
from trackseerr.api.app import create_app
from trackseerr.api.dependencies import get_config, get_db, get_discovery_client, get_plex_client
from trackseerr.auth import create_session_token, get_or_create_secret_key
from trackseerr.config import Config
from trackseerr.media_servers import registry
from trackseerr.media_servers import settings as ms_settings
from trackseerr.media_servers.base import MediaServerError
from trackseerr.media_servers.jellyfin import JellyfinMediaServer
from trackseerr.media_servers.subsonic import SubsonicMediaServer
from trackseerr.secret_box import seal
from trackseerr.storage import SCHEMA_VERSION, Database


@pytest.fixture
def cfg(tmp_path: Path) -> Config:
    return Config(plex_url="", plex_token="", data_dir=str(tmp_path))


@pytest.fixture
def db() -> Database:
    database = Database(":memory:")
    database.upsert_user("u1", "alice", "a@x", is_admin=False)
    database.upsert_user("u2", "bob", "b@x", is_admin=False)
    database.upsert_library_artist({"id": "art-1", "name": "Artist One"})
    database.replace_favorite_artists("u1", [{"name": "Artist One", "rating": 4}])
    database.set_share_favorite_ratings("u1", True)
    return database


def _server(db: Database, kind: str, server_id: str) -> registry.ServerRecord:
    db.insert_media_server_row(
        {"id": server_id, "kind": kind, "name": server_id, "url": "http://x", "api_key": "k", "use_ratings": True}
    )
    db.save_server_item_id(f"{kind}:{server_id}", "artist", "art-1", "srv-artist-1")
    return registry.ServerRecord(
        id=server_id, kind=kind, name=server_id, source="settings", url="http://x",
        roles=frozenset({registry.ROLE_RATINGS}),
    )


def _run(db: Database, cfg: Config, rec: registry.ServerRecord, adapter: Any) -> dict[str, Any]:
    adapter.server_key = f"{rec.kind}:{rec.id}"
    with patch.object(registry, "media_servers", return_value=[(rec, adapter)]):
        return favorite_ratings.send_favorite_ratings(db, cfg, "u1")


def _status(db: Database, server_id: str) -> dict[str, str]:
    return {r["artist_name"]: r["status"] for r in db.list_favorite_rating_status("u1") if r["server_id"] == server_id}


# -- schema / role flag -----------------------------------------------------------------------------------------

def test_fresh_schema_and_migration_v133(tmp_path: Path) -> None:
    assert SCHEMA_VERSION >= 133
    db = Database(str(tmp_path / "m.db"))
    cols = {r[1] for r in db.conn.execute("PRAGMA table_info(media_servers)")}
    assert "use_ratings" in cols
    assert "share_favorite_ratings" in {r[1] for r in db.conn.execute("PRAGMA table_info(users)")}
    assert db.conn.execute("SELECT COUNT(*) FROM favorite_artist_ratings_sent").fetchone()[0] == 0
    # Re-running the migration on a database that already has everything is harmless.
    cur = db.conn.cursor()
    db._migration_v133(cur)
    db.conn.close()


def test_migration_v133_upgrades_a_v132_database(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "up.db"))
    db.conn.execute("DROP TABLE favorite_artist_ratings_sent")
    db.conn.execute("ALTER TABLE media_servers DROP COLUMN use_ratings")
    db.conn.execute("ALTER TABLE users DROP COLUMN share_favorite_ratings")
    db.conn.commit()
    db._migration_v133(db.conn.cursor())
    assert "use_ratings" in {r[1] for r in db.conn.execute("PRAGMA table_info(media_servers)")}
    row = db.insert_media_server_row({"kind": "subsonic", "name": "n", "url": "http://x", "username": "u", "password": "p"})
    assert row["use_ratings"] is False


def test_role_flag_defaults_off_and_round_trips(tmp_path: Path) -> None:
    registry._reset_for_tests()
    ms_settings.clear_listeners()
    db = Database(":memory:")
    cfg = Config(plex_url="", plex_token="", data_dir=str(tmp_path))
    app = create_app(db=db, config=cfg)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_config] = lambda: cfg
    app.dependency_overrides[get_plex_client] = lambda: None
    admin = db.upsert_user("a1", "admin", "a@x", is_admin=True)
    token = create_session_token(
        user_id=admin["id"], username="admin", is_admin=True, secret_key=get_or_create_secret_key(data_dir=cfg.data_dir)
    )
    db.create_session(token, admin["id"], {"auth": "test"})
    headers = {"Authorization": f"Bearer {token}"}
    tc = TestClient(app)
    body = {"kind": "subsonic", "name": "Navidrome", "url": "http://navidrome:4533", "username": "b", "password": "pw"}
    created = tc.post("/api/settings/media-servers", json=body, headers=headers).json()
    assert created["use_ratings"] is False
    updated = tc.post(
        "/api/settings/media-servers", json={**body, "id": created["id"], "use_ratings": True}, headers=headers
    ).json()
    assert updated["use_ratings"] is True
    assert registry.ROLE_RATINGS in {r for rec in registry.records(cfg) if rec.id == created["id"] for r in rec.roles}
    registry._reset_for_tests()
    ms_settings.clear_listeners()


# -- sending ------------------------------------------------------------------------------------------------------

def test_not_opted_in_sends_nothing(db: Database, cfg: Config) -> None:
    db.set_share_favorite_ratings("u1", False)
    rec = _server(db, "plex", "plex1")
    adapter = MagicMock()
    assert _run(db, cfg, rec, adapter) == {"servers": {}}
    adapter.get_user_server.assert_not_called()
    assert db.list_favorite_rating_status("u1") == []


def test_ratings_role_off_sends_nothing(db: Database, cfg: Config) -> None:
    _server(db, "plex", "plex1")
    with patch.object(registry, "records", return_value=()):
        assert favorite_ratings.send_favorite_ratings(db, cfg, "u1") == {"servers": {}}
    assert db.list_favorite_rating_status("u1") == []


def test_plex_rates_on_the_users_own_handle(db: Database, cfg: Config) -> None:
    rec = _server(db, "plex", "plex1")
    db.link_server_user("u1", "plex1", "42", "alice_plex", "manual")
    db.save_server_item_id("plex:plex1", "artist", "art-1", "5521")
    adapter, handle, item = MagicMock(), MagicMock(), MagicMock()
    adapter.get_user_server.return_value = handle
    handle.fetchItem.return_value = item
    with patch.object(registry, "client_for", return_value=adapter):
        _run(db, cfg, rec, adapter)
    adapter.get_user_server.assert_called_once_with("alice_plex")
    handle.fetchItem.assert_called_once_with(5521)
    item.rate.assert_called_once_with(8.0)
    assert _status(db, "plex1") == {"Artist One": "sent"}


def test_plex_artist_not_in_library_is_not_on_server(db: Database, cfg: Config) -> None:
    db.replace_favorite_artists("u1", [{"name": "Nobody Known", "rating": 3}])
    rec = _server(db, "plex", "plex1")
    adapter = MagicMock()
    _run(db, cfg, rec, adapter)
    assert _status(db, "plex1") == {"Nobody Known": "not_on_server"}
    adapter.get_user_server.assert_not_called()


def test_plex_without_linked_user_is_no_account(db: Database, cfg: Config) -> None:
    rec = _server(db, "plex", "plex1")
    adapter = MagicMock()
    with patch.object(registry, "client_for", return_value=adapter):
        _run(db, cfg, rec, adapter)
    assert _status(db, "plex1") == {"Artist One": "no_account"}
    adapter.get_user_server.assert_not_called()


def _subsonic_adapter() -> tuple[MagicMock, MagicMock]:
    adapter, user_adapter = MagicMock(), MagicMock()
    adapter.with_login.return_value = user_adapter
    return adapter, user_adapter


def test_navidrome_uses_the_personal_login(db: Database, cfg: Config) -> None:
    rec = _server(db, "subsonic", "nd1")
    db.set_server_account("u1", "nd1", "alice", seal("pw-alice", data_dir=cfg.state_dir))
    adapter, user_adapter = _subsonic_adapter()
    _run(db, cfg, rec, adapter)
    adapter.with_login.assert_called_once_with("alice", "pw-alice")
    user_adapter.set_rating.assert_called_once_with("srv-artist-1", 4)
    user_adapter.close.assert_called_once()
    assert _status(db, "nd1") == {"Artist One": "sent"}


def test_navidrome_without_login_is_no_account(db: Database, cfg: Config) -> None:
    rec = _server(db, "subsonic", "nd1")
    adapter, _ = _subsonic_adapter()
    _run(db, cfg, rec, adapter)
    adapter.with_login.assert_not_called()
    assert _status(db, "nd1") == {"Artist One": "no_account"}


def test_subsonic_adapter_set_rating_calls_setrating() -> None:
    adapter = SubsonicMediaServer("http://nd:4533", "u", "p")
    with patch.object(adapter, "_request") as req:
        adapter.set_rating("ar-1", 4)
    req.assert_called_once_with("setRating", [("id", "ar-1"), ("rating", 4)], mutating=True)
    with pytest.raises(ValueError):
        adapter.set_rating("ar-1", 6)
    adapter.close()


def test_jellyfin_favourites_for_the_linked_user_ignoring_stars(db: Database, cfg: Config) -> None:
    rec = _server(db, "jellyfin", "jf1")
    db.link_server_user("u1", "jf1", "jf-user-9", "alice", "manual")
    adapter = MagicMock()
    _run(db, cfg, rec, adapter)
    adapter.set_favorite.assert_called_once_with("jf-user-9", "srv-artist-1")
    assert _status(db, "jf1") == {"Artist One": "sent"}


def test_jellyfin_without_link_is_no_account(db: Database, cfg: Config) -> None:
    rec = _server(db, "jellyfin", "jf1")
    adapter = MagicMock()
    _run(db, cfg, rec, adapter)
    adapter.set_favorite.assert_not_called()
    assert _status(db, "jf1") == {"Artist One": "no_account"}


def test_jellyfin_adapter_posts_favorite_item() -> None:
    adapter = JellyfinMediaServer("http://jf:8096", "key")
    with patch.object(adapter, "_request") as req:
        adapter.set_favorite("user 1", "item/1")
    req.assert_called_once_with("POST", "/Users/user%201/FavoriteItems/item%2F1")


def test_second_run_is_idempotent_and_changed_rating_resends(db: Database, cfg: Config) -> None:
    rec = _server(db, "subsonic", "nd1")
    db.set_server_account("u1", "nd1", "alice", seal("pw", data_dir=cfg.state_dir))
    adapter, user_adapter = _subsonic_adapter()
    _run(db, cfg, rec, adapter)
    _run(db, cfg, rec, adapter)
    assert user_adapter.set_rating.call_count == 1
    db.replace_favorite_artists("u1", [{"name": "Artist One", "rating": 2}])
    _run(db, cfg, rec, adapter)
    assert user_adapter.set_rating.call_count == 2
    user_adapter.set_rating.assert_called_with("srv-artist-1", 2)


def test_failing_server_does_not_stop_the_others(db: Database, cfg: Config) -> None:
    bad = _server(db, "subsonic", "nd1")
    good = _server(db, "jellyfin", "jf1")
    db.set_server_account("u1", "nd1", "alice", seal("pw", data_dir=cfg.state_dir))
    db.link_server_user("u1", "jf1", "jf-user-9", "alice", "manual")
    bad_adapter, bad_user = _subsonic_adapter()
    bad_user.set_rating.side_effect = MediaServerError("boom", safe_detail="Server said no")
    bad_adapter.server_key = "subsonic:nd1"
    good_adapter = MagicMock()
    good_adapter.server_key = "jellyfin:jf1"
    with patch.object(registry, "media_servers", return_value=[(bad, bad_adapter), (good, good_adapter)]):
        favorite_ratings.send_favorite_ratings(db, cfg, "u1")
    assert _status(db, "nd1") == {"Artist One": "failed"}
    assert _status(db, "jf1") == {"Artist One": "sent"}
    good_adapter.set_favorite.assert_called_once()
    assert "pw" not in db.list_favorite_rating_status("u1")[0]["detail"]


def test_sqlite_error_while_recording_does_not_abort_other_servers(db: Database, cfg: Config) -> None:
    a = _server(db, "jellyfin", "jf1")
    b = _server(db, "jellyfin", "jf2")
    db.link_server_user("u1", "jf1", "x", "alice", "manual")
    db.link_server_user("u1", "jf2", "y", "alice", "manual")
    ad1, ad2 = MagicMock(), MagicMock()
    ad1.server_key, ad2.server_key = "jellyfin:jf1", "jellyfin:jf2"
    real = db.record_favorite_rating_sent
    calls: list[str] = []

    def flaky(user_id: str, server_id: str, *args: Any, **kw: Any) -> None:
        calls.append(server_id)
        if server_id == "jf1":
            raise sqlite3.OperationalError("locked")
        real(user_id, server_id, *args, **kw)

    with patch.object(registry, "media_servers", return_value=[(a, ad1), (b, ad2)]), \
         patch.object(db, "record_favorite_rating_sent", side_effect=flaky):
        favorite_ratings.send_favorite_ratings(db, cfg, "u1")
    assert _status(db, "jf2") == {"Artist One": "sent"}


# -- routes -------------------------------------------------------------------------------------------------------

@pytest.fixture
def api(db: Database, cfg: Config):
    discovery = MagicMock()
    app = create_app(db=db, config=cfg)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_config] = lambda: cfg
    app.dependency_overrides[get_plex_client] = lambda: None
    app.dependency_overrides[get_discovery_client] = lambda: discovery

    def headers(user_id: str, name: str) -> dict[str, str]:
        token = create_session_token(
            user_id=user_id, username=name, is_admin=False, secret_key=get_or_create_secret_key(data_dir=cfg.data_dir)
        )
        db.create_session(token, user_id, {"auth": "test"})
        return {"Authorization": f"Bearer {token}"}

    return SimpleNamespace(tc=TestClient(app), alice=headers("u1", "alice"), bob=headers("u2", "bob"))


def test_get_reports_share_flag_and_rating_servers(api: Any, db: Database) -> None:
    rec = _server(db, "jellyfin", "jf1")
    with patch.object(registry, "media_servers", return_value=[(rec, MagicMock())]):
        data = api.tc.get("/api/account/favorite-artists", headers=api.alice).json()
    assert data["share_ratings"] is True
    assert data["rating_servers"] == [{"server_id": "jf1", "name": "jf1", "kind": "jellyfin", "stars": False}]
    assert api.tc.get("/api/account/favorite-artists", headers=api.bob).json()["share_ratings"] is False


def test_put_with_share_saves_flag_and_sends_in_background(api: Any, db: Database) -> None:
    with patch("trackseerr.favorite_ratings.send_favorite_ratings") as send, \
         patch("trackseerr.api.routes.account._rebuild_for_me"):
        resp = api.tc.put(
            "/api/account/favorite-artists",
            json={"artists": [{"name": "Artist One", "rating": 5}], "share_ratings": True},
            headers=api.bob,
        )
    assert resp.status_code == 200 and resp.json()["share_ratings"] is True
    send.assert_called_once()
    assert send.call_args[0][2] == "u2"


def test_put_without_share_leaves_flag_and_sends_nothing(api: Any, db: Database) -> None:
    with patch("trackseerr.favorite_ratings.send_favorite_ratings") as send, \
         patch("trackseerr.api.routes.account._rebuild_for_me"):
        resp = api.tc.put(
            "/api/account/favorite-artists", json={"artists": [{"name": "X", "rating": 5}]}, headers=api.bob
        )
    assert resp.json()["share_ratings"] is False
    send.assert_not_called()


def test_users_only_read_their_own_status_rows(api: Any, db: Database) -> None:
    db.record_favorite_rating_sent("u1", _server(db, "jellyfin", "jf1").id, "artist one", item_id="i", rating=4, status="sent")
    mine = api.tc.get("/api/account/favorite-artists/ratings", headers=api.alice).json()
    assert [(r["artist_name"], r["server_id"], r["status"]) for r in mine] == [("Artist One", "jf1", "sent")]
    assert api.tc.get("/api/account/favorite-artists/ratings", headers=api.bob).json() == []
