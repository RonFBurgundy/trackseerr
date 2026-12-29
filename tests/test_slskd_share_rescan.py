"""Soulseek share rescan: driver call, debouncer timing, per-client setting, refresh hook and the manual task."""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import httpx
import pytest

from tests.test_system_status import (  # noqa: F401
    app_and_client,
    create_auth_cookies,
    secret_key,
    seeded_users,
    test_config,
    test_db,
)
from trackseerr import slskd_share_rescan as rescan
from trackseerr.clients.acquisition.slskd import SlskdDriver
from trackseerr.media_servers import refresh_scheduler

MIN = 60.0


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, minutes: float) -> None:
        self.now += minutes * MIN


class _InertTimer:
    """Stand-in for threading.Timer: records the delay but never runs, so tests drive fire_if_due() by hand."""

    def __init__(self, interval, function, *a, **k) -> None:
        self.interval = interval
        self.function = function
        self.daemon = True
        self.name = ""

    def start(self) -> None:
        pass

    def cancel(self) -> None:
        pass


@pytest.fixture
def clock():
    # The debouncer arms a real daemon Timer whose delay comes from the fake clock (often 0s), so a timer thread
    # can fire fire_if_due() before the test's own call and swallow the True it asserts on. Keep timers inert.
    c = FakeClock()
    with patch.object(rescan.threading, "Timer", _InertTimer):
        rescan.reset_for_tests(c)
        yield c
        rescan.reset_for_tests()


@pytest.fixture
def calls():
    """Replaces the per-client rescan with a recorder."""
    with patch.object(rescan, "rescan_clients", return_value=(1, 0)) as m:
        yield m


def _client(driver="slskd", enabled=True, extra=None):
    return {
        "id": "c1",
        "name": "slskd",
        "driver_type": driver,
        "host_url": "http://slskd:5030",
        "api_key": "k",
        "enabled": enabled,
        "extra_settings_json": json.dumps(extra) if extra is not None else None,
    }


# --- driver ---------------------------------------------------------------------------------------------------


def _driver_with(response=None, exc=None):
    d = SlskdDriver("http://slskd:5030", api_key="k")
    fake = MagicMock()
    fake.__enter__.return_value = fake
    if exc is not None:
        fake.put.side_effect = exc
    else:
        fake.put.return_value = response
    return d, fake


def _resp(code, text=""):
    return MagicMock(status_code=code, text=text)


def test_driver_puts_to_shares():
    d, fake = _driver_with(_resp(200))
    with patch("trackseerr.clients.acquisition.slskd.httpx.Client", return_value=fake), patch(
        "trackseerr.clients.acquisition.slskd.is_safe_service_url", return_value=True
    ):
        assert d.rescan_shares() is True
    url = fake.put.call_args.args[0]
    assert url == "http://slskd:5030/api/v0/shares"
    assert fake.put.call_args.kwargs["headers"]["X-API-KEY"] == "k"


def test_driver_409_already_scanning_is_success():
    d, fake = _driver_with(_resp(409, "A share scan is already in progress"))
    with patch("trackseerr.clients.acquisition.slskd.httpx.Client", return_value=fake), patch(
        "trackseerr.clients.acquisition.slskd.is_safe_service_url", return_value=True
    ):
        assert d.rescan_shares() is True


def test_driver_500_returns_false_and_warns(caplog):
    d, fake = _driver_with(_resp(500, "boom"))
    with patch("trackseerr.clients.acquisition.slskd.httpx.Client", return_value=fake), patch(
        "trackseerr.clients.acquisition.slskd.is_safe_service_url", return_value=True
    ), caplog.at_level("WARNING"):
        assert d.rescan_shares() is False
    assert "HTTP 500" in caplog.text


def test_driver_transport_error_returns_false_and_warns(caplog):
    d, fake = _driver_with(exc=httpx.ConnectError("refused"))
    with patch("trackseerr.clients.acquisition.slskd.httpx.Client", return_value=fake), patch(
        "trackseerr.clients.acquisition.slskd.is_safe_service_url", return_value=True
    ), caplog.at_level("WARNING"):
        assert d.rescan_shares() is False
    assert "ConnectError" in caplog.text


def test_driver_read_only_sends_nothing(monkeypatch):
    monkeypatch.setenv("READ_ONLY", "1")
    d, fake = _driver_with(_resp(200))
    with patch("trackseerr.clients.acquisition.slskd.httpx.Client", return_value=fake):
        assert d.rescan_shares() is False
    fake.put.assert_not_called()


# --- debouncer ------------------------------------------------------------------------------------------------


def test_three_requests_five_minutes_apart_fire_once_fifteen_after_last(clock, calls):
    rescan.configure(object())
    rescan.request_rescan("a")
    clock.advance(5)
    rescan.request_rescan("b")
    clock.advance(5)
    rescan.request_rescan("c")
    clock.advance(14)
    assert rescan.fire_if_due() is False
    calls.assert_not_called()
    clock.advance(1)
    assert rescan.fire_if_due() is True
    assert calls.call_count == 1
    clock.advance(60)
    assert rescan.fire_if_due() is False
    assert calls.call_count == 1


