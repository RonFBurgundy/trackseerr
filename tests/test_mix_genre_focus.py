"""Tests for the tailored-mix "focus on genres" setting (included_genres) end to end."""

from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from trackseerr import tailored_mixes
from trackseerr.api.app import create_app
from trackseerr.api.dependencies import get_config, get_db, get_discovery_client, get_plex_client
from trackseerr.config import Config
from trackseerr.similar_artists import TopTrack
from trackseerr.storage import SCHEMA_VERSION, Database
from trackseerr.tailored_mixes import compile_user_mix
from tests.test_tailored_mixes import (
    FakeDiscovery,
    add_listens,
    auth_headers,
    fake_plex,
    fake_similar,
    fake_top,
    make_mix,
)


@pytest.fixture
def db():
    d = Database(":memory:")
    yield d
    d.close()


@pytest.fixture
def uid(db):
    return db.upsert_user("1001", "Alice", "al@x.io", is_admin=False)["id"]


@pytest.fixture(autouse=True)
def _sources(monkeypatch):
    monkeypatch.setattr(tailored_mixes, "similar_artists", fake_similar)
    monkeypatch.setattr(tailored_mixes, "artist_top_tracks", fake_top)


def _genres(table, default=("pop",)):
    return MagicMock(side_effect=lambda _db, name, mbid=None: list(table.get(name, default)))


def test_migration_v137_adds_column_and_version() -> None:
    db = Database(":memory:")
    assert SCHEMA_VERSION >= 137
    db.conn.execute("ALTER TABLE tailored_mix_configs DROP COLUMN included_genres_json")
    cur = db.conn.cursor()
    db._migration_v137(cur)
    db._migration_v137(cur)  # safe to run twice
    cols = [r[1] for r in db.conn.execute("PRAGMA table_info(tailored_mix_configs)")]
    assert cols.count("included_genres_json") == 1


def test_fresh_schema_has_included_genres(db, uid) -> None:
    cols = [r[1] for r in db.conn.execute("PRAGMA table_info(tailored_mix_configs)")]
    assert "included_genres_json" in cols
    mix = make_mix(db, uid, included_genres=["jazz"])
    assert db.get_mix_config(mix["id"])["included_genres"] == ["jazz"]
    assert make_mix(db, uid)["included_genres"] == []


def test_api_create_and_update_included_genres_cleaned(db, tmp_path) -> None:
    users = {"alice": db.upsert_user("1001", "Alice", "al@x.io", is_admin=False)}
    config = Config(plex_url="http://plex", plex_token="tok", data_dir=str(tmp_path))
    app = create_app(db=db, config=config)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_config] = lambda: config
    app.dependency_overrides[get_discovery_client] = lambda: FakeDiscovery()
    app.dependency_overrides[get_plex_client] = lambda: fake_plex()
    api = TestClient(app)
    h = auth_headers(users["alice"], db, config)
    r = api.post(
        "/api/mixes",
        json={"mix_type": "discover_weekly", "included_genres": ["jazz", "Paris", "Jazz", "Heavy-Metal"]},
        headers=h,
    )
    assert r.status_code == 201
    assert r.json()["included_genres"] == ["jazz", "heavy metal"]
    mid = r.json()["id"]
    up = api.put(f"/api/mixes/{mid}", json={"included_genres": ["Not A Genre", "rock"] + ["jazz"] * 3}, headers=h)
    assert up.status_code == 200
    assert up.json()["included_genres"] == ["rock", "jazz"]
    cleared = api.put(f"/api/mixes/{mid}", json={"included_genres": []}, headers=h)
    assert cleared.json()["included_genres"] == []


def test_focus_keeps_only_matching_tracks(db, uid) -> None:
    add_listens(db, uid, "Seed0", ["a", "b"])
    add_listens(db, uid, "Pop Act", ["c"])
    ag = _genres({"Seed0": ["jazz"], "Pop Act": ["pop"], "RelSeed0-0": ["jazz"]}, default=["pop"])
    mix = make_mix(db, uid, track_count=20, discovery_ratio=0.5, included_genres=["Jazz"])
    with patch.object(tailored_mixes, "artist_genres", ag):
        tracks = compile_user_mix(db, FakeDiscovery(related_count=3, tracks_per=2), mix)
    assert tracks
    assert all(t.artist in ("Seed0",) or t.artist.startswith("Rel") for t in tracks)
    assert "Pop Act" not in {t.artist for t in tracks}
    assert all(t.origin == "familiar" or ag.side_effect(None, t.artist) == ["jazz"] for t in tracks)


