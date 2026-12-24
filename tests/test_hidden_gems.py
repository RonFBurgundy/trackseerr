"""Hidden gems engine: niche seeds, rare-overlap weighting, quality floor, never-heard filter, event log."""

import dataclasses
import datetime
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from trackseerr import hidden_gems as hg
from trackseerr import recommend as rec
from trackseerr.discovery_feedback import FeedbackView
from trackseerr.for_me import _RowCtx
from trackseerr.listenbrainz_neighbours import NeighbourArtist
from trackseerr.similar_artists import SimilarArtist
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
        calls: list = []
        second: list = []
        neighbours: list = []
        genres: dict = {}

    w = W()
    w.calls = []
    monkeypatch.setattr(hg, "_cached_mbid", lambda db, name, mbid: f"mbid-{name}")
    monkeypatch.setattr(hg, "listener_counts", lambda db, mbids: {m: w.counts[m] for m in mbids if m in w.counts})

    def score(db, discovery, seeds, **kw):
        w.calls.append({"seeds": list(seeds), **kw})
        if len(w.calls) == 1:
            w.score_kwargs = w.calls[0]
        source = w.picks if len(w.calls) == 1 else w.second
        gone = kw["drop"]({clean_library_name(p.name) for p in source}) | set(kw["exclude"])
        return [p for p in source if clean_library_name(p.name) not in gone]

    monkeypatch.setattr(hg.recommend, "score_candidates", score)
    monkeypatch.setattr(hg, "memo_artist_genres", lambda memo, db, name, mbid=None, library_only=False: w.genres.get(name, ["shoegaze"]))
    monkeypatch.setattr(hg, "neighbour_artists", lambda db, user_id: w.neighbours)
    monkeypatch.setattr(hg, "_cached_discography", lambda db, mbid: w.groups.get(mbid, GOOD_GROUPS))
    monkeypatch.setattr(hg, "_library_clean_names", lambda db, cleans, config=None: cleans & w.library)
    return w


def _ctx(genres=(("Shoegaze", 1.0),)):
    return _RowCtx(list(genres), FeedbackView(), None)


