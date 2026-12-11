"""Regression tests for remaining twin-loop, same-pass duplicate, and Soulseek blocklist paths."""
from __future__ import annotations

import logging
import struct
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from trackseerr.acquisition_coordinator import acquisition_coordinator
from trackseerr.acquisition_worker import AcquisitionWorker
from trackseerr.backlog_worker import WantedBacklogWorker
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
    d = Database(str(tmp_path / "twin_sweep.db"))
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


def test_request_upgrade_twin_settle_marks_request_cutoff_met(tmp_path: Path, db: Database) -> None:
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
    _flac(owner_path, payload=b"owner-16bit-flac")
    db.upsert_library_file(
        LibraryFile(
            id="file-a",
            track_id="trk-a",
            file_path=str(owner_path),
            relative_path=str(owner_path.relative_to(music)),
            codec="FLAC",
            bits_per_sample=16,
            sample_rate=44100,
            quality_name="FLAC 16bit",
            size_bytes=owner_path.stat().st_size,
            cutoff_met=True,
        )
    )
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

    db.create_request(
        MusicRequest(
            id="req-lh",
            user_id="u1",
            item_type="track",
            title="Mine Forever",
            artist="Lord Huron",
            album="Long Lost",
            status=RequestStatus.AVAILABLE,
        )
    )
    db.update_request_quality("req-lh", current_quality="MP3 320", cutoff_met=0)
    assert [r["id"] for r in db.get_cutoff_unmet_requests()] == ["req-lh"]

    db.create_active_download(
        ActiveDownload(
            id="dl-req-twin",
            client_id="c1",
            title="Lord Huron - Mine Forever [FLAC]",
            artist="Lord Huron",
            item_type="track",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="hash-req-twin",
            request_id="req-lh",
            album_id="alb-single",
            track_id="trk-b",
        )
    )

    dl = staging / "Lord.Huron.Mine.Forever.FLAC"
    staged_file = dl / "02 - Mine Forever.flac"
    _flac(staged_file, payload=b"dup-16bit-flac")
    metas = {"02 - Mine Forever.flac": {"title": "Mine Forever", "track_number": 2, "duration": 288.0}}

    _run_worker(db, dl, staging, metas)

    dl_row = db.get_active_download("dl-req-twin")
    assert dl_row is not None
    assert dl_row["status"] == DownloadStatus.IMPORTED.value
    assert db.list_blocklist() == []
    req = db.get_request("req-lh")
    assert req is not None
    assert req["status"] == RequestStatus.AVAILABLE.value
    assert req["cutoff_met"] == 1
    assert req["current_quality"] == "FLAC 16bit"
    assert db.get_cutoff_unmet_requests() == []


