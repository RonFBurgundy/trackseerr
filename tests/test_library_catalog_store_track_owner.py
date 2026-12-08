"""Tests that library tracks always inherit their parent album's owner artist_id."""

from __future__ import annotations

from pathlib import Path

import pytest

from trackseerr.models import LibraryAlbum, LibraryArtist, LibraryTrack
from trackseerr.storage import Database


@pytest.fixture
def db(tmp_path: Path):
    database = Database(str(tmp_path / "track_owner.db"))
    yield database
    database.close()


def _seed_artists(db: Database) -> None:
    db.upsert_library_artist(LibraryArtist(id="artist-a", name="Mac Miller", monitored=True))
    db.upsert_library_artist(LibraryArtist(id="artist-b", name="Ariana Grande", monitored=True))


def test_upsert_track_takes_album_owner_artist(db: Database) -> None:
    _seed_artists(db)
    db.upsert_library_album(LibraryAlbum(id="alb-1", artist_id="artist-a", title="The Divine Feminine"))

    track = db.upsert_library_track(
        LibraryTrack(
            id="trk-1",
            album_id="alb-1",
            artist_id="artist-b",
            title="My Favorite Part",
            track_number=1,
        )
    )

    assert track["artist_id"] == "artist-a"


def test_upsert_existing_track_cannot_be_reowned(db: Database) -> None:
    _seed_artists(db)
    db.upsert_library_album(LibraryAlbum(id="alb-1", artist_id="artist-a", title="The Divine Feminine"))
    db.upsert_library_track(
        LibraryTrack(
            id="trk-1",
            album_id="alb-1",
            artist_id="artist-a",
            title="My Favorite Part",
            track_number=1,
        )
    )

    updated = db.upsert_library_track(
        LibraryTrack(
            id="trk-1",
            album_id="alb-1",
            artist_id="artist-b",
            title="My Favorite Part",
            track_number=1,
        )
    )

    assert updated["artist_id"] == "artist-a"


def test_upsert_track_without_album_row_keeps_given_artist(db: Database) -> None:
    _seed_artists(db)
    db.conn.execute("PRAGMA foreign_keys = OFF")

    track = db.upsert_library_track(
        LibraryTrack(
            id="trk-orphan",
            album_id="missing-album",
            artist_id="artist-b",
            title="Orphan Track",
            track_number=1,
        )
    )

    assert track["artist_id"] == "artist-b"



def test_upsert_track_on_va_album_keeps_performer(db: Database) -> None:
    from trackseerr.clients.mbid_enricher import VARIOUS_ARTISTS_MBID

    _seed_artists(db)
    db.upsert_library_artist({"id": "artist-va", "name": "Various Artists", "mbid": VARIOUS_ARTISTS_MBID})
    db.upsert_library_album(LibraryAlbum(id="alb-va", artist_id="artist-va", title="VA Compilation"))

    track = db.upsert_library_track(
        LibraryTrack(
            id="trk-va",
            album_id="alb-va",
            artist_id="artist-b",
            title="Performer Track",
            track_number=1,
        )
    )

    assert track["artist_id"] == "artist-b"
