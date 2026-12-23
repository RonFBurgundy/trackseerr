"""get_library_track_by_title treats a trailing "(feat. ...)" in a file title as the same track."""

from __future__ import annotations

import pytest

from trackseerr.storage import Database


@pytest.fixture
def test_db():
    db = Database(":memory:")
    yield db
    db.close()


def _album(db: Database, titles: list[tuple[str, int]]) -> str:
    db.upsert_library_artist({"id": "art-1", "name": "Artist", "monitored": True})
    db.upsert_library_album({"id": "alb-1", "artist_id": "art-1", "title": "Album", "monitored": True})
    for i, (title, number) in enumerate(titles):
        db.upsert_library_track({
            "id": f"trk-{i}",
            "album_id": "alb-1",
            "artist_id": "art-1",
            "title": title,
            "track_number": number,
            "disc_number": 1,
            "monitored": True,
        })
    return "alb-1"


@pytest.mark.parametrize("track_number", [1, None])
def test_feat_title_finds_plain_catalog_track(test_db: Database, track_number: int | None) -> None:
    album_id = _album(test_db, [("Song", 1)])
    found = test_db.get_library_track_by_title(album_id, "Song (feat. B)", track_number=track_number)
    assert found is not None
    assert found["title"] == "Song"


def test_other_bracket_suffix_does_not_match(test_db: Database) -> None:
    album_id = _album(test_db, [("Song", 1)])
    assert test_db.get_library_track_by_title(album_id, "Song (Live)", track_number=1) is None
    assert test_db.get_library_track_by_title(album_id, "Song (Live)") is None


def test_exact_feat_row_wins_when_both_exist(test_db: Database) -> None:
    album_id = _album(test_db, [("Song", 1), ("Song (feat. B)", 2)])
    found = test_db.get_library_track_by_title(album_id, "Song (feat. B)", track_number=2)
    assert found is not None
    assert found["title"] == "Song (feat. B)"
