"""Regression tests for Soulseek chat-challenge edge cases (ladder-fix-challenge)."""

import logging
from datetime import timedelta
from unittest.mock import patch

import pytest

from tests.test_slskd_challenge_quiet import (
    NOW,
    REAL,
    FakeDriver,
    Research,
    _msg,
    _seed_client,
    _seed_library_track,
)
from trackseerr import slskd_challenges as sc
from trackseerr.models import (
    ActiveDownload,
    DownloadClientConfig,
    DownloadDriverType,
    DownloadStatus,
    MusicRequest,
    RequestStatus,
)
from trackseerr.storage import Database


@pytest.fixture
def test_db():
    db = Database(":memory:")
    yield db
    db.close()


def test_album_check_ignores_single_track_import(test_db):
    cfg = _seed_client(test_db)
    _seed_library_track(test_db, track_id="trk-1", album_id="alb-1", has_file=0)
    test_db.create_active_download(
        ActiveDownload(
            id="dl-album",
            title="Artist - Album X",
            artist="Artist",
            item_type="album",
            client_id="cl-1",
            download_hash="sharer::Music/AlbumX/01.flac",
            status=DownloadStatus.QUEUED.value,
            album_id="alb-1",
        )
    )
    assert sc.scan_client(test_db, cfg, FakeDriver({"Sharer": [_msg(ts=NOW.isoformat())]}), NOW, Research()) == 1

    # A single-track download for the same album imports: must NOT satisfy the album challenge.
    test_db.create_active_download(
        ActiveDownload(
            id="dl-track",
            title="Artist - Song 1",
            artist="Artist",
            item_type="track",
            client_id="cl-1",
            download_hash="other::Music/AlbumX/01.flac",
            status=DownloadStatus.IMPORTED.value,
            album_id="alb-1",
        )
    )
    with patch("trackseerr.notifications.notification_dispatcher.dispatch"):
        sc.review_hidden_challenges(test_db, NOW + timedelta(minutes=5))
    assert len(test_db.list_hidden_open_challenges()) == 1

    # A newer album download imports: now the album challenge is satisfied and dismissed.
    test_db.create_active_download(
        ActiveDownload(
            id="dl-album-2",
            title="Artist - Album X",
            artist="Artist",
            item_type="album",
            client_id="cl-1",
            download_hash="other2::Music/AlbumX/01.flac",
            status=DownloadStatus.IMPORTED.value,
            album_id="alb-1",
        )
    )
    sc.review_hidden_challenges(test_db, NOW + timedelta(minutes=6))
    assert test_db.list_hidden_open_challenges() == []
    assert len(test_db.list_slskd_challenges(status="dismissed", include_hidden=True)) == 1


def test_wrong_song_discard_is_not_treated_as_arrival(test_db):
    cfg = _seed_client(test_db)
    _seed_library_track(test_db, track_id="trk-1", has_file=0)
    test_db.create_active_download(
        ActiveDownload(
            id="dl-1",
            title="Artist - Song",
            artist="Artist",
            client_id="cl-1",
            download_hash="sharer::Music/X/a.flac",
            status=DownloadStatus.QUEUED.value,
            track_id="trk-1",
        )
    )
    assert sc.scan_client(test_db, cfg, FakeDriver({"Sharer": [_msg(ts=NOW.isoformat())]}), NOW, Research()) == 1

    test_db.create_active_download(
        ActiveDownload(
            id="dl-discarded",
            title="Artist - Song",
            artist="Artist",
            client_id="cl-1",
            download_hash="other::Music/X/a.flac",
            status=DownloadStatus.IMPORTED.value,
            track_id="trk-1",
            error_message="Discarded a file that is a different song (wrong title)",
        )
    )
    with patch("trackseerr.notifications.notification_dispatcher.dispatch") as mock_dispatch:
        sc.review_hidden_challenges(test_db, NOW + timedelta(minutes=sc.QUIET_GRACE_MINUTES))
        mock_dispatch.assert_called_once()
    assert len(test_db.list_slskd_challenges(status="open")) == 1


