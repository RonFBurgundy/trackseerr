"""Deezer / iTunes fallback switches: one gate, no request when off, env wins, playlist import untouched."""

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from trackseerr import fallback_sources
from trackseerr.clients.deezer import DeezerClient
from trackseerr.clients.discovery import DiscoveryClient
from trackseerr.storage import Database


@pytest.fixture
def db(tmp_path: Path):
    database = Database(str(tmp_path / "fb.db"))
    yield database
    database.close()


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("DEEZER_FALLBACK", raising=False)
    monkeypatch.delenv("ITUNES_FALLBACK", raising=False)
    fallback_sources.reset_cache()
    yield
    fallback_sources.reset_cache()


def _client(db: Database) -> DiscoveryClient:
    client = DiscoveryClient(db=db)
    client.session = MagicMock()
    return client


def test_defaults_are_on(db: Database) -> None:
    assert fallback_sources.deezer_enabled(db) is True
    assert fallback_sources.itunes_enabled(db) is True
    settings = db.get_media_management_settings()
    assert settings["deezer_fallback_enabled"] is True
    assert settings["itunes_fallback_enabled"] is True


def test_deezer_disabled_makes_no_request(db: Database) -> None:
    db.update_media_management_settings({"deezer_fallback_enabled": False})
    client = _client(db)
    assert client._deezer_get("https://api.deezer.com/chart/0/tracks") is None
    assert not client.search_artist("Never Dull")
    assert client.get_related_artists("deezer:artist:1") == []
    client.session.get.assert_not_called()
    assert client.stats()["network_requests"] == 0


def test_deezer_enabled_still_requests(db: Database) -> None:
    client = _client(db)
    resp = MagicMock(status_code=200)
    resp.json.return_value = {}
    client.session.get.return_value = resp
    with patch("trackseerr.clients.discovery._pace_deezer_request"):
        assert client._deezer_get("https://api.deezer.com/chart/0/tracks") is resp
    client.session.get.assert_called_once()


def test_itunes_disabled_makes_no_request(db: Database) -> None:
    db.update_media_management_settings({"itunes_fallback_enabled": False})
    client = _client(db)
    assert client._search_itunes("daft punk", "all") == []
    assert client._get_itunes_track_details("123") is None
    assert client._get_itunes_album_details("123") is None
    assert client._get_itunes_artist_details("123") is None
    assert client._fetch_itunes_top_albums() == []
    client.session.get.assert_not_called()
    assert client.stats()["network_requests"] == 0


def test_itunes_off_leaves_deezer_on(db: Database) -> None:
    db.update_media_management_settings({"itunes_fallback_enabled": False})
    assert fallback_sources.itunes_enabled(db) is False
    assert fallback_sources.deezer_enabled(db) is True


def test_env_overrides_setting(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEEZER_FALLBACK", "0")
    monkeypatch.setenv("ITUNES_FALLBACK", "1")
    db.update_media_management_settings({"itunes_fallback_enabled": False, "deezer_fallback_enabled": True})
    assert fallback_sources.deezer_enabled(db) is False
    assert fallback_sources.itunes_enabled(db) is True
    settings = db.get_media_management_settings()
    assert settings["deezer_fallback_enabled"] is False
    assert settings["deezer_fallback_enabled_from_env"] is True
    assert settings["itunes_fallback_enabled"] is True
    # A save while env-controlled is ignored, so the stored value is untouched.
    monkeypatch.delenv("ITUNES_FALLBACK")
    fallback_sources.reset_cache()
    assert db.get_media_management_settings()["itunes_fallback_enabled"] is True


def test_setting_is_cached_then_refreshed_on_save(db: Database) -> None:
    assert fallback_sources.deezer_enabled(db) is True
    db.conn.execute("UPDATE media_management_settings SET deezer_fallback_enabled = 0")
    db.conn.commit()
    assert fallback_sources.deezer_enabled(db) is True  # cached for 60 s
    db.update_media_management_settings({"deezer_fallback_enabled": False})
    assert fallback_sources.deezer_enabled(db) is False


def test_playlist_import_not_gated(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEEZER_FALLBACK", "0")
    db.update_media_management_settings({"deezer_fallback_enabled": False})
    with patch("trackseerr.clients.deezer.deezer.Client") as client_cls:
        pl = MagicMock(id=7, title="Rock", description="", picture_big="p")
        client_cls.return_value.get_playlist.return_value = pl
        got = DeezerClient().get_playlist_by_id("7")
    client_cls.return_value.get_playlist.assert_called_once_with("7")
    assert got is not None and got.id == "7"


def test_settings_read_failure_is_cached_for_a_window(caplog) -> None:
    db = MagicMock()
    db.get_media_management_settings.side_effect = RuntimeError("db locked")
    fallback_sources.reset_cache()
    assert fallback_sources.deezer_enabled(db) is True
    assert fallback_sources.deezer_enabled(db) is True
    assert db.get_media_management_settings.call_count == 1
    assert sum("Could not read" in r.message for r in caplog.records) == 1
