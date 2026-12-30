"""Unit tests for LibraryScanner recursive filesystem scanning and ingestion engine."""

import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from trackseerr.library_scanner import LibraryScanner
from trackseerr.media_servers import refresh_scheduler
from trackseerr.models import LibraryAlbum, LibraryArtist
from trackseerr.storage import Database


@pytest.fixture
def db(tmp_path: Path):
    """Provides a fresh disk-backed Database for isolated testing."""
    db_file = tmp_path / "test_scanner.db"
    database = Database(db_file)
    yield database
    database.close()


@pytest.fixture
def scanner():
    """Provides a fresh LibraryScanner instance for each test."""
    return LibraryScanner()


def test_scan_populates_library_hierarchy(db: Database, scanner: LibraryScanner, tmp_path: Path):
    """Verifies scanning populates artist, album, track, and file hierarchy."""
    music_dir = tmp_path / "music"
    album_dir = music_dir / "Pink Floyd" / "The Wall"
    album_dir.mkdir(parents=True)

    track1_file = album_dir / "01 - In the Flesh.flac"
    track2_file = album_dir / "02 - The Thin Ice.mp3"
    track1_file.write_bytes(b"dummy flac content")
    track2_file.write_bytes(b"dummy mp3 content")

    mock_metadata = {
        str(track1_file.resolve()): {
            "title": "In the Flesh?",
            "artist": "Pink Floyd",
            "album": "The Wall",
            "track_number": 1,
            "disc_number": 1,
            "year": 1979,
            "total_tracks": 26,
            "duration": 196.0,
            "codec": "FLAC",
            "bitrate": 900000,
            "sample_rate": 44100,
            "bits_per_sample": 16,
            "quality_full": "FLAC 16bit 44.1kHz",
            "file_path": str(track1_file.resolve()),
        },
        str(track2_file.resolve()): {
            "title": "The Thin Ice",
            "artist": "Pink Floyd",
            "album": "The Wall",
            "track_number": 2,
            "disc_number": 1,
            "year": 1979,
            "total_tracks": 26,
            "duration": 149.0,
            "codec": "MP3",
            "bitrate": 320000,
            "sample_rate": 44100,
            "bits_per_sample": 16,
            "quality_full": "MP3 320kbps",
            "file_path": str(track2_file.resolve()),
        },
    }

    def fake_inspect(path: Path | str):
        resolved = str(Path(path).resolve())
        if resolved in mock_metadata:
            return mock_metadata[resolved]
        raise ValueError(f"Unknown file: {path}")

    with patch("trackseerr.library_scanner.inspect_audio_file", side_effect=fake_inspect):
        status = scanner.scan(db, root_folder=str(music_dir))

    assert status["status"] == "completed"
    assert status["total_files_found"] == 2
    assert status["files_indexed"] == 2
    assert status["artists_created"] == 1
    assert status["albums_created"] == 1
    assert status["tracks_created"] == 2

    # Check Artist
    artist = db.get_library_artist_by_name("Pink Floyd")
    assert artist is not None
    assert artist["name"] == "Pink Floyd"
    artist_id = artist["id"]

    # Check Album via lookup helper
    album = db.get_library_album_by_title(artist_id, "The Wall")
    assert album is not None
    assert album["title"] == "The Wall"
    assert album["year"] == 1979
    album_id = album["id"]

    # Check Tracks via lookup helper
    track1 = db.get_library_track_by_title(album_id, "In the Flesh?", track_number=1)
    assert track1 is not None
    assert track1["track_number"] == 1
    assert track1["artist_id"] == artist_id

    track2 = db.get_library_track_by_title(album_id, "The Thin Ice", track_number=2)
    assert track2 is not None
    assert track2["track_number"] == 2

    # Check Files via lookup helper
    file1 = db.get_library_file_by_path(str(track1_file.resolve()))
    assert file1 is not None
    assert file1["track_id"] == track1["id"]
    assert file1["codec"] == "FLAC"
    assert file1["relative_path"] == "Pink Floyd/The Wall/01 - In the Flesh.flac"

    file2 = db.get_library_file_by_path(str(track2_file.resolve()))
    assert file2 is not None
    assert file2["track_id"] == track2["id"]
    assert file2["codec"] == "MP3"


