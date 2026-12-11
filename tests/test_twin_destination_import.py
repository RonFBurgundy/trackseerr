"""Tests for twin-destination classification during download import."""
from __future__ import annotations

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
    NotificationEvent,
    QualityProfile,
    QualityProfileItem,
)
from trackseerr.storage import Database


def _flac(path: Path, payload: bytes = b"") -> None:
    sr = struct.pack(">BBBBBI", 0x0A, 0xC4, 0x42, 0xF0, 0x00, 44100)
    streaminfo = struct.pack(">HH3s3s", 4096, 4096, b"\x00\x00\x00", b"\x00\x00\x00") + sr + b"\x00" * 16
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"fLaC\x80\x00\x00\x22" + streaminfo + payload)


def _mp3(path: Path, payload: bytes = b"") -> None:
    frame = b"\xff\xfb\x90\x00" + b"\x00" * 413
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(frame * 2 + payload)


@pytest.fixture
def db(tmp_path: Path):
    d = Database(str(tmp_path / "twin_dest.db"))
    yield d
    d.close()


def _init_settings(db: Database, tmp_path: Path) -> tuple[Path, Path]:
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
            "seed_complete_action": "remove",
            "standard_track_format": "{Album Title} ({Release Year})/{track:00} - {Track Title}",
        }
    )
    db.create_download_client(
        DownloadClientConfig(id="c1", name="C", driver_type=DownloadDriverType.SLSKD, host_url="http://slskd:5030")
    )
    return music, staging


def _seed_lord_huron_twins(
    db: Database,
    tmp_path: Path,
    *,
    owner_quality: str = "FLAC 16bit",
    owner_bits: int = 16,
    owner_cutoff_met: bool = True,
    wanted_has_mp3: bool = True,
) -> tuple[Path, Path, Path, Path]:
    music, staging = _init_settings(db, tmp_path)
    db.upsert_library_artist(LibraryArtist(id="art-lh", name="Lord Huron", path=str(music / "Lord Huron")))
    db.upsert_library_album(
        LibraryAlbum(id="alb-album", artist_id="art-lh", title="Long Lost", year=2021, album_type="Album")
    )
    db.upsert_library_album(
        LibraryAlbum(id="alb-single", artist_id="art-lh", title="Long Lost", year=2021, album_type="Single")
    )
    mb_rec_id = "rec-mine-forever-1111"
    db.upsert_library_track(
        LibraryTrack(
            id="trk-a",
            album_id="alb-album",
            artist_id="art-lh",
            title="Mine Forever",
            track_number=2,
            disc_number=1,
            duration_seconds=288.0,
            monitored=True,
            mb_recording_id=mb_rec_id,
        )
    )
    db.upsert_library_track(
        LibraryTrack(
            id="trk-b",
            album_id="alb-single",
            artist_id="art-lh",
            title="Mine Forever",
            track_number=2,
            disc_number=1,
            duration_seconds=288.0,
            monitored=True,
            mb_recording_id=mb_rec_id,
        )
    )

    folder = music / "Lord Huron" / "Long Lost (2021)"
    owner_path = folder / "02 - Mine Forever.flac"
    _flac(owner_path, payload=b"owner-original-bytes")
    db.upsert_library_file(
        LibraryFile(
            id="file-a",
            track_id="trk-a",
            file_path=str(owner_path),
            relative_path=str(owner_path.relative_to(music)),
            codec="FLAC",
            bits_per_sample=owner_bits,
            sample_rate=44100,
            quality_name=owner_quality,
            size_bytes=owner_path.stat().st_size,
            cutoff_met=owner_cutoff_met,
        )
    )

    if wanted_has_mp3:
        mp3_path = folder / "02 - Mine Forever.mp3"
        _mp3(mp3_path, payload=b"old-mp3")
        db.upsert_library_file(
            LibraryFile(
                id="file-b",
                track_id="trk-b",
                file_path=str(mp3_path),
                relative_path=str(mp3_path.relative_to(music)),
                codec="MP3",
                bitrate=320,
                quality_name="MP3 320",
                size_bytes=mp3_path.stat().st_size,
                cutoff_met=False,
            )
        )

    db.create_active_download(
        ActiveDownload(
            id="dl-1",
            client_id="c1",
            title="Lord Huron - Mine Forever [FLAC]",
            artist="Lord Huron",
            item_type="track",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="hash-lh-1",
            album_id="alb-single",
            track_id="trk-b",
        )
    )
    return music, staging, owner_path, folder


