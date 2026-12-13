"""Tests for Soulseek pinned sole-source retries and presence wake-up."""

from __future__ import annotations

import logging
from unittest.mock import MagicMock, patch

import pytest

from trackseerr import slskd_pinned
from trackseerr.backlog_worker import WantedBacklogWorker
from trackseerr.item_history import TRIGGER_SYSTEM
from trackseerr.media_servers import refresh_scheduler
from trackseerr.models import (
    ActiveDownload,
    DownloadClientConfig,
    DownloadDriverType,
    MusicRequest,
    RequestStatus,
)
from trackseerr.storage import Database


@pytest.fixture(autouse=True)
def _reset_state():
    refresh_scheduler.reset_for_tests()
    slskd_pinned._last_presence_check_at = None
    yield
    refresh_scheduler.reset_for_tests()
    slskd_pinned._last_presence_check_at = None


@pytest.fixture
def test_db():
    db = Database(":memory:")
    yield db
    db.close()


def _seed_slskd_client(db: Database, cid: str = "cl-slskd") -> dict:
    return db.create_download_client(
        DownloadClientConfig(
            id=cid,
            name=cid,
            driver_type=DownloadDriverType.SLSKD,
            host_url="http://slskd:5030",
            priority=1,
            enabled=True,
        )
    )


def _seed_track(db: Database, track_id: str = "trk-1", artist_id: str = "art-1", album_id: str = "alb-1") -> None:
    db.upsert_library_artist({"id": artist_id, "name": "Rare Artist", "monitored": True})
    db.upsert_library_album({"id": album_id, "artist_id": artist_id, "title": "Rare Album", "monitored": True})
    db.upsert_library_track(
        {
            "id": track_id,
            "album_id": album_id,
            "artist_id": artist_id,
            "title": "Rare Song",
            "monitored": True,
        }
    )


def _pin(
    db: Database,
    *,
    release_id: str = "alice::Music%2FRare%20Song.flac",
    track_id: str | None = "trk-1",
    album_id: str | None = "alb-1",
    request_id: str | None = None,
    username: str = "alice",
    filename: str = "Music/Rare Song.flac",
    size_bytes: int = 25_000_000,
    title: str = "Rare Song",
    artist: str = "Rare Artist",
    quality: str = "FLAC",
    score: int = 85,
) -> None:
    db.pin_slskd_source(
        release_id=release_id,
        track_id=track_id,
        album_id=album_id,
        request_id=request_id,
        username=username,
        filename=filename,
        size_bytes=size_bytes,
        title=title,
        artist=artist,
        quality=quality,
        score=score,
    )


def test_due_pin_is_grabbed_without_search(test_db, caplog):
    _seed_slskd_client(test_db)
    _seed_track(test_db)
    _pin(test_db)

    driver = MagicMock()
    driver.get_user_status.return_value = True
    grab_mock = MagicMock(return_value={"success": True, "download_id": "dl-1"})
    search_mock = MagicMock()

    with (
        patch.object(slskd_pinned, "get_acquisition_driver", return_value=driver),
        patch.object(slskd_pinned.acquisition_coordinator, "grab_candidate", grab_mock),
        patch.object(slskd_pinned.acquisition_coordinator, "search_and_grab", search_mock),
        caplog.at_level(logging.INFO, logger="trackseerr.slskd_pinned"),
    ):
        counts = slskd_pinned.retry_due_pins(test_db)

    assert counts == {"due": 1, "tried": 1, "grabbed": 1, "struck": 0, "dropped": 0}
    search_mock.assert_not_called()
    grab_mock.assert_called_once()
    cand = grab_mock.call_args.args[1]
    assert cand.download_id == "alice::Music%2FRare%20Song.flac"
    assert cand.protocol == "slskd"
    assert cand.extra == {"username": "alice", "filename": "Music/Rare Song.flac", "size": 25_000_000}
    kwargs = grab_mock.call_args.kwargs
    assert kwargs["parsed_quality"] == "FLAC"
    assert kwargs["score"] == 85
    assert kwargs["track_id"] == "trk-1"
    assert kwargs["upgrade"] is False
    assert kwargs["trigger"].kind == TRIGGER_SYSTEM
    assert any("Retrying rare source alice for 'Rare Song'" in r.message for r in caplog.records)