def test_scan_skips_in_lidarr_mode(db: Database, scanner: LibraryScanner, tmp_path: Path):
    """Verifies that scanning returns 'skipped' early when library_mode is 'lidarr'."""
    db.update_media_management_settings({"library_mode": "lidarr"})
    settings = db.get_media_management_settings()
    assert settings["library_mode"] == "lidarr"

    music_dir = tmp_path / "music"
    album_dir = music_dir / "Daft Punk" / "Discovery"
    album_dir.mkdir(parents=True)
    (album_dir / "01 - One More Time.flac").write_bytes(b"dummy")

    status = scanner.scan(db, root_folder=str(music_dir))

    assert status["status"] == "skipped"
    assert status["is_scanning"] is False
    assert status["files_indexed"] == 0

    stats = db.get_library_stats()
    assert stats["artist_count"] == 0
    assert stats["album_count"] == 0
    assert stats["track_count"] == 0
    assert stats["file_count"] == 0


def test_prune_missing_files(db: Database, scanner: LibraryScanner, tmp_path: Path):
    """Verifies that prune_missing deletes database rows for missing disk files."""
    music_dir = tmp_path / "music"
    album_dir = music_dir / "Radiohead" / "OK Computer"
    album_dir.mkdir(parents=True)

    track1_file = album_dir / "01 - Airbag.flac"
    track2_file = album_dir / "02 - Paranoid Android.flac"
    track1_file.write_bytes(b"flac data 1")
    track2_file.write_bytes(b"flac data 2")

    # Initial scan indexes both files
    status1 = scanner.scan(db, root_folder=str(music_dir))
    assert status1["status"] == "completed"
    assert status1["files_indexed"] == 2

    file1 = db.get_library_file_by_path(str(track1_file.resolve()))
    file2 = db.get_library_file_by_path(str(track2_file.resolve()))
    assert file1 is not None
    assert file2 is not None

    # Delete track 2 from disk
    track2_file.unlink()
    assert not track2_file.exists()

    # Re-scan with prune_missing=True
    status2 = scanner.scan(db, root_folder=str(music_dir), prune_missing=True)
    assert status2["status"] == "completed"
    assert status2["files_pruned"] == 1

    # File 1 remains in DB, File 2 is pruned
    assert db.get_library_file_by_path(str(track1_file.resolve())) is not None
    assert db.get_library_file_by_path(str(track2_file.resolve())) is None


def test_scan_cancellation(db: Database, scanner: LibraryScanner, tmp_path: Path):
    """Verifies that cancel_scan halts execution and transitions status to 'cancelled'."""
    music_dir = tmp_path / "music"
    music_dir.mkdir(parents=True)

    # Populate directory with 20 dummy files
    for i in range(20):
        track_dir = music_dir / f"Artist {i}" / "Album"
        track_dir.mkdir(parents=True)
        (track_dir / f"0{i} - Track.flac").write_bytes(b"audio data")

    # Hook inspect_audio_file to simulate slow extraction and trigger cancel
    original_inspect = scanner.scan

    def slow_inspect(file_path):
        scanner.cancel_scan()
        time.sleep(0.01)
        return {
            "title": "Track",
            "artist": "Artist",
            "album": "Album",
            "track_number": 1,
            "disc_number": 1,
            "codec": "FLAC",
            "quality_full": "FLAC 16bit",
            "file_path": str(file_path),
        }

    with patch("trackseerr.library_scanner.inspect_audio_file", side_effect=slow_inspect):
        result = scanner.scan(db, root_folder=str(music_dir))

    assert result["status"] == "cancelled"
    assert result["is_scanning"] is False
    assert scanner.is_running() is False
    assert result["processed_files"] < 20


