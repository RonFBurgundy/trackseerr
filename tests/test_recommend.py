"""Tests for the recommendation scorer (similarity, genre lane gate, consensus, modes)."""

from unittest.mock import MagicMock, patch

import pytest
import requests

from trackseerr import artist_fame as af
from trackseerr import recommend as rec
from trackseerr.discovery_feedback import FeedbackView
from trackseerr.similar_artists import SimilarArtist


def _sim(name, score=0.5, mbid=None):
    return SimilarArtist(name=name, mbid=mbid, score=score, source="listenbrainz")


class _World:
    """Fake similar-artist graph and genre table; counts genre lookups per name."""

    def __init__(self, similar, genres):
        self.similar = similar
        self.genres = genres
        self.genre_calls = []

    def similar_artists(self, db, discovery, name, **kw):
        found = self.similar.get(name, [])
        if isinstance(found, Exception):
            raise found
        return found

    def memo(self, memo, db, name, mbid=None, **kw):
        self.genre_calls.append(name)
        return self.genres.get(name, [])


def _run(world, seeds, **kw):
    with patch.object(rec, "similar_artists", side_effect=world.similar_artists), patch.object(
        rec, "memo_artist_genres", side_effect=world.memo
    ):
        return rec.score_candidates(MagicMock(), MagicMock(), seeds, **kw)


def _by_name(picks):
    return {p.name: p for p in picks}


def test_consensus_ranks_multi_seed_candidate_first():
    world = _World(
        {"A": [_sim("Shared", 0.5), _sim("Solo", 0.6)], "B": [_sim("Shared", 0.5)]},
        {"A": ["rock"], "B": ["rock"], "Shared": ["rock"], "Solo": ["rock"]},
    )
    picks = _run(world, [("A", 1.0), ("B", 1.0)])
    assert [p.name for p in picks][0] == "Shared"
    assert set(picks[0].seeds) == {"A", "B"}
    assert picks[0].parts.consensus == 8


def test_seed_weight_scales_similarity():
    world = _World(
        {"Heavy": [_sim("X", 0.5)], "Light": [_sim("Y", 0.5)]},
        {"Heavy": ["rock"], "Light": ["rock"], "X": ["rock"], "Y": ["rock"]},
    )
    picks = _by_name(_run(world, [("Heavy", 10.0), ("Light", 0.0)]))
    assert picks["X"].parts.similarity == pytest.approx(0.5 * 1.5 * 100)
    assert picks["Y"].parts.similarity == pytest.approx(0.5 * 0.5 * 100)


def test_more_like_seeds_capped_at_20_percent():
    names = [f"S{i}" for i in range(8)]
    world = _World({n: [_sim(f"c{n}")] for n in names + ["L1", "L2", "L3"]}, {})
    view = FeedbackView(more_artists=("L1", "L2", "L3"))
    seeds = [("L1", 9.0), ("L2", 8.0), ("L3", 7.0)] + [(n, 1.0) for n in names]
    picks = _run(world, seeds, view=view, limit=50)
    used = {s for p in picks for s in p.seeds}
    assert used == set(names) | {"L1", "L2"}
    assert "L3" not in used


def test_lane_gate_drops_off_genre_candidate():
    world = _World(
        {"A": [_sim("On"), _sim("Off")]},
        {"A": ["rock"], "On": ["rock"], "Off": ["jazz"]},
    )
    picks = _run(world, [("A", 1.0)], limit=2)
    assert [p.name for p in picks] == ["On"]


def test_no_genre_candidate_kept_with_penalty():
    world = _World({"A": [_sim("Mystery"), _sim("On")]}, {"A": ["rock"], "On": ["rock"]})
    picks = _by_name(_run(world, [("A", 1.0)], limit=2))
    assert picks["Mystery"].parts.lane_penalty == 15
    assert picks["On"].parts.lane_penalty == 0


def test_hidden_genre_dropped():
    world = _World({"A": [_sim("Metal"), _sim("Folk")]}, {"A": ["rock"], "Metal": ["rock", "Heavy-Metal"], "Folk": ["rock"]})
    view = FeedbackView(hidden_genres=frozenset({"heavy metal"}))
    picks = _run(world, [("A", 1.0)], view=view, limit=2)
    assert [p.name for p in picks] == ["Folk"]