def _build(db, names=("S0", "S1", "S2", "S3", "S4", "S5"), view=None, seen=None, limit=30, genres=(("Shoegaze", 1.0),)):
    return hg.build_gems(
        db, MagicMock(), "u1", _profile(names), view or FeedbackView(), _ctx(genres), seen_clean=seen if seen is not None else set(), limit=limit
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


def test_build_no_longer_records_shown(db, world):
    world.picks = _many(8)
    gems = _build(db)
    assert len(gems) == 8
    assert db.gem_event_counts("u1") == {}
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
    db._gem_pruned_at.clear()  # the hourly prune throttle
    assert db.add_gem_event("u1", "new", "opened") is True
    assert db.gem_event_counts("u1") == {"new": {"opened": 1}}
    assert db.add_gem_event("u1", "  ", "shown") is False
    with pytest.raises(ValueError):
        db.add_gem_event("u1", "x", "bogus")


def _nbr(name, score=5.0, n=3):
    return NeighbourArtist(name, f"mbid-{name}", score, ("neighbour",) * n)


def test_shown_recorded_once_per_day(db):
    assert db.add_gem_shown("u1", "k") is True
    assert db.add_gem_shown("u1", "k") is False
    db.conn.execute("UPDATE user_gem_events SET created_at = datetime('now', '-25 hours')")
    db.conn.commit()
    assert db.add_gem_shown("u1", "k") is True
    assert db.gem_event_counts("u1")["k"] == {"shown": 2}


def test_gem_of_gem_lane_gated_to_original_seeds(db, world):
    world.picks = _many(8)
    world.second = [_pick("Deep In Lane", seeds=("Gem 0",)), _pick("Off Lane", genres=("polka",), seeds=("Gem 0",))]
    names = {g["name"] for g in _build(db)}
    assert "Deep In Lane" in names and "Off Lane" not in names
    second = world.calls[1]
    assert [n for n, _w in second["seeds"]] == [f"Gem {i}" for i in range(8)]
    assert second["prepool"] == 150 and second["limit"] == 40 and second["mode"] == "deeper"


def test_gem_of_gem_reason(db, world):
    world.picks = _many(8)
    world.second = [_pick("Deep In Lane", seeds=("Gem 3",))]
    gems = {g["name"]: g for g in _build(db)}
    assert gems["Deep In Lane"]["reason"] == "Via Gem 3 · shoegaze"


def test_new_and_small_slots(db, world):
    year = datetime.date.today().year
    world.picks = [_pick(f"Old {i}", total=90.0 - i) for i in range(10)] + [_pick(f"Fresh {i}", total=5.0 - i * 0.1) for i in range(6)]
    for i in range(6):
        world.groups[f"mbid-Fresh {i}"] = [{"id": "r", "album_type": "album", "first_release_date": f"{year}-01-01"}]
    for i in range(10):
        world.groups[f"mbid-Old {i}"] = [{"id": "r", "album_type": "album", "first_release_date": "1999-01-01"}]
    gems = _build(db, limit=8)
    fresh = [g for g in gems if g["name"].startswith("Fresh")]
    assert len(gems) == 8 and len(fresh) == 4
    assert all(g["reason"] == "New · shoegaze · like S0" for g in fresh)


def test_wildcard_adjacent_not_in_profile(db, world):
    world.picks = _many(10) + [_pick("Wild", genres=("jangle pop",), seeds=("S0", "S1"), total=1.0)]
    gems = _build(db)
    assert gems[4]["name"] == "Wild"
    assert gems[4]["reason"] == "Wildcard · near Shoegaze"
    assert [g["name"] for g in gems].count("Wild") == 1


def test_wildcard_needs_two_seeds(db, world):
    world.picks = _many(10) + [_pick("Wild", genres=("jangle pop",), seeds=("S0",), total=1.0)]
    gems = _build(db)
    assert not any(g["reason"].startswith("Wildcard") for g in gems)
    world.picks = _many(10) + [_pick("InProfile", genres=("shoegaze",), seeds=("S0", "S1"), total=1.0)]
    assert not any(g["reason"].startswith("Wildcard") for g in _build(db))


def test_neighbour_gems_included_without_usernames(db, world):
    world.picks = _many(8)
    world.neighbours = [_nbr("Nbr A", 5.0, 3), _nbr("Nbr Big", 4.0), _nbr("Nbr Offlane", 3.0)]
    world.counts = {"mbid-Nbr A": 800, "mbid-Nbr Big": 900_000, "mbid-Nbr Offlane": 700}
    world.genres = {"Nbr Offlane": ["polka"]}
    gems = {g["name"]: g for g in _build(db)}
    assert gems["Nbr A"]["reason"] == "Loved by 3 listeners like you"
    assert "Nbr Big" not in gems and "Nbr Offlane" not in gems
    assert "neighbour" not in " ".join(str(v) for v in gems["Nbr A"].values()).lower()


def test_sources_interleaved(db, world):
    world.picks = _many(12)
    world.neighbours = [_nbr(f"Nbr {i}", 5.0 - i * 0.1) for i in range(5)]
    world.counts = {f"mbid-Nbr {i}": 500 for i in range(5)}
    gems = _build(db)
    kinds = ["n" if g["reason"].startswith("Loved by") else "f" for g in gems]
    assert kinds.count("n") == 5
    for i in range(8 - 2):
        assert len(set(kinds[i : i + 3])) > 1


def test_opened_gem_neighbours_boosted(db, world):
    world.picks = _many(8)
    db.add_gem_event("u1", "old fave", "requested")
    db.add_gem_event("u1", "opened one", "opened")
    db.add_gem_event("u1", "shown only", "shown")
    db.add_gem_event("u1", "hid it", "hidden")
    _build(db)
    seeds = dict(world.calls[0]["seeds"])
    assert seeds["opened one"] == hg.LEARNED_SEED_WEIGHT and seeds["old fave"] == hg.LEARNED_SEED_WEIGHT
    assert "shown only" not in seeds and "hid it" not in seeds
    assert "opened one" not in world.calls[0]["exclude"]  # opened gems stay eligible


def test_hidden_gem_neighbours_dampened(db, world, monkeypatch):
    world.picks = [_pick("Near Hidden", total=60.0), _pick("Far Away", total=55.0)] + _many(6, total=10.0)
    base = [g["name"] for g in _build(db)]
    assert base[0] == "Near Hidden"
    db.add_gem_event("u1", "hated", "hidden")
    seen: list = []

    def fake_similar(db_, disc, name, mbid=None, limit=20, config=None, cache_only=False):
        seen.append((name, cache_only))
        return [SimilarArtist(name="Near Hidden", mbid="x", score=1.0, source="lb")]

    monkeypatch.setattr(hg, "similar_artists", fake_similar)
    world.calls.clear()
    after = [g["name"] for g in _build(db)]
    assert seen == [("hated", True)]
    assert after.index("Near Hidden") > base.index("Near Hidden")


def test_requested_gem_dropped(db, world):
    world.picks = _many(8)
    db.add_gem_event("u1", clean_library_name("Gem 0"), "requested")
    db.add_gem_event("u1", clean_library_name("Gem 1"), "opened")
    names = {g["name"] for g in _build(db)}
    assert "Gem 0" not in names and "Gem 1" in names


def test_prune_scoped_to_user(db):
    db.upsert_user("u2", "bob", "bob@example.com", is_admin=False)
    db.add_gem_event("u2", "old", "shown")
    db.add_gem_event("u1", "old", "shown")
    db.conn.execute("UPDATE user_gem_events SET created_at = datetime('now', '-200 days')")
    db.conn.commit()
    db._gem_pruned_at.clear()
    db.add_gem_event("u1", "new", "opened")
    assert db.gem_event_counts("u1") == {"new": {"opened": 1}}
    assert db.gem_event_counts("u2") == {"old": {"shown": 1}}


def test_prune_throttled(db):
    db.add_gem_event("u1", "a", "shown")
    db.conn.execute("UPDATE user_gem_events SET created_at = datetime('now', '-200 days')")
    db.conn.commit()
    db.add_gem_event("u1", "b", "opened")  # throttled: the first call already pruned within the hour
    assert db.gem_event_counts("u1") == {"a": {"shown": 1}, "b": {"opened": 1}}


def test_played_is_not_a_learned_signal():
    assert "played" not in hg._POSITIVE_EVENTS


def test_famous_by_wikipedia_never_a_gem(db, world):
    famous = _pick("Famous Rapper", listeners=3_000)
    famous = dataclasses.replace(famous, wiki_langs=30)
    quiet = _many(8, listeners=1000)
    world.picks = quiet + [famous]
    names = {g["name"] for g in _build(db)}
    assert "Famous Rapper" not in names and len(names) == 8