def test_cutoff_evaluation_during_scan(db: Database, scanner: LibraryScanner, tmp_path: Path):
    """Verifies cutoff_met evaluation distinguishes formats meeting cutoff vs below cutoff."""
    music_dir = tmp_path / "music"
    album_dir = music_dir / "Miles Davis" / "Kind of Blue"
    album_dir.mkdir(parents=True)

    high_q_file = album_dir / "01 - So What.flac"
    low_q_file = album_dir / "02 - Freddie Freeloader.mp3"
    high_q_file.write_bytes(b"high quality flac")
    low_q_file.write_bytes(b"low quality mp3")

    mock_metadata = {
        str(high_q_file.resolve()): {
            "title": "So What",
            "artist": "Miles Davis",
            "album": "Kind of Blue",
            "track_number": 1,
            "disc_number": 1,
            "codec": "FLAC",
            "bitrate": 900000,
            "sample_rate": 44100,
            "bits_per_sample": 16,
            "quality_full": "FLAC 16bit 44.1kHz",
            "file_path": str(high_q_file.resolve()),
        },
        str(low_q_file.resolve()): {
            "title": "Freddie Freeloader",
            "artist": "Miles Davis",
            "album": "Kind of Blue",
            "track_number": 2,
            "disc_number": 1,
            "codec": "MP3",
            "bitrate": 128000,
            "sample_rate": 44100,
            "bits_per_sample": 16,
            "quality_full": "MP3 128kbps",
            "file_path": str(low_q_file.resolve()),
        },
    }

    def fake_inspect(path):
        return mock_metadata[str(Path(path).resolve())]

    with patch("trackseerr.library_scanner.inspect_audio_file", side_effect=fake_inspect):
        res = scanner.scan(db, root_folder=str(music_dir))

    assert res["status"] == "completed"

    file_high = db.get_library_file_by_path(str(high_q_file.resolve()))
    assert file_high is not None
    assert file_high["cutoff_met"] is True

    file_low = db.get_library_file_by_path(str(low_q_file.resolve()))
    assert file_low is not None
    assert file_low["cutoff_met"] is False


def test_scan_path_derived_fallback_on_corrupt_files(db: Database, scanner: LibraryScanner, tmp_path: Path):
    """Verifies that Mutagen exceptions fall back cleanly to path-derived artist/album/title tags."""
    music_dir = tmp_path / "music"
    album_dir = music_dir / "Led Zeppelin" / "IV"
    album_dir.mkdir(parents=True)

    corrupt_file = album_dir / "04 - Stairway to Heaven.flac"
    corrupt_file.write_bytes(b"corrupt non-audio junk")

    # Let inspect_audio_file raise a realistic Mutagen parsing failure
    with patch(
        "trackseerr.library_scanner.inspect_audio_file",
        side_effect=ValueError("Corrupt flac header"),
    ):
        status = scanner.scan(db, root_folder=str(music_dir))

    assert status["status"] == "completed"
    assert status["files_indexed"] == 1

    artist = db.get_library_artist_by_name("Led Zeppelin")
    assert artist is not None

    album = db.get_library_album_by_title(artist["id"], "IV")
    assert album is not None

    track = db.get_library_track_by_title(album["id"], "Stairway to Heaven", track_number=4)  # name parsed from "04 - ..."
    assert track is not None

    fl = db.get_library_file_by_path(str(corrupt_file.resolve()))
    assert fl is not None
    assert fl["track_id"] == track["id"]


def test_scan_nonexistent_root_fails_gracefully(db: Database, scanner: LibraryScanner, tmp_path: Path):
    """Verifies that a missing root folder logs an error and returns status 'failed'."""
    missing_dir = tmp_path / "does_not_exist"
    status = scanner.scan(db, root_folder=str(missing_dir))

    assert status["status"] == "failed"
    assert "Root folder does not exist" in status["error"]
    assert status["is_scanning"] is False


