"""Tests for background AcoustID fingerprinting on import."""

import logging
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

import trackseerr.import_fingerprint as import_fp
import trackseerr.rename_verification as rv
from tests.audio_fixtures import write_flac
from trackseerr.acquisition_worker import AcquisitionWorker
from trackseerr.library import FingerprintUnavailable
from trackseerr.models import (
    ActiveDownload,
    DownloadClientConfig,
    DownloadDriverType,
    DownloadStatus,
    LibraryAlbum,
    LibraryArtist,
    LibraryFile,
    LibraryTrack,
)
from trackseerr.storage import Database


@pytest.fixture(autouse=True)
def _reset_import_fingerprint():
    """Ensure clean queue/worker state around each test."""
    import_fp._drain_for_tests(timeout=2.0)
    while not import_fp._queue.empty():
        try:
            import_fp._queue.get_nowait()
            import_fp._queue.task_done()
        except Exception:
            break
    with import_fp._lock:
        import_fp._unavailable = False
        import_fp._pending = 0
        if import_fp._thread is not None and not import_fp._thread.is_alive():
            import_fp._thread = None
    yield
    import_fp._drain_for_tests(timeout=2.0)
    while not import_fp._queue.empty():
        try:
            import_fp._queue.get_nowait()
            import_fp._queue.task_done()
        except Exception:
            break
    with import_fp._lock:
        import_fp._unavailable = False
        import_fp._pending = 0


@pytest.fixture
def test_db():
    """Isolated in-memory database (check_same_thread=False for worker thread access)."""
    db = Database(":memory:")
    yield db
    db.close()


def _seed_file(db: Database, root: Path, idx: int = 1) -> tuple[str, Path]:
    db.upsert_library_artist(LibraryArtist(id="art-1", name="Pink Floyd", monitored=True))
    db.upsert_library_album(
        LibraryAlbum(id="alb-1", artist_id="art-1", title="The Dark Side of the Moon", year=1973, monitored=True)
    )
    db.upsert_library_track(
        LibraryTrack(
            id=f"trk-{idx}",
            album_id="alb-1",
            artist_id="art-1",
            title=f"Track {idx}",
            track_number=idx,
            disc_number=1,
            monitored=True,
        )
    )
    path = root / f"track_{idx}.flac"
    write_flac(path)
    file_id = f"fil-{idx}"
    db.upsert_library_file(
        LibraryFile(
            id=file_id,
            track_id=f"trk-{idx}",
            file_path=str(path),
            relative_path=path.name,
            codec="FLAC",
        )
    )
    return file_id, path


def test_queue_noop_without_api_key(test_db: Database):
    """Empty or None api_key does not enqueue anything or start a worker thread."""
    import_fp.queue_import_fingerprint(test_db, "fil-1", None, mode="all")
    import_fp.queue_import_fingerprint(test_db, "fil-1", "", mode="all")

    assert import_fp._queue.empty()
    assert import_fp._thread is None


def test_queue_noop_unless_mode_all(test_db: Database):
    """Modes other than 'all' (e.g. 'unsure', 'off', None) do not enqueue anything."""
    import_fp.queue_import_fingerprint(test_db, "fil-1", "test-acoustid-key", mode="unsure")
    import_fp.queue_import_fingerprint(test_db, "fil-1", "test-acoustid-key", mode="off")
    import_fp.queue_import_fingerprint(test_db, "fil-1", "test-acoustid-key", mode=None)

    assert import_fp._queue.empty()
    assert import_fp._thread is None


def test_worker_stores_fingerprint_for_new_file(test_db: Database, tmp_path: Path, monkeypatch):
    """Queued file is fingerprinted and stored in the fingerprint cache."""
    file_id, _ = _seed_file(test_db, tmp_path, idx=1)

    monkeypatch.setattr(
        rv,
        "fingerprint_and_lookup",
        lambda path, api_key: {
            "status": "ok",
            "duration": 240.0,
            "fingerprint": "fp-abc",
            "error": None,
            "matches": [
                {
                    "recording_id": "rec-111",
                    "title": "Track 1",
                    "artist": "Pink Floyd",
                    "score": 0.98,
                }
            ],
        },
    )

    import_fp.queue_import_fingerprint(test_db, file_id, "test-acoustid-key", mode="all")
    assert import_fp._drain_for_tests(timeout=5.0)

    cached = test_db.get_file_fingerprint(file_id)
    assert cached is not None
    assert cached["status"] == "ok"
    assert cached["fingerprint"] == "fp-abc"
    assert cached["matches"][0]["recording_id"] == "rec-111"


