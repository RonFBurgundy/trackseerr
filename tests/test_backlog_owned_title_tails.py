"""Regression tests for finding owned tracks when requested titles have year/remaster tails."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from trackseerr.models import LibraryAlbum, LibraryArtist, LibraryFile, LibraryTrack
from trackseerr.storage import Database
from trackseerr.track_matching import _title_qualifiers, find_owned_for_item


@pytest.fixture
def db(tmp_path: Path):
    d = Database(str(tmp_path / "owned_title_tails.db"))
    yield d
    d.close()


def _seed_black_sabbath(db: Database, tmp_path: Path) -> dict[str, Any]:
    music = tmp_path / "music"
    music.mkdir(exist_ok=True)
    db.upsert_library_artist(
        LibraryArtist(
            id="art-bs",
            name="Black Sabbath",
            clean_name="black sabbath",
            path=str(music / "Black Sabbath"),
        )
    )
    db.upsert_library_album(
        LibraryAlbum(
            id="alb-paranoid",
            artist_id="art-bs",
            title="Paranoid",
            clean_title="paranoid",
            year=1970,
        )
    )
    track = db.upsert_library_track(
        LibraryTrack(
            id="trk-hod",
            album_id="alb-paranoid",
            artist_id="art-bs",
            title="Hand of Doom",
            clean_title="hand of doom",
            duration_seconds=429.0,
            track_number=6,
            disc_number=1,
            monitored=True,
        )
    )
    db.upsert_library_file(
        LibraryFile(
            id="fil-hod",
            track_id="trk-hod",
            file_path=str(music / "Black Sabbath" / "Paranoid" / "06 Hand of Doom.flac"),
            relative_path="Black Sabbath/Paranoid/06 Hand of Doom.flac",
            codec="flac",
            cutoff_met=True,
        )
    )
    return track


def test_find_owned_for_item_matches_remaster_year_tail(db: Database, tmp_path: Path) -> None:
    track = _seed_black_sabbath(db, tmp_path)
    matched = find_owned_for_item(db, {"artist": "Black Sabbath"}, "Hand of Doom - 2012 - Remaster")
    assert matched is not None
    assert matched["id"] == track["id"]


def test_find_owned_for_item_still_rejects_live(db: Database, tmp_path: Path) -> None:
    _seed_black_sabbath(db, tmp_path)
    assert find_owned_for_item(db, {"artist": "Black Sabbath"}, "Hand of Doom - Live") is None


def test_title_qualifiers_aligns_with_from_dash_truncation() -> None:
    assert _title_qualifiers("Draw You Out - From The Hunger Games: Sunrise on the Reaping - The Album") == frozenset()
    assert _title_qualifiers("Song - From Barbie - Live") == frozenset({"live"})


def test_find_owned_for_item_matches_censored_both_directions(db: Database, tmp_path: Path) -> None:
    music = tmp_path / "music"
    music.mkdir(exist_ok=True)
    db.upsert_library_artist(
        LibraryArtist(id="art-fc", name="Funkadelic", clean_name="funkadelic", path=str(music / "Funkadelic"))
    )
    db.upsert_library_album(
        LibraryAlbum(id="alb-fc", artist_id="art-fc", title="Maggot Brain", clean_title="maggot brain", year=1971)
    )
    censored_track = db.upsert_library_track(
        LibraryTrack(
            id="trk-cens",
            album_id="alb-fc",
            artist_id="art-fc",
            title="Sh*t, Damn, Motherf*cker",
            clean_title="sht damn motherfcker",
            duration_seconds=210.0,
            track_number=1,
            disc_number=1,
            monitored=True,
        )
    )
    db.upsert_library_file(
        LibraryFile(
            id="fil-cens",
            track_id="trk-cens",
            file_path=str(music / "Funkadelic" / "01.flac"),
            relative_path="Funkadelic/01.flac",
            codec="flac",
            cutoff_met=True,
        )
    )

    matched = find_owned_for_item(db, {"artist": "Funkadelic"}, "Shit, Damn, Motherfucker")
    assert matched is not None
    assert matched["id"] == censored_track["id"]

    db.upsert_library_track(
        LibraryTrack(
            id="trk-plain",
            album_id="alb-fc",
            artist_id="art-fc",
            title="Fuck You",
            clean_title="fuck you",
            duration_seconds=180.0,
            track_number=2,
            disc_number=1,
            monitored=True,
        )
    )
    db.upsert_library_file(
        LibraryFile(
            id="fil-plain",
            track_id="trk-plain",
            file_path=str(music / "Funkadelic" / "02.flac"),
            relative_path="Funkadelic/02.flac",
            codec="flac",
            cutoff_met=True,
        )
    )
    matched_rev = find_owned_for_item(db, {"artist": "Funkadelic"}, "F**k You")
    assert matched_rev is not None
    assert matched_rev["id"] == "trk-plain"