def test_start_scan_background_execution(db: Database, scanner: LibraryScanner, tmp_path: Path):
    """Verifies that start_scan spawns a background thread and updates status asynchronously."""
    music_dir = tmp_path / "music"
    album_dir = music_dir / "Tool" / "Lateralus"
    album_dir.mkdir(parents=True)
    (album_dir / "01 - The Grudge.flac").write_bytes(b"flac data")

    mock_metadata = {
        "title": "The Grudge",
        "artist": "Tool",
        "album": "Lateralus",
        "track_number": 1,
        "codec": "FLAC",
        "quality_full": "FLAC 16bit",
        "file_path": str((album_dir / "01 - The Grudge.flac").resolve()),
    }

    with patch("trackseerr.library_scanner.inspect_audio_file", return_value=mock_metadata):
        started = scanner.start_scan(db, root_folder=str(music_dir))
        assert started is True

        # Second start while running should return False
        started_again = scanner.start_scan(db, root_folder=str(music_dir))
        assert started_again is False

        # Wait for thread completion
        if scanner._thread:
            scanner._thread.join(timeout=5.0)

    assert scanner.is_running() is False
    status = scanner.get_status()
    assert status["status"] == "completed"
    assert status["files_indexed"] == 1


def test_plex_client_refresh_called_when_provided(db: Database, scanner: LibraryScanner, tmp_path: Path):
    """Verifies that refresh_music_library is called on the provided plex_client."""
    refresh_scheduler.reset_for_tests()
    try:
        music_dir = tmp_path / "music"
        music_dir.mkdir(parents=True)

        mock_plex = MagicMock()

        status = scanner.scan(db, root_folder=str(music_dir), plex_client=mock_plex)
        assert status["status"] == "completed"
        mock_plex.refresh_music_library.assert_not_called()
        assert refresh_scheduler.flush_now() is True
        mock_plex.refresh_music_library.assert_called_once()
    finally:
        refresh_scheduler.reset_for_tests()


def _scan_tagged_files(db: Database, scanner: LibraryScanner, tmp_path: Path, artist: str, files: list[dict]) -> None:
    """Scans one folder of fake files whose tags come from the given dicts (keys: name, album, rg, title, number)."""
    music_dir = tmp_path / "music"
    folder = music_dir / artist / "Folder"
    folder.mkdir(parents=True)
    meta: dict[str, dict] = {}
    for spec in files:
        f = folder / spec["name"]
        f.write_bytes(b"dummy")
        entry = {
            "title": spec["title"],
            "artist": artist,
            "album": spec["album"],
            "track_number": spec["number"],
            "disc_number": 1,
            "year": 2020,
            "total_tracks": 10,
            "duration": 100.0,
            "codec": "FLAC",
            "bitrate": 900000,
            "sample_rate": 44100,
            "bits_per_sample": 16,
            "quality_full": "FLAC 16bit 44.1kHz",
            "file_path": str(f.resolve()),
        }
        if spec.get("rg"):
            entry["musicbrainz_releasegroupid"] = spec["rg"]
        meta[str(f.resolve())] = entry

    def fake_inspect(path: Path | str):
        return meta[str(Path(path).resolve())]

    with patch("trackseerr.library_scanner.inspect_audio_file", side_effect=fake_inspect):
        status = scanner.scan(db, root_folder=str(music_dir))
    assert status["status"] == "completed"


def _seed_album(db: Database, artist: str, title: str, rg: str | None) -> tuple[str, str]:
    artist_row = db.upsert_library_artist(LibraryArtist(id=f"artist-{artist}", name=artist))
    album_row = db.upsert_library_album(
        LibraryAlbum(id=f"album-{title}-{rg}", artist_id=artist_row["id"], title=title, mb_release_group_id=rg)
    )
    return artist_row["id"], album_row["id"]


def _albums_of(db: Database, artist_id: str) -> list[dict]:
    return db.conn.execute("SELECT * FROM library_albums WHERE artist_id = ?", (artist_id,)).fetchall()


def test_scan_files_single_and_album_with_same_title_apart(db: Database, scanner: LibraryScanner, tmp_path: Path):
    """A file tagged with a different release group must not land on a same-titled album."""
    artist_id, album_id = _seed_album(db, "Jessie J", "Wild Ones", "rg-album")
    _scan_tagged_files(db, scanner, tmp_path, "Jessie J", [
        {"name": "01.flac", "title": "Wild Ones", "album": "Wild Ones", "rg": "rg-single", "number": 1},
    ])
    rows = _albums_of(db, artist_id)
    assert sorted(r["mb_release_group_id"] for r in rows) == ["rg-album", "rg-single"]
    original = db.conn.execute("SELECT * FROM library_albums WHERE id = ?", (album_id,)).fetchone()
    assert original["mb_release_group_id"] == "rg-album"
    n = db.conn.execute("SELECT COUNT(*) FROM library_tracks WHERE album_id = ?", (album_id,)).fetchone()[0]
    assert n == 0