def test_orphan_challenges_are_dismissed_with_info_log(test_db, caplog):
    _seed_client(test_db)
    hidden = test_db.record_slskd_challenge(
        "cl-1", "Sharer1", "m-1", REAL, NOW.isoformat(), download_id="dl-missing-1", surfaced=False
    )
    surfaced = test_db.record_slskd_challenge(
        "cl-1", "Sharer2", "m-2", REAL, NOW.isoformat(), download_id="dl-missing-2", surfaced=True
    )
    assert hidden is not None and surfaced is not None

    with caplog.at_level(logging.INFO, logger=sc.logger.name), patch(
        "trackseerr.notifications.notification_dispatcher.dispatch"
    ) as mock_dispatch:
        sc.review_hidden_challenges(test_db, NOW + timedelta(minutes=sc.QUIET_GRACE_MINUTES + 5))
        mock_dispatch.assert_not_called()

    assert test_db.get_slskd_challenge(hidden["id"])["status"] == "dismissed"
    assert test_db.get_slskd_challenge(surfaced["id"])["status"] == "dismissed"
    assert "Dismissed Sharer1's chat check: the linked download no longer exists" in caplog.text
    assert "Dismissed Sharer2's chat check: the linked download no longer exists" in caplog.text


def test_request_only_item_satisfied_when_available_and_dismissed_when_rejected(test_db):
    _seed_client(test_db)
    user = test_db.create_local_user("req-user")[0]
    test_db.create_request(
        MusicRequest(
            id="req-avail",
            user_id=user["id"],
            item_type="track",
            title="Song A",
            artist="Artist",
            status=RequestStatus.AVAILABLE,
        )
    )
    test_db.create_request(
        MusicRequest(
            id="req-rej",
            user_id=user["id"],
            item_type="track",
            title="Song B",
            artist="Artist",
            status=RequestStatus.REJECTED,
        )
    )
    test_db.create_active_download(
        ActiveDownload(
            id="dl-avail",
            request_id="req-avail",
            title="Artist - Song A",
            artist="Artist",
            client_id="cl-1",
            download_hash="sharer1::Music/a.flac",
            status=DownloadStatus.FAILED.value,
        )
    )
    test_db.create_active_download(
        ActiveDownload(
            id="dl-rej",
            request_id="req-rej",
            title="Artist - Song B",
            artist="Artist",
            client_id="cl-1",
            download_hash="sharer2::Music/b.flac",
            status=DownloadStatus.FAILED.value,
        )
    )
    c_avail = test_db.record_slskd_challenge(
        "cl-1", "Sharer1", "m-1", REAL, NOW.isoformat(), download_id="dl-avail", surfaced=False
    )
    c_rej = test_db.record_slskd_challenge(
        "cl-1", "Sharer2", "m-2", REAL, NOW.isoformat(), download_id="dl-rej", surfaced=False
    )

    with patch("trackseerr.notifications.notification_dispatcher.dispatch") as mock_dispatch:
        sc.review_hidden_challenges(test_db, NOW + timedelta(minutes=sc.QUIET_GRACE_MINUTES + 5))
        mock_dispatch.assert_not_called()

    assert test_db.get_slskd_challenge(c_avail["id"])["status"] == "dismissed"
    assert test_db.get_slskd_challenge(c_rej["id"])["status"] == "dismissed"


