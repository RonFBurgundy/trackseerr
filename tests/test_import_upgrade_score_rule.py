"""Tests for score-based same-tier upgrade checks during download import."""
from __future__ import annotations

import struct
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from trackseerr import backlog_worker, slskd_challenges
from trackseerr.acquisition_coordinator import _to_quality_profile
from trackseerr.acquisition_import import NOT_BETTER_DISCARD_MESSAGE, _ImportJob, _PollContext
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
    NotificationEvent,
    QualityProfile,
    QualityProfileItem,
    RequestStatus,
)
from trackseerr.storage import Database
from trackseerr.upgrade_floor import current_upgrade_floor


def _flac(path: Path, payload: bytes = b"") -> None:
    sr = struct.pack(">BBBBBI", 0x0A, 0xC4, 0x42, 0xF0, 0x00, 44100)
    streaminfo = struct.pack(">HH3s3s", 4096, 4096, b"\x00\x00\x00", b"\x00\x00\x00") + sr + b"\x00" * 16
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"fLaC\x80\x00\x00\x22" + streaminfo + payload)


@pytest.fixture
def db(tmp_path: Path):
    d = Database(str(tmp_path / "import_upgrade.db"))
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


def _seed_track(
    db: Database,
    tmp_path: Path,
    *,
    imported_release_title: str | None = None,
    cutoff_met: bool = False,
) -> tuple[Path, Path, Path]:
    music, staging = _init_settings(db, tmp_path)
    db.upsert_quality_profile(
        QualityProfile(
            id="qp-score",
            name="Score Profile",
            cutoff="FLAC 24bit",
            items=[
                QualityProfileItem(quality="FLAC 24bit", allowed=True, weight=1000),
                QualityProfileItem(quality="FLAC 16bit", allowed=True, weight=900),
                QualityProfileItem(quality="MP3 320", allowed=True, weight=500),
            ],
            custom_formats=[{"name": "WEB", "pattern": r"\bWEB\b", "score": 50, "negate": False}],
            min_upgrade_format_score=1,
            is_default=True,
        )
    )
    db.upsert_library_artist(LibraryArtist(id="art-cp", name="Crazy P", path=str(music / "Crazy P")))
    db.upsert_library_album(
        LibraryAlbum(id="alb-hb", artist_id="art-cp", title="Heartbreaker", year=2011, album_type="Single")
    )
    db.upsert_library_track(
        LibraryTrack(
            id="trk-hb",
            album_id="alb-hb",
            artist_id="art-cp",
            title="Heartbreaker (Huxley Remix)",
            track_number=1,
            disc_number=1,
            duration_seconds=410.0,
            monitored=True,
        )
    )
    existing_path = music / "Crazy P" / "Heartbreaker (2011)" / "01 - Heartbreaker (Huxley Remix).flac"
    _flac(existing_path, payload=b"original-16bit")
    db.upsert_library_file(
        LibraryFile(
            id="file-hb",
            track_id="trk-hb",
            file_path=str(existing_path),
            relative_path=str(existing_path.relative_to(music)),
            codec="FLAC",
            bits_per_sample=16,
            sample_rate=44100,
            quality_name="FLAC 16bit",
            size_bytes=existing_path.stat().st_size,
            cutoff_met=cutoff_met,
        )
    )
    if imported_release_title is not None:
        db.record_download_event("imported", track_id="trk-hb", release_title=imported_release_title)
    return music, staging, existing_path