def test_scan_matches_album_by_release_group_tag(db: Database, scanner: LibraryScanner, tmp_path: Path):
    """The release group tag wins over a differing album title."""
    artist_id, album_id = _seed_album(db, "Ramones", "Ramones", "rg-a")
    _scan_tagged_files(db, scanner, tmp_path, "Ramones", [
        {"name": "01.flac", "title": "Blitzkrieg Bop", "album": "Ramones (Remastered)", "rg": "rg-a", "number": 1},
    ])
    assert len(_albums_of(db, artist_id)) == 1
    n = db.conn.execute("SELECT COUNT(*) FROM library_tracks WHERE album_id = ?", (album_id,)).fetchone()[0]
    assert n == 1


def test_scan_without_release_group_tag_matches_by_title(db: Database, scanner: LibraryScanner, tmp_path: Path):
    """Files without an RG tag keep matching by title alone."""
    artist_id, album_id = _seed_album(db, "Ramones", "Ramones", "rg-a")
    _scan_tagged_files(db, scanner, tmp_path, "Ramones", [
        {"name": "01.flac", "title": "Blitzkrieg Bop", "album": "Ramones", "number": 1},
    ])
    assert len(_albums_of(db, artist_id)) == 1
    n = db.conn.execute("SELECT COUNT(*) FROM library_tracks WHERE album_id = ?", (album_id,)).fetchone()[0]
    assert n == 1


def test_scan_same_title_two_release_groups_in_one_scan(db: Database, scanner: LibraryScanner, tmp_path: Path):
    """Two same-titled releases with different RG tags in one scan stay separate (album_cache key)."""
    _scan_tagged_files(db, scanner, tmp_path, "Jessie J", [
        {"name": "01.flac", "title": "Wild Ones", "album": "Wild Ones", "rg": "rg-one", "number": 1},
        {"name": "02.flac", "title": "Other Song", "album": "Wild Ones", "rg": "rg-two", "number": 1},
    ])
    artist = db.get_library_artist_by_name("Jessie J")
    rows = _albums_of(db, artist["id"])
    assert sorted(r["mb_release_group_id"] for r in rows) == ["rg-one", "rg-two"]


def _scan_one(db: Database, scanner: LibraryScanner, tmp_path: Path, artist: str) -> None:
    album_dir = tmp_path / "music" / "Various Artists" / "Saturday Night Fever"
    album_dir.mkdir(parents=True)
    fp = album_dir / "01 - Stayin Alive.flac"
    fp.write_bytes(b"x")
    meta = {
        "title": "Stayin Alive", "artist": artist, "album": "Saturday Night Fever", "album_artist": "Various Artists",
        "track_number": 1, "disc_number": 1, "year": 1977, "total_tracks": 1, "duration": 245.0, "codec": "FLAC",
        "bitrate": 900000, "sample_rate": 44100, "bits_per_sample": 16, "quality_full": "FLAC 16bit 44.1kHz",
        "file_path": str(fp.resolve()),
    }
    with patch("trackseerr.library_scanner.inspect_audio_file", return_value=meta):
        scanner.scan(db, root_folder=str(tmp_path / "music"))


def _only_track(db: Database) -> dict:
    tracks = db.list_library_tracks(limit=10)
    assert len(tracks) == 1
    return tracks[0]


def test_scan_stores_tag_credit_on_compilation_track(db: Database, scanner: LibraryScanner, tmp_path: Path):
    _scan_one(db, scanner, tmp_path, "Bee Gees")
    credits = db.list_track_artists(_only_track(db)["id"])
    assert [(c["artist_name"], c["role"], c["source"]) for c in credits] == [("Bee Gees", "primary", "tags")]


