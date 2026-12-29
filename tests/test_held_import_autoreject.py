"""Tests for catalog-link preservation, owned-song upgrades, and wrong-version auto-reject."""
from __future__ import annotations

import os
import struct
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from trackseerr.acquisition_worker import AcquisitionWorker
from trackseerr.models import (
    ActiveDownload,
    DownloadClientConfig,
    DownloadDriverType,
    DownloadStatus,
    LibraryAlbum,
    LibraryArtist,
    LibraryFile,
    LibraryTrack,
    MusicRequest,
    RequestStatus,
)
from trackseerr.storage import Database
from trackseerr.track_matching import resolve_download_expected_tracks, wanted_song


def _flac(path: Path) -> None:
    sr = struct.pack(">BBBBBI", 0x0A, 0xC4, 0x42, 0xF0, 0x00, 44100)
    streaminfo = struct.pack(">HH3s3s", 4096, 4096, b"\x00\x00\x00", b"\x00\x00\x00") + sr + b"\x00" * 16
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"fLaC\x80\x00\x00\x22" + streaminfo)


@pytest.fixture
def db(tmp_path: Path):
    d = Database(str(tmp_path / "held_import_autoreject.db"))
    yield d
    d.close()


def _init_env(db: Database, tmp_path: Path) -> tuple[Path, Path]:
    music, staging = tmp_path / "music", tmp_path / "staging"
    music.mkdir(exist_ok=True)
    staging.mkdir(exist_ok=True)
    db.upsert_user("u1", "user", "u@example.com", is_admin=True)
    db.update_media_management_settings(
        {
            "root_folder_path": str(music),
            "staging_folder_path": str(staging),
            "library_mode": "native",
            "enrich_mbids": False,
            "write_audio_tags": False,
        }
    )
    db.create_download_client(
        DownloadClientConfig(
            id="c1",
            name="C",
            driver_type=DownloadDriverType.SLSKD,
            host_url="http://slskd:5030",
        )
    )
    return music, staging


def _run_worker(
    db: Database,
    dl: Path,
    staging: Path,
    metas: dict[str, dict[str, Any]],
    *,
    artist: str = "Artist",
    album: str = "Album",
    driver: MagicMock | None = None,
) -> tuple[dict[str, int], MagicMock]:
    driver = driver or MagicMock()
    driver.get_status.return_value = {
        "status": DownloadStatus.COMPLETED.value,
        "progress": 100.0,
        "size_bytes": 1,
        "speed_bps": 0,
        "eta_seconds": 0,
        "source_path": str(dl),
        "error_message": None,
    }

    def inspect(path: Path) -> dict[str, Any]:
        base = {
            "artist": artist,
            "album": album,
            "disc_number": 1,
            "codec": "FLAC",
            "bits_per_sample": 16,
            "bitrate": 900,
            "sample_rate": 44100,
            "extension": ".flac",
        }
        return {**base, **metas.get(Path(path).name, {})}

    with patch("trackseerr.acquisition_worker.get_acquisition_driver", return_value=driver), \
         patch("trackseerr.activity_service.get_acquisition_driver", return_value=driver), \
         patch("trackseerr.acquisition_import.inspect_audio_file", side_effect=inspect), \
         patch("trackseerr.acquisition_catalog.inspect_audio_file", side_effect=inspect), \
         patch("trackseerr.acquisition_worker.inspect_audio_file", side_effect=inspect), \
         patch("trackseerr.acquisition_import.add_wanted_song_from_musicbrainz", return_value=False), \
         patch("trackseerr.track_matching.fingerprint_and_lookup", return_value={"status": "no_result", "matches": []}):
        stats = AcquisitionWorker().poll_once(db=db, staging_dir=str(staging))
    return stats, driver


class _InlineThread:
    """Runs Thread target synchronously on start() so background retry assertions are deterministic."""

    def __init__(self, target=None, daemon: bool = False, name: str | None = None) -> None:
        self._target = target
        self.daemon = daemon
        self.name = name

    def start(self) -> None:
        if self._target is not None:
            self._target()


# ------------------------------------------------------------------ catalog link


def test_download_inherits_request_catalog_link(db: Database, tmp_path: Path):
    music, _ = _init_env(db, tmp_path)
    db.upsert_library_artist(LibraryArtist(id="art-1", name="Artist", path=str(music / "Artist")))
    db.upsert_library_album(LibraryAlbum(id="alb-1", artist_id="art-1", title="Some Album", year=2020))
    db.upsert_library_track(
        LibraryTrack(
            id="trk-1",
            album_id="alb-1",
            artist_id="art-1",
            title="Song One",
            duration_seconds=200.0,
            track_number=1,
            disc_number=1,
            monitored=True,
        )
    )
    db.create_request(
        MusicRequest(
            id="req-1",
            user_id="u1",
            item_type="track",
            title="Song One",
            artist="Artist",
            album="Some Album",
            status=RequestStatus.APPROVED,
        )
    )
    db.set_request_catalog("req-1", status="seeded", track_id="trk-1", album_id=None)

    dl = db.create_active_download(
        ActiveDownload(
            id="dl-1",
            client_id="c1",
            request_id="req-1",
            title="Artist - Song One.flac",
            artist="Artist",
            item_type="track",
            status=DownloadStatus.QUEUED.value,
            download_hash="h1",
        )
    )

    assert dl["track_id"] == "trk-1"
    assert dl["album_id"] == "alb-1"

    # Dangling catalog IDs on a request must not be copied onto active_downloads.
    db.create_request(
        MusicRequest(
            id="req-2",
            user_id="u1",
            item_type="track",
            title="Missing",
            artist="Artist",
            status=RequestStatus.APPROVED,
        )
    )
    db.set_request_catalog("req-2", status="seeded", track_id="trk-missing", album_id="alb-missing")
    dl2 = db.create_active_download(
        ActiveDownload(
            id="dl-2",
            client_id="c1",
            request_id="req-2",
            title="Artist - Missing.flac",
            artist="Artist",
            item_type="track",
            status=DownloadStatus.QUEUED.value,
            download_hash="h2",
        )
    )
    assert dl2["track_id"] is None
    assert dl2["album_id"] is None


def test_expected_tracks_from_request_catalog_link(db: Database, tmp_path: Path):
    music, _ = _init_env(db, tmp_path)
    db.upsert_library_artist(LibraryArtist(id="art-1", name="Artist", path=str(music / "Artist")))
    db.upsert_library_album(LibraryAlbum(id="alb-1", artist_id="art-1", title="Original Album", year=2019))
    db.upsert_library_track(
        LibraryTrack(
            id="trk-1",
            album_id="alb-1",
            artist_id="art-1",
            title="Target Song",
            duration_seconds=215.0,
            track_number=1,
            disc_number=1,
            monitored=True,
        )
    )
    db.create_request(
        MusicRequest(
            id="req-1",
            user_id="u1",
            item_type="track",
            title="Target Song (Playlist Title)",
            artist="Artist",
            album="Playlist Name",
            status=RequestStatus.APPROVED,
        )
    )
    db.set_request_catalog("req-1", status="seeded", track_id="trk-1", album_id="alb-1")
    req = db.get_request("req-1")

    item = {
        "id": "dl-1",
        "request_id": "req-1",
        "artist": "Artist",
        "title": "Artist - Target Song",
        "item_type": "track",
        "track_id": None,
        "album_id": None,
    }
    target_album, expected = resolve_download_expected_tracks(db, item, req)
    assert target_album is not None and target_album["id"] == "alb-1"
    assert [t["id"] for t in expected] == ["trk-1"]
    assert wanted_song(db, item) == ("Target Song (Playlist Title)", None)


# ------------------------------------------------------------------ owned upgrade


def test_owned_below_cutoff_file_imports_as_upgrade(db: Database, tmp_path: Path):
    music, staging = _init_env(db, tmp_path)
    db.upsert_library_artist(LibraryArtist(id="art-1", name="Artist", path=str(music / "Artist")))

    # Owned MP3 below cutoff on an album in the library
    db.upsert_library_album(
        LibraryAlbum(id="alb-owned", artist_id="art-1", title="Owned Album", year=2010)
    )
    trk_owned = db.upsert_library_track(
        LibraryTrack(
            id="trk-owned",
            album_id="alb-owned",
            artist_id="art-1",
            title="War at 33⅓",
            duration_seconds=210.0,
            track_number=3,
            disc_number=1,
            monitored=True,
        )
    )
    old_mp3 = music / "Artist" / "Owned Album" / "03 - War at 33⅓.mp3"
    old_mp3.parent.mkdir(parents=True, exist_ok=True)
    old_mp3.write_bytes(b"ID3" + b"\x00" * 64)
    db.upsert_library_file(
        LibraryFile(
            id="fil-old",
            track_id="trk-owned",
            file_path=str(old_mp3),
            relative_path="Artist/Owned Album/03 - War at 33⅓.mp3",
            codec="MP3",
            bitrate=192000,
            quality_name="MP3 192",
            size_bytes=67,
            cutoff_met=False,
        )
    )

    # Target album on download lacks the track (e.g. a compilation/reissue), no track_id on download
    db.upsert_library_album(
        LibraryAlbum(id="alb-req", artist_id="art-1", title="Other Edition", year=2015)
    )
    db.upsert_library_track(
        LibraryTrack(
            id="trk-other",
            album_id="alb-req",
            artist_id="art-1",
            title="Different Track",
            duration_seconds=180.0,
            track_number=1,
            disc_number=1,
            monitored=True,
        )
    )
    db.create_active_download(
        ActiveDownload(
            id="dl-1",
            client_id="c1",
            title="Artist - War At 33 1,3 [FLAC]",
            artist="Artist",
            item_type="track",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="h1",
            album_id="alb-req",
            track_id=None,
        )
    )

    dl = staging / "Artist.War.FLAC"
    _flac(dl / "war.flac")
    stats, _ = _run_worker(
        db,
        dl,
        staging,
        {
            "war.flac": {
                "title": "War At 33 1,3",
                "album": "Other Edition",
                "duration": 210.0,
            }
        },
        artist="Artist",
        album="Other Edition",
    )

    assert stats["imported"] == 1
    row = db.get_active_download("dl-1")
    assert row["status"] == DownloadStatus.IMPORTED.value
    assert row["unmatched_files"] == []
    new_file = db.get_library_file_for_track(trk_owned["id"])
    assert new_file is not None
    assert new_file["id"] != "fil-old"
    assert new_file["codec"] == "FLAC"
    assert new_file["cutoff_met"] is True
    assert Path(new_file["file_path"]).exists()
    assert not old_mp3.exists()


