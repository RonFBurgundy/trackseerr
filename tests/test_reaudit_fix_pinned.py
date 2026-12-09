"""Regression tests for rare-source Soulseek pinned retry re-audit findings (#1, #2, #3, #4, #7, #11, #12)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import httpx
import pytest

from trackseerr import slskd_pinned
from trackseerr.backlog_worker import WantedBacklogWorker
from trackseerr.clients.acquisition.slskd import SlskdDriver
from trackseerr.media_servers import refresh_scheduler
from trackseerr.models import (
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
    priority: int = 1,
    extra_settings: dict | None = None,
) -> dict:
    return db.create_download_client(
        DownloadClientConfig(
            id=cid,
            name=cid,
            driver_type=DownloadDriverType.SLSKD,
            host_url="http://slskd:5030",
            priority=priority,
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
    album_title: str = "Rare Album",
    album_mbid: str | None = None,
    artist_monitored: bool = True,
    album_monitored: bool = True,
    track_monitored: bool = True,
) -> None:
    db.upsert_library_artist({"id": artist_id, "name": artist_name, "monitored": artist_monitored})
    album_payload: dict = {
        "id": album_id,
        "artist_id": artist_id,
        "title": album_title,
        "monitored": album_monitored,
    }
    if album_mbid is not None:
        album_payload["mb_release_group_id"] = album_mbid
    db.upsert_library_album(album_payload)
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
    cutoff_met: bool = True,
    catalog_track_id: str | None = None,
    catalog_album_id: str | None = None,
) -> dict:
    with db._lock:
        db.conn.execute("INSERT OR IGNORE INTO users (id, username) VALUES (?, ?)", ("usr-1", "tester"))
        db.conn.commit()
    req = db.create_request(
        MusicRequest(
            id=request_id,
            user_id="usr-1",
            item_type="track",
            title=title,
            artist=artist,
            status=status,
            cutoff_met=cutoff_met,
        )
    )
    if catalog_track_id is not None or catalog_album_id is not None:
        db.set_request_catalog(
            request_id,
            status="seeded",
            track_id=catalog_track_id,
            album_id=catalog_album_id,
        )
    return req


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
        drv.user_status_unsupported = False
    grab_mock = MagicMock(
        return_value=grab_return if grab_return is not None else {"success": True, "download_id": "dl-1"}
    )
    with (
        patch.object(slskd_pinned, "get_acquisition_driver", return_value=drv),
        patch.object(slskd_pinned.acquisition_coordinator, "grab_candidate", grab_mock),
    ):
        counts = slskd_pinned.retry_due_pins(db, limit=limit)
    return counts, drv, grab_mock


# ---------------------------------------------------------------------------
# #1: _is_pin_wanted — upgrades, open catalog_track_id requests, monitored fallback
# ---------------------------------------------------------------------------


def test_upgrade_request_pin_is_kept_and_retried(test_db):
    _seed_slskd_client(test_db)
    _seed_request(test_db, "req-upg", status=RequestStatus.AVAILABLE, cutoff_met=False)
    rel_id = "alice::Music%2FUpgrade.flac"
    _pin(test_db, release_id=rel_id, track_id=None, album_id=None, request_id="req-upg")

    counts, _drv, grab_mock = _run_retry(test_db)

    assert counts == {"due": 1, "tried": 1, "grabbed": 1, "struck": 0, "dropped": 0}
    grab_mock.assert_called_once()
    assert test_db.get_slskd_pin(rel_id) is not None


def test_unmonitored_track_pin_kept_when_open_request_targets_catalog_track_id(test_db):
    _seed_slskd_client(test_db)
    _seed_track(test_db, track_id="trk-1", album_id="alb-1", album_monitored=False, track_monitored=False)
    _seed_request(
        test_db,
        "req-open",
        status=RequestStatus.PROCESSING,
        catalog_track_id="trk-1",
        catalog_album_id="alb-1",
    )
    rel_id = "alice::Music%2FCatalogReq.flac"
    _pin(test_db, release_id=rel_id, track_id="trk-1", album_id="alb-1", request_id=None)

    counts, _drv, grab_mock = _run_retry(test_db)

    assert counts == {"due": 1, "tried": 1, "grabbed": 1, "struck": 0, "dropped": 0}
    grab_mock.assert_called_once()
    assert test_db.get_slskd_pin(rel_id) is not None


@pytest.mark.parametrize("close_action", ["reject", "delete"])
def test_monitored_track_pin_kept_when_linked_request_closed_or_deleted(test_db, close_action):
    _seed_slskd_client(test_db)
    _seed_track(test_db, track_id="trk-1", artist_monitored=True, album_monitored=True, track_monitored=True)
    _seed_request(test_db, "req-closed", status=RequestStatus.PROCESSING)
    if close_action == "reject":
        test_db.update_request_status("req-closed", RequestStatus.REJECTED)
    else:
        test_db.delete_request("req-closed")

    rel_id = "alice::Music%2FMonitoredFallback.flac"
    _pin(test_db, release_id=rel_id, track_id="trk-1", album_id="alb-1", request_id="req-closed")

    counts, _drv, grab_mock = _run_retry(test_db)

    assert counts == {"due": 1, "tried": 1, "grabbed": 1, "struck": 0, "dropped": 0}
    grab_mock.assert_called_once()
    assert test_db.get_slskd_pin(rel_id) is not None


# ---------------------------------------------------------------------------
# #2: pending_releases album-only match only counts for album-level pending rows
# ---------------------------------------------------------------------------


def test_sibling_track_pending_release_does_not_skip_pin(test_db):
    _seed_slskd_client(test_db)
    _seed_track(test_db, track_id="trk-1", album_id="alb-1", title="Track One")
    _seed_track(test_db, track_id="trk-2", album_id="alb-1", title="Track Two")
    _pin(test_db, release_id="alice::Music%2FTrack%20One.flac", track_id="trk-1", album_id="alb-1", title="Track One")

    now = datetime.now(timezone.utc)
    test_db.upsert_pending_release(
        {
            "item_key": "track:trk-2",
            "title": "Track Two",
            "artist_name": "Rare Artist",
            "item_type": "track",
            "track_id": "trk-2",
            "album_id": "alb-1",
            "protocol": "slskd",
            "quality": "FLAC",
            "added_at": now.isoformat(),
            "release_at": (now + timedelta(hours=1)).isoformat(),
        }
    )

    counts, _drv, grab_mock = _run_retry(test_db)

    assert counts == {"due": 1, "tried": 1, "grabbed": 1, "struck": 0, "dropped": 0}
    grab_mock.assert_called_once()


def test_album_level_pending_release_still_skips_track_pin(test_db):
    _seed_slskd_client(test_db)
    _seed_track(test_db, track_id="trk-1", album_id="alb-1", title="Track One")
    _pin(test_db, release_id="alice::Music%2FTrack%20One.flac", track_id="trk-1", album_id="alb-1", title="Track One")

    now = datetime.now(timezone.utc)
    test_db.upsert_pending_release(
        {
            "item_key": "album:alb-1",
            "title": "Rare Album",
            "artist_name": "Rare Artist",
            "item_type": "album",
            "track_id": None,
            "album_id": "alb-1",
            "protocol": "torrent",
            "quality": "FLAC",
            "added_at": now.isoformat(),
            "release_at": (now + timedelta(hours=1)).isoformat(),
        }
    )

    counts, drv, grab_mock = _run_retry(test_db)

    assert counts == {"due": 1, "tried": 0, "grabbed": 0, "struck": 0, "dropped": 0}
    grab_mock.assert_not_called()
    drv.get_user_status.assert_not_called()


# ---------------------------------------------------------------------------
# #3: info_hash blocklist match & album title/MBID exclusions
# ---------------------------------------------------------------------------


def test_info_hash_blocklist_entry_drops_pin(test_db):
    _seed_slskd_client(test_db)
    _seed_track(test_db)
    rel_id = "Alice::Music%2FBad%20Rip.flac"
    _pin(test_db, release_id=rel_id, title="Completely Different Title")
    test_db.add_to_blocklist(
        source_title="Some Other Source Title",
        artist="Rare Artist",
        release_guid="dl-import-failed-1",
        info_hash=rel_id.lower(),
        protocol="slskd",
        reason="Import verification failed",
    )

    counts, drv, grab_mock = _run_retry(test_db)

    assert counts == {"due": 1, "tried": 0, "grabbed": 0, "struck": 0, "dropped": 1}
    grab_mock.assert_not_called()
    drv.get_user_status.assert_not_called()
    assert test_db.get_slskd_pin(rel_id) is None


def test_album_exclusion_by_title_drops_pin(test_db):
    _seed_slskd_client(test_db)
    _seed_track(test_db, album_title="Forbidden Album")
    rel_id = "alice::Music%2FRare%20Song.flac"
    _pin(test_db, release_id=rel_id)
    test_db.add_exclusion("album", "Rare Artist", title="Forbidden Album", reason="skip album")

    counts, drv, grab_mock = _run_retry(test_db)

    assert counts == {"due": 1, "tried": 0, "grabbed": 0, "struck": 0, "dropped": 1}
    grab_mock.assert_not_called()
    drv.get_user_status.assert_not_called()
    assert test_db.get_slskd_pin(rel_id) is None


def test_album_exclusion_by_mbid_drops_pin(test_db):
    _seed_slskd_client(test_db)
    mbid = "11111111-2222-3333-4444-555555555555"
    _seed_track(test_db, album_title="Original Album Title", album_mbid=mbid)
    rel_id = "alice::Music%2FRare%20Song.flac"
    _pin(test_db, release_id=rel_id)
    test_db.add_exclusion("album", "Different Artist Name", title="Different Title", mbid=mbid, reason="mbid block")

    counts, drv, grab_mock = _run_retry(test_db)

    assert counts == {"due": 1, "tried": 0, "grabbed": 0, "struck": 0, "dropped": 1}
    grab_mock.assert_not_called()
    drv.get_user_status.assert_not_called()
    assert test_db.get_slskd_pin(rel_id) is None


# ---------------------------------------------------------------------------
# #4: skipped pins stamp last_tried_at so pins #11+ are not starved
# ---------------------------------------------------------------------------


def test_skipped_pins_stamp_last_tried_at_and_do_not_starve_later_pins(test_db):
    client = _seed_slskd_client(test_db)
    until_iso = (datetime.now(timezone.utc) + timedelta(days=7)).isoformat()
    test_db.set_slskd_peer_state(str(client["id"]), "bob", "gated", until_iso)

    for idx in range(10):
        tid = f"trk-bob-{idx}"
        _seed_track(test_db, track_id=tid, title=f"Bob Song {idx}")
        _pin(
            test_db,
            release_id=f"bob::Music%2FSong{idx}.flac",
            track_id=tid,
            username="bob",
            title=f"Bob Song {idx}",
        )

    _seed_track(test_db, track_id="trk-carol", title="Carol Song")
    carol_rel = "carol::Music%2FCarol.flac"
    _pin(test_db, release_id=carol_rel, track_id="trk-carol", username="carol", title="Carol Song")

    # Sweep 1 encounters Bob's 10 gated pins, skips them, and stamps last_tried_at.
    counts_1, _drv_1, grab_1 = _run_retry(test_db, limit=10)
    assert counts_1 == {"due": 10, "tried": 0, "grabbed": 0, "struck": 0, "dropped": 0}
    grab_1.assert_not_called()
    for idx in range(10):
        pin_row = test_db.get_slskd_pin(f"bob::Music%2FSong{idx}.flac")
        assert pin_row is not None
        assert pin_row["last_tried_at"] is not None

    # Sweep 2 rotates to Carol's pin #11 and grabs it instead of starving on Bob's 10 pins.
    counts_2, _drv_2, grab_2 = _run_retry(test_db, limit=10)
    assert counts_2["grabbed"] == 1
    grab_2.assert_called_once()
    assert grab_2.call_args.args[1].download_id == carol_rel


# ---------------------------------------------------------------------------
# #7: backlog_worker._sweep survives non-SQLite exceptions from pinned calls
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "exc",
    [
        ValueError("invalid slskd host URL"),
        RuntimeError("driver init failed"),
        OSError("network unreachable"),
        httpx.ConnectError("connection refused"),
    ],
)
def test_backlog_sweep_continues_after_non_sqlite_pinned_errors(test_db, exc):
    worker = WantedBacklogWorker()
    worker.pace_delay = 0.0

    with (
        patch("trackseerr.backlog_worker.check_pinned_users_online", side_effect=exc),
        patch.object(worker, "_collect_sweep_items", return_value=[]) as mock_collect,
    ):
        stats = worker._sweep(test_db)

    assert stats["pinned_woken"] == 0
    assert stats["pinned_due"] == 0
    mock_collect.assert_called_once()


# ---------------------------------------------------------------------------
# #11: gated peers and strike policy across ALL enabled slskd clients
# ---------------------------------------------------------------------------


def test_gated_peer_on_second_slskd_client_is_skipped(test_db):
    _seed_slskd_client(test_db, cid="slskd-1", priority=1)
    client_2 = _seed_slskd_client(test_db, cid="slskd-2", priority=2)
    _seed_track(test_db)
    rel_id = "bob::Music%2FRare%20Song.flac"
    _pin(test_db, release_id=rel_id, username="bob")

    until_iso = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    test_db.set_slskd_peer_state(str(client_2["id"]), "bob", "gated", until_iso)

    counts, drv, grab_mock = _run_retry(test_db)

    assert counts == {"due": 1, "tried": 0, "grabbed": 0, "struck": 0, "dropped": 0}
    grab_mock.assert_not_called()
    drv.get_user_status.assert_not_called()


def test_custom_strike_policy_on_second_slskd_client_is_applied(test_db):
    _seed_slskd_client(test_db, cid="slskd-1", priority=1)
    _seed_slskd_client(test_db, cid="slskd-2", priority=2, extra_settings={"ladder_minutes": [15, 45]})
    _seed_track(test_db)
    rel_id = "alice::Music%2FRare%20Song.flac"
    _pin(test_db, release_id=rel_id)

    drv = MagicMock()
    drv.get_user_status.return_value = False
    drv.user_status_unsupported = False
    before = datetime.now(timezone.utc)
    counts, _drv, grab_mock = _run_retry(test_db, driver=drv)

    assert counts == {"due": 1, "tried": 0, "grabbed": 0, "struck": 1, "dropped": 0}
    grab_mock.assert_not_called()
    pin = test_db.get_slskd_pin(rel_id)
    assert pin is not None
    retry_after = datetime.strptime(pin["retry_after"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    delta_minutes = (retry_after - before).total_seconds() / 60.0
    assert 13.0 <= delta_minutes <= 17.0


# ---------------------------------------------------------------------------
# #12: explicit unsupported presence signal & rotating presence beyond first 20
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("status_code", [404, 405, 501])
def test_slskd_driver_marks_user_status_unsupported_on_404_405_501(status_code):
    driver = SlskdDriver("http://slskd.local:5030", api_key="secret")
    assert driver.user_status_unsupported is False

    resp = MagicMock()
    resp.status_code = status_code
    client_cm = MagicMock()
    client_cm.__enter__.return_value.get.return_value = resp

    with (
        patch("trackseerr.clients.acquisition.slskd.is_safe_service_url", return_value=True),
        patch("trackseerr.clients.acquisition.slskd.httpx.Client", return_value=client_cm),
    ):
        assert driver.get_user_status("alice") is None

    assert driver.user_status_unsupported is True


@pytest.mark.parametrize("outcome", [500, 503, httpx.ReadTimeout("timed out")])
def test_slskd_driver_leaves_user_status_unsupported_false_on_transient_errors(outcome):
    driver = SlskdDriver("http://slskd.local:5030", api_key="secret")
    client_cm = MagicMock()
    if isinstance(outcome, Exception):
        client_cm.__enter__.return_value.get.side_effect = outcome
    else:
        resp = MagicMock()
        resp.status_code = outcome
        client_cm.__enter__.return_value.get.return_value = resp

    with (
        patch("trackseerr.clients.acquisition.slskd.is_safe_service_url", return_value=True),
        patch("trackseerr.clients.acquisition.slskd.httpx.Client", return_value=client_cm),
    ):
        assert driver.get_user_status("alice") is None

    assert driver.user_status_unsupported is False


def test_transient_presence_error_does_not_disable_remaining_checks(test_db):
    _seed_slskd_client(test_db)
    future = (datetime.now(timezone.utc) + timedelta(hours=6)).strftime("%Y-%m-%d %H:%M:%S")
    for uname in ("alice", "bob"):
        rel_id = f"{uname}::Music%2FSong.flac"
        _pin(test_db, release_id=rel_id, track_id=None, album_id=None, username=uname)
        with test_db._lock:
            test_db.conn.execute(
                "UPDATE slskd_pinned_sources SET retry_after = ? WHERE release_id = ?",
                (future, rel_id),
            )
            test_db.conn.commit()

    driver = SlskdDriver("http://slskd.local:5030", api_key="secret")
    resp_503 = MagicMock(status_code=503)
    resp_200 = MagicMock(status_code=200)
    resp_200.json.return_value = {"presence": "online"}
    client_cm = MagicMock()
    client_cm.__enter__.return_value.get.side_effect = [resp_503, resp_200]

    with (
        patch("trackseerr.clients.acquisition.slskd.is_safe_service_url", return_value=True),
        patch("trackseerr.clients.acquisition.slskd.httpx.Client", return_value=client_cm),
        patch.object(slskd_pinned, "get_acquisition_driver", return_value=driver),
    ):
        woken = slskd_pinned.check_pinned_users_online(test_db)

    assert woken == 1
    assert driver.user_status_unsupported is False
    assert client_cm.__enter__.return_value.get.call_count == 2
    due = test_db.list_due_slskd_pins()
    assert [p["username"] for p in due] == ["bob"]


def test_explicit_unsupported_presence_stops_remaining_checks(test_db):
    _seed_slskd_client(test_db)
    future = (datetime.now(timezone.utc) + timedelta(hours=6)).strftime("%Y-%m-%d %H:%M:%S")
    for uname in ("alice", "bob"):
        rel_id = f"{uname}::Music%2FSong.flac"
        _pin(test_db, release_id=rel_id, track_id=None, album_id=None, username=uname)
        with test_db._lock:
            test_db.conn.execute(
                "UPDATE slskd_pinned_sources SET retry_after = ? WHERE release_id = ?",
                (future, rel_id),
            )
            test_db.conn.commit()

    driver = SlskdDriver("http://slskd.local:5030", api_key="secret")
    resp_404 = MagicMock(status_code=404)
    client_cm = MagicMock()
    client_cm.__enter__.return_value.get.return_value = resp_404

    with (
        patch("trackseerr.clients.acquisition.slskd.is_safe_service_url", return_value=True),
        patch("trackseerr.clients.acquisition.slskd.httpx.Client", return_value=client_cm),
        patch.object(slskd_pinned, "get_acquisition_driver", return_value=driver),
    ):
        woken = slskd_pinned.check_pinned_users_online(test_db)

    assert woken == 0
    assert driver.user_status_unsupported is True
    assert client_cm.__enter__.return_value.get.call_count == 1


def test_check_pinned_users_online_rotates_past_first_20_offline_users(test_db):
    _seed_slskd_client(test_db)
    future = (datetime.now(timezone.utc) + timedelta(hours=6)).strftime("%Y-%m-%d %H:%M:%S")
    base = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)

    for idx in range(25):
        uname = f"user{idx:02d}"
        rel_id = f"{uname}::Music%2FSong.flac"
        _pin(test_db, release_id=rel_id, track_id=None, album_id=None, username=uname)
        last_tried = (base + timedelta(minutes=idx)).strftime("%Y-%m-%d %H:%M:%S")
        with test_db._lock:
            test_db.conn.execute(
                "UPDATE slskd_pinned_sources SET retry_after = ?, last_tried_at = ? WHERE release_id = ?",
                (future, last_tried, rel_id),
            )
            test_db.conn.commit()

    checked_cycle_1: list[str] = []
    checked_cycle_2: list[str] = []
    drv = MagicMock()
    drv.user_status_unsupported = False

    def _status_cycle_1(username: str) -> bool:
        checked_cycle_1.append(username)
        return username == "user22"

    def _status_cycle_2(username: str) -> bool:
        checked_cycle_2.append(username)
        return username == "user22"

    with patch.object(slskd_pinned, "get_acquisition_driver", return_value=drv):
        drv.get_user_status.side_effect = _status_cycle_1
        woken_1 = slskd_pinned.check_pinned_users_online(test_db)

        # Simulate 15 minutes passing for the second presence cycle.
        slskd_pinned._last_presence_check_at = None
        drv.get_user_status.side_effect = _status_cycle_2
        woken_2 = slskd_pinned.check_pinned_users_online(test_db)

    assert checked_cycle_1 == [f"user{idx:02d}" for idx in range(20)]
    assert woken_1 == 0
    assert checked_cycle_2[:5] == [f"user{idx:02d}" for idx in range(20, 25)]
    assert woken_2 == 1
    due = test_db.list_due_slskd_pins()
    assert [p["username"] for p in due] == ["user22"]
