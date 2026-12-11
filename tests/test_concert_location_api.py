"""Tests for /api/account/location concert location endpoints."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from trackseerr import geocode
from trackseerr.api.app import create_app
from trackseerr.api.dependencies import get_config, get_db, get_plex_client
from trackseerr.auth import create_session_token, get_or_create_secret_key
from trackseerr.config import Config
from trackseerr.storage import Database


def _headers(db: Database, cfg: Config, user: dict) -> dict[str, str]:
    token = create_session_token(
        user_id=user["id"],
        username=user["username"],
        is_admin=user["is_admin"],
        secret_key=get_or_create_secret_key(data_dir=cfg.data_dir),
    )
    db.create_session(token, user["id"], {"auth": "test"})
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def env(tmp_path):
    from types import SimpleNamespace

    db = Database(":memory:")
    cfg = Config(plex_url="", plex_token="", data_dir=str(tmp_path))
    app = create_app(db=db, config=cfg)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_config] = lambda: cfg
    app.dependency_overrides[get_plex_client] = lambda: None
    alice = db.upsert_user("u1", "alice", "alice@x", is_admin=False)
    bob = db.upsert_user("u2", "bob", "bob@x", is_admin=False)
    return SimpleNamespace(
        tc=TestClient(app), db=db, alice=_headers(db, cfg, alice), bob=_headers(db, cfg, bob)
    )


BODY = {"label": "Calgary, Alberta, Canada", "latitude": 51.05, "longitude": -114.07,
        "country_code": "CA", "radius_km": 100}


def test_get_location_empty(env):
    r = env.tc.get("/api/account/location", headers=env.alice)
    assert r.status_code == 200
    assert r.json() == {"location": None}


def test_put_then_get(env):
    r = env.tc.put("/api/account/location", json=BODY, headers=env.alice)
    assert r.status_code == 200, r.text
    assert r.json()["location"]["label"] == "Calgary, Alberta, Canada"
    got = env.tc.get("/api/account/location", headers=env.alice).json()["location"]
    assert got["radius_km"] == 100
    assert got["latitude"] == 51.05
    assert got["country_code"] == "CA"


def test_put_rejects_bad_latitude(env):
    r = env.tc.put("/api/account/location", json={**BODY, "latitude": 123}, headers=env.alice)
    assert r.status_code == 422


def test_put_clamps_radius(env):
    r = env.tc.put("/api/account/location", json={**BODY, "radius_km": 900}, headers=env.alice)
    # The request model bounds radius at 5..500 (422); the store clamps anything that reaches it directly.
    assert r.status_code == 422
    stored = env.db.set_concert_location("u1", "X", 1.0, 1.0, None, 900)
    assert stored["radius_km"] == 500


def test_delete_location(env):
    env.tc.put("/api/account/location", json=BODY, headers=env.alice)
    r = env.tc.delete("/api/account/location", headers=env.alice)
    assert r.status_code == 200
    assert r.json() == {"location": None}
    assert env.tc.get("/api/account/location", headers=env.alice).json() == {"location": None}


def test_search_returns_results(env):
    place = {"label": "Calgary, Alberta, Canada", "name": "Calgary", "admin1": "Alberta", "country": "Canada",
             "country_code": "CA", "latitude": 51.05, "longitude": -114.07}
    with patch("trackseerr.geocode.search_places", return_value=[place]) as sp:
        r = env.tc.get("/api/account/location/search?q=Calgary", headers=env.alice)
    assert r.status_code == 200
    assert r.json()["results"][0]["label"] == "Calgary, Alberta, Canada"
    sp.assert_called_once_with("Calgary")


def test_search_unavailable_502(env):
    with patch("trackseerr.geocode.search_places", side_effect=geocode.GeocodeError("boom")):
        r = env.tc.get("/api/account/location/search?q=Calgary", headers=env.alice)
    assert r.status_code == 502
    assert r.json()["detail"] == "City search is unavailable right now"


def test_location_is_per_user(env):
    env.tc.put("/api/account/location", json=BODY, headers=env.alice)
    assert env.tc.get("/api/account/location", headers=env.bob).json() == {"location": None}
    env.tc.delete("/api/account/location", headers=env.bob)
    assert env.tc.get("/api/account/location", headers=env.alice).json()["location"] is not None


def test_requires_user_session(env):
    assert env.tc.get("/api/account/location").status_code == 401
    assert env.tc.put("/api/account/location", json=BODY).status_code == 401
    assert env.tc.delete("/api/account/location").status_code == 401
    assert env.tc.get("/api/account/location/search?q=abc").status_code == 401