def test_album_grab_all_twin_duplicates_not_blocklisted(tmp_path: Path, db: Database) -> None:
    music, staging = _init_settings(db, tmp_path)
    db.upsert_library_artist(LibraryArtist(id="art-lh", name="Lord Huron", path=str(music / "Lord Huron")))
    db.upsert_library_album(
        LibraryAlbum(id="alb-album", artist_id="art-lh", title="Long Lost", year=2021, album_type="Album")
    )
    db.upsert_library_album(
        LibraryAlbum(id="alb-single", artist_id="art-lh", title="Long Lost", year=2021, album_type="Single")
    )
    tracks = [
        ("1", "Mine Forever", "rec-1", 288.0),
        ("2", "Not Dead Yet", "rec-2", 180.0),
    ]
    folder = music / "Lord Huron" / "Long Lost (2021)"
    owner_bytes: dict[Path, bytes] = {}
    for num, title, rec_id, dur in tracks:
        db.upsert_library_track(
            LibraryTrack(
                id=f"trk-a-{num}",
                album_id="alb-album",
                artist_id="art-lh",
                title=title,
                track_number=int(num),
                disc_number=1,
                duration_seconds=dur,
                monitored=True,
                mb_recording_id=rec_id,
            )
        )
        db.upsert_library_track(
            LibraryTrack(
                id=f"trk-b-{num}",
                album_id="alb-single",
                artist_id="art-lh",
                title=title,
                track_number=int(num),
                disc_number=1,
                duration_seconds=dur,
                monitored=True,
                mb_recording_id=rec_id,
            )
        )
        owner_path = folder / f"0{num} - {title}.flac"
        _flac(owner_path, payload=f"owner-{num}".encode())
        owner_bytes[owner_path] = owner_path.read_bytes()
        db.upsert_library_file(
            LibraryFile(
                id=f"file-a-{num}",
                track_id=f"trk-a-{num}",
                file_path=str(owner_path),
                relative_path=str(owner_path.relative_to(music)),
                codec="FLAC",
                bits_per_sample=16,
                sample_rate=44100,
                quality_name="FLAC 16bit",
                size_bytes=owner_path.stat().st_size,
                cutoff_met=True,
            )
        )

    # Album grab: no track_id and no request_id
    db.create_active_download(
        ActiveDownload(
            id="dl-alb-twin",
            client_id="c1",
            title="Lord Huron - Long Lost [FLAC]",
            artist="Lord Huron",
            item_type="album",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="hash-alb-twin",
            album_id="alb-single",
            track_id=None,
            request_id=None,
        )
    )

    dl = staging / "Lord.Huron.Long.Lost.FLAC"
    staged_1 = dl / "01 - Mine Forever.flac"
    staged_2 = dl / "02 - Not Dead Yet.flac"
    _flac(staged_1, payload=b"dup-1")
    _flac(staged_2, payload=b"dup-2")
    metas = {
        "01 - Mine Forever.flac": {"title": "Mine Forever", "track_number": 1, "duration": 288.0},
        "02 - Not Dead Yet.flac": {"title": "Not Dead Yet", "track_number": 2, "duration": 180.0},
    }

    _run_worker(db, dl, staging, metas)

    dl_row = db.get_active_download("dl-alb-twin")
    assert dl_row is not None
    assert dl_row["status"] == DownloadStatus.IMPORTED.value
    assert "Already in library" in (dl_row.get("error_message") or "")
    assert db.list_blocklist() == []
    assert not staged_1.exists()
    assert not staged_2.exists()
    for p, expected in owner_bytes.items():
        assert p.read_bytes() == expected


def test_same_pass_duplicate_file_is_cleaned_from_staging(tmp_path: Path, db: Database) -> None:
    music, staging = _init_settings(db, tmp_path)
    db.upsert_library_artist(LibraryArtist(id="art-lh", name="Lord Huron", path=str(music / "Lord Huron")))
    db.upsert_library_album(
        LibraryAlbum(id="alb-1", artist_id="art-lh", title="Long Lost", year=2021, album_type="Album")
    )
    db.upsert_library_track(
        LibraryTrack(
            id="trk-1",
            album_id="alb-1",
            artist_id="art-lh",
            title="Mine Forever",
            track_number=1,
            disc_number=1,
            duration_seconds=288.0,
            monitored=True,
        )
    )
    # Path 1: catalog expected_tracks present -> second file hits cand_target in job.imported_paths
    db.create_active_download(
        ActiveDownload(
            id="dl-same-pass-1",
            client_id="c1",
            title="Lord Huron - Long Lost [FLAC]",
            artist="Lord Huron",
            item_type="album",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="hash-sp-1",
            album_id="alb-1",
            track_id=None,
        )
    )
    dl1 = staging / "dl-same-pass-1"
    f1a = dl1 / "a" / "01 - Mine Forever.flac"
    f1b = dl1 / "b" / "01 - Mine Forever.flac"
    _flac(f1a, payload=b"first-copy")
    _flac(f1b, payload=b"second-copy")
    metas1 = {"01 - Mine Forever.flac": {"title": "Mine Forever", "year": 2021, "track_number": 1, "duration": 288.0}}

    _run_worker(db, dl1, staging, metas1)

    dl_row1 = db.get_active_download("dl-same-pass-1")
    assert dl_row1 is not None
    assert dl_row1["status"] == DownloadStatus.IMPORTED.value
    dest1 = music / "Lord Huron" / "Long Lost (2021)" / "01 - Mine Forever.flac"
    assert dest1.exists()
    assert dest1.read_bytes().endswith(b"first-copy")
    assert not f1a.exists()
    assert not f1b.exists()

    # Path 2: no catalog expected_tracks -> second file hits _destination_blocks_placement first branch
    db.create_active_download(
        ActiveDownload(
            id="dl-same-pass-2",
            client_id="c1",
            title="Other Artist - Solo Album [FLAC]",
            artist="Other Artist",
            item_type="album",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="hash-sp-2",
        )
    )
    dl2 = staging / "dl-same-pass-2"
    f2a = dl2 / "a" / "01 - Solo Song.flac"
    f2b = dl2 / "b" / "01 - Solo Song.flac"
    _flac(f2a, payload=b"solo-first")
    _flac(f2b, payload=b"solo-second")
    metas2 = {
        "01 - Solo Song.flac": {
            "artist": "Other Artist",
            "album": "Solo Album",
            "year": 2024,
            "title": "Solo Song",
            "track_number": 1,
            "duration": 210.0,
        }
    }

    _run_worker(db, dl2, staging, metas2, default_artist="Other Artist", default_album="Solo Album")

    dl_row2 = db.get_active_download("dl-same-pass-2")
    assert dl_row2 is not None
    assert dl_row2["status"] == DownloadStatus.IMPORTED.value
    assert not f2a.exists()
    assert not f2b.exists()


