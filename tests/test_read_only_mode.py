"""Tests for READ_ONLY=1 preview mode middleware and config parsing."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from trackseerr.api.app import create_app
from trackseerr.api.dependencies import get_db
from trackseerr.boot import boot_state
from trackseerr.config import Config
from trackseerr.storage import Database


@pytest.fixture(autouse=True)
def _reset_boot_state():
    boot_state.mark_ready()
    yield
    boot_state.mark_ready()


def _config(tmp_path: Path, *, read_only: bool = False) -> Config:
    return Config(
        plex_url="http://127.0.0.1:32400",
        plex_token="t",
        data_dir=str(tmp_path),
        role="all-in-one",
        read_only=read_only,
    )


def _client(tmp_path: Path, *, read_only: bool = False) -> TestClient:
    db = Database(":memory:")
    app = create_app(db=db, config=_config(tmp_path, read_only=read_only))
    app.dependency_overrides[get_db] = lambda: db
    return TestClient(app)


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/api/requests"),
        ("PUT", "/api/requests/1"),
        ("PATCH", "/api/requests/1"),
        ("DELETE", "/api/playlists/x"),
    ],
)
def test_read_only_refuses_writes(tmp_path: Path, method: str, path: str) -> None:
    client = _client(tmp_path, read_only=True)
    res = client.request(method, path)
    assert res.status_code == 403
    assert res.json() == {"detail": "This is a read-only preview. Changes are turned off."}


def test_read_only_allows_reads(tmp_path: Path) -> None:
    client = _client(tmp_path, read_only=True)
    res = client.get("/api/health")
    assert res.status_code == 200
    assert res.json()["status"] == "ok"


def test_read_only_allows_sign_in(tmp_path: Path) -> None:
    client = _client(tmp_path, read_only=True)
    res = client.post("/api/auth/local/login", json={"username": "nobody", "password": "wrong"})
    assert res.status_code in (401, 422)
    assert res.json().get("detail") != "This is a read-only preview. Changes are turned off."


def test_writes_allowed_when_not_read_only(tmp_path: Path) -> None:
    client = _client(tmp_path, read_only=False)
    res = client.post("/api/requests")
    assert res.status_code != 403 or res.json().get("detail") != "This is a read-only preview. Changes are turned off."


def test_config_reads_READ_ONLY_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("READ_ONLY", raising=False)
    assert Config.from_env().read_only is False

    monkeypatch.setenv("READ_ONLY", "1")
    assert Config.from_env().read_only is True