def test_hidden_and_excluded_artists_dropped():
    world = _World(
        {"A": [_sim("Hidden"), _sim("Owned"), _sim("Seed B"), _sim("Keep")], "Seed B": []},
        {"A": ["rock"], "Keep": ["rock"], "Hidden": ["rock"], "Owned": ["rock"]},
    )
    view = FeedbackView(hidden_artists=frozenset({"hidden"}))
    picks = _run(world, [("A", 1.0), ("Seed B", 0.5)], view=view, exclude={"owned"}, limit=4)
    assert [p.name for p in picks] == ["Keep"]


def test_lane_gate_relaxes_when_starved():
    world = _World(
        {"A": [_sim("Off1"), _sim("Off2"), _sim("Off3")]},
        {"A": ["rock"], "Off1": ["jazz"], "Off2": ["jazz"], "Off3": ["jazz"]},
    )
    picks = _run(world, [("A", 1.0)], limit=4)
    assert len(picks) == 3
    assert all(p.parts.lane_penalty == 25 for p in picks)


def test_modes_reorder_same_pool():
    world = _World(
        {"A": [_sim("Close", 0.45), _sim("Deep", 0.35)], "B": []},
        {"A": ["rock", "indie"], "B": ["rock"], "Close": ["rock"], "Deep": ["rock", "indie"]},
    )
    seeds = [("A", 1.0)]
    close = _run(world, seeds, mode="close", limit=2)
    deeper = _run(world, seeds, mode="deeper", limit=2)
    assert close[0].name == "Close"
    assert deeper[0].name == "Deep"
    assert [p.name for p in close] != [p.name for p in deeper]


def test_genre_lookups_bounded():
    world = _World({"A": [_sim(f"c{i:03d}", 0.9 - i / 1000) for i in range(100)]}, {"A": ["rock"]})
    _run(world, [("A", 1.0)], limit=5)
    cand_calls = [n for n in world.genre_calls if n.startswith("c")]
    assert len(cand_calls) == 40


def test_prepool_caps_genre_lookups():
    world = _World({"A": [_sim(f"c{i:03d}", 0.9 - i / 1000) for i in range(100)]}, {"A": ["rock"]})
    _run(world, [("A", 1.0)], limit=50, prepool=12)
    assert len([n for n in world.genre_calls if n.startswith("c")]) == 12


def test_seed_failure_skipped():
    world = _World(
        {"Bad": requests.ConnectionError("down"), "Odd": ValueError("junk"), "Good": [_sim("Fine")]},
        {"Good": ["rock"], "Fine": ["rock"]},
    )
    picks = _run(world, [("Bad", 1.0), ("Odd", 1.0), ("Good", 1.0)])
    assert [p.name for p in picks] == ["Fine"]


def test_parts_sum_to_total():
    world = _World(
        {"A": [_sim("X", 0.7), _sim("Y", 0.4)], "B": [_sim("X", 0.5)]},
        {"A": ["rock"], "B": ["pop"], "X": ["rock", "pop"], "Y": []},
    )
    for mode in ("close", "balanced", "deeper"):
        for p in _run(world, [("A", 2.0), ("B", 1.0)], mode=mode, profile_genres=[("Rock", 3.0)], limit=5):
            parts = p.parts
            assert parts.total == pytest.approx(parts.similarity + parts.genre_fit + parts.consensus - parts.lane_penalty)


def test_family_overlap_passes_lane_gate():
    world = _World(
        {"A": [_sim("BadRel"), _sim("Jazzer")]},
        {"A": ["pop punk"], "BadRel": ["hardcore punk"], "Jazzer": ["jazz"]},
    )
    picks = _run(world, [("A", 1.0)], limit=2)
    assert [p.name for p in picks] == ["BadRel"]
    assert picks[0].parts.lane_penalty == 0


def test_family_only_scores_less_than_exact():
    world = _World(
        {"A": [_sim("Exact", 0.5), _sim("Family", 0.5)]},
        {"A": ["pop punk"], "Exact": ["pop punk"], "Family": ["hardcore punk"]},
    )
    picks = _by_name(_run(world, [("A", 1.0)], limit=2))
    assert picks["Exact"].parts.genre_fit == 12
    assert picks["Family"].parts.genre_fit == 6


