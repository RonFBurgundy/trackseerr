"""Tests for import_fingerprint (3-way mode), import_link_musicbrainz, and migration v117."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from trackseerr.api.app import create_app
from trackseerr.api.dependencies import get_config, get_db
from trackseerr.auth import create_session_token, get_or_create_secret_key
from trackseerr.config import Config
from trackseerr.storage import SCHEMA_VERSION, Database


@pytest.fixture
def test_db(tmp_path: Path):
    db = Database(str(tmp_path / "settings.db"))
    yield db
    db.close()


@pytest.fixture
def test_config(tmp_path: Path):
    return Config(plex_url="http://127.0.0.1:32400", plex_token="t", data_dir=str(tmp_path))


def _admin_headers(db: Database, config: Config) -> dict[str, str]:
    admin = db.upsert_user("admin-1", "admin_user", "admin@example.com", is_admin=True)
    secret = get_or_create_secret_key(data_dir=config.data_dir)
    token = create_session_token(user_id=admin["id"], username="admin_user", is_admin=True, secret_key=secret)
    db.create_session(token, admin["id"], {"auth": "test"})
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def client(test_db: Database, test_config: Config):
    app = create_app(db=test_db, config=test_config)
    app.dependency_overrides[get_db] = lambda: test_db
    app.dependency_overrides[get_config] = lambda: test_config
    return TestClient(app)


def test_default_is_all(test_db: Database) -> None:
    assert SCHEMA_VERSION >= 117
    settings = test_db.get_media_management_settings()
    assert settings["import_fingerprint"] == "all"


def test_link_musicbrainz_default_on_and_round_trip(test_db: Database) -> None:
    assert test_db.get_media_management_settings()["import_link_musicbrainz"] is True
    updated = test_db.update_media_management_settings({"import_link_musicbrainz": False})
    assert updated["import_link_musicbrainz"] is False
    assert test_db.get_media_management_settings()["import_link_musicbrainz"] is False
    updated_on = test_db.update_media_management_settings({"import_link_musicbrainz": True})
    assert updated_on["import_link_musicbrainz"] is True


def test_rejects_unknown_mode(test_db: Database) -> None:
    test_db.update_media_management_settings({"import_fingerprint": "unsure"})
    out = test_db.update_media_management_settings({"import_fingerprint": "bogus"})
    assert out["import_fingerprint"] == "unsure"
    assert test_db.get_media_management_settings()["import_fingerprint"] == "unsure"


def test_api_round_trip(client: TestClient, test_db: Database, test_config: Config) -> None:
    headers = _admin_headers(test_db, test_config)
    resp = client.put(
        "/api/settings/media-management",
        json={"import_fingerprint": "unsure", "import_link_musicbrainz": False},
        headers=headers,
    )
    assert resp.status_code == 200
    assert resp.json()["import_fingerprint"] == "unsure"
    assert resp.json()["import_link_musicbrainz"] is False

    got = client.get("/api/settings/media-management", headers=headers).json()["settings"]
    assert got["import_fingerprint"] == "unsure"
    assert got["import_link_musicbrainz"] is False


@pytest.mark.parametrize("old_flag,expected_mode", [(1, "all"), (0, "off")])
def test_migration_v117_maps_old_flag(tmp_path: Path, old_flag: int, expected_mode: str) -> None:
    db_path = tmp_path / f"v116_{old_flag}.db"
    db = Database(str(db_path))
    cur = db.conn.cursor()
    cur.execute("ALTER TABLE media_management_settings DROP COLUMN import_fingerprint")
    cur.execute("ALTER TABLE media_management_settings DROP COLUMN import_link_musicbrainz")
    cur.execute(
        f"ALTER TABLE media_management_settings ADD COLUMN fingerprint_on_weak_match INTEGER NOT NULL DEFAULT {old_flag}"
    )
    cur.execute("DELETE FROM schema_migrations WHERE version >= 117")
    cur.execute("INSERT OR IGNORE INTO schema_migrations (version) VALUES (116)")
    db.conn.commit()
    db.close()

    migrated = Database(str(db_path))
    try:
        cols = {row[1] for row in migrated.conn.execute("PRAGMA table_info(media_management_settings)")}
        assert "fingerprint_on_weak_match" not in cols
        assert "import_fingerprint" in cols
        assert "import_link_musicbrainz" in cols
        settings = migrated.get_media_management_settings()
        assert settings["import_fingerprint"] == expected_mode
        assert settings["import_link_musicbrainz"] is True
    finally:
        migrated.close()