# ------------------------------------------------------------------ auto-blocklist wrong version


def _seed_track_hold(
    db: Database,
    music: Path,
    *,
    artist_name: str,
    album_title: str,
    req_title: str,
    req_album: str,
    release_title: str,
) -> None:
    db.upsert_library_artist(LibraryArtist(id="art-1", name=artist_name, path=str(music / artist_name)))
    db.upsert_library_album(LibraryAlbum(id="alb-1", artist_id="art-1", title=album_title, year=1970))
    # Catalog album has another track (no slot for the requested song)
    db.upsert_library_track(
        LibraryTrack(
            id="trk-other",
            album_id="alb-1",
            artist_id="art-1",
            title="Some Other Album Track",
            duration_seconds=200.0,
            track_number=1,
            disc_number=1,
            monitored=True,
        )
    )
    db.create_request(
        MusicRequest(
            id="req-1",
            user_id="u1",
            item_type="track",
            title=req_title,
            artist=artist_name,
            album=req_album,
            status=RequestStatus.APPROVED,
        )
    )
    db.set_request_catalog("req-1", status="seeded", album_id="alb-1")
    db.create_active_download(
        ActiveDownload(
            id="dl-1",
            client_id="c1",
            request_id="req-1",
            title=release_title,
            artist=artist_name,
            item_type="track",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="h1",
            album_id="alb-1",
        )
    )


def test_live_album_file_auto_blocklisted(db: Database, tmp_path: Path):
    music, staging = _init_env(db, tmp_path)
    _seed_track_hold(
        db,
        music,
        artist_name="James Taylor",
        album_title="Sweet Baby James",
        req_title="Steamroller Blues - 2019 Remaster",
        req_album="Sweet Baby James (2019 Remaster)",
        release_title="James.Taylor.Live.At.The.Beacon.Theatre.FLAC",
    )

    dl = staging / "James.Taylor.Live.FLAC"
    _flac(dl / "steamroller.flac")
    mock_search = MagicMock(
        return_value={"success": True, "release": "James Taylor - Steamroller Blues [FLAC]"}
    )

    with patch("trackseerr.acquisition_import.threading.Thread", _InlineThread), \
         patch("trackseerr.acquisition_coordinator.acquisition_coordinator.search_and_grab", mock_search):
        stats, _ = _run_worker(
            db,
            dl,
            staging,
            {
                "steamroller.flac": {
                    "title": "Steamroller Blues",
                    "album": "Live at the Beacon Theatre",
                    "duration": 250.0,
                }
            },
            artist="James Taylor",
            album="Live at the Beacon Theatre",
        )

    assert stats["imported"] == 0
    assert db.get_active_download("dl-1") is None
    assert db.is_blocklisted(release_title="James.Taylor.Live.At.The.Beacon.Theatre.FLAC")
    mock_search.assert_called_once()
    events, _ = db.list_download_history(page=1, page_size=50, sort_dir="desc", event="auto_blocklisted")
    assert len(events) == 1
    assert "Different version (Steamroller Blues / Live at the Beacon Theatre)" in (events[0]["message"] or "")
    assert db.get_kv("auto_reject:req-1") == "1"


def test_same_title_different_album_version_auto_blocklisted(db: Database, tmp_path: Path):
    music, staging = _init_env(db, tmp_path)
    _seed_track_hold(
        db,
        music,
        artist_name="Lauryn Hill",
        album_title="The Miseducation of Lauryn Hill",
        req_title="Intro",
        req_album="The Miseducation of Lauryn Hill",
        release_title="Lauryn.Hill.MTV.Unplugged.Intro.FLAC",
    )

    dl = staging / "Lauryn.Hill.Unplugged.FLAC"
    _flac(dl / "intro.flac")
    mock_search = MagicMock(return_value={"success": False, "message": "Nothing found"})

    with patch("trackseerr.acquisition_import.threading.Thread", _InlineThread), \
         patch("trackseerr.acquisition_coordinator.acquisition_coordinator.search_and_grab", mock_search):
        _run_worker(
            db,
            dl,
            staging,
            {
                "intro.flac": {
                    "title": "Intro",
                    "album": "MTV Unplugged № 2.0",
                    "duration": 140.0,
                }
            },
            artist="Lauryn Hill",
            album="MTV Unplugged № 2.0",
        )

    assert db.get_active_download("dl-1") is None
    assert db.is_blocklisted(release_title="Lauryn.Hill.MTV.Unplugged.Intro.FLAC")
    mock_search.assert_called_once()


def test_right_song_without_slot_stays_held(db: Database, tmp_path: Path):
    music, staging = _init_env(db, tmp_path)
    _seed_track_hold(
        db,
        music,
        artist_name="James Taylor",
        album_title="Sweet Baby James",
        req_title="Steamroller Blues",
        req_album="Sweet Baby James",
        release_title="James.Taylor.Sweet.Baby.James.FLAC",
    )

    dl = staging / "James.Taylor.SBJ.FLAC"
    _flac(dl / "steamroller.flac")
    mock_retry = MagicMock()

    with patch("trackseerr.acquisition_import.activity_service.native_retry_queue_item", mock_retry):
        _run_worker(
            db,
            dl,
            staging,
            {
                "steamroller.flac": {
                    "title": "Steamroller Blues",
                    "album": "Sweet Baby James",
                    "duration": 175.0,
                }
            },
            artist="James Taylor",
            album="Sweet Baby James",
        )

    row = db.get_active_download("dl-1")
    assert row is not None
    assert row["status"] == DownloadStatus.WARNING.value
    assert "manual import required" in (row.get("error_message") or "")
    assert not db.is_blocklisted(release_title="James.Taylor.Sweet.Baby.James.FLAC")
    mock_retry.assert_not_called()


def test_auto_reject_stops_after_three(db: Database, tmp_path: Path):
    music, staging = _init_env(db, tmp_path)
    _seed_track_hold(
        db,
        music,
        artist_name="James Taylor",
        album_title="Sweet Baby James",
        req_title="Steamroller Blues - 2019 Remaster",
        req_album="Sweet Baby James (2019 Remaster)",
        release_title="James.Taylor.Live.4th.Attempt.FLAC",
    )
    db.set_kv("auto_reject:req-1", "3")

    dl = staging / "James.Taylor.Live4.FLAC"
    _flac(dl / "steamroller.flac")
    mock_retry = MagicMock()

    with patch("trackseerr.acquisition_import.activity_service.native_retry_queue_item", mock_retry):
        _run_worker(
            db,
            dl,
            staging,
            {
                "steamroller.flac": {
                    "title": "Steamroller Blues",
                    "album": "Live at the Beacon Theatre",
                    "duration": 250.0,
                }
            },
            artist="James Taylor",
            album="Live at the Beacon Theatre",
        )

    row = db.get_active_download("dl-1")
    assert row is not None
    assert row["status"] == DownloadStatus.WARNING.value
    assert (row.get("error_message") or "").startswith("Wrong version three times — check this one by hand:")
    assert not db.is_blocklisted(release_title="James.Taylor.Live.4th.Attempt.FLAC")
    mock_retry.assert_not_called()


def test_remaster_noise_does_not_trigger_reject(db: Database, tmp_path: Path):
    music, staging = _init_env(db, tmp_path)
    _seed_track_hold(
        db,
        music,
        artist_name="Depeche Mode",
        album_title="Violator",
        req_title="Kaleid - 2006 Remaster",
        req_album="Violator (2006 Remaster)",
        release_title="Depeche.Mode.Violator.Deluxe.FLAC",
    )

    dl = staging / "Depeche.Mode.Violator.Deluxe.FLAC"
    _flac(dl / "kaleid.flac")
    mock_retry = MagicMock()

    with patch("trackseerr.acquisition_import.activity_service.native_retry_queue_item", mock_retry):
        _run_worker(
            db,
            dl,
            staging,
            {
                "kaleid.flac": {
                    "title": "Kaleid",
                    "album": "Violator (Deluxe)",
                    "duration": 257.0,
                }
            },
            artist="Depeche Mode",
            album="Violator (Deluxe)",
        )

    row = db.get_active_download("dl-1")
    assert row is not None
    assert row["status"] == DownloadStatus.WARNING.value
    assert "manual import required" in (row.get("error_message") or "")
    assert not db.is_blocklisted(release_title="Depeche.Mode.Violator.Deluxe.FLAC")
    mock_retry.assert_not_called()


