"""Regression tests for reaudit-fix-challenge: housekeeping, upgrade requests, vanished rows."""

import sqlite3
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from tests.test_slskd_challenge_quiet import NOW, REAL, FakeDriver, _seed_client
from trackseerr import acquisition_worker, slskd_challenges as sc
from trackseerr.acquisition_worker import AcquisitionWorker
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


def test_zero_client_install_still_expires_and_reviews_challenges(test_db):
    _seed_client(test_db)
    test_db.update_download_client("cl-1", {"enabled": False})
    test_db.create_download_client(
        DownloadClientConfig(id="qb-1", name="qbit", driver_type=DownloadDriverType.QBITTORRENT, host_url="http://qb:8080")
    )
    past_now = datetime.now(timezone.utc)
    expired = test_db.record_slskd_challenge(
        "cl-1",
        "Sharer1",
        "m-exp",
        REAL,
        (past_now - timedelta(hours=2)).isoformat(),
        expires_at=(past_now - timedelta(minutes=5)).isoformat(),
        surfaced=False,
    )
    hidden = test_db.record_slskd_challenge(
        "cl-1",
        "Sharer2",
        "m-hid",
        REAL,
        (past_now - timedelta(minutes=sc.QUIET_GRACE_MINUTES + 5)).isoformat(),
        surfaced=False,
    )
    assert expired is not None and hidden is not None

    worker = AcquisitionWorker()
    with patch("trackseerr.slskd_challenges._notify_admins"):
        worker._scan_slskd_challenges(test_db)

    assert test_db.get_slskd_challenge(expired["id"])["status"] == "expired"
    # Hidden challenge with no download_id is orphaned -> dismissed during review_hidden_challenges.
    assert test_db.get_slskd_challenge(hidden["id"])["status"] == "dismissed"


def test_two_clients_run_housekeeping_once_and_recover_from_housekeeping_error(test_db, monkeypatch):
    _seed_client(test_db)
    test_db.create_download_client(
        DownloadClientConfig(id="cl-2", name="slskd-2", driver_type=DownloadDriverType.SLSKD, host_url="http://slskd:5031")
    )
    worker = AcquisitionWorker()
    times = iter([100.0, 170.0])
    monkeypatch.setattr(
        acquisition_worker,
        "time",
        SimpleNamespace(monotonic=lambda: next(times), time=time.time, time_ns=time.time_ns, sleep=time.sleep),
    )

    with patch("trackseerr.acquisition_worker.get_acquisition_driver", return_value=FakeDriver()), patch.object(
        test_db, "expire_slskd_challenges", side_effect=[sqlite3.OperationalError("busy"), 0]
    ) as mock_expire, patch.object(
        sc, "review_hidden_challenges", wraps=sc.review_hidden_challenges
    ) as mock_review, patch.object(
        sc, "scan_client", wraps=sc.scan_client
    ) as mock_scan:
        # First scan: housekeeping fails with sqlite3.Error, but both clients are still scanned.
        worker._scan_slskd_challenges(test_db)
        assert mock_expire.call_count == 1
        assert mock_review.call_count == 0
        assert mock_scan.call_count == 2

        # Second scan after interval: housekeeping retries and runs once across the two clients.
        worker._scan_slskd_challenges(test_db)
        assert mock_expire.call_count == 2
        assert mock_review.call_count == 1
        assert mock_scan.call_count == 4


def test_upgrade_request_challenge_not_dismissed_when_cutoff_unmet(test_db):
    _seed_client(test_db)
    user = test_db.create_local_user("req-user")[0]
    test_db.create_request(
        MusicRequest(
            id="req-upgrade",
            user_id=user["id"],
            item_type="track",
            title="Song Upgrade",
            artist="Artist",
            status=RequestStatus.AVAILABLE,
            cutoff_met=False,
        )
    )
    test_db.create_request(
        MusicRequest(
            id="req-met",
            user_id=user["id"],
            item_type="track",
            title="Song Met",
            artist="Artist",
            status=RequestStatus.AVAILABLE,
            cutoff_met=True,
        )
    )
    test_db.create_active_download(
        ActiveDownload(
            id="dl-upgrade",
            request_id="req-upgrade",
            title="Artist - Song Upgrade",
            artist="Artist",
            client_id="cl-1",
            download_hash="sharer1::Music/upgrade.flac",
            status=DownloadStatus.FAILED,
        )
    )
    test_db.create_active_download(
        ActiveDownload(
            id="dl-met",
            request_id="req-met",
            title="Artist - Song Met",
            artist="Artist",
            client_id="cl-1",
            download_hash="sharer2::Music/met.flac",
            status=DownloadStatus.FAILED,
        )
    )
    chal_upgrade = test_db.record_slskd_challenge(
        "cl-1", "Sharer1", "m-up", REAL, NOW.isoformat(), download_id="dl-upgrade", surfaced=False
    )
    chal_met = test_db.record_slskd_challenge(
        "cl-1", "Sharer2", "m-met", REAL, NOW.isoformat(), download_id="dl-met", surfaced=False
    )
    assert chal_upgrade is not None and chal_met is not None

    with patch("trackseerr.slskd_challenges._notify_admins"):
        sc.review_hidden_challenges(test_db, NOW + timedelta(minutes=sc.QUIET_GRACE_MINUTES + 1))

    upgrade_row = test_db.get_slskd_challenge(chal_upgrade["id"])
    assert upgrade_row["status"] == "open"
    assert upgrade_row["surfaced"] == 1
    assert test_db.get_slskd_challenge(chal_met["id"])["status"] == "dismissed"


def test_vanished_challenge_row_does_not_abort_review_or_scan(test_db):
    _seed_client(test_db)
    test_db.create_download_client(
        DownloadClientConfig(id="cl-2", name="slskd-2", driver_type=DownloadDriverType.SLSKD, host_url="http://slskd:5031")
    )
    assert sc._dismiss_for_state(test_db, {"id": "vanished-id", "username": "Sharer"}, "satisfied") is False

    chal_valid = test_db.record_slskd_challenge(
        "cl-1", "Sharer2", "m-valid", REAL, NOW.isoformat(), download_id=None, surfaced=False
    )
    assert chal_valid is not None
    vanished = {"id": "vanished-id", "username": "Ghost", "download_id": None, "received_at": NOW.isoformat()}
    with patch.object(test_db, "list_hidden_open_challenges", return_value=[vanished, chal_valid]):
        sc.review_hidden_challenges(test_db, NOW + timedelta(minutes=1))

    assert test_db.get_slskd_challenge(chal_valid["id"])["status"] == "dismissed"

    worker = AcquisitionWorker()
    with patch("trackseerr.acquisition_worker.get_acquisition_driver", return_value=FakeDriver()), patch.object(
        sc, "scan_client", side_effect=[LookupError("vanished"), 0]
    ) as mock_scan:
        worker._scan_slskd_challenges(test_db)

    assert mock_scan.call_count == 2
