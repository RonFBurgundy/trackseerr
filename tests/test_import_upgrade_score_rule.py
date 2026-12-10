"""Tests for score-based same-tier upgrade checks during download import."""
from __future__ import annotations

import struct
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from trackseerr import backlog_worker
from trackseerr.acquisition_import import _ImportJob, _PollContext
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
    assert "Already in library" in (dl_row.get("error_message") or "")
    assert db.list_blocklist() == []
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
    assert "Already in library" in (settled.get("error_message") or "")
    assert db.list_blocklist() == []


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
    assert db.list_blocklist() == []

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