def _run_worker(
    db: Database,
    dl: Path,
    staging: Path,
    metas: dict[str, dict[str, Any]],
    *,
    default_artist: str = "Lord Huron",
    default_album: str = "Long Lost",
) -> tuple[dict[str, int], MagicMock, MagicMock]:
    driver = MagicMock()
    driver.get_status.return_value = {
        "status": DownloadStatus.COMPLETED.value,
        "progress": 100.0,
        "size_bytes": 1024,
        "speed_bps": 0,
        "eta_seconds": 0,
        "source_path": str(dl),
        "error_message": None,
    }

    def inspect(path: Path | str) -> dict[str, Any]:
        base = {
            "artist": default_artist,
            "album": default_album,
            "disc_number": 1,
            "codec": "FLAC",
            "bits_per_sample": 16,
            "bitrate": 900,
            "sample_rate": 44100,
            "extension": ".flac",
        }
        return {**base, **metas.get(Path(path).name, {})}

    with patch("trackseerr.acquisition_worker.get_acquisition_driver", return_value=driver), \
         patch("trackseerr.acquisition_import.inspect_audio_file", side_effect=inspect), \
         patch("trackseerr.acquisition_catalog.inspect_audio_file", side_effect=inspect), \
         patch("trackseerr.acquisition_worker.inspect_audio_file", side_effect=inspect), \
         patch("trackseerr.track_matching.fingerprint_and_lookup", return_value={"status": "no_result", "matches": []}), \
         patch("trackseerr.acquisition_import.notification_dispatcher.dispatch") as mock_dispatch:
        stats = AcquisitionWorker().poll_once(db=db, staging_dir=str(staging))
    return stats, driver, mock_dispatch


def test_twin_album_and_single_same_folder_settles_as_duplicate(tmp_path: Path, db: Database):
    _, staging, owner_path, _ = _seed_lord_huron_twins(db, tmp_path)
    original_bytes = owner_path.read_bytes()

    dl = staging / "Lord.Huron.Mine.Forever.FLAC"
    staged_file = dl / "02 - Mine Forever.flac"
    _flac(staged_file, payload=b"new-duplicate-16bit")

    metas = {
        "02 - Mine Forever.flac": {
            "title": "Mine Forever",
            "track_number": 2,
            "duration": 288.0,
            "bits_per_sample": 16,
        }
    }

    _, driver, mock_dispatch = _run_worker(db, dl, staging, metas)

    dl_row = db.get_active_download("dl-1")
    assert dl_row is not None
    assert dl_row["status"] == DownloadStatus.IMPORTED.value
    assert "Already in library" in (dl_row.get("error_message") or "")
    assert db.list_blocklist() == []
    failed_events = [
        call.args[0]
        for call in mock_dispatch.call_args_list
        if call.args and call.args[0] == NotificationEvent.DOWNLOAD_FAILED
    ]
    assert failed_events == []
    assert owner_path.exists()
    assert owner_path.read_bytes() == original_bytes
    assert not staged_file.exists()
    driver.cleanup_completed.assert_called_once()