def test_drop_applied_before_limit():
    names = [f"Owned{i}" for i in range(6)] + ["New1", "New2"]
    world = _World({"A": [_sim(n, 0.9 - i * 0.01) for i, n in enumerate(names)]}, {"A": ["rock"]})
    seen = []

    def drop(cleans):
        seen.append(set(cleans))
        return {c for c in cleans if c.startswith("owned")}

    picks = _run(world, [("A", 1.0)], limit=2, drop=drop)
    assert sorted(p.name for p in picks) == ["New1", "New2"]
    assert len(seen) == 1 and "new1" in seen[0]
    assert not any(n.startswith("Owned") for n in world.genre_calls)


def test_min_picks_controls_relax():
    world = _World(
        {"A": [_sim("Off1"), _sim("Off2"), _sim("Rock1")]},
        {"A": ["rock"], "Off1": ["jazz"], "Off2": ["jazz"], "Rock1": ["rock"]},
    )
    strict = _run(world, [("A", 1.0)], limit=100, min_picks=1)
    assert [p.name for p in strict] == ["Rock1"]
    relaxed = _run(world, [("A", 1.0)], limit=100)
    assert len(relaxed) == 3


def _run_typed(world, types, seeds, **kw):
    seen = []

    def kind(db, mbid, cache_only=False):
        seen.append(mbid)
        return types.get(mbid)

    with patch.object(rec, "artist_type", side_effect=kind):
        return _run(world, seeds, **kw), seen


def test_character_candidates_dropped():
    world = _World(
        {"Adventure Time": [_sim("BMO", 0.9, "m-bmo"), _sim("Real Band", 0.5, "m-real"), _sim("Cake the Cat", 0.8, "m-cake")]},
        {"Adventure Time": ["soundtrack"], "BMO": ["soundtrack"], "Real Band": ["soundtrack"], "Cake the Cat": ["soundtrack"]},
    )
    picks, seen = _run_typed(world, {"m-bmo": "character", "m-cake": "character", "m-real": "group"}, [("Adventure Time", 1.0)])
    assert [p.name for p in picks] == ["Real Band"]
    assert sorted(seen) == ["m-bmo", "m-cake", "m-real"]
    assert "BMO" not in world.genre_calls  # characters never reach the genre lookup


def _mb_rel(name, relation="member", mbid=None):
    return SimilarArtist(name=name, mbid=mbid, score=0.6, source="musicbrainz", relation=relation)


def _run_seed_type(world, seed_type, seeds, **kw):
    with patch.object(rec, "_cached_mbid", return_value="m-seed"), patch.object(
        rec, "artist_type", side_effect=lambda db, mbid, cache_only=False: seed_type if mbid == "m-seed" else None
    ):
        return _run(world, seeds, **kw)


def test_soundtrack_seed_drops_relation_candidates():
    similar = {"Adventure Time": [_mb_rel("Olivia Olson"), _mb_rel("Pendleton Ward", "collaboration"), _sim("Jack Stauber", 0.5)]}
    genres = {"Adventure Time": ["indie pop"], "Olivia Olson": ["indie pop"], "Pendleton Ward": ["indie pop"], "Jack Stauber": ["indie pop"]}
    other = _run_seed_type(_World(similar, genres), "other", [("Adventure Time", 1.0)])
    assert [p.name for p in other] == ["Jack Stauber"]
    # A seed with soundtrack genres (and an unknown type) is treated the same way.
    genres["Adventure Time"] = ["Television Music", "indie pop"]
    by_genre = _run_seed_type(_World(similar, genres), None, [("Adventure Time", 1.0)])
    assert [p.name for p in by_genre] == ["Jack Stauber"]


def test_soundtrack_seed_drops_genreless_listenbrainz_cast():
    similar = {"Adventure Time": [_sim("Voice Actor", 0.9), _sim("Real Band", 0.5)]}
    genres = {"Adventure Time": ["soundtrack"], "Real Band": ["soundtrack", "indie pop"]}
    picks = _run_seed_type(_World(similar, genres), "other", [("Adventure Time", 1.0)])
    assert [p.name for p in picks] == ["Real Band"]
    # For an ordinary seed a genreless candidate is only penalised, not dropped.
    genres["Adventure Time"] = ["rock"]
    kept = _run_seed_type(_World(similar, genres), "group", [("Adventure Time", 1.0)])
    assert "Voice Actor" in {p.name for p in kept}


