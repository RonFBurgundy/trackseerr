"""Deezer shutting down unauthenticated playlist reads: a clear message, a 24-hour back-off, a health row."""

from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import httpx
import pytest
from deezer.exceptions import DeezerErrorResponse, DeezerForbiddenError, DeezerHTTPError
from fastapi.testclient import TestClient

from trackseerr.api.app import create_app
from trackseerr.api.dependencies import get_config, get_db, get_deezer_client, get_spotify_client
from trackseerr.auth import create_session_token, get_or_create_secret_key
from trackseerr.clients import deezer as dz
from trackseerr.clients.deezer import DEEZER_UNAVAILABLE_MESSAGE, DeezerApiUnavailable, DeezerClient
from trackseerr.config import Config
from trackseerr.models import Playlist, Track
from trackseerr.storage import Database
from trackseerr.sync import SyncCoordinator
from trackseerr.system_health import run_health_checks


@pytest.fixture(autouse=True)
def _reset_flag():
    dz.reset_unavailable()
    yield
    dz.reset_unavailable()


_REAL_PROBE = dz._public_probe_confirms_shutdown


@pytest.fixture(autouse=True)
def _probe_confirms(monkeypatch):
    """Default: the public probe is refused too, so a 401/403 counts as a shutdown (no real network)."""
    monkeypatch.setattr(dz, "_public_probe_confirms_shutdown", lambda: True)


def _http_error(status: int):
    request = httpx.Request("GET", "https://api.deezer.com/playlist/1")
    response = httpx.Response(status, request=request, text="nope")
    return httpx.HTTPStatusError("bad", request=request, response=response)


@patch("trackseerr.clients.deezer.httpx.get")
@patch("trackseerr.clients.deezer.deezer.Client")
def test_403_raises_unavailable(mock_cls, mock_get):
    mock_get.return_value = httpx.Response(403, request=httpx.Request("GET", dz._PROBE_URL))
    mock_cls.return_value.get_playlist.side_effect = DeezerForbiddenError(_http_error(403))
    client = DeezerClient()
    with pytest.raises(DeezerApiUnavailable) as err:
        client.get_playlist_by_id("1")
    assert err.value.message == DEEZER_UNAVAILABLE_MESSAGE
    assert dz.playlists_unavailable()
    # Back-off: no further call reaches Deezer.
    mock_cls.return_value.get_playlist.reset_mock()
    with pytest.raises(DeezerApiUnavailable):
        client.get_playlist_tracks("1")
    mock_cls.return_value.get_playlist.assert_not_called()


@patch("trackseerr.clients.deezer.deezer.Client")
def test_410_http_error_raises_unavailable(mock_cls):
    mock_cls.return_value.get_playlist.side_effect = DeezerHTTPError(_http_error(410))
    with pytest.raises(DeezerApiUnavailable):
        DeezerClient().get_playlist_tracks("1")


@patch("trackseerr.clients.deezer.deezer.Client")
def test_oauth_error_body_raises_unavailable(mock_cls):
    mock_cls.return_value.get_user.side_effect = DeezerErrorResponse(
        {"error": {"type": "OAuthException", "message": "An active access token must be used", "code": 300}}
    )
    with pytest.raises(DeezerApiUnavailable):
        DeezerClient().get_user_playlists("5")


@pytest.mark.parametrize(
    "body",
    [
        {"error": {"type": "Exception", "message": "Quota limit exceeded", "code": 4}},
        {"error": {"type": "DataException", "message": "no data", "code": 800}},
    ],
)
@patch("trackseerr.clients.deezer.deezer.Client")
def test_quota_error_not_shutdown(mock_cls, body):
    mock_cls.return_value.get_playlist.side_effect = DeezerErrorResponse(body)
    client = DeezerClient()
    assert client.get_playlist_by_id("1") is None
    assert client.get_playlist_tracks("1") == []
    assert not dz.playlists_unavailable()


