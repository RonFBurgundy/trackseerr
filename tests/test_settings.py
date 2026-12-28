"""Unit and integration tests for Media Management settings, permissions, and live preview API."""

import pytest
from unittest.mock import MagicMock, patch
from fastapi.testclient import TestClient

from trackseerr.api.app import create_app
from trackseerr.api.dependencies import get_config, get_db
from trackseerr.auth import create_session_token, get_or_create_secret_key
from trackseerr.config import Config
from trackseerr.security import mask_secret
from trackseerr.storage import Database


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
        plex_url="http://127.0.0.1:32400",
        plex_token="test-plex-token",
        data_dir=str(tmp_path),
    )


@pytest.fixture
def seeded_users(test_db):
    """Seeds admin and regular users into test DB."""
    admin = test_db.upsert_user("admin-1", "admin_user", "admin@plex.tv", is_admin=True)
    alice = test_db.upsert_user("user-alice", "alice", "alice@plex.tv", is_admin=False)
    return {"admin": admin, "alice": alice}


@pytest.fixture
def app_and_client(test_db, test_config):
    """Creates a FastAPI test client with injected test database and config."""
    app = create_app(db=test_db, config=test_config)
    app.dependency_overrides[get_db] = lambda: test_db
    app.dependency_overrides[get_config] = lambda: test_config

    client = TestClient(app)
    return app, client


def _auth_headers(user: dict, test_db: Database, config: Config) -> dict[str, str]:
    """Generates an authenticated Bearer header for a given user."""
    secret = get_or_create_secret_key(data_dir=config.data_dir)
    token = create_session_token(
        user_id=user["id"],
        username=user["username"],
        is_admin=user["is_admin"],
        secret_key=secret,
    )
    test_db.create_session(token, user["id"], {"auth": "test"})
    return {"Authorization": f"Bearer {token}"}


class TestMediaManagementStorage:
    """Validates DB migration v7 and CRUD operations."""

    def test_default_settings_initialized(self, test_db):
        from trackseerr.naming import PRESETS

        settings = test_db.get_media_management_settings()
        preset = PRESETS["Trackseerr"]
        for key in (
            "artist_folder_format",
            "standard_track_format",
            "multi_disc_track_format",
            "compilation_track_format",
            "colon_replacement_format",
            "replace_illegal_characters",
        ):
            assert settings[key] == preset[key], key
        assert settings["root_folder_path"] == "/data/media/music"
        assert "clean_artist_names" not in settings

    def test_update_settings_partial_and_full(self, test_db):
        updated = test_db.update_media_management_settings({
            "artist_folder_format": "{Artist CleanName}",
            "colon_replacement_format": "_",
        })
        assert updated["artist_folder_format"] == "{Artist CleanName}"
        assert updated["colon_replacement_format"] == "_"
        # Unchanged fields remain intact
        assert updated["root_folder_path"] == "/data/media/music"

        # Verify persistence on subsequent fetch
        fetched = test_db.get_media_management_settings()
        assert fetched["artist_folder_format"] == "{Artist CleanName}"

    def test_migration_v9(self, test_db):
        cursor = test_db.conn.cursor()
        cursor.execute("PRAGMA table_info(media_management_settings)")
        cols = {row[1]: row for row in cursor.fetchall()}
        assert "staging_folder_path" in cols
        assert "import_mode" in cols

        mm = test_db.get_media_management_settings()
        assert mm["staging_folder_path"] == ""  # fresh installs have no extra import folder
        assert mm["import_mode"] == "move"

        cursor.execute("SELECT * FROM lidarr_settings WHERE id = 1")
        row = dict(cursor.fetchone())
        assert row["auto_search"] == 1
        assert float(row["trickle_rate_seconds"]) == 3.0
        assert row["trickle_batch_size"] == 25
        assert row["auto_trickle"] == 0
        assert row["auto_trickle_interval_minutes"] == 30

    def test_get_and_update_lidarr_settings(self, test_db):
        defaults = test_db.get_lidarr_settings()
        assert defaults["auto_search"] is True
        assert defaults["auto_trickle"] is False
        assert defaults["trickle_rate_seconds"] == 3.0
        assert defaults["trickle_batch_size"] == 25
        assert defaults["auto_trickle_interval_minutes"] == 30
        assert defaults["url"] is None
        assert defaults["api_key"] is None

        updated = test_db.update_lidarr_settings({
            "url": "http://lidarr:8686",
            "api_key": "my-secret-key-123",
            "auto_search": False,
            "trickle_rate_seconds": 5.0,
            "trickle_batch_size": 10,
            "auto_trickle": True,
            "auto_trickle_interval_minutes": 60,
        })
        assert updated["url"] == "http://lidarr:8686"
        assert updated["api_key"] == "my-secret-key-123"
        assert updated["auto_search"] is False
        assert updated["trickle_rate_seconds"] == 5.0
        assert updated["trickle_batch_size"] == 10
        assert updated["auto_trickle"] is True
        assert updated["auto_trickle_interval_minutes"] == 60

        fetched = test_db.get_lidarr_settings()
        assert fetched["url"] == "http://lidarr:8686"
        assert fetched["api_key"] == "my-secret-key-123"