def _run_worker(
    db: Database,
    dl: Path,
    staging: Path,
    metas: dict[str, dict[str, Any]],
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
            "artist": "Crazy P",
            "album": "Heartbreaker",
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


def test_same_tier_higher_format_score_replaces_file(tmp_path: Path, db: Database) -> None:
    music, staging, existing_path = _seed_track(
        db,
        tmp_path,
        imported_release_title="Crazy P - Heartbreaker (Huxley Remix) [FLAC 16bit]",
    )
    original_bytes = existing_path.read_bytes()

    db.create_active_download(
        ActiveDownload(
            id="dl-web",
            client_id="c1",
            title="Crazy P - Heartbreaker (Huxley Remix) [FLAC 16bit] [WEB]",
            artist="Crazy P",
            item_type="track",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="hash-web",
            album_id="alb-hb",
            track_id="trk-hb",
        )
    )
    dl = staging / "Crazy.P.Heartbreaker.FLAC.WEB"
    staged_file = dl / "01 - Heartbreaker (Huxley Remix).flac"
    _flac(staged_file, payload=b"upgraded-web-16bit")
    metas = {
        "01 - Heartbreaker (Huxley Remix).flac": {
            "title": "Heartbreaker (Huxley Remix)",
            "track_number": 1,
            "duration": 410.0,
            "bits_per_sample": 16,
        }
    }

    stats, _, mock_dispatch = _run_worker(db, dl, staging, metas)

    assert stats["imported"] == 1
    assert stats["failed"] == 0
    dl_row = db.get_active_download("dl-web")
    assert dl_row is not None
    assert dl_row["status"] == DownloadStatus.IMPORTED.value
    assert existing_path.exists()
    assert existing_path.read_bytes().endswith(b"upgraded-web-16bit")
    recycled_matches = list((music / ".trackseerr-recycle").rglob("01 - Heartbreaker (Huxley Remix).flac"))
    assert len(recycled_matches) == 1
    assert recycled_matches[0].read_bytes() == original_bytes
    assert db.list_blocklist() == []
    assert not any(
        c.args and c.args[0] == NotificationEvent.DOWNLOAD_FAILED
        for c in mock_dispatch.call_args_list
    )


def test_not_better_same_track_settles_as_duplicate(tmp_path: Path, db: Database) -> None:
    _, staging, existing_path = _seed_track(
        db,
        tmp_path,
        imported_release_title="Crazy P - Heartbreaker (Huxley Remix) [FLAC 16bit] [WEB]",
    )
    original_bytes = existing_path.read_bytes()

    db.create_active_download(
        ActiveDownload(
            id="dl-plain",
            client_id="c1",
            title="Crazy P - Heartbreaker (Huxley Remix) [FLAC 16bit]",
            artist="Crazy P",
            item_type="track",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="hash-plain",
            album_id="alb-hb",
            track_id="trk-hb",
        )
    )
    dl = staging / "Crazy.P.Heartbreaker.FLAC"
    staged_file = dl / "01 - Heartbreaker (Huxley Remix).flac"
    _flac(staged_file, payload=b"plain-16bit-duplicate")
    metas = {
        "01 - Heartbreaker (Huxley Remix).flac": {
            "title": "Heartbreaker (Huxley Remix)",
            "track_number": 1,
            "duration": 410.0,
            "bits_per_sample": 16,
        }
    }

    stats, driver, mock_dispatch = _run_worker(db, dl, staging, metas)

    assert stats["failed"] == 0
    dl_row = db.get_active_download("dl-plain")
    assert dl_row is not None
    assert dl_row["status"] == DownloadStatus.IMPORTED.value
    assert dl_row.get("error_message") == NOT_BETTER_DISCARD_MESSAGE
    bl = db.list_blocklist()
    assert len(bl) == 1
    assert bl[0]["scope"] == "release"
    assert bl[0]["reason"] == NOT_BETTER_DISCARD_MESSAGE
    assert not any(
        c.args and c.args[0] == NotificationEvent.DOWNLOAD_FAILED
        for c in mock_dispatch.call_args_list
    )
    assert existing_path.read_bytes() == original_bytes
    assert not staged_file.exists()
    driver.cleanup_completed.assert_called_once()


def test_destination_blocks_placement_same_track_returns_duplicate(tmp_path: Path, db: Database) -> None:
    _, staging, existing_path = _seed_track(
        db,
        tmp_path,
        imported_release_title="Crazy P - Heartbreaker (Huxley Remix) [FLAC 16bit] [WEB]",
    )
    db.create_active_download(
        ActiveDownload(
            id="dl-dest",
            client_id="c1",
            title="Crazy P - Heartbreaker (Huxley Remix) [FLAC 16bit]",
            artist="Crazy P",
            item_type="track",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="hash-dest",
            album_id="alb-hb",
            track_id="trk-hb",
        )
    )
    dl_row = db.get_active_download("dl-dest")
    assert dl_row is not None
    staged_file = staging / "dl-dest" / "01 - Heartbreaker (Huxley Remix).flac"
    _flac(staged_file, payload=b"dup-bytes")

    worker = AcquisitionWorker()
    matched = db.get_library_track("trk-hb")
    assert matched is not None
    job = _ImportJob(
        download_id="dl-dest",
        item=dl_row,
        client_id="c1",
        client_config={},
        driver=MagicMock(),
        driver_type=DownloadDriverType.SLSKD.value,
        target_lookup="hash-dest",
        status_dict={"status": DownloadStatus.COMPLETED.value, "source_path": str(staged_file.parent)},
        import_mode="move",
        req=None,
    )
    meta = {
        "title": "Heartbreaker (Huxley Remix)",
        "artist": "Crazy P",
        "codec": "FLAC",
        "bits_per_sample": 16,
    }

    verdict = worker._destination_blocks_placement(
        db, job, existing_path, meta, matched, af=staged_file
    )

    assert verdict == "duplicate"
    assert job.duplicate_files == [str(staged_file)]
    assert job.duplicate_owned_title == "Heartbreaker (Huxley Remix)"
    assert job.duplicate_owned_track_id == "trk-hb"
    assert job.duplicate_is_twin is False
    assert job.duplicate_not_upgrade is True

    ctx = _PollContext(
        media_settings=db.get_media_management_settings(),
        write_tags=False,
        embed_art=False,
        save_cover=False,
        plex_client=None,
        lidarr_mode=False,
    )
    stats = {"imported": 0, "failed": 0}
    assert worker._check_placement(db, ctx, job, stats) is False
    assert stats["failed"] == 0
    settled = db.get_active_download("dl-dest")
    assert settled is not None
    assert settled["status"] == DownloadStatus.IMPORTED.value
    assert settled.get("error_message") == NOT_BETTER_DISCARD_MESSAGE
    bl = db.list_blocklist()
    assert len(bl) == 1
    assert bl[0]["scope"] == "release"
    assert bl[0]["reason"] == NOT_BETTER_DISCARD_MESSAGE


def test_unknown_release_title_keeps_tier_rule(tmp_path: Path, db: Database) -> None:
    _, staging, existing_path = _seed_track(
        db,
        tmp_path,
        imported_release_title="Crazy P - Heartbreaker (Huxley Remix) [FLAC 16bit]",
    )
    original_bytes = existing_path.read_bytes()

    # Same tier with no release title -> tier rule refuses, settles as duplicate
    db.create_active_download(
        ActiveDownload(
            id="dl-notitle-same",
            client_id="c1",
            title="",
            artist="Crazy P",
            item_type="track",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="hash-notitle-same",
            album_id="alb-hb",
            track_id="trk-hb",
        )
    )
    dl1 = staging / "dl-notitle-same"
    f1 = dl1 / "01 - Heartbreaker (Huxley Remix).flac"
    _flac(f1, payload=b"notitle-16bit")
    metas1 = {
        "01 - Heartbreaker (Huxley Remix).flac": {
            "title": "Heartbreaker (Huxley Remix)",
            "track_number": 1,
            "duration": 410.0,
            "bits_per_sample": 16,
        }
    }
    stats1, _, _ = _run_worker(db, dl1, staging, metas1)
    assert stats1["imported"] == 0
    assert stats1["failed"] == 0
    assert existing_path.read_bytes() == original_bytes
    bl = db.list_blocklist()
    assert len(bl) == 1
    assert bl[0]["reason"] == NOT_BETTER_DISCARD_MESSAGE

    # Better tier (FLAC 24bit) with no release title -> tier rule accepts, replaces file
    db.create_active_download(
        ActiveDownload(
            id="dl-notitle-24",
            client_id="c1",
            title="",
            artist="Crazy P",
            item_type="track",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="hash-notitle-24",
            album_id="alb-hb",
            track_id="trk-hb",
        )
    )
    dl2 = staging / "dl-notitle-24"
    f2 = dl2 / "01 - Heartbreaker (Huxley Remix).flac"
    _flac(f2, payload=b"notitle-24bit")
    metas2 = {
        "01 - Heartbreaker (Huxley Remix).flac": {
            "title": "Heartbreaker (Huxley Remix)",
            "track_number": 1,
            "duration": 410.0,
            "bits_per_sample": 24,
            "sample_rate": 96000,
        }
    }
    stats2, _, _ = _run_worker(db, dl2, staging, metas2)
    assert stats2["imported"] == 1
    assert stats2["failed"] == 0
    assert existing_path.read_bytes().endswith(b"notitle-24bit")


def test_current_upgrade_floor_moved() -> None:
    assert callable(current_upgrade_floor)
    assert not hasattr(backlog_worker, "_current_floor")


def test_not_better_copy_keeps_upgrade_floor(tmp_path: Path, db: Database) -> None:
    _, staging, existing_path = _seed_track(
        db,
        tmp_path,
        imported_release_title="Crazy P - Heartbreaker (Huxley Remix) [FLAC 16bit] [WEB]",
        cutoff_met=False,
    )
    prof = _to_quality_profile(db.get_default_quality_profile())
    floor_before = current_upgrade_floor(
        db, prof, "FLAC 16bit", track_id="trk-hb", album_id="alb-hb"
    )
    original_bytes = existing_path.read_bytes()

    db.create_active_download(
        ActiveDownload(
            id="dl-worse",
            client_id="c1",
            title="Crazy P - Heartbreaker (Huxley Remix) [FLAC 16bit]",
            artist="Crazy P",
            item_type="track",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="hash-worse",
            album_id="alb-hb",
            track_id="trk-hb",
        )
    )
    dl = staging / "Crazy.P.Heartbreaker.FLAC.Worse"
    staged_file = dl / "01 - Heartbreaker (Huxley Remix).flac"
    _flac(staged_file, payload=b"worse-16bit")
    metas = {
        "01 - Heartbreaker (Huxley Remix).flac": {
            "title": "Heartbreaker (Huxley Remix)",
            "track_number": 1,
            "duration": 410.0,
            "bits_per_sample": 16,
        }
    }

    stats, _, _ = _run_worker(db, dl, staging, metas)

    assert stats["imported"] == 0
    assert stats["failed"] == 0
    assert existing_path.read_bytes() == original_bytes
    floor_after = current_upgrade_floor(
        db, prof, "FLAC 16bit", track_id="trk-hb", album_id="alb-hb"
    )
    assert floor_after == floor_before
    assert (
        db.get_imported_release_title(track_id="trk-hb", album_id="alb-hb")
        == "Crazy P - Heartbreaker (Huxley Remix) [FLAC 16bit] [WEB]"
    )
    with db.reader() as conn:
        dl_imported_rows = conn.execute(
            "SELECT message FROM download_history WHERE event = 'imported' AND download_id = ?",
            ("dl-worse",),
        ).fetchall()
    assert len(dl_imported_rows) == 1
    assert dl_imported_rows[0][0] == NOT_BETTER_DISCARD_MESSAGE


def test_not_better_copy_blocklisted_not_satisfied(tmp_path: Path, db: Database) -> None:
    _, staging, existing_path = _seed_track(
        db,
        tmp_path,
        imported_release_title="Crazy P - Heartbreaker (Huxley Remix) [FLAC 16bit] [WEB]",
        cutoff_met=False,
    )
    db.create_request(
        MusicRequest(
            id="req-unmet",
            user_id="u1",
            item_type="track",
            title="Heartbreaker (Huxley Remix)",
            artist="Crazy P",
            album="Heartbreaker",
            status=RequestStatus.APPROVED,
            quality_profile_id="qp-score",
            current_quality="FLAC 16bit",
            cutoff_met=0,
        )
    )
    # Create an older download linked to a Soulseek challenge to verify the discard does not dismiss it.
    db.create_active_download(
        ActiveDownload(
            id="dl-older-chal",
            request_id="req-unmet",
            client_id="c1",
            title="Crazy P - Heartbreaker (Huxley Remix) [FLAC 24bit] [PeerA]",
            artist="Crazy P",
            item_type="track",
            status=DownloadStatus.FAILED.value,
            download_hash="peera::/music/hb.flac",
            album_id="alb-hb",
            track_id="trk-hb",
        )
    )
    # Mislabeled 24-bit release whose actual audio is 16-bit FLAC (not better than existing 16-bit).
    db.create_active_download(
        ActiveDownload(
            id="dl-mislabeled",
            request_id="req-unmet",
            client_id="c1",
            title="Crazy P - Heartbreaker (Huxley Remix) [FLAC 24bit]",
            artist="Crazy P",
            item_type="track",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="hash-mislabeled",
            album_id="alb-hb",
            track_id="trk-hb",
        )
    )
    dl = staging / "Crazy.P.Heartbreaker.Mislabeled24"
    staged_file = dl / "01 - Heartbreaker (Huxley Remix).flac"
    _flac(staged_file, payload=b"fake-24bit-actually-16bit")
    metas = {
        "01 - Heartbreaker (Huxley Remix).flac": {
            "title": "Heartbreaker (Huxley Remix)",
            "track_number": 1,
            "duration": 410.0,
            "bits_per_sample": 16,
        }
    }

    stats, driver, _ = _run_worker(db, dl, staging, metas)

    assert stats["imported"] == 0
    assert stats["failed"] == 0
    driver.cleanup_completed.assert_called_once()
    assert existing_path.read_bytes().endswith(b"original-16bit")

    expected_msg = "Not better than the file you already have — discarded"
    settled = db.get_active_download("dl-mislabeled")
    assert settled is not None
    assert settled["status"] == DownloadStatus.IMPORTED.value
    assert settled["error_message"] == expected_msg

    bl = db.list_blocklist()
    assert len(bl) == 1
    assert bl[0]["scope"] == "release"
    assert bl[0]["reason"] == expected_msg
    assert db.is_blocklisted(
        release_title="Crazy P - Heartbreaker (Huxley Remix) [FLAC 24bit]",
        info_hash="hash-mislabeled",
    )

    req = db.get_request("req-unmet")
    assert req is not None
    assert req["status"] == RequestStatus.APPROVED.value
    assert req["cutoff_met"] == 0

    older = db.get_active_download("dl-older-chal")
    assert older is not None
    with db.reader() as conn:
        assert slskd_challenges._newer_download_state(conn, older) is None


def test_not_better_copy_keeps_slskd_pin(tmp_path: Path, db: Database) -> None:
    _, staging, existing_path = _seed_track(
        db,
        tmp_path,
        imported_release_title="Crazy P - Heartbreaker (Huxley Remix) [FLAC 16bit] [WEB]",
        cutoff_met=False,
    )
    pin_id = "rarepeer::/music/Crazy P - Heartbreaker [FLAC 24bit].flac"
    db.pin_slskd_source(
        release_id=pin_id,
        track_id="trk-hb",
        album_id="alb-hb",
        username="rarepeer",
        filename="/music/Crazy P - Heartbreaker [FLAC 24bit].flac",
        size_bytes=50_000_000,
        title="Crazy P - Heartbreaker (Huxley Remix) [FLAC 24bit]",
        artist="Crazy P",
        quality="FLAC 24bit",
        score=1000,
    )
    db.create_active_download(
        ActiveDownload(
            id="dl-slskd-dup",
            client_id="c1",
            title="Crazy P - Heartbreaker (Huxley Remix) [FLAC 16bit]",
            artist="Crazy P",
            item_type="track",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="otherpeer::/music/hb16.flac",
            album_id="alb-hb",
            track_id="trk-hb",
        )
    )
    dl = staging / "slskd-dup"
    staged_file = dl / "01 - Heartbreaker (Huxley Remix).flac"
    _flac(staged_file, payload=b"slskd-16bit-dup")
    metas = {
        "01 - Heartbreaker (Huxley Remix).flac": {
            "title": "Heartbreaker (Huxley Remix)",
            "track_number": 1,
            "duration": 410.0,
            "bits_per_sample": 16,
        }
    }

    stats, _, _ = _run_worker(db, dl, staging, metas)

    assert stats["imported"] == 0
    assert stats["failed"] == 0
    assert existing_path.read_bytes().endswith(b"original-16bit")
    assert db.get_slskd_pin(pin_id) is not None
    assert db.slskd_user_reliability("otherpeer")["successes"] == 0


def test_request_upgrade_uses_request_history(tmp_path: Path, db: Database) -> None:
    _, staging, existing_path = _seed_track(
        db,
        tmp_path,
        imported_release_title=None,
        cutoff_met=False,
    )
    db.create_request(
        MusicRequest(
            id="req-hist",
            user_id="u1",
            item_type="track",
            title="Heartbreaker (Huxley Remix)",
            artist="Crazy P",
            album="Heartbreaker",
            status=RequestStatus.AVAILABLE,
            quality_profile_id="qp-score",
            current_quality="FLAC 16bit",
            cutoff_met=0,
        )
    )
    # History stored under request_id only (no track_id / album_id).
    db.record_download_event(
        "imported",
        request_id="req-hist",
        release_title="Crazy P - Heartbreaker (Huxley Remix) [FLAC 16bit]",
    )
    db.create_active_download(
        ActiveDownload(
            id="dl-req-upg",
            request_id="req-hist",
            client_id="c1",
            title="Crazy P - Heartbreaker (Huxley Remix) [FLAC 16bit] [WEB]",
            artist="Crazy P",
            item_type="track",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="hash-req-upg",
            album_id="alb-hb",
            track_id="trk-hb",
        )
    )
    dl = staging / "req-upg-web"
    staged_file = dl / "01 - Heartbreaker (Huxley Remix).flac"
    _flac(staged_file, payload=b"req-upgraded-web-16bit")
    metas = {
        "01 - Heartbreaker (Huxley Remix).flac": {
            "title": "Heartbreaker (Huxley Remix)",
            "track_number": 1,
            "duration": 410.0,
            "bits_per_sample": 16,
        }
    }

    stats, _, _ = _run_worker(db, dl, staging, metas)

    assert stats["imported"] == 1
    assert stats["failed"] == 0
    assert existing_path.read_bytes().endswith(b"req-upgraded-web-16bit")


def test_request_without_profile_uses_default_like_sweep(tmp_path: Path, db: Database) -> None:
    music, staging, existing_path = _seed_track(
        db,
        tmp_path,
        imported_release_title="Crazy P - Heartbreaker (Huxley Remix) [FLAC 16bit]",
        cutoff_met=False,
    )
    # Artist has its own profile where WEB has no score bonus (so under artist profile WEB would NOT beat plain).
    db.upsert_quality_profile(
        QualityProfile(
            id="qp-artist-strict",
            name="Artist Strict",
            cutoff="FLAC 24bit",
            items=[
                QualityProfileItem(quality="FLAC 24bit", allowed=True, weight=1000),
                QualityProfileItem(quality="FLAC 16bit", allowed=True, weight=900),
            ],
            custom_formats=[],
            min_upgrade_format_score=1,
            is_default=False,
        )
    )
    db.upsert_library_artist(
        LibraryArtist(
            id="art-cp",
            name="Crazy P",
            path=str(music / "Crazy P"),
            quality_profile_id="qp-artist-strict",
        )
    )
    # Request has no quality_profile_id -> must resolve to default profile (qp-score with WEB +50), not artist profile.
    db.create_request(
        MusicRequest(
            id="req-noprof",
            user_id="u1",
            item_type="track",
            title="Heartbreaker (Huxley Remix)",
            artist="Crazy P",
            album="Heartbreaker",
            status=RequestStatus.AVAILABLE,
            quality_profile_id=None,
            current_quality="FLAC 16bit",
            cutoff_met=0,
        )
    )
    db.create_active_download(
        ActiveDownload(
            id="dl-req-default",
            request_id="req-noprof",
            client_id="c1",
            title="Crazy P - Heartbreaker (Huxley Remix) [FLAC 16bit] [WEB]",
            artist="Crazy P",
            item_type="track",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="hash-req-default",
            album_id="alb-hb",
            track_id="trk-hb",
        )
    )
    dl = staging / "req-default-web"
    staged_file = dl / "01 - Heartbreaker (Huxley Remix).flac"
    _flac(staged_file, payload=b"default-profile-web-upgrade")
    metas = {
        "01 - Heartbreaker (Huxley Remix).flac": {
            "title": "Heartbreaker (Huxley Remix)",
            "track_number": 1,
            "duration": 410.0,
            "bits_per_sample": 16,
        }
    }

    stats, _, _ = _run_worker(db, dl, staging, metas)

    assert stats["imported"] == 1
    assert stats["failed"] == 0
    assert existing_path.read_bytes().endswith(b"default-profile-web-upgrade")


def test_same_tier_upgrade_uses_protocol_and_indexer_context(tmp_path: Path, db: Database) -> None:
    _, staging, existing_path = _seed_track(
        db,
        tmp_path,
        imported_release_title="Crazy P - Heartbreaker (Huxley Remix) [FLAC 16bit]",
        cutoff_met=False,
    )
    cf = db.create_custom_format(
        {
            "name": "Torrent Bonus",
            "specifications": [
                {
                    "name": "Torrent",
                    "implementation": "ProtocolSpecification",
                    "negate": False,
                    "required": True,
                    "fields": {"value": "torrent"},
                }
            ],
        }
    )
    db.upsert_quality_profile(
        QualityProfile(
            id="qp-score",
            name="Score Profile",
            cutoff="FLAC 24bit",
            items=[
                QualityProfileItem(quality="FLAC 24bit", allowed=True, weight=1000),
                QualityProfileItem(quality="FLAC 16bit", allowed=True, weight=900),
            ],
            format_items=[{"format_id": cf["id"], "score": 50}],
            min_upgrade_format_score=1,
            is_default=True,
        )
    )
    # Release profile scoped to indexer idx-1 rejecting "BADTAG" verifies indexer_id is passed.
    db.create_release_profile(
        {
            "name": "Indexer 1 Rule",
            "enabled": True,
            "indexer_ids": ["idx-1"],
            "ignored": ["BADTAG"],
            "required": [],
            "tags": [],
        }
    )
    db.create_active_download(
        ActiveDownload(
            id="dl-proto-rejected",
            client_id="c1",
            title="Crazy P - Heartbreaker (Huxley Remix) [FLAC 16bit] [BADTAG]",
            artist="Crazy P",
            item_type="track",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="hash-proto-rejected",
            album_id="alb-hb",
            track_id="trk-hb",
        )
    )
    db.set_download_release_meta("dl-proto-rejected", indexer="RED", quality="FLAC 16bit", protocol="torrent")
    db.set_download_seed_rule("dl-proto-rejected", "idx-1", None, None, None)

    dl_rej = staging / "proto-rejected"
    staged_rej = dl_rej / "01 - Heartbreaker (Huxley Remix).flac"
    _flac(staged_rej, payload=b"rejected-by-indexer-rule")
    metas = {
        "01 - Heartbreaker (Huxley Remix).flac": {
            "title": "Heartbreaker (Huxley Remix)",
            "track_number": 1,
            "duration": 410.0,
            "bits_per_sample": 16,
        }
    }

    stats_rej, _, _ = _run_worker(db, dl_rej, staging, metas)
    assert stats_rej["imported"] == 0
    assert existing_path.read_bytes().endswith(b"original-16bit")

    db.create_active_download(
        ActiveDownload(
            id="dl-proto",
            client_id="c1",
            title="Crazy P - Heartbreaker (Huxley Remix) [FLAC 16bit]",
            artist="Crazy P",
            item_type="track",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="hash-proto",
            album_id="alb-hb",
            track_id="trk-hb",
        )
    )
    db.set_download_release_meta("dl-proto", indexer="RED", quality="FLAC 16bit", protocol="torrent")
    db.set_download_seed_rule("dl-proto", "idx-1", None, None, None)

    dl = staging / "proto-upgrade"
    staged_file = dl / "01 - Heartbreaker (Huxley Remix).flac"
    _flac(staged_file, payload=b"torrent-protocol-upgrade")

    stats, _, _ = _run_worker(db, dl, staging, metas)

    assert stats["imported"] == 1
    assert stats["failed"] == 0
    assert existing_path.read_bytes().endswith(b"torrent-protocol-upgrade")


def test_not_better_copy_marks_request_satisfied_when_existing_cutoff_met(
    tmp_path: Path, db: Database
) -> None:
    _, staging, existing_path = _seed_track(
        db,
        tmp_path,
        imported_release_title="Crazy P - Heartbreaker (Huxley Remix) [FLAC 16bit] [WEB]",
        cutoff_met=True,
    )
    db.create_request(
        MusicRequest(
            id="req-met",
            user_id="u1",
            item_type="track",
            title="Heartbreaker (Huxley Remix)",
            artist="Crazy P",
            album="Heartbreaker",
            status=RequestStatus.APPROVED,
            quality_profile_id="qp-score",
            current_quality="FLAC 16bit",
            cutoff_met=0,
        )
    )
    db.create_active_download(
        ActiveDownload(
            id="dl-met-dup",
            request_id="req-met",
            client_id="c1",
            title="Crazy P - Heartbreaker (Huxley Remix) [FLAC 16bit]",
            artist="Crazy P",
            item_type="track",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="hash-met-dup",
            album_id="alb-hb",
            track_id="trk-hb",
        )
    )
    dl = staging / "met-dup"
    staged_file = dl / "01 - Heartbreaker (Huxley Remix).flac"
    _flac(staged_file, payload=b"met-dup-16bit")
    metas = {
        "01 - Heartbreaker (Huxley Remix).flac": {
            "title": "Heartbreaker (Huxley Remix)",
            "track_number": 1,
            "duration": 410.0,
            "bits_per_sample": 16,
        }
    }

    stats, _, _ = _run_worker(db, dl, staging, metas)

    assert stats["imported"] == 0
    assert stats["failed"] == 0
    assert existing_path.read_bytes().endswith(b"original-16bit")
    req = db.get_request("req-met")
    assert req is not None
    assert req["status"] == RequestStatus.AVAILABLE.value
    assert req["cutoff_met"] == 1
    assert db.list_blocklist()[0]["reason"] == NOT_BETTER_DISCARD_MESSAGE


def test_floor_ignores_discarded_history_rows(tmp_path: Path, db: Database) -> None:
    _seed_track(
        db,
        tmp_path,
        imported_release_title="Crazy P - Heartbreaker (Huxley Remix) [FLAC 16bit] [WEB]",
        cutoff_met=False,
    )
    prof = _to_quality_profile(db.get_default_quality_profile())
    expected_floor = current_upgrade_floor(
        db, prof, "FLAC 16bit", track_id="trk-hb", album_id="alb-hb"
    )
    for msg in (
        NOT_BETTER_DISCARD_MESSAGE,
        "Already in library — duplicate discarded",
        "Discarded a file that is a different song you already own",
    ):
        db.record_download_event(
            "imported",
            track_id="trk-hb",
            album_id="alb-hb",
            release_title="Crazy P - Heartbreaker (Huxley Remix) [FLAC 16bit]",
            message=msg,
        )

    assert (
        db.get_imported_release_title(track_id="trk-hb", album_id="alb-hb")
        == "Crazy P - Heartbreaker (Huxley Remix) [FLAC 16bit] [WEB]"
    )
    assert (
        current_upgrade_floor(db, prof, "FLAC 16bit", track_id="trk-hb", album_id="alb-hb")
        == expected_floor
    )


def _same_quality_grab(db: Database, tmp_path: Path, dl_id: str, trigger: str):
    """A same-quality, no-better-score FLAC grab whose ``grabbed`` row carries ``trigger``; returns what the import left."""
    music, staging, existing_path = _seed_track(
        db, tmp_path, imported_release_title="Crazy P - Heartbreaker (Huxley Remix) [FLAC 16bit] [WEB]"
    )
    db.create_active_download(
        ActiveDownload(
            id=dl_id,
            client_id="c1",
            title="Crazy P - Heartbreaker (Huxley Remix) [FLAC 16bit]",
            artist="Crazy P",
            item_type="track",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash=f"hash-{dl_id}",
            album_id="alb-hb",
            track_id="trk-hb",
        )
    )
    db.record_download_event("grabbed", download_id=dl_id, trigger=trigger)
    dl = staging / "Crazy.P.Heartbreaker.FLAC"
    _flac(dl / "01 - Heartbreaker (Huxley Remix).flac", payload=b"replacement-16bit")
    metas = {
        "01 - Heartbreaker (Huxley Remix).flac": {
            "title": "Heartbreaker (Huxley Remix)", "track_number": 1, "duration": 410.0, "bits_per_sample": 16,
        }
    }
    stats, _, _ = _run_worker(db, dl, staging, metas)
    return music, existing_path, stats


def test_manual_grab_replaces_same_quality_file(tmp_path: Path, db: Database) -> None:
    music, existing_path, stats = _same_quality_grab(db, tmp_path, "dl-hand", "manual")
    assert stats["imported"] == 1
    assert existing_path.read_bytes().endswith(b"replacement-16bit")
    assert len(list((music / ".trackseerr-recycle").rglob("01 - Heartbreaker (Huxley Remix).flac"))) == 1
    assert db.list_blocklist() == []


def test_rejected_release_replacement_replaces_same_quality_file(tmp_path: Path, db: Database) -> None:
    music, existing_path, stats = _same_quality_grab(db, tmp_path, "dl-rej", "issue")
    assert stats["imported"] == 1
    assert existing_path.read_bytes().endswith(b"replacement-16bit")
    assert len(list((music / ".trackseerr-recycle").rglob("01 - Heartbreaker (Huxley Remix).flac"))) == 1


def test_automatic_wanted_grab_still_needs_better_file(tmp_path: Path, db: Database) -> None:
    music, existing_path, stats = _same_quality_grab(db, tmp_path, "dl-auto", "wanted")
    assert not existing_path.read_bytes().endswith(b"replacement-16bit")
    assert db.get_active_download("dl-auto")["error_message"] == NOT_BETTER_DISCARD_MESSAGE
    assert not list((music / ".trackseerr-recycle").rglob("*.flac"))


def test_album_replacement_grab_replaces_same_quality_files(tmp_path: Path, db: Database) -> None:
    """A whole-album grab tagged as a rejected-release replacement (manual trigger) swaps a FLAC for a FLAC."""
    music, staging, existing_path = _seed_track(
        db, tmp_path, imported_release_title="Crazy P - Heartbreaker [FLAC 16bit] [WEB]"
    )
    db.create_active_download(
        ActiveDownload(
            id="dl-album-rej",
            client_id="c1",
            title="Crazy P - Heartbreaker [FLAC 16bit]",
            artist="Crazy P",
            item_type="album",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="hash-dl-album-rej",
            album_id="alb-hb",
        )
    )
    db.record_download_event("grabbed", download_id="dl-album-rej", trigger="manual")
    dl = staging / "Crazy.P.Heartbreaker.FLAC"
    _flac(dl / "01 - Heartbreaker (Huxley Remix).flac", payload=b"replacement-16bit")
    metas = {
        "01 - Heartbreaker (Huxley Remix).flac": {
            "title": "Heartbreaker (Huxley Remix)", "track_number": 1, "duration": 410.0, "bits_per_sample": 16,
        }
    }
    stats, _, _ = _run_worker(db, dl, staging, metas)
    assert stats["imported"] == 1
    assert existing_path.read_bytes().endswith(b"replacement-16bit")
    assert len(list((music / ".trackseerr-recycle").rglob("01 - Heartbreaker (Huxley Remix).flac"))) == 1


def test_bug15_audio_quality_issue_replacement_requires_better_file(tmp_path: Path, db: Database) -> None:
    from trackseerr.models import IssueType

    music, staging, existing_path = _seed_track(
        db, tmp_path, imported_release_title="Crazy P - Heartbreaker (Huxley Remix) [FLAC 16bit] [WEB]"
    )
    original_bytes = existing_path.read_bytes()
    db.create_issue(
        {
            "id": "iss-aq",
            "user_id": "u1",
            "media_title": "Heartbreaker (Huxley Remix)",
            "artist": "Crazy P",
            "issue_type": IssueType.AUDIO_QUALITY.value,
            "problem_details": "Sounds compressed",
            "album_id": "alb-hb",
            "track_id": "trk-hb",
        }
    )
    db.create_issue(
        {
            "id": "iss-ws",
            "user_id": "u1",
            "media_title": "Heartbreaker (Huxley Remix)",
            "artist": "Crazy P",
            "issue_type": IssueType.WRONG_RELEASE.value,
            "problem_details": "Wrong track",
            "album_id": "alb-hb",
            "track_id": "trk-hb",
        }
    )

    # audio_quality issue replacement must still be strictly better: same-quality non-WEB is discarded.
    db.create_active_download(
        ActiveDownload(
            id="dl-aq",
            client_id="c1",
            title="Crazy P - Heartbreaker (Huxley Remix) [FLAC 16bit]",
            artist="Crazy P",
            item_type="track",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="hash-aq",
            album_id="alb-hb",
            track_id="trk-hb",
        )
    )
    db.record_download_event(
        "grabbed", download_id="dl-aq", trigger="issue", trigger_ref="iss-aq", message="replacement_issue:iss-aq"
    )
    dl_aq = staging / "aq-dup"
    _flac(dl_aq / "01 - Heartbreaker (Huxley Remix).flac", payload=b"same-quality-aq")
    metas = {
        "01 - Heartbreaker (Huxley Remix).flac": {
            "title": "Heartbreaker (Huxley Remix)", "track_number": 1, "duration": 410.0, "bits_per_sample": 16,
        }
    }
    _run_worker(db, dl_aq, staging, metas)
    assert existing_path.read_bytes() == original_bytes
    assert db.get_active_download("dl-aq")["error_message"] == NOT_BETTER_DISCARD_MESSAGE

    # Non-audio-quality issue replacement still allows same-quality swap.
    db.create_active_download(
        ActiveDownload(
            id="dl-ws",
            client_id="c1",
            title="Crazy P - Heartbreaker (Huxley Remix) [FLAC 16bit]",
            artist="Crazy P",
            item_type="track",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="hash-ws",
            album_id="alb-hb",
            track_id="trk-hb",
        )
    )
    db.record_download_event(
        "grabbed", download_id="dl-ws", trigger="issue", trigger_ref="iss-ws", message="replacement_issue:iss-ws"
    )
    dl_ws = staging / "ws-ok"
    _flac(dl_ws / "01 - Heartbreaker (Huxley Remix).flac", payload=b"replaced-wrong-song")
    stats, _, _ = _run_worker(db, dl_ws, staging, metas)
    assert stats["imported"] == 1
    assert existing_path.read_bytes().endswith(b"replaced-wrong-song")


def test_bug15_grab_pending_now_keeps_upgrade_trigger_and_blocks_downgrade(tmp_path: Path, db: Database) -> None:
    from fastapi.testclient import TestClient
    from trackseerr.api.app import create_app
    from trackseerr.api.dependencies import get_config, get_db
    from trackseerr.auth import create_session_token, get_or_create_secret_key
    from trackseerr.config import Config
    from trackseerr.item_history import TRIGGER_UPGRADE, GrabTrigger

    music, staging, existing_path = _seed_track(
        db, tmp_path, imported_release_title="Crazy P - Heartbreaker (Huxley Remix) [FLAC 16bit] [WEB]"
    )
    original_bytes = existing_path.read_bytes()
    db.conn.execute("UPDATE library_albums SET collecting_since = '2025-01-01 00:00:00' WHERE id = 'alb-hb'")
    db.conn.commit()
    db.upsert_pending_release(
        {
            "item_key": "track:trk-hb",
            "item_type": "track",
            "artist_name": "Crazy P",
            "title": "Crazy P - Heartbreaker (Huxley Remix) [FLAC 16bit]",
            "track_id": "trk-hb",
            "album_id": "alb-hb",
            "quality": "FLAC 16bit",
            "payload": {
                "candidate": {
                    "download_id": "dl-pend-upg",
                    "title": "Crazy P - Heartbreaker (Huxley Remix) [FLAC 16bit]",
                    "artist": "Crazy P",
                    "protocol": "slskd",
                    "source": "slskd",
                    "size_bytes": 1000,
                },
                "upgrade_floor": 950,
                "trigger": GrabTrigger(TRIGGER_UPGRADE).to_dict(),
            },
            "added_at": "2026-01-01T00:00:00Z",
            "release_at": "2026-12-31T00:00:00Z",
        }
    )
    pending_id = db.list_pending_releases()[0]["id"]
    cfg = Config(plex_url="http://127.0.0.1:32400", plex_token="t", data_dir=str(tmp_path))
    app = create_app(db=db, config=cfg)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_config] = lambda: cfg
    client = TestClient(app)
    token = create_session_token("u1", "user", True, get_or_create_secret_key(data_dir=cfg.data_dir))
    db.create_session(token, "u1", {"auth": "test"})
    driver = MagicMock()
    driver.download.return_value = "hash-pend-upg"

    with patch("trackseerr.acquisition_coordinator.get_acquisition_driver", return_value=driver):
        resp = client.post(f"/api/acquisition/pending/{pending_id}/grab", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200, resp.text
    dl_id = resp.json()["download_id"]
    # Original upgrade trigger is preserved (not converted to TRIGGER_MANUAL), while delay_override bypassed collecting.
    assert db.get_download_grab_trigger(dl_id) == TRIGGER_UPGRADE

    # When the grabbed upgrade turns out not to be better on disk, it is rejected instead of downgrading.
    dl_dir = staging / "pend-upg"
    _flac(dl_dir / "01 - Heartbreaker (Huxley Remix).flac", payload=b"not-better-upgrade")
    metas = {
        "01 - Heartbreaker (Huxley Remix).flac": {
            "title": "Heartbreaker (Huxley Remix)", "track_number": 1, "duration": 410.0, "bits_per_sample": 16,
        }
    }
    _run_worker(db, dl_dir, staging, metas)
    assert existing_path.read_bytes() == original_bytes
    assert db.get_active_download(dl_id)["error_message"] == NOT_BETTER_DISCARD_MESSAGE


def test_bug15_manual_album_grab_clears_track_pending_for_album(tmp_path: Path, db: Database) -> None:
    from fastapi.testclient import TestClient
    from trackseerr.api.app import create_app
    from trackseerr.api.dependencies import get_config, get_db
    from trackseerr.auth import create_session_token, get_or_create_secret_key
    from trackseerr.config import Config

    _seed_track(db, tmp_path)
    db.upsert_pending_release(
        {
            "item_key": "track:trk-hb",
            "item_type": "track",
            "artist_name": "Crazy P",
            "title": "Song Pending",
            "track_id": "trk-hb",
            "album_id": "alb-hb",
            "payload": {"candidate": {"download_id": "dl-t", "title": "Song Pending", "artist": "Crazy P"}},
            "added_at": "2026-01-01T00:00:00Z",
            "release_at": "2026-12-31T00:00:00Z",
        }
    )
    db.upsert_pending_release(
        {
            "item_key": "album:alb-hb",
            "item_type": "album",
            "artist_name": "Crazy P",
            "title": "Album Pending",
            "track_id": None,
            "album_id": "alb-hb",
            "payload": {"candidate": {"download_id": "dl-a", "title": "Album Pending", "artist": "Crazy P"}},
            "added_at": "2026-01-01T00:00:00Z",
            "release_at": "2026-12-31T00:00:00Z",
        }
    )
    assert len(db.list_pending_releases()) == 2

    cfg = Config(plex_url="http://127.0.0.1:32400", plex_token="t", data_dir=str(tmp_path))
    app = create_app(db=db, config=cfg)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_config] = lambda: cfg
    client = TestClient(app)
    token = create_session_token("u1", "user", True, get_or_create_secret_key(data_dir=cfg.data_dir))
    db.create_session(token, "u1", {"auth": "test"})
    driver = MagicMock()
    driver.download.return_value = "hash-manual-alb"

    payload = {
        "release": {
            "id": "rel-alb",
            "title": "Crazy P - Heartbreaker [FLAC]",
            "indexer_name": "slskd",
            "protocol": "slskd",
            "size_bytes": 1000,
            "parsed_quality": "FLAC 16bit",
            "is_acceptable": True,
            "score": 1,
            "meets_cutoff": True,
        },
        "artist": "Crazy P",
        "title": "Heartbreaker",
        "album": "Heartbreaker",
        "album_id": "alb-hb",
        "item_type": "album",
    }
    with patch("trackseerr.api.routes.acquisition.get_acquisition_driver", return_value=driver):
        resp = client.post("/api/acquisition/grab", json=payload, headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200, resp.text
    assert db.list_pending_releases() == []
