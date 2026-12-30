"""Tests for system health store and check runner."""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import httpx
import pytest

from trackseerr.config import Config
from trackseerr.models import DownloadStatus, NotificationEvent
from trackseerr.storage import Database
from trackseerr.system_health import observe, run_health_checks
from trackseerr.indexer_status import indexer_status


@pytest.fixture(autouse=True)
def _reset_indexer_backoff_state():
    indexer_status.reset()
    yield
    indexer_status.reset()


@pytest.fixture
def test_db():
    """Provides an isolated in-memory Database instance."""
    db = Database(":memory:")
    yield db
    db.close()


@pytest.fixture
def test_config(tmp_path):
    """Provides a test Config pointing to tmp_path."""
    return Config(
        plex_url="",
        plex_token="",
        data_dir=str(tmp_path),
    )


def test_failure_below_threshold_is_warning_no_notify(test_db):
    now0 = datetime(2026, 10, 28, 12, 0, 0, tzinfo=timezone.utc)
    usage_ok = MagicMock(total=100 * (1024**3), used=10 * (1024**3), free=90 * (1024**3))
    with patch("shutil.disk_usage", return_value=usage_ok), patch(
        "trackseerr.system_health.notification_dispatcher.dispatch"
    ) as mock_dispatch:
        state = observe(
            test_db,
            key="indexer:1",
            kind="indexer",
            label="Indexer Torznab",
            ok=False,
            message="Connection timeout",
            threshold_minutes=15,
            now=now0,
        )
        assert state == "warning"
        mock_dispatch.assert_not_called()
        row = test_db.get_health_check("indexer:1")
        assert row is not None
        assert row["state"] == "warning"
        assert row["message"] == "Connection timeout"
        assert row["failing_since"] == now0.isoformat()


def test_failure_past_threshold_is_error_notifies_once(test_db):
    now0 = datetime(2026, 10, 28, 12, 0, 0, tzinfo=timezone.utc)
    now1 = now0 + timedelta(minutes=16)
    now2 = now0 + timedelta(minutes=25)

    usage_ok = MagicMock(total=100 * (1024**3), used=10 * (1024**3), free=90 * (1024**3))
    with patch("shutil.disk_usage", return_value=usage_ok), patch(
        "trackseerr.system_health.notification_dispatcher.dispatch"
    ) as mock_dispatch:
        # Run 1: first failure -> warning, no notify
        observe(
            test_db,
            key="indexer:1",
            kind="indexer",
            label="Indexer Torznab",
            ok=False,
            message="Connection timeout",
            threshold_minutes=15,
            now=now0,
        )
        mock_dispatch.assert_not_called()

        # Run 2: past threshold -> transitions to error -> dispatch once
        state1 = observe(
            test_db,
            key="indexer:1",
            kind="indexer",
            label="Indexer Torznab",
            ok=False,
            message="Connection timeout",
            threshold_minutes=15,
            now=now1,
        )
        assert state1 == "error"
        assert mock_dispatch.call_count == 1
        args, kwargs = mock_dispatch.call_args
        assert args[0] == NotificationEvent.HEALTH_ISSUE
        assert args[1]["label"] == "Indexer Torznab"
        assert args[1]["since"] == now0.isoformat()

        # Run 3: still failing, still in error, renotify_hours (24) not elapsed -> no second notify
        state2 = observe(
            test_db,
            key="indexer:1",
            kind="indexer",
            label="Indexer Torznab",
            ok=False,
            message="Connection timeout",
            threshold_minutes=15,
            now=now2,
        )
        assert state2 == "error"
        assert mock_dispatch.call_count == 1


def test_renotify_after_renotify_hours(test_db):
    now0 = datetime(2026, 10, 28, 12, 0, 0, tzinfo=timezone.utc)
    now1 = now0 + timedelta(minutes=16)
    now2 = now1 + timedelta(hours=24, minutes=1)

    usage_ok = MagicMock(total=100 * (1024**3), used=10 * (1024**3), free=90 * (1024**3))
    with patch("shutil.disk_usage", return_value=usage_ok), patch(
        "trackseerr.system_health.notification_dispatcher.dispatch"
    ) as mock_dispatch:
        observe(
            test_db,
            key="indexer:1",
            kind="indexer",
            label="Indexer Torznab",
            ok=False,
            message="Timeout",
            threshold_minutes=15,
            now=now0,
        )
        observe(
            test_db,
            key="indexer:1",
            kind="indexer",
            label="Indexer Torznab",
            ok=False,
            message="Timeout",
            threshold_minutes=15,
            now=now1,
        )
        assert mock_dispatch.call_count == 1

        # After renotify_hours (24h), another notification should fire
        observe(
            test_db,
            key="indexer:1",
            kind="indexer",
            label="Indexer Torznab",
            ok=False,
            message="Timeout",
            threshold_minutes=15,
            now=now2,
        )
        assert mock_dispatch.call_count == 2