class TestMediaManagementAPI:
    """Validates API endpoints, permission checks, and live preview rendering."""

    def test_unauthenticated_access_rejected(self, app_and_client):
        _, client = app_and_client
        resp = client.get("/api/settings/media-management")
        assert resp.status_code == 401

        resp_preview = client.post("/api/settings/media-management/preview", json={})
        assert resp_preview.status_code == 401

    def test_regular_user_cannot_get_settings_forbidden(self, app_and_client, test_db, test_config, seeded_users):
        _, client = app_and_client
        headers = _auth_headers(seeded_users["alice"], test_db, test_config)
        resp = client.get("/api/settings/media-management", headers=headers)
        assert resp.status_code == 403

    def test_admin_can_get_settings_and_presets(self, app_and_client, test_db, test_config, seeded_users):
        _, client = app_and_client
        admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)

        resp = client.get("/api/settings/media-management", headers=admin_headers)
        assert resp.status_code == 200
        data = resp.json()

        assert "settings" in data
        assert data["settings"]["artist_folder_format"] == "{Artist Name}"
        assert "presets" in data
        assert "Lidarr Default" in data["presets"]
        assert "Clean Minimal" in data["presets"]
        assert "Audiophile / Detailed" in data["presets"]

    def test_non_admin_cannot_update_settings_forbidden(self, app_and_client, test_db, test_config, seeded_users):
        _, client = app_and_client
        headers = _auth_headers(seeded_users["alice"], test_db, test_config)

        payload = {"artist_folder_format": "{Artist CleanName}"}
        resp = client.post("/api/settings/media-management", json=payload, headers=headers)
        assert resp.status_code == 403
        assert "Administrator access required" in resp.json()["detail"]

    def test_admin_can_update_settings(self, app_and_client, test_db, test_config, seeded_users):
        _, client = app_and_client
        admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)

        payload = {
            "root_folder_path": "/data/music",
            "colon_replacement_format": "_",
            "replace_illegal_characters": False,
            "rename_artist_folders": True,
        }
        resp = client.post("/api/settings/media-management", json=payload, headers=admin_headers)
        assert resp.status_code == 200
        data = resp.json()
        assert data["root_folder_path"] == "/data/music"
        assert data["colon_replacement_format"] == "_"
        assert data["replace_illegal_characters"] is False
        assert data["rename_artist_folders"] is True

        # Verify DB persisted
        db_settings = test_db.get_media_management_settings()
        assert db_settings["replace_illegal_characters"] is False
        assert db_settings["rename_artist_folders"] is True
        refetched = client.get("/api/settings/media-management", headers=admin_headers).json()
        assert refetched["settings"]["replace_illegal_characters"] is False
        assert db_settings["root_folder_path"] == "/data/music"

    def test_live_preview_renders_valid_paths(self, app_and_client, test_db, test_config, seeded_users):
        _, client = app_and_client
        alice_headers = _auth_headers(seeded_users["alice"], test_db, test_config)
        assert client.post("/api/settings/media-management/preview", json={}, headers=alice_headers).status_code == 403
        headers = _auth_headers(seeded_users["admin"], test_db, test_config)

        resp = client.post("/api/settings/media-management/preview", json={}, headers=headers)
        assert resp.status_code == 200
        data = resp.json()
        assert "previews" in data
        assert len(data["previews"]) == 4

        previews_by_id = {p["id"]: p for p in data["previews"]}

        # 1. Standard single disc
        std = previews_by_id["standard"]
        assert std["name"] == "Standard Single-Disc Track"
        assert std["output_path"] == "/data/media/music/Pink Floyd/The Dark Side of the Moon (1973)/01 - Speak to Me.flac"

        # 2. Multi-disc track
        multi = previews_by_id["multi_disc"]
        assert multi["name"] == "Multi-Disc Track (Disc 2)"
        assert multi["output_path"] == "/data/media/music/The Beatles/The Beatles (White Album) (1968)/Disc 02/01 - Revolution 1.flac"

        # 3. Compilation track
        comp = previews_by_id["compilation"]
        assert comp["name"] == "Compilation / Various Artists Track"
        assert (
            comp["output_path"]
            == "/data/media/music/Various Artists/Wayne's World - Music from the Motion Picture - [Soundtrack] (1992)/01 - Queen - Bohemian Rhapsody (feat. Wayne).mp3"
        )

    def test_put_va_naming_settings_round_trip(self, app_and_client, test_db, test_config, seeded_users):
        _, client = app_and_client
        admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)

        payload = {
            "remix_credit": "as_credited",
            "featured_artists": "in_artist",
            "compilation_artist_folder": "Compilations",
        }
        resp = client.put("/api/settings/media-management", json=payload, headers=admin_headers)
        assert resp.status_code == 200
        data = resp.json()
        assert data["remix_credit"] == "as_credited"
        assert data["featured_artists"] == "in_artist"
        assert data["compilation_artist_folder"] == "Compilations"

        # Verify DB directly and via GET
        db_settings = test_db.get_media_management_settings()
        assert db_settings["remix_credit"] == "as_credited"
        assert db_settings["featured_artists"] == "in_artist"
        assert db_settings["compilation_artist_folder"] == "Compilations"

        get_resp = client.get("/api/settings/media-management", headers=admin_headers)
        assert get_resp.status_code == 200
        get_data = get_resp.json()["settings"]
        assert get_data["remix_credit"] == "as_credited"
        assert get_data["featured_artists"] == "in_artist"
        assert get_data["compilation_artist_folder"] == "Compilations"

    def test_put_tag_settings_round_trip(self, app_and_client, test_db, test_config, seeded_users):
        _, client = app_and_client
        admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)

        payload = {
            "tag_date_source": "edition",
            "id3_version": "2.3",
            "tag_genre": "top3",
            "tag_sort_names": True,
            "tag_featured_artists": "primary_only",
            "self_heal_retag": False,
        }
        resp = client.put("/api/settings/media-management", json=payload, headers=admin_headers)
        assert resp.status_code == 200
        data = resp.json()
        for key, value in payload.items():
            assert data[key] == value

        db_settings = test_db.get_media_management_settings()
        for key, value in payload.items():
            assert db_settings[key] == value

        get_resp = client.get("/api/settings/media-management", headers=admin_headers)
        assert get_resp.status_code == 200
        get_data = get_resp.json()["settings"]
        for key, value in payload.items():
            assert get_data[key] == value

    def test_put_tag_settings_rejects_invalid(self, app_and_client, test_db, test_config, seeded_users):
        _, client = app_and_client
        admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)

        invalid_cases = [
            ("tag_date_source", "x", "original"),
            ("id3_version", "2.2", "2.4"),
            ("tag_genre", "all", "off"),
            ("tag_featured_artists", "x", "same_as_files"),
        ]
        for key, bad_value, expected_default in invalid_cases:
            resp = client.put("/api/settings/media-management", json={key: bad_value}, headers=admin_headers)
            assert resp.status_code in (400, 422)
            assert test_db.get_media_management_settings()[key] == expected_default

    def test_put_mb_mirror_url_org_stores_cc(self, app_and_client, test_db, test_config, seeded_users):
        _, client = app_and_client
        admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)

        resp = client.put(
            "/api/settings/media-management",
            json={"mb_mirror_url": "https://api.brainzmash.org"},
            headers=admin_headers,
        )
        assert resp.status_code == 200
        assert resp.json()["mb_mirror_url"] == "https://api.brainzmash.cc"
        assert test_db.get_media_management_settings()["mb_mirror_url"] == "https://api.brainzmash.cc"

    def test_save_mb_mirror_url_with_ws2_is_stored_without_it(self, app_and_client, test_db, test_config, seeded_users):
        _, client = app_and_client
        admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)

        resp = client.put(
            "/api/settings/media-management",
            json={"mb_mirror_url": "http://192.168.1.5:5000/ws/2"},
            headers=admin_headers,
        )
        assert resp.status_code == 200
        assert resp.json()["mb_mirror_url"] == "http://192.168.1.5:5000"
        assert test_db.get_media_management_settings()["mb_mirror_url"] == "http://192.168.1.5:5000"

    def test_put_invalid_remix_credit_returns_4xx(self, app_and_client, test_db, test_config, seeded_users):
        _, client = app_and_client
        admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)

        resp = client.put("/api/settings/media-management", json={"remix_credit": "invalid_mode"}, headers=admin_headers)
        assert resp.status_code in (400, 422)

    def test_put_invalid_compilation_artist_folder_with_separator_returns_4xx(
        self, app_and_client, test_db, test_config, seeded_users
    ):
        _, client = app_and_client
        admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)

        resp = client.put(
            "/api/settings/media-management", json={"compilation_artist_folder": "Comp/ilations"}, headers=admin_headers
        )
        assert resp.status_code in (400, 422)

        resp_bs = client.put(
            "/api/settings/media-management", json={"compilation_artist_folder": "Comp\\ilations"}, headers=admin_headers
        )
        assert resp_bs.status_code in (400, 422)

    def test_live_preview_with_custom_template_overrides(self, app_and_client, test_db, test_config, seeded_users):
        _, client = app_and_client
        headers = _auth_headers(seeded_users["admin"], test_db, test_config)

        custom_override = {
            "root_folder_path": "/library",
            "standard_track_format": "{Album Title} ({Release Year})/{track:0} {Track Title}",
        }
        resp = client.post("/api/settings/media-management/preview", json=custom_override, headers=headers)
        assert resp.status_code == 200
        data = resp.json()
        previews_by_id = {p["id"]: p for p in data["previews"]}

        std = previews_by_id["standard"]
        assert std["output_path"] == "/library/Pink Floyd/The Dark Side of the Moon (1973)/1 Speak to Me.flac"

    def test_update_media_management_staging_and_import_mode(self, app_and_client, test_db, test_config, seeded_users):
        _, client = app_and_client
        admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)

        payload = {
            "staging_folder_path": "/data/downloads/completed",
            "import_mode": "hardlink",
        }
        resp = client.post("/api/settings/media-management", json=payload, headers=admin_headers)
        assert resp.status_code == 200
        data = resp.json()
        assert data["staging_folder_path"] == "/data/downloads/completed"
        assert data["import_mode"] == "hardlink"

        # Verify DB persisted
        db_settings = test_db.get_media_management_settings()
        assert db_settings["staging_folder_path"] == "/data/downloads/completed"
        assert db_settings["import_mode"] == "hardlink"

    def test_fresh_get_reports_empty_staging_and_save_empty_is_accepted(
        self, app_and_client, test_db, test_config, seeded_users
    ):
        _, client = app_and_client
        headers = _auth_headers(seeded_users["admin"], test_db, test_config)
        resp = client.get("/api/settings/media-management", headers=headers)
        assert resp.status_code == 200
        assert resp.json()["settings"]["staging_folder_path"] == ""

        client.post("/api/settings/media-management", json={"staging_folder_path": "/data/x"}, headers=headers)
        resp = client.post("/api/settings/media-management", json={"staging_folder_path": ""}, headers=headers)
        assert resp.status_code == 200
        assert resp.json()["staging_folder_path"] == ""
        assert test_db.get_media_management_settings()["staging_folder_path"] == ""

    def test_update_media_management_library_mode(self, app_and_client, test_db, test_config, seeded_users):
        _, client = app_and_client
        admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)

        # 1. Default should be 'native'
        resp = client.get("/api/settings/media-management", headers=admin_headers)
        assert resp.status_code == 200
        assert resp.json()["settings"]["library_mode"] == "native"

        # 2. The media-management PUT can no longer change the mode (PUT /api/settings/library-manager does)
        payload = {"library_mode": "lidarr", "import_mode": "hardlink"}
        resp_up = client.post("/api/settings/media-management", json=payload, headers=admin_headers)
        assert resp_up.status_code == 200
        assert resp_up.json()["library_mode"] == "native"
        assert resp_up.json()["import_mode"] == "hardlink"

        # 3. Verify DB kept native
        db_settings = test_db.get_media_management_settings()
        assert db_settings["library_mode"] == "native"


