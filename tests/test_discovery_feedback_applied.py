"""Discovery feedback applied to Discover rows, seeds and tailored mixes (per user, never an exclusion)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest

from trackseerr import discovery_feedback, for_me, tailored_mixes
from trackseerr.config import Config
from trackseerr.discovery_feedback import FeedbackView, filter_rows, load_feedback
from trackseerr.similar_artists import SimilarArtist, TopTrack
from trackseerr.storage import Database
from trackseerr.storage_common import clean_library_name

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def db():
    d = Database(":memory:")
    d.upsert_user("u1", "alice", "a@x.io", is_admin=False)
    d.upsert_user("u2", "bob", "b@x.io", is_admin=False)
    yield d
    d.close()


def _rows():
    return [
        {"key": "a", "title": "Artists", "kind": "artists", "items": [
            {"id": "1", "item_type": "artist", "artist": "Bad Band"},
            {"id": "2", "item_type": "artist", "artist": "Good Band"},
        ]},
        {"key": "t", "title": "Tracks", "kind": "tracks", "items": [
            {"id": "3", "item_type": "track", "artist": "Bad Band", "title": "x"},
            {"id": "4", "item_type": "album", "artist": "Bad Band", "title": "y"},
        ]},
    ]


def test_filter_rows_drops_hidden_artist_everywhere(db):
    db.add_discovery_feedback("u1", "hide_artist", "Bad Band")
    out = filter_rows(db, load_feedback(db, "u1"), _rows())
    assert [r["key"] for r in out] == ["a"]
    assert [i["id"] for i in out[0]["items"]] == ["2"]
    assert out[0]["title"] == "Artists"


def test_filter_rows_hidden_genre(db, monkeypatch):
    db.add_discovery_feedback("u1", "hide_genre", "Metal")
    monkeypatch.setattr(
        discovery_feedback, "artist_genres", lambda _db, name, mbid=None: ["Metal"] if name == "Bad Band" else ["Pop"]
    )
    out = filter_rows(db, load_feedback(db, "u1"), _rows())
    assert [i["artist"] for r in out for i in r["items"]] == ["Good Band"]


def test_filter_rows_drops_empty_rows(db):
    db.add_discovery_feedback("u1", "hide_artist", "Bad Band")
    rows = _rows()[1:]
    assert filter_rows(db, load_feedback(db, "u1"), rows) == []


def test_empty_feedback_no_genre_lookups(db, monkeypatch):
    lookup = MagicMock(return_value=["Metal"])
    monkeypatch.setattr(discovery_feedback, "artist_genres", lookup)
    rows = _rows()
    assert filter_rows(db, load_feedback(db, "u1"), rows) is rows
    lookup.assert_not_called()


def _no_listens(monkeypatch):
    monkeypatch.setattr(for_me, "lastfm_top_tracks", lambda *a, **k: [])


def test_more_artist_seeds_first(db, monkeypatch):
    _no_listens(monkeypatch)
    db.add_discovery_feedback("u1", "more_artist", "Liked Act")
    db.insert_listen("u1", artist="Heard Act", title="t", album="a", played_at=NOW - timedelta(hours=1), source="x")
    monkeypatch.setattr(for_me, "datetime", MagicMock(now=lambda tz=None: NOW, **{}), raising=False)
    seeds = for_me._because_seeds(db, MagicMock(), "u1", load_feedback(db, "u1"))
    assert seeds[0] == "Liked Act"


def test_hidden_artist_never_a_seed(db, monkeypatch):
    _no_listens(monkeypatch)
    db.add_discovery_feedback("u1", "hide_artist", "Heard Act")
    monkeypatch.setattr(
        db, "top_artists", lambda *a, **k: [{"artist": "Heard Act"}, {"artist": "Other Act"}]
    )
    seeds = for_me._because_seeds(db, MagicMock(), "u1", load_feedback(db, "u1"))
    assert seeds == ["Other Act"]


def test_now_row_hidden_artist_none(db, monkeypatch):
    now = datetime.now(timezone.utc)
    db.insert_listen("u1", artist="Bad Band", title="t", album="a", played_at=now - timedelta(minutes=1), source="x")
    sim = MagicMock(return_value=[])
    monkeypatch.setattr("trackseerr.recommend.similar_artists", sim)
    db.add_discovery_feedback("u1", "hide_artist", "Bad Band")
    user = {"id": "u1"}
    assert for_me.build_now_row(db, MagicMock(), user, now=now) is None
    sim.assert_not_called()


def test_feedback_is_per_user_in_feed(db, monkeypatch):
    _no_listens(monkeypatch)
    monkeypatch.setattr(for_me, "listenbrainz_picks", lambda *a, **k: [])
    monkeypatch.setattr(for_me, "listenbrainz_recommendations", lambda *a, **k: [])
    monkeypatch.setattr(for_me, "_build_release_rows", lambda *a, **k: [_rows()[0]])
    monkeypatch.setattr(for_me, "_build_because_rows", lambda *a, **k: [])
    monkeypatch.setattr(for_me, "_build_spotlight_rows", lambda *a, **k: ([], set()))
    monkeypatch.setattr(for_me, "_build_similar_row", lambda *a, **k: None)
    monkeypatch.setattr(for_me, "artist_genres", lambda *a, **k: [])
    cfg = Config(plex_url="http://p", plex_token="t", role="all-in-one")
    db.add_discovery_feedback("u1", "hide_artist", "Bad Band")
    rows_a, _ = for_me.build_rows_with_meta(db, cfg, MagicMock(), {"id": "u1"})
    rows_b, _ = for_me.build_rows_with_meta(db, cfg, MagicMock(), {"id": "u2"})
    assert [i["artist"] for i in rows_a[0]["items"]] == ["Good Band"]
    assert [i["artist"] for i in rows_b[0]["items"]] == ["Bad Band", "Good Band"]


# ---------------------------------------------------------------------------
# Mixes
# ---------------------------------------------------------------------------


@pytest.fixture
def mix_env(monkeypatch):
    def fake_similar(db, discovery, name, mbid=None, limit=20, config=None, cache_only=False):
        return [SimilarArtist(name=f"Rel of {name}", mbid=None, score=1.0, source="x")]

    def fake_top(db, discovery, name, mbid=None, limit=5):
        return [TopTrack(title=f"{name} song {i}", artist=name, album="Alb") for i in range(3)]

    monkeypatch.setattr("trackseerr.recommend.similar_artists", fake_similar)
    monkeypatch.setattr(tailored_mixes, "artist_top_tracks", fake_top)
    monkeypatch.setattr(tailored_mixes, "artist_genres", lambda *_a, **_k: [])


def _listen(db, artist, n=3):
    for i in range(n):
        db.insert_listen(
            "u1", artist=artist, title=f"Fav {artist} {i}", album="A",
            played_at=NOW - timedelta(days=1, minutes=i), source="plex_history",
        )


def _mix(db, **kw):
    kw.setdefault("mix_type", "discover_weekly")
    kw.setdefault("name", "M")
    return db.create_mix_config("u1", **kw)


def test_mix_hidden_genre_filtered(db, mix_env, monkeypatch):
    _listen(db, "SeedA")
    _listen(db, "Metalhead")
    db.add_discovery_feedback("u1", "hide_genre", "Metal")
    monkeypatch.setattr(
        tailored_mixes, "artist_genres",
        lambda _db, name, mbid=None: ["Metal"] if "Metalhead" in name else ["Pop"],
    )
    tracks = tailored_mixes.compile_user_mix(db, MagicMock(), _mix(db, track_count=40), now=NOW)
    assert tracks
    assert not any("Metalhead" in t.artist for t in tracks)
    assert any("SeedA" in t.artist for t in tracks)


def test_mix_hidden_artist_dropped(db, mix_env):
    _listen(db, "SeedA")
    _listen(db, "SeedB")
    db.add_discovery_feedback("u1", "hide_artist", "Rel of SeedA")
    db.add_discovery_feedback("u1", "hide_artist", "SeedB")
    tracks = tailored_mixes.compile_user_mix(db, MagicMock(), _mix(db, track_count=40), now=NOW)
    names = {clean_library_name(t.artist) for t in tracks}
    assert clean_library_name("Rel of SeedA") not in names
    assert clean_library_name("SeedB") not in names
    assert clean_library_name("Rel of SeedB") not in names  # SeedB never seeded


def test_mix_more_artist_becomes_seed(db, mix_env):
    _listen(db, "SeedA")
    db.add_discovery_feedback("u1", "more_artist", "Liked Act")
    tracks = tailored_mixes.compile_user_mix(db, MagicMock(), _mix(db, track_count=40, discovery_ratio=1.0), now=NOW)
    assert any(t.artist == "Rel of Liked Act" for t in tracks)


def test_radio_hidden_seed_still_builds(db, mix_env):
    _listen(db, "SeedA")
    db.add_discovery_feedback("u1", "hide_artist", "Radio Star")
    mix = _mix(db, mix_type="artist_radio", seed_artist="Radio Star", track_count=10, discovery_ratio=1.0)
    tracks = tailored_mixes.compile_user_mix(db, MagicMock(), mix, now=NOW)
    assert any(t.artist == "Radio Star" for t in tracks)


def test_feedback_never_creates_exclusion(db, monkeypatch):
    monkeypatch.setattr(discovery_feedback, "artist_genres", lambda *_a, **_k: [])
    db.add_discovery_feedback("u1", "hide_artist", "Bad Band")
    db.add_discovery_feedback("u1", "hide_genre", "Metal")
    filter_rows(db, load_feedback(db, "u1"), _rows())
    assert db.conn.execute("SELECT COUNT(*) FROM exclusions").fetchone()[0] == 0


def test_empty_view_is_falsy():
    assert not FeedbackView()


def test_audit_9_filter_rows_shares_genre_memo_and_mbid(db, monkeypatch):
    db.add_discovery_feedback("u1", "hide_genre", "Metal")
    calls: list[tuple[str, object]] = []

    def lookup(_db, name, mbid=None, library_only=False):
        calls.append((name, mbid))
        return ["Metal"] if name == "Bad Band" else ["Pop"]

    monkeypatch.setattr(discovery_feedback, "artist_genres", lookup)
    rows = [{"key": "a", "title": "A", "kind": "artists", "items": [
        {"id": "musicbrainz:artist:mb-1", "item_type": "artist", "artist": "Good Band"}]}]
    memo: dict[str, list[str]] = {}
    filter_rows(db, load_feedback(db, "u1"), rows, genre_memo=memo)
    filter_rows(db, load_feedback(db, "u1"), rows, genre_memo=memo)
    assert calls == [("Good Band", "mb-1")]


def test_audit_10_feedback_snapshot_patch_locked_and_library_only(db, monkeypatch):
    from trackseerr.api.routes import account

    for_me.save_snapshot(db, "u1", _rows(), now=NOW, meta={})
    db.add_discovery_feedback("u1", "hide_genre", "Metal")
    seen: dict[str, object] = {}

    class Recorder:
        def __enter__(self):
            seen["locked"] = True

        def __exit__(self, *a):
            seen["released"] = True

    monkeypatch.setattr(for_me, "_user_lock", lambda uid: Recorder())

    def lookup(_db, name, mbid=None, library_only=False):
        seen["library_only"] = library_only
        return []

    monkeypatch.setattr(discovery_feedback, "artist_genres", lookup)
    account._apply_feedback_to_snapshot(db, {"id": "u1"})
    assert seen == {"locked": True, "released": True, "library_only": True}