def test_recovery_notifies_only_after_error(test_db):
    now0 = datetime(2026, 10, 28, 12, 0, 0, tzinfo=timezone.utc)
    now1 = now0 + timedelta(minutes=5)

    usage_ok = MagicMock(total=100 * (1024**3), used=10 * (1024**3), free=90 * (1024**3))
    with patch("shutil.disk_usage", return_value=usage_ok), patch(
        "trackseerr.system_health.notification_dispatcher.dispatch"
    ) as mock_dispatch:
        # Warning -> ok sends nothing
        observe(
            test_db,
            key="indexer:1",
            kind="indexer",
            label="Indexer Torznab",
            ok=False,
            message="Temporary hiccup",
            threshold_minutes=15,
            now=now0,
        )
        observe(
            test_db,
            key="indexer:1",
            kind="indexer",
            label="Indexer Torznab",
            ok=True,
            message="",
            threshold_minutes=15,
            now=now1,
        )
        mock_dispatch.assert_not_called()

        # Error -> ok sends health_recovered
        now2 = now1 + timedelta(minutes=10)
        now3 = now2 + timedelta(minutes=5)

        observe(
            test_db,
            key="indexer:1",
            kind="indexer",
            label="Indexer Torznab",
            ok=False,
            message="Hard fail",
            threshold_minutes=0,
            now=now2,
        )
        assert mock_dispatch.call_count == 1
        assert mock_dispatch.call_args[0][0] == NotificationEvent.HEALTH_ISSUE

        observe(
            test_db,
            key="indexer:1",
            kind="indexer",
            label="Indexer Torznab",
            ok=True,
            message="",
            threshold_minutes=0,
            now=now3,
        )
        assert mock_dispatch.call_count == 2
        assert mock_dispatch.call_args[0][0] == NotificationEvent.HEALTH_RECOVERED
        assert mock_dispatch.call_args[0][1]["label"] == "Indexer Torznab"


def test_zero_threshold_errors_immediately(test_db):
    now0 = datetime(2026, 10, 28, 12, 0, 0, tzinfo=timezone.utc)
    usage_ok = MagicMock(total=100 * (1024**3), used=10 * (1024**3), free=90 * (1024**3))
    with patch("shutil.disk_usage", return_value=usage_ok), patch(
        "trackseerr.system_health.notification_dispatcher.dispatch"
    ) as mock_dispatch:
        state = observe(
            test_db,
            key="disk:/data",
            kind="disk",
            label="Disk /data",
            ok=False,
            message="Low disk space",
            threshold_minutes=0,
            now=now0,
        )
        assert state == "error"
        assert mock_dispatch.call_count == 1
        assert mock_dispatch.call_args[0][0] == NotificationEvent.HEALTH_ISSUE


def test_indexer_probe_exception_counts_as_failure(test_db, test_config):
    test_db.create_indexer(
        {
            "id": "idx-broken",
            "name": "Broken Torznab",
            "host_url": "http://broken.example.com",
            "indexer_type": "torznab",
            "api_key": "dummy",
            "enabled": True,
        }
    )

    with patch("trackseerr.system_health.get_indexer_driver") as mock_get_driver:
        mock_driver = MagicMock()
        mock_driver.test_connection.side_effect = httpx.ConnectError("Connection refused")
        mock_get_driver.return_value = mock_driver

        res = run_health_checks(test_db, test_config)
        assert res["checked"] >= 1
        check = test_db.get_health_check("indexer:idx-broken")
        assert check is not None
        assert check["state"] in ("warning", "error")
        assert "ConnectError" in check["message"] or "Connection refused" in check["message"]


