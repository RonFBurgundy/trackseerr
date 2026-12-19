"""An API key acts as a real account: the oldest active admin, or the user named in X-Api-User."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from trackseerr import internal_auth
from trackseerr.api.app import create_app
from trackseerr.api.dependencies import get_config, get_db
from trackseerr.auth import create_session_token, get_or_create_secret_key
from trackseerr.config import Config
from trackseerr.storage import Database


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    internal_auth._nonce_cache.clear()
    monkeypatch.delenv("APPLICATION_URL", raising=False)
    monkeypatch.delenv("APP_URL", raising=False)
    yield
    internal_auth._nonce_cache.clear()


def _set_created(db: Database, user_id: str, stamp: str) -> None:
    with db._lock:
        db.conn.execute("UPDATE users SET created_at = ? WHERE id = ?", (stamp, user_id))
        db.conn.commit()


@pytest.fixture
def db():
    d = Database(":memory:")
    d.upsert_user("old-disabled", "ghost", "g@x.tv", is_admin=True)
    d.upsert_user("admin-2", "second", "s@x.tv", is_admin=True)
    d.upsert_user("admin-1", "Root", "a@x.tv", is_admin=True)
    d.upsert_user("1001", "Alice", "al@x.tv", is_admin=False)
    _set_created(d, "old-disabled", "2020-01-01 00:00:00")
    _set_created(d, "admin-1", "2021-01-01 00:00:00")
    _set_created(d, "admin-2", "2022-01-01 00:00:00")
    _set_created(d, "1001", "2023-01-01 00:00:00")
    d.set_disabled("old-disabled", True)
    yield d
    d.close()


@pytest.fixture
def env(db, tmp_path: Path):
    cfg = Config(
        plex_url="http://127.0.0.1:32400", plex_token="t", data_dir=str(tmp_path), role="core",
        internal_core_secret="s" * 40, trackseerr_core_url="http://core.internal:5251",
        application_url="https://music.example.com",
    )
    app = create_app(db=db, config=cfg)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_config] = lambda: cfg
    return {"client": TestClient(app), "db": db, "cfg": cfg, "key": {"X-Api-Key": db.get_api_key()}}


def _session(env, user_id: str) -> dict[str, str]:
    db, cfg = env["db"], env["cfg"]
    user = db.get_user(user_id)
    secret = get_or_create_secret_key(data_dir=cfg.data_dir)
    token = create_session_token(
        user_id=user["id"], username=user["username"], is_admin=bool(user["is_admin"]), secret_key=secret
    )
    db.create_session(token, user["id"], {"auth": "test"})
    return {"Authorization": f"Bearer {token}"}


def _seed_track(db: Database) -> str:
    db.upsert_library_artist({"id": "ar1", "name": "Band", "monitored": True})
    db.upsert_library_album({"id": "al1", "artist_id": "ar1", "title": "Album", "monitored": True})
    db.upsert_library_track({"id": "t1", "album_id": "al1", "artist_id": "ar1", "title": "Song", "monitored": True})
    return "t1"


def test_api_key_acts_as_oldest_active_admin(env):
    actor = env["db"].oldest_active_admin()
    assert actor["id"] == "admin-1"  # the older disabled admin is skipped
    res = env["client"].get("/api/admin/users", headers=env["key"])
    assert res.status_code == 403  # user management still needs a browser session
    from trackseerr.api.dependencies import _api_key_principal

    class _Req:
        headers: dict = {}

    principal = _api_key_principal(_Req(), env["db"])  # type: ignore[arg-type]
    assert principal["id"] == "admin-1" and principal["via_api_key"] is True and principal["is_admin"] is True


def test_api_key_match_override_records_admin_as_creator(env):
    tid = _seed_track(env["db"])
    res = env["client"].post(
        "/api/missing/match", json={"source_title": "Sng", "source_artist": "Bnd", "track_id": tid},
        headers=env["key"],
    )
    assert res.status_code == 201, res.text
    pins = env["db"].list_library_pins()
    assert len(pins) == 1 and pins[0]["created_by"] == "admin-1"


def test_api_key_with_x_api_user_creates_request_owned_by_that_user(env):
    res = env["client"].post(
        "/api/requests", json={"item_type": "track", "title": "Song", "artist": "Band"},
        headers={**env["key"], "X-Api-User": "1001"},
    )
    assert res.status_code == 201, res.text
    assert env["db"].get_request(res.json()["id"])["user_id"] == "1001"


def test_x_api_user_by_username_case_insensitive(env):
    res = env["client"].post(
        "/api/requests", json={"item_type": "track", "title": "Other", "artist": "Band"},
        headers={**env["key"], "X-Api-User": "aLiCe"},
    )
    assert res.status_code == 201, res.text
    assert env["db"].get_request(res.json()["id"])["user_id"] == "1001"


def test_x_api_user_non_admin_gets_403_on_admin_route(env):
    res = env["client"].get("/api/missing/matches", headers={**env["key"], "X-Api-User": "alice"})
    assert res.status_code == 403
    assert env["client"].get("/api/missing/matches", headers=env["key"]).status_code == 200


def test_x_api_user_unknown_is_401(env):
    res = env["client"].get("/api/missing/matches", headers={**env["key"], "X-Api-User": "nobody"})
    assert res.status_code == 401 and res.json()["detail"] == "Unknown user in X-Api-User"


def test_x_api_user_disabled_is_403(env):
    res = env["client"].get("/api/missing/matches", headers={**env["key"], "X-Api-User": "ghost"})
    assert res.status_code == 403


def test_api_key_with_no_admin_falls_back_to_machine_access(env):
    db = env["db"]
    db.set_disabled("admin-1", True)
    db.set_disabled("admin-2", True)
    res = env["client"].get("/api/missing/matches", headers=env["key"])
    assert res.status_code == 200
    from trackseerr.api.dependencies import _api_key_principal

    class _Req:
        headers: dict = {}

    assert _api_key_principal(_Req(), db)["id"] == "api_key_user"  # type: ignore[arg-type]


def test_actor_id_is_none_for_machine_principal():
    from trackseerr.api.dependencies import actor_id

    assert actor_id({"id": "api_key_user"}) is None
    assert actor_id({"id": "admin-1"}) == "admin-1"


def test_api_key_still_refused_for_user_management_and_password_mfa(env):
    c, key = env["client"], env["key"]
    assert c.get("/api/admin/users", headers=key).status_code == 403
    assert c.post("/api/admin/users", json={"username": "viakey"}, headers=key).status_code == 403
    assert env["db"].get_user_by_username("viakey") is None
    headers = {**key, "X-Api-User": "alice"}
    assert c.get("/api/admin/users", headers=headers).status_code == 403
    for path in ("/api/account/password", "/api/account/mfa"):
        res = c.request("GET", path, headers=key)
        assert res.status_code in (403, 404, 405), (path, res.status_code)
    from trackseerr.api.routes.account import account_user

    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc:
        account_user({"id": "admin-1", "via_api_key": True})
    assert exc.value.status_code == 403


def test_x_api_user_header_ignored_without_api_key(env):
    headers = {**_session(env, "1001"), "X-Api-User": "admin-1"}
    # A session user stays themselves: still non-admin on an admin route.
    assert env["client"].get("/api/missing/matches", headers=headers).status_code == 403
    # And with no credentials at all the header does not authenticate anything.
    res = env["client"].get("/api/missing/matches", headers={"X-Api-User": "admin-1"})
    assert res.status_code in (401, 403)


def test_x_api_user_tombstoned_is_403(env):
    env["db"].add_tombstone("1001", "admin-1")
    res = env["client"].get("/api/missing/matches", headers={**env["key"], "X-Api-User": "1001"})
    assert res.status_code == 403
    assert res.json()["detail"] == "User in X-Api-User is deleted or disabled"


def test_oldest_active_admin_skips_tombstoned(env):
    db = env["db"]
    db.add_tombstone("admin-1", "admin-2")
    assert db.oldest_active_admin()["id"] == "admin-2"
    assert env["client"].get("/api/missing/matches", headers=env["key"]).status_code == 200


def test_api_key_without_admin_refused_403_on_requests_and_layout(env):
    """Regression (#1): non-account api_key_user gets 403 (not 500) on request creation and layout update."""
    db = env["db"]
    db.set_disabled("admin-1", True)
    db.set_disabled("admin-2", True)

    r_req = env["client"].post(
        "/api/requests",
        json={"item_type": "track", "title": "Creep", "artist": "Radiohead"},
        headers=env["key"],
    )
    assert r_req.status_code == 403

    r_batch = env["client"].post(
        "/api/requests/batch",
        json={"requests": [{"item_type": "album", "title": "Pablo Honey", "artist": "Radiohead"}]},
        headers=env["key"],
    )
    assert r_batch.status_code == 403

    r_layout = env["client"].put(
        "/api/discovery/for-me/layout",
        json={"rows": [{"key": "now", "hidden": False}]},
        headers=env["key"],
    )
    assert r_layout.status_code == 403
    assert db.conn.execute("SELECT COUNT(*) FROM discover_row_prefs WHERE user_id = 'api_key_user'").fetchone()[0] == 0


# --- account routes: the key may act as a NAMED user on profile, city and favourite-artist routes ---

_ACTING_ROUTES = [
    ("GET", "/api/account", None),
    ("GET", "/api/account/location", None),
    ("PUT", "/api/account/location", {"label": "Oslo", "latitude": 59.9, "longitude": 10.7}),
    ("DELETE", "/api/account/location", None),
    ("GET", "/api/account/location/search?q=oslo", None),
    ("GET", "/api/account/favorite-artists", None),
    ("PUT", "/api/account/favorite-artists", {"artists": [{"name": "Band"}]}),
    ("GET", "/api/account/favorite-artists/suggestions?q=band", None),
    ("GET", "/api/account/favorite-artists/ratings", None),
    ("POST", "/api/account/onboarding/skip", None),
]

_SESSION_ONLY_ROUTES = [
    ("POST", "/api/account/password", {"current_password": "a", "new_password": "bbbbbbbbbbbb"}),
    ("POST", "/api/account/mfa/setup", None),
    ("POST", "/api/account/mfa/confirm", {"code": "123456"}),
    ("POST", "/api/account/mfa/disable", {"password": "a", "code": "123456"}),
    ("POST", "/api/account/mfa/recovery-codes", {"password": "a", "code": "123456"}),
    ("GET", "/api/account/calendar-feed", None),
    ("POST", "/api/account/calendar-feed", None),
    ("DELETE", "/api/account/calendar-feed", None),
]


@pytest.fixture
def acct(env, monkeypatch):
    from unittest.mock import MagicMock

    from trackseerr import geocode
    from trackseerr.api.dependencies import get_discovery_client

    env["db"].upsert_user("1002", "Bob", "b@x.tv", is_admin=False)
    discovery = MagicMock()
    discovery.search_artists.return_value = []
    env["client"].app.dependency_overrides[get_discovery_client] = lambda: discovery
    monkeypatch.setattr(geocode, "search_places", lambda q: [])
    return env


def _call(env, method, path, body, headers):
    return env["client"].request(method, path, json=body, headers=headers)


@pytest.mark.parametrize("method,path,body", _ACTING_ROUTES)
def test_acting_key_reaches_account_route(acct, method, path, body):
    res = _call(acct, method, path, body, {**acct["key"], "X-Api-User": "1001"})
    assert res.status_code == 200, res.text


@pytest.mark.parametrize("method,path,body", _ACTING_ROUTES)
def test_bare_key_refused_on_account_route(acct, method, path, body):
    res = _call(acct, method, path, body, acct["key"])
    assert res.status_code == 403 and res.json()["detail"] == "Name the account with X-Api-User"


@pytest.mark.parametrize("method,path,body", _ACTING_ROUTES)
def test_unknown_and_disabled_x_api_user_on_account_route(acct, method, path, body):
    assert _call(acct, method, path, body, {**acct["key"], "X-Api-User": "nobody"}).status_code == 401
    assert _call(acct, method, path, body, {**acct["key"], "X-Api-User": "ghost"}).status_code == 403


@pytest.mark.parametrize("method,path,body", _SESSION_ONLY_ROUTES)
def test_session_only_account_routes_refuse_acting_key(acct, method, path, body):
    res = _call(acct, method, path, body, {**acct["key"], "X-Api-User": "1001"})
    assert res.status_code in (401, 403)
    assert _call(acct, method, path, body, acct["key"]).status_code in (401, 403)


def test_acting_key_favourites_belong_to_named_user_only(acct):
    key_a = {**acct["key"], "X-Api-User": "alice"}
    res = acct["client"].put("/api/account/favorite-artists", json={"artists": [{"name": "Radiohead"}]}, headers=key_a)
    assert res.status_code == 200, res.text
    seen = acct["client"].get("/api/account/favorite-artists", headers=_session(acct, "1001")).json()
    assert [a["name"] for a in seen["artists"]] == ["Radiohead"]
    other = acct["client"].get("/api/account/favorite-artists", headers=_session(acct, "1002")).json()
    assert other["artists"] == []
    assert acct["client"].get("/api/account", headers=key_a).json()["id"] == "1001"


def test_acting_key_location_and_session_still_work(acct):
    key_b = {**acct["key"], "X-Api-User": "1002"}
    body = {"label": "Oslo", "latitude": 59.9, "longitude": 10.7}
    assert acct["client"].put("/api/account/location", json=body, headers=key_b).status_code == 200
    got = acct["client"].get("/api/account/location", headers=_session(acct, "1002")).json()
    assert got["location"]["label"] == "Oslo"
    assert acct["client"].get("/api/account/location", headers=_session(acct, "1001")).json()["location"] is None
    assert acct["client"].get("/api/account", headers=_session(acct, "1001")).status_code == 200


def test_acting_key_delete_location_clears_only_named_users_city(acct):
    body = {"label": "Oslo", "latitude": 59.9, "longitude": 10.7}
    client = acct["client"]
    for uid in ("1001", "1002"):
        assert client.put("/api/account/location", json=body, headers=_session(acct, uid)).status_code == 200
    res = client.delete("/api/account/location", headers={**acct["key"], "X-Api-User": "1002"})
    assert res.status_code == 200 and res.json()["location"] is None
    assert client.get("/api/account/location", headers=_session(acct, "1002")).json()["location"] is None
    assert client.get("/api/account/location", headers=_session(acct, "1001")).json()["location"]["label"] == "Oslo"
    assert client.delete("/api/account/location", headers=acct["key"]).status_code == 403