def test_album_download_never_auto_rejected(db: Database, tmp_path: Path):
    music, staging = _init_env(db, tmp_path)
    db.upsert_library_artist(LibraryArtist(id="art-1", name="James Taylor", path=str(music / "James Taylor")))
    db.upsert_library_album(LibraryAlbum(id="alb-1", artist_id="art-1", title="Sweet Baby James", year=1970))
    db.upsert_library_track(
        LibraryTrack(
            id="trk-1",
            album_id="alb-1",
            artist_id="art-1",
            title="Sweet Baby James",
            duration_seconds=200.0,
            track_number=1,
            disc_number=1,
            monitored=True,
        )
    )
    db.create_request(
        MusicRequest(
            id="req-1",
            user_id="u1",
            item_type="album",
            title="Sweet Baby James",
            artist="James Taylor",
            album="Sweet Baby James",
            status=RequestStatus.APPROVED,
        )
    )
    db.create_active_download(
        ActiveDownload(
            id="dl-1",
            client_id="c1",
            request_id="req-1",
            title="James.Taylor.Live.FLAC",
            artist="James Taylor",
            item_type="album",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="h1",
            album_id="alb-1",
        )
    )

    dl = staging / "James.Taylor.Live.FLAC"
    _flac(dl / "steamroller.flac")
    mock_retry = MagicMock()

    with patch("trackseerr.acquisition_import.activity_service.native_retry_queue_item", mock_retry):
        _run_worker(
            db,
            dl,
            staging,
            {
                "steamroller.flac": {
                    "title": "Steamroller Blues",
                    "album": "Live at the Beacon Theatre",
                    "duration": 250.0,
                }
            },
            artist="James Taylor",
            album="Live at the Beacon Theatre",
        )

    row = db.get_active_download("dl-1")
    assert row is not None
    assert row["status"] == DownloadStatus.WARNING.value
    assert not db.is_blocklisted(release_title="James.Taylor.Live.FLAC")
    mock_retry.assert_not_called()


def test_download_without_request_never_auto_rejected(db: Database, tmp_path: Path):
    music, staging = _init_env(db, tmp_path)
    db.upsert_library_artist(LibraryArtist(id="art-1", name="James Taylor", path=str(music / "James Taylor")))
    db.upsert_library_album(LibraryAlbum(id="alb-1", artist_id="art-1", title="Sweet Baby James", year=1970))
    db.upsert_library_track(
        LibraryTrack(
            id="trk-1",
            album_id="alb-1",
            artist_id="art-1",
            title="Sweet Baby James",
            duration_seconds=200.0,
            track_number=1,
            disc_number=1,
            monitored=True,
        )
    )
    db.create_active_download(
        ActiveDownload(
            id="dl-1",
            client_id="c1",
            request_id=None,
            title="James.Taylor.Live.FLAC",
            artist="James Taylor",
            item_type="track",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="h1",
            album_id="alb-1",
        )
    )

    dl = staging / "James.Taylor.Live.FLAC"
    _flac(dl / "steamroller.flac")
    mock_retry = MagicMock()

    with patch("trackseerr.acquisition_import.activity_service.native_retry_queue_item", mock_retry):
        _run_worker(
            db,
            dl,
            staging,
            {
                "steamroller.flac": {
                    "title": "Steamroller Blues",
                    "album": "Live at the Beacon Theatre",
                    "duration": 250.0,
                }
            },
            artist="James Taylor",
            album="Live at the Beacon Theatre",
        )

    row = db.get_active_download("dl-1")
    assert row is not None
    assert row["status"] == DownloadStatus.WARNING.value
    assert not db.is_blocklisted(release_title="James.Taylor.Live.FLAC")
    mock_retry.assert_not_called()


def test_wrong_catalog_link_does_not_reject_right_file(db: Database, tmp_path: Path):
    music, staging = _init_env(db, tmp_path)
    db.upsert_library_artist(LibraryArtist(id="art-1", name="Carmen", path=str(music / "Carmen")))
    db.upsert_library_album(LibraryAlbum(id="alb-1", artist_id="art-1", title="Radio Hits", year=1994))
    db.upsert_library_track(
        LibraryTrack(
            id="trk-other",
            album_id="alb-1",
            artist_id="art-1",
            title="Some Other Track",
            duration_seconds=200.0,
            track_number=1,
            disc_number=1,
            monitored=True,
        )
    )
    db.upsert_library_album(LibraryAlbum(id="alb-cat", artist_id="art-1", title="Time to Move", year=1994))
    db.upsert_library_track(
        LibraryTrack(
            id="trk-cat",
            album_id="alb-cat",
            artist_id="art-1",
            title="Time to Move (extended mix)",
            duration_seconds=316.87,
            track_number=1,
            disc_number=1,
            monitored=True,
        )
    )
    existing = music / "Carmen" / "Time to Move" / "01 - Time to Move (extended mix).flac"
    _flac(existing)
    db.upsert_library_file(
        LibraryFile(
            id="fil-cat",
            track_id="trk-cat",
            file_path=str(existing),
            relative_path="Carmen/Time to Move/01 - Time to Move (extended mix).flac",
            codec="FLAC",
            bitrate=900,
            quality_name="FLAC",
            size_bytes=42,
            cutoff_met=True,
        )
    )
    db.create_request(
        MusicRequest(
            id="req-1",
            user_id="u1",
            item_type="track",
            title="Time To Move",
            artist="Carmen",
            album="",
            status=RequestStatus.APPROVED,
        )
    )
    db.create_active_download(
        ActiveDownload(
            id="dl-1",
            client_id="c1",
            request_id="req-1",
            title="Carmen.Time.To.Move.Radio.FLAC",
            artist="Carmen",
            item_type="track",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="h1",
            album_id="alb-1",
            track_id=None,
        )
    )
    db.set_request_catalog("req-1", status="seeded", track_id="trk-cat", album_id="alb-cat")

    dl = staging / "Carmen.Time.To.Move.FLAC"
    _flac(dl / "time_to_move.flac")
    mock_retry = MagicMock()

    with patch("trackseerr.acquisition_import.activity_service.native_retry_queue_item", mock_retry):
        _run_worker(
            db,
            dl,
            staging,
            {
                "time_to_move.flac": {
                    "title": "Time To Move",
                    "album": "Time To Move",
                    "duration": 191.0,
                }
            },
            artist="Carmen",
            album="Time To Move",
        )

    row = db.get_active_download("dl-1")
    assert row is not None
    assert row["status"] == DownloadStatus.WARNING.value
    assert "manual import required" in (row.get("error_message") or "")
    assert not db.is_blocklisted(release_title="Carmen.Time.To.Move.Radio.FLAC")
    mock_retry.assert_not_called()


def test_live_word_in_album_without_request_album_is_not_a_version(db: Database, tmp_path: Path):
    music, staging = _init_env(db, tmp_path)
    _seed_track_hold(
        db,
        music,
        artist_name="Hole",
        album_title="Some Album",
        req_title="Doll Parts",
        req_album="",
        release_title="Hole.Live.Through.This.Doll.Parts.FLAC",
    )

    dl = staging / "Hole.Live.Through.This.FLAC"
    _flac(dl / "doll_parts.flac")
    mock_retry = MagicMock()

    with patch("trackseerr.acquisition_import.activity_service.native_retry_queue_item", mock_retry):
        _run_worker(
            db,
            dl,
            staging,
            {
                "doll_parts.flac": {
                    "title": "Doll Parts",
                    "album": "Live Through This",
                    "duration": 211.0,
                }
            },
            artist="Hole",
            album="Live Through This",
        )

    row = db.get_active_download("dl-1")
    assert row is not None
    assert row["status"] == DownloadStatus.WARNING.value
    assert "manual import required" in (row.get("error_message") or "")
    assert not db.is_blocklisted(release_title="Hole.Live.Through.This.Doll.Parts.FLAC")
    mock_retry.assert_not_called()


def test_catalog_duration_used_when_same_version(db: Database, tmp_path: Path):
    from trackseerr.acquisition_import import _ImportJob

    music, staging = _init_env(db, tmp_path)
    db.upsert_library_artist(LibraryArtist(id="art-1", name="Artist", path=str(music / "Artist")))
    db.upsert_library_album(LibraryAlbum(id="alb-cat", artist_id="art-1", title="Catalog Album", year=2000))
    db.upsert_library_track(
        LibraryTrack(
            id="trk-cat",
            album_id="alb-cat",
            artist_id="art-1",
            title="Same Song",
            duration_seconds=150.0,
            track_number=1,
            disc_number=1,
            monitored=True,
        )
    )
    db.create_request(
        MusicRequest(
            id="req-1",
            user_id="u1",
            item_type="track",
            title="Same Song",
            artist="Artist",
            album="",
            status=RequestStatus.APPROVED,
        )
    )
    dl_row = db.create_active_download(
        ActiveDownload(
            id="dl-1",
            client_id="c1",
            request_id="req-1",
            title="Artist.Same.Song.300s.FLAC",
            artist="Artist",
            item_type="track",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="h1",
            album_id=None,
            track_id=None,
        )
    )
    db.set_request_catalog("req-1", status="seeded", track_id="trk-cat", album_id="alb-cat")

    held_path = str(staging / "Artist.Same.Song.FLAC" / "same_song.flac")
    job = _ImportJob(
        item=dl_row,
        download_id="dl-1",
        client_id="c1",
        client_config={},
        driver=MagicMock(),
        driver_type="slskd",
        import_mode="move",
        status_dict={},
        target_lookup={},
        db=db,
        req=db.get_request("req-1"),
        held_files=[held_path],
        held_meta={held_path: {"title": "Same Song", "album": "Album", "duration": 300.0}},
        held_msg="manual import required",
    )
    mock_search = MagicMock(return_value={"success": False, "message": "Nothing found"})

    with patch("trackseerr.acquisition_import.threading.Thread", _InlineThread), \
         patch("trackseerr.acquisition_coordinator.acquisition_coordinator.search_and_grab", mock_search):
        rejected = AcquisitionWorker()._handle_wrong_version_hold(db, job)

    assert rejected is True
    assert db.get_active_download("dl-1") is None
    assert db.is_blocklisted(release_title="Artist.Same.Song.300s.FLAC")
    mock_search.assert_called_once()