def test_twin_strict_upgrade_replaces_owner_file(tmp_path: Path, db: Database):
    music, staging, owner_path, _ = _seed_lord_huron_twins(
        db,
        tmp_path,
        owner_quality="FLAC",
        owner_bits=16,
        owner_cutoff_met=False,
        wanted_has_mp3=False,
    )
    db.upsert_quality_profile(
        QualityProfile(
            id="qp-hires",
            name="Hi-Res",
            cutoff="FLAC 24bit",
            items=[
                QualityProfileItem(quality="FLAC 24bit", allowed=True, weight=1000),
                QualityProfileItem(quality="FLAC 16bit", allowed=True, weight=900),
                QualityProfileItem(quality="MP3 320", allowed=True, weight=500),
            ],
            is_default=True,
        )
    )
    original_bytes = owner_path.read_bytes()

    dl = staging / "Lord.Huron.Mine.Forever.24bit.FLAC"
    staged_file = dl / "02 - Mine Forever.flac"
    _flac(staged_file, payload=b"upgraded-24bit-bytes")

    metas = {
        "02 - Mine Forever.flac": {
            "title": "Mine Forever",
            "track_number": 2,
            "duration": 288.0,
            "bits_per_sample": 24,
            "sample_rate": 96000,
        }
    }

    stats, _, _ = _run_worker(db, dl, staging, metas)

    assert stats["imported"] == 1
    dl_row = db.get_active_download("dl-1")
    assert dl_row is not None
    assert dl_row["status"] == DownloadStatus.IMPORTED.value
    assert owner_path.exists()
    assert owner_path.read_bytes().endswith(b"upgraded-24bit-bytes")

    file_row = db.get_library_file_by_path(str(owner_path))
    assert file_row is not None
    assert file_row["track_id"] == "trk-a"
    assert file_row["bits_per_sample"] == 24

    recycled_matches = list((music / ".trackseerr-recycle").rglob("02 - Mine Forever.flac"))
    assert len(recycled_matches) == 1
    assert recycled_matches[0].read_bytes() == original_bytes
    assert db.list_blocklist() == []


def test_same_album_twin_rows_without_mbid_settle_as_duplicate(tmp_path: Path, db: Database):
    music, staging = _init_settings(db, tmp_path)
    db.upsert_library_artist(LibraryArtist(id="art-c", name="Cloonee", path=str(music / "Cloonee")))
    db.upsert_library_album(LibraryAlbum(id="alb-gg", artist_id="art-c", title="Good Girl", year=2023))
    db.upsert_library_track(
        LibraryTrack(
            id="trk-gg-owner",
            album_id="alb-gg",
            artist_id="art-c",
            title="Good Girl",
            track_number=1,
            disc_number=1,
            duration_seconds=181.41,
            monitored=True,
            mb_recording_id=None,
        )
    )
    # Seed a twin row in the same album with duration=None first so upsert does not merge them.
    db.upsert_library_track(
        LibraryTrack(
            id="trk-gg-wanted",
            album_id="alb-gg",
            artist_id="art-c",
            title="Good Girl",
            track_number=1,
            disc_number=1,
            duration_seconds=None,
            monitored=True,
            mb_recording_id="rec-cloonee-1",
        )
    )
    db.conn.execute("UPDATE library_tracks SET duration_seconds = ? WHERE id = ?", (181.411, "trk-gg-wanted"))
    db.conn.commit()

    owner_path = music / "Cloonee" / "Good Girl (2023)" / "01 - Good Girl.flac"
    _flac(owner_path, payload=b"cloonee-owner")
    db.upsert_library_file(
        LibraryFile(
            id="file-gg",
            track_id="trk-gg-owner",
            file_path=str(owner_path),
            relative_path=str(owner_path.relative_to(music)),
            codec="FLAC",
            bits_per_sample=16,
            quality_name="FLAC 16bit",
            size_bytes=owner_path.stat().st_size,
            cutoff_met=True,
        )
    )
    db.create_active_download(
        ActiveDownload(
            id="dl-gg",
            client_id="c1",
            title="Cloonee - Good Girl [FLAC]",
            artist="Cloonee",
            item_type="track",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="hash-gg",
            album_id="alb-gg",
            track_id="trk-gg-wanted",
        )
    )

    dl = staging / "Cloonee.Good.Girl.FLAC"
    staged_file = dl / "01 - Good Girl.flac"
    _flac(staged_file, payload=b"cloonee-dup")
    metas = {"01 - Good Girl.flac": {"title": "Good Girl", "track_number": 1, "duration": 181.411}}

    _run_worker(db, dl, staging, metas, default_artist="Cloonee", default_album="Good Girl")

    dl_row = db.get_active_download("dl-gg")
    assert dl_row is not None
    assert dl_row["status"] == DownloadStatus.IMPORTED.value
    assert "Already in library" in (dl_row.get("error_message") or "")
    assert db.list_blocklist() == []
    assert owner_path.exists()
    assert not staged_file.exists()