def test_soundtrack_seed_does_not_relax_lane_gate():
    similar = {"Adventure Time": [_sim("Off Lane", 0.9)]}
    genres = {"Adventure Time": ["soundtrack"], "Off Lane": ["jazz"]}
    assert _run_seed_type(_World(similar, genres), "other", [("Adventure Time", 1.0)], limit=20) == []
    # A normal seed with the same data still relaxes the gate.
    genres["Adventure Time"] = ["rock"]
    assert [p.name for p in _run_seed_type(_World(similar, genres), "group", [("Adventure Time", 1.0)], limit=20)] == ["Off Lane"]


def test_person_seed_keeps_relation_candidates():
    similar = {"Singer": [_mb_rel("Bandmate"), _sim("Other", 0.5)]}
    genres = {"Singer": ["rock"], "Bandmate": ["rock"], "Other": ["rock"]}
    picks = _run_seed_type(_World(similar, genres), "person", [("Singer", 1.0)])
    assert {p.name for p in picks} == {"Bandmate", "Other"}


def test_unknown_type_kept():
    world = _World(
        {"A": [_sim("NoMbid", 0.9), _sim("Untyped", 0.8, "m-u")]},
        {"A": ["rock"], "NoMbid": ["rock"], "Untyped": ["rock"]},
    )
    picks, seen = _run_typed(world, {}, [("A", 1.0)])
    assert {p.name for p in picks} == {"NoMbid", "Untyped"}
    assert seen == ["m-u"]  # candidates without an MBID cost no lookup


def test_cache_only_skips_type_lookup():
    world = _World({"A": [_sim("X", 0.9, "m-x")]}, {"A": ["rock"], "X": ["rock"]})
    picks, seen = _run_typed(world, {"m-x": "character"}, [("A", 1.0)], cache_only=True)
    assert [p.name for p in picks] == ["X"] and seen == []


def _pop_world():
    return _World(
        {"A": [_sim("Famous", 0.5, mbid="m-famous"), _sim("Obscure", 0.5, mbid="m-obscure"), _sim("Middle", 0.5, mbid="m-mid")]},
        {"A": ["rock"], "Famous": ["rock"], "Obscure": ["rock"], "Middle": ["rock"]},
    )


def _run_pop(world, counts, **kw):
    with patch.object(rec, "listener_counts", return_value=counts):
        return _by_name(_run(world, [("A", 1.0)], popularity=True, **kw))


def test_popularity_penalty_lowers_famous_artist():
    counts = {"m-famous": 5_000_000, "m-obscure": 300, "m-mid": 20_000}
    picks = _run_pop(_pop_world(), counts)
    assert picks["Famous"].parts.popularity_penalty > 0
    assert picks["Obscure"].parts.popularity_penalty == 0
    assert picks["Obscure"].parts.novelty > picks["Famous"].parts.novelty
    assert picks["Obscure"].parts.total > picks["Famous"].parts.total
    assert picks["Famous"].listeners == 5_000_000


def test_unknown_listeners_neutral():
    counts = {"m-famous": 5_000_000, "m-obscure": 300}  # "Middle" has no count
    picks = _run_pop(_pop_world(), counts)
    assert picks["Middle"].listeners is None
    assert picks["Middle"].parts.popularity_penalty == 0


def test_parts_sum_with_popularity():
    counts = {"m-famous": 5_000_000, "m-obscure": 300, "m-mid": 20_000}
    for mode in ("close", "balanced", "deeper"):
        for p in _run_pop(_pop_world(), counts, mode=mode).values():
            parts = p.parts
            assert parts.total == pytest.approx(
                parts.similarity + parts.genre_fit + parts.consensus - parts.lane_penalty + parts.novelty - parts.popularity_penalty
            )


def test_popularity_off_by_default_never_looks_up_listeners():
    with patch.object(rec, "listener_counts") as lookup:
        picks = _run(_pop_world(), [("A", 1.0)])
    lookup.assert_not_called()
    assert all(p.parts.novelty == 0 and p.listeners is None for p in picks)


def _graph(monkeypatch, parents):
    from trackseerr import artist_genres as ag

    monkeypatch.setattr(ag, "_parents", None)
    monkeypatch.setattr(ag, "_children", {})
    monkeypatch.setattr(ag, "_neighbour_cache", {})
    ag._set_graph(parents)


def test_adjacent_genre_passes_lane_gate(monkeypatch):
    _graph(monkeypatch, {"alpha wave": ["base"], "beta wave": ["base"]})
    world = _World(
        {"A": [_sim("Near"), _sim("Far")]},
        {"A": ["alpha wave"], "Near": ["beta wave"], "Far": ["zzz"]},
    )
    picks = _run(world, [("A", 1.0)], limit=2)
    assert [p.name for p in picks] == ["Near"]
    assert picks[0].parts.lane_penalty == 0
    assert picks[0].parts.genre_fit == 4