def test_wanted_backlog_track_wrong_song_auto_rejected(db: Database, tmp_path: Path):
    """Automated Wanted/backlog track grabs (request_id=None, track_id set) auto-blocklist and retry."""
    from trackseerr.acquisition_import import _ImportJob

    music, staging = _init_env(db, tmp_path)
    db.upsert_library_artist(LibraryArtist(id="art-mm", name="Mac Miller", path=str(music / "Mac Miller")))
    db.upsert_library_album(LibraryAlbum(id="alb-kids", artist_id="art-mm", title="K.I.D.S.", year=2010))
    db.upsert_library_track(
        LibraryTrack(
            id="trk-traffic",
            album_id="alb-kids",
            artist_id="art-mm",
            title="Traffic in the Sky",
            duration_seconds=175.0,
            track_number=7,
            disc_number=1,
            monitored=True,
        )
    )
    dl_row = db.create_active_download(
        ActiveDownload(
            id="dl-backlog-1",
            client_id="c1",
            request_id=None,
            title="07 Traffic in the Sky [FLAC 24bit 192kHz]",
            artist="Mac Miller",
            item_type="track",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="h-mm",
            album_id="alb-kids",
            track_id="trk-traffic",
        )
    )

    held_path = str(staging / "07 Traffic in the Sky.flac")
    job = _ImportJob(
        item=dl_row,
        download_id="dl-backlog-1",
        client_id="c1",
        client_config={},
        driver=MagicMock(),
        driver_type="slskd",
        import_mode="move",
        status_dict={},
        target_lookup={},
        db=db,
        req=None,
        held_files=[held_path],
        held_meta={held_path: {"title": "Traffic in the Sky", "album": "K.I.D.S.", "duration": 175.0}},
        wrong_song_files={held_path: {"title": "Don't Mind If I Do", "artist": "Mac Miller", "score": 0.98}},
        held_msg='Wrong song: the audio is "Don\'t Mind If I Do" by Mac Miller, not "Traffic in the Sky"',
    )
    mock_search = MagicMock(return_value={"success": False, "message": "Nothing found"})

    with patch("trackseerr.acquisition_import.threading.Thread", _InlineThread), \
         patch("trackseerr.acquisition_coordinator.acquisition_coordinator.search_and_grab", mock_search):
        rejected = AcquisitionWorker()._handle_wrong_version_hold(db, job)

    assert rejected is True
    assert db.get_kv("auto_reject:track:trk-traffic") == "1"
    assert db.get_active_download("dl-backlog-1") is None
    assert db.is_blocklisted(release_title="07 Traffic in the Sky [FLAC 24bit 192kHz]")
    mock_search.assert_called_once()


def test_manual_interactive_grab_wrong_song_stays_held_for_user(db: Database, tmp_path: Path):
    """A manual interactive grab is never auto-blocklisted; it stays flagged for the user."""
    from trackseerr.acquisition_import import _ImportJob
    from trackseerr.item_history import GrabTrigger, TRIGGER_MANUAL

    music, staging = _init_env(db, tmp_path)
    db.upsert_library_artist(LibraryArtist(id="art-mm", name="Mac Miller", path=str(music / "Mac Miller")))
    db.upsert_library_album(LibraryAlbum(id="alb-kids", artist_id="art-mm", title="K.I.D.S.", year=2010))
    db.upsert_library_track(
        LibraryTrack(
            id="trk-traffic",
            album_id="alb-kids",
            artist_id="art-mm",
            title="Traffic in the Sky",
            duration_seconds=175.0,
            track_number=7,
            disc_number=1,
            monitored=True,
        )
    )
    dl_row = db.create_active_download(
        ActiveDownload(
            id="dl-manual-1",
            client_id="c1",
            request_id=None,
            title="07 Traffic in the Sky [FLAC 24bit 192kHz]",
            artist="Mac Miller",
            item_type="track",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="h-mm-manual",
            album_id="alb-kids",
            track_id="trk-traffic",
        )
    )
    db.record_download_grab(
        "dl-manual-1",
        indexer="Soulseek",
        quality="FLAC 24bit",
        protocol="slskd",
        trigger=GrabTrigger(TRIGGER_MANUAL, ref=None, label="Interactive search"),
    )

    held_path = str(staging / "07 Traffic in the Sky.flac")
    job = _ImportJob(
        item=dl_row,
        download_id="dl-manual-1",
        client_id="c1",
        client_config={},
        driver=MagicMock(),
        driver_type="slskd",
        import_mode="move",
        status_dict={},
        target_lookup={},
        db=db,
        req=None,
        held_files=[held_path],
        held_meta={held_path: {"title": "Traffic in the Sky", "album": "K.I.D.S.", "duration": 175.0}},
        wrong_song_files={held_path: {"title": "Don't Mind If I Do", "artist": "Mac Miller", "score": 0.98}},
        held_msg='Wrong song: the audio is "Don\'t Mind If I Do" by Mac Miller, not "Traffic in the Sky"',
    )
    mock_retry = MagicMock()

    with patch("trackseerr.acquisition_import.activity_service.native_retry_queue_item", mock_retry):
        rejected = AcquisitionWorker()._handle_wrong_version_hold(db, job)

    assert rejected is False
    assert db.get_kv("auto_reject:track:trk-traffic") is None
    assert db.get_active_download("dl-manual-1") is not None
    assert not db.is_blocklisted(release_title="07 Traffic in the Sky [FLAC 24bit 192kHz]")
    mock_retry.assert_not_called()


def test_cross_album_fallback_still_runs_fingerprint_rejection(db: Database, tmp_path: Path):
    """A wrong song matched via cross-album/selected-track fallback must not bypass fingerprint rejection."""
    music, staging = _init_env(db, tmp_path)
    settings = db.get_media_management_settings()
    settings["import_fingerprint"] = "all"
    settings["acoustid_api_key"] = "test-key"
    db.update_media_management_settings(settings)

    db.upsert_library_artist(LibraryArtist(id="art-mm", name="Mac Miller", path=str(music / "Mac Miller")))
    db.upsert_library_album(LibraryAlbum(id="alb-kids", artist_id="art-mm", title="K.I.D.S.", year=2010))
    db.upsert_library_track(
        LibraryTrack(
            id="trk-traffic",
            album_id="alb-kids",
            artist_id="art-mm",
            title="Traffic in the Sky",
            duration_seconds=175.0,
            track_number=7,
            disc_number=1,
            monitored=True,
        )
    )
    db.create_active_download(
        ActiveDownload(
            id="dl-fallback-1",
            client_id="c1",
            request_id=None,
            title="07 Traffic in the Sky (peer2) [FLAC]",
            artist="Mac Miller",
            item_type="track",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="h-fallback",
            album_id="alb-kids",
            track_id="trk-traffic",
        )
    )
    db.set_kv("auto_reject:track:trk-traffic", "3")

    dl = staging / "mm_fallback"
    _flac(dl / "07 Traffic in the Sky (peer2).flac")
    mock_retry = MagicMock()

    with patch("trackseerr.acquisition_import.activity_service.native_retry_queue_item", mock_retry), \
         patch(
             "trackseerr.acquisition_import.fingerprint_verdict",
             return_value={
                 "wrong_song": {"title": "Don't Mind If I Do", "artist": "Mac Miller", "score": 0.97},
                 "acoustid_id": None,
             },
         ):
        _run_worker(
            db,
            dl,
            staging,
            {
                "07 Traffic in the Sky (peer2).flac": {
                    "title": "Traffic in the Sky",
                    "album": "K.I.D.S.",
                    "duration": 175.0,
                    "track_number": 7,
                }
            },
            artist="Mac Miller",
            album="K.I.D.S.",
        )

    row = db.get_active_download("dl-fallback-1")
    assert row is not None
    assert row["status"] == DownloadStatus.WARNING.value
    assert "three times" in (row["error_message"] or "").lower()
    assert db.get_library_file_for_track("trk-traffic") is None
    mock_retry.assert_not_called()