def test_paused_indexer_reported_failing_without_probe(test_db, test_config):
    test_db.create_indexer(
        {
            "id": "idx-paused",
            "name": "Paused Torznab",
            "host_url": "http://paused.example.com",
            "indexer_type": "torznab",
            "api_key": "dummy",
            "enabled": True,
        }
    )

    indexer_status.record_failure("idx-paused", RuntimeError("Server down"))
    indexer_status.record_failure("idx-paused", RuntimeError("Server down again"))
    assert indexer_status.paused_until("idx-paused") is not None

    with patch("trackseerr.system_health.get_indexer_driver") as mock_get_driver:
        mock_driver = MagicMock()
        mock_get_driver.return_value = mock_driver

        res = run_health_checks(test_db, test_config)
        assert res["checked"] >= 1
        mock_driver.test_connection.assert_not_called()

        check = test_db.get_health_check("indexer:idx-paused")
        assert check is not None
        assert check["state"] in ("warning", "error")
        assert check["message"].startswith("Paused until")


def test_deleted_indexer_row_removed(test_db, test_config):
    test_db.create_indexer(
        {
            "id": "idx-keep",
            "name": "Keep Indexer",
            "host_url": "http://keep.example.com",
            "indexer_type": "torznab",
            "api_key": "k1",
            "enabled": True,
        }
    )
    test_db.create_indexer(
        {
            "id": "idx-del",
            "name": "Delete Indexer",
            "host_url": "http://del.example.com",
            "indexer_type": "torznab",
            "api_key": "k2",
            "enabled": True,
        }
    )

    with patch("trackseerr.system_health.get_indexer_driver") as mock_get_driver:
        mock_driver = MagicMock()
        mock_driver.test_connection.return_value = (True, "OK")
        mock_get_driver.return_value = mock_driver

        run_health_checks(test_db, test_config)
        assert test_db.get_health_check("indexer:idx-keep") is not None
        assert test_db.get_health_check("indexer:idx-del") is not None

        test_db.delete_indexer("idx-del")

        run_health_checks(test_db, test_config)
        assert test_db.get_health_check("indexer:idx-keep") is not None
        assert test_db.get_health_check("indexer:idx-del") is None


def test_disk_low_space_errors(test_db, test_config):
    usage_mock = MagicMock(
        total=100 * (1024**3),
        used=95 * (1024**3),
        free=5 * (1024**3),
    )
    with patch("shutil.disk_usage", return_value=usage_mock):
        res = run_health_checks(test_db, test_config)
        assert res["errors"] >= 1
        disk_checks = [c for c in test_db.list_health_checks() if c["kind"] == "disk"]
        assert len(disk_checks) >= 1
        assert disk_checks[0]["state"] == "error"
        assert "Only 5.0 GB free" in disk_checks[0]["message"]


def test_media_server_none_skipped(test_db, test_config):
    with patch("trackseerr.system_health.get_media_server") as mock_get_ms:
        res = run_health_checks(test_db, test_config)
        mock_get_ms.assert_not_called()
        ms_checks = [c for c in test_db.list_health_checks() if c["kind"] == "media_server"]
        assert len(ms_checks) == 0


def test_media_server_checked_per_server(test_db, test_config):
    from types import SimpleNamespace
    from trackseerr.media_servers import registry
    from trackseerr.system_health import _check_media_server, observe

    now = datetime.now(timezone.utc)
    settings = test_db.get_health_settings()
    observe(
        test_db,
        key="media_server:stale",
        kind="media_server",
        label="Stale",
        ok=True,
        message="Connected",
        threshold_minutes=10,
        now=now,
        settings=settings,
    )

    rec1 = registry.ServerRecord(id="s1", kind="plex", name="Plex 1", source="settings", url="http://plex1")
    rec2 = registry.ServerRecord(id="s2", kind="jellyfin", name="Jellyfin 2", source="settings", url="http://jf2")
    ok_adapter = MagicMock()
    ok_adapter.test_connection.return_value = SimpleNamespace(ok=True, message="Connected")

    registry.install([rec1, rec2])
    try:
        with patch.object(
            registry,
            "build_adapter",
            side_effect=lambda r: ok_adapter if r.id == "s1" else None,
        ):
            checked, errors, warnings = _check_media_server(test_db, test_config, now, settings)
    finally:
        registry._reset_for_tests()

    assert checked == 2
    assert errors == 0
    assert warnings == 1
    ms_checks = {c["check_key"]: c for c in test_db.list_health_checks() if c["kind"] == "media_server"}
    assert set(ms_checks) == {"media_server:s1", "media_server:s2"}
    assert ms_checks["media_server:s1"]["label"] == "Plex 1"
    assert ms_checks["media_server:s1"]["state"] == "ok"
    assert ms_checks["media_server:s2"]["label"] == "Jellyfin 2"
    assert ms_checks["media_server:s2"]["message"] == "cannot be reached"


