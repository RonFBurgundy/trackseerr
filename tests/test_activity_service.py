"""Tests for per-file pack row progress polling and shared pack seeding indicator."""

import json
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

from trackseerr.acquisition_import import _PollContext
from trackseerr.acquisition_worker import AcquisitionWorker
from trackseerr.activity_service import native_queue_record
from trackseerr.storage import Database


@pytest.fixture
def db():
    return Database(":memory:")


def _insert_active_download(db: Database, dl_id: str, selected_files=None) -> dict:
    with db._lock:
        db.conn.execute("PRAGMA foreign_keys = OFF")
        db.conn.execute(
            """
            INSERT INTO active_downloads
                (id, client_id, artist, title, status, progress, size_bytes, download_hash, protocol, selected_files)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                dl_id,
                "client-1",
                "Prince",
                "1999",
                "downloading",
                0.0,
                6_000_000,
                "packhash123",
                "torrent",
                json.dumps(selected_files) if selected_files is not None else None,
            ),
        )
        db.conn.commit()
    return db.get_active_download(dl_id)


def _poll_item(db: Database, item: dict, driver: MagicMock) -> None:
    worker = AcquisitionWorker()
    ctx = _PollContext(
        media_settings={},
        write_tags=False,
        embed_art=False,
        save_cover=False,
        plex_client=None,
        lidarr_mode=False,
    )
    stats = {"polled": 0, "completed": 0, "imported": 0, "failed": 0}
    client_cfg = {"id": "client-1", "name": "Qbit", "driver_type": "qbittorrent"}
    with (
        patch.object(db, "get_download_client", return_value=client_cfg),
        patch("trackseerr.acquisition_worker.get_acquisition_driver", return_value=driver),
    ):
        worker._process_item(db, ctx, item, stats)


def test_poll_uses_per_file_progress_for_pack_rows(db):
    item = _insert_active_download(
        db,
        "dl-pack-1",
        selected_files=[{"file_index": 1, "path": "pack/02 - 1999.flac"}],
    )
    driver = MagicMock()
    driver.get_status.return_value = {
        "status": "downloading",
        "progress": 34.0,
        "size_bytes": 61_000_000,
    }
    driver.get_files_progress.return_value = (15_000_000, 1.0)

    _poll_item(db, item, driver)

    driver.get_files_progress.assert_called_once_with("packhash123", [1])
    updated = db.get_active_download("dl-pack-1")
    assert updated["size_bytes"] == 15_000_000
    assert updated["progress"] == 100.0


def test_poll_keeps_torrent_progress_without_selected_files(db):
    item = _insert_active_download(db, "dl-whole-1", selected_files=None)
    driver = MagicMock()
    driver.get_status.return_value = {
        "status": "downloading",
        "progress": 42.5,
        "size_bytes": 61_000_000,
    }
    driver.get_files_progress.return_value = (15_000_000, 1.0)

    _poll_item(db, item, driver)

    driver.get_files_progress.assert_not_called()
    updated = db.get_active_download("dl-whole-1")
    assert updated["size_bytes"] == 61_000_000
    assert updated["progress"] == 42.5


def test_queue_record_marks_seeding_shared_with_pack():
    now = datetime.now(timezone.utc)
    base_row = {
        "id": "dl-1",
        "artist": "Prince",
        "title": "1999",
        "status": "completed",
        "protocol": "torrent",
        "progress": 100.0,
        "size_bytes": 15_000_000,
        "seed_ratio_current": 0.5,
        "seed_ratio_target": 1.0,
        "seeding_seconds": 300,
        "seed_time_target_minutes": 60,
        "seed_rule_source": "global",
    }
    pack_rec = native_queue_record(
        {**base_row, "selected_files": [{"file_index": 1, "path": "pack/02.flac"}]},
        now,
        {"seed_complete_action": "keep"},
    )
    whole_rec = native_queue_record(
        {**base_row, "selected_files": None},
        now,
        {"seed_complete_action": "keep"},
    )
    assert pack_rec["seeding"]["shared_with_pack"] is True
    assert whole_rec["seeding"]["shared_with_pack"] is False


def test_queue_record_pack_title_and_file():
    now = datetime.now(timezone.utc)
    row = {
        "id": "dl-pack-detail",
        "artist": "Prince",
        "title": "Prince - 1999 [MP3] (in pack: Essentials Pack - Part 2 0f 4 - Various Artists (MP3))",
        "status": "downloading",
        "protocol": "torrent",
        "progress": 50.0,
        "size_bytes": 10_000_000,
        "selected_files": '[{"file_index": 7, "path": "Essentials/Prince - 1999.mp3"}]',
    }
    rec = native_queue_record(row, now)
    assert rec["pack_title"] == "Essentials Pack - Part 2 0f 4 - Various Artists (MP3)"
    assert rec["pack_file"] == "Prince - 1999.mp3"


def test_queue_record_without_pack_has_no_pack_fields():
    now = datetime.now(timezone.utc)
    row = {
        "id": "dl-whole-detail",
        "artist": "Prince",
        "title": "Prince - 1999 [FLAC]",
        "status": "downloading",
        "protocol": "torrent",
        "progress": 50.0,
        "size_bytes": 10_000_000,
        "selected_files": None,
    }
    rec = native_queue_record(row, now)
    assert rec["pack_title"] is None
    assert rec["pack_file"] is None