def test_sync_marks_failed_with_message_and_backs_off(caplog):
    deezer = MagicMock()
    deezer.fetch_all_playlists.side_effect = DeezerApiUnavailable()
    config = Config(plex_url="", plex_token="", deezer_playlist_ids=["1"])
    results = SyncCoordinator(config, None, deezer_client=deezer).run_sync_cycle()
    failed = [r for r in results if not r.success]
    assert len(failed) == 1 and failed[0].error == DEEZER_UNAVAILABLE_MESSAGE

    # Real client: one warning for the whole run, then Deezer is not called again.
    caplog.clear()
    with patch("trackseerr.clients.deezer.deezer.Client") as mock_cls:
        mock_cls.return_value.get_playlist.side_effect = DeezerForbiddenError(_http_error(403))
        client = DeezerClient()
        for pid in ("1", "2", "3"):
            with pytest.raises(DeezerApiUnavailable):
                client.get_playlist_by_id(pid)
        assert mock_cls.return_value.get_playlist.call_count == 1
    warnings = [r for r in caplog.records if r.levelname == "WARNING" and "no longer allows" in r.getMessage()]
    assert len(warnings) == 1


def test_import_returns_503_with_message(tmp_path):
    db = Database(":memory:")
    db.upsert_user("admin-1", "admin_user", "a@x.tv", is_admin=True)
    config = Config(plex_url="", plex_token="", data_dir=str(tmp_path))
    deezer = MagicMock()
    deezer.get_playlist_by_id.side_effect = DeezerApiUnavailable()
    app = create_app(db=db, config=config)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_config] = lambda: config
    app.dependency_overrides[get_spotify_client] = lambda: None
    app.dependency_overrides[get_deezer_client] = lambda: deezer
    token = create_session_token(
        user_id="admin-1", username="admin_user", is_admin=True, secret_key=get_or_create_secret_key(data_dir=str(tmp_path))
    )
    db.create_session(session_id=token, user_id="admin-1")
    resp = TestClient(app).post(
        "/api/playlists",
        json={"url_or_id": "https://www.deezer.com/playlist/1313621735"},
        cookies={"session_token": token},
    )
    assert resp.status_code == 503
    assert resp.json()["detail"] == DEEZER_UNAVAILABLE_MESSAGE
    db.close()


def test_health_row_while_flag_set(tmp_path):
    db = Database(":memory:")
    config = Config(plex_url="", plex_token="", data_dir=str(tmp_path))
    now = datetime.now(timezone.utc)

    def row():
        return db.get_health_check("deezer:playlists")

    dz._mark_unavailable()
    run_health_checks(db, config, now=now)
    found = row()
    assert found is not None and found["state"] == "warning"
    dz.reset_unavailable()
    run_health_checks(db, config, now=now)
    after = row()
    assert after is None or after["state"] != "warning"
    db.close()


def _probe_response(status: int, body: dict | None = None):
    return httpx.Response(status, request=httpx.Request("GET", dz._PROBE_URL), json=body or {})


@patch("trackseerr.clients.deezer.httpx.get")
@patch("trackseerr.clients.deezer.deezer.Client")
def test_private_playlist_403_does_not_pause_all(mock_cls, mock_get, monkeypatch):
    monkeypatch.setattr(dz, "_public_probe_confirms_shutdown", _REAL_PROBE)
    mock_cls.return_value.get_playlist.side_effect = DeezerForbiddenError(_http_error(403))
    mock_get.return_value = _probe_response(200, {"data": []})
    client = DeezerClient()
    assert client.get_playlist_by_id("1") is None
    assert not dz.playlists_unavailable()
    mock_get.assert_called_once()


@patch("trackseerr.clients.deezer.httpx.get")
@patch("trackseerr.clients.deezer.deezer.Client")
def test_403_confirmed_by_public_probe_sets_flag(mock_cls, mock_get, monkeypatch):
    monkeypatch.setattr(dz, "_public_probe_confirms_shutdown", _REAL_PROBE)
    mock_cls.return_value.get_playlist.side_effect = DeezerForbiddenError(_http_error(403))
    mock_get.return_value = _probe_response(403)
    with pytest.raises(DeezerApiUnavailable):
        DeezerClient().get_playlist_by_id("1")
    assert dz.playlists_unavailable()
