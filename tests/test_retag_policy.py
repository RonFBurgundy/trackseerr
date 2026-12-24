"""Tests for the safe-retag classifier."""

from typing import Any, Optional

from trackseerr.retag_policy import classify_retag


def _d(field: str, current: Optional[str], proposed: Optional[str]) -> dict[str, Any]:
    return {"field": field, "current": current, "proposed": proposed}


def test_empty_is_none() -> None:
    assert classify_retag([], confirmed=True) == ("none", [])


def test_originaldate_only_is_safe() -> None:
    assert classify_retag([_d("originaldate", None, "2011-09-26")], confirmed=True) == ("safe", [])


def test_always_safe_fields() -> None:
    diffs = [_d(f, "a", "b") for f in ("genre", "artistsort", "albumartistsort", "albumsort", "id3_version")]
    assert classify_retag(diffs, confirmed=True)[0] == "safe"


def test_artist_feat_added_is_safe() -> None:
    assert classify_retag([_d("artist", "Jungle", "Jungle feat. Bas")], confirmed=True)[0] == "safe"


def test_artist_feat_removed_and_casing_safe() -> None:
    assert classify_retag([_d("artist", "Jungle feat. Bas", "jungle")], confirmed=True)[0] == "safe"


def test_artist_different_is_review() -> None:
    assert classify_retag([_d("artist", "Jungle", "Bonobo")], confirmed=True) == ("review", ["artist"])


def test_artist_empty_current_is_safe() -> None:
    assert classify_retag([_d("artist", None, "Bonobo")], confirmed=True)[0] == "safe"


def test_albumartist_casing_safe_other_review() -> None:
    assert classify_retag([_d("albumartist", "jungle", "Jungle")], confirmed=True)[0] == "safe"
    assert classify_retag([_d("albumartist", "Jungle", "Bonobo")], confirmed=True)[0] == "review"


def test_title_casing_safe() -> None:
    assert classify_retag([_d("title", "Call The Cops", "Call the Cops")], confirmed=True)[0] == "safe"


def test_title_feat_added_and_removed_safe() -> None:
    assert classify_retag([_d("title", "Song", "Song (feat. B)")], confirmed=True)[0] == "safe"
    assert classify_retag([_d("title", "Song (feat. B)", "Song")], confirmed=True)[0] == "safe"


def test_title_different_is_review() -> None:
    assert classify_retag([_d("title", "Song", "Other Thing")], confirmed=True) == ("review", ["title"])


def test_album_different_is_review() -> None:
    assert classify_retag([_d("album", "Discovery", "Homework")], confirmed=True)[0] == "review"


def test_totaltracks_change_is_edition() -> None:
    assert classify_retag([_d("totaltracks", "13", "15")], confirmed=True) == ("edition", ["totaltracks"])


def test_tracknumber_change_is_edition() -> None:
    assert classify_retag([_d("tracknumber", "4", "5")], confirmed=True) == ("edition", ["tracknumber"])


def test_tracknumber_empty_is_safe() -> None:
    assert classify_retag([_d("tracknumber", None, "5")], confirmed=True)[0] == "safe"


def test_disc_fields_edition() -> None:
    assert classify_retag([_d("discnumber", "1", "2"), _d("totaldiscs", "1", "2")], confirmed=True)[0] == "edition"


def test_trackid_change_is_edition_and_empty_safe() -> None:
    assert classify_retag([_d("musicbrainz_trackid", "a", "b")], confirmed=True)[0] == "edition"
    assert classify_retag([_d("musicbrainz_trackid", None, "b")], confirmed=True)[0] == "safe"


def test_album_ids_edition_artist_ids_review() -> None:
    assert classify_retag([_d("musicbrainz_albumid", "a", "b")], confirmed=True)[0] == "edition"
    assert classify_retag([_d("musicbrainz_releasegroupid", "a", "b")], confirmed=True)[0] == "edition"
    assert classify_retag([_d("musicbrainz_artistid", "a", "b")], confirmed=True)[0] == "review"
    assert classify_retag([_d("musicbrainz_albumartistid", "a", "b")], confirmed=True)[0] == "review"
    assert classify_retag([_d("musicbrainz_artistid", None, "b")], confirmed=True)[0] == "safe"


def test_date_year_match_safe_and_other_year_edition() -> None:
    assert classify_retag([_d("date", "2011", "2011-09-26")], confirmed=True)[0] == "safe"
    assert classify_retag([_d("date", "2011", "1999")], confirmed=True) == ("edition", ["date"])
    assert classify_retag([_d("date", None, "1999")], confirmed=True)[0] == "safe"


def test_unconfirmed_when_safe_but_not_confirmed() -> None:
    assert classify_retag([_d("originaldate", None, "2011")], confirmed=False) == ("unconfirmed", [])


def test_mixed_edition_and_review_is_edition() -> None:
    verdict, fields = classify_retag([_d("artist", "A", "B"), _d("tracknumber", "1", "2")], confirmed=True)
    assert verdict == "edition"
    assert fields == ["tracknumber"]


def test_unknown_field_is_review() -> None:
    assert classify_retag([_d("mystery", "a", "b")], confirmed=True) == ("review", ["mystery"])


def test_review_even_when_unconfirmed() -> None:
    assert classify_retag([_d("artist", "A", "B")], confirmed=False)[0] == "review"


def test_same_release_numbers_safe() -> None:
    diffs = [_d("tracknumber", "4", "5"), _d("totaltracks", "13", "15"), _d("discnumber", "1", "2"), _d("totaldiscs", "1", "2")]
    assert classify_retag(diffs, confirmed=True, same_release=True)[0] == "safe"


def test_same_release_trackid_safe() -> None:
    assert classify_retag([_d("musicbrainz_trackid", "a", "b"), _d("date", "2011", "1999")], confirmed=True, same_release=True)[0] == "safe"


def test_different_release_still_edition() -> None:
    assert classify_retag([_d("musicbrainz_albumid", "a", "b")], confirmed=True, same_release=True)[0] == "edition"
    assert classify_retag([_d("tracknumber", "4", "5")], confirmed=True)[0] == "edition"


def test_same_release_unconfirmed_stays_unconfirmed() -> None:
    assert classify_retag([_d("tracknumber", "4", "5")], confirmed=False, same_release=True) == ("unconfirmed", [])


def test_manual_retag_preview_unchanged() -> None:
    # same_release defaults to False, so the unflagged call keeps the old verdicts
    assert classify_retag([_d("tracknumber", "4", "5")], confirmed=True) == ("edition", ["tracknumber"])
