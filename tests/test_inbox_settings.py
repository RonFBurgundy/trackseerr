"""Tests for inbox folder settings, allowed roots, storage path validation, and API."""

from pathlib import Path

from fastapi.testclient import TestClient

from trackseerr.api.app import create_app
from trackseerr.api.dependencies import get_config, get_db
from trackseerr.auth import create_session_token, get_or_create_secret_key
from trackseerr.config import Config
from trackseerr.download_roots import build_allowed_roots
from trackseerr.recycle_bin import validate_storage_paths
from trackseerr.storage import Database


def test_defaults_empty_inbox_and_auto_import_on(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "defaults.db"))
    try:
        settings = db.get_media_management_settings()
        assert settings["inbox_folder_path"] == ""
        assert settings["inbox_auto_import"] is True
    finally:
        db.close()


def test_update_roundtrip_inbox_settings(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "roundtrip.db"))
    try:
        inbox = str(tmp_path / "inbox")
        updated = db.update_media_management_settings({"inbox_folder_path": inbox, "inbox_auto_import": False})
        assert updated["inbox_folder_path"] == inbox
        assert updated["inbox_auto_import"] is False

        fetched = db.get_media_management_settings()
        assert fetched["inbox_folder_path"] == inbox
        assert fetched["inbox_auto_import"] is False

        re_enabled = db.update_media_management_settings({"inbox_folder_path": "", "inbox_auto_import": True})
        assert re_enabled["inbox_folder_path"] == ""
        assert re_enabled["inbox_auto_import"] is True
    finally:
        db.close()


def test_inbox_is_an_allowed_import_root(tmp_path: Path) -> None:
    lib = tmp_path / "library"
    inbox = tmp_path / "inbox"
    lib.mkdir()
    inbox.mkdir()
    allowed = build_allowed_roots({"root_folder_path": str(lib), "inbox_folder_path": str(inbox)}, [])
    assert inbox.resolve() in allowed.roots
    assert allowed.is_allowed(inbox / "Bandcamp" / "track.flac")


def test_validate_storage_paths_rejects_inbox_inside_library(tmp_path: Path) -> None:
    lib = tmp_path / "library"
    inbox = lib / "inbox"
    errors, _warnings = validate_storage_paths(
        {"root_folder_path": str(lib), "inbox_folder_path": str(inbox)},
        [inbox.resolve()],
    )
    assert any("library folder" in err for err in errors)


def test_validate_storage_paths_rejects_relative_inbox(tmp_path: Path) -> None:
    lib = tmp_path / "library"
    errors, _warnings = validate_storage_paths(
        {"root_folder_path": str(lib), "inbox_folder_path": "relative/inbox"},
        [],
    )
    assert any("absolute" in err for err in errors)


def test_validate_storage_paths_rejects_inbox_equal_to_recycle(tmp_path: Path) -> None:
    lib = tmp_path / "library"
    recycle = tmp_path / "recycle"
    errors, _warnings = validate_storage_paths(
        {"root_folder_path": str(lib), "recycle_bin_path": str(recycle), "inbox_folder_path": str(recycle)},
        [recycle.resolve()],
    )
    assert any("recycle bin or quarantine" in err for err in errors)


def test_validate_storage_paths_accepts_sibling_inbox(tmp_path: Path) -> None:
    lib = tmp_path / "library"
    inbox = tmp_path / "inbox"
    dl = tmp_path / "downloads"
    lib.mkdir()
    inbox.mkdir()
    errors, warnings = validate_storage_paths(
        {"root_folder_path": str(lib), "inbox_folder_path": str(inbox)},
        [dl.resolve()],
    )
    assert errors == []
    assert warnings == []


def test_validate_storage_paths_rejects_inbox_equal_to_client_root(tmp_path: Path) -> None:
    """Regression (#3): inbox equal to a download client root must be rejected."""
    lib = tmp_path / "library"
    dl = tmp_path / "downloads"
    errors, _warnings = validate_storage_paths(
        {"root_folder_path": str(lib), "inbox_folder_path": str(dl)},
        [dl.resolve()],
    )
    assert "Inbox folder must not be a download client folder, or inside or around one" in errors