def test_request_ten_minutes_after_a_rescan_waits_for_the_thirty_minute_gap(clock, calls):
    rescan.configure(object())
    rescan.request_rescan("first")
    clock.advance(15)
    assert rescan.fire_if_due() is True
    clock.advance(10)
    rescan.request_rescan("second")
    clock.advance(15)  # settled, but only 25 min since the last rescan
    assert rescan.fire_if_due() is False
    clock.advance(4)
    assert rescan.fire_if_due() is False
    clock.advance(1)  # 30 min after the first rescan
    assert rescan.fire_if_due() is True
    assert calls.call_count == 2


def test_continuous_requests_still_rescan_within_sixty_minutes(clock, calls):
    rescan.configure(object())
    fired_at = None
    for step in range(0, 121, 10):
        rescan.request_rescan(f"r{step}")
        if rescan.fire_if_due() and fired_at is None:
            fired_at = step
        clock.advance(10)
    # Requests every 10 min never settle for 15 min, so the 60-minute cap fires it.
    assert fired_at == 60
    assert calls.call_count >= 1


def test_flush_now_runs_pending_and_noop_when_idle(clock, calls):
    rescan.configure(object())
    assert rescan.flush_now() is False
    rescan.request_rescan("x")
    assert rescan.flush_now() is True
    assert calls.call_count == 1


def test_fire_without_database_does_not_rescan(clock, calls):
    rescan.request_rescan("x")
    assert rescan.flush_now() is False
    calls.assert_not_called()


# --- per-client setting ---------------------------------------------------------------------------------------


def _db_with(clients):
    db = MagicMock()
    db.list_download_clients.return_value = clients
    return db


def test_setting_false_skips_client_default_and_true_run():
    with patch.object(SlskdDriver, "rescan_shares", return_value=True) as m:
        assert rescan.rescan_clients(_db_with([_client(extra={"rescan_shares_after_changes": False})])) == (0, 0)
        m.assert_not_called()
        assert rescan.rescan_clients(_db_with([_client(extra=None)])) == (1, 0)
        assert rescan.rescan_clients(_db_with([_client(extra={"rescan_shares_after_changes": True})])) == (1, 0)
    assert m.call_count == 2


def test_no_slskd_client_is_noop():
    with patch.object(SlskdDriver, "rescan_shares", return_value=True) as m:
        assert rescan.rescan_clients(_db_with([_client(driver="qbittorrent")])) == (0, 0)
        assert rescan.rescan_clients(_db_with([])) == (0, 0)
    m.assert_not_called()


def test_failed_client_counts_as_failed():
    with patch.object(SlskdDriver, "rescan_shares", return_value=False):
        assert rescan.rescan_clients(_db_with([_client()])) == (0, 1)


# --- refresh hook ---------------------------------------------------------------------------------------------


def test_library_refresh_without_media_server_still_schedules_rescan(clock):
    refresh_scheduler.reset_for_tests()
    rescan.reset_for_tests(clock)
    db = object()
    refresh_scheduler.request_library_refresh(None, "import", db=db)
    assert rescan._debouncer._first is not None
    assert rescan._debouncer._db is db


def test_debouncer_error_never_breaks_library_refresh(caplog):
    with patch.object(rescan, "request_rescan", side_effect=rescan.ShareRescanError("no thread")), patch.object(
        refresh_scheduler._scheduler, "request_library_refresh"
    ) as inner, caplog.at_level("WARNING"):
        refresh_scheduler.request_library_refresh(MagicMock(), "import")
    inner.assert_called_once()
    assert "share rescan" in caplog.text


# --- manual task ----------------------------------------------------------------------------------------------


def test_manual_trigger_runs_immediate_rescan(app_and_client, seeded_users, secret_key, test_db):
    _, client = app_and_client
    admin = create_auth_cookies(test_db, seeded_users["admin"], secret_key)
    assert any(t["id"] == "slskd_share_rescan" for t in client.get("/api/system/tasks", cookies=admin).json())
    with patch.object(rescan, "rescan_clients", return_value=(1, 0)) as m:
        resp = client.post("/api/system/tasks/slskd_share_rescan/run", cookies=admin)
        assert resp.status_code == 200
        since = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        deadline = time.monotonic() + 5
        rows: list[dict] = []
        while time.monotonic() < deadline:
            rows = test_db.list_task_runs("slskd_share_rescan", since)
            if rows and rows[0]["status"] != "running":
                break
            time.sleep(0.05)
    assert m.call_count == 1
    assert rows[0]["status"] == "success"
    assert "asked=1" in (rows[0].get("message") or "")