def test_stalled_download_alerts_once(test_db, test_config):
    now = datetime.now(timezone.utc)
    old_time = (now - timedelta(minutes=75)).strftime("%Y-%m-%d %H:%M:%S")

    test_db.create_download_client(
        {
            "id": "c1",
            "name": "qBittorrent",
            "driver_type": "qbittorrent",
            "host_url": "http://127.0.0.1:8080",
            "enabled": False,
        }
    )

    test_db.create_active_download(
        {
            "id": "dl-stall",
            "client_id": "c1",
            "title": "Harder Better Faster",
            "artist": "Daft Punk",
            "status": DownloadStatus.DOWNLOADING.value,
        }
    )
    with test_db._lock:
        test_db.conn.execute(
            "UPDATE active_downloads SET progress_updated_at = ? WHERE id = 'dl-stall'",
            (old_time,),
        )
        test_db.conn.commit()

    usage_ok = MagicMock(total=100 * (1024**3), used=10 * (1024**3), free=90 * (1024**3))
    with patch("shutil.disk_usage", return_value=usage_ok), patch(
        "trackseerr.system_health.notification_dispatcher.dispatch"
    ) as mock_dispatch:
        res1 = run_health_checks(test_db, test_config, now=now)
        assert res1["alerts"] == 1
        assert mock_dispatch.call_count == 1
        args, _ = mock_dispatch.call_args
        assert args[0] == NotificationEvent.DOWNLOAD_STALLED
        assert args[1]["artist"] == "Daft Punk"
        assert args[1]["minutes"] >= 75
        assert test_db.has_health_item_alert(NotificationEvent.DOWNLOAD_STALLED.value, "dl-stall") is True

        # Second run: does not dispatch again
        res2 = run_health_checks(test_db, test_config, now=now)
        assert res2["alerts"] == 0
        assert mock_dispatch.call_count == 1


def test_held_import_alerts_once_and_prunes_when_gone(test_db, test_config):
    test_db.create_download_client(
        {
            "id": "c1",
            "name": "qBittorrent",
            "driver_type": "qbittorrent",
            "host_url": "http://127.0.0.1:8080",
            "enabled": False,
        }
    )

    test_db.create_active_download(
        {
            "id": "dl-held",
            "client_id": "c1",
            "title": "Around the World",
            "artist": "Daft Punk",
            "status": "completed",
        }
    )
    with test_db._lock:
        test_db.conn.execute(
            "UPDATE active_downloads SET unmatched_files = ? WHERE id = 'dl-held'",
            ('["/data/music/unmatched1.mp3", "/data/music/unmatched2.mp3"]',),
        )
        test_db.conn.commit()

    usage_ok = MagicMock(total=100 * (1024**3), used=10 * (1024**3), free=90 * (1024**3))
    with patch("shutil.disk_usage", return_value=usage_ok), patch(
        "trackseerr.system_health.notification_dispatcher.dispatch"
    ) as mock_dispatch:
        res1 = run_health_checks(test_db, test_config)
        assert res1["alerts"] == 1
        assert mock_dispatch.call_count == 1
        args, _ = mock_dispatch.call_args
        assert args[0] == NotificationEvent.IMPORT_NEEDS_ATTENTION
        assert args[1]["artist"] == "Daft Punk"
        assert "2 unmatched files held" in args[1]["reason"]
        assert test_db.has_health_item_alert(NotificationEvent.IMPORT_NEEDS_ATTENTION.value, "dl-held") is True

        # Second run: download still exists, alert not repeated
        res2 = run_health_checks(test_db, test_config)
        assert res2["alerts"] == 0
        assert mock_dispatch.call_count == 1

        # Delete download and run again: alert row pruned
        test_db.delete_active_download("dl-held")
        run_health_checks(test_db, test_config)
        assert test_db.has_health_item_alert(NotificationEvent.IMPORT_NEEDS_ATTENTION.value, "dl-held") is False