def test_worker_stops_after_fingerprint_unavailable(test_db: Database, tmp_path: Path, monkeypatch, caplog):
    """FingerprintUnavailable logs a warning once and stops processing subsequent queued files."""
    f1, _ = _seed_file(test_db, tmp_path, idx=1)
    f2, _ = _seed_file(test_db, tmp_path, idx=2)

    calls: list[str] = []

    def _raise_unavailable(path: str, api_key: str):
        calls.append(path)
        raise FingerprintUnavailable("fpcalc missing")

    monkeypatch.setattr(rv, "fingerprint_and_lookup", _raise_unavailable)

    with caplog.at_level(logging.WARNING, logger="trackseerr.import_fingerprint"):
        import_fp.queue_import_fingerprint(test_db, f1, "test-acoustid-key", mode="all")
        import_fp.queue_import_fingerprint(test_db, f2, "test-acoustid-key", mode="all")
        assert import_fp._drain_for_tests(timeout=5.0)

    assert len(calls) == 1
    assert any("unavailable" in rec.message.lower() for rec in caplog.records)
    assert test_db.get_file_fingerprint(f1) is None
    assert test_db.get_file_fingerprint(f2) is None


def test_catalog_upsert_queues_fingerprint(test_db: Database, tmp_path: Path, monkeypatch):
    """Importing a file into the native catalog queues it for fingerprinting with the configured API key."""
    downloads_dir = tmp_path / "downloads"
    music_dir = tmp_path / "music"
    downloads_dir.mkdir(parents=True, exist_ok=True)
    music_dir.mkdir(parents=True, exist_ok=True)

    settings = test_db.get_media_management_settings()
    settings["root_folder_path"] = str(music_dir)
    settings["library_mode"] = "native"
    settings["staging_folder_path"] = str(downloads_dir)
    settings["acoustid_api_key"] = "my-acoustid-key"
    test_db.update_media_management_settings(settings)

    test_db.create_download_client(
        DownloadClientConfig(
            id="client-qbit-1",
            name="Test Qbit",
            driver_type=DownloadDriverType.QBITTORRENT,
            host_url="http://qbit:8080",
        )
    )

    download_folder = downloads_dir / "Pink_Floyd_Time"
    download_folder.mkdir(parents=True, exist_ok=True)
    audio_file = download_folder / "04_Time.flac"
    write_flac(audio_file)

    test_db.create_active_download(
        ActiveDownload(
            id="dl-pf-time",
            client_id="client-qbit-1",
            title="Pink Floyd - Time [FLAC 24bit]",
            artist="Pink Floyd",
            item_type="track",
            status=DownloadStatus.COMPLETED.value,
            download_hash="hash-pf-time",
            size_bytes=audio_file.stat().st_size,
        )
    )

    mock_driver = MagicMock()
    mock_driver.get_status.return_value = {
        "status": DownloadStatus.COMPLETED.value,
        "progress": 100.0,
        "size_bytes": audio_file.stat().st_size,
        "source_path": str(audio_file),
    }

    mock_meta = {
        "artist": "Pink Floyd",
        "title": "Time",
        "album": "The Dark Side of the Moon",
        "year": 1973,
        "codec": "FLAC",
        "bitrate": 1411,
        "sample_rate": 96000,
        "bits_per_sample": 24,
        "duration": 425.0,
        "track_number": 4,
        "disc_number": 1,
        "total_discs": 1,
        "total_tracks": 10,
        "file_path": str(audio_file),
    }

    queued: list[tuple[str, str | None, str | None]] = []
    monkeypatch.setattr(
        "trackseerr.acquisition_catalog.queue_import_fingerprint",
        lambda db, file_id, api_key, mode=None: queued.append((file_id, api_key, mode)),
    )

    worker = AcquisitionWorker()
    worker.staging_dir = str(downloads_dir)

    with patch("trackseerr.acquisition_worker.get_acquisition_driver", return_value=mock_driver):
        with patch("trackseerr.acquisition_import.inspect_audio_file", return_value=mock_meta), \
             patch("trackseerr.acquisition_catalog.inspect_audio_file", return_value=mock_meta):
            stats = worker.poll_once(db=test_db, staging_dir=str(downloads_dir))
            assert stats["imported"] == 1

    artist = test_db.get_library_artist_by_name("Pink Floyd")
    assert artist is not None
    album = test_db.get_library_album_by_title(artist["id"], "The Dark Side of the Moon")
    assert album is not None
    track = test_db.get_library_track_by_title(album["id"], "Time", track_number=4)
    assert track is not None
    lib_file = test_db.get_library_file_for_track(track["id"])
    assert lib_file is not None

    assert queued == [(lib_file["id"], "my-acoustid-key", "all")]