def test_auto_reject_finished_torrent_preserves_seeding_for_seed_cleanup(db: Database, tmp_path: Path):
    """Auto-blocklisting a finished torrent leaves it seeding in the client and hides the row for seed cleanup."""
    from trackseerr.acquisition_import import _ImportJob

    music, staging = _init_env(db, tmp_path)
    db.create_download_client(
        DownloadClientConfig(
            id="c-qbit",
            name="qBit",
            driver_type=DownloadDriverType.QBITTORRENT,
            host_url="http://qbit:8080",
        )
    )
    db.upsert_library_artist(LibraryArtist(id="art-mm", name="Mac Miller", path=str(music / "Mac Miller")))
    db.upsert_library_album(LibraryAlbum(id="alb-kids", artist_id="art-mm", title="K.I.D.S.", year=2010))
    db.upsert_library_track(
        LibraryTrack(
            id="trk-traffic",
            album_id="alb-kids",
            artist_id="art-mm",
            title="Traffic in the Sky",
            duration_seconds=175.0,
            track_number=7,
            disc_number=1,
            monitored=True,
        )
    )
    dl_row = db.create_active_download(
        ActiveDownload(
            id="dl-tor-1",
            client_id="c-qbit",
            request_id=None,
            title="Mac.Miller.Traffic.FLAC",
            artist="Mac Miller",
            item_type="track",
            status=DownloadStatus.COMPLETED.value,
            progress=100.0,
            download_hash="hash-tor-1",
            album_id="alb-kids",
            track_id="trk-traffic",
        )
    )
    db.record_download_grab("dl-tor-1", indexer="TorrentLeech", quality="FLAC 16bit", protocol="torrent")
    dl_row = db.get_active_download("dl-tor-1")
    assert dl_row is not None

    held_path = str(staging / "07 Traffic in the Sky.flac")
    job = _ImportJob(
        item=dl_row,
        download_id="dl-tor-1",
        client_id="c-qbit",
        client_config={},
        driver=MagicMock(),
        driver_type="qbittorrent",
        import_mode="hardlink",
        status_dict={},
        target_lookup={},
        db=db,
        req=None,
        held_files=[held_path],
        held_meta={held_path: {"title": "Traffic in the Sky", "album": "K.I.D.S.", "duration": 175.0}},
        wrong_song_files={held_path: {"title": "Don't Mind If I Do", "artist": "Mac Miller", "score": 0.98}},
        held_msg='Wrong song: the audio is "Don\'t Mind If I Do" by Mac Miller, not "Traffic in the Sky"',
    )
    mock_driver = MagicMock()
    mock_search = MagicMock(return_value={"success": False, "message": "Nothing found"})

    with patch("trackseerr.acquisition_import.threading.Thread", _InlineThread), \
         patch("trackseerr.activity_service.get_acquisition_driver", return_value=mock_driver), \
         patch("trackseerr.acquisition_coordinator.acquisition_coordinator.search_and_grab", mock_search):
        rejected = AcquisitionWorker()._handle_wrong_version_hold(db, job)

    assert rejected is True
    mock_driver.cancel.assert_not_called()
    assert db.is_blocklisted(release_title="Mac.Miller.Traffic.FLAC")
    mock_search.assert_called_once()
    # Hidden from queue, status restored to completed so seed_cleanup tracks it until seed goals are met
    assert db.get_native_queue_item("dl-tor-1") is None
    row = db.get_active_download("dl-tor-1")
    assert row is not None
    assert row["status"] == DownloadStatus.COMPLETED.value
    assert row["hidden_from_queue"] is True


def test_unfinished_warning_torrent_is_still_cancelled_and_deleted(db: Database, tmp_path: Path):
    """A torrent in warning that never finished downloading (< 100%) is still cancelled and deleted."""
    from trackseerr.activity_service import native_delete_queue_item

    _init_env(db, tmp_path)
    db.create_download_client(
        DownloadClientConfig(
            id="c-qbit",
            name="qBit",
            driver_type=DownloadDriverType.QBITTORRENT,
            host_url="http://qbit:8080",
        )
    )
    db.create_active_download(
        ActiveDownload(
            id="dl-tor-partial",
            client_id="c-qbit",
            request_id=None,
            title="Partial.Torrent.FLAC",
            artist="Mac Miller",
            item_type="track",
            status=DownloadStatus.WARNING.value,
            progress=42.0,
            download_hash="hash-tor-partial",
        )
    )
    db.record_download_grab("dl-tor-partial", indexer="TorrentLeech", quality="FLAC 16bit", protocol="torrent")
    mock_driver = MagicMock()
    with patch("trackseerr.activity_service.get_acquisition_driver", return_value=mock_driver):
        native_delete_queue_item(db, "dl-tor-partial", remove_from_client=True, blocklist=True)

    mock_driver.cancel.assert_called_once_with("hash-tor-partial")
    assert db.get_active_download("dl-tor-partial") is None


def test_missing_grab_wrong_song_still_goes_through_wrong_version_hold(db: Database, tmp_path: Path):
    """An admin's Missing > Grab picks the release automatically, so a wrong song is auto-rejected like any wanted grab."""
    from trackseerr.acquisition_import import _ImportJob
    from trackseerr.item_history import GrabTrigger, TRIGGER_WANTED

    music, staging = _init_env(db, tmp_path)
    db.upsert_library_artist(LibraryArtist(id="art-mm", name="Mac Miller", path=str(music / "Mac Miller")))
    db.upsert_library_album(LibraryAlbum(id="alb-kids", artist_id="art-mm", title="K.I.D.S.", year=2010))
    db.upsert_library_track(
        LibraryTrack(
            id="trk-traffic",
            album_id="alb-kids",
            artist_id="art-mm",
            title="Traffic in the Sky",
            duration_seconds=175.0,
            track_number=7,
            disc_number=1,
            monitored=True,
        )
    )
    dl_row = db.create_active_download(
        ActiveDownload(
            id="dl-missing-1",
            client_id="c1",
            request_id=None,
            title="07 Traffic in the Sky [FLAC 24bit 192kHz]",
            artist="Mac Miller",
            item_type="track",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="h-mm-missing",
            album_id="alb-kids",
            track_id="trk-traffic",
        )
    )
    db.record_download_grab(
        "dl-missing-1",
        indexer="Soulseek",
        quality="FLAC 24bit",
        protocol="slskd",
        trigger=GrabTrigger(TRIGGER_WANTED, ref="pl-1", label="Road Trip", actor_user_id="admin-1"),
    )

    held_path = str(staging / "07 Traffic in the Sky.flac")
    job = _ImportJob(
        item=dl_row,
        download_id="dl-missing-1",
        client_id="c1",
        client_config={},
        driver=MagicMock(),
        driver_type="slskd",
        import_mode="move",
        status_dict={},
        target_lookup={},
        db=db,
        req=None,
        held_files=[held_path],
        held_meta={held_path: {"title": "Traffic in the Sky", "album": "K.I.D.S.", "duration": 175.0}},
        wrong_song_files={held_path: {"title": "Don't Mind If I Do", "artist": "Mac Miller", "score": 0.98}},
        held_msg='Wrong song: the audio is "Don\'t Mind If I Do" by Mac Miller, not "Traffic in the Sky"',
    )
    mock_search = MagicMock(return_value={"success": False, "message": "Nothing found"})

    with patch("trackseerr.acquisition_import.threading.Thread", _InlineThread), \
         patch("trackseerr.acquisition_coordinator.acquisition_coordinator.search_and_grab", mock_search):
        rejected = AcquisitionWorker()._handle_wrong_version_hold(db, job)

    assert rejected is True
    assert db.get_kv("auto_reject:track:trk-traffic") == "1"
    assert db.get_active_download("dl-missing-1") is None
    assert db.is_blocklisted(release_title="07 Traffic in the Sky [FLAC 24bit 192kHz]")


def test_third_wrong_version_reject_on_retried_item_has_single_prefix(db: Database, tmp_path: Path):
    from trackseerr.acquisition_import import _ImportJob

    music, staging = _init_env(db, tmp_path)
    _seed_track_hold(
        db,
        music,
        artist_name="James Taylor",
        album_title="Sweet Baby James",
        req_title="Steamroller Blues",
        req_album="Sweet Baby James",
        release_title="James.Taylor.Live.FLAC",
    )
    db.set_kv("auto_reject:req-1", "3")
    dl_row = db.get_active_download("dl-1")
    dl_row["error_message"] = "Retried import onto a matching track"
    held_path = str(staging / "steamroller.flac")
    job = _ImportJob(
        item=dl_row,
        download_id="dl-1",
        client_id="c1",
        client_config={},
        driver=MagicMock(),
        driver_type="slskd",
        import_mode="move",
        status_dict={},
        target_lookup={},
        db=db,
        req=db.get_request("req-1"),
        held_files=[held_path],
        held_meta={held_path: {"title": "Steamroller Blues", "album": "Live", "duration": 250.0}},
        wrong_song_files={},
        held_msg="Retried import: Wrong version",
    )

    rejected = AcquisitionWorker()._handle_wrong_version_hold(db, job)

    assert rejected is True
    updated = db.get_active_download("dl-1")
    assert updated is not None
    err = updated["error_message"] or ""
    assert err.startswith("Retried import: ")
    assert err.count("Retried import: ") == 1