def test_different_version_on_destination_is_held_not_failed(tmp_path: Path, db: Database):
    music, staging = _init_settings(db, tmp_path)
    db.upsert_library_artist(LibraryArtist(id="art-v", name="Artist V", path=str(music / "Artist V")))
    db.upsert_library_album(LibraryAlbum(id="alb-v", artist_id="art-v", title="Track Album", year=2022))
    db.upsert_library_track(
        LibraryTrack(
            id="trk-v-owner",
            album_id="alb-v",
            artist_id="art-v",
            title="Midnight Drive",
            track_number=1,
            disc_number=1,
            duration_seconds=388.0,
            monitored=True,
            mb_recording_id="rec-extended-388",
        )
    )
    db.upsert_library_track(
        LibraryTrack(
            id="trk-v-wanted",
            album_id="alb-v",
            artist_id="art-v",
            title="Midnight Drive",
            track_number=1,
            disc_number=1,
            duration_seconds=None,
            monitored=True,
            mb_recording_id=None,
        )
    )
    db.conn.execute("UPDATE library_tracks SET duration_seconds = ? WHERE id = ?", (199.0, "trk-v-wanted"))
    db.conn.commit()

    owner_path = music / "Artist V" / "Track Album (2022)" / "01 - Midnight Drive.flac"
    _flac(owner_path, payload=b"extended-388s")
    db.upsert_library_file(
        LibraryFile(
            id="file-v-owner",
            track_id="trk-v-owner",
            file_path=str(owner_path),
            relative_path=str(owner_path.relative_to(music)),
            codec="FLAC",
            bits_per_sample=16,
            quality_name="FLAC 16bit",
            size_bytes=owner_path.stat().st_size,
            cutoff_met=True,
        )
    )
    db.create_active_download(
        ActiveDownload(
            id="dl-v",
            client_id="c1",
            title="Artist V - Midnight Drive [FLAC]",
            artist="Artist V",
            item_type="track",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="hash-v",
            album_id="alb-v",
            track_id="trk-v-wanted",
        )
    )

    dl = staging / "Artist.V.Midnight.Drive.FLAC"
    staged_file = dl / "01 - Midnight Drive.flac"
    _flac(staged_file, payload=b"radio-199s")
    metas = {"01 - Midnight Drive.flac": {"title": "Midnight Drive", "track_number": 1, "duration": 199.0}}

    _run_worker(db, dl, staging, metas, default_artist="Artist V", default_album="Track Album")

    dl_row = db.get_active_download("dl-v")
    assert dl_row is not None
    assert dl_row["status"] == DownloadStatus.WARNING.value
    assert dl_row["error_message"] == (
        "The file's place in the library already holds 'Midnight Drive' — check whether it's a different version"
    )
    assert db.list_blocklist() == []
    assert owner_path.exists()
    assert staged_file.exists()