def test_validate_storage_paths_rejects_library_inside_inbox(tmp_path: Path) -> None:
    inbox = tmp_path / "inbox"
    lib = inbox / "library"
    errors, _warnings = validate_storage_paths(
        {"root_folder_path": str(lib), "inbox_folder_path": str(inbox)}, [inbox.resolve()]
    )
    assert "Inbox folder must not contain the library folder" in errors


def test_validate_storage_paths_rejects_inbox_inside_client_root(tmp_path: Path) -> None:
    lib = tmp_path / "library"
    dl = tmp_path / "downloads"
    other = tmp_path / "other"
    errors, _warnings = validate_storage_paths(
        {"root_folder_path": str(lib), "inbox_folder_path": str(dl / "inbox")}, [dl.resolve(), other.resolve()]
    )
    assert "Inbox folder must not be a download client folder, or inside or around one" in errors


def test_validate_storage_paths_rejects_inbox_equal_to_staging(tmp_path: Path) -> None:
    lib = tmp_path / "library"
    staging = tmp_path / "staging"
    errors, _warnings = validate_storage_paths(
        {"root_folder_path": str(lib), "inbox_folder_path": str(staging), "staging_folder_path": str(staging)}, []
    )
    assert any("extra import folder" in err for err in errors)


def test_api_media_management_inbox_settings(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "api_inbox.db"))
    config = Config(
        plex_url="http://127.0.0.1:32400",
        plex_token="test-plex-token",
        data_dir=str(tmp_path),
    )
    admin = db.upsert_user("admin-1", "admin_user", "admin@plex.tv", is_admin=True)
    secret = get_or_create_secret_key(data_dir=config.data_dir)
    token = create_session_token(
        user_id=admin["id"],
        username=admin["username"],
        is_admin=admin["is_admin"],
        secret_key=secret,
    )
    db.create_session(token, admin["id"], {"auth": "test"})
    admin_headers = {"Authorization": f"Bearer {token}"}

    lib = tmp_path / "library"
    inbox = tmp_path / "inbox"
    lib.mkdir()
    inbox.mkdir()
    db.update_media_management_settings({"root_folder_path": str(lib)})

    app = create_app(db=db, config=config)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_config] = lambda: config
    client = TestClient(app)

    try:
        bad_resp = client.put(
            "/api/settings/media-management",
            json={"inbox_folder_path": str(lib / "inside-inbox")},
            headers=admin_headers,
        )
        assert bad_resp.status_code == 422

        ok_resp = client.put(
            "/api/settings/media-management",
            json={"inbox_folder_path": str(inbox), "inbox_auto_import": False},
            headers=admin_headers,
        )
        assert ok_resp.status_code == 200
        body = ok_resp.json()
        assert body["inbox_folder_path"] == str(inbox)
        assert body["inbox_auto_import"] is False

        get_resp = client.get("/api/settings/media-management", headers=admin_headers)
        assert get_resp.status_code == 200
        settings = get_resp.json()["settings"]
        assert settings["inbox_folder_path"] == str(inbox)
        assert settings["inbox_auto_import"] is False

        from unittest.mock import patch
        from trackseerr.download_roots import build_allowed_roots

        dl_dir = tmp_path / "dl-complete"
        dl_dir.mkdir()
        fake_cfg = {"id": "c1", "name": "qBit", "driver_type": "qbittorrent", "enabled": True, "extra_settings": {"remote_path_mappings": [{"remote_path": "/r", "local_path": str(dl_dir)}]}}
        with patch.object(db, "list_download_clients", return_value=[fake_cfg]):
            eq_resp = client.put(
                "/api/settings/media-management",
                json={"inbox_folder_path": str(dl_dir)},
                headers=admin_headers,
            )
        assert eq_resp.status_code == 422
        assert "download client folder" in eq_resp.json()["detail"]
        assert build_allowed_roots({"inbox_folder_path": str(inbox)}, [], include_inbox=False).roots == []
    finally:
        db.close()