def test_slskd_no_audio_failure_blocks_peer_scope_only(tmp_path: Path, db: Database) -> None:
    _, staging = _init_settings(db, tmp_path)
    peer_hash = "peerbob::Music%2FLord.Huron.Long.Lost"
    release_title = "Lord Huron - Long Lost [FLAC]"
    db.create_active_download(
        ActiveDownload(
            id="dl-no-audio",
            client_id="c1",
            title=release_title,
            artist="Lord Huron",
            item_type="album",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash=peer_hash,
        )
    )
    # Non-empty folder with no audio files so payload_not_ready sees count > 0 and reaches no-audio failure.
    dl = staging / "Lord.Huron.No.Audio"
    dl.mkdir(parents=True, exist_ok=True)
    (dl / "readme.txt").write_text("no audio here")

    stats, _, _ = _run_worker(db, dl, staging, {})

    assert stats["failed"] == 1
    dl_row = db.get_active_download("dl-no-audio")
    assert dl_row is not None
    assert dl_row["status"] == DownloadStatus.FAILED.value

    bl = db.list_blocklist()
    assert len(bl) == 1
    assert bl[0]["scope"] == "peer"
    assert bl[0]["release_guid"] == peer_hash
    assert not db.is_blocklisted(release_title=release_title)
    assert db.is_blocklisted(release_guid=peer_hash)

    # Also verify _check_placement "nothing imported" failure uses peer scope for slskd.
    peer_hash_2 = "peercarol::Music%2FLord.Huron.Unplaced"
    title_2 = "Lord Huron - Unplaced [FLAC]"
    db.create_active_download(
        ActiveDownload(
            id="dl-unplaced",
            client_id="c1",
            title=title_2,
            artist="Lord Huron",
            item_type="track",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash=peer_hash_2,
        )
    )
    dl2 = staging / "Lord.Huron.Unplaced"
    _flac(dl2 / "01 - Mine Forever.flac", payload=b"unplaced-test")
    metas2 = {"01 - Mine Forever.flac": {"title": "Mine Forever", "track_number": 1, "duration": 288.0}}
    with patch("trackseerr.acquisition_import.build_track_path", return_value=str(tmp_path / "escaped.flac")):
        stats2, _, _ = _run_worker(db, dl2, staging, metas2)

    assert stats2["failed"] == 1
    bl_all = db.list_blocklist()
    unplaced_entries = [b for b in bl_all if b["release_guid"] == peer_hash_2]
    assert len(unplaced_entries) == 1
    assert unplaced_entries[0]["scope"] == "peer"
    assert not db.is_blocklisted(release_title=title_2)
    assert db.is_blocklisted(release_guid=peer_hash_2)


