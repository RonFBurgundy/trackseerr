"""Per-user show annotation: reasons, support acts, hidden artists and the for_you ordering."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from trackseerr.show_taste import annotate_shows
from trackseerr.taste_profile import TasteProfile


@pytest.fixture
def db(tmp_path):
    from trackseerr.storage import Database

    d = Database(":memory:")
    d.upsert_library_artist({"id": "a1", "name": "Radiohead", "monitored": True})
    d.upsert_library_artist({"id": "a2", "name": "Local Opener", "monitored": True})
    return d


def _event(eid="e1", headliner="Radiohead", performers=None, artists=None, date="2027-01-10"):
    return {
        "id": eid,
        "name": eid,
        "local_date": date,
        "performers": performers if performers is not None else [{"name": headliner, "role": "headliner"}],
        "artists": artists if artists is not None else [{"artist_name": headliner, "role": "headliner"}],
    }


def _annotate(db, events, profile=None, genres=None, user="u1"):
    profile = profile or TasteProfile(artists=(), genres=())
    with patch("trackseerr.show_taste.build_taste_profile", return_value=profile), patch(
        "trackseerr.show_taste.artist_genres", side_effect=lambda _db, name, *a, **k: (genres or {}).get(name, [])
    ):
        return annotate_shows(db, user, events)


def test_reason_top_artist(db):
    out = _annotate(db, [_event()], TasteProfile(artists=(("Radiohead", 5.0),), genres=()))
    assert out[0]["reason"] == "You play Radiohead a lot"
    assert out[0]["taste_score"] == 5.0


def test_reason_favourite(db):
    fav = [{"name": "Radiohead", "rating": 5}]
    with patch.object(db, "list_favorite_artists", return_value=fav):
        out = _annotate(db, [_event()])
    assert out[0]["reason"] == "One of your favourites"


def test_reason_genre_match(db):
    prof = TasteProfile(artists=(), genres=(("Alternative Rock", 4.0),))
    out = _annotate(db, [_event()], prof, {"Radiohead": ["Alternative Rock"]})
    assert out[0]["reason"] == "Alternative Rock · one of your genres"
    assert out[0]["taste_score"] == 2.0


def test_reason_support_act(db):
    ev = _event(performers=[{"name": "Radiohead", "role": "headliner"}, {"name": "Newcomer", "role": "support"}])
    out = _annotate(db, [ev])
    assert out[0]["reason"] == "With Newcomer"
    assert out[0]["support_acts"] == ["Newcomer"]
    assert _annotate(db, [_event()])[0]["reason"] is None


def test_support_acts_exclude_library_and_headliner(db):
    ev = _event(
        performers=[
            {"name": "Radiohead", "role": "headliner"},
            {"name": "radiohead", "role": "support"},
            {"name": "Local Opener", "role": "support"},
            {"name": "A"}, {"name": "B"}, {"name": "A"}, {"name": "C"}, {"name": "D"}, {"name": "E"},
        ]
    )
    assert _annotate(db, [ev])[0]["support_acts"] == ["A", "B", "C", "D"]


def test_hidden_artist_show_dropped(db):
    view = SimpleNamespace(hidden_artists=frozenset({"radiohead"}), hidden_genres=frozenset(), more_artists=())
    with patch("trackseerr.show_taste.load_feedback", return_value=view):
        out = _annotate(db, [_event("e1"), _event("e2", headliner="Other")])
    assert [e["id"] for e in out] == ["e2"]


def _env(tmp_path):
    from fastapi.testclient import TestClient

    from tests.test_concerts_api import _event as api_event, _headers
    from trackseerr.api.app import create_app
    from trackseerr.api.dependencies import get_config, get_db, get_plex_client
    from trackseerr.config import Config
    from trackseerr.storage import Database

    db = Database(":memory:")
    cfg = Config(plex_url="", plex_token="", data_dir=str(tmp_path))
    app = create_app(db=db, config=cfg)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_config] = lambda: cfg
    app.dependency_overrides[get_plex_client] = lambda: None
    alice = db.upsert_user("u1", "alice", "alice@x", is_admin=False)
    db.upsert_library_artist({"id": "art-1", "name": "Radiohead", "monitored": True})
    db.upsert_library_artist({"id": "art-2", "name": "Muse", "monitored": True})
    db.set_concert_location("u1", "Calgary, Alberta", 51.05, -114.07, "CA", 100)
    early, late = api_event("early"), api_event("late")
    from datetime import date, timedelta

    early["local_date"] = (date.today() + timedelta(days=10)).isoformat()
    late["local_date"] = (date.today() + timedelta(days=20)).isoformat()
    early["performers"] = late["performers"] = []
    db.upsert_concert_events([early, late])
    db.set_concert_event_artists("ticketmaster:early", [("art-2", "Muse", "headliner")])
    db.set_concert_event_artists("ticketmaster:late", [("art-1", "Radiohead", "headliner")])
    return TestClient(app), _headers(db, cfg, alice), db


def _near(tmp_path, sort):
    tc, headers, _ = _env(tmp_path)
    prof = TasteProfile(artists=(("Radiohead", 5.0),), genres=())
    with patch("trackseerr.show_taste.build_taste_profile", return_value=prof):
        return tc.get(f"/api/concerts/near-me{sort}", headers=headers).json()["items"]


def test_sort_for_you_orders_by_score(tmp_path):
    items = _near(tmp_path, "?sort=for_you")
    assert [i["id"] for i in items] == ["ticketmaster:late", "ticketmaster:early"]
    assert items[0]["reason"] == "You play Radiohead a lot"


def test_sort_date_default_unchanged(tmp_path):
    items = _near(tmp_path, "")
    assert [i["id"] for i in items] == ["ticketmaster:early", "ticketmaster:late"]
    assert items[1]["reason"] == "You play Radiohead a lot" and items[0]["support_acts"] == []


def test_annotation_is_per_user(db):
    mine = TasteProfile(artists=(("Radiohead", 5.0),), genres=())
    assert _annotate(db, [_event()], mine, user="u1")[0]["reason"] is not None
    assert _annotate(db, [_event()], None, user="u2")[0]["reason"] is None


def test_show_annotation_makes_no_enricher_calls(db):
    profile = TasteProfile(artists=(("Radiohead", 1.0),), genres=(("rock", 1.0),))
    calls: list[bool] = []

    def _profile(_db, _uid, view=None, **kw):
        calls.append(kw.get("library_genres_only", False))
        return profile

    with patch("trackseerr.artist_genres.get_shared_enricher", side_effect=AssertionError("no enricher")), patch(
        "trackseerr.show_taste.build_taste_profile", side_effect=_profile
    ):
        out = annotate_shows(db, "u1", [_event(headliner="Unknown Band")])
    assert len(out) == 1
    assert calls == [True]


def test_audit_25_support_act_library_lookup_memoized(db):
    events = [
        _event(f"e{i}", performers=[{"name": "Radiohead", "role": "headliner"}, {"name": "Opener", "role": "support"}],
               artists=[{"artist_name": "Radiohead", "role": "headliner"}])
        for i in range(5)
    ]
    with patch.object(db, "find_library_artist_id_by_clean_name", wraps=db.find_library_artist_id_by_clean_name) as find:
        out = _annotate(db, events)
    assert all(e["support_acts"] == ["Opener"] for e in out)
    assert find.call_count == 1