def test_health_settings_defaults_and_merge(test_db):
    defaults = test_db.get_health_settings()
    assert defaults["indexer_fail_minutes"] == 15
    assert defaults["client_fail_minutes"] == 5
    assert defaults["soulseek_fail_minutes"] == 60
    assert defaults["media_server_fail_minutes"] == 10
    assert defaults["disk_free_min_gb"] == 20
    assert defaults["download_stall_minutes"] == 60
    assert defaults["renotify_hours"] == 24

    updated = test_db.set_health_settings(
        {
            "indexer_fail_minutes": -10,
            "disk_free_min_gb": 40,
            "arbitrary_unknown_key": "some_value",
        }
    )
    assert updated["indexer_fail_minutes"] == 0
    assert updated["disk_free_min_gb"] == 40
    assert "arbitrary_unknown_key" not in updated
    assert updated["client_fail_minutes"] == 5
    assert updated["media_server_fail_minutes"] == 10
    assert updated["download_stall_minutes"] == 60
    assert updated["renotify_hours"] == 24

    current = test_db.get_health_settings()
    assert current == updated


def test_unexpected_probe_error_does_not_stop_other_checks(test_db, test_config):
    test_db.create_indexer(
        {
            "id": "idx-broken",
            "name": "Exploding Indexer",
            "host_url": "http://broken.example.com",
            "indexer_type": "torznab",
            "api_key": "k1",
            "enabled": True,
        }
    )
    test_db.create_indexer(
        {
            "id": "idx-healthy",
            "name": "Healthy Indexer",
            "host_url": "http://healthy.example.com",
            "indexer_type": "torznab",
            "api_key": "k2",
            "enabled": True,
        }
    )

    def _make_driver(cfg):
        driver = MagicMock()
        if cfg["id"] == "idx-broken":
            driver.test_connection.side_effect = RuntimeError("Driver exploded")
        else:
            driver.test_connection.return_value = (True, "OK")
        return driver

    usage_ok = MagicMock(total=100 * (1024**3), used=10 * (1024**3), free=90 * (1024**3))
    with patch("shutil.disk_usage", return_value=usage_ok), patch(
        "trackseerr.system_health.get_indexer_driver", side_effect=_make_driver
    ):
        res = run_health_checks(test_db, test_config)
        assert res["checked"] >= 2
        chk1 = test_db.get_health_check("indexer:idx-broken")
        assert chk1 is not None
        assert chk1["state"] in ("warning", "error")
        assert "Driver exploded" in chk1["message"] or "RuntimeError" in chk1["message"]

        chk2 = test_db.get_health_check("indexer:idx-healthy")
        assert chk2 is not None
        assert chk2["state"] == "ok"


def _create_slskd_client(test_db, client_id="c-slskd-1"):
    test_db.create_download_client(
        {
            "id": client_id,
            "name": "slskd",
            "driver_type": "slskd",
            "host_url": "http://127.0.0.1:5030",
            "enabled": True,
        }
    )


def test_soulseek_disconnected_warns_then_errors_after_threshold(test_db, test_config):
    from trackseerr import slskd_reconnect

    slskd_reconnect.reset_for_tests()
    _create_slskd_client(test_db)
    disconnecting = {"isLoggedIn": False, "isConnected": False, "state": "Disconnecting"}
    driver = MagicMock()
    driver.test_connection.return_value = (True, "ok")
    driver.server_state.return_value = disconnecting
    driver.reconnect.return_value = False

    now0 = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    usage_ok = MagicMock(total=100 * (1024**3), used=10 * (1024**3), free=90 * (1024**3))
    with patch("shutil.disk_usage", return_value=usage_ok), patch(
        "trackseerr.system_health.get_acquisition_driver", return_value=driver
    ), patch("trackseerr.system_health.notification_dispatcher.dispatch") as mock_dispatch:
        run_health_checks(test_db, test_config, now=now0)
        chk1 = test_db.get_health_check("soulseek:c-slskd-1")
        assert chk1 is not None
        assert chk1["state"] == "warning"
        assert driver.reconnect.call_count == 1
        assert mock_dispatch.call_count == 0

        slskd_reconnect.reset_for_tests()
        run_health_checks(test_db, test_config, now=now0 + timedelta(minutes=61))
        chk2 = test_db.get_health_check("soulseek:c-slskd-1")
        assert chk2 is not None
        assert chk2["state"] == "error"
        assert mock_dispatch.call_count == 1
        assert mock_dispatch.call_args.args[0] == NotificationEvent.HEALTH_ISSUE
    slskd_reconnect.reset_for_tests()