def test_offline_user_pin_struck_up_the_ladder(test_db):
    _seed_slskd_client(test_db)
    _seed_track(test_db)
    _pin(test_db)

    driver = MagicMock()
    driver.get_user_status.return_value = False
    grab_mock = MagicMock()

    with (
        patch.object(slskd_pinned, "get_acquisition_driver", return_value=driver),
        patch.object(slskd_pinned.acquisition_coordinator, "grab_candidate", grab_mock),
    ):
        counts = slskd_pinned.retry_due_pins(test_db)

    assert counts == {"due": 1, "tried": 0, "grabbed": 0, "struck": 1, "dropped": 0}
    grab_mock.assert_not_called()
    pin = test_db.get_slskd_pin("alice::Music%2FRare%20Song.flac")
    assert pin is not None
    assert pin["strikes"] == 1
    assert pin["retry_after"] is not None
    assert test_db.list_due_slskd_pins() == []


def test_user_seen_online_makes_pin_due(test_db):
    _seed_slskd_client(test_db)
    _seed_track(test_db)
    _pin(test_db)
    test_db.strike_slskd_pin("alice::Music%2FRare%20Song.flac")
    assert test_db.list_due_slskd_pins() == []

    driver = MagicMock()
    driver.get_user_status.return_value = True

    with patch.object(slskd_pinned, "get_acquisition_driver", return_value=driver):
        woken = slskd_pinned.check_pinned_users_online(test_db)
        # Second call within 15 min is throttled
        woken_again = slskd_pinned.check_pinned_users_online(test_db)

    assert woken == 1
    assert woken_again == 0
    driver.get_user_status.assert_called_once_with("alice")
    due = test_db.list_due_slskd_pins()
    assert len(due) == 1
    assert due[0]["release_id"] == "alice::Music%2FRare%20Song.flac"


def test_pin_dropped_when_track_owned_at_cutoff(test_db):
    _seed_slskd_client(test_db)
    _seed_track(test_db)
    _pin(test_db)
    test_db.upsert_library_file(
        {
            "track_id": "trk-1",
            "file_path": "/music/Rare Artist/Rare Album/Rare Song.flac",
            "cutoff_met": True,
        }
    )

    driver = MagicMock()
    grab_mock = MagicMock()

    with (
        patch.object(slskd_pinned, "get_acquisition_driver", return_value=driver),
        patch.object(slskd_pinned.acquisition_coordinator, "grab_candidate", grab_mock),
    ):
        counts = slskd_pinned.retry_due_pins(test_db)

    assert counts == {"due": 1, "tried": 0, "grabbed": 0, "struck": 0, "dropped": 1}
    grab_mock.assert_not_called()
    assert test_db.get_slskd_pin("alice::Music%2FRare%20Song.flac") is None


def test_pin_skipped_while_download_active(test_db):
    client = _seed_slskd_client(test_db)
    _seed_track(test_db)
    _pin(test_db)
    test_db.create_active_download(
        ActiveDownload(
            id="dl-active-1",
            title="Rare Song",
            artist="Rare Artist",
            client_id=str(client["id"]),
            download_hash="other::file.flac",
            status="downloading",
            track_id="trk-1",
        )
    )

    driver = MagicMock()
    grab_mock = MagicMock()

    with (
        patch.object(slskd_pinned, "get_acquisition_driver", return_value=driver),
        patch.object(slskd_pinned.acquisition_coordinator, "grab_candidate", grab_mock),
    ):
        counts = slskd_pinned.retry_due_pins(test_db)

    assert counts == {"due": 1, "tried": 0, "grabbed": 0, "struck": 0, "dropped": 0}
    grab_mock.assert_not_called()
    driver.get_user_status.assert_not_called()
    assert test_db.get_slskd_pin("alice::Music%2FRare%20Song.flac") is not None