def test_focus_prefers_matching_seeds(db, uid) -> None:
    add_listens(db, uid, "Seed0", ["a", "b", "c"])
    add_listens(db, uid, "Seed1", ["d"])
    ag = _genres({"Seed0": ["jazz"], "Seed1": ["pop"]}, default=["jazz"])
    seen = []
    orig = fake_similar

    def spy(db_, disc, name, **kw):
        seen.append(name)
        return orig(db_, disc, name, **kw)

    mix = make_mix(db, uid, track_count=10, included_genres=["jazz"])
    with patch.object(tailored_mixes, "artist_genres", ag), patch.object(tailored_mixes, "similar_artists", spy):
        compile_user_mix(db, FakeDiscovery(), mix)
    assert seen == ["Seed0"]


def test_focus_falls_back_to_all_seeds(db, uid) -> None:
    add_listens(db, uid, "Seed0", ["a"])
    add_listens(db, uid, "Seed1", ["b"])
    ag = _genres({"Seed0": ["pop"], "Seed1": ["pop"]}, default=["jazz"])
    seen = []
    orig = fake_similar

    def spy(db_, disc, name, **kw):
        seen.append(name)
        return orig(db_, disc, name, **kw)

    mix = make_mix(db, uid, track_count=10, included_genres=["jazz"])
    with patch.object(tailored_mixes, "artist_genres", ag), patch.object(tailored_mixes, "similar_artists", spy):
        tracks = compile_user_mix(db, FakeDiscovery(), mix)
    assert sorted(seen) == ["Seed0", "Seed1"]
    # Candidate filter still focuses the mix: only the jazz related artists survive, never the pop seeds' own tracks.
    assert tracks and all(t.artist.startswith("Rel") for t in tracks)


def test_exclusion_beats_focus(db, uid) -> None:
    add_listens(db, uid, "Seed0", ["a"])
    add_listens(db, uid, "Both Act", ["b"])
    ag = _genres({"Seed0": ["jazz"], "Both Act": ["jazz", "metal"]}, default=["jazz"])
    mix = make_mix(
        db, uid, track_count=10, discovery_ratio=0.0, included_genres=["Jazz"], excluded_genres=["Metal"]
    )
    with patch.object(tailored_mixes, "artist_genres", ag):
        tracks = compile_user_mix(db, FakeDiscovery(), mix)
    titles = {t.title for t in tracks}
    assert "a" in titles and "b" not in titles


def test_no_focus_no_genre_lookups(db, uid) -> None:
    add_listens(db, uid, "Seed0", ["a", "b"])
    ag = MagicMock(return_value=["jazz"])
    with patch.object(tailored_mixes, "artist_genres", ag):
        tracks = compile_user_mix(db, FakeDiscovery(), make_mix(db, uid, track_count=10))
    assert tracks
    ag.assert_not_called()


def test_radio_seed_tracks_kept_under_focus(db, uid) -> None:
    top = MagicMock(side_effect=lambda _db, _d, name, mbid=None, limit=5: [TopTrack(title=f"{name} hit", artist=name)])
    ag = _genres({"Seed0": ["pop"], "Relx": ["jazz"], "Rely": ["pop"]})
    from trackseerr.similar_artists import SimilarArtist

    sim = MagicMock(
        return_value=[
            SimilarArtist(name="Relx", mbid=None, score=1.0, source="deezer"),
            SimilarArtist(name="Rely", mbid=None, score=1.0, source="deezer"),
        ]
    )
    mix = make_mix(
        db, uid, mix_type="artist_radio", name="R", seed_artist="Seed0", track_count=10, discovery_ratio=1.0,
        included_genres=["Jazz"],
    )
    with patch.object(tailored_mixes, "similar_artists", sim), patch.object(
        tailored_mixes, "artist_top_tracks", top
    ), patch.object(tailored_mixes, "artist_genres", ag):
        tracks = compile_user_mix(db, MagicMock(), mix)
    assert {t.title for t in tracks} == {"Seed0 hit", "Relx hit"}