def test_soulseek_reconnect_success_stays_ok(test_db, test_config):
    from trackseerr import slskd_reconnect

    slskd_reconnect.reset_for_tests()
    _create_slskd_client(test_db)
    disconnecting = {"isLoggedIn": False, "isConnected": False, "state": "Disconnecting"}
    healthy = {"isLoggedIn": True, "isConnected": True, "state": "Connected, LoggedIn"}
    driver = MagicMock()
    driver.test_connection.return_value = (True, "ok")
    driver.server_state.side_effect = [disconnecting, healthy]
    driver.reconnect.return_value = True

    usage_ok = MagicMock(total=100 * (1024**3), used=10 * (1024**3), free=90 * (1024**3))
    with patch("shutil.disk_usage", return_value=usage_ok), patch(
        "trackseerr.system_health.get_acquisition_driver", return_value=driver
    ), patch("trackseerr.system_health.notification_dispatcher.dispatch") as mock_dispatch:
        run_health_checks(test_db, test_config)
        chk = test_db.get_health_check("soulseek:c-slskd-1")
        assert chk is not None
        assert chk["state"] == "ok"
        assert mock_dispatch.call_count == 0
    slskd_reconnect.reset_for_tests()


def test_soulseek_unreachable_api_skipped(test_db, test_config):
    from trackseerr import slskd_reconnect

    slskd_reconnect.reset_for_tests()
    _create_slskd_client(test_db)
    driver = MagicMock()
    driver.test_connection.return_value = (True, "ok")
    driver.server_state.return_value = None

    usage_ok = MagicMock(total=100 * (1024**3), used=10 * (1024**3), free=90 * (1024**3))
    with patch("shutil.disk_usage", return_value=usage_ok), patch(
        "trackseerr.system_health.get_acquisition_driver", return_value=driver
    ):
        run_health_checks(test_db, test_config)
        assert test_db.get_health_check("soulseek:c-slskd-1") is None
        assert driver.reconnect.call_count == 0
    slskd_reconnect.reset_for_tests()


def test_stall_alert_names_client(test_db, test_config):
    test_db.create_download_client(
        {
            "id": "c1",
            "name": "Deluge Downloader",
            "driver_type": "deluge",
            "host_url": "http://127.0.0.1:8112",
            "enabled": False,
        }
    )

    now0 = datetime.now(timezone.utc)
    past = (now0 - timedelta(minutes=120)).strftime("%Y-%m-%d %H:%M:%S")
    test_db.create_active_download(
        {
            "id": "dl-stalled",
            "client_id": "c1",
            "title": "Around the World",
            "artist": "Daft Punk",
            "status": DownloadStatus.DOWNLOADING.value,
        }
    )
    with test_db._lock:
        test_db.conn.execute(
            "UPDATE active_downloads SET progress_updated_at = ? WHERE id = 'dl-stalled'",
            (past,),
        )
        test_db.conn.commit()

    usage_ok = MagicMock(total=100 * (1024**3), used=10 * (1024**3), free=90 * (1024**3))
    with patch("shutil.disk_usage", return_value=usage_ok), patch(
        "trackseerr.system_health.notification_dispatcher.dispatch"
    ) as mock_dispatch:
        res = run_health_checks(test_db, test_config, now=now0)
        assert res["alerts"] == 1
        assert mock_dispatch.call_count == 1
        args, _ = mock_dispatch.call_args
        assert args[0] == NotificationEvent.DOWNLOAD_STALLED
        assert args[1]["client"] == "Deluge Downloader"



def _lb_check(db, key):
    return next((c for c in db.list_health_checks() if c["check_key"] == key), None)


def test_listenbrainz_token_alert_when_none(test_db, test_config):
    from trackseerr import listenbrainz_auth

    listenbrainz_auth.reset()
    with patch("trackseerr.system_health.notification_dispatcher.dispatch") as mock_dispatch:
        run_health_checks(test_db, test_config)
    row = _lb_check(test_db, "listenbrainz:token")
    assert row is not None and row["state"] == "warning"
    assert "No ListenBrainz token is saved" in row["message"]
    assert "Account → ListenBrainz" in row["message"]
    assert not [c for c in mock_dispatch.call_args_list if c.args[1].get("kind") == "listenbrainz"]
    assert _lb_check(test_db, "listenbrainz:cooldown")["state"] == "ok"


