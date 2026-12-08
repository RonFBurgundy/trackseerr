"""Tests for reconcile_audio_file_to_track_explained reason codes and WEAK_REASONS."""

from trackseerr.track_matching import (
    MATCH_NONE,
    MATCH_STRONG,
    MATCH_WEAK,
    WEAK_REASONS,
    reconcile_audio_file_to_track_explained,
    reconcile_audio_file_to_track_scored,
)


CANDS = [
    {"id": "a", "disc_number": 1, "track_number": 1, "title": "Intro", "duration_seconds": 60.0},
    {"id": "b", "disc_number": 1, "track_number": 2, "title": "Around the World", "duration_seconds": 200.0},
    {"id": "c", "disc_number": 1, "track_number": 3, "title": "Harder Better", "duration_seconds": 224.0},
]


def test_weak_reasons_constant_covers_all_codes():
    expected = {
        "number_tie_duration",
        "number_tie_first",
        "title_duplicate",
        "title_tie_duration",
        "title_tie_first",
        "title_close",
        "title_close_tie_duration",
        "title_close_tie_first",
        "wanted_preferred",
    }
    assert set(WEAK_REASONS) == expected


def test_strong_has_no_reason():
    t, s, r = reconcile_audio_file_to_track_explained({"track_number": 2, "disc_number": 1, "title": ""}, CANDS)
    assert (t["id"], s, r) == ("b", MATCH_STRONG, None)

    t2, s2, r2 = reconcile_audio_file_to_track_explained({"track_number": None, "title": "Harder Better"}, CANDS)
    assert (t2["id"], s2, r2) == ("c", MATCH_STRONG, None)


def test_none_has_no_reason():
    assert reconcile_audio_file_to_track_explained({"track_number": 1, "title": "Intro"}, []) == (None, MATCH_NONE, None)
    assert reconcile_audio_file_to_track_explained({"track_number": None, "title": "Unrelated Song"}, CANDS) == (
        None,
        MATCH_NONE,
        None,
    )


def test_reason_number_tie_duration():
    cands = [
        {"id": "x", "disc_number": 1, "track_number": 1, "title": "One", "duration_seconds": 198.0},
        {"id": "y", "disc_number": 1, "track_number": 1, "title": "Two", "duration_seconds": 202.0},
    ]
    t, s, r = reconcile_audio_file_to_track_explained(
        {"track_number": 1, "disc_number": 1, "title": "??", "duration": 200.5}, cands
    )
    assert (t["id"], s, r) == ("y", MATCH_WEAK, "number_tie_duration")


def test_number_tie_one_close_duration_stays_weak():
    cands = [
        {"id": "x", "disc_number": 1, "track_number": 1, "title": "One", "duration_seconds": 100.0},
        {"id": "y", "disc_number": 1, "track_number": 1, "title": "Two", "duration_seconds": 200.0},
    ]
    t, s, r = reconcile_audio_file_to_track_explained(
        {"track_number": 1, "disc_number": 1, "title": "??", "duration": 201.0}, cands
    )
    assert (t["id"], s, r) == ("y", MATCH_WEAK, "number_tie_duration")


def test_reason_number_tie_first():
    cands = [
        {"id": "x", "disc_number": 1, "track_number": 1, "title": "One", "duration_seconds": 100.0},
        {"id": "y", "disc_number": 1, "track_number": 1, "title": "Two", "duration_seconds": 200.0},
    ]
    t, s, r = reconcile_audio_file_to_track_explained({"track_number": 1, "disc_number": 1, "title": "??"}, cands)
    assert (t["id"], s, r) == ("x", MATCH_WEAK, "number_tie_first")


def test_reason_title_duplicate():
    cands = [
        {"id": "p", "disc_number": 1, "track_number": 1, "title": "Aero", "duration_seconds": 212.0},
        {"id": "q", "disc_number": 1, "track_number": 2, "title": "Aero", "duration_seconds": 380.0},
    ]
    t, s, r = reconcile_audio_file_to_track_explained(
        {"track_number": None, "title": "Aero", "duration": 214.0}, cands
    )
    assert (t["id"], s, r) == ("p", MATCH_WEAK, "title_duplicate")


