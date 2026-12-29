"""Tests for slskd server state, forced reconnect, and throttled escalation."""

import json
from unittest.mock import MagicMock, patch

import pytest

from trackseerr import slskd_reconnect
from trackseerr.clients.acquisition.slskd import SlskdDriver


@pytest.fixture(autouse=True)
def _reset_reconnect_state():
    slskd_reconnect.reset_for_tests()
    yield
    slskd_reconnect.reset_for_tests()


def _driver_with(response=None, exc=None):
    d = SlskdDriver("http://slskd:5030", api_key="k")
    fake = MagicMock()
    fake.__enter__.return_value = fake
    if exc is not None:
        fake.get.side_effect = exc
        fake.put.side_effect = exc
        fake.request.side_effect = exc
    else:
        fake.get.return_value = response
        fake.put.return_value = response
        fake.request.return_value = response
    return d, fake


def _resp(code, payload=None, text=None):
    if text is None:
        text = json.dumps(payload) if payload is not None else ""
    resp = MagicMock(status_code=code, text=text)
    resp.json.return_value = payload if payload is not None else {}
    return resp


def test_server_state_returns_dict():
    payload = {
        "address": "vps.slsknet.org",
        "state": "Connected, LoggedIn",
        "isConnected": True,
        "isLoggedIn": True,
    }
    d, fake = _driver_with(_resp(200, payload=payload))
    with patch("trackseerr.clients.acquisition.slskd.httpx.Client", return_value=fake), patch(
        "trackseerr.clients.acquisition.slskd.is_safe_service_url", return_value=True
    ):
        assert d.server_state() == payload
    assert fake.get.call_args.args[0] == "http://slskd:5030/api/v0/server"


def test_server_logged_in_false_when_disconnecting():
    payload = {"isLoggedIn": True, "isConnected": False, "state": "Disconnecting"}
    d, fake = _driver_with(_resp(200, payload=payload))
    with patch("trackseerr.clients.acquisition.slskd.httpx.Client", return_value=fake), patch(
        "trackseerr.clients.acquisition.slskd.is_safe_service_url", return_value=True
    ):
        assert d.server_logged_in() is False


def test_reconnect_puts_server():
    d, fake = _driver_with(_resp(200))
    with patch("trackseerr.clients.acquisition.slskd.httpx.Client", return_value=fake), patch(
        "trackseerr.clients.acquisition.slskd.is_safe_service_url", return_value=True
    ):
        assert d.reconnect() is True
    assert fake.request.call_count == 0
    assert fake.put.call_args.args[0] == "http://slskd:5030/api/v0/server"
    assert fake.put.call_args.kwargs["headers"]["X-API-KEY"] == "k"


def test_reconnect_force_deletes_then_puts():
    d = SlskdDriver("http://slskd:5030", api_key="k")
    fake = MagicMock()
    fake.__enter__.return_value = fake
    order = []

    def fake_request(method, url, **kwargs):
        order.append((method, url))
        return _resp(200)

    def fake_put(url, **kwargs):
        order.append(("PUT", url))
        return _resp(200)

    fake.request.side_effect = fake_request
    fake.put.side_effect = fake_put

    with patch("trackseerr.clients.acquisition.slskd.httpx.Client", return_value=fake), patch(
        "trackseerr.clients.acquisition.slskd.is_safe_service_url", return_value=True
    ), patch("trackseerr.clients.acquisition.slskd.time.sleep") as mock_sleep:
        assert d.reconnect(force=True) is True

    mock_sleep.assert_called_once_with(2.0)
    assert order == [
        ("DELETE", "http://slskd:5030/api/v0/server"),
        ("PUT", "http://slskd:5030/api/v0/server"),
    ]


def test_reconnect_blocked_in_read_only():
    d, fake = _driver_with(_resp(200))
    with patch("trackseerr.clients.acquisition.slskd.httpx.Client", return_value=fake), patch(
        "trackseerr.clients.acquisition.slskd.is_safe_service_url", return_value=True
    ), patch("trackseerr.clients.acquisition.slskd.is_read_only", return_value=True):
        assert d.reconnect(force=True) is False
    assert fake.request.call_count == 0
    assert fake.put.call_count == 0


def test_maybe_reconnect_throttles():
    driver = MagicMock()
    driver.reconnect.return_value = True

    assert slskd_reconnect.maybe_reconnect("client:c1", driver, now=1000.0) is True
    assert slskd_reconnect.maybe_reconnect("client:c1", driver, now=1100.0) is False
    assert driver.reconnect.call_count == 1
    driver.reconnect.assert_called_with()

    assert slskd_reconnect.maybe_reconnect("client:c1", driver, now=1700.0) is True
    assert driver.reconnect.call_count == 2
    driver.reconnect.assert_called_with(force=True)


def test_clear_resets_escalation():
    driver = MagicMock()
    driver.reconnect.return_value = True

    assert slskd_reconnect.maybe_reconnect("client:c1", driver, now=1000.0) is True
    driver.reconnect.assert_called_with()

    slskd_reconnect.clear("client:c1")

    assert slskd_reconnect.maybe_reconnect("client:c1", driver, now=1050.0) is True
    assert driver.reconnect.call_count == 2
    driver.reconnect.assert_called_with()
