"""Hidden gems engine: niche seeds, rare-overlap weighting, quality floor, never-heard filter, event log."""

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from trackseerr import hidden_gems as hg
from trackseerr import recommend as rec
from trackseerr.discovery_feedback import FeedbackView
from trackseerr.for_me import _RowCtx
from trackseerr.storage import Database
from trackseerr.storage_common import clean_library_name
from trackseerr.taste_profile import TasteProfile


@pytest.fixture
def db(tmp_path: Path):
    database = Database(str(tmp_path / "gems.db"))
    database.upsert_user("u1", "alice", "alice@example.com", is_admin=False)
    try:
        yield database
    finally:
        database.close()


def _profile(names):
    return TasteProfile(artists=tuple((n, 1.0) for n in names), genres=(("Shoegaze", 1.0),))


def _pick(name, listeners=500, total=50.0, seeds=("S0",), genres=("shoegaze",), mbid=None, fit=12.0):
    parts = rec.ScoreParts(similarity=total, genre_fit=fit, consensus=0.0, lane_penalty=0.0, total=total)
    return rec.Pick(name, mbid or f"mbid-{name}", None, None, None, tuple(seeds), tuple(genres), parts, listeners)


GOOD_GROUPS = [{"id": "rg1", "album_type": "album", "first_release_date": "2001-01-01"}]


@pytest.fixture
def world(monkeypatch):
    """Stub every outside call; the test sets ``w.picks`` / ``w.counts`` / ``w.groups``."""

    class W:
        picks: list = []
        counts: dict = {}
        groups: dict = {}
        library: set = set()
        score_kwargs: dict = {}

    w = W()
    monkeypatch.setattr(hg, "_cached_mbid", lambda db, name, mbid: f"mbid-{name}")
    monkeypatch.setattr(hg, "listener_counts", lambda db, mbids: {m: w.counts[m] for m in mbids if m in w.counts})

    def score(db, discovery, seeds, **kw):
        w.score_kwargs = {"seeds": list(seeds), **kw}
        gone = kw["drop"]({clean_library_name(p.name) for p in w.picks})
        return [p for p in w.picks if clean_library_name(p.name) not in gone]

    monkeypatch.setattr(hg.recommend, "score_candidates", score)
    monkeypatch.setattr(hg, "_cached_discography", lambda db, mbid: w.groups.get(mbid, GOOD_GROUPS))
    monkeypatch.setattr(hg, "_library_clean_names", lambda db, cleans, config=None: cleans & w.library)
    return w


def _ctx():
    return _RowCtx([("Shoegaze", 1.0)], FeedbackView(), None)


def _build(db, names=("S0", "S1", "S2", "S3", "S4", "S5"), view=None, seen=None, limit=30):
    return hg.build_gems(
        db, MagicMock(), "u1", _profile(names), view or FeedbackView(), _ctx(), seen_clean=seen if seen is not None else set(), limit=limit
    )


def _many(n, **kw):
    return [_pick(f"Gem {i}", **kw) for i in range(n)]


def test_niche_seeds_are_least_popular_half(db, world):
    names = [f"S{i}" for i in range(8)]
    world.counts = {f"mbid-S{i}": (i + 1) * 100 for i in range(8)}
    world.picks = _many(8)
    _build(db, names)
    assert [n for n, _w in world.score_kwargs["seeds"]] == ["S0", "S1", "S2", "S3"]


def test_niche_seed_fallback_when_few(db, world):
    names = [f"S{i}" for i in range(6)]
    world.counts = {"mbid-S0": 10, "mbid-S1": 20}  # only two known, so < 4 niche seeds
    world.picks = _many(8)
    _build(db, names)
    assert [n for n, _w in world.score_kwargs["seeds"]] == names