class TestLidarrSettingsAPI:
    """Validates Lidarr settings API endpoints, auth checks, secret masking, and test connection."""

    def test_unauthenticated_access_rejected(self, app_and_client):
        _, client = app_and_client
        resp = client.get("/api/settings/lidarr")
        assert resp.status_code == 401

        resp_post = client.post("/api/settings/lidarr", json={})
        assert resp_post.status_code == 401

        resp_test = client.post("/api/settings/lidarr/test", json={"url": "http://127.0.0.1:8686", "api_key": "test"})
        assert resp_test.status_code == 401

    def test_regular_user_forbidden(self, app_and_client, test_db, test_config, seeded_users):
        _, client = app_and_client
        alice_headers = _auth_headers(seeded_users["alice"], test_db, test_config)

        assert client.get("/api/settings/lidarr", headers=alice_headers).status_code == 403
        assert client.post("/api/settings/lidarr", json={}, headers=alice_headers).status_code == 403
        assert client.post(
            "/api/settings/lidarr/test",
            json={"url": "http://127.0.0.1:8686", "api_key": "test"},
            headers=alice_headers,
        ).status_code == 403

    def test_get_lidarr_settings_masked_api_key(self, app_and_client, test_db, test_config, seeded_users):
        _, client = app_and_client
        admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)
        test_db.update_lidarr_settings({"url": "http://lidarr:8686", "api_key": "supersecretkey12345"})

        resp = client.get("/api/settings/lidarr", headers=admin_headers)
        assert resp.status_code == 200
        data = resp.json()
        assert data["url"] == "http://lidarr:8686"
        assert data["api_key"] != "supersecretkey12345"
        assert "••••" in data["api_key"]

    def test_post_lidarr_settings_preserves_masked_key(self, app_and_client, test_db, test_config, seeded_users):
        _, client = app_and_client
        admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)

        # 1. First save raw key and settings
        payload1 = {
            "url": "http://lidarr:8686",
            "api_key": "original-secret-api-key-999",
            "auto_search": True,
            "trickle_rate_seconds": 2.5,
            "trickle_batch_size": 30,
            "auto_trickle": True,
            "auto_trickle_interval_minutes": 15,
        }
        resp1 = client.post("/api/settings/lidarr", json=payload1, headers=admin_headers)
        assert resp1.status_code == 200
        data1 = resp1.json()
        assert data1["auto_search"] is True
        assert data1["trickle_rate_seconds"] == 2.5
        assert data1["trickle_batch_size"] == 30
        assert data1["auto_trickle"] is True
        assert data1["auto_trickle_interval_minutes"] == 15
        assert "••••" in data1["api_key"]

        # 2. Resend masked key with updated pacing
        masked_key = data1["api_key"]
        payload2 = {
            "api_key": masked_key,
            "auto_search": False,
            "trickle_rate_seconds": 4.0,
        }
        resp2 = client.post("/api/settings/lidarr", json=payload2, headers=admin_headers)
        assert resp2.status_code == 200
        data2 = resp2.json()
        assert data2["auto_search"] is False
        assert data2["trickle_rate_seconds"] == 4.0

        # Verify raw secret persisted unchanged in database
        db_settings = test_db.get_lidarr_settings()
        assert db_settings["api_key"] == "original-secret-api-key-999"
        assert db_settings["auto_search"] is False
        assert db_settings["trickle_rate_seconds"] == 4.0

    def test_post_lidarr_test_connection_mock(self, app_and_client, test_db, test_config, seeded_users):
        _, client = app_and_client
        admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)

        with patch("trackseerr.api.routes.settings.LidarrClient") as mock_client_cls:
            mock_inst = MagicMock()
            mock_inst.test_connection.return_value = {"online": True, "version": "2.8.2.4233", "error": None}
            mock_client_cls.return_value = mock_inst

            resp = client.post(
                "/api/settings/lidarr/test",
                json={"url": "http://192.168.1.50:8686", "api_key": "test-key-abc"},
                headers=admin_headers,
            )
            assert resp.status_code == 200
            data = resp.json()
            assert data["online"] is True
            assert data["version"] == "2.8.2.4233"
            assert data["error"] is None

    def test_post_lidarr_test_connection_reuses_db_key_when_masked(self, app_and_client, test_db, test_config, seeded_users):
        _, client = app_and_client
        admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)
        test_db.update_lidarr_settings({"url": "http://192.168.1.50:8686", "api_key": "saved-database-secret"})

        with patch("trackseerr.api.routes.settings.LidarrClient") as mock_client_cls:
            mock_inst = MagicMock()
            mock_inst.test_connection.return_value = {"online": True, "version": "2.8.2"}
            mock_client_cls.return_value = mock_inst

            resp = client.post(
                "/api/settings/lidarr/test",
                json={"url": "http://192.168.1.50:8686", "api_key": mask_secret("saved-database-secret")},
                headers=admin_headers,
            )
            assert resp.status_code == 200
            mock_client_cls.assert_called_once_with(base_url="http://192.168.1.50:8686", api_key="saved-database-secret")

    def test_lidarr_test_never_sends_saved_key_to_a_new_url(self, app_and_client, test_db, test_config, seeded_users):
        _, client = app_and_client
        h = _auth_headers(seeded_users["admin"], test_db, test_config)
        test_db.update_lidarr_settings({"url": "http://192.168.1.50:8686", "api_key": "saved-database-secret"})
        with patch("trackseerr.api.routes.settings.LidarrClient") as cls:
            cls.return_value.test_connection.return_value = {"online": True, "version": "1"}
            for key in ("", mask_secret("saved-database-secret")):
                r = client.post("/api/settings/lidarr/test", json={"url": "http://192.168.1.99:8686", "api_key": key}, headers=h)
                assert r.status_code in (200, 400)
            assert all(c.kwargs["api_key"] != "saved-database-secret" for c in cls.call_args_list)
            r = client.post(
                "/api/settings/lidarr/test",
                json={"url": "http://192.168.1.99:8686", "api_key": mask_secret("saved-database-secret")},
                headers=h,
            )
            assert r.status_code == 400

    def test_lidarr_update_exact_mask_kept_edited_mask_rejected(self, app_and_client, test_db, test_config, seeded_users):
        _, client = app_and_client
        h = _auth_headers(seeded_users["admin"], test_db, test_config)
        test_db.update_lidarr_settings({"url": "http://192.168.1.50:8686", "api_key": "saved-database-secret"})
        masked = mask_secret("saved-database-secret")
        r = client.post("/api/settings/lidarr", json={"api_key": masked}, headers=h)
        assert r.status_code == 200, r.text
        assert test_db.get_lidarr_settings()["api_key"] == "saved-database-secret"
        r = client.post("/api/settings/lidarr", json={"api_key": "x" + masked}, headers=h)
        assert r.status_code == 400
        assert test_db.get_lidarr_settings()["api_key"] == "saved-database-secret"
        r = client.post("/api/settings/lidarr", json={"api_key": "brand-new-key"}, headers=h)
        assert r.status_code == 200
        assert test_db.get_lidarr_settings()["api_key"] == "brand-new-key"

    def test_acoustid_key_exact_mask_kept_edited_mask_rejected(self, app_and_client, test_db, test_config, seeded_users):
        _, client = app_and_client
        h = _auth_headers(seeded_users["admin"], test_db, test_config)
        test_db.update_media_management_settings({"acoustid_api_key": "acoustid-secret-1234"})
        masked = mask_secret("acoustid-secret-1234")
        r = client.put("/api/settings/media-management", json={"acoustid_api_key": masked}, headers=h)
        assert r.status_code == 200, r.text
        assert test_db.get_media_management_settings()["acoustid_api_key"] == "acoustid-secret-1234"
        r = client.put("/api/settings/media-management", json={"acoustid_api_key": "x" + masked}, headers=h)
        assert r.status_code == 400
        assert test_db.get_media_management_settings()["acoustid_api_key"] == "acoustid-secret-1234"

    @pytest.mark.parametrize("key", ["ticketmaster_api_key", "seatgeek_client_id", "edmtrain_api_key"])
    def test_concert_provider_keys_masked_and_preserved(self, app_and_client, test_db, test_config, seeded_users, key):
        _, client = app_and_client
        h = _auth_headers(seeded_users["admin"], test_db, test_config)
        r = client.put("/api/settings/media-management", json={key: "provider-secret-9876"}, headers=h)
        assert r.status_code == 200, r.text
        assert test_db.get_media_management_settings()[key] == "provider-secret-9876"
        masked = mask_secret("provider-secret-9876")
        get_res = client.get("/api/settings/media-management", headers=h)
        assert get_res.json()["settings"][key] == masked
        r = client.put("/api/settings/media-management", json={key: masked}, headers=h)
        assert r.status_code == 200, r.text
        assert test_db.get_media_management_settings()[key] == "provider-secret-9876"
        r = client.put("/api/settings/media-management", json={key: "x" + masked}, headers=h)
        assert r.status_code == 400
        assert test_db.get_media_management_settings()[key] == "provider-secret-9876"
        r = client.put("/api/settings/media-management", json={key: ""}, headers=h)
        assert r.status_code == 200
        assert test_db.get_media_management_settings()[key] is None

    def test_acoustid_user_key_exact_mask_kept_edited_mask_rejected(self, app_and_client, test_db, test_config, seeded_users):
        _, client = app_and_client
        h = _auth_headers(seeded_users["admin"], test_db, test_config)
        test_db.update_media_management_settings({"acoustid_user_key": "acoustid-user-key-5678"})

        # Masked on read
        get_res = client.get("/api/settings/media-management", headers=h)
        assert get_res.status_code == 200
        masked = mask_secret("acoustid-user-key-5678")
        assert get_res.json()["settings"]["acoustid_user_key"] == masked

        # Exact mask kept
        r = client.put("/api/settings/media-management", json={"acoustid_user_key": masked}, headers=h)
        assert r.status_code == 200, r.text
        assert test_db.get_media_management_settings()["acoustid_user_key"] == "acoustid-user-key-5678"

        # Edited mask rejected with 400
        r = client.put("/api/settings/media-management", json={"acoustid_user_key": "x" + masked}, headers=h)
        assert r.status_code == 400
        assert test_db.get_media_management_settings()["acoustid_user_key"] == "acoustid-user-key-5678"

        # Empty clears
        r = client.put("/api/settings/media-management", json={"acoustid_user_key": ""}, headers=h)
        assert r.status_code == 200
        assert test_db.get_media_management_settings()["acoustid_user_key"] is None