def test_listenbrainz_token_alert_clears(test_db, test_config):
    from trackseerr import listenbrainz_auth

    listenbrainz_auth.reset()
    run_health_checks(test_db, test_config)
    assert _lb_check(test_db, "listenbrainz:token")["state"] == "warning"
    test_db.upsert_user("u1", "bob", "b@x.io", is_admin=False)
    test_db.upsert_scrobble_config("u1", listenbrainz_token="tok")
    run_health_checks(test_db, test_config)
    assert _lb_check(test_db, "listenbrainz:token")["state"] == "ok"


def test_listenbrainz_cooldown_noted_then_clears(test_db, test_config):
    from trackseerr import listenbrainz_auth

    listenbrainz_auth.reset()
    try:
        listenbrainz_auth.note_failure(429)
        run_health_checks(test_db, test_config)
        assert _lb_check(test_db, "listenbrainz:cooldown")["state"] == "warning"
        listenbrainz_auth.reset()
        run_health_checks(test_db, test_config)
        assert _lb_check(test_db, "listenbrainz:cooldown")["state"] == "ok"
    finally:
        listenbrainz_auth.reset()


def _add_media_server(db, server_id: str = "srv1") -> None:
    with db._lock:
        db.conn.execute("INSERT INTO media_servers (id, kind, name) VALUES (?, 'plex', 'Plex')", (server_id,))
        db.conn.commit()


def test_unlinked_users_health_lists_names(test_db, test_config):
    test_db.upsert_user("u1", "alice", "a@x", is_admin=False)
    test_db.upsert_user("u2", "bob", "b@x", is_admin=False)
    test_db.upsert_user("u3", "carol", "c@x", is_admin=False)
    _add_media_server(test_db)
    test_db.link_server_user("u3", "srv1", "9", "carol")
    with patch("trackseerr.system_health.notification_dispatcher.dispatch") as mock_dispatch:
        run_health_checks(test_db, test_config)
    row = _lb_check(test_db, "users:unlinked")
    assert row is not None and row["state"] == "warning"
    assert row["message"].startswith("2 users with media server sign-in have no linked server account")
    assert row["message"].endswith("Not linked: alice, bob.")
    assert not [c for c in mock_dispatch.call_args_list if c.args[1].get("kind") == "users"]

    test_db.link_server_user("u1", "srv1", "7", "alice")
    test_db.link_server_user("u2", "srv1", "8", "bob")
    with patch("trackseerr.system_health.notification_dispatcher.dispatch"):
        run_health_checks(test_db, test_config)
    assert _lb_check(test_db, "users:unlinked")["state"] == "ok"


def test_unlinked_users_health_caps_names_at_ten(test_db, test_config):
    for i in range(12):
        test_db.upsert_user(f"u{i:02d}", f"user{i:02d}", f"u{i}@x", is_admin=False)
    with patch("trackseerr.system_health.notification_dispatcher.dispatch"):
        run_health_checks(test_db, test_config)
    msg = _lb_check(test_db, "users:unlinked")["message"]
    assert "user09" in msg and "user10" not in msg and msg.endswith("and 2 more.")


def test_duplicate_owner_check_warns(test_db, test_config):
    test_db.upsert_user("admin", "Owner@x.tv", None, is_admin=True)
    test_db.upsert_user("1001", "ronnie", "owner@x.tv", is_admin=True)
    with patch("trackseerr.system_health.notification_dispatcher.dispatch") as mock_dispatch:
        run_health_checks(test_db, test_config)
    row = _lb_check(test_db, "users:duplicate-owner")
    assert row is not None and row["state"] == "warning"
    assert "'Owner@x.tv' was added" in row["message"] and "merge it into 'ronnie'" in row["message"]
    assert not [c for c in mock_dispatch.call_args_list if c.args[1].get("kind") == "users"]
    assert test_db.get_user("admin") is not None  # warns only


def test_duplicate_owner_check_ok_without_phantom(test_db, test_config):
    test_db.upsert_user("1001", "owner", "owner@x.tv", is_admin=True)
    with patch("trackseerr.system_health.notification_dispatcher.dispatch"):
        run_health_checks(test_db, test_config)
    assert _lb_check(test_db, "users:duplicate-owner")["state"] == "ok"
