"""Tests for trackseerr.tag_options pure helpers."""

from __future__ import annotations

import pytest

from trackseerr.tag_options import id3_version_number, known_genres, pick_genres, sort_name


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("The Smiths", "Smiths, The"),
        ("the xx", "xx, the"),
        ("A Tribe Called Quest", "Tribe Called Quest, A"),
        ("An Horse", "Horse, An"),
        ("The", None),
        ("Radiohead", None),
        ("", None),
        (None, None),
        ("Theatre of Tragedy", None),
    ],
)
def test_sort_name(raw: str | None, expected: str | None) -> None:
    assert sort_name(raw) == expected


def test_pick_genres_off_returns_none() -> None:
    assert pick_genres("alternative rock, grunge, punk", "off") is None
    assert pick_genres(None, "off") is None


def test_pick_genres_primary_and_top3() -> None:
    assert pick_genres("alternative rock, grunge, punk", "primary") == ["Alternative Rock"]
    assert pick_genres("alternative rock, grunge, punk, indie", "top3") == [
        "Alternative Rock",
        "Grunge",
        "Punk",
    ]


def test_pick_genres_dedup_casing_and_empty() -> None:
    assert pick_genres("rock, Rock", "top3") == ["Rock"]
    assert pick_genres("synth-pop", "primary") == ["Synth-Pop"]
    assert pick_genres("", "primary") == []
    assert pick_genres(None, "primary") == []


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2.3", 3),
        ("2.4", 4),
        (None, 4),
        ("x", 4),
    ],
)
def test_id3_version_number(raw: str | None, expected: int) -> None:
    assert id3_version_number(raw) == expected


def test_pick_genres_drops_junk_tags() -> None:
    assert pick_genres("9818784, absolute, bogus artist, compilation, rock", "top3") == ["Rock"]
    assert pick_genres("american, alternative rock, paris, grunge, punk", "top3") == [
        "Alternative Rock",
        "Grunge",
        "Punk",
    ]


def test_known_genres_is_the_musicbrainz_list() -> None:
    genres = known_genres()
    assert "hip hop" in genres
    assert "american" not in genres