def test_scan_keeps_existing_musicbrainz_credits(db: Database, scanner: LibraryScanner, tmp_path: Path):
    _scan_one(db, scanner, tmp_path, "Bee Gees")
    track_id = _only_track(db)["id"]
    db.replace_track_artists(
        track_id,
        [{"artist_name": "The Bee Gees", "artist_mbid": "mb-bg", "role": "primary", "join_phrase": "", "source": "musicbrainz"}],
    )
    scanner2 = LibraryScanner()
    (tmp_path / "music" / "Various Artists" / "Saturday Night Fever" / "x.txt").write_text("x")
    with patch("trackseerr.library_scanner.inspect_audio_file") as insp:
        insp.side_effect = lambda p: {
            "title": "Stayin Alive", "artist": "Other Tag", "album": "Saturday Night Fever",
            "album_artist": "Various Artists", "track_number": 1, "disc_number": 1, "year": 1977, "total_tracks": 1,
            "duration": 245.0, "codec": "FLAC", "bitrate": 900000, "sample_rate": 44100, "bits_per_sample": 16,
            "quality_full": "FLAC 16bit 44.1kHz", "file_path": str(p),
        }
        scanner2.scan(db, root_folder=str(tmp_path / "music"))
    credits = db.list_track_artists(track_id)
    assert [(c["artist_name"], c["source"]) for c in credits] == [("The Bee Gees", "musicbrainz")]


def test_scan_closes_fulfilled_requests_before_clearing_collecting(db: Database, scanner: LibraryScanner, tmp_path: Path):
    """A scan that finishes a 'Getting it myself' album closes its open request before clearing the flag."""
    music_dir = tmp_path / "music"
    album_dir = music_dir / "Pink Floyd" / "The Wall"
    album_dir.mkdir(parents=True)
    f = album_dir / "01 - In the Flesh.flac"
    f.write_bytes(b"x")
    meta = {
        "title": "In the Flesh?", "artist": "Pink Floyd", "album": "The Wall", "track_number": 1, "disc_number": 1,
        "year": 1979, "total_tracks": 1, "duration": 1.0, "codec": "FLAC", "bitrate": 1, "sample_rate": 44100,
        "bits_per_sample": 16, "quality_full": "FLAC 16bit 44.1kHz", "file_path": str(f.resolve()),
    }
    calls: list[str] = []
    real_close, real_clear = db.close_fulfilled_catalog_requests, db.clear_collected_albums
    with (
        patch("trackseerr.library_scanner.inspect_audio_file", return_value=meta),
        patch.object(db, "close_fulfilled_catalog_requests", side_effect=lambda *a, **k: (calls.append("close"), real_close(*a, **k))[1]),
        patch.object(db, "clear_collected_albums", side_effect=lambda *a, **k: (calls.append("clear"), real_clear(*a, **k))[1]),
    ):
        scanner.scan(db, root_folder=str(music_dir))
    assert calls == ["close", "clear"]


def test_scan_records_added_event_for_new_file(db: Database, scanner: LibraryScanner, tmp_path: Path):
    music_dir = tmp_path / "music"
    album_dir = music_dir / "Pink Floyd" / "Animals"
    album_dir.mkdir(parents=True)
    f = album_dir / "01 - Pigs on the Wing.flac"
    f.write_bytes(b"x")
    meta = {
        "title": "Pigs on the Wing", "artist": "Pink Floyd", "album": "Animals", "track_number": 1, "disc_number": 1,
        "year": 1977, "total_tracks": 1, "duration": 1.0, "codec": "FLAC", "bitrate": 1, "sample_rate": 44100,
        "bits_per_sample": 16, "quality_full": "FLAC 16bit 44.1kHz", "file_path": str(f.resolve()),
    }
    with patch("trackseerr.library_scanner.inspect_audio_file", return_value=meta):
        scanner.scan(db, root_folder=str(music_dir))

    tracks = db.list_library_tracks(limit=10)
    assert len(tracks) == 1
    events = db.list_item_events("track", tracks[0]["id"], limit=20)
    added = [e for e in events if e["event"] == "added_to_library"]
    assert len(added) == 1


