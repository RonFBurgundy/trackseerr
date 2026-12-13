"""Tests for the private per-user saved-shows calendar feed."""

from __future__ import annotations

import hashlib
import logging
from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from trackseerr.api.app import create_app
from trackseerr.api.dependencies import get_config, get_db, get_plex_client
from trackseerr.api.tier_middleware import _redact_path
from trackseerr.auth import create_session_token, get_or_create_secret_key
from trackseerr.config import Config
from trackseerr.redaction import redact_text
from trackseerr.storage import Database

NEAR = (date.today() + timedelta(days=10)).isoformat()
NEAR2 = (date.today() + timedelta(days=20)).isoformat()
LONG_PAST = (date.today() - timedelta(days=60)).isoformat()


def _headers(db, cfg, user):
    token = create_session_token(
        user_id=user["id"],
        username=user["username"],
        is_admin=user["is_admin"],
        secret_key=get_or_create_secret_key(data_dir=cfg.data_dir),
    )
    db.create_session(token, user["id"], {"auth": "test"})
    return {"Authorization": f"Bearer {token}"}


def _event(pid, local_date=NEAR):
    return {
        "provider": "ticketmaster",
        "provider_event_id": pid,
        "name": f"Show {pid}",
        "starts_at": None,
        "local_date": local_date,
        "venue_name": "Saddledome",
        "city": "Calgary",
        "region": "AB",
        "country_code": "CA",
        "latitude": 51.05,
        "longitude": -114.07,
        "ticket_url": f"https://example.com/{pid}",
        "image_url": None,
        "performers": [{"name": "Radiohead"}],
    }


@pytest.fixture
def env(tmp_path):
    db = Database(":memory:")
    cfg = Config(plex_url="", plex_token="", data_dir=str(tmp_path))
    app = create_app(db=db, config=cfg)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_config] = lambda: cfg
    app.dependency_overrides[get_plex_client] = lambda: None
    alice = db.upsert_user("u1", "alice", "alice@x", is_admin=False)
    bob = db.upsert_user("u2", "bob", "bob@x", is_admin=False)
    db.upsert_library_artist({"id": "art-1", "name": "Radiohead", "monitored": True})
    db.upsert_concert_events([_event("a"), _event("b", NEAR2), _event("c"), _event("old", LONG_PAST)])
    for pid in ("a", "b", "c", "old"):
        db.set_concert_event_artists(f"ticketmaster:{pid}", [("art-1", "Radiohead", "headliner")])
    return SimpleNamespace(
        tc=TestClient(app), db=db, alice=_headers(db, cfg, alice), bob=_headers(db, cfg, bob)
    )


def _create(env, who=None):
    r = env.tc.post("/api/account/calendar-feed", headers=who or env.alice)
    assert r.status_code == 200
    assert r.headers.get("cache-control") == "no-store"
    return r.json()["path"]


def test_create_feed_returns_path_once(env):
    assert env.tc.get("/api/account/calendar-feed", headers=env.alice).json() == {"enabled": False}
    path = _create(env)
    assert path.startswith("/api/concerts/feed/") and path.endswith(".ics")
    token = path.rsplit("/", 1)[1][: -len(".ics")]
    r = env.tc.get("/api/account/calendar-feed", headers=env.alice)
    assert r.json() == {"enabled": True}
    assert token not in r.text
    row = env.db.conn.execute("SELECT token_hash FROM user_calendar_feeds WHERE user_id = 'u1'").fetchone()
    assert row[0] == hashlib.sha256(token.encode()).hexdigest() and token not in row[0]


def test_feed_lists_saved_shows_only_for_owner(env):
    env.db.save_concert_show("u1", "ticketmaster:a")
    env.db.save_concert_show("u1", "ticketmaster:b")
    env.db.save_concert_show("u2", "ticketmaster:c")
    env.db.save_concert_show("u1", "ticketmaster:old")
    path = _create(env)
    r = env.tc.get(path)
    assert r.status_code == 200
    assert "ticketmaster:a@trackseerr" in r.text and "ticketmaster:b@trackseerr" in r.text
    assert "ticketmaster:c@trackseerr" not in r.text
    assert "ticketmaster:old@trackseerr" not in r.text
    assert r.headers["cache-control"] == "no-cache"
    assert r.headers["content-type"].startswith("text/calendar")