def test_rare_overlap_prefers_small_pairs(db, world):
    world.counts = {"mbid-S0": 200, "mbid-S1": 400_000}
    big = _pick("Via Big", listeners=5000, total=50.0, seeds=("S1",))
    small = _pick("Via Small", listeners=5000, total=50.0, seeds=("S0",))
    world.picks = [big, small, *[_pick(f"Pad {i}", listeners=5000, total=1.0, seeds=("S0",)) for i in range(6)]]
    names = [g["name"] for g in _build(db, ("S0", "S1"))]
    assert names.index("Via Small") < names.index("Via Big")
    assert world.score_kwargs["mode"] == "deeper" and world.score_kwargs["popularity"] is True
    assert world.score_kwargs["prepool"] == 300 and world.score_kwargs["limit"] == 120


def test_quality_floor_needs_album_and_genre(db, world):
    world.picks = _many(7) + [
        _pick("No Genre", genres=()),
        _pick("Singles Only"),
        _pick("No Dates"),
    ]
    world.groups = {
        "mbid-Singles Only": [{"id": "x", "album_type": "single", "first_release_date": "2001"}],
        "mbid-No Dates": [{"id": "y", "album_type": "album", "first_release_date": ""}],
    }
    names = {g["name"] for g in _build(db)}
    assert not names & {"No Genre", "Singles Only", "No Dates"}
    assert len(names) == 7


def test_never_heard_drops_listened_and_owned(db, world):
    db.insert_listen("u1", "Listened", "t", played_at="2020-01-01T00:00:00+00:00")
    db.replace_favorite_artists("u1", [{"name": "Faved"}])
    world.library = {clean_library_name("Owned")}
    world.picks = _many(7) + [_pick("Listened"), _pick("Faved"), _pick("Owned"), _pick("Hidden One"), _pick("Seen Before")]
    view = FeedbackView(hidden_artists=frozenset({clean_library_name("Hidden One")}))
    names = {g["name"] for g in _build(db, view=view, seen={clean_library_name("Seen Before")})}
    assert not names & {"Listened", "Faved", "Owned", "Hidden One", "Seen Before"}
    assert len(names) == 7
    excluded = world.score_kwargs["exclude"]
    assert clean_library_name("Listened") in excluded and clean_library_name("Faved") in excluded


def test_shown_three_times_untouched_is_rested(db, world):
    for _ in range(3):
        db.add_gem_event("u1", clean_library_name("Tired"), "shown")
    for _ in range(3):
        db.add_gem_event("u1", clean_library_name("Engaged"), "shown")
    db.add_gem_event("u1", clean_library_name("Engaged"), "opened")
    for _ in range(2):
        db.add_gem_event("u1", clean_library_name("Twice"), "shown")
    world.picks = _many(6) + [_pick("Tired"), _pick("Engaged"), _pick("Twice")]
    names = {g["name"] for g in _build(db)}
    assert "Tired" not in names and {"Engaged", "Twice"} <= names


def test_shown_events_recorded(db, world):
    world.picks = _many(8)
    gems = _build(db)
    counts = db.gem_event_counts("u1")
    assert len(gems) == 8
    assert all(counts[clean_library_name(g["name"])] == {"shown": 1} for g in gems)
    assert gems[0]["reason"].startswith("Hidden gem · shoegaze · like S0")


def test_too_few_gems_records_nothing(db, world):
    world.picks = _many(3)
    assert len(_build(db)) == 3
    assert db.gem_event_counts("u1") == {}


def test_listener_ceiling_relaxes_once(db, world):
    world.picks = _many(3, listeners=1000) + [_pick(f"Mid {i}", listeners=40_000) for i in range(4)] + [_pick("Huge", listeners=400_000)]
    names = {g["name"] for g in _build(db)}
    assert "Huge" not in names and len(names) == 7
    world.picks = [_pick(f"Mid {i}", listeners=100_000 + i) for i in range(8)]
    assert _build(db) == []


def test_gem_event_store_prunes_and_validates(db):
    db.add_gem_event("u1", "old", "shown")
    db.conn.execute("UPDATE user_gem_events SET created_at = datetime('now', '-200 days')")
    db.conn.commit()
    assert db.add_gem_event("u1", "new", "opened") is True
    assert db.gem_event_counts("u1") == {"new": {"opened": 1}}
    assert db.add_gem_event("u1", "  ", "shown") is False
    with pytest.raises(ValueError):
        db.add_gem_event("u1", "x", "bogus")