def test_scan_skips_origin_event_for_already_indexed_file(db: Database, scanner: LibraryScanner, tmp_path: Path):
    music_dir = tmp_path / "music"
    album_dir = music_dir / "Pink Floyd" / "Animals"
    album_dir.mkdir(parents=True)
    f = album_dir / "01 - Pigs on the Wing.flac"
    f.write_bytes(b"x")
    meta = {
        "title": "Pigs on the Wing", "artist": "Pink Floyd", "album": "Animals", "track_number": 1, "disc_number": 1,
        "year": 1977, "total_tracks": 1, "duration": 1.0, "codec": "FLAC", "bitrate": 1, "sample_rate": 44100,
        "bits_per_sample": 16, "quality_full": "FLAC 16bit 44.1kHz", "file_path": str(f.resolve()),
    }
    with patch("trackseerr.library_scanner.inspect_audio_file", return_value=meta):
        scanner.scan(db, root_folder=str(music_dir))
        import sqlite3
        with sqlite3.connect(db.db_path) as conn:
            conn.execute("DELETE FROM item_events")
        scanner.scan(db, root_folder=str(music_dir))

    tracks = db.list_library_tracks(limit=10)
    assert len(tracks) == 1
    events = db.list_item_events("track", tracks[0]["id"], limit=20)
    added = [e for e in events if e["event"] == "added_to_library"]
    assert added == []
    assert added[0]["trigger"] == "scan"
    assert added[0]["trigger_label"] == "Library scan"
    assert added[0]["message"] == "Found in library scan"


def test_rescan_does_not_duplicate_added_event(db: Database, scanner: LibraryScanner, tmp_path: Path):
    music_dir = tmp_path / "music"
    album_dir = music_dir / "Pink Floyd" / "Animals"
    album_dir.mkdir(parents=True)
    f = album_dir / "01 - Pigs on the Wing.flac"
    f.write_bytes(b"x")
    meta = {
        "title": "Pigs on the Wing", "artist": "Pink Floyd", "album": "Animals", "track_number": 1, "disc_number": 1,
        "year": 1977, "total_tracks": 1, "duration": 1.0, "codec": "FLAC", "bitrate": 1, "sample_rate": 44100,
        "bits_per_sample": 16, "quality_full": "FLAC 16bit 44.1kHz", "file_path": str(f.resolve()),
    }
    with patch("trackseerr.library_scanner.inspect_audio_file", return_value=meta):
        scanner.scan(db, root_folder=str(music_dir))
        scanner.scan(db, root_folder=str(music_dir))

    tracks = db.list_library_tracks(limit=10)
    assert len(tracks) == 1
    events = db.list_item_events("track", tracks[0]["id"], limit=20)
    added = [e for e in events if e["event"] == "added_to_library"]
    assert len(added) == 1


def test_scan_skips_origin_event_for_already_indexed_file(db: Database, scanner: LibraryScanner, tmp_path: Path):
    music_dir = tmp_path / "music"
    album_dir = music_dir / "Pink Floyd" / "Animals"
    album_dir.mkdir(parents=True)
    f = album_dir / "01 - Pigs on the Wing.flac"
    f.write_bytes(b"x")
    meta = {
        "title": "Pigs on the Wing", "artist": "Pink Floyd", "album": "Animals", "track_number": 1, "disc_number": 1,
        "year": 1977, "total_tracks": 1, "duration": 1.0, "codec": "FLAC", "bitrate": 1, "sample_rate": 44100,
        "bits_per_sample": 16, "quality_full": "FLAC 16bit 44.1kHz", "file_path": str(f.resolve()),
    }
    with patch("trackseerr.library_scanner.inspect_audio_file", return_value=meta):
        scanner.scan(db, root_folder=str(music_dir))
        import sqlite3
        with sqlite3.connect(db.db_path) as conn:
            conn.execute("DELETE FROM item_events")
        scanner.scan(db, root_folder=str(music_dir))

    tracks = db.list_library_tracks(limit=10)
    assert len(tracks) == 1
    events = db.list_item_events("track", tracks[0]["id"], limit=20)
    added = [e for e in events if e["event"] == "added_to_library"]
    assert added == []
