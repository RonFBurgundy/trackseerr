"""Tests for Soulseek timeout ladders, user-level strikes, reliability ranking, sole-source pinning, and user status."""

from __future__ import annotations

from datetime import datetime, timezone
import logging
from unittest.mock import MagicMock, patch

import httpx
import pytest

from trackseerr.acquisition_coordinator import AcquisitionCoordinator, _sole_slskd_source
from trackseerr.acquisition_worker import AcquisitionWorker, _slskd_strike_policy
from trackseerr.clients.acquisition.base import PeerUnavailableError
from trackseerr.clients.acquisition.slskd import SlskdDriver
from trackseerr.item_history import GrabTrigger
from trackseerr.media_servers import refresh_scheduler
from trackseerr.models import (
    AcquisitionSearchResult,
    ActiveDownload,
    DownloadClientConfig,
    DownloadDriverType,
    DownloadStatus,
    MusicRequest,
    QualityProfile,
    QualityProfileItem,
    RequestStatus,
)
from trackseerr.storage import Database
from trackseerr.storage_common import SLSKD_LADDER_MINUTES


@pytest.fixture(autouse=True)
def _reset_refresh_scheduler():
    refresh_scheduler.reset_for_tests()
    yield
    refresh_scheduler.reset_for_tests()


@pytest.fixture
def test_db():
    db = Database(":memory:")
    yield db
    db.close()


def _client_row(
    db: Database,
    cid: str = "cl-slskd",
    driver_type: DownloadDriverType | str = DownloadDriverType.SLSKD,
    priority: int = 1,
    extra_settings_json: str | None = None,
) -> dict:
    return db.create_download_client(
        DownloadClientConfig(
            id=cid,
            name=cid,
            driver_type=driver_type,
            host_url="http://slskd:5030",
            priority=priority,
            enabled=True,
            extra_settings_json=extra_settings_json,
        )
    )


def _dl(
    db: Database,
    *,
    download_id: str = "dl-s1",
    client_id: str = "cl-slskd",
    download_hash: str = "user1::Music%2Fsong.flac",
    created_min_ago: int = 16,
    status: str = "queued",
    progress: float = 0.0,
    track_id: str | None = "trk-1",
    request_id: str | None = None,
) -> dict:
    with db._lock:
        db.conn.execute("PRAGMA foreign_keys = OFF")
    row = db.create_active_download(
        ActiveDownload(
            id=download_id,
            title="Artist - Song [FLAC]",
            artist="Artist",
            client_id=client_id,
            download_hash=download_hash,
            status=status,
            track_id=track_id,
            request_id=request_id,
        )
    )
    with db._lock:
        db.conn.execute(
            "UPDATE active_downloads SET progress = ?, "
            "created_at = datetime('now', ?), progress_updated_at = datetime('now', ?) WHERE id = ?",
            (progress, f"-{created_min_ago} minutes", f"-{created_min_ago} minutes", download_id),
        )
        db.conn.commit()
    return row


def _poll(db: Database, tmp_path, status_dict: dict, download_id: str = "dl-s1"):
    driver = MagicMock()
    driver.get_status.return_value = {"size_bytes": 1000, "error_message": None, **status_dict}
    driver.cancel.return_value = True
    driver.cleanup_completed.return_value = True
    with patch("trackseerr.acquisition_worker.get_acquisition_driver", return_value=driver):
        AcquisitionWorker().poll_once(db=db, staging_dir=str(tmp_path))
    return driver, db.get_active_download(download_id)


def _slskd_candidate(
    user: str,
    filename: str = "Music/song.flac",
    *,
    title: str = "Artist - Song [FLAC]",
    has_free_slot: bool = True,
    queue_length: int = 0,
    upload_speed: int = 1000,
) -> AcquisitionSearchResult:
    encoded = filename.replace("/", "%2F")
    return AcquisitionSearchResult(
        download_id=f"{user}::{encoded}",
        title=title,
        artist="Artist",
        item_type="track",
        source="slskd",
        protocol="slskd",
        size_bytes=25 * 1024 * 1024,
        extra={
            "username": user,
            "filename": filename,
            "peer": {
                "has_free_slot": has_free_slot,
                "queue_length": queue_length,
                "upload_speed": upload_speed,
            },
        },
    )