def test_read_only_does_nothing(test_db, monkeypatch):
    _seed_slskd_client(test_db)
    _seed_track(test_db)
    _pin(test_db)
    test_db.strike_slskd_pin("alice::Music%2FRare%20Song.flac")

    monkeypatch.setenv("READ_ONLY", "1")
    driver = MagicMock()
    grab_mock = MagicMock()

    with (
        patch.object(slskd_pinned, "get_acquisition_driver", return_value=driver),
        patch.object(slskd_pinned.acquisition_coordinator, "grab_candidate", grab_mock),
    ):
        woken = slskd_pinned.check_pinned_users_online(test_db)
        # Also make a due pin and verify retry_due_pins returns zeros
        test_db.make_slskd_pins_due_for_user("alice")
        counts = slskd_pinned.retry_due_pins(test_db)

    assert woken == 0
    assert counts == {"due": 0, "tried": 0, "grabbed": 0, "struck": 0, "dropped": 0}
    driver.get_user_status.assert_not_called()
    grab_mock.assert_not_called()


def test_backlog_sweep_runs_pinned_retry_and_survives_sqlite_error(test_db):
    worker = WantedBacklogWorker()
    worker.pace_delay = 0.0

    with (
        patch("trackseerr.backlog_worker.check_pinned_users_online", return_value=1) as mock_wake,
        patch(
            "trackseerr.backlog_worker.retry_due_pins",
            return_value={"due": 2, "tried": 1, "grabbed": 1, "struck": 0, "dropped": 0},
        ) as mock_retry,
    ):
        stats = worker._sweep(test_db)

    mock_wake.assert_called_once_with(test_db)
    mock_retry.assert_called_once_with(test_db)
    assert stats["pinned_woken"] == 1
    assert stats["pinned_grabbed"] == 1

    import sqlite3

    with patch("trackseerr.backlog_worker.check_pinned_users_online", side_effect=sqlite3.OperationalError("locked")):
        stats_after_err = worker._sweep(test_db)
    assert stats_after_err["pinned_woken"] == 0


def test_bug7_pin_not_skipped_by_seeding_completed_album_download(test_db):
    client = _seed_slskd_client(test_db)
    _seed_track(test_db)
    _pin(test_db)
    test_db.create_active_download(
        ActiveDownload(
            id="dl-seed-alb",
            title="Rare Album",
            artist="Rare Artist",
            client_id=str(client["id"]),
            download_hash="alb-seed-hash",
            item_type="album",
            status="completed",
            album_id="alb-1",
        )
    )
    test_db.add_download_placed_files("dl-seed-alb", ["/music/Rare Artist/Rare Album/01.mp3"], "copy")

    driver = MagicMock()
    driver.get_user_status.return_value = True
    grab_mock = MagicMock(return_value={"success": True, "download_id": "dl-pin"})

    with (
        patch.object(slskd_pinned, "get_acquisition_driver", return_value=driver),
        patch.object(slskd_pinned.acquisition_coordinator, "grab_candidate", grab_mock),
    ):
        counts = slskd_pinned.retry_due_pins(test_db)

    assert counts == {"due": 1, "tried": 1, "grabbed": 1, "struck": 0, "dropped": 0}
    grab_mock.assert_called_once()