class TestGeneralSettingsAPI:
    """Tests for GET /api/settings/general and POST /api/settings/general."""

    def test_get_general_settings_rbac(self, app_and_client, test_db, test_config, seeded_users):
        _, client = app_and_client

        # Unauthenticated request
        resp_unauth = client.get("/api/settings/general")
        assert resp_unauth.status_code in (401, 403)

        # Non-admin request
        alice_headers = _auth_headers(seeded_users["alice"], test_db, test_config)
        resp_non_admin = client.get("/api/settings/general", headers=alice_headers)
        assert resp_non_admin.status_code == 403

        # Admin request
        admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)
        resp_admin = client.get("/api/settings/general", headers=admin_headers)
        assert resp_admin.status_code == 200
        data = resp_admin.json()
        assert "application_url" in data
        assert data["application_url"] == ""

    def test_get_general_settings_env_fallback(self, app_and_client, test_db, test_config, seeded_users, monkeypatch):
        _, client = app_and_client
        admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)

        monkeypatch.setenv("APPLICATION_URL", "https://trackseerr.mydomain.com")
        resp = client.get("/api/settings/general", headers=admin_headers)
        assert resp.status_code == 200
        assert resp.json()["application_url"] == "https://trackseerr.mydomain.com"

    def test_post_general_settings_admin_success(self, app_and_client, test_db, test_config, seeded_users):
        _, client = app_and_client
        admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)

        payload = {"application_url": "https://music.home.arpa"}
        resp = client.post("/api/settings/general", json=payload, headers=admin_headers)
        assert resp.status_code == 200
        data = resp.json()
        assert data["application_url"] == "https://music.home.arpa"
        assert data["updated_at"] is not None

        # Verify DB directly
        db_settings = test_db.get_general_settings()
        assert db_settings["application_url"] == "https://music.home.arpa"

    def test_post_general_settings_strips_trailing_slash(self, app_and_client, test_db, test_config, seeded_users):
        _, client = app_and_client
        admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)

        payload = {"application_url": "https://trackseerr.external.io///"}
        resp = client.post("/api/settings/general", json=payload, headers=admin_headers)
        assert resp.status_code == 200
        assert resp.json()["application_url"] == "https://trackseerr.external.io"

    def test_post_general_settings_invalid_scheme_returns_400(self, app_and_client, test_db, test_config, seeded_users):
        _, client = app_and_client
        admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)

        payload = {"application_url": "ftp://files.example.com"}
        resp = client.post("/api/settings/general", json=payload, headers=admin_headers)
        assert resp.status_code == 400
        assert "http://" in resp.json()["detail"] or "https://" in resp.json()["detail"]

    def test_post_general_settings_clear_url(self, app_and_client, test_db, test_config, seeded_users):
        _, client = app_and_client
        admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)

        test_db.update_general_settings({"application_url": "https://old.domain.com"})
        assert test_db.get_general_settings()["application_url"] == "https://old.domain.com"

        resp = client.post("/api/settings/general", json={"application_url": ""}, headers=admin_headers)
        assert resp.status_code == 200
        assert resp.json()["application_url"] == ""

    def test_post_general_settings_display_timezone_saved(self, app_and_client, test_db, test_config, seeded_users):
        _, client = app_and_client
        admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)

        resp = client.post("/api/settings/general", json={"display_timezone": "  America/Regina  "}, headers=admin_headers)
        assert resp.status_code == 200
        assert resp.json()["display_timezone"] == "America/Regina"
        assert test_db.get_general_settings()["display_timezone"] == "America/Regina"

    def test_post_general_settings_display_timezone_invalid_400(self, app_and_client, test_db, test_config, seeded_users):
        _, client = app_and_client
        admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)

        resp = client.post("/api/settings/general", json={"display_timezone": "Mars/Olympus"}, headers=admin_headers)
        assert resp.status_code == 400
        assert "Unknown time zone" in resp.json()["detail"]

    def test_post_general_settings_display_timezone_clear(self, app_and_client, test_db, test_config, seeded_users):
        _, client = app_and_client
        admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)

        test_db.update_general_settings({"display_timezone": "America/Regina"})
        resp = client.post("/api/settings/general", json={"display_timezone": ""}, headers=admin_headers)
        assert resp.status_code == 200
        assert resp.json()["display_timezone"] == ""
        assert test_db.get_general_settings()["display_timezone"] == ""

    def test_get_general_settings_reports_server_timezone(self, app_and_client, test_db, test_config, seeded_users, monkeypatch):
        _, client = app_and_client
        admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)

        monkeypatch.setenv("TZ", "Europe/London")
        resp = client.get("/api/settings/general", headers=admin_headers)
        assert resp.status_code == 200
        assert resp.json()["server_timezone"] == "Europe/London"


