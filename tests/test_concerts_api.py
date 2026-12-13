"""Tests for /api/concerts routes."""

from __future__ import annotations

from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from trackseerr.api.app import create_app
from trackseerr.api.dependencies import get_config, get_db, get_plex_client
from trackseerr.auth import create_session_token, get_or_create_secret_key
from trackseerr.config import Config
from trackseerr.storage import Database

NEAR = (date.today() + timedelta(days=10)).isoformat()
FAR_DATE = (date.today() + timedelta(days=200)).isoformat()


def _headers(db, cfg, user):
    token = create_session_token(
        user_id=user["id"],
        username=user["username"],
        is_admin=user["is_admin"],
        secret_key=get_or_create_secret_key(data_dir=cfg.data_dir),
    )
    db.create_session(token, user["id"], {"auth": "test"})
    return {"Authorization": f"Bearer {token}"}


def _event(pid, *, name="Radiohead Live", lat=51.05, lng=-114.07, local_date=NEAR, starts_at=None, venue="Saddledome, Main"):
    return {
        "provider": "ticketmaster",
        "provider_event_id": pid,
        "name": name,
        "starts_at": starts_at,
        "local_date": local_date,
        "venue_name": venue,
        "city": "Calgary",
        "region": "AB",
        "country_code": "CA",
        "latitude": lat,
        "longitude": lng,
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
    admin = db.upsert_user("u3", "root", "root@x", is_admin=True)
    db.upsert_library_artist({"id": "art-1", "name": "Radiohead", "monitored": True})
    db.upsert_library_artist({"id": "art-2", "name": "Twin", "monitored": True})
    db.upsert_library_artist({"id": "art-3", "name": "Twin", "monitored": True})
    db.upsert_concert_events([_event("near"), _event("far", lat=45.5, lng=-73.5, venue="Bell Centre"), _event("later", local_date=FAR_DATE)])
    for pid in ("near", "far", "later"):
        db.set_concert_event_artists(f"ticketmaster:{pid}", [("art-1", "Radiohead", "headliner")])
    return SimpleNamespace(
        tc=TestClient(app), db=db, alice=_headers(db, cfg, alice), bob=_headers(db, cfg, bob), admin=_headers(db, cfg, admin)
    )


def _set_loc(env, uid="u1"):
    env.db.set_concert_location(uid, "Calgary, Alberta", 51.05, -114.07, "CA", 100)


def test_near_me_without_location(env):
    r = env.tc.get("/api/concerts/near-me", headers=env.alice)
    assert r.status_code == 200
    assert r.json()["items"] == [] and r.json()["location_set"] is False


def test_near_me_lists_nearby_only(env):
    _set_loc(env)
    j = env.tc.get("/api/concerts/near-me", headers=env.alice).json()
    assert [s["id"] for s in j["items"]] == ["ticketmaster:near"]
    assert j["location_label"] == "Calgary, Alberta"
    assert "latitude" not in j["items"][0] and "latitude" not in str(j)
    assert j["items"][0]["distance_km"] is not None


def test_near_me_reports_radius_and_last_checked(env):
    _set_loc(env)
    j = env.tc.get("/api/concerts/near-me", headers=env.alice).json()
    assert j["radius_km"] == 100 and j["last_checked_at"] is None
    failed = env.db.start_task_run("concert_refresh", "scheduled", "2026-12-10T01:00:00+00:00")
    env.db.finish_task_run(failed, "failed", "2026-12-10T01:05:00+00:00")
    assert env.tc.get("/api/concerts/near-me", headers=env.alice).json()["last_checked_at"] is None
    ok = env.db.start_task_run("concert_refresh", "scheduled", "2026-12-11T01:00:00+00:00")
    env.db.finish_task_run(ok, "success", "2026-12-11T01:04:00+00:00")
    failed2 = env.db.start_task_run("concert_refresh", "scheduled", "2026-12-11T05:00:00+00:00")
    env.db.finish_task_run(failed2, "failed", "2026-12-11T05:01:00+00:00")
    j = env.tc.get("/api/concerts/near-me", headers=env.alice).json()
    assert j["last_checked_at"] == "2026-12-11T01:04:00+00:00"
    assert "latitude" not in str(j)


def test_non_admin_never_sees_artist_id(env):
    _set_loc(env)
    art = env.tc.get("/api/concerts/near-me", headers=env.alice).json()["items"][0]["artists"][0]
    assert art.get("artist_id") is None and art["artist_name"] == "Radiohead"


def test_admin_sees_artist_id(env):
    env.db.set_concert_location("u3", "Calgary", 51.05, -114.07, "CA", 100)
    art = env.tc.get("/api/concerts/near-me", headers=env.admin).json()["items"][0]["artists"][0]
    assert art["artist_id"] == "art-1"


def test_artist_by_name(env):
    _set_loc(env)
    items = env.tc.get("/api/concerts/artist?name=radiohead", headers=env.alice).json()["items"]
    assert [s["id"] for s in items][0] == "ticketmaster:near"
    assert len(items) == 3
    assert items[0]["distance_km"] is not None


def test_artist_requires_a_key(env):
    assert env.tc.get("/api/concerts/artist", headers=env.alice).status_code == 400


def test_artist_ambiguous_name_empty(env):
    assert env.tc.get("/api/concerts/artist?name=Twin", headers=env.alice).json()["items"] == []


def test_artist_id_ignored_for_non_admin(env):
    assert env.tc.get("/api/concerts/artist?artist_id=art-1", headers=env.alice).json()["items"] == []
    assert len(env.tc.get("/api/concerts/artist?artist_id=art-1", headers=env.admin).json()["items"]) == 3


def test_save_unsave_and_saved_list(env):
    eid = "ticketmaster:near"
    r = env.tc.put(f"/api/concerts/saved/{eid}", headers=env.alice)
    assert r.json() == {"event_id": eid, "saved": True}
    items = env.tc.get("/api/concerts/saved", headers=env.alice).json()["items"]
    assert [i["id"] for i in items] == [eid] and items[0]["saved"] is True
    assert env.tc.delete(f"/api/concerts/saved/{eid}", headers=env.alice).json()["saved"] is False
    assert env.tc.delete(f"/api/concerts/saved/{eid}", headers=env.alice).status_code == 200
    assert env.tc.get("/api/concerts/saved", headers=env.alice).json()["items"] == []


def test_save_unknown_event_404(env):
    assert env.tc.put("/api/concerts/saved/nope", headers=env.alice).status_code == 404


def test_saved_flag_on_near_me(env):
    _set_loc(env)
    env.tc.put("/api/concerts/saved/ticketmaster:near", headers=env.alice)
    assert env.tc.get("/api/concerts/near-me", headers=env.alice).json()["items"][0]["saved"] is True


def test_saved_is_per_user(env):
    _set_loc(env)
    _set_loc(env, "u2")
    env.tc.put("/api/concerts/saved/ticketmaster:near", headers=env.alice)
    assert env.tc.get("/api/concerts/saved", headers=env.bob).json()["items"] == []
    assert env.tc.get("/api/concerts/near-me", headers=env.bob).json()["items"][0]["saved"] is False


def test_single_show_ics_all_day_and_timed(env):
    r = env.tc.get("/api/concerts/ticketmaster:near/calendar.ics", headers=env.alice)
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/calendar")
    assert 'attachment; filename="radiohead-live.ics"' in r.headers["content-disposition"]
    lines = r.text.splitlines()
    assert "BEGIN:VEVENT" in lines and "UID:ticketmaster:near@trackseerr" in lines
    assert f"DTSTART;VALUE=DATE:{NEAR.replace('-', '')}" in lines
    assert "SUMMARY:Radiohead at Saddledome\\, Main" in lines
    assert "LOCATION:Saddledome\\, Main\\, Calgary\\, AB" in lines
    env.db.upsert_concert_events([_event("timed", starts_at=f"{NEAR}T20:00:00Z")])
    t = env.tc.get("/api/concerts/ticketmaster:timed/calendar.ics", headers=env.alice).text.splitlines()
    assert f"DTSTART:{NEAR.replace('-', '')}T200000Z" in t
    assert f"DTEND:{NEAR.replace('-', '')}T230000Z" in t


def test_ics_unknown_event_404(env):
    assert env.tc.get("/api/concerts/nope/calendar.ics", headers=env.alice).status_code == 404


def test_requires_login(env):
    assert env.tc.get("/api/concerts/near-me").status_code in (401, 403)


def test_save_and_unsave_refuse_api_key_without_admin_403(env):
    """Regression (#1): api_key_user must get 403 instead of hitting FK IntegrityError 500."""
    env.db.set_disabled("u3", True)
    headers = {"X-Api-Key": env.db.get_api_key()}
    r_put = env.tc.put("/api/concerts/saved/ticketmaster:near", headers=headers)
    assert r_put.status_code == 403
    r_del = env.tc.delete("/api/concerts/saved/ticketmaster:near", headers=headers)
    assert r_del.status_code == 403


def test_unsafe_concert_urls_sanitized_in_api_and_ics(env):
    """Regression (#4): unsafe schemes and CR/LF/NUL are stripped/rejected at API and .ics output."""
    bad = _event("bad", venue="Palace Theatre")
    bad["ticket_url"] = "https://tickets.example.com/e/1\r\nSUMMARY:INJECTED\x00"
    bad["image_url"] = "javascript:alert(1)"
    env.db.upsert_concert_events([bad])
    env.db.set_concert_event_artists("ticketmaster:bad", [("art-1", "Radiohead", "headliner")])

    _set_loc(env)
    items = env.tc.get("/api/concerts/near-me", headers=env.alice).json()["items"]
    got = next(i for i in items if i["id"] == "ticketmaster:bad")
    assert got["image_url"] is None
    assert "\r" not in got["ticket_url"] and "\n" not in got["ticket_url"] and "\x00" not in got["ticket_url"]

    ics = env.tc.get("/api/concerts/ticketmaster:bad/calendar.ics", headers=env.alice)
    assert ics.status_code == 200
    lines = ics.text.splitlines()
    assert "SUMMARY:INJECTED" not in lines

    js_ev = _event("js")
    js_ev["ticket_url"] = "javascript:alert(1)"
    env.db.upsert_concert_events([js_ev])
    ics_js = env.tc.get("/api/concerts/ticketmaster:js/calendar.ics", headers=env.alice)
    assert ics_js.status_code == 200
    assert "javascript:" not in ics_js.text


def test_artist_name_max_length_and_ics_slug_capped(env):
    """Regression (#17): artist name query param >200 chars is 422, and .ics filename slug <=80 chars."""
    too_long = env.tc.get(f"/api/concerts/artist?name={'a' * 201}", headers=env.alice)
    assert too_long.status_code == 422

    long_ev = _event("longname", name="Very Long Concert Title " * 12)
    env.db.upsert_concert_events([long_ev])
    r = env.tc.get("/api/concerts/ticketmaster:longname/calendar.ics", headers=env.alice)
    assert r.status_code == 200
    disp = r.headers["content-disposition"]
    assert disp.startswith('attachment; filename="') and disp.endswith('.ics"')
    slug = disp[len('attachment; filename="'):-len('.ics"')]
    assert 1 <= len(slug) <= 80