def test_live_folder_file_held_for_studio_track(db: Database, tmp_path: Path):
    music, staging = _init_env(db, tmp_path)
    db.upsert_library_artist(LibraryArtist(id="art-1", name="The Decemberists", path=str(music / "The Decemberists")))
    db.upsert_library_album(LibraryAlbum(id="alb-1", artist_id="art-1", title="The Crane Wife", year=2006))
    db.upsert_library_track(
        LibraryTrack(
            id="trk-1",
            album_id="alb-1",
            artist_id="art-1",
            title="Tongues & Teeth",
            duration_seconds=250.0,
            track_number=1,
            disc_number=1,
            monitored=True,
        )
    )
    db.create_request(
        MusicRequest(
            id="req-1",
            user_id="u1",
            item_type="track",
            title="Tongues & Teeth",
            artist="The Decemberists",
            album="The Crane Wife",
            status=RequestStatus.APPROVED,
        )
    )
    db.set_request_catalog("req-1", status="seeded", track_id="trk-1", album_id="alb-1")
    db.create_active_download(
        ActiveDownload(
            id="dl-1",
            client_id="c1",
            request_id="req-1",
            title="The Decemberists - Tongues & Teeth",
            artist="The Decemberists",
            item_type="track",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="h1",
            album_id="alb-1",
            track_id="trk-1",
        )
    )

    dl = staging / "Here I Am_ Live from the Listening Room"
    _flac(dl / "20 Tongues & Teeth.flac")
    mock_search = MagicMock(return_value={"success": False, "message": "Nothing found"})

    with patch("trackseerr.acquisition_import.threading.Thread", _InlineThread), \
         patch("trackseerr.acquisition_coordinator.acquisition_coordinator.search_and_grab", mock_search):
        stats, _ = _run_worker(
            db,
            dl,
            staging,
            {
                "20 Tongues & Teeth.flac": {
                    "title": "Tongues & Teeth",
                    "album": "",
                    "duration": 250.0,
                }
            },
            artist="The Decemberists",
            album="",
        )

    assert stats["imported"] == 0
    assert db.get_library_file_for_track("trk-1") is None
    assert db.is_blocklisted(release_title="The Decemberists - Tongues & Teeth")
    events, _ = db.list_download_history(page=1, page_size=50, sort_dir="desc", event="auto_blocklisted")
    assert len(events) == 1
    assert "Different version (" in (events[0]["message"] or "")
    assert db.get_kv("auto_reject:req-1") == "1"


def test_live_album_tag_held_without_request_album(db: Database, tmp_path: Path):
    music, staging = _init_env(db, tmp_path)
    _seed_track_hold(
        db,
        music,
        artist_name="Artist",
        album_title="Some Album",
        req_title="Song",
        req_album="",
        release_title="Artist - Song [FLAC]",
    )

    dl = staging / "Artist.Song.FLAC"
    _flac(dl / "song.flac")
    mock_search = MagicMock(return_value={"success": False, "message": "Nothing found"})

    with patch("trackseerr.acquisition_import.threading.Thread", _InlineThread), \
         patch("trackseerr.acquisition_coordinator.acquisition_coordinator.search_and_grab", mock_search):
        stats, _ = _run_worker(
            db,
            dl,
            staging,
            {
                "song.flac": {
                    "title": "Song",
                    "album": "X: Live from Y",
                    "duration": 200.0,
                }
            },
            artist="Artist",
            album="X: Live from Y",
        )

    assert stats["imported"] == 0
    assert db.is_blocklisted(release_title="Artist - Song [FLAC]")
    events, _ = db.list_download_history(page=1, page_size=50, sort_dir="desc", event="auto_blocklisted")
    assert len(events) == 1
    assert "Different version (Song / X: Live from Y)" in (events[0]["message"] or "")


def test_studio_file_in_artist_named_live_not_held(db: Database, tmp_path: Path):
    music, staging = _init_env(db, tmp_path)
    db.upsert_library_artist(LibraryArtist(id="art-live", name="Live", path=str(music / "Live")))
    db.upsert_library_album(LibraryAlbum(id="alb-tc", artist_id="art-live", title="Throwing Copper", year=1994))
    db.upsert_library_track(
        LibraryTrack(
            id="trk-lc",
            album_id="alb-tc",
            artist_id="art-live",
            title="Lightning Crashes",
            duration_seconds=325.0,
            track_number=3,
            disc_number=1,
            monitored=True,
        )
    )
    db.create_request(
        MusicRequest(
            id="req-1",
            user_id="u1",
            item_type="track",
            title="Lightning Crashes",
            artist="Live",
            album="Throwing Copper",
            status=RequestStatus.APPROVED,
        )
    )
    db.set_request_catalog("req-1", status="seeded", track_id="trk-lc", album_id="alb-tc")
    db.create_active_download(
        ActiveDownload(
            id="dl-1",
            client_id="c1",
            request_id="req-1",
            title="Live - Lightning Crashes",
            artist="Live",
            item_type="track",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="h1",
            album_id="alb-tc",
            track_id="trk-lc",
        )
    )

    dl = staging / "Live"
    _flac(dl / "03 Lightning Crashes.flac")
    stats, _ = _run_worker(
        db,
        dl,
        staging,
        {
            "03 Lightning Crashes.flac": {
                "title": "Lightning Crashes",
                "album": "Throwing Copper",
                "track_number": 3,
                "duration": 325.0,
            }
        },
        artist="Live",
        album="Throwing Copper",
    )

    assert stats["imported"] == 1
    assert db.get_library_file_for_track("trk-lc") is not None


def test_wrong_version_slskd_file_deleted_on_retry(db: Database, tmp_path: Path):
    music, staging = _init_env(db, tmp_path)
    _seed_track_hold(
        db,
        music,
        artist_name="James Taylor",
        album_title="Sweet Baby James",
        req_title="Steamroller Blues",
        req_album="Sweet Baby James",
        release_title="James.Taylor.Live.FLAC",
    )

    dl = staging / "James.Taylor.Live.FLAC"
    held_file = dl / "steamroller.flac"
    _flac(held_file)
    mock_search = MagicMock(return_value={"success": False, "message": "Nothing found"})

    with patch("trackseerr.acquisition_import.threading.Thread", _InlineThread), \
         patch("trackseerr.acquisition_coordinator.acquisition_coordinator.search_and_grab", mock_search):
        _run_worker(
            db,
            dl,
            staging,
            {"steamroller.flac": {"title": "Steamroller Blues", "album": "Live at the Beacon", "duration": 250.0}},
            artist="James Taylor",
            album="Live at the Beacon",
        )

    assert not held_file.exists()
    assert not dl.exists()
    assert staging.exists()


def test_wrong_version_torrent_file_kept_and_progress_100(db: Database, tmp_path: Path):
    from trackseerr.acquisition_import import _ImportJob

    music, staging = _init_env(db, tmp_path)
    db.create_download_client(
        DownloadClientConfig(
            id="c-qbit",
            name="qBit",
            driver_type=DownloadDriverType.QBITTORRENT,
            host_url="http://qbit:8080",
        )
    )
    db.upsert_library_artist(LibraryArtist(id="art-mm", name="Mac Miller", path=str(music / "Mac Miller")))
    db.upsert_library_album(LibraryAlbum(id="alb-kids", artist_id="art-mm", title="K.I.D.S.", year=2010))
    db.upsert_library_track(
        LibraryTrack(
            id="trk-traffic",
            album_id="alb-kids",
            artist_id="art-mm",
            title="Traffic in the Sky",
            duration_seconds=175.0,
            track_number=7,
            disc_number=1,
            monitored=True,
        )
    )
    dl_row = db.create_active_download(
        ActiveDownload(
            id="dl-tor-2",
            client_id="c-qbit",
            request_id=None,
            title="Mac.Miller.Traffic.Live.FLAC",
            artist="Mac Miller",
            item_type="track",
            status=DownloadStatus.DOWNLOADING.value,
            progress=0.0,
            download_hash="hash-tor-2",
            album_id="alb-kids",
            track_id="trk-traffic",
        )
    )
    db.record_download_grab("dl-tor-2", indexer="TorrentLeech", quality="FLAC 16bit", protocol="torrent")
    dl_row = db.get_active_download("dl-tor-2")
    assert dl_row is not None

    held_file = staging / "Mac.Miller.Live" / "07 Traffic in the Sky.flac"
    _flac(held_file)
    job = _ImportJob(
        item=dl_row,
        download_id="dl-tor-2",
        client_id="c-qbit",
        client_config={},
        driver=MagicMock(),
        driver_type="qbittorrent",
        import_mode="hardlink",
        status_dict={},
        target_lookup={},
        db=db,
        req=None,
        held_files=[str(held_file)],
        held_meta={str(held_file): {"title": "Traffic in the Sky", "album": "Live from Space", "duration": 175.0}},
        held_msg="Different version (Traffic in the Sky / Live from Space)",
    )
    mock_driver = MagicMock()
    mock_search = MagicMock(return_value={"success": False, "message": "Nothing found"})

    with patch("trackseerr.acquisition_import.threading.Thread", _InlineThread), \
         patch("trackseerr.activity_service.get_acquisition_driver", return_value=mock_driver), \
         patch("trackseerr.acquisition_coordinator.acquisition_coordinator.search_and_grab", mock_search):
        rejected = AcquisitionWorker()._handle_wrong_version_hold(db, job)

    assert rejected is True
    assert held_file.exists()
    mock_driver.cancel.assert_not_called()
    row = db.get_active_download("dl-tor-2")
    assert row is not None
    assert row["progress"] == 100.0
    assert row["status"] == DownloadStatus.COMPLETED.value
    assert row["hidden_from_queue"] is True


