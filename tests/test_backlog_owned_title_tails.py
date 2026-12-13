"""Regression tests for finding owned tracks when requested titles have year/remaster tails."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from trackseerr.models import LibraryAlbum, LibraryArtist, LibraryFile, LibraryTrack
from trackseerr.storage import Database
from trackseerr.track_matching import find_owned_for_item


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
