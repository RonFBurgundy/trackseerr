"""Tests for shared Unicode folding in text_fold, clean_library_name, and norm_title."""

from trackseerr.lidarr_release import titles_match
from trackseerr.storage_common import clean_library_name
from trackseerr.text_fold import fold_text


def test_fold_vulgar_fraction() -> None:
    folded = fold_text("33⅓")
    assert "1/3" in folded
    assert clean_library_name("33⅓") == "33 13"


def test_fold_accents() -> None:
    assert fold_text("Beyoncé") == "Beyonce"
    assert fold_text("Ørsted") == "Orsted"
    assert fold_text("Æon") == "AEon"
    assert fold_text("Straße") == "Strasse"
    assert fold_text(None) == ""
    assert fold_text("") == ""


def test_fold_initialism() -> None:
    assert fold_text("A Whole Lot of B.S.") == "A Whole Lot of BS"
    assert fold_text("R.E.M.") == "REM"
    assert fold_text("U.S.A") == "USA"
    assert fold_text("E•N•D") == "END"


def test_fold_keeps_non_latin() -> None:
    assert fold_text("坂本龍一") == "坂本龍一"
    assert fold_text("방탄소년단") == "방탄소년단"
    assert fold_text("ガンダム") == "ガンダム"
    assert fold_text("Café") == "Cafe"
    assert fold_text("Ёлка") == "Елка"


def test_clean_library_name_fraction_forms_equal() -> None:
    expected = "war at 33 13"
    assert clean_library_name("War at 33⅓") == expected
    assert clean_library_name("War At 33 1,3") == expected
    assert clean_library_name("War At 33 1/3") == expected
    assert clean_library_name("War At 33 1\u20443") == expected
    assert clean_library_name("AC/DC") == "acdc"


def test_clean_library_name_apostrophe() -> None:
    assert clean_library_name("Don't") == "dont"
    assert clean_library_name("Don’t") == "dont"
    assert clean_library_name("Dont") == "dont"


def test_clean_library_name_accents() -> None:
    assert clean_library_name("Beyoncé") == clean_library_name("Beyonce") == "beyonce"
    assert clean_library_name("Ørsted") == clean_library_name("Orsted") == "orsted"


def test_norm_title_initialism() -> None:
    assert titles_match("Whole Lot of BS", "Whole Lot of B.S.")


def test_scripts_disjoint() -> None:
    from trackseerr.text_fold import scripts_disjoint

    assert scripts_disjoint("花園", "The Flower Garden")
    assert scripts_disjoint("Кино", "Kino")
    assert not scripts_disjoint("Ponyo", "Ponyo Flies")
    assert not scripts_disjoint("花園 (Live)", "The Flower Garden")
    assert not scripts_disjoint(None, "x")
    assert not scripts_disjoint("123", "abc")