def test_wrong_version_hardlinked_file_kept(db: Database, tmp_path: Path):
    music, staging = _init_env(db, tmp_path)
    _seed_track_hold(
        db,
        music,
        artist_name="James Taylor",
        album_title="Sweet Baby James",
        req_title="Steamroller Blues",
        req_album="Sweet Baby James",
        release_title="James.Taylor.Live.FLAC",
    )

    dl = staging / "James.Taylor.Live.FLAC"
    held_file = dl / "steamroller.flac"
    _flac(held_file)
    other_link = tmp_path / "hardlink_copy.flac"
    os.link(held_file, other_link)
    assert held_file.stat().st_nlink == 2
    mock_search = MagicMock(return_value={"success": False, "message": "Nothing found"})

    with patch("trackseerr.acquisition_import.threading.Thread", _InlineThread), \
         patch("trackseerr.acquisition_coordinator.acquisition_coordinator.search_and_grab", mock_search):
        _run_worker(
            db,
            dl,
            staging,
            {"steamroller.flac": {"title": "Steamroller Blues", "album": "Live at the Beacon", "duration": 250.0}},
            artist="James Taylor",
            album="Live at the Beacon",
        )

    assert held_file.exists()


def test_third_strike_keeps_file(db: Database, tmp_path: Path):
    music, staging = _init_env(db, tmp_path)
    _seed_track_hold(
        db,
        music,
        artist_name="James Taylor",
        album_title="Sweet Baby James",
        req_title="Steamroller Blues",
        req_album="Sweet Baby James",
        release_title="James.Taylor.Live.FLAC",
    )
    db.set_kv("auto_reject:req-1", "3")

    dl = staging / "James.Taylor.Live.FLAC"
    held_file = dl / "steamroller.flac"
    _flac(held_file)

    _run_worker(
        db,
        dl,
        staging,
        {"steamroller.flac": {"title": "Steamroller Blues", "album": "Live at the Beacon", "duration": 250.0}},
        artist="James Taylor",
        album="Live at the Beacon",
    )

    assert held_file.exists()
    updated = db.get_active_download("dl-1")
    assert updated is not None
    assert updated["status"] == DownloadStatus.WARNING.value
    assert "Wrong version three times" in (updated["error_message"] or "")


def test_auto_reject_counter_cleared_on_import(db: Database, tmp_path: Path):
    music, staging = _init_env(db, tmp_path)
    db.upsert_library_artist(LibraryArtist(id="art-1", name="Artist", path=str(music / "Artist")))
    db.upsert_library_album(LibraryAlbum(id="alb-1", artist_id="art-1", title="Studio Album", year=2020))
    db.upsert_library_track(
        LibraryTrack(
            id="trk-1",
            album_id="alb-1",
            artist_id="art-1",
            title="Song One",
            duration_seconds=200.0,
            track_number=1,
            disc_number=1,
            monitored=True,
        )
    )
    db.create_request(
        MusicRequest(
            id="req-1",
            user_id="u1",
            item_type="track",
            title="Song One",
            artist="Artist",
            album="Studio Album",
            status=RequestStatus.APPROVED,
        )
    )
    db.set_request_catalog("req-1", status="seeded", track_id="trk-1", album_id="alb-1")
    db.create_active_download(
        ActiveDownload(
            id="dl-1",
            client_id="c1",
            request_id="req-1",
            title="Artist - Song One",
            artist="Artist",
            item_type="track",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="h1",
            album_id="alb-1",
            track_id="trk-1",
        )
    )
    db.set_kv("auto_reject:req-1", "2")
    db.set_kv("auto_reject:track:trk-1", "2")

    dl = staging / "Artist.Studio.FLAC"
    _flac(dl / "01 Song One.flac")
    stats, _ = _run_worker(
        db,
        dl,
        staging,
        {
            "01 Song One.flac": {
                "title": "Song One",
                "album": "Studio Album",
                "track_number": 1,
                "duration": 200.0,
            }
        },
        artist="Artist",
        album="Studio Album",
    )

    assert stats["imported"] == 1
    assert db.get_kv("auto_reject:req-1") is None
    assert db.get_kv("auto_reject:track:trk-1") is None


def test_torrent_wrong_version_not_reimported_after_retire(db: Database, tmp_path: Path):
    """After retiring a finished wrong-version torrent (COMPLETED + hidden), a second poll must not re-import it."""
    music, staging = _init_env(db, tmp_path)
    db.create_download_client(
        DownloadClientConfig(
            id="c-qbit",
            name="qBit",
            driver_type=DownloadDriverType.QBITTORRENT,
            host_url="http://qbit:8080",
        )
    )
    db.upsert_library_artist(LibraryArtist(id="art-1", name="James Taylor", path=str(music / "James Taylor")))
    db.upsert_library_album(LibraryAlbum(id="alb-1", artist_id="art-1", title="Sweet Baby James", year=1970))
    db.upsert_library_track(
        LibraryTrack(
            id="trk-1",
            album_id="alb-1",
            artist_id="art-1",
            title="Steamroller Blues",
            duration_seconds=200.0,
            track_number=4,
            disc_number=1,
            monitored=True,
        )
    )
    db.create_request(
        MusicRequest(
            id="req-1",
            user_id="u1",
            item_type="track",
            title="Steamroller Blues",
            artist="James Taylor",
            album="Sweet Baby James",
            status=RequestStatus.APPROVED,
        )
    )
    db.set_request_catalog("req-1", status="seeded", track_id="trk-1", album_id="alb-1")
    db.create_active_download(
        ActiveDownload(
            id="dl-tor-retire",
            client_id="c-qbit",
            request_id="req-1",
            title="James.Taylor.Live.At.Beacon.FLAC",
            artist="James Taylor",
            item_type="track",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="hash-tor-retire",
            album_id="alb-1",
            track_id="trk-1",
        )
    )
    db.record_download_grab("dl-tor-retire", indexer="TorrentLeech", quality="FLAC 16bit", protocol="torrent")

    dl = staging / "James.Taylor.Live"
    held_file = dl / "steamroller.flac"
    _flac(held_file)

    driver = MagicMock()
    driver.get_status.return_value = {
        "status": DownloadStatus.COMPLETED.value,
        "progress": 100.0,
        "size_bytes": 1,
        "speed_bps": 0,
        "eta_seconds": 0,
        "ratio": 0.2,
        "seeding_time_seconds": 60,
        "source_path": str(dl),
        "error_message": None,
    }
    mock_search = MagicMock(return_value={"success": False, "message": "Nothing found"})

    metas = {
        "steamroller.flac": {
            "title": "Steamroller Blues",
            "album": "Live at the Beacon Theatre",
            "duration": 200.0,
        }
    }

    with patch("trackseerr.acquisition_import.threading.Thread", _InlineThread), \
         patch("trackseerr.acquisition_coordinator.acquisition_coordinator.search_and_grab", mock_search):
        stats1, _ = _run_worker(
            db, dl, staging, metas, artist="James Taylor", album="Live at the Beacon Theatre", driver=driver
        )
        assert stats1["imported"] == 0
        assert db.get_kv("auto_reject:req-1") == "1"
        row1 = db.get_active_download("dl-tor-retire")
        assert row1 is not None
        assert row1["status"] == DownloadStatus.COMPLETED.value
        assert row1["hidden_from_queue"] is True
        assert row1["target_path"] is None

        # Second poll cycle: must take the already-handled seeding path, not re-import or burn strike #2
        stats2, _ = _run_worker(
            db, dl, staging, metas, artist="James Taylor", album="Live at the Beacon Theatre", driver=driver
        )

    assert stats2["imported"] == 0
    assert db.get_kv("auto_reject:req-1") == "1"
    assert mock_search.call_count == 1
    row2 = db.get_active_download("dl-tor-retire")
    assert row2 is not None
    assert row2["status"] == DownloadStatus.COMPLETED.value
    assert row2["hidden_from_queue"] is True
    assert held_file.exists()


def test_hidden_retired_torrent_not_pending():
    """Retired seeding torrents (hidden_from_queue=True) must not block backlog re-searches."""
    from trackseerr.backlog_worker import _pending_active_downloads

    rows = [
        {"id": "dl-retired", "status": DownloadStatus.COMPLETED.value, "placed_files": None, "hidden_from_queue": True},
        {"id": "dl-seeding", "status": DownloadStatus.COMPLETED.value, "placed_files": ["/music/a.flac"], "hidden_from_queue": False},
        {"id": "dl-downloading", "status": DownloadStatus.DOWNLOADING.value, "placed_files": None, "hidden_from_queue": False},
        {"id": "dl-queued", "status": DownloadStatus.QUEUED.value, "placed_files": None, "hidden_from_queue": 0},
    ]
    assert [r["id"] for r in _pending_active_downloads(rows)] == ["dl-downloading", "dl-queued"]