def test_rotate_invalidates_old_token(env):
    old = _create(env)
    assert env.tc.get(old).status_code == 200
    new = _create(env)
    assert new != old
    assert env.tc.get(old).status_code == 404
    assert env.tc.get(new).status_code == 200


def test_delete_feed_404s(env):
    path = _create(env)
    r = env.tc.delete("/api/account/calendar-feed", headers=env.alice)
    assert r.json() == {"enabled": False}
    gone = env.tc.get(path)
    assert gone.status_code == 404
    assert env.tc.get("/api/account/calendar-feed", headers=env.alice).json() == {"enabled": False}


def test_unknown_token_404(env):
    path = _create(env)
    unknown = env.tc.get("/api/concerts/feed/" + "x" * 43 + ".ics")
    assert unknown.status_code == 404
    env.tc.delete("/api/account/calendar-feed", headers=env.alice)
    assert env.tc.get(path).json() == unknown.json()


def test_feed_is_valid_icalendar(env):
    env.db.save_concert_show("u1", "ticketmaster:a")
    env.db.save_concert_show("u1", "ticketmaster:b")
    body = env.tc.get(_create(env)).text
    assert body.startswith("BEGIN:VCALENDAR\r\n") and body.endswith("END:VCALENDAR\r\n")
    assert "PRODID:-//TrackSeerr//Concerts//EN" in body
    assert "X-WR-CALNAME:TrackSeerr shows" in body
    assert body.count("BEGIN:VEVENT") == 2 and body.count("END:VEVENT") == 2
    assert "\n" not in body.replace("\r\n", "")


def test_single_show_download_still_works(env):
    r = env.tc.get("/api/concerts/ticketmaster:a/calendar.ics", headers=env.alice)
    assert r.status_code == 200 and r.text.count("BEGIN:VEVENT") == 1


def test_direct_calls_are_throttled(env):
    url = "/api/concerts/feed/" + "y" * 43 + ".ics"
    codes = [env.tc.get(url).status_code for _ in range(30)]
    assert set(codes) == {404}
    r = env.tc.get(url)
    assert r.status_code == 429 and r.headers["retry-after"] == "900"


def test_token_redacted_in_paths():
    assert "abc123" not in _redact_path("/api/concerts/feed/abc123.ics")
    assert "abc123" not in redact_text("GET /api/concerts/feed/abc123.ics HTTP/1.1")


def test_token_not_in_logs(env, caplog):
    caplog.set_level(logging.DEBUG)
    path = _create(env)
    token = path.rsplit("/", 1)[1][: -len(".ics")]
    env.tc.get(path)
    assert token not in caplog.text


def test_disabled_or_tombstoned_user_feed_returns_404(env):
    """Regression (#2): disabled or deleted users get the same 404 as an unknown token."""
    unknown = env.tc.get("/api/concerts/feed/" + "z" * 43 + ".ics")
    assert unknown.status_code == 404

    alice_feed = _create(env, env.alice)
    env.db.set_disabled("u1", True)
    disabled_resp = env.tc.get(alice_feed)
    assert disabled_resp.status_code == 404
    assert disabled_resp.json() == unknown.json()

    bob_feed = _create(env, env.bob)
    env.db.add_tombstone("u2", "admin")
    tomb_resp = env.tc.get(bob_feed)
    assert tomb_resp.status_code == 404
    assert tomb_resp.json() == unknown.json()


def test_feed_ics_sanitizes_unsafe_ticket_url(env):
    """Regression (#4): feed .ics strips CR/LF/NUL and omits non-http(s) ticket_url."""
    bad = _event("evil")
    bad["ticket_url"] = "https://tickets.example/1\r\nSUMMARY:FAKE"
    js = _event("js")
    js["ticket_url"] = "javascript:alert(1)"
    env.db.upsert_concert_events([bad, js])
    env.db.save_concert_show("u1", "ticketmaster:evil")
    env.db.save_concert_show("u1", "ticketmaster:js")
    r = env.tc.get(_create(env))
    assert r.status_code == 200
    assert "SUMMARY:FAKE" not in r.text.splitlines()
    assert "javascript:" not in r.text
