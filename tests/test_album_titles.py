"""Tests for album-specific title cleaning and comparison rules."""

from __future__ import annotations

import pytest

from trackseerr.album_titles import (
    album_titles_match,
    clean_new_album_title,
    is_placeholder_album_title,
    is_placeholder_track_title,
    strip_album_junk,
    strip_edition,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("The E•N•D (2009)", "The E•N•D"),
        (
            "Legend – The Best Of Bob Marley & The Wailers (1984)",
            "Legend – The Best Of Bob Marley & The Wailers",
        ),
        ("Long Jacket - Single (2026)", "Long Jacket"),
        ("Long Jacket - EP", "Long Jacket"),
        ("Long Jacket (Single)", "Long Jacket"),
        ("Long Jacket (EP)", "Long Jacket"),
        ("Those Were the Days (Disc 2)", "Those Were the Days"),
        ("Those Were the Days (CD 1)", "Those Were the Days"),
        ("Those Were the Days [Disc 3]", "Those Were the Days"),
        ("In the Dark [2013 Remaster] (1987)", "In the Dark"),
        ("Disraeli Gears (2013 SHM-SACD) (1967)", "Disraeli Gears"),
        ("Kind of Blue (24bit)", "Kind of Blue"),
        ("Kind of Blue [FLAC]", "Kind of Blue"),
        ("Kind of Blue (Vinyl Rip)", "Kind of Blue"),
        ("Synchronicity [1983]", "Synchronicity"),
        # Negatives
        ("1984", "1984"),
        ("(1984)", "(1984)"),
        ("Live at Wembley (Live)", "Live at Wembley (Live)"),
        ("Disc Jockey", "Disc Jockey"),
        ("Single Ladies", "Single Ladies"),
        ("Blink-182 (Deluxe)", "Blink-182 (Deluxe)"),
        ("[FLAC] Kind of Blue", "[FLAC] Kind of Blue"),
        ("Kind of [FLAC] Blue", "Kind of [FLAC] Blue"),
    ],
)
def test_strip_album_junk(raw: str, expected: str) -> None:
    assert strip_album_junk(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Life After Death (2014 Remastered Edition)", "Life After Death"),
        ("ATLiens (25th Anniversary Deluxe Edition)", "ATLiens"),
        ("Pet Sounds (UDSACD)", "Pet Sounds"),
        ("Hotel California (Hi-Res Version)", "Hotel California"),
        ("Who's Next (Deluxe Edition)", "Who's Next"),
        ("Ramones - 40th Anniversary Deluxe Edition (Remastered)", "Ramones"),
        ("Girls, Girls, Girls (40th Anniversary Remastered)", "Girls, Girls, Girls"),
        ("Sign O' The Times (Super Deluxe)", "Sign O' The Times"),
        ("Ready to Die (The Remaster; 2015 Remaster)", "Ready to Die"),
        ("The Dock of the Bay (Mono)", "The Dock of the Bay"),
        # Unchanged
        ("Carry Me Home (Koven Remix)", "Carry Me Home (Koven Remix)"),
        ("Throwing Copper (German)", "Throwing Copper (German)"),
        (
            "The Harder They Come (Original Motion Picture Soundtrack)",
            "The Harder They Come (Original Motion Picture Soundtrack)",
        ),
        ("Deluxe", "Deluxe"),
    ],
)
def test_strip_edition(raw: str, expected: str) -> None:
    assert strip_edition(raw) == expected


def test_album_titles_match_ignores_edition() -> None:
    assert album_titles_match("Life After Death", "Life After Death (2014 Remastered Edition)")
    assert not album_titles_match("Carry Me Home (Koven Remix)", "Carry Me Home (Kloset remix)")


def test_album_titles_match() -> None:
    assert album_titles_match("The E•N•D (2009)", "The E.N.D.")
    assert album_titles_match("Long Jacket - Single (2026)", "Long Jacket")
    assert album_titles_match("Blink-182 (Deluxe)", "Blink-182")
    assert album_titles_match("In the Dark [2013 Remaster] (1987)", "In the Dark")
    assert album_titles_match("Disraeli Gears (2013 SHM-SACD) (1967)", "Disraeli Gears")
    assert album_titles_match("Those Were the Days (Disc 2)", "Those Were the Days")
    assert album_titles_match("Stop Space Return Remixes, Pt. 2", "Stop Space Return Remixes, Part 2")
    assert album_titles_match("Greatest Hits, Vol. 1", "Greatest Hits, Volume 1")
    assert album_titles_match("Greatest Hits, Vol. II", "Greatest Hits, Volume II")
    assert album_titles_match("Love$ick (RMX)", "Lovesick (Remix)")
    assert not album_titles_match("Live at Wembley (Live)", "Live at Wembley")


def test_clean_new_album_title() -> None:
    assert clean_new_album_title("The E•N•D (2009)", 2009) == "The E•N•D"
    assert clean_new_album_title("1999 (1999)", 1999) == "1999"
    assert clean_new_album_title("Abbey Road (1970)", 1969) == "Abbey Road (1970)"
    assert clean_new_album_title("Long Jacket - Single (2026)", 2026) == "Long Jacket"
    assert clean_new_album_title("Long Jacket - EP", None) == "Long Jacket"
    assert (
        clean_new_album_title("In the Dark [2013 Remaster] (1987)", 1987)
        == "In the Dark [2013 Remaster]"
    )
    assert clean_new_album_title("1999", 1999) == "1999"
    assert clean_new_album_title("(1999)", 1999) == "(1999)"


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Unknown Album", True),
        ("unknown album (2001)", True),
        ("Unknown", True),
        ("", True),
        (None, True),
        ("Unknown Pleasures", False),
    ],
)
def test_is_placeholder_album_title(title: object, expected: bool) -> None:
    assert is_placeholder_album_title(title) is expected


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Track 2", True),
        ("track 12", True),
        ("Untitled", True),
        ("[untitled]", True),
        ("Unknown Track", True),
        ("[unknown]", True),
        ("", True),
        (None, True),
        ("Track Star", False),
        ("Back on Track", False),
        ("Prologue", False),
        ("2", False),
        ("Track 2 (Remix)", False),
    ],
)
def test_is_placeholder_track_title(title: object, expected: bool) -> None:
    assert is_placeholder_track_title(title) is expected