def test_backlog_skips_upgrade_request_owned_at_cutoff(db: Database, caplog: pytest.LogCaptureFixture) -> None:
    db.upsert_user("user-alice", "alice", "alice@plex.tv", is_admin=False)
    db.create_indexer(
        {
            "id": "idx-sweep-upg",
            "name": "Prowlarr",
            "indexer_type": "torznab",
            "host_url": "http://127.0.0.1:9696/1",
            "api_key": "key",
            "enabled": True,
        }
    )
    db.create_download_client(
        {
            "id": "c-sweep-upg",
            "name": "qBit",
            "driver_type": "qbittorrent",
            "host_url": "http://127.0.0.1:8080",
            "enabled": True,
        }
    )
    db.upsert_library_artist({"id": "art-lh", "name": "Lord Huron", "monitored": True})
    db.upsert_library_album({"id": "alb-ll", "artist_id": "art-lh", "title": "Long Lost", "monitored": True})
    db.upsert_library_track(
        {
            "id": "trk-owned",
            "album_id": "alb-ll",
            "artist_id": "art-lh",
            "title": "Mine Forever",
            "monitored": True,
        }
    )
    db.upsert_library_file(
        {
            "track_id": "trk-owned",
            "file_path": "/music/Lord Huron/Long Lost (2021)/02 - Mine Forever.flac",
            "quality_name": "FLAC 16bit",
            "cutoff_met": True,
        }
    )

    db.create_request(
        MusicRequest(
            id="req-upg-1",
            user_id="user-alice",
            item_type="track",
            title="Mine Forever",
            artist="Lord Huron",
            album="Long Lost",
            status=RequestStatus.AVAILABLE,
        )
    )
    db.update_request_quality("req-upg-1", current_quality="MP3 320", cutoff_met=0)
    assert [r["id"] for r in db.get_cutoff_unmet_requests()] == ["req-upg-1"]

    worker = WantedBacklogWorker()
    worker.pace_delay = 0.01
    mock_grab = MagicMock(return_value={"success": True, "download_id": "dl-auto-upg"})

    with caplog.at_level(logging.INFO, logger="trackseerr.backlog_worker"), \
         patch.object(acquisition_coordinator, "search_and_grab", mock_grab):
        stats = worker.poll_once(db)

    assert mock_grab.call_count == 0
    assert stats["items_grabbed"] == 0
    req = db.get_request("req-upg-1")
    assert req is not None
    assert req["cutoff_met"] == 1
    assert req["current_quality"] == "FLAC 16bit"
    assert db.get_cutoff_unmet_requests() == []
    assert any("Request req-upg-1 already at cutoff via Mine Forever" in rec.message for rec in caplog.records)


def test_cutoff_same_album_twin_with_different_length_still_listed(db: Database) -> None:
    db.upsert_library_artist({"id": "ar-v", "name": "Artist V", "clean_name": "artist v", "monitored": True})
    db.upsert_library_album(
        {"id": "al-a", "artist_id": "ar-v", "title": "Track Album", "clean_title": "track album", "year": 2022, "monitored": True}
    )
    db.upsert_library_track(
        {
            "id": "t-a",
            "album_id": "al-a",
            "artist_id": "ar-v",
            "title": "Midnight Drive",
            "clean_title": "midnight drive",
            "mb_recording_id": None,
            "track_number": 1,
            "disc_number": 1,
            "duration_seconds": 388.0,
            "monitored": True,
        }
    )
    # Seed second track with duration=None first so upsert_library_track does not merge them, then set 199.0s.
    db.upsert_library_track(
        {
            "id": "t-b",
            "album_id": "al-a",
            "artist_id": "ar-v",
            "title": "Midnight Drive",
            "clean_title": "midnight drive",
            "mb_recording_id": None,
            "track_number": 1,
            "disc_number": 1,
            "duration_seconds": None,
            "monitored": True,
        }
    )
    db.conn.execute("UPDATE library_tracks SET duration_seconds = ? WHERE id = ?", (199.0, "t-b"))
    db.conn.commit()

    db.upsert_library_file(
        {
            "id": "f-a",
            "track_id": "t-a",
            "file_path": "/m/Artist V/Track Album (2022)/01 - Midnight Drive.flac",
            "relative_path": "Artist V/Track Album (2022)/01 - Midnight Drive.flac",
            "codec": "FLAC",
            "quality_name": "FLAC 16bit",
            "size_bytes": 100,
            "cutoff_met": True,
        }
    )
    db.upsert_library_file(
        {
            "id": "f-b",
            "track_id": "t-b",
            "file_path": "/m/Artist V/Track Album (2022)/01 - Midnight Drive.mp3",
            "relative_path": "Artist V/Track Album (2022)/01 - Midnight Drive.mp3",
            "codec": "MP3",
            "quality_name": "MP3 192",
            "size_bytes": 50,
            "cutoff_met": False,
        }
    )

    assert [r["track_id"] for r in db.get_cutoff_unmet_catalog_tracks()] == ["t-b"]
    rows, total = db.list_wanted("cutoff", 1, 50, "artist", "asc")
    assert [r["track_id"] for r in rows] == ["t-b"] and total == 1
    assert [r["track_id"] for r in db.list_wanted_search_targets(kind="cutoff")] == ["t-b"]
