"""Tests for gateway-shared-settings: Core's display_timezone and Deezer/iTunes fallback switches."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from trackseerr import core_shared_settings, fallback_sources, internal_auth
from trackseerr.api.app import create_app
from trackseerr.api.dependencies import get_config, get_db
from trackseerr.auth import create_session_token, get_or_create_secret_key
from trackseerr.clients.core_client import CoreClient
from trackseerr.config import Config
from trackseerr.storage import Database

SECRET = "s" * 40


@pytest.fixture
def db(tmp_path: Path):
    d = Database(str(tmp_path / "test_shared.db"))
    d.upsert_user("1001", "alice", "al@x.tv", is_admin=False)
    yield d
    d.close()


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch):
    for var in ("ROLE", "TZ", "DEEZER_FALLBACK", "ITUNES_FALLBACK", "TRACKSEERR_CORE_URL", "INTERNAL_CORE_SECRET"):
        monkeypatch.delenv(var, raising=False)
    fallback_sources.reset_cache()
    core_shared_settings.clear_cache()
    yield
    fallback_sources.reset_cache()
    core_shared_settings.clear_cache()


def _cfg(tmp_path: Path, role: str = "all-in-one") -> Config:
    kwargs: dict[str, Any] = {"role": role}
    if role in ("gateway", "core"):
        kwargs.update(
            {
                "application_url": "https://music.example.com",
                "internal_core_secret": SECRET,
                "trackseerr_core_url": "http://core.internal:5251",
            }
        )
    return Config(plex_url="http://127.0.0.1:32400", plex_token="t", data_dir=str(tmp_path), **kwargs)


def _client(db: Database, cfg: Config) -> TestClient:
    app = create_app(db=db, config=cfg)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_config] = lambda: cfg
    return TestClient(app)


def _user_headers(db: Database, cfg: Config, user_id: str = "1001") -> dict[str, str]:
    user = db.get_user(user_id)
    assert user is not None
    token = create_session_token(
        user_id=user["id"],
        username=user["username"],
        is_admin=bool(user.get("is_admin")),
        secret_key=get_or_create_secret_key(data_dir=cfg.data_dir),
    )
    db.create_session(session_id=token, user_id=user["id"])
    return {"Authorization": f"Bearer {token}"}


def test_internal_shared_settings_service_only(db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TZ", "America/Toronto")
    db.update_media_management_settings({"deezer_fallback_enabled": False, "itunes_fallback_enabled": True})
    client = _client(db, _cfg(tmp_path, "core"))
    url = "/api/internal/shared-settings"

    assert client.get(url).status_code == 404

    internal_auth._nonce_cache.clear()
    headers = internal_auth.sign_assertion(SECRET, "GET", url, "", "", b"")
    res = client.get(url, headers=headers)
    assert res.status_code == 200, res.text
    assert res.json() == {
        "display_timezone": "America/Toronto",
        "deezer_fallback_enabled": False,
        "itunes_fallback_enabled": True,
    }


def test_gateway_me_uses_core_display_timezone(db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TZ", "America/New_York")
    db.update_general_settings({"display_timezone": "America/Chicago"})
    monkeypatch.setattr(
        CoreClient,
        "shared_settings",
        lambda self: (
            200,
            {"display_timezone": "Europe/Berlin", "deezer_fallback_enabled": True, "itunes_fallback_enabled": True},
        ),
    )

    cfg = _cfg(tmp_path, "gateway")
    client = _client(db, cfg)
    res = client.get("/api/auth/me", headers=_user_headers(db, cfg))
    assert res.status_code == 200, res.text
    assert res.json()["tier"] == "gateway"
    assert res.json()["display_timezone"] == "Europe/Berlin"


def test_gateway_fallbacks_follow_core(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ROLE", "gateway")
    monkeypatch.setenv("TRACKSEERR_CORE_URL", "http://core.internal:5251")
    monkeypatch.setenv("INTERNAL_CORE_SECRET", SECRET)
    db.update_media_management_settings({"deezer_fallback_enabled": True, "itunes_fallback_enabled": True})

    monkeypatch.setattr(
        CoreClient,
        "shared_settings",
        lambda self: (
            200,
            {"display_timezone": "UTC", "deezer_fallback_enabled": False, "itunes_fallback_enabled": True},
        ),
    )

    assert fallback_sources.deezer_enabled(db) is False
    assert fallback_sources.itunes_enabled(db) is True


def test_env_override_beats_core(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ROLE", "gateway")
    monkeypatch.setenv("TRACKSEERR_CORE_URL", "http://core.internal:5251")
    monkeypatch.setenv("INTERNAL_CORE_SECRET", SECRET)
    monkeypatch.setenv("DEEZER_FALLBACK", "1")

    def fail_if_called(self):
        raise AssertionError("CoreClient.shared_settings should not be called when env overrides")

    monkeypatch.setattr(CoreClient, "shared_settings", fail_if_called)
    assert fallback_sources.deezer_enabled(db) is True

    monkeypatch.delenv("DEEZER_FALLBACK")
    monkeypatch.setenv("ITUNES_FALLBACK", "0")
    monkeypatch.setattr(
        CoreClient,
        "shared_settings",
        lambda self: (
            200,
            {"display_timezone": "UTC", "deezer_fallback_enabled": False, "itunes_fallback_enabled": True},
        ),
    )
    assert fallback_sources.itunes_enabled(db) is False
    assert fallback_sources.deezer_enabled(db) is False


def test_core_down_fails_open_to_local_and_last_good(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    db.update_general_settings({"display_timezone": "America/Los_Angeles"})
    db.update_media_management_settings({"deezer_fallback_enabled": True, "itunes_fallback_enabled": False})

    now = [100.0]
    monkeypatch.setattr(core_shared_settings.time, "monotonic", lambda: now[0])

    cfg = _cfg(tmp_path, "gateway")
    monkeypatch.setenv("ROLE", "gateway")
    monkeypatch.setenv("TRACKSEERR_CORE_URL", "http://core.internal:5251")
    monkeypatch.setenv("INTERNAL_CORE_SECRET", SECRET)

    def boom(self):
        raise httpx.ConnectError("core unreachable")

    # 1. Core down with no prior good value -> fails open to None -> local values used.
    monkeypatch.setattr(CoreClient, "shared_settings", boom)
    assert core_shared_settings.get_shared_settings(cfg) is None
    assert fallback_sources.deezer_enabled(db) is True
    assert fallback_sources.itunes_enabled(db) is False

    # 2. Core comes up -> caches good values.
    monkeypatch.setattr(
        CoreClient,
        "shared_settings",
        lambda self: (
            200,
            {"display_timezone": "Asia/Tokyo", "deezer_fallback_enabled": False, "itunes_fallback_enabled": True},
        ),
    )
    now[0] = 170.0
    got = core_shared_settings.get_shared_settings(cfg)
    assert got is not None
    assert got["display_timezone"] == "Asia/Tokyo"
    assert fallback_sources.deezer_enabled(db) is False

    # 3. Cache expires and Core goes down again -> returns last good value, logs once per minute.
    monkeypatch.setattr(CoreClient, "shared_settings", boom)
    caplog.clear()
    now[0] = 240.0
    got_stale = core_shared_settings.get_shared_settings(cfg)
    assert got_stale is not None
    assert got_stale["display_timezone"] == "Asia/Tokyo"
    assert fallback_sources.deezer_enabled(db) is False
    now[0] = 250.0
    core_shared_settings.get_shared_settings(cfg)
    assert sum("shared-settings fetch failed" in r.message for r in caplog.records) == 1

    # 4. After cache cleared and Core still down -> /me falls back to local DB.
    core_shared_settings.clear_cache()
    client = _client(db, cfg)
    res = client.get("/api/auth/me", headers=_user_headers(db, cfg))
    assert res.status_code == 200, res.text
    assert res.json()["display_timezone"] == "America/Los_Angeles"


def test_core_and_all_in_one_unchanged(db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db.update_general_settings({"display_timezone": "Europe/Paris"})
    db.update_media_management_settings({"deezer_fallback_enabled": False, "itunes_fallback_enabled": True})

    def fail_if_called(self):
        raise AssertionError("CoreClient.shared_settings must never be called on non-gateway roles")

    monkeypatch.setattr(CoreClient, "shared_settings", fail_if_called)

    for role in ("core", "all-in-one"):
        monkeypatch.setenv("ROLE", role)
        cfg = _cfg(tmp_path, role)
        assert core_shared_settings.get_shared_settings(cfg) is None
        assert fallback_sources.deezer_enabled(db) is False
        assert fallback_sources.itunes_enabled(db) is True
        client = _client(db, cfg)
        res = client.get("/api/auth/me", headers=_user_headers(db, cfg))
        assert res.status_code == 200, res.text
        assert res.json()["display_timezone"] == "Europe/Paris"


def test_failed_fetch_backs_off(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    now = [100.0]
    monkeypatch.setattr(core_shared_settings.time, "monotonic", lambda: now[0])

    cfg = _cfg(tmp_path, "gateway")
    calls = 0

    def boom(self):
        nonlocal calls
        calls += 1
        raise httpx.ConnectError("core unreachable")

    monkeypatch.setattr(CoreClient, "shared_settings", boom)

    assert core_shared_settings.get_shared_settings(cfg) is None
    assert calls == 1

    # Within the 15s backoff window, no additional network call is made.
    now[0] = 110.0
    assert core_shared_settings.get_shared_settings(cfg) is None
    assert calls == 1

    # Past the 15s backoff window, it retries.
    now[0] = 116.0
    assert core_shared_settings.get_shared_settings(cfg) is None
    assert calls == 2