def test_wrong_recording_id_owner_is_not_twin(tmp_path: Path, db: Database):
    music, staging = _init_settings(db, tmp_path)
    db.upsert_library_artist(LibraryArtist(id="art-lp", name="Linkin Park", path=str(music / "Linkin Park")))
    db.upsert_library_album(LibraryAlbum(id="alb-ht", artist_id="art-lp", title="Hybrid Theory", year=2000))
    shared_mbid = "rec-wrongly-shared-mbid"
    db.upsert_library_track(
        LibraryTrack(
            id="trk-plaster",
            album_id="alb-ht",
            artist_id="art-lp",
            title="Plaster",
            track_number=2,
            disc_number=1,
            duration_seconds=156.0,
            monitored=True,
            mb_recording_id=shared_mbid,
        )
    )
    db.upsert_library_track(
        LibraryTrack(
            id="trk-osc",
            album_id="alb-ht",
            artist_id="art-lp",
            title="One Step Closer",
            track_number=2,
            disc_number=1,
            duration_seconds=156.0,
            monitored=True,
            mb_recording_id=shared_mbid,
        )
    )

    # Owner's file sits at the path where "One Step Closer" will render.
    owner_path = music / "Linkin Park" / "Hybrid Theory (2000)" / "02 - One Step Closer.flac"
    _flac(owner_path, payload=b"plaster-audio")
    db.upsert_library_file(
        LibraryFile(
            id="file-plaster",
            track_id="trk-plaster",
            file_path=str(owner_path),
            relative_path=str(owner_path.relative_to(music)),
            codec="FLAC",
            bits_per_sample=16,
            quality_name="FLAC 16bit",
            size_bytes=owner_path.stat().st_size,
            cutoff_met=True,
        )
    )
    db.create_active_download(
        ActiveDownload(
            id="dl-osc",
            client_id="c1",
            title="Linkin Park - One Step Closer [FLAC]",
            artist="Linkin Park",
            item_type="track",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="hash-osc",
            album_id="alb-ht",
            track_id="trk-osc",
        )
    )

    dl = staging / "Linkin.Park.One.Step.Closer.FLAC"
    staged_file = dl / "02 - One Step Closer.flac"
    _flac(staged_file, payload=b"osc-audio")
    metas = {"02 - One Step Closer.flac": {"title": "One Step Closer", "track_number": 2, "duration": 156.0}}

    _run_worker(db, dl, staging, metas, default_artist="Linkin Park", default_album="Hybrid Theory")

    dl_row = db.get_active_download("dl-osc")
    assert dl_row is not None
    assert dl_row["status"] == DownloadStatus.WARNING.value
    assert dl_row["error_message"] == (
        "The file's place in the library already holds 'Plaster' — check whether it's a different version"
    )
    assert db.list_blocklist() == []
    assert owner_path.exists()
    assert staged_file.exists()


def test_nothing_placed_message_is_plain(tmp_path: Path, db: Database):
    music, staging = _init_settings(db, tmp_path)
    db.upsert_library_artist(LibraryArtist(id="art-p", name="Plain Artist", path=str(music / "Plain Artist")))
    db.upsert_library_album(LibraryAlbum(id="alb-p", artist_id="art-p", title="Plain Album", year=2024))
    db.upsert_library_track(
        LibraryTrack(
            id="trk-p",
            album_id="alb-p",
            artist_id="art-p",
            title="Plain Song",
            track_number=1,
            disc_number=1,
            duration_seconds=200.0,
            monitored=True,
        )
    )
    db.create_active_download(
        ActiveDownload(
            id="dl-plain",
            client_id="c1",
            title="Plain Artist - Plain Song [FLAC]",
            artist="Plain Artist",
            item_type="track",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="hash-plain",
            album_id="alb-p",
            track_id="trk-p",
        )
    )

    dl = staging / "Plain.Artist.Plain.Song.FLAC"
    staged_file = dl / "01 - Plain Song.flac"
    _flac(staged_file, payload=b"plain-audio")
    metas = {"01 - Plain Song.flac": {"title": "Plain Song", "track_number": 1, "duration": 200.0}}

    with patch.object(AcquisitionWorker, "_destination_blocks_placement", return_value="block"):
        stats, _, _ = _run_worker(db, dl, staging, metas, default_artist="Plain Artist", default_album="Plain Album")

    assert stats["failed"] == 1
    dl_row = db.get_active_download("dl-plain")
    assert dl_row is not None
    assert dl_row["status"] == DownloadStatus.FAILED.value
    assert dl_row["error_message"] == "No file could be placed in the library"
