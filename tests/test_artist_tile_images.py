"""Tests for library artist tile and detail image URL resolution."""

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import pytest

from trackseerr.api.app import create_app
from trackseerr.api.dependencies import get_config, get_db
from trackseerr.auth import create_session_token, get_or_create_secret_key
from trackseerr.config import Config
from trackseerr.storage import Database


@pytest.fixture
def test_db(tmp_path: Path):
    """Provides an isolated disk-backed Database for testing."""
    db_file = tmp_path / "test_artist_tile_images.db"
    db = Database(str(db_file))
    yield db
    db.close()


@pytest.fixture
def test_config(tmp_path: Path):
    """Provides a test Config pointing data_dir to tmp_path."""
    return Config(
        plex_url="http://127.0.0.1:32400",
        plex_token="test-token",
        data_dir=str(tmp_path),
    )


@pytest.fixture
def seeded_admin(test_db: Database):
    """Seeds an admin user in the test database."""
    return test_db.upsert_user("admin-1", "admin_user", "admin@example.com", is_admin=True)


def _auth_headers(user: dict[str, Any], test_db: Database, config: Config) -> dict[str, str]:
    """Generates an authenticated Bearer Authorization header."""
    secret = get_or_create_secret_key(data_dir=config.data_dir)
    token = create_session_token(
        user_id=user["id"],
        username=user["username"],
        is_admin=user["is_admin"],
        secret_key=secret,
    )
    test_db.create_session(token, user["id"], {"auth": "test"})
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def app_and_client(test_db: Database, test_config: Config):
    """Creates a FastAPI test client with injected test database and config dependencies."""
    app = create_app(db=test_db, config=test_config)
    app.dependency_overrides[get_db] = lambda: test_db
    app.dependency_overrides[get_config] = lambda: test_config
    return app, TestClient(app)


def test_list_uses_proxy_url_without_local_art(
    app_and_client, test_db: Database, test_config: Config, seeded_admin
):
    _, client = app_and_client
    headers = _auth_headers(seeded_admin, test_db, test_config)

    test_db.upsert_library_artist({"id": "art-proxy", "name": "Radiohead"})
    test_db.upsert_library_album({
        "id": "alb-proxy",
        "artist_id": "art-proxy",
        "title": "OK Computer",
        "cover_url": "https://coverartarchive.org/release-group/rg-1/front-500",
    })

    resp = client.get("/api/library/artists", headers=headers)
    assert resp.status_code == 200
    artists = resp.json()
    assert len(artists) == 1
    assert artists[0]["image_url"] == "/api/library/artists/art-proxy/image"


def test_list_uses_versioned_url_with_local_art(
    app_and_client, test_db: Database, test_config: Config, seeded_admin
):
    _, client = app_and_client
    headers = _auth_headers(seeded_admin, test_db, test_config)

    test_db.upsert_library_artist({"id": "art-ver", "name": "Portishead"})
    assert test_db.set_library_art_version("artist", "art-ver", "v123")

    resp = client.get("/api/library/artists", headers=headers)
    assert resp.status_code == 200
    artists = resp.json()
    assert len(artists) == 1
    assert artists[0]["image_url"] == "/api/library/artists/art-ver/image?v=v123"


def test_list_proxy_for_artist_without_any_source(
    app_and_client, test_db: Database, test_config: Config, seeded_admin
):
    _, client = app_and_client
    headers = _auth_headers(seeded_admin, test_db, test_config)

    test_db.upsert_library_artist({"id": "art-empty", "name": "Al Green"})

    resp = client.get("/api/library/artists", headers=headers)
    assert resp.status_code == 200
    artists = resp.json()
    assert len(artists) == 1
    assert artists[0]["image_url"] == "/api/library/artists/art-empty/image"


def test_detail_matches_list_url(
    app_and_client, test_db: Database, test_config: Config, seeded_admin
):
    _, client = app_and_client
    headers = _auth_headers(seeded_admin, test_db, test_config)

    test_db.upsert_library_artist({
        "id": "art-match-1",
        "name": "No Local Art",
        "image_url": "https://example.com/remote.jpg",
    })
    test_db.upsert_library_artist({"id": "art-match-2", "name": "With Local Art"})
    assert test_db.set_library_art_version("artist", "art-match-2", "v999")

    list_resp = client.get("/api/library/artists", headers=headers)
    assert list_resp.status_code == 200
    by_id = {item["id"]: item["image_url"] for item in list_resp.json()}

    for artist_id in ("art-match-1", "art-match-2"):
        detail_resp = client.get(f"/api/library/artists/{artist_id}", headers=headers)
        assert detail_resp.status_code == 200
        assert detail_resp.json()["image_url"] == by_id[artist_id]