def test_adjacent_scores_below_family(monkeypatch):
    _graph(monkeypatch, {"alpha wave": ["base"], "beta wave": ["base"]})
    world = _World(
        {"A": [_sim("Exact", 0.5), _sim("Family", 0.5), _sim("Adjacent", 0.5)], "B": []},
        {"A": ["pop punk", "alpha wave"], "Exact": ["pop punk"], "Family": ["hardcore punk"], "Adjacent": ["beta wave"]},
    )
    picks = _by_name(_run(world, [("A", 1.0)], limit=3))
    assert picks["Exact"].parts.genre_fit == 12
    assert picks["Family"].parts.genre_fit == 6
    assert picks["Adjacent"].parts.genre_fit == 4
    for p in picks.values():
        assert p.parts.total == pytest.approx(p.parts.similarity + p.parts.genre_fit + p.parts.consensus - p.parts.lane_penalty)


def test_soundtrack_check_is_cache_only():
    flags: list[bool] = []

    def kind(db, mbid, cache_only=False):
        flags.append(cache_only)
        return None

    ctx = rec._Ctx(db=object(), view=None, mode=(0.0, 0.0, 0.0), profile_keys=set(), genre_memo={})
    with patch.object(rec, "_cached_mbid", return_value="m-seed"), patch.object(
        rec, "artist_type", side_effect=kind
    ), patch.object(rec._Ctx, "genres", return_value=[]):
        assert ctx.is_soundtrack_seed("Adventure Time") is False
    assert flags == [True]


def test_cf_bonus_in_parts():
    world = _World(
        {"A": [_sim("Liked", 0.5), _sim("Plain", 0.5)]},
        {"A": ["rock"], "Liked": ["rock"], "Plain": ["rock"]},
    )
    strengths = rec.cf_artist_strengths(["Liked", "Liked", "Elsewhere"])
    assert strengths == {"liked": 1.0, "elsewhere": 0.5}
    picks = _by_name(_run(world, [("A", 1.0)], limit=2, cf_artists=strengths))
    assert picks["Liked"].parts.cf == pytest.approx(15.0)
    assert picks["Plain"].parts.cf == 0.0
    for p in picks.values():
        parts = p.parts
        assert parts.total == pytest.approx(
            parts.similarity + parts.genre_fit + parts.consensus - parts.lane_penalty + parts.cf
        )
    assert [p.name for p in _run(world, [("A", 1.0)], limit=2, cf_artists=strengths)][0] == "Liked"


def _base_world():
    return _World(
        {"A": [_sim("Near", 0.5), _sim("Far", 0.5)], "Fave": [_sim("Near")], "hated": [_sim("Near")]},
        {"A": ["rock"], "Near": ["rock"], "Far": ["rock"], "Fave": ["rock"], "hated": ["rock"]},
    )


def test_more_like_lifts_similar_artists():
    world = _base_world()
    plain = _by_name(_run(world, [("A", 1.0)], limit=4))
    view = FeedbackView(more_artists=("Fave",))
    lifted = _by_name(_run(world, [("A", 1.0)], view=view, limit=4))
    assert plain["Near"].parts.feedback == 0
    assert lifted["Near"].parts.feedback == 8 and lifted["Far"].parts.feedback == 0
    assert lifted["Near"].parts.total == plain["Near"].parts.total + 8
    # genre route: two liked artists sharing the candidate's genre add 4
    world.genres["Fave2"] = ["rock"]
    both = _by_name(_run(world, [("A", 1.0)], view=FeedbackView(more_artists=("Fave", "Fave2")), limit=4))
    assert both["Far"].parts.feedback == 4


def test_hidden_lowers_similar_artists():
    world = _base_world()
    view = FeedbackView(hidden_artists=frozenset({"hated"}))
    picks = _by_name(_run(world, [("A", 1.0)], view=view, limit=4))
    assert picks["Near"].parts.feedback == -10 and picks["Far"].parts.feedback == 0
    assert picks["Near"].parts.total < picks["Far"].parts.total
    world.genres["fave"] = ["rock"]
    both = _by_name(_run(world, [("A", 1.0)], view=FeedbackView(hidden_artists=frozenset({"hated", "fave"})), limit=4))
    assert both["Far"].parts.feedback == -5


