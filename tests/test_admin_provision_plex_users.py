"""POST /api/admin/users/plex: admin-only, idempotent, never admin, never modifies an existing row."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from trackseerr import internal_auth
from trackseerr.api.app import create_app
from trackseerr.api.dependencies import get_config, get_db
from trackseerr.auth import create_session_token, get_or_create_secret_key
from trackseerr.config import Config
from trackseerr.storage import Database

URL = "/api/admin/users/plex"
BODY = {"plex_id": "555001", "username": "Newbie", "email": "n@x.tv", "thumb": "https://plex.tv/users/abc/avatar"}


@pytest.fixture(autouse=True)
def _clean():
    internal_auth._nonce_cache.clear()
    yield
    internal_auth._nonce_cache.clear()


@pytest.fixture
def env(tmp_path: Path):
    db = Database(":memory:")
    db.upsert_user("admin-1", "root", "a@x.tv", is_admin=True)
    db.upsert_user("1001", "alice", "al@x.tv", is_admin=False)
    cfg = Config(
        plex_url="http://127.0.0.1:32400", plex_token="t", data_dir=str(tmp_path), role="core",
        internal_core_secret="s" * 40, trackseerr_core_url="http://core.internal:5251",
        application_url="https://music.example.com",
    )
    app = create_app(db=db, config=cfg)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_config] = lambda: cfg
    yield {"client": TestClient(app), "db": db, "cfg": cfg, "key": {"X-Api-Key": db.get_api_key()}}
    db.close()


def _session(env, user_id: str) -> dict[str, str]:
    user = env["db"].get_user(user_id)
    secret = get_or_create_secret_key(data_dir=env["cfg"].data_dir)
    token = create_session_token(
        user_id=user["id"], username=user["username"], is_admin=bool(user["is_admin"]), secret_key=secret
    )
    env["db"].create_session(token, user["id"], {"auth": "test"})
    return {"Authorization": f"Bearer {token}"}


def test_bare_admin_key_creates_with_sign_in_defaults(env):
    res = env["client"].post(URL, json=BODY, headers=env["key"])
    assert res.status_code == 201, res.text
    data = res.json()
    assert data["id"] == "555001" and data["username"] == "Newbie" and data["is_admin"] is False
    assert data["auth_type"] == "plex"
    # identical to a user created by the Plex sign-in store call
    ref = env["db"].upsert_user("555002", "Ref", None, is_admin=False)
    row = env["db"].get_user("555001")
    assert row["permissions"] == ref["permissions"] == env["db"].default_user_permissions()
    assert row["request_limit_quota"] == ref["request_limit_quota"]
    assert row["request_limit_days"] == ref["request_limit_days"]
    assert env["db"].get_user_quota_overrides("555001") == env["db"].get_user_quota_overrides("555002")
    assert env["db"].conn.execute("SELECT last_login_at FROM users WHERE id='555001'").fetchone()[0] is None


def test_admin_session_can_create(env):
    assert env["client"].post(URL, json=BODY, headers=_session(env, "admin-1")).status_code == 201


def test_repeat_returns_existing_unchanged(env):
    c = env["client"]
    assert c.post(URL, json=BODY, headers=env["key"]).status_code == 201
    res = c.post(URL, json={**BODY, "username": "Renamed", "email": "z@x.tv"}, headers=env["key"])
    assert res.status_code == 200
    assert res.json()["username"] == "Newbie" and res.json()["email"] == "n@x.tv"
    assert env["db"].get_user("555001")["username"] == "Newbie"


def test_disabled_user_returned_unchanged(env):
    env["db"].upsert_user("555001", "Old", "o@x.tv", is_admin=False)
    env["db"].set_disabled("555001", True)
    res = env["client"].post(URL, json=BODY, headers=env["key"])
    assert res.status_code == 200 and res.json()["username"] == "Old" and res.json()["disabled"] is True
    assert env["db"].get_user("555001")["disabled"] is True


def test_tombstoned_id_is_refused_not_recreated(env):
    env["db"].upsert_user("555001", "Gone", None, is_admin=False)
    env["db"].delete_user_cascade("555001", deleted_by="admin-1")
    res = env["client"].post(URL, json=BODY, headers=env["key"])
    assert res.status_code == 409
    assert env["db"].get_user("555001") is None


def test_never_admin(env):
    res = env["client"].post(URL, json={**BODY, "is_admin": True, "permissions": 35}, headers=env["key"])
    assert res.status_code == 422  # unknown fields are rejected, not silently honoured
    res = env["client"].post(URL, json=BODY, headers=env["key"])
    assert res.json()["is_admin"] is False
    assert not int(env["db"].get_user("555001")["permissions"]) & 1


def test_username_collision_with_local_account_is_409(env):
    env["db"].create_local_user("Newbie", None, None, "admin-1")
    res = env["client"].post(URL, json=BODY, headers=env["key"])
    assert res.status_code == 409 and res.json()["detail"] == "Username already belongs to another account"
    assert env["db"].get_user("555001") is None


def test_username_collision_with_other_user_case_insensitive_is_409(env):
    res = env["client"].post(URL, json={**BODY, "username": "ALICE"}, headers=env["key"])
    assert res.status_code == 409
    assert env["db"].get_user("555001") is None


@pytest.mark.parametrize(
    "patch",
    [
        {"plex_id": "abc"},
        {"plex_id": "12 3"},
        {"plex_id": "1" * 21},
        {"plex_id": ""},
        {"username": "   "},
        {"username": "a\nb"},
        {"username": "x" * 101},
        {"email": "no-at-sign"},
        {"email": "a@b@c"},
        {"thumb": "https://evil.example.com/a.png"},
        {"thumb": "https://plex.tv.evil.com/a.png"},
        {"thumb": "https://notplex.tv/a.png"},
        {"thumb": "http://plex.tv/a.png"},
        {"thumb": "https://user@plex.tv/a.png"},
        {"thumb": "https://plex.tv/" + "a" * 500},
    ],
)
def test_validation_rejects(env, patch):
    res = env["client"].post(URL, json={**BODY, **patch}, headers=env["key"])
    assert res.status_code == 422, res.text
    assert env["db"].get_user("555001") is None


def test_plex_subdomain_thumb_accepted(env):
    res = env["client"].post(URL, json={**BODY, "thumb": "https://metadata-static.plex.tv/a.png"}, headers=env["key"])
    assert res.status_code == 201


def test_non_admin_session_forbidden(env):
    assert env["client"].post(URL, json=BODY, headers=_session(env, "1001")).status_code == 403
    assert env["db"].get_user("555001") is None


def test_key_acting_as_non_admin_forbidden(env):
    res = env["client"].post(URL, json=BODY, headers={**env["key"], "X-Api-User": "1001"})
    assert res.status_code == 403
    assert env["db"].get_user("555001") is None


def test_unauthenticated_refused(env):
    assert env["client"].post(URL, json=BODY).status_code in (401, 403)


def test_gateway_tier_returns_404(env, tmp_path):
    cfg = Config(
        plex_url="http://127.0.0.1:32400", plex_token="t", data_dir=str(tmp_path), role="gateway",
        internal_core_secret="s" * 40, trackseerr_core_url="http://core.internal:5251",
    )
    env["client"].app.dependency_overrides[get_config] = lambda: cfg
    res = env["client"].post(URL, json=BODY, headers=env["key"])
    assert res.status_code in (403, 404)
    assert env["db"].get_user("555001") is None