def test_duplicate_unread_messages_from_same_sharer_do_not_reroute_or_renotify(test_db):
    cfg = _seed_client(test_db)
    pinned_hash = "sharer::Music/Rare/only.flac"
    other_hash = "sharer::Music/Common/other.flac"
    test_db.pin_slskd_source(
        release_id=pinned_hash, username="sharer", filename="Music/Rare/only.flac", title="Artist - Rare"
    )
    test_db.create_active_download(
        ActiveDownload(
            id="dl-pinned",
            title="Artist - Rare",
            artist="Artist",
            client_id="cl-1",
            download_hash=pinned_hash,
            status=DownloadStatus.QUEUED.value,
        )
    )
    test_db.create_active_download(
        ActiveDownload(
            id="dl-other",
            title="Artist - Common",
            artist="Artist",
            client_id="cl-1",
            download_hash=other_hash,
            status=DownloadStatus.QUEUED.value,
        )
    )
    driver = FakeDriver({"Sharer": [_msg(mid="m-1"), _msg(mid="m-2")]})
    research = Research()
    with patch("trackseerr.notifications.notification_dispatcher.dispatch") as mock_dispatch:
        sc.scan_client(test_db, cfg, driver, NOW, research)
        assert mock_dispatch.call_count == 1

    assert driver.cancelled == [other_hash]
    assert research.calls == [("dl-other", "Sharer asked for a chat reply")]


@pytest.mark.parametrize(
    "active_status",
    [DownloadStatus.QUEUED.value, DownloadStatus.DOWNLOADING.value, DownloadStatus.IMPORTING.value],
)
def test_reply_on_waiting_sole_source_does_not_queue_new_search(test_db, active_status):
    _seed_client(test_db)
    pinned_hash = "sharer::Music/Rare/only.flac"
    test_db.pin_slskd_source(
        release_id=pinned_hash, username="sharer", filename="Music/Rare/only.flac", title="Artist - Rare"
    )
    test_db.create_active_download(
        ActiveDownload(
            id="dl-pinned",
            title="Artist - Rare",
            artist="Artist",
            client_id="cl-1",
            download_hash=pinned_hash,
            status=active_status,
        )
    )
    chal = test_db.record_slskd_challenge(
        "cl-1", "Sharer", "m-1", REAL, NOW.isoformat(), download_id="dl-pinned", surfaced=True
    )
    driver, research = FakeDriver({"Sharer": [_msg()]}), Research()
    with patch.object(sc, "get_acquisition_driver", return_value=driver):
        out = sc.reply_to_challenge(test_db, chal["id"], "NOTHIN", NOW, research)

    assert out["status"] == "replied"
    assert driver.sent == [("Sharer", "NOTHIN")]
    assert research.calls == []


def test_surface_slskd_challenge_is_atomic_compare_and_set(test_db):
    _seed_client(test_db)
    chal = test_db.record_slskd_challenge("cl-1", "Sharer", "m-1", REAL, NOW.isoformat(), surfaced=False)
    assert chal is not None
    assert test_db.surface_slskd_challenge(chal["id"]) is True
    assert test_db.surface_slskd_challenge(chal["id"]) is False
    assert test_db.get_slskd_challenge(chal["id"])["surfaced"] == 1


def test_housekeeping_runs_once_per_scan_cycle(test_db, monkeypatch):
    import time
    from types import SimpleNamespace
    from trackseerr import acquisition_worker
    from trackseerr.acquisition_worker import AcquisitionWorker

    _seed_client(test_db)
    test_db.create_download_client(
        DownloadClientConfig(id="cl-2", name="slskd-2", driver_type=DownloadDriverType.SLSKD, host_url="http://slskd:5031")
    )
    worker = AcquisitionWorker()
    times = iter([100.0, 110.0, 170.0])
    monkeypatch.setattr(
        acquisition_worker,
        "time",
        SimpleNamespace(monotonic=lambda: next(times), time=time.time, time_ns=time.time_ns, sleep=time.sleep),
    )

    with patch("trackseerr.acquisition_worker.get_acquisition_driver", return_value=FakeDriver()), patch.object(
        test_db, "expire_slskd_challenges", wraps=test_db.expire_slskd_challenges
    ) as mock_expire, patch.object(
        sc, "review_hidden_challenges", wraps=sc.review_hidden_challenges
    ) as mock_review:
        worker._scan_slskd_challenges(test_db)
        worker._scan_slskd_challenges(test_db)
        assert mock_expire.call_count == 1
        assert mock_review.call_count == 1

        worker._scan_slskd_challenges(test_db)
        assert mock_expire.call_count == 2
        assert mock_review.call_count == 2