def test_title_tie_one_close_duration_is_strong():
    cands = [
        {"id": "p", "disc_number": 1, "track_number": 1, "title": "Aero", "duration_seconds": 212.0},
        {"id": "q", "disc_number": 1, "track_number": 2, "title": "Aero", "duration_seconds": 220.0},
    ]
    t, s, r = reconcile_audio_file_to_track_explained(
        {"track_number": None, "title": "Aero", "duration": 221.0}, cands
    )
    assert (t["id"], s, r) == ("q", MATCH_STRONG, None)


def test_reason_title_tie_duration():
    cands = [
        {"id": "p", "disc_number": 1, "track_number": 1, "title": "Aero", "duration_seconds": 219.0},
        {"id": "q", "disc_number": 1, "track_number": 2, "title": "Aero", "duration_seconds": 223.0},
    ]
    t, s, r = reconcile_audio_file_to_track_explained(
        {"track_number": None, "title": "Aero", "duration": 221.5}, cands
    )
    assert (t["id"], s, r) == ("q", MATCH_WEAK, "title_tie_duration")


def test_title_tie_first_picks_closest_length():
    cands = [
        {"id": "p", "disc_number": 1, "track_number": 1, "title": "Should've Said No", "duration_seconds": 224.0},
        {"id": "q", "disc_number": 1, "track_number": 2, "title": "Should've Said No", "duration_seconds": 246.0},
    ]
    t, s, r = reconcile_audio_file_to_track_explained(
        {"track_number": None, "title": "Should've Said No", "duration": 252.0}, cands
    )
    assert (t["id"], s, r) == ("q", MATCH_WEAK, "title_tie_first")


def test_punctuation_only_title_difference_is_strong():
    cands = [
        {"id": "llf", "disc_number": 1, "track_number": 1, "title": "Laugh, Love, Fuck", "duration_seconds": 180.0},
    ]
    t, s, r = reconcile_audio_file_to_track_explained(
        {"track_number": None, "title": "Laugh/Love/Fuck"}, cands
    )
    assert (t["id"], s, r) == ("llf", MATCH_STRONG, None)


def test_reason_title_tie_first():
    cands = [
        {"id": "p", "disc_number": 1, "track_number": 1, "title": "Aero", "duration_seconds": 212.0},
        {"id": "q", "disc_number": 1, "track_number": 2, "title": "Aero", "duration_seconds": 220.0},
    ]
    t, s, r = reconcile_audio_file_to_track_explained({"track_number": None, "title": "Aero"}, cands)
    assert (t["id"], s, r) == ("p", MATCH_WEAK, "title_tie_first")


def test_reason_title_close():
    cands = [
        {"id": "boc", "disc_number": 1, "track_number": 3, "title": "7 Screaming Diz Busters", "duration_seconds": 420.0},
    ]
    t, s, r = reconcile_audio_file_to_track_explained(
        {"track_number": 4, "disc_number": 1, "title": "7 Screaming Diz Buster"}, cands
    )
    assert (t["id"], s, r) == ("boc", MATCH_WEAK, "title_close")


def test_reason_title_close_tie_duration():
    cands = [
        {"id": "f1", "disc_number": 1, "track_number": 1, "title": "Around the Worl", "duration_seconds": 180.0},
        {"id": "f2", "disc_number": 1, "track_number": 2, "title": "Around the Worl", "duration_seconds": 200.0},
    ]
    t, s, r = reconcile_audio_file_to_track_explained(
        {"track_number": None, "title": "Around the World", "duration": 201.0}, cands
    )
    assert (t["id"], s, r) == ("f2", MATCH_WEAK, "title_close_tie_duration")


def test_reason_title_close_tie_first():
    cands = [
        {"id": "f1", "disc_number": 1, "track_number": 1, "title": "Around the Worl", "duration_seconds": 180.0},
        {"id": "f2", "disc_number": 1, "track_number": 2, "title": "Around the Worl", "duration_seconds": 200.0},
    ]
    t, s, r = reconcile_audio_file_to_track_explained({"track_number": None, "title": "Around the World"}, cands)
    assert (t["id"], s, r) == ("f1", MATCH_WEAK, "title_close_tie_first")


def test_scored_wrapper_unchanged():
    meta = {"track_number": 4, "disc_number": 1, "title": "7 Screaming Diz\u2010Busters"}
    cands = [{"id": "boc", "disc_number": 1, "track_number": 3, "title": "7 Screaming Diz Busters"}]
    t_exp, s_exp, _ = reconcile_audio_file_to_track_explained(meta, cands)
    t_sco, s_sco = reconcile_audio_file_to_track_scored(meta, cands)
    assert t_sco == t_exp and s_sco == s_exp