def test_feedback_cache_only():
    world = _base_world()
    calls = []
    real = world.similar_artists

    def spy(db, discovery, name, **kw):
        calls.append((name, discovery, kw.get("cache_only")))
        return real(db, discovery, name, **kw)

    world.similar_artists = spy
    _run(world, [("A", 1.0)], view=FeedbackView(more_artists=("Fave",), hidden_artists=frozenset({"hated"})), limit=4)
    feedback_calls = [c for c in calls if c[0] in ("Fave", "hated")]
    assert len(feedback_calls) == 2
    assert all(discovery is None and cache_only is True for _n, discovery, cache_only in feedback_calls)


def test_fresh_bonus_first_day():
    world = _base_world()
    picks = _by_name(_run(world, [("A", 1.0)], fresh_keys={"near"}, limit=4))
    assert picks["Near"].parts.fresh == 3 and picks["Far"].parts.fresh == 0
    assert picks["Near"].parts.total == pytest.approx(
        picks["Near"].parts.similarity + picks["Near"].parts.genre_fit + picks["Near"].parts.consensus + 3
    )


def _fpick(name, close, deeper_total=None):
    parts = rec.ScoreParts(similarity=close, genre_fit=0.0, consensus=0.0, lane_penalty=0.0, total=close)
    return rec.Pick(name, f"m-{name}", None, None, None, (), (), parts)


def _both(n, close, deeper):
    closes = [_fpick(f"P{i:02d}", close(i)) for i in range(n)]
    deepers = [_fpick(f"P{i:02d}", deeper(i)) for i in range(n)]
    return closes, deepers


def test_feed_order_starts_close():
    closes, deepers = _both(40, lambda i: 100 - i, lambda i: i)
    out = rec.feed_order(closes, deepers)
    assert [p.name for p in out[:10]] == [f"P{i:02d}" for i in range(10)]
    assert len(out) == 40


def test_feed_order_drifts_deeper():
    closes, deepers = _both(60, lambda i: 100 - i, lambda i: i)
    out = [int(p.name[1:]) for p in rec.feed_order(closes, deepers)]
    first_deep = next(pos for pos, idx in enumerate(out, start=1) if idx >= 50)
    assert 10 < first_deep <= 36  # the first deeper pick leaves the close favourites behind inside the blend
    assert all(idx < 20 for idx in out[:20] if idx < 50)  # until then the close order holds
    tail = out[36:]
    assert min(tail[:5]) >= 45  # past 36 the deeper order leads


def test_feed_order_every_sixth_close():
    closes, deepers = _both(60, lambda i: 100 - i, lambda i: i)
    out = [int(p.name[1:]) for p in rec.feed_order(closes, deepers)]
    remaining = set(range(60))
    for pos, idx in enumerate(out, start=1):
        if pos >= 12 and (pos - 12) % 6 == 0:
            assert idx == min(remaining)  # best remaining close pick
        remaining.discard(idx)


def test_feedback_sets_computed_once_per_build():
    world = _base_world()
    calls = []
    real = world.similar_artists

    def spy(db, discovery, name, **kw):
        calls.append(name)
        return real(db, discovery, name, **kw)

    world.similar_artists = spy
    holder: dict = {}
    view = FeedbackView(more_artists=("Fave",), hidden_artists=frozenset({"hated"}))
    _run(world, [("A", 1.0)], view=view, limit=4, feedback_sets=holder)
    _run(world, [("A", 1.0)], view=view, limit=4, feedback_sets=holder)
    assert [c for c in calls if c in ("Fave", "hated")] == ["Fave", "hated"]
    assert "sets" in holder


def test_popularity_penalty_uses_fame():
    # Few ListenBrainz users but a huge Wikipedia footprint: still penalised as famous.
    counts = {"m-famous": 300, "m-obscure": 300, "m-mid": 300}
    with patch.object(rec, "fame_of", return_value={
        "m-famous": af.Fame(300, 90, af.score_of(300, 90)),
        "m-obscure": af.Fame(300, 1, af.score_of(300, 1)),
        "m-mid": af.Fame(300, 3, af.score_of(300, 3)),
    }):
        picks = _run_pop(_pop_world(), counts)
    assert picks["Famous"].parts.popularity_penalty > 0
    assert picks["Famous"].parts.total < picks["Obscure"].parts.total
    assert picks["Famous"].wiki_langs == 90 and picks["Famous"].listeners == 300