def test_requested_acoustic_version_not_held(db: Database, tmp_path: Path):
    """A request for 'Creep (Acoustic)' linked to studio track 'Creep' must import without being held."""
    music, staging = _init_env(db, tmp_path)
    db.upsert_library_artist(LibraryArtist(id="art-rh", name="Radiohead", path=str(music / "Radiohead")))
    db.upsert_library_album(LibraryAlbum(id="alb-ph", artist_id="art-rh", title="Pablo Honey", year=1993))
    db.upsert_library_track(
        LibraryTrack(
            id="trk-creep",
            album_id="alb-ph",
            artist_id="art-rh",
            title="Creep",
            duration_seconds=238.0,
            track_number=2,
            disc_number=1,
            monitored=True,
        )
    )
    db.create_request(
        MusicRequest(
            id="req-creep",
            user_id="u1",
            item_type="track",
            title="Creep (Acoustic)",
            artist="Radiohead",
            album="Pablo Honey",
            status=RequestStatus.APPROVED,
        )
    )
    db.set_request_catalog("req-creep", status="seeded", track_id="trk-creep", album_id="alb-ph")
    db.create_active_download(
        ActiveDownload(
            id="dl-creep",
            client_id="c1",
            request_id="req-creep",
            title="Radiohead - Creep (Acoustic) [FLAC]",
            artist="Radiohead",
            item_type="track",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="h-creep",
            album_id="alb-ph",
            track_id="trk-creep",
        )
    )

    dl = staging / "Radiohead.Creep.Acoustic.FLAC"
    _flac(dl / "02 Creep (Acoustic).flac")
    stats, _ = _run_worker(
        db,
        dl,
        staging,
        {
            "02 Creep (Acoustic).flac": {
                "title": "Creep (Acoustic)",
                "album": "Pablo Honey",
                "track_number": 2,
                "duration": 255.0,
            }
        },
        artist="Radiohead",
        album="Pablo Honey",
    )

    assert stats["imported"] == 1
    assert db.get_library_file_for_track("trk-creep") is not None
    row = db.get_active_download("dl-creep")
    assert row is not None and row["status"] == DownloadStatus.IMPORTED.value
    assert not db.is_blocklisted(release_title="Radiohead - Creep (Acoustic) [FLAC]")


def test_live_tag_caught_after_cross_album_match(db: Database, tmp_path: Path):
    """Original file title/album tags are checked by _hold_if_different_version even after _cross_album_match overwrites metadata."""
    music, staging = _init_env(db, tmp_path)
    db.upsert_library_artist(LibraryArtist(id="art-jt", name="James Taylor", path=str(music / "James Taylor")))
    # Target album on download lacks the wanted song so import falls through to _cross_album_match.
    db.upsert_library_album(LibraryAlbum(id="alb-gh", artist_id="art-jt", title="Greatest Hits", year=1976))
    db.upsert_library_track(
        LibraryTrack(
            id="trk-other",
            album_id="alb-gh",
            artist_id="art-jt",
            title="Something in the Way She Moves",
            duration_seconds=185.0,
            track_number=1,
            disc_number=1,
            monitored=True,
        )
    )
    # Another album of the same artist has a fileless studio track with matching title & duration.
    db.upsert_library_album(LibraryAlbum(id="alb-sbj", artist_id="art-jt", title="Sweet Baby James", year=1970))
    db.upsert_library_track(
        LibraryTrack(
            id="trk-fire",
            album_id="alb-sbj",
            artist_id="art-jt",
            title="Fire and Rain",
            duration_seconds=200.0,
            track_number=3,
            disc_number=1,
            monitored=True,
        )
    )
    db.create_request(
        MusicRequest(
            id="req-fire",
            user_id="u1",
            item_type="track",
            title="Fire and Rain",
            artist="James Taylor",
            album="Greatest Hits",
            status=RequestStatus.APPROVED,
        )
    )
    db.set_request_catalog("req-fire", status="seeded", album_id="alb-gh")
    db.create_active_download(
        ActiveDownload(
            id="dl-fire",
            client_id="c1",
            request_id="req-fire",
            title="James.Taylor.Fire.And.Rain.Live.FLAC",
            artist="James Taylor",
            item_type="track",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="h-fire",
            album_id="alb-gh",
        )
    )

    dl = staging / "JT.Release"
    _flac(dl / "fire.flac")
    mock_search = MagicMock(return_value={"success": False, "message": "Nothing found"})

    with patch("trackseerr.acquisition_import.threading.Thread", _InlineThread), \
         patch("trackseerr.acquisition_coordinator.acquisition_coordinator.search_and_grab", mock_search):
        stats, _ = _run_worker(
            db,
            dl,
            staging,
            {
                "fire.flac": {
                    "title": "Fire and Rain",
                    "album": "Live at the Beacon Theatre",
                    "duration": 200.0,
                }
            },
            artist="James Taylor",
            album="Live at the Beacon Theatre",
        )

    assert stats["imported"] == 0
    assert db.get_library_file_for_track("trk-fire") is None
    assert db.is_blocklisted(release_title="James.Taylor.Fire.And.Rain.Live.FLAC")
    assert db.get_kv("auto_reject:req-fire") == "1"
    events, _ = db.list_download_history(page=1, page_size=50, sort_dir="desc", event="auto_blocklisted")
    assert len(events) == 1
    assert "Different version (Fire and Rain / Live at the Beacon Theatre)" in (events[0]["message"] or "")


def test_unplugged_album_live_title_not_held(db: Database, tmp_path: Path):
    """When the target album/title allows 'unplugged', a file tagged '(Live)' must not be held."""
    music, staging = _init_env(db, tmp_path)
    db.upsert_library_artist(LibraryArtist(id="art-nirv", name="Nirvana", path=str(music / "Nirvana")))
    db.upsert_library_album(
        LibraryAlbum(id="alb-unp", artist_id="art-nirv", title="MTV Unplugged in New York", year=1994)
    )
    db.upsert_library_track(
        LibraryTrack(
            id="trk-aag",
            album_id="alb-unp",
            artist_id="art-nirv",
            title="About a Girl",
            duration_seconds=217.0,
            track_number=1,
            disc_number=1,
            monitored=True,
        )
    )
    db.create_request(
        MusicRequest(
            id="req-aag",
            user_id="u1",
            item_type="track",
            title="About a Girl",
            artist="Nirvana",
            album="MTV Unplugged in New York",
            status=RequestStatus.APPROVED,
        )
    )
    db.set_request_catalog("req-aag", status="seeded", track_id="trk-aag", album_id="alb-unp")
    db.create_active_download(
        ActiveDownload(
            id="dl-aag",
            client_id="c1",
            request_id="req-aag",
            title="Nirvana - About a Girl (Live) [FLAC]",
            artist="Nirvana",
            item_type="track",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="h-aag",
            album_id="alb-unp",
            track_id="trk-aag",
        )
    )

    dl = staging / "Nirvana.MTV.Unplugged"
    _flac(dl / "01 About a Girl (Live).flac")
    stats, _ = _run_worker(
        db,
        dl,
        staging,
        {
            "01 About a Girl (Live).flac": {
                "title": "About a Girl (Live)",
                "album": "MTV Unplugged in New York",
                "track_number": 1,
                "duration": 217.0,
            }
        },
        artist="Nirvana",
        album="MTV Unplugged in New York",
    )

    assert stats["imported"] == 1
    assert db.get_library_file_for_track("trk-aag") is not None
    row = db.get_active_download("dl-aag")
    assert row is not None and row["status"] == DownloadStatus.IMPORTED.value
    assert not db.is_blocklisted(release_title="Nirvana - About a Girl (Live) [FLAC]")


def test_cleanup_skips_paths_outside_allowed_roots(db: Database, tmp_path: Path):
    """Wrong-version source cleanup only unlinks paths inside allowed_roots and outside the library root."""
    from trackseerr.acquisition_import import _ImportJob
    from trackseerr.download_roots import AllowedRoots

    music, staging = _init_env(db, tmp_path)
    outside = tmp_path / "outside" / "keep_me.flac"
    in_library = music / "Artist" / "Album" / "library_file.flac"
    in_staging = staging / "dl" / "wrong_version.flac"
    _flac(outside)
    _flac(in_library)
    _flac(in_staging)

    worker = AcquisitionWorker()
    worker.allowed_roots = AllowedRoots(roots=[staging.resolve()], library_root=music.resolve())
    job = _ImportJob(
        item={"id": "dl-1"},
        download_id="dl-1",
        client_id="c1",
        client_config={},
        driver=MagicMock(),
        driver_type="slskd",
        import_mode="move",
        status_dict={},
        target_lookup="dl-1",
        db=db,
        root_path=music.resolve(),
        held_files=[str(outside), str(in_library), str(in_staging)],
    )

    worker._cleanup_held_wrong_version_sources(job)

    assert outside.exists()
    assert in_library.exists()
    assert not in_staging.exists()

    # Even if allowed_roots lacks library_root, job.root_path still protects files inside the library.
    worker.allowed_roots = AllowedRoots(roots=[tmp_path.resolve()], library_root=None)
    job.held_files = [str(in_library)]
    worker._cleanup_held_wrong_version_sources(job)
    assert in_library.exists()

    # When allowed_roots is None, nothing is deleted even under staging.
    in_staging_2 = staging / "dl2" / "kept_when_unconfigured.flac"
    _flac(in_staging_2)
    worker.allowed_roots = None
    job.held_files = [str(in_staging_2)]
    worker._cleanup_held_wrong_version_sources(job)
    assert in_staging_2.exists()


def test_cleanup_read_only_noop(db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """READ_ONLY=1 blocks wrong-version source cleanup without deleting files."""
    from trackseerr.acquisition_import import _ImportJob
    from trackseerr.download_roots import AllowedRoots

    music, staging = _init_env(db, tmp_path)
    held = staging / "dl" / "wrong_version.flac"
    _flac(held)

    monkeypatch.setenv("READ_ONLY", "1")
    worker = AcquisitionWorker()
    worker.allowed_roots = AllowedRoots(roots=[staging.resolve()], library_root=music.resolve())
    job = _ImportJob(
        item={"id": "dl-1"},
        download_id="dl-1",
        client_id="c1",
        client_config={},
        driver=MagicMock(),
        driver_type="slskd",
        import_mode="move",
        status_dict={},
        target_lookup="dl-1",
        db=db,
        root_path=music.resolve(),
        held_files=[str(held)],
    )

    worker._cleanup_held_wrong_version_sources(job)

    assert held.exists()