def test_bug7_pin_not_skipped_by_warned_unplaced_or_hidden_album_download(test_db):
    client = _seed_slskd_client(test_db)
    _seed_track(test_db)
    _pin(test_db)
    test_db.create_active_download(
        ActiveDownload(
            id="dl-warn-alb",
            title="Rare Album",
            artist="Rare Artist",
            client_id=str(client["id"]),
            download_hash="alb-warn-hash",
            item_type="album",
            status="warning",
            album_id="alb-1",
        )
    )
    test_db.create_active_download(
        ActiveDownload(
            id="dl-hidden-alb",
            title="Rare Album Hidden",
            artist="Rare Artist",
            client_id=str(client["id"]),
            download_hash="alb-hidden-hash",
            item_type="album",
            status="downloading",
            album_id="alb-1",
        )
    )
    test_db.hide_active_download_from_queue("dl-hidden-alb")

    driver = MagicMock()
    driver.get_user_status.return_value = True
    grab_mock = MagicMock(return_value={"success": True, "download_id": "dl-pin"})

    with (
        patch.object(slskd_pinned, "get_acquisition_driver", return_value=driver),
        patch.object(slskd_pinned.acquisition_coordinator, "grab_candidate", grab_mock),
    ):
        counts = slskd_pinned.retry_due_pins(test_db)

    assert counts == {"due": 1, "tried": 1, "grabbed": 1, "struck": 0, "dropped": 0}
    grab_mock.assert_called_once()


def test_bug12_pin_skips_collecting_album_without_striking(test_db):
    _seed_slskd_client(test_db)
    _seed_track(test_db)
    test_db.set_album_collecting("alb-1", True)
    _pin(test_db)

    driver = MagicMock()
    grab_mock = MagicMock()

    with (
        patch.object(slskd_pinned, "get_acquisition_driver", return_value=driver),
        patch.object(slskd_pinned.acquisition_coordinator, "grab_candidate", grab_mock),
    ):
        counts = slskd_pinned.retry_due_pins(test_db)

    assert counts == {"due": 1, "tried": 0, "grabbed": 0, "struck": 0, "dropped": 0}
    driver.get_user_status.assert_not_called()
    grab_mock.assert_not_called()
    pin = test_db.get_slskd_pin("alice::Music%2FRare%20Song.flac")
    assert pin is not None and pin["strikes"] == 0


def test_bug12_request_only_pin_resolves_collecting_album_via_catalog_link(test_db):
    _seed_slskd_client(test_db)
    _seed_track(test_db)
    test_db.set_album_collecting("alb-1", True)
    test_db.upsert_user("u1", "bob", "b@x.tv", is_admin=False)
    test_db.create_request(
        MusicRequest(
            id="req-col",
            user_id="u1",
            item_type="track",
            title="Rare Song",
            artist="Rare Artist",
            status=RequestStatus.PROCESSING,
        )
    )
    test_db.set_request_catalog("req-col", status="seeded", track_id="trk-1", album_id="alb-1")
    _pin(test_db, track_id=None, album_id=None, request_id="req-col")

    driver = MagicMock()
    grab_mock = MagicMock()

    with (
        patch.object(slskd_pinned, "get_acquisition_driver", return_value=driver),
        patch.object(slskd_pinned.acquisition_coordinator, "grab_candidate", grab_mock),
    ):
        counts = slskd_pinned.retry_due_pins(test_db)

    assert counts == {"due": 1, "tried": 0, "grabbed": 0, "struck": 0, "dropped": 0}
    driver.get_user_status.assert_not_called()
    grab_mock.assert_not_called()
    pin = test_db.get_slskd_pin("alice::Music%2FRare%20Song.flac")
    assert pin is not None and pin["strikes"] == 0


def test_bug12_pin_never_strikes_on_collecting_grab_result(test_db):
    _seed_slskd_client(test_db)
    _seed_track(test_db)
    _pin(test_db)

    driver = MagicMock()
    driver.get_user_status.return_value = True
    grab_mock = MagicMock(return_value={"success": False, "collecting": True, "message": "collecting"})

    with (
        patch.object(slskd_pinned, "get_acquisition_driver", return_value=driver),
        patch.object(slskd_pinned.acquisition_coordinator, "grab_candidate", grab_mock),
    ):
        counts = slskd_pinned.retry_due_pins(test_db)

    assert counts == {"due": 1, "tried": 1, "grabbed": 0, "struck": 0, "dropped": 0}
    pin = test_db.get_slskd_pin("alice::Music%2FRare%20Song.flac")
    assert pin is not None and pin["strikes"] == 0 and pin["retry_after"] is None
