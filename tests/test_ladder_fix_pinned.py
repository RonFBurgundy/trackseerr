"""Regression tests ensuring Soulseek pinned retries respect normal grab guards."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest

from trackseerr import slskd_pinned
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


def _seed_slskd_client(
    db: Database,
    cid: str = "cl-slskd",
    *,
    extra_settings: dict | None = None,
) -> dict:
    return db.create_download_client(
        DownloadClientConfig(
            id=cid,
            name=cid,
            driver_type=DownloadDriverType.SLSKD,
            host_url="http://slskd:5030",
            priority=1,
            enabled=True,
            extra_settings_json=json.dumps(extra_settings) if extra_settings is not None else None,
        )
    )


def _seed_track(
    db: Database,
    track_id: str = "trk-1",
    artist_id: str = "art-1",
    album_id: str = "alb-1",
    *,
    title: str = "Rare Song",
    artist_name: str = "Rare Artist",
    artist_monitored: bool = True,
    album_monitored: bool = True,
    track_monitored: bool = True,
) -> None:
    db.upsert_library_artist({"id": artist_id, "name": artist_name, "monitored": artist_monitored})
    db.upsert_library_album(
        {"id": album_id, "artist_id": artist_id, "title": "Rare Album", "monitored": album_monitored}
    )
    db.upsert_library_track(
        {
            "id": track_id,
            "album_id": album_id,
            "artist_id": artist_id,
            "title": title,
            "monitored": track_monitored,
        }
    )


def _seed_request(
    db: Database,
    request_id: str = "req-1",
    *,
    status: RequestStatus = RequestStatus.PROCESSING,
    title: str = "Rare Song",
    artist: str = "Rare Artist",
) -> dict:
    with db._lock:
        db.conn.execute("INSERT OR IGNORE INTO users (id, username) VALUES (?, ?)", ("usr-1", "tester"))
        db.conn.commit()
    return db.create_request(
        MusicRequest(
            id=request_id,
            user_id="usr-1",
            item_type="track",
            title=title,
            artist=artist,
            status=status,
        )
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


def _run_retry(
    db: Database,
    *,
    driver: MagicMock | None = None,
    grab_return: dict | None = None,
    limit: int = 10,
) -> tuple[dict[str, int], MagicMock, MagicMock]:
    drv = driver if driver is not None else MagicMock()
    if driver is None:
        drv.get_user_status.return_value = True
    grab_mock = MagicMock(return_value=grab_return if grab_return is not None else {"success": True, "download_id": "dl-1"})
    with (
        patch.object(slskd_pinned, "get_acquisition_driver", return_value=drv),
        patch.object(slskd_pinned.acquisition_coordinator, "grab_candidate", grab_mock),
    ):
        counts = slskd_pinned.retry_due_pins(db, limit=limit)
    return counts, drv, grab_mock


# ---------------------------------------------------------------------------
# Folder pin
# ---------------------------------------------------------------------------


def test_folder_pin_deleted_not_grabbed(test_db):
    _seed_slskd_client(test_db)
    _seed_track(test_db)
    folder_id = "alice::dir::Music%2FRare%20Album"
    _pin(test_db, release_id=folder_id, track_id=None, album_id="alb-1")

    counts, drv, grab_mock = _run_retry(test_db)

    assert counts == {"due": 1, "tried": 0, "grabbed": 0, "struck": 0, "dropped": 1}
    grab_mock.assert_not_called()
    drv.get_user_status.assert_not_called()
    assert test_db.get_slskd_pin(folder_id) is None


# ---------------------------------------------------------------------------
# Drop rules
# ---------------------------------------------------------------------------


def test_drop_cutoff_met_pin(test_db):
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

    counts, drv, grab_mock = _run_retry(test_db)

    assert counts == {"due": 1, "tried": 0, "grabbed": 0, "struck": 0, "dropped": 1}
    grab_mock.assert_not_called()
    drv.get_user_status.assert_not_called()
    assert test_db.get_slskd_pin("alice::Music%2FRare%20Song.flac") is None


def test_drop_expired_pin_without_track_id(test_db):
    _seed_slskd_client(test_db)
    rel_id = "alice::Music%2FOld%20Song.flac"
    _pin(test_db, release_id=rel_id, track_id=None, album_id=None)
    old_ts = (datetime.now(timezone.utc) - timedelta(days=366)).strftime("%Y-%m-%d %H:%M:%S")
    with test_db._lock:
        test_db.conn.execute(
            "UPDATE slskd_pinned_sources SET created_at = ? WHERE release_id = ?",
            (old_ts, rel_id),
        )
        test_db.conn.commit()

    counts, drv, grab_mock = _run_retry(test_db)

    assert counts == {"due": 1, "tried": 0, "grabbed": 0, "struck": 0, "dropped": 1}
    grab_mock.assert_not_called()
    drv.get_user_status.assert_not_called()
    assert test_db.get_slskd_pin(rel_id) is None


def test_drop_blocklisted_pin(test_db):
    _seed_slskd_client(test_db)
    rel_id = "alice::Music%2FBad%20Rip.flac"
    _pin(test_db, release_id=rel_id, track_id=None, album_id=None, title="Bad Rip")
    test_db.add_to_blocklist(
        source_title="Bad Rip",
        artist="Rare Artist",
        release_guid=rel_id,
        protocol="slskd",
        reason="Corrupted file",
    )

    counts, drv, grab_mock = _run_retry(test_db)

    assert counts == {"due": 1, "tried": 0, "grabbed": 0, "struck": 0, "dropped": 1}
    grab_mock.assert_not_called()
    drv.get_user_status.assert_not_called()
    assert test_db.get_slskd_pin(rel_id) is None


def test_drop_excluded_pin(test_db):
    _seed_slskd_client(test_db)
    _seed_track(test_db, title="Canonical Track Title")
    rel_id = "alice::Music%2F01%20Rare.flac"
    _pin(test_db, release_id=rel_id, title="01 - Rare (FLAC)")
    test_db.add_exclusion("track", "Rare Artist", title="Canonical Track Title", reason="do not want")

    counts, drv, grab_mock = _run_retry(test_db)

    assert counts == {"due": 1, "tried": 0, "grabbed": 0, "struck": 0, "dropped": 1}
    grab_mock.assert_not_called()
    drv.get_user_status.assert_not_called()
    assert test_db.get_slskd_pin(rel_id) is None


def test_drop_pin_with_missing_request(test_db):
    _seed_slskd_client(test_db)
    rel_id = "alice::Music%2FOrphan.flac"
    _pin(test_db, release_id=rel_id, track_id=None, album_id=None, request_id="req-gone")

    counts, drv, grab_mock = _run_retry(test_db)

    assert counts == {"due": 1, "tried": 0, "grabbed": 0, "struck": 0, "dropped": 1}
    grab_mock.assert_not_called()
    drv.get_user_status.assert_not_called()
    assert test_db.get_slskd_pin(rel_id) is None


@pytest.mark.parametrize("status", [RequestStatus.AVAILABLE, RequestStatus.REJECTED])
def test_drop_pin_with_terminal_request(test_db, status):
    _seed_slskd_client(test_db)
    _seed_request(test_db, "req-term", status=status)
    rel_id = f"alice::Music%2F{status.value}.flac"
    _pin(test_db, release_id=rel_id, track_id=None, album_id=None, request_id="req-term")

    counts, drv, grab_mock = _run_retry(test_db)

    assert counts == {"due": 1, "tried": 0, "grabbed": 0, "struck": 0, "dropped": 1}
    grab_mock.assert_not_called()
    drv.get_user_status.assert_not_called()
    assert test_db.get_slskd_pin(rel_id) is None


@pytest.mark.parametrize(
    ("artist_monitored", "album_monitored", "track_monitored"),
    [
        (True, True, False),
        (True, False, True),
        (False, True, True),
    ],
)
def test_drop_unmonitored_library_item_without_open_request(
    test_db, artist_monitored, album_monitored, track_monitored
):
    _seed_slskd_client(test_db)
    _seed_track(
        test_db,
        artist_monitored=artist_monitored,
        album_monitored=album_monitored,
        track_monitored=track_monitored,
    )
    rel_id = "alice::Music%2FUnmonitored.flac"
    _pin(test_db, release_id=rel_id, request_id=None)

    counts, drv, grab_mock = _run_retry(test_db)

    assert counts == {"due": 1, "tried": 0, "grabbed": 0, "struck": 0, "dropped": 1}
    grab_mock.assert_not_called()
    drv.get_user_status.assert_not_called()
    assert test_db.get_slskd_pin(rel_id) is None


@pytest.mark.parametrize("status", [RequestStatus.PENDING, RequestStatus.APPROVED, RequestStatus.PROCESSING])
def test_open_request_keeps_pin_when_track_unmonitored(test_db, status):
    _seed_slskd_client(test_db)
    _seed_track(test_db, track_monitored=False)
    _seed_request(test_db, "req-open", status=status)
    rel_id = f"alice::Music%2F{status.value}.flac"
    _pin(test_db, release_id=rel_id, request_id="req-open")

    counts, _drv, grab_mock = _run_retry(test_db)

    assert counts == {"due": 1, "tried": 1, "grabbed": 1, "struck": 0, "dropped": 0}
    grab_mock.assert_called_once()
    assert test_db.get_slskd_pin(rel_id) is not None


# ---------------------------------------------------------------------------
# Skip rules
# ---------------------------------------------------------------------------


def test_skip_chat_gated_user_pin(test_db):
    client = _seed_slskd_client(test_db)
    _seed_track(test_db)
    rel_id = "Alice::Music%2FGated.flac"
    _pin(test_db, release_id=rel_id, username="Alice")
    until_iso = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    test_db.set_slskd_peer_state(str(client["id"]), "alice", "gated", until_iso)

    counts, drv, grab_mock = _run_retry(test_db)

    assert counts == {"due": 1, "tried": 0, "grabbed": 0, "struck": 0, "dropped": 0}
    grab_mock.assert_not_called()
    drv.get_user_status.assert_not_called()
    assert test_db.get_slskd_pin(rel_id) is not None


@pytest.mark.parametrize("status", ["queued", "downloading", "importing", "completed", "warning"])
def test_skip_active_download_statuses(test_db, status):
    client = _seed_slskd_client(test_db)
    _seed_track(test_db)
    _pin(test_db)
    test_db.create_active_download(
        ActiveDownload(
            id=f"dl-{status}",
            title="Rare Song",
            artist="Rare Artist",
            client_id=str(client["id"]),
            download_hash="other::file.flac",
            status=status,
            track_id="trk-1",
        )
    )

    counts, drv, grab_mock = _run_retry(test_db)

    assert counts == {"due": 1, "tried": 0, "grabbed": 0, "struck": 0, "dropped": 0}
    grab_mock.assert_not_called()
    drv.get_user_status.assert_not_called()
    assert test_db.get_slskd_pin("alice::Music%2FRare%20Song.flac") is not None


def test_skip_active_download_matching_request_id(test_db):
    client = _seed_slskd_client(test_db)
    _seed_request(test_db, "req-active", status=RequestStatus.PROCESSING)
    rel_id = "alice::Music%2FReqActive.flac"
    _pin(test_db, release_id=rel_id, track_id=None, album_id=None, request_id="req-active")
    test_db.create_active_download(
        ActiveDownload(
            id="dl-req-1",
            title="Rare Song",
            artist="Rare Artist",
            client_id=str(client["id"]),
            download_hash="other::file.flac",
            status="warning",
            request_id="req-active",
        )
    )

    counts, drv, grab_mock = _run_retry(test_db)

    assert counts == {"due": 1, "tried": 0, "grabbed": 0, "struck": 0, "dropped": 0}
    grab_mock.assert_not_called()
    drv.get_user_status.assert_not_called()
    assert test_db.get_slskd_pin(rel_id) is not None


def test_skip_parked_pending_release_pin(test_db):
    _seed_slskd_client(test_db)
    _seed_track(test_db)
    _pin(test_db)
    now = datetime.now(timezone.utc)
    test_db.upsert_pending_release(
        {
            "item_key": "track:trk-1",
            "title": "Rare Song",
            "artist_name": "Rare Artist",
            "item_type": "track",
            "track_id": "trk-1",
            "album_id": "alb-1",
            "protocol": "slskd",
            "quality": "FLAC",
            "added_at": now.isoformat(),
            "release_at": (now + timedelta(hours=1)).isoformat(),
        }
    )

    counts, drv, grab_mock = _run_retry(test_db)

    assert counts == {"due": 1, "tried": 0, "grabbed": 0, "struck": 0, "dropped": 0}
    grab_mock.assert_not_called()
    drv.get_user_status.assert_not_called()
    assert test_db.get_slskd_pin("alice::Music%2FRare%20Song.flac") is not None


def test_skip_slskd_cooldown_pin(test_db):
    _seed_slskd_client(test_db)
    _seed_track(test_db)
    rel_id = "alice::Music%2FRare%20Song.flac"
    _pin(test_db, release_id=rel_id)
    test_db.record_slskd_strike(rel_id, "Transfer timed out")

    counts, drv, grab_mock = _run_retry(test_db)

    assert counts == {"due": 1, "tried": 0, "grabbed": 0, "struck": 0, "dropped": 0}
    grab_mock.assert_not_called()
    drv.get_user_status.assert_not_called()
    assert test_db.get_slskd_pin(rel_id) is not None


# ---------------------------------------------------------------------------
# In-sweep dedup, configured ladder, presence checks
# ---------------------------------------------------------------------------


def test_two_pins_same_track_grab_once(test_db):
    _seed_slskd_client(test_db)
    _seed_track(test_db)
    rel_1 = "alice::Music%2FRare%20Song.flac"
    rel_2 = "bob::Music%2FRare%20Song.flac"
    _pin(test_db, release_id=rel_1, username="alice")
    _pin(test_db, release_id=rel_2, username="bob")

    counts, _drv, grab_mock = _run_retry(test_db)

    assert counts == {"due": 2, "tried": 1, "grabbed": 1, "struck": 0, "dropped": 0}
    grab_mock.assert_called_once()
    grabbed_pin = test_db.get_slskd_pin(rel_1)
    assert grabbed_pin is not None
    assert grabbed_pin["last_tried_at"] is not None


def test_custom_ladder_used_for_pin_strikes(test_db):
    _seed_slskd_client(test_db, extra_settings={"ladder_minutes": [15, 45]})
    _seed_track(test_db)
    rel_id = "alice::Music%2FRare%20Song.flac"
    _pin(test_db, release_id=rel_id)

    drv = MagicMock()
    drv.get_user_status.return_value = False
    before = datetime.now(timezone.utc)
    counts, _drv, grab_mock = _run_retry(test_db, driver=drv)

    assert counts == {"due": 1, "tried": 0, "grabbed": 0, "struck": 1, "dropped": 0}
    grab_mock.assert_not_called()
    pin = test_db.get_slskd_pin(rel_id)
    assert pin is not None
    assert pin["strikes"] == 1
    retry_after = datetime.strptime(pin["retry_after"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    delta_minutes = (retry_after - before).total_seconds() / 60.0
    assert 13.0 <= delta_minutes <= 17.0


def test_status_checked_once_per_user(test_db):
    _seed_slskd_client(test_db)
    _seed_track(test_db, track_id="trk-1", title="Song One")
    _seed_track(test_db, track_id="trk-2", title="Song Two")
    _pin(test_db, release_id="alice::Music%2FSong%20One.flac", track_id="trk-1", username="alice", title="Song One")
    _pin(test_db, release_id="Alice::Music%2FSong%20Two.flac", track_id="trk-2", username="Alice", title="Song Two")

    drv = MagicMock()
    drv.get_user_status.return_value = True
    counts, drv, grab_mock = _run_retry(test_db, driver=drv)

    assert counts == {"due": 2, "tried": 2, "grabbed": 2, "struck": 0, "dropped": 0}
    assert grab_mock.call_count == 2
    assert drv.get_user_status.call_count == 1


def test_presence_unsupported_skips_remaining_checks(test_db):
    _seed_slskd_client(test_db)
    _seed_track(test_db, track_id="trk-1", title="Song One")
    _seed_track(test_db, track_id="trk-2", title="Song Two")
    _pin(test_db, release_id="alice::Music%2FSong%20One.flac", track_id="trk-1", username="alice", title="Song One")
    _pin(test_db, release_id="bob::Music%2FSong%20Two.flac", track_id="trk-2", username="bob", title="Song Two")

    drv = MagicMock()
    drv.get_user_status.return_value = None
    counts, drv, grab_mock = _run_retry(test_db, driver=drv)

    assert counts == {"due": 2, "tried": 2, "grabbed": 2, "struck": 0, "dropped": 0}
    assert grab_mock.call_count == 2
    drv.get_user_status.assert_called_once_with("alice")


def test_check_pinned_users_online_orders_by_oldest_last_tried_at(test_db):
    _seed_slskd_client(test_db)
    future = (datetime.now(timezone.utc) + timedelta(hours=6)).strftime("%Y-%m-%d %H:%M:%S")
    base = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)

    # Seed 25 cooled-down users in reverse order so insertion order differs from oldest last_tried_at.
    for idx in reversed(range(25)):
        uname = f"user{idx:02d}"
        rel_id = f"{uname}::Music%2FSong.flac"
        _pin(test_db, release_id=rel_id, track_id=None, album_id=None, username=uname)
        last_tried = None if idx == 0 else (base + timedelta(minutes=idx)).strftime("%Y-%m-%d %H:%M:%S")
        with test_db._lock:
            test_db.conn.execute(
                "UPDATE slskd_pinned_sources SET retry_after = ?, last_tried_at = ? WHERE release_id = ?",
                (future, last_tried, rel_id),
            )
            test_db.conn.commit()

    checked: list[str] = []
    drv = MagicMock()

    def _status(username: str) -> bool:
        checked.append(username)
        return False

    drv.get_user_status.side_effect = _status
    with patch.object(slskd_pinned, "get_acquisition_driver", return_value=drv):
        slskd_pinned.check_pinned_users_online(test_db)

    assert checked == [f"user{idx:02d}" for idx in range(20)]