def test_normalize_mb_mirror_url_unparseable_is_kept_and_logged(caplog):
    """Verify that unparseable mirror URLs return unchanged and log a warning."""
    import logging
    from trackseerr.settings_store import _normalize_mb_mirror_url

    invalid_url = "http://[::1"
    with caplog.at_level(logging.WARNING, logger="trackseerr.settings_store"):
        result = _normalize_mb_mirror_url(invalid_url)

    assert result == invalid_url
    assert any("Ignoring unparseable mb_mirror_url 'http://[::1'" in record.message for record in caplog.records)


def test_normalize_mb_mirror_url_strips_ws2_suffix():
    from trackseerr.settings_store import _normalize_mb_mirror_url

    assert _normalize_mb_mirror_url("http://192.168.1.5:5000/ws/2") == "http://192.168.1.5:5000"
    assert _normalize_mb_mirror_url("http://192.168.1.5:5000/ws/2/") == "http://192.168.1.5:5000"
    assert _normalize_mb_mirror_url("http://192.168.1.5:5000/WS/2") == "http://192.168.1.5:5000"
    assert _normalize_mb_mirror_url("https://api.brainzmash.cc/") == "https://api.brainzmash.cc"


def test_musicbrainz_test_endpoint_online(app_and_client, test_db, test_config, seeded_users):
    _, client = app_and_client
    admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    with patch("trackseerr.api.routes.settings.probe_mirror", return_value=(True, None)) as mock_probe:
        resp = client.post(
            "/api/settings/musicbrainz/test",
            json={"url": "http://192.168.1.5:5000/ws/2/"},
            headers=admin_headers,
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["online"] is True
        assert body["error"] is None
        mock_probe.assert_called_once_with("http://192.168.1.5:5000")


def test_musicbrainz_test_endpoint_rejects_metadata_host(app_and_client, test_db, test_config, seeded_users):
    _, client = app_and_client
    admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    with patch("trackseerr.api.routes.settings.probe_mirror") as mock_probe:
        resp = client.post(
            "/api/settings/musicbrainz/test",
            json={"url": "http://169.254.169.254"},
            headers=admin_headers,
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["online"] is False
        assert "prohibited or invalid" in body["error"].lower()
        mock_probe.assert_not_called()


def test_musicbrainz_test_endpoint_requires_admin(app_and_client, test_db, test_config, seeded_users):
    _, client = app_and_client
    alice_headers = _auth_headers(seeded_users["alice"], test_db, test_config)
    resp = client.post(
        "/api/settings/musicbrainz/test",
        json={"url": "http://192.168.1.5:5000"},
        headers=alice_headers,
    )
    assert resp.status_code == 403


def test_mb_mirror_env_overrides_saved_value(monkeypatch, test_db):
    monkeypatch.setenv("MUSICBRAINZ_URL", "http://10.0.0.5:5000/ws/2")
    settings = test_db.get_media_management_settings()
    assert settings["mb_mirror_url"] == "http://10.0.0.5:5000"
    assert settings["mb_mirror_url_from_env"] is True


def test_mb_mirror_env_alias(monkeypatch, test_db):
    monkeypatch.delenv("MUSICBRAINZ_URL", raising=False)
    monkeypatch.setenv("MUSICBRAINZ_MIRROR_URL", "http://10.0.0.6:5000/ws/2/")
    settings = test_db.get_media_management_settings()
    assert settings["mb_mirror_url"] == "http://10.0.0.6:5000"
    assert settings["mb_mirror_url_from_env"] is True


def test_mb_mirror_no_env_uses_saved_value(monkeypatch, test_db):
    monkeypatch.delenv("MUSICBRAINZ_URL", raising=False)
    monkeypatch.delenv("MUSICBRAINZ_MIRROR_URL", raising=False)
    settings = test_db.get_media_management_settings()
    assert settings["mb_mirror_url"] == "https://api.brainzmash.cc"
    assert settings["mb_mirror_url_from_env"] is False


def test_mb_mirror_save_ignored_when_env_set(monkeypatch, app_and_client, test_db, test_config, seeded_users):
    monkeypatch.setenv("MUSICBRAINZ_URL", "http://10.0.0.5:5000")
    _, client = app_and_client
    admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)

    with test_db._lock:
        raw_before = test_db.conn.execute("SELECT mb_mirror_url FROM media_management_settings WHERE id=1").fetchone()[0]

    resp = client.post(
        "/api/settings/media-management",
        json={"mb_mirror_url": "http://other:5000"},
        headers=admin_headers,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["mb_mirror_url"] == "http://10.0.0.5:5000"
    assert body["mb_mirror_url_from_env"] is True

    with test_db._lock:
        raw_after = test_db.conn.execute("SELECT mb_mirror_url FROM media_management_settings WHERE id=1").fetchone()[0]
    assert raw_after == raw_before


def test_shared_enricher_uses_env_mirror(monkeypatch, test_db):
    monkeypatch.setenv("MUSICBRAINZ_URL", "http://10.0.0.5:5000/ws/2")
    from trackseerr.mb_metadata_store import get_shared_enricher, reset_shared_enricher

    reset_shared_enricher()
    try:
        enricher = get_shared_enricher(test_db)
        assert enricher.base_url == "http://10.0.0.5:5000"
    finally:
        reset_shared_enricher()