def _parse_utc(ts: str) -> datetime:
    return datetime.strptime(ts[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)


def test_repeated_failures_never_blocklist(test_db, tmp_path):
    _client_row(test_db)
    guid = "user1::Music%2Fsong.flac"
    expected_ladder = (60, 360, 1440, 10080, 10080)

    with patch("trackseerr.backlog_worker.backlog_worker.queue_wanted_search", return_value={"queued": 1}), \
            patch.object(Database, "list_wanted_search_targets", return_value=[{"track_id": "trk-1"}]), \
            patch("trackseerr.acquisition_worker.notification_dispatcher.dispatch") as notify:
        for idx, expected_min in enumerate(expected_ladder, start=1):
            dl_id = f"dl-s{idx}"
            _dl(test_db, download_id=dl_id, download_hash=guid, created_min_ago=20)
            before = datetime.now(timezone.utc)
            driver, row = _poll(
                test_db,
                tmp_path,
                {"status": "queued", "progress": 0.0, "remote_state": "Queued, Remotely"},
                download_id=dl_id,
            )
            after = datetime.now(timezone.utc)

            assert row["status"] == DownloadStatus.FAILED.value
            driver.cancel.assert_called_once_with(guid)
            cooldown = test_db.slskd_cooldown(guid)
            assert cooldown is not None
            assert cooldown["strikes"] == idx
            retry_dt = _parse_utc(cooldown["retry_after"])
            delta_min = (retry_dt - before).total_seconds() / 60.0
            delta_after_min = (retry_dt - after).total_seconds() / 60.0
            assert expected_min - 1.0 <= delta_min <= expected_min + 1.0
            assert expected_min - 1.0 <= delta_after_min <= expected_min + 1.0
            assert f"; trying another source (skipped until {cooldown['retry_after']})" in row["error_message"]

    assert test_db.list_blocklist() == []
    notify.assert_not_called()


def test_offline_and_wait_timed_out_strike_the_user(test_db, tmp_path):
    driver = SlskdDriver(host_url="http://slskd:5030", api_key="secret")
    single = _slskd_candidate("bob", "Music/song.flac")

    timeout_resp = MagicMock(status_code=500, text="The wait timed out after 5000 milliseconds")
    timeout_client = MagicMock()
    timeout_client.__enter__.return_value = timeout_client
    timeout_client.post.return_value = timeout_resp

    with patch("trackseerr.clients.acquisition.slskd.httpx.Client", return_value=timeout_client):
        with pytest.raises(PeerUnavailableError) as exc_info:
            driver.download(single)
    assert exc_info.value.username == "bob"
    assert str(exc_info.value) == "Soulseek user bob did not answer"

    # Dispatch through coordinator: user key cooled, client NOT backed off
    _client_row(test_db, cid="slskd-1", driver_type="slskd", priority=1)
    _client_row(test_db, cid="slskd-2", driver_type="slskd", priority=2)
    mock_driver = MagicMock()
    mock_driver.download.side_effect = exc_info.value
    second_driver = MagicMock()

    coordinator = AcquisitionCoordinator()
    with patch(
        "trackseerr.acquisition_coordinator.get_acquisition_driver",
        side_effect=lambda cfg: mock_driver if cfg["id"] == "slskd-1" else second_driver,
    ):
        res = coordinator.grab_candidate(
            test_db,
            single,
            parsed_quality="FLAC 16bit",
            score=100,
            artist="Artist",
            album=None,
            item_type="track",
            request_id=None,
            track_id="trk-1",
            album_id=None,
            trigger=GrabTrigger("request"),
        )
    assert res["success"] is False
    assert res["peer_unavailable"] is True
    assert coordinator._client_available("slskd-1") is True
    second_driver.download.assert_not_called()
    # User-level key cools OTHER files from bob too
    bob_cd = test_db.slskd_cooldown("bob::Music%2Fother.flac")
    assert bob_cd is not None
    assert bob_cd["reason"] == "Soulseek user bob did not answer"

    # Worker _handle_failed_status classifies offline and wait timed out as user-level strikes
    _dl(test_db, download_id="dl-off", client_id="slskd-1", download_hash="carol::Music%2Fa.flac")
    _dl(test_db, download_id="dl-wait", client_id="slskd-1", download_hash="dave::Music%2Fa.flac")
    with patch("trackseerr.acquisition_worker.notification_dispatcher.dispatch") as notify:
        _poll(
            test_db,
            tmp_path,
            {"status": "failed", "progress": 0.0, "error_message": "User carol appears to be offline"},
            download_id="dl-off",
        )
        _poll(
            test_db,
            tmp_path,
            {"status": "failed", "progress": 0.0, "error_message": "The wait timed out after 5000 milliseconds"},
            download_id="dl-wait",
        )
    notify.assert_not_called()
    assert test_db.list_blocklist() == []
    assert test_db.slskd_cooldown("carol::Music%2Fother.flac") is not None
    assert test_db.slskd_cooldown("dave::Music%2Fother.flac") is not None


def test_unreliable_user_ranked_last_but_kept(test_db):
    # bad_user: 10 attempts, 0 successes (< 10%)
    for _ in range(10):
        test_db.record_slskd_attempt("bad_user")
    # good_user: 10 attempts, 5 successes (50%)
    for _ in range(10):
        test_db.record_slskd_attempt("good_user")
    for _ in range(5):
        test_db.record_slskd_success("good_user")
    # borderline_count: 9 attempts, 0 successes (below 10-attempt threshold -> still reliable)
    for _ in range(9):
        test_db.record_slskd_attempt("few_attempts")
    # exact_10pct: 10 attempts, 1 success (10.0% is not < 0.10 -> still reliable)
    for _ in range(10):
        test_db.record_slskd_attempt("ten_pct")
    test_db.record_slskd_success("ten_pct")

    bad_cand = _slskd_candidate("bad_user", has_free_slot=True, queue_length=0, upload_speed=5000)
    good_cand = _slskd_candidate("good_user", has_free_slot=False, queue_length=25, upload_speed=50)
    few_cand = _slskd_candidate("few_attempts", has_free_slot=False, queue_length=20, upload_speed=100)
    ten_cand = _slskd_candidate("ten_pct", has_free_slot=False, queue_length=15, upload_speed=200)

    profile = QualityProfile(
        id="p1",
        name="Lossless",
        cutoff="FLAC 16bit",
        items=[QualityProfileItem(quality="FLAC 16bit", allowed=True)],
    )
    ranked = AcquisitionCoordinator().evaluate_and_rank(
        [bad_cand, good_cand, few_cand, ten_cand],
        profile,
        db=test_db,
        item_type="track",
    )

    assert len(ranked) == 4
    ordered_users = [(c.extra or {}).get("username") for c, _ in ranked]
    assert ordered_users[-1] == "bad_user"
    assert ordered_users[:3] == ["ten_pct", "few_attempts", "good_user"]
    assert bad_cand.extra.get("peer_unreliable") is True
    assert not good_cand.extra.get("peer_unreliable")
    assert not few_cand.extra.get("peer_unreliable")
    assert not ten_cand.extra.get("peer_unreliable")

    # Sole unreliable source is kept and skips unreliable-rank flagging
    solo_bad = _slskd_candidate("bad_user", has_free_slot=True, queue_length=0, upload_speed=5000)
    solo_ranked = AcquisitionCoordinator().evaluate_and_rank([solo_bad], profile, db=test_db, item_type="track")
    assert len(solo_ranked) == 1
    assert not solo_bad.extra.get("peer_unreliable")


def test_sole_source_pins_and_gets_longer_queue_patience(test_db, tmp_path):
    _client_row(test_db, cid="slskd-1", driver_type="slskd")
    test_db.upsert_user("u1", "alice", "alice@example.com")
    test_db.upsert_library_artist({"id": "art-1", "name": "Artist"})
    test_db.upsert_library_album({"id": "alb-1", "artist_id": "art-1", "title": "Album"})
    test_db.upsert_library_track({"id": "trk-rare", "album_id": "alb-1", "artist_id": "art-1", "title": "Rare Song"})
    test_db.create_request(
        MusicRequest(
            id="req-rare",
            user_id="u1",
            item_type="track",
            title="Rare Song",
            artist="Artist",
            status=RequestStatus.PROCESSING,
        )
    )
    rare_cand = _slskd_candidate("rareuser", "Music/rare.flac", title="Artist - Rare Song [FLAC]")
    grab_driver = MagicMock()
    grab_driver.download.return_value = rare_cand.download_id

    coordinator = AcquisitionCoordinator()
    with patch.object(coordinator, "search_with_fallback", return_value=[rare_cand]), \
            patch("trackseerr.acquisition_coordinator.get_acquisition_driver", return_value=grab_driver), \
            patch("trackseerr.acquisition_coordinator.notification_dispatcher.dispatch"):
        res = coordinator.search_and_grab(
            artist="Artist",
            title="Rare Song",
            item_type="track",
            request_id="req-rare",
            track_id="trk-rare",
            db=test_db,
            trigger=GrabTrigger("request"),
        )

    assert res["success"] is True
    dl_id = res["download_id"]
    pin = test_db.get_slskd_pin(rare_cand.download_id)
    assert pin is not None
    assert pin["username"] == "rareuser"
    assert pin["filename"] == "Music/rare.flac"
    assert pin["track_id"] == "trk-rare"
    assert pin["request_id"] == "req-rare"
    assert pin["artist"] == "Artist"
    assert test_db.slskd_user_reliability("rareuser") == {"attempts": 1, "successes": 0}

    # Queued 20 minutes: NOT failed because pinned source gets 360 min queue patience
    with test_db._lock:
        test_db.conn.execute(
            "UPDATE active_downloads SET created_at = datetime('now', '-20 minutes'), "
            "progress_updated_at = datetime('now', '-20 minutes') WHERE id = ?",
            (dl_id,),
        )
        test_db.conn.commit()
    driver_20m, row_20m = _poll(
        test_db,
        tmp_path,
        {"status": "queued", "progress": 0.0, "remote_state": "Queued, Remotely"},
        download_id=dl_id,
    )
    assert row_20m["status"] == DownloadStatus.QUEUED.value
    driver_20m.cancel.assert_not_called()
    assert test_db.slskd_cooldown(rare_cand.download_id) is None

    # Queued 7 hours (420 minutes > 360): failed with file strike, no blocklist
    with test_db._lock:
        test_db.conn.execute(
            "UPDATE active_downloads SET created_at = datetime('now', '-420 minutes'), "
            "progress_updated_at = datetime('now', '-420 minutes') WHERE id = ?",
            (dl_id,),
        )
        test_db.conn.commit()
    with patch("trackseerr.acquisition_worker.notification_dispatcher.dispatch") as notify, \
            patch("trackseerr.backlog_worker.backlog_worker.queue_wanted_search", return_value={"queued": 1}):
        driver_7h, row_7h = _poll(
            test_db,
            tmp_path,
            {"status": "queued", "progress": 0.0, "remote_state": "Queued, Remotely"},
            download_id=dl_id,
        )
    assert row_7h["status"] == DownloadStatus.FAILED.value
    assert "after 360 min" in row_7h["error_message"]
    driver_7h.cancel.assert_called_once_with(rare_cand.download_id)
    notify.assert_not_called()
    assert test_db.list_blocklist() == []
    cooldown = test_db.slskd_cooldown(rare_cand.download_id)
    assert cooldown is not None and cooldown["strikes"] == 1
    # File-level strike, not user-level
    assert test_db.slskd_cooldown("rareuser::Music%2Fother.flac") is None


def test_two_sources_do_not_pin(test_db):
    _client_row(test_db, cid="slskd-1", driver_type="slskd")
    u1 = _slskd_candidate("peer1", "Music/song.flac", upload_speed=2000)
    u2 = _slskd_candidate("peer2", "Music/song.flac", upload_speed=500)

    grab_driver = MagicMock()
    grab_driver.download.side_effect = lambda cand: cand.download_id

    coordinator = AcquisitionCoordinator()
    with patch.object(coordinator, "search_with_fallback", return_value=[u1, u2]), \
            patch("trackseerr.acquisition_coordinator.get_acquisition_driver", return_value=grab_driver), \
            patch("trackseerr.acquisition_coordinator.notification_dispatcher.dispatch"):
        res = coordinator.search_and_grab(
            artist="Artist",
            title="Song",
            item_type="track",
            db=test_db,
            trigger=GrabTrigger("request"),
        )

    assert res["success"] is True
    assert test_db.get_slskd_pin(u1.download_id) is None
    assert test_db.get_slskd_pin(u2.download_id) is None
    assert test_db.slskd_user_reliability("peer1") == {"attempts": 1, "successes": 0}

    # One Soulseek user + one torrent candidate is also NOT a sole Soulseek source
    torrent_cand = AcquisitionSearchResult(
        download_id="tor-1",
        title="Artist - Song [FLAC]",
        artist="Artist",
        item_type="track",
        source="torznab",
        protocol="torrent",
        seeders=5,
        size_bytes=25 * 1024 * 1024,
    )
    profile = QualityProfile(
        id="p1",
        name="Lossless",
        cutoff="FLAC 16bit",
        items=[QualityProfileItem(quality="FLAC 16bit", allowed=True)],
    )
    mixed_ranked = coordinator.evaluate_and_rank([u1, torrent_cand], profile, db=test_db, item_type="track")
    assert len(mixed_ranked) == 2
    assert _sole_slskd_source(mixed_ranked) is None


def test_get_user_status_parsing(caplog):
    def _mock_get(status_code: int, json_val=None, json_exc: Exception | None = None, get_exc: Exception | None = None):
        client = MagicMock()
        client.__enter__.return_value = client
        if get_exc is not None:
            client.get.side_effect = get_exc
            return client
        resp = MagicMock(status_code=status_code)
        if json_exc is not None:
            resp.json.side_effect = json_exc
        else:
            resp.json.return_value = json_val
        client.get.return_value = resp
        return client

    driver = SlskdDriver(host_url="http://slskd:5030", api_key="secret")

    for presence, expected in [
        ("Online", True),
        ("online", True),
        ("AWAY", True),
        ("away", True),
        ("Offline", False),
        ("offline", False),
    ]:
        client = _mock_get(200, {"presence": presence})
        with patch("trackseerr.clients.acquisition.slskd.httpx.Client", return_value=client):
            assert driver.get_user_status("alice") is expected
        client.get.assert_called_once()
        assert client.get.call_args.args[0] == "http://slskd:5030/api/v0/users/alice/status"

    # 404, 500, missing field, garbage presence, non-dict JSON, invalid JSON, httpx error -> None; DEBUG logged once
    unknown_cases = [
        _mock_get(404, {"error": "not found"}),
        _mock_get(500, {"error": "boom"}),
        _mock_get(200, {}),
        _mock_get(200, {"presence": "garbage"}),
        _mock_get(200, ["not", "a", "dict"]),
        _mock_get(200, json_exc=ValueError("invalid json")),
        _mock_get(200, get_exc=httpx.ConnectError("refused")),
    ]
    with caplog.at_level(logging.DEBUG, logger="trackseerr.clients.acquisition.slskd"):
        for client in unknown_cases:
            with patch("trackseerr.clients.acquisition.slskd.httpx.Client", return_value=client):
                assert driver.get_user_status("bob") is None

    debug_msgs = [r.message for r in caplog.records if "slskd user status check unavailable" in r.message]
    assert len(debug_msgs) == 1


def test_strike_policy_env_client_and_invalid_warnings(monkeypatch, caplog):
    monkeypatch.delenv("SLSKD_LADDER_MINUTES", raising=False)
    monkeypatch.delenv("SLSKD_STRIKE_WINDOW_DAYS", raising=False)
    monkeypatch.delenv("SLSKD_RARE_QUEUE_MINUTES", raising=False)

    default_pol = _slskd_strike_policy(None)
    assert default_pol == {
        "cooldowns_minutes": SLSKD_LADDER_MINUTES,
        "window_days": 30,
        "pinned_queue_minutes": 360,
    }

    monkeypatch.setenv("SLSKD_LADDER_MINUTES", "10, 30, 120")
    monkeypatch.setenv("SLSKD_STRIKE_WINDOW_DAYS", "45")
    monkeypatch.setenv("SLSKD_RARE_QUEUE_MINUTES", "240")
    env_pol = _slskd_strike_policy(None)
    assert env_pol == {
        "cooldowns_minutes": (10, 30, 120),
        "window_days": 45,
        "pinned_queue_minutes": 240,
    }

    client_pol = _slskd_strike_policy(
        {"name": "slskd-1", "extra_settings_json": '{"ladder_minutes": [5, 15, 60], "rare_queue_minutes": 180}'}
    )
    assert client_pol["cooldowns_minutes"] == (5, 15, 60)
    assert client_pol["pinned_queue_minutes"] == 180

    monkeypatch.setenv("SLSKD_LADDER_MINUTES", "10,-5,abc")
    with caplog.at_level(logging.WARNING, logger="trackseerr.acquisition_worker"):
        bad_pol = _slskd_strike_policy(
            {"name": "slskd-1", "extra_settings_json": '{"ladder_minutes": [0, -1]}'}
        )
    assert bad_pol["cooldowns_minutes"] == SLSKD_LADDER_MINUTES
    assert any("Invalid SLSKD_LADDER_MINUTES" in r.message for r in caplog.records)
    assert any("Ignoring invalid ladder_minutes" in r.message for r in caplog.records)
