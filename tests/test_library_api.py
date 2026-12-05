"""Comprehensive integration and unit tests for TrackSeerr Native Library Management REST API.

Tests statistics, browsing, monitored toggles, cascading deletion, scanner controls,
Lidarr migration triggers, manual import pipeline, preview/batch renamer, and security traversal defenses.
"""

import json
from pathlib import Path
import struct
from typing import Any
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
import pytest

from trackseerr.api.app import create_app
from trackseerr.api.dependencies import get_config, get_db, get_lidarr_client, get_plex_client
from trackseerr.auth import create_session_token, get_or_create_secret_key
from trackseerr.config import Config
from trackseerr.library_scanner import library_scanner
from trackseerr.lidarr_migration import lidarr_migration_job
from trackseerr.media_servers import refresh_scheduler
from trackseerr.storage import Database


@pytest.fixture(autouse=True)
def _reset_refresh_scheduler():
    refresh_scheduler.reset_for_tests()
    yield
    refresh_scheduler.reset_for_tests()


def _create_minimal_flac(path: Path) -> None:
    """Writes a valid minimal FLAC file stream header recognizable by Mutagen."""
    sr_chan_bps_samples = struct.pack(">BBBBBI", 0x0A, 0xC4, 0x42, 0xF0, 0x00, 44100)
    streaminfo = (
        struct.pack(">HH3s3s", 4096, 4096, b"\x00\x00\x00", b"\x00\x00\x00")
        + sr_chan_bps_samples
        + b"\x00" * 16
    )
    header = b"fLaC\x80\x00\x00\x22" + streaminfo
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(header)


@pytest.fixture
def test_db(tmp_path: Path):
    """Provides an isolated disk-backed Database for testing."""
    db_file = tmp_path / "test_library_api.db"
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
def seeded_users(test_db: Database):
    """Seeds admin and standard non-admin users in the test database."""
    admin = test_db.upsert_user("admin-1", "admin_user", "admin@example.com", is_admin=True)
    alice = test_db.upsert_user("user-alice", "alice", "alice@example.com", is_admin=False)
    return {"admin": admin, "alice": alice}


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

    client = TestClient(app)
    return app, client


# =========================================================================
# 1. Statistics & Browsing Routes
# =========================================================================

def test_library_stats_and_browsing_routes(
    app_and_client, test_db: Database, test_config: Config, seeded_users
):
    _, client = app_and_client
    admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)

    # 1. Seed initial artist, album, track, and file
    art = test_db.upsert_library_artist({
        "id": "art-1",
        "name": "Radiohead",
        "clean_name": "radiohead",
        "monitored": True,
    })
    alb = test_db.upsert_library_album({
        "id": "alb-1",
        "artist_id": "art-1",
        "title": "OK Computer",
        "clean_title": "ok computer",
        "year": 1997,
        "cover_url": "https://example.com/okc.jpg",
        "monitored": True,
    })
    trk = test_db.upsert_library_track({
        "id": "trk-1",
        "album_id": "alb-1",
        "artist_id": "art-1",
        "title": "Airbag",
        "clean_title": "airbag",
        "track_number": 1,
        "disc_number": 1,
        "monitored": True,
    })
    fl = test_db.upsert_library_file({
        "id": "fl-1",
        "track_id": "trk-1",
        "file_path": "/music/Radiohead/OK Computer/01 - Airbag.flac",
        "relative_path": "Radiohead/OK Computer/01 - Airbag.flac",
        "codec": "FLAC",
        "bitrate": 900,
        "quality_name": "FLAC 16bit 44.1kHz",
        "size_bytes": 1048576,
        "cutoff_met": True,
    })

    # Test GET /api/library/stats
    resp_stats = client.get("/api/library/stats", headers=admin_headers)
    assert resp_stats.status_code == 200
    stats = resp_stats.json()
    assert stats["artist_count"] == 1
    assert stats["album_count"] == 1
    assert stats["track_count"] == 1
    assert stats["file_count"] == 1
    assert stats["total_size_bytes"] == 1048576

    # Test GET /api/library/artists
    resp_artists = client.get("/api/library/artists", headers=admin_headers)
    assert resp_artists.status_code == 200
    artists = resp_artists.json()
    assert len(artists) == 1
    assert artists[0]["id"] == "art-1"
    assert artists[0]["name"] == "Radiohead"
    assert artists[0]["album_count"] == 1
    assert artists[0]["track_count"] == 1
    assert artists[0]["image_url"] == "/api/library/artists/art-1/image"

    # Search query
    resp_search = client.get("/api/library/artists?query=Radio", headers=admin_headers)
    assert resp_search.status_code == 200
    assert len(resp_search.json()) == 1

    resp_search_empty = client.get("/api/library/artists?query=Nonexistent", headers=admin_headers)
    assert resp_search_empty.status_code == 200
    assert len(resp_search_empty.json()) == 0

    # Test GET /api/library/artists/{artist_id}
    resp_art = client.get("/api/library/artists/art-1", headers=admin_headers)
    assert resp_art.status_code == 200
    art_detail = resp_art.json()
    assert art_detail["id"] == "art-1"
    assert "albums" in art_detail
    assert len(art_detail["albums"]) == 1
    assert art_detail["albums"][0]["id"] == "alb-1"
    assert all(alb["artist_name"] == art_detail["name"] for alb in art_detail["albums"])
    assert art_detail["image_url"] == "/api/library/artists/art-1/image"

    # Artist 404
    resp_art_404 = client.get("/api/library/artists/unknown-id", headers=admin_headers)
    assert resp_art_404.status_code == 404

    # Test GET /api/library/albums
    resp_albs = client.get("/api/library/albums", headers=admin_headers)
    assert resp_albs.status_code == 200
    albums = resp_albs.json()
    assert len(albums) == 1
    assert albums[0]["id"] == "alb-1"
    assert albums[0]["artist_name"] == "Radiohead"
    assert albums[0]["track_count"] == 1

    # Test GET /api/library/albums/{album_id}
    resp_alb = client.get("/api/library/albums/alb-1", headers=admin_headers)
    assert resp_alb.status_code == 200
    alb_detail = resp_alb.json()
    assert alb_detail["id"] == "alb-1"
    assert "tracks" in alb_detail
    assert len(alb_detail["tracks"]) == 1
    assert alb_detail["tracks"][0]["id"] == "trk-1"
    assert alb_detail["tracks"][0]["file"]["id"] == "fl-1"

    # Album 404
    resp_alb_404 = client.get("/api/library/albums/unknown-id", headers=admin_headers)
    assert resp_alb_404.status_code == 404

    # Test GET /api/library/tracks
    resp_trks = client.get("/api/library/tracks", headers=admin_headers)
    assert resp_trks.status_code == 200
    tracks = resp_trks.json()
    assert len(tracks) == 1
    assert tracks[0]["id"] == "trk-1"
    assert tracks[0]["file"]["id"] == "fl-1"

    # Filter tracks by album_id
    resp_trks_filtered = client.get("/api/library/tracks?album_id=alb-1", headers=admin_headers)
    assert resp_trks_filtered.status_code == 200
    assert len(resp_trks_filtered.json()) == 1

    # Verify artist detail and list both return the unversioned proxy URL when no local art_version exists
    test_db.upsert_library_artist({
        "id": "art-1",
        "name": "Radiohead",
        "metadata_json": {"image_url": "https://example.com/radiohead_artist.jpg"},
    })
    resp_art_meta = client.get("/api/library/artists/art-1", headers=admin_headers)
    assert resp_art_meta.status_code == 200
    assert resp_art_meta.json()["image_url"] == "/api/library/artists/art-1/image"

    resp_artists_meta = client.get("/api/library/artists", headers=admin_headers)
    assert resp_artists_meta.status_code == 200
    assert resp_artists_meta.json()[0]["image_url"] == "/api/library/artists/art-1/image"


# =========================================================================
# 2. Monitored Toggle Endpoints
# =========================================================================

def test_library_monitored_toggle_endpoints(
    app_and_client, test_db: Database, test_config: Config, seeded_users
):
    _, client = app_and_client
    admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)

    test_db.upsert_library_artist({"id": "art-1", "name": "Artist 1", "monitored": True})
    test_db.upsert_library_album({
        "id": "alb-1", "artist_id": "art-1", "title": "Album 1", "album_type": "album", "monitored": True
    })
    test_db.upsert_library_track({
        "id": "trk-1", "album_id": "alb-1", "artist_id": "art-1", "title": "Track 1", "monitored": True
    })

    # 1. Unmonitor artist with cascade_children=True
    resp = client.put(
        "/api/library/artists/art-1/monitored",
        json={"monitored": False, "cascade_children": True},
        headers=admin_headers,
    )
    assert resp.status_code == 200
    assert resp.json()["monitored"] is False
    assert test_db.get_library_album("alb-1")["monitored"] is False
    assert test_db.get_library_track("trk-1")["monitored"] is False

    # 2. Monitor artist with cascade_children=False
    resp = client.put(
        "/api/library/artists/art-1/monitored",
        json={"monitored": True, "cascade_children": False},
        headers=admin_headers,
    )
    assert resp.status_code == 200
    assert resp.json()["monitored"] is True
    # Children remain unmonitored
    assert test_db.get_library_album("alb-1")["monitored"] is False
    assert test_db.get_library_track("trk-1")["monitored"] is False

    # 3. Monitor album with cascade_tracks=True
    resp = client.put(
        "/api/library/albums/alb-1/monitored",
        json={"monitored": True, "cascade_tracks": True},
        headers=admin_headers,
    )
    assert resp.status_code == 200
    assert resp.json()["monitored"] is True
    assert test_db.get_library_track("trk-1")["monitored"] is True

    # 4. Toggle track monitored directly
    resp = client.put(
        "/api/library/tracks/trk-1/monitored",
        json={"monitored": False},
        headers=admin_headers,
    )
    assert resp.status_code == 200
    assert resp.json()["monitored"] is False
    assert test_db.get_library_track("trk-1")["monitored"] is False

    # 5. Presets: "albums", "singles_eps", "none", "all"
    # Seed a single/EP album alb-single with album_type="single" and a child track trk-single
    test_db.upsert_library_album({
        "id": "alb-single",
        "artist_id": "art-1",
        "title": "Single 1",
        "album_type": "single",
        "monitored": True,
    })
    test_db.upsert_library_track({
        "id": "trk-single",
        "album_id": "alb-single",
        "artist_id": "art-1",
        "title": "Single Track 1",
        "monitored": True,
    })

    # Test preset "albums"
    resp_preset_albums = client.put(
        "/api/library/artists/art-1/monitored",
        json={"monitored": True, "monitor_option": "albums"},
        headers=admin_headers,
    )
    assert resp_preset_albums.status_code == 200
    assert resp_preset_albums.json()["monitored"] is True
    assert test_db.get_library_artist("art-1")["monitored"] is True
    # Verify studio album alb-1 is monitored (1), track trk-1 is monitored (1)
    assert test_db.get_library_album("alb-1")["monitored"] is True
    assert test_db.get_library_track("trk-1")["monitored"] is True
    # but alb-single is unmonitored (0) and trk-single is unmonitored (0)
    assert test_db.get_library_album("alb-single")["monitored"] is False
    assert test_db.get_library_track("trk-single")["monitored"] is False

    # Test preset "singles_eps"
    resp_preset_singles = client.put(
        "/api/library/artists/art-1/monitored",
        json={"monitored": True, "monitor_option": "singles_eps"},
        headers=admin_headers,
    )
    assert resp_preset_singles.status_code == 200
    assert resp_preset_singles.json()["monitored"] is True
    assert test_db.get_library_artist("art-1")["monitored"] is True
    # Verify alb-single and trk-single are monitored (1)
    assert test_db.get_library_album("alb-single")["monitored"] is True
    assert test_db.get_library_track("trk-single")["monitored"] is True
    # but alb-1 and trk-1 are unmonitored (0)
    assert test_db.get_library_album("alb-1")["monitored"] is False
    assert test_db.get_library_track("trk-1")["monitored"] is False

    # Test preset "none"
    resp_preset_none = client.put(
        "/api/library/artists/art-1/monitored",
        json={"monitored": False, "monitor_option": "none"},
        headers=admin_headers,
    )
    assert resp_preset_none.status_code == 200
    assert resp_preset_none.json()["monitored"] is False
    # Verify artist, all albums, and all tracks are unmonitored (0)
    assert test_db.get_library_artist("art-1")["monitored"] is False
    assert test_db.get_library_album("alb-1")["monitored"] is False
    assert test_db.get_library_track("trk-1")["monitored"] is False
    assert test_db.get_library_album("alb-single")["monitored"] is False
    assert test_db.get_library_track("trk-single")["monitored"] is False

    # Test preset "all"
    resp_preset_all = client.put(
        "/api/library/artists/art-1/monitored",
        json={"monitored": True, "monitor_option": "all"},
        headers=admin_headers,
    )
    assert resp_preset_all.status_code == 200
    assert resp_preset_all.json()["monitored"] is True
    # Verify artist, all albums, and all tracks are monitored (1)
    assert test_db.get_library_artist("art-1")["monitored"] is True
    assert test_db.get_library_album("alb-1")["monitored"] is True
    assert test_db.get_library_track("trk-1")["monitored"] is True
    assert test_db.get_library_album("alb-single")["monitored"] is True
    assert test_db.get_library_track("trk-single")["monitored"] is True

    # 6. 404 checks
    assert client.put(
        "/api/library/artists/unknown/monitored", json={"monitored": True}, headers=admin_headers
    ).status_code == 404
    assert client.put(
        "/api/library/albums/unknown/monitored", json={"monitored": True}, headers=admin_headers
    ).status_code == 404
    assert client.put(
        "/api/library/tracks/unknown/monitored", json={"monitored": True}, headers=admin_headers
    ).status_code == 404


def test_monitor_track_monitors_album_and_artist_without_cascade(
    app_and_client, test_db: Database, test_config: Config, seeded_users
):
    _, client = app_and_client
    admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)

    test_db.upsert_library_artist({"id": "art-m1", "name": "Artist M1", "monitored": False})
    test_db.upsert_library_album({
        "id": "alb-m1", "artist_id": "art-m1", "title": "Album M1", "album_type": "album", "monitored": False
    })
    test_db.upsert_library_track({
        "id": "trk-m1", "album_id": "alb-m1", "artist_id": "art-m1", "title": "Track M1", "monitored": False
    })
    test_db.upsert_library_track({
        "id": "trk-m2", "album_id": "alb-m1", "artist_id": "art-m1", "title": "Track M2", "monitored": False
    })

    resp = client.put(
        "/api/library/tracks/trk-m1/monitored",
        json={"monitored": True},
        headers=admin_headers,
    )
    assert resp.status_code == 200
    assert resp.json()["monitored"] is True
    assert test_db.get_library_track("trk-m1")["monitored"] is True
    assert test_db.get_library_album("alb-m1")["monitored"] is True
    assert test_db.get_library_artist("art-m1")["monitored"] is True
    assert test_db.get_library_track("trk-m2")["monitored"] is False


def test_unmonitor_track_leaves_album(
    app_and_client, test_db: Database, test_config: Config, seeded_users
):
    _, client = app_and_client
    admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)

    test_db.upsert_library_artist({"id": "art-u1", "name": "Artist U1", "monitored": True})
    test_db.upsert_library_album({
        "id": "alb-u1", "artist_id": "art-u1", "title": "Album U1", "album_type": "album", "monitored": True
    })
    test_db.upsert_library_track({
        "id": "trk-u1", "album_id": "alb-u1", "artist_id": "art-u1", "title": "Track U1", "monitored": True
    })

    resp = client.put(
        "/api/library/tracks/trk-u1/monitored",
        json={"monitored": False},
        headers=admin_headers,
    )
    assert resp.status_code == 200
    assert test_db.get_library_track("trk-u1")["monitored"] is False
    assert test_db.get_library_album("alb-u1")["monitored"] is True
    assert test_db.get_library_artist("art-u1")["monitored"] is True


def test_bulk_monitor_tracks_monitors_albums(
    app_and_client, test_db: Database, test_config: Config, seeded_users
):
    _, client = app_and_client
    admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)

    test_db.upsert_library_artist({"id": "art-b1", "name": "Artist B1", "monitored": False})
    test_db.upsert_library_album({
        "id": "alb-b1", "artist_id": "art-b1", "title": "Album B1", "album_type": "album", "monitored": False
    })
    test_db.upsert_library_track({
        "id": "trk-b1", "album_id": "alb-b1", "artist_id": "art-b1", "title": "Track B1", "monitored": False
    })
    test_db.upsert_library_track({
        "id": "trk-b2", "album_id": "alb-b1", "artist_id": "art-b1", "title": "Track B2", "monitored": False
    })
    test_db.upsert_library_track({
        "id": "trk-b3", "album_id": "alb-b1", "artist_id": "art-b1", "title": "Track B3", "monitored": False
    })

    resp = client.post(
        "/api/library/tracks/bulk-edit",
        json={"track_ids": ["trk-b1", "trk-b2"], "monitored": True},
        headers=admin_headers,
    )
    assert resp.status_code == 200
    assert resp.json()["tracks_updated"] == 2
    assert test_db.get_library_track("trk-b1")["monitored"] is True
    assert test_db.get_library_track("trk-b2")["monitored"] is True
    assert test_db.get_library_album("alb-b1")["monitored"] is True
    assert test_db.get_library_artist("art-b1")["monitored"] is True
    assert test_db.get_library_track("trk-b3")["monitored"] is False


# =========================================================================
# 3. Delete Endpoints (Track, Album, Artist, File)
# =========================================================================

def test_library_delete_endpoints(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    _, client = app_and_client
    admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    test_db.update_media_management_settings(
        {"root_folder_path": str(tmp_path), "recycle_bin_path": str(tmp_path / "bin")}
    )

    # 1. Test DELETE /api/library/tracks/{id} with delete_files=False
    dummy_file = tmp_path / "song.flac"
    _create_minimal_flac(dummy_file)

    test_db.upsert_library_artist({"id": "art-1", "name": "Artist 1"})
    test_db.upsert_library_album({"id": "alb-1", "artist_id": "art-1", "title": "Album 1"})
    test_db.upsert_library_track({"id": "trk-1", "album_id": "alb-1", "artist_id": "art-1", "title": "Track 1"})
    test_db.upsert_library_file({"id": "fl-1", "track_id": "trk-1", "file_path": str(dummy_file)})

    resp_del_trk = client.delete("/api/library/tracks/trk-1?delete_files=false", headers=admin_headers)
    assert resp_del_trk.status_code == 200
    assert resp_del_trk.json() == {"success": True}
    assert test_db.get_library_track("trk-1") is None
    # File remains on disk
    assert dummy_file.exists()

    # 2. Test DELETE /api/library/files/{file_id} with delete_file_from_disk=True
    test_db.upsert_library_track({"id": "trk-2", "album_id": "alb-1", "artist_id": "art-1", "title": "Track 2"})
    test_db.upsert_library_file({"id": "fl-2", "track_id": "trk-2", "file_path": str(dummy_file)})

    resp_del_file = client.delete("/api/library/files/fl-2?delete_file_from_disk=true", headers=admin_headers)
    assert resp_del_file.status_code == 200
    assert resp_del_file.json() == {"success": True}
    assert test_db.get_library_file("fl-2") is None
    assert not dummy_file.exists()
    assert any((tmp_path / "bin").rglob(dummy_file.name))

    # 3. Test DELETE /api/library/albums/{id} with delete_files=True
    dummy_file_album = tmp_path / "album_song.flac"
    _create_minimal_flac(dummy_file_album)

    test_db.upsert_library_track({"id": "trk-3", "album_id": "alb-1", "artist_id": "art-1", "title": "Track 3"})
    test_db.upsert_library_file({"id": "fl-3", "track_id": "trk-3", "file_path": str(dummy_file_album)})

    resp_del_alb = client.delete("/api/library/albums/alb-1?delete_files=true", headers=admin_headers)
    assert resp_del_alb.status_code == 200
    assert resp_del_alb.json() == {"success": True}
    assert test_db.get_library_album("alb-1") is None
    assert not dummy_file_album.exists()
    assert any((tmp_path / "bin").rglob(dummy_file_album.name))

    # 4. Test DELETE /api/library/artists/{id} with delete_files=True
    dummy_file_art = tmp_path / "artist_song.flac"
    _create_minimal_flac(dummy_file_art)

    test_db.upsert_library_album({"id": "alb-2", "artist_id": "art-1", "title": "Album 2"})
    test_db.upsert_library_track({"id": "trk-4", "album_id": "alb-2", "artist_id": "art-1", "title": "Track 4"})
    test_db.upsert_library_file({"id": "fl-4", "track_id": "trk-4", "file_path": str(dummy_file_art)})

    resp_del_art = client.delete("/api/library/artists/art-1?delete_files=true", headers=admin_headers)
    assert resp_del_art.status_code == 200
    assert resp_del_art.json() == {"success": True}
    assert test_db.get_library_artist("art-1") is None
    assert not dummy_file_art.exists()
    assert any((tmp_path / "bin").rglob(dummy_file_art.name))


# =========================================================================
# 4. Scanner and Migration Trigger Routes
# =========================================================================

def test_library_scan_and_migration_trigger_routes(
    app_and_client, test_db: Database, test_config: Config, seeded_users
):
    app, client = app_and_client
    admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    test_db.update_media_management_settings({"root_folder_path": "/music"})

    # 1. Filesystem Scanner Endpoints
    with patch.object(library_scanner, "start_scan", return_value=True) as mock_start, \
         patch.object(library_scanner, "get_status", return_value={"status": "scanning", "is_scanning": True}), \
         patch.object(library_scanner, "cancel_scan", return_value={"status": "cancelled", "is_scanning": False}):

        resp_scan = client.post(
            "/api/library/scan",
            json={"root_folder": "/music", "prune_missing": True},
            headers=admin_headers,
        )
        assert resp_scan.status_code == 200
        data = resp_scan.json()
        assert data["success"] is True
        assert data["status"]["status"] == "scanning"
        mock_start.assert_called_once()

        resp_status = client.get("/api/library/scan/status", headers=admin_headers)
        assert resp_status.status_code == 200
        assert resp_status.json()["status"] == "scanning"

        resp_cancel = client.post("/api/library/scan/cancel", headers=admin_headers)
        assert resp_cancel.status_code == 200
        assert resp_cancel.json()["status"] == "cancelled"

    # 2. Lidarr Migration Endpoints
    # Case A: Lidarr not configured (client is None)
    app.dependency_overrides[get_lidarr_client] = lambda: None
    resp_mig_none = client.post(
        "/api/library/migrate-lidarr",
        json={"auto_switch_mode": True},
        headers=admin_headers,
    )
    assert resp_mig_none.status_code == 400
    assert "not configured" in resp_mig_none.json()["detail"]

    # Case B: Lidarr offline
    mock_lidarr = MagicMock()
    mock_lidarr.test_connection.return_value = {"online": False, "error": "Connection refused"}
    app.dependency_overrides[get_lidarr_client] = lambda: mock_lidarr

    resp_mig_offline = client.post(
        "/api/library/migrate-lidarr",
        json={"auto_switch_mode": True},
        headers=admin_headers,
    )
    assert resp_mig_offline.status_code == 400
    assert "offline" in resp_mig_offline.json()["detail"]

    # Case C: Lidarr online, migration started
    mock_lidarr.test_connection.return_value = {"online": True, "version": "1.0.0"}
    with patch.object(lidarr_migration_job, "start_migration", return_value=True) as mock_mig_start, \
         patch.object(lidarr_migration_job, "get_status", return_value={"status": "running", "is_migrating": True}), \
         patch.object(lidarr_migration_job, "cancel", return_value={"status": "cancelled", "is_migrating": False}):

        resp_mig_ok = client.post(
            "/api/library/migrate-lidarr",
            json={"auto_switch_mode": True},
            headers=admin_headers,
        )
        assert resp_mig_ok.status_code == 200
        assert resp_mig_ok.json()["success"] is True
        assert resp_mig_ok.json()["status"]["status"] == "running"
        mock_mig_start.assert_called_once()

        resp_mig_status = client.get("/api/library/migrate-lidarr/status", headers=admin_headers)
        assert resp_mig_status.status_code == 200
        assert resp_mig_status.json()["status"] == "running"

        resp_mig_cancel = client.post("/api/library/migrate-lidarr/cancel", headers=admin_headers)
        assert resp_mig_cancel.status_code == 200
        assert resp_mig_cancel.json()["status"] == "cancelled"


# =========================================================================
# 5. Manual Import Pipeline (Scan and Commit)
# =========================================================================

def test_manual_import_scan_and_commit(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    app, client = app_and_client
    admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)

    # Setup directories within tmp_path
    music_dir = tmp_path / "music"
    staging_dir = tmp_path / "downloads"
    music_dir.mkdir(parents=True)
    staging_dir.mkdir(parents=True)

    test_db.update_media_management_settings({
        "root_folder_path": str(music_dir),
        "staging_folder_path": str(staging_dir),
        "standard_track_format": "{track:00} - {Track Title}",
        "album_folder_format": "{Album Title} ({Release Year})",
    })

    # Seed target artist, album, track for matching
    art = test_db.upsert_library_artist({"id": "art-10", "name": "Radiohead", "monitored": True})
    alb = test_db.upsert_library_album({
        "id": "alb-10", "artist_id": "art-10", "title": "OK Computer", "year": 1997, "monitored": True
    })
    trk = test_db.upsert_library_track({
        "id": "trk-10", "album_id": "alb-10", "artist_id": "art-10", "title": "Karma Police", "track_number": 6, "monitored": True
    })

    # Create dummy FLAC in staging folder
    test_audio = staging_dir / "06 - Karma Police.flac"
    _create_minimal_flac(test_audio)

    # Mock inspect_audio_file to return matching metadata for the dummy file
    mock_meta = {
        "title": "Karma Police",
        "artist": "Radiohead",
        "album": "OK Computer",
        "album_artist": "Radiohead",
        "year": 1997,
        "track_number": 6,
        "disc_number": 1,
        "codec": "FLAC",
        "bitrate": 950,
        "sample_rate": 44100,
        "bits_per_sample": 16,
        "quality_full": "FLAC 16bit 44.1kHz",
        "file_path": str(test_audio),
        "duration": 261.0,
    }

    mock_plex = MagicMock()
    app.dependency_overrides[get_plex_client] = lambda: mock_plex

    with patch("trackseerr.api.routes.library.manual_import.inspect_audio_file", return_value=mock_meta):
        # 1. Scan staging folder
        resp_scan = client.post(
            "/api/library/manual-import/scan",
            json={"folder_path": str(staging_dir)},
            headers=admin_headers,
        )
        assert resp_scan.status_code == 200
        candidates = resp_scan.json()
        assert len(candidates) == 1
        cand = candidates[0]
        assert cand["filename"] == "06 - Karma Police.flac"
        assert cand["matched_artist_id"] == "art-10"
        assert cand["matched_album_id"] == "alb-10"
        assert cand["matched_track_id"] == "trk-10"
        assert cand["confidence"] == 1.0

        # 2. Commit import item
        commit_payload = {
            "items": [
                {
                    "source_path": str(test_audio),
                    "artist_id": "art-10",
                    "album_id": "alb-10",
                    "track_id": "trk-10",
                    "artist_name": "Radiohead",
                    "album_title": "OK Computer",
                    "track_title": "Karma Police",
                    "track_number": 6,
                    "disc_number": 1,
                    "year": 1997,
                    "mode": "move",
                    "write_tags": False,
                }
            ]
        }

        resp_commit = client.post(
            "/api/library/manual-import/commit",
            json=commit_payload,
            headers=admin_headers,
        )
        assert resp_commit.status_code == 200
        res_data = resp_commit.json()
        assert res_data["imported_count"] == 1
        assert res_data["failed_count"] == 0
        assert len(res_data["results"]) == 1

        result = res_data["results"][0]
        assert result["status"] == "imported"
        dest_path = Path(result["destination_path"])
        assert dest_path.exists()
        assert dest_path.name == "06 - Karma Police.flac"
        assert "Radiohead" in dest_path.parts
        assert "OK Computer (1997)" in dest_path.parts

        # File moved: staging file no longer exists
        assert not test_audio.exists()

        # Database library_files record created
        db_file = test_db.get_library_file_for_track("trk-10")
        assert db_file is not None
        assert db_file["file_path"] == str(dest_path)
        assert db_file["codec"] == "FLAC"

        # Plex refresh triggered
        mock_plex.refresh_music_library.assert_not_called()
        assert refresh_scheduler.flush_now() is True
        mock_plex.refresh_music_library.assert_called_once()


def _manual_import_cutoff(app, client, test_db, test_config, seeded_users, tmp_path, history_title=None):
    admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    music_dir, staging_dir = tmp_path / "music", tmp_path / "downloads"
    music_dir.mkdir(parents=True)
    staging_dir.mkdir(parents=True)
    test_db.update_media_management_settings({
        "root_folder_path": str(music_dir),
        "staging_folder_path": str(staging_dir),
        "standard_track_format": "{track:00} - {Track Title}",
        "album_folder_format": "{Album Title} ({Release Year})",
    })
    prof = test_db.get_default_quality_profile()
    test_db.update_quality_profile(prof["id"], {"cutoff_format_score": 500})
    test_db.upsert_library_artist({"id": "art-c", "name": "Radiohead", "monitored": True})
    test_db.upsert_library_album({"id": "alb-c", "artist_id": "art-c", "title": "OK Computer", "year": 1997, "monitored": True})
    test_db.upsert_library_track({
        "id": "trk-c", "album_id": "alb-c", "artist_id": "art-c", "title": "Karma Police", "track_number": 6, "monitored": True
    })
    if history_title:
        test_db.record_download_event("imported", track_id="trk-c", release_title=history_title)
    audio = staging_dir / "06 - Karma Police.flac"
    _create_minimal_flac(audio)
    meta = {
        "title": "Karma Police", "artist": "Radiohead", "album": "OK Computer", "album_artist": "Radiohead",
        "year": 1997, "track_number": 6, "disc_number": 1, "codec": "FLAC", "bitrate": 950, "sample_rate": 44100,
        "bits_per_sample": 16, "quality_full": "FLAC 16bit 44.1kHz", "file_path": str(audio), "duration": 261.0,
    }
    app.dependency_overrides[get_plex_client] = lambda: MagicMock()
    item = {
        "source_path": str(audio), "artist_id": "art-c", "album_id": "alb-c", "track_id": "trk-c",
        "artist_name": "Radiohead", "album_title": "OK Computer", "track_title": "Karma Police",
        "track_number": 6, "disc_number": 1, "year": 1997, "mode": "move", "write_tags": False,
    }
    with patch("trackseerr.api.routes.library.manual_import.inspect_audio_file", return_value=meta):
        resp = client.post("/api/library/manual-import/commit", json={"items": [item]}, headers=admin_headers)
    assert resp.status_code == 200 and resp.json()["imported_count"] == 1
    return test_db.get_library_file_for_track("trk-c")


def test_manual_import_bare_quality_meets_cutoff_despite_format_score(
    app_and_client, test_db, test_config, seeded_users, tmp_path
):
    """A bare quality has no release title, so format score 0 must not defeat a cutoff_format_score."""
    app, client = app_and_client
    f = _manual_import_cutoff(app, client, test_db, test_config, seeded_users, tmp_path)
    assert f["cutoff_met"]


def test_manual_import_uses_imported_release_title_for_cutoff(
    app_and_client, test_db, test_config, seeded_users, tmp_path
):
    """When the imported release title is known and matches the quality, its (low) format score decides."""
    app, client = app_and_client
    f = _manual_import_cutoff(
        app, client, test_db, test_config, seeded_users, tmp_path, history_title="Radiohead - OK Computer (1997) [FLAC]"
    )
    assert not f["cutoff_met"]


# =========================================================================
# 6. Token-Template Preview & Batch Renamer
# =========================================================================

def test_rename_preview_and_apply(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    app, client = app_and_client
    admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)

    music_dir = tmp_path / "music"
    music_dir.mkdir(parents=True)

    test_db.update_media_management_settings({
        "root_folder_path": str(music_dir),
        "standard_track_format": "{track:00} - {Track Title}",
        "album_folder_format": "{Album Title} ({Release Year})",
        "rename_artist_folders": True,
    })

    # Create file at a non-standard legacy path
    legacy_dir = music_dir / "old_downloads"
    legacy_dir.mkdir(parents=True)
    legacy_file = legacy_dir / "radiohead_track_03_dirty.flac"
    _create_minimal_flac(legacy_file)

    art = test_db.upsert_library_artist({"id": "art-20", "name": "Radiohead", "monitored": True})
    alb = test_db.upsert_library_album({
        "id": "alb-20", "artist_id": "art-20", "title": "The Bends", "year": 1995, "monitored": True
    })
    trk = test_db.upsert_library_track({
        "id": "trk-20", "album_id": "alb-20", "artist_id": "art-20", "title": "High and Dry", "track_number": 3, "disc_number": 1, "monitored": True
    })
    fl = test_db.upsert_library_file({
        "id": "fl-20",
        "track_id": "trk-20",
        "file_path": str(legacy_file),
        "relative_path": "old_downloads/radiohead_track_03_dirty.flac",
        "codec": "FLAC",
    })

    mock_plex = MagicMock()
    mock_sec = MagicMock(type="artist", locations=[str(music_dir)], title="Music")
    mock_plex.server.library.sections.return_value = [mock_sec]
    mock_plex.refresh_music_paths.return_value = 1
    app.dependency_overrides[get_plex_client] = lambda: mock_plex

    # 1. Preview renaming
    resp_prev = client.post(
        "/api/library/rename/preview",
        json={"album_id": "alb-20"},
        headers=admin_headers,
    )
    assert resp_prev.status_code == 200
    prev_body = resp_prev.json()
    assert prev_body["total"] == 1
    assert prev_body["truncated"] is False
    diffs = prev_body["items"]
    assert len(diffs) == 1
    diff = diffs[0]
    assert diff["file_id"] == "fl-20"
    assert diff["current_path"] == str(legacy_file)
    assert diff["needs_rename"] is True
    assert diff["proposed_path"].endswith("Radiohead/The Bends (1995)/03 - High and Dry.flac")

    # 2. Apply renaming
    resp_apply = client.post(
        "/api/library/rename/apply",
        json={"file_ids": ["fl-20"]},
        headers=admin_headers,
    )
    assert resp_apply.status_code == 200
    res = resp_apply.json()
    assert res["renamed_count"] == 1
    assert res["errors"] == []

    # Verify physical file was renamed and old file is gone
    assert not legacy_file.exists()
    expected_path = music_dir / "Radiohead" / "The Bends (1995)" / "03 - High and Dry.flac"
    assert expected_path.exists()

    # Verify database library_files record is updated
    updated_fl = test_db.get_library_file("fl-20")
    assert updated_fl is not None
    assert updated_fl["file_path"] == str(expected_path)
    assert updated_fl["relative_path"] == "Radiohead/The Bends (1995)/03 - High and Dry.flac"

    # Plex refresh invoked with old + new folders
    mock_plex.refresh_music_library.assert_not_called()
    assert refresh_scheduler.flush_now() is True
    mock_plex.refresh_music_paths.assert_called_once()
    called_paths = mock_plex.refresh_music_paths.call_args[0][0]
    assert str(music_dir) in called_paths
    assert str(expected_path.parent) in called_paths
    mock_plex.refresh_music_library.assert_not_called()


def test_rename_preview_compilation_uses_track_artist_credit(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    app, client = app_and_client
    admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)

    music_dir = tmp_path / "music"
    music_dir.mkdir(parents=True)

    test_db.update_media_management_settings({
        "root_folder_path": str(music_dir),
    })

    legacy_dir = music_dir / "old_downloads"
    legacy_dir.mkdir(parents=True)
    legacy_file = legacy_dir / "snf_03.flac"
    _create_minimal_flac(legacy_file)

    test_db.upsert_library_artist({"id": "art-va", "name": "Various Artists", "monitored": True})
    test_db.upsert_library_album({
        "id": "alb-snf",
        "artist_id": "art-va",
        "title": "Saturday Night Fever",
        "year": 1977,
        "album_type": "compilation",
        "monitored": True,
    })
    test_db.upsert_library_track({
        "id": "trk-snf-3",
        "album_id": "alb-snf",
        "artist_id": "art-va",
        "title": "If I Can't Have You",
        "track_number": 3,
        "disc_number": 1,
        "monitored": True,
    })
    test_db.replace_track_artists(
        "trk-snf-3",
        [
            {
                "artist_name": "Yvonne Elliman",
                "artist_mbid": "mbid-ye",
                "role": "primary",
                "join_phrase": "",
                "source": "musicbrainz",
            }
        ],
    )
    test_db.upsert_library_file({
        "id": "fl-snf-3",
        "track_id": "trk-snf-3",
        "file_path": str(legacy_file),
        "relative_path": "old_downloads/snf_03.flac",
        "codec": "FLAC",
    })

    resp_prev = client.post(
        "/api/library/rename/preview",
        json={"album_id": "alb-snf"},
        headers=admin_headers,
    )
    assert resp_prev.status_code == 200
    prev_body = resp_prev.json()
    assert prev_body["total"] == 1
    diffs = prev_body["items"]
    assert len(diffs) == 1
    assert diffs[0]["proposed_path"].endswith("03 - Yvonne Elliman - If I Can't Have You.flac")


# =========================================================================
# 7. Security: Traversal Defense & Permission Gates
# =========================================================================

def test_security_path_traversal_and_permissions(
    app_and_client, test_db: Database, test_config: Config, seeded_users
):
    _, client = app_and_client
    admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    alice_headers = _auth_headers(seeded_users["alice"], test_db, test_config)

    # 1. Traversal attempt in manual import scan
    resp_bad_scan = client.post(
        "/api/library/manual-import/scan",
        json={"folder_path": "/music/../../etc"},
        headers=admin_headers,
    )
    assert resp_bad_scan.status_code == 400
    assert "traversal" in resp_bad_scan.json()["detail"].lower()

    # 2. Non-approved directory path in scan
    resp_unapproved = client.post(
        "/api/library/manual-import/scan",
        json={"folder_path": "/var/run"},
        headers=admin_headers,
    )
    assert resp_unapproved.status_code in (400, 403)

    # 3. Non-admin user cannot execute mutation endpoints
    assert client.put(
        "/api/library/artists/art-1/monitored",
        json={"monitored": True},
        headers=alice_headers,
    ).status_code == 403

    assert client.delete("/api/library/artists/art-1", headers=alice_headers).status_code == 403
    assert client.post("/api/library/scan", json={}, headers=alice_headers).status_code == 403
    assert client.post("/api/library/migrate-lidarr", json={}, headers=alice_headers).status_code == 403
    assert client.post("/api/library/manual-import/commit", json={"items": []}, headers=alice_headers).status_code == 403
    assert client.post("/api/library/rename/apply", json={"file_ids": []}, headers=alice_headers).status_code == 403


# =========================================================================
# 8. Artwork Endpoints: Local File & Remote Redirects
# =========================================================================

def test_get_album_cover_local_file(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    """Serves local cover file for an album when present on disk."""
    _, client = app_and_client
    alice_headers = _auth_headers(seeded_users["admin"], test_db, test_config)

    test_db.update_media_management_settings({"root_folder_path": str(tmp_path / "music")})
    album_dir = tmp_path / "music" / "Local Cover Band" / "Local Album"
    album_dir.mkdir(parents=True, exist_ok=True)
    cover_file = album_dir / "cover.jpg"
    fake_image_bytes = b"\xff\xd8\xff\xe0\x00\x10JFIF" + b"\x00" * 32
    cover_file.write_bytes(fake_image_bytes)

    art = test_db.upsert_library_artist({
        "id": "art-local-cover",
        "name": "Local Cover Band",
    })
    alb = test_db.upsert_library_album({
        "id": "alb-local-cover",
        "artist_id": art["id"],
        "title": "Local Album",
        "path": str(album_dir),
    })

    resp = client.get(f"/api/library/albums/{alb['id']}/cover", headers=alice_headers)
    assert resp.status_code == 200
    assert resp.content == fake_image_bytes
    assert "image/jpeg" in resp.headers.get("content-type", "")


def test_get_album_cover_remote_redirect(
    app_and_client, test_db: Database, test_config: Config, seeded_users
):
    """Redirects to remote cover URL when no local cover exists."""
    _, client = app_and_client
    alice_headers = _auth_headers(seeded_users["admin"], test_db, test_config)

    art = test_db.upsert_library_artist({
        "id": "art-remote-cover",
        "name": "Remote Cover Band",
    })
    remote_url = "https://example.com/cover.jpg"
    alb = test_db.upsert_library_album({
        "id": "alb-remote-cover",
        "artist_id": art["id"],
        "title": "Remote Album",
        "cover_url": remote_url,
    })

    resp = client.get(
        f"/api/library/albums/{alb['id']}/cover",
        headers=alice_headers,
        follow_redirects=False,
    )
    assert resp.status_code in (302, 307)
    assert resp.headers["location"] == remote_url


def test_get_artist_image_redirect(
    app_and_client, test_db: Database, test_config: Config, seeded_users
):
    """Redirects to remote artist image URL when present."""
    _, client = app_and_client
    alice_headers = _auth_headers(seeded_users["admin"], test_db, test_config)

    remote_img = "https://example.com/artist.jpg"
    art = test_db.upsert_library_artist({
        "id": "art-remote-img",
        "name": "Remote Image Band",
        "image_url": remote_img,
    })

    resp = client.get(
        f"/api/library/artists/{art['id']}/image",
        headers=alice_headers,
        follow_redirects=False,
    )
    assert resp.status_code in (302, 307)
    assert resp.headers["location"] == remote_img



def test_album_total_discs_helper_counts_catalog_discs():
    from trackseerr.api.routes.library._shared import _album_total_discs

    class FakeDB:
        def list_library_tracks(self, album_id=None, limit=0):
            return [{"disc_number": 1}, {"disc_number": 2}, {"disc_number": None}]

    assert _album_total_discs(FakeDB(), "a") == 2
    assert _album_total_discs(FakeDB(), "a", 3) == 3
    assert _album_total_discs(FakeDB(), "a", None, "x") == 2


def _seed_rename_track(db: Database, idx: int, artist_name: str, path: Path, create: bool = False) -> str:
    """Seeds one artist/album/track/file whose catalog path is <artist>/Closer (2000)/NN - Title.flac."""
    db.upsert_library_artist({"id": f"ra-{idx}", "name": artist_name, "monitored": True})
    db.upsert_library_album({"id": f"rb-{idx}", "artist_id": f"ra-{idx}", "title": "Closer", "year": 2000, "monitored": True})
    db.upsert_library_track({
        "id": f"rt-{idx}", "album_id": f"rb-{idx}", "artist_id": f"ra-{idx}",
        "title": f"Song {idx}", "track_number": idx, "disc_number": 1, "monitored": True,
    })
    if create:
        path.parent.mkdir(parents=True, exist_ok=True)
        _create_minimal_flac(path)
    db.upsert_library_file({
        "id": f"rf-{idx}", "track_id": f"rt-{idx}", "file_path": str(path),
        "relative_path": path.name, "codec": "FLAC",
    })
    return f"rf-{idx}"


def _rename_settings(db: Database, root: Path) -> None:
    db.update_media_management_settings({
        "root_folder_path": str(root),
        "standard_track_format": "{track:00} - {Track Title}",
        "album_folder_format": "{Album Title} ({Release Year})",
    })


def test_rename_preview_library_wide_scans_past_limit(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    app, client = app_and_client
    headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    root = tmp_path / "music"
    _rename_settings(test_db, root)
    for i in range(1, 6):
        _seed_rename_track(test_db, i, f"Artist{i}", root / f"Artist{i}" / "Closer (2000)" / f"{i:02d} - Song {i}.flac")
    _seed_rename_track(test_db, 6, "Artist6", root / "Various Artists" / "Closer" / "x.flac")

    resp = client.post("/api/library/rename/preview", json={"limit": 2}, headers=headers)
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 1
    assert data["truncated"] is False
    rows = data["items"]
    assert [r["file_id"] for r in rows] == ["rf-6"]
    assert rows[0]["needs_rename"] is True


def test_rename_preview_library_wide_walks_album_by_album(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    app, client = app_and_client
    headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    root = tmp_path / "music"
    _rename_settings(test_db, root)
    for aid in ("a", "b"):
        test_db.upsert_library_artist({"id": f"ar-{aid}", "name": f"Artist {aid}", "monitored": True})
        test_db.upsert_library_album(
            {"id": f"al-{aid}", "artist_id": f"ar-{aid}", "title": "Closer", "year": 2000, "monitored": True}
        )
    # Album A has three misplaced tracks, album B one; disc/track-only ordering would interleave the track 1s.
    for aid, n in (("a", 1), ("b", 1), ("a", 2), ("a", 3)):
        test_db.upsert_library_track({
            "id": f"t-{aid}{n}", "album_id": f"al-{aid}", "artist_id": f"ar-{aid}",
            "title": f"Song {n}", "track_number": n, "disc_number": 1, "monitored": True,
        })
        wrong = root / "Wrong" / f"{aid}{n}.flac"
        test_db.upsert_library_file({
            "id": f"f-{aid}{n}", "track_id": f"t-{aid}{n}", "file_path": str(wrong),
            "relative_path": wrong.name, "codec": "FLAC",
        })

    resp = client.post("/api/library/rename/preview", json={"limit": 2}, headers=headers)
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 4
    assert data["truncated"] is True
    assert [r["file_id"] for r in data["items"]] == ["f-a1", "f-a2"]


def test_rename_preview_library_wide_returns_only_changes(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    app, client = app_and_client
    headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    root = tmp_path / "music"
    _rename_settings(test_db, root)
    for i in range(1, 4):
        _seed_rename_track(test_db, i, f"Artist{i}", root / f"Artist{i}" / "Closer (2000)" / f"{i:02d} - Song {i}.flac")

    resp = client.post("/api/library/rename/preview", json={}, headers=headers)
    assert resp.status_code == 200
    data = resp.json()
    assert data["items"] == []
    assert data["total"] == 0
    assert data["truncated"] is False


def test_rename_preview_library_wide_skips_tracks_without_files(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    app, client = app_and_client
    headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    root = tmp_path / "music"
    _rename_settings(test_db, root)
    test_db.upsert_library_artist({"id": "ar-x", "name": "Artist X", "monitored": True})
    test_db.upsert_library_album({"id": "al-x", "artist_id": "ar-x", "title": "Closer", "year": 2000, "monitored": True})
    for n in range(1, 51):
        test_db.upsert_library_track({
            "id": f"nf-{n}", "album_id": "al-x", "artist_id": "ar-x",
            "title": f"Song {n}", "track_number": n, "disc_number": 1, "monitored": True,
        })
    for i in (1, 2):
        _seed_rename_track(test_db, i, f"Artist{i}", root / "Wrong" / f"{i}.flac")

    resp = client.post("/api/library/rename/preview", json={}, headers=headers)
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 2
    assert data["truncated"] is False
    assert sorted(r["file_id"] for r in data["items"]) == ["rf-1", "rf-2"]


def test_rename_preview_does_not_touch_filesystem(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path, monkeypatch
):
    app, client = app_and_client
    headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    root = tmp_path / "music"
    _rename_settings(test_db, root)
    _seed_rename_track(test_db, 1, "Artist1", root / "Wrong" / "1.flac")

    real_resolve = Path.resolve

    def guarded(self, *a, **k):
        # Auth and config code resolve unrelated paths; only the library paths must stay pure string work.
        if str(self).startswith(str(root)):
            raise AssertionError("filesystem touched")
        return real_resolve(self, *a, **k)

    monkeypatch.setattr(Path, "resolve", guarded)
    resp = client.post("/api/library/rename/preview", json={}, headers=headers)
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 1
    assert data["truncated"] is False
    assert [r["file_id"] for r in data["items"]] == ["rf-1"]


def _seed_mumford(db: Database, root: Path, idx: int = 1, title: str = "Closer") -> str:
    """Seeds an artist 'Mumford & Sons' whose folder already exists as <root>/Mumford & Sons."""
    db.upsert_library_artist(
        {"id": "ma", "name": "Mumford & Sons", "monitored": True, "path": str(root / "Mumford & Sons")}
    )
    db.upsert_library_album({"id": "mb", "artist_id": "ma", "title": title, "year": 2000, "monitored": True})
    db.upsert_library_track({
        "id": f"mt-{idx}", "album_id": "mb", "artist_id": "ma", "title": f"Song {idx}",
        "track_number": idx, "disc_number": 1, "monitored": True,
    })
    old = root / "Mumford & Sons" / "Closer (2000)" / f"{idx:02d} - Song {idx}.flac"
    db.upsert_library_file({"id": f"mf-{idx}", "track_id": f"mt-{idx}", "file_path": str(old),
                            "relative_path": old.name, "codec": "FLAC"})
    return f"mf-{idx}"


def test_rename_preview_keeps_existing_artist_folder(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    app, client = app_and_client
    headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    root = tmp_path / "music"
    _rename_settings(test_db, root)
    test_db.update_media_management_settings({"artist_folder_format": "{Artist CleanName}"})
    _seed_mumford(test_db, root)

    data1 = client.post("/api/library/rename/preview", json={}, headers=headers).json()
    assert data1["items"] == []
    assert data1["total"] == 0
    assert data1["truncated"] is False

    data2 = client.post("/api/library/rename/preview", json={"artist_id": "ma"}, headers=headers).json()
    assert data2["total"] == 1
    assert data2["truncated"] is False
    rows = data2["items"]
    assert rows[0]["proposed_path"] == str(root / "Mumford & Sons" / "Closer (2000)" / "01 - Song 1.flac")
    assert rows[0]["needs_rename"] is False and rows[0]["reasons"] == []

    test_db.update_media_management_settings({"rename_artist_folders": True})
    data3 = client.post("/api/library/rename/preview", json={}, headers=headers).json()
    assert data3["total"] == 1
    assert data3["truncated"] is False
    rows = data3["items"]
    assert [r["file_id"] for r in rows] == ["mf-1"]
    assert rows[0]["proposed_path"].startswith(str(root / "Mumford and Sons") + "/")
    assert rows[0]["reasons"] == ["artist_folder"]
    assert rows[0]["default_selected"] is True


def test_rename_preview_flags_collisions_and_unselects_them(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    app, client = app_and_client
    headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    root = tmp_path / "music"
    _rename_settings(test_db, root)
    test_db.upsert_library_artist({"id": "ca", "name": "Artist C", "monitored": True})
    test_db.upsert_library_album({"id": "cb", "artist_id": "ca", "title": "Closer", "year": 2000, "monitored": True})
    # Two catalog tracks with the same number and title: both files propose the same destination.
    for n in (1, 2):
        test_db.upsert_library_track({"id": f"ct-{n}", "album_id": "cb", "artist_id": "ca", "title": "Song",
                                      "track_number": 1, "disc_number": 1, "monitored": True})
        wrong = root / "Wrong" / f"{n}.flac"
        test_db.upsert_library_file({"id": f"cf-{n}", "track_id": f"ct-{n}", "file_path": str(wrong),
                                     "relative_path": wrong.name, "codec": "FLAC"})
    data = client.post("/api/library/rename/preview", json={}, headers=headers).json()
    assert data["total"] == 2
    assert data["truncated"] is False
    rows = data["items"]
    assert len(rows) == 2
    assert rows[0]["proposed_path"] == rows[1]["proposed_path"]
    for r in rows:
        assert "collision" in r["reasons"]
        assert r["default_selected"] is False


def test_iter_library_files_for_rename_keyset_batches(test_db: Database):
    test_db.upsert_library_artist({"id": "ar", "name": "A", "monitored": True})
    test_db.upsert_library_album({"id": "al", "artist_id": "ar", "title": "T", "year": 2000, "monitored": True})
    # Inserted out of order; track without a file must be skipped.
    for tid, disc, num in (("t3", 2, 1), ("t1", 1, 1), ("t2", 1, 2), ("t4", 2, 2), ("t5", 2, 3), ("tx", 1, 3)):
        test_db.upsert_library_track({
            "id": tid, "album_id": "al", "artist_id": "ar", "title": tid,
            "track_number": num, "disc_number": disc, "monitored": True,
        })
        if tid != "tx":
            test_db.upsert_library_file({
                "id": f"f-{tid}", "track_id": tid, "file_path": f"/m/{tid}.flac",
                "relative_path": f"{tid}.flac", "codec": "FLAC",
            })
    pairs = list(test_db.iter_library_files_for_rename(batch_size=2))
    assert [f["id"] for _, f in pairs] == ["f-t1", "f-t2", "f-t3", "f-t4", "f-t5"]
    assert [t["id"] for t, _ in pairs] == ["t1", "t2", "t3", "t4", "t5"]
    assert pairs[0][0]["title"] == "t1" and pairs[0][1]["file_path"] == "/m/t1.flac"


def test_rename_preview_library_wide_has_no_per_track_lookups(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path, monkeypatch
):
    app, client = app_and_client
    headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    root = tmp_path / "music"
    _rename_settings(test_db, root)
    test_db.upsert_library_artist({"id": "ar-p", "name": "Artist P", "monitored": True})
    test_db.upsert_library_album({"id": "al-p", "artist_id": "ar-p", "title": "Closer", "year": 2000, "monitored": True})
    conn = test_db.conn
    with test_db._lock:
        conn.executemany(
            "INSERT INTO library_tracks (id, album_id, artist_id, title, clean_title, track_number, disc_number) "
            "VALUES (?, ?, 'ar-p', ?, ?, ?, 1)",
            [(f"pt-{n}", "al-p", f"Song {n}", f"song {n}", n) for n in range(1, 5001)],
        )
        conn.commit()
    for n in range(1, 301):
        test_db.upsert_library_file({
            "id": f"pf-{n}", "track_id": f"pt-{n}", "file_path": str(root / "Wrong" / f"{n}.flac"),
            "relative_path": f"{n}.flac", "codec": "FLAC",
        })

    def boom(*a, **k):
        raise AssertionError("per-track file lookup")

    monkeypatch.setattr(test_db, "get_library_file_for_track", boom)
    resp = client.post("/api/library/rename/preview", json={"limit": 1000}, headers=headers)
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 300
    assert data["truncated"] is False
    assert len(data["items"]) == 300


def test_rename_preview_album_scope_unchanged(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    app, client = app_and_client
    headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    root = tmp_path / "music"
    _rename_settings(test_db, root)
    _seed_rename_track(test_db, 1, "Artist1", root / "Artist1" / "Closer (2000)" / "01 - Song 1.flac")

    resp = client.post("/api/library/rename/preview", json={"album_id": "rb-1"}, headers=headers)
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 1
    assert data["truncated"] is False
    rows = data["items"]
    assert len(rows) == 1
    assert rows[0]["needs_rename"] is False


def test_rename_preview_library_wide_reports_total_beyond_limit(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    app, client = app_and_client
    headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    root = tmp_path / "music"
    _rename_settings(test_db, root)
    for i in range(1, 4):
        _seed_rename_track(test_db, i, f"Artist{i}", root / "Wrong" / f"{i}.flac")

    resp = client.post("/api/library/rename/preview", json={"limit": 2}, headers=headers)
    assert resp.status_code == 200
    data = resp.json()
    assert len(data["items"]) == 2
    assert data["total"] == 3
    assert data["truncated"] is True


def test_rename_preview_not_truncated_under_limit(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    app, client = app_and_client
    headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    root = tmp_path / "music"
    _rename_settings(test_db, root)
    for i in range(1, 3):
        _seed_rename_track(test_db, i, f"Artist{i}", root / "Wrong" / f"{i}.flac")

    resp = client.post("/api/library/rename/preview", json={"limit": 5}, headers=headers)
    assert resp.status_code == 200
    data = resp.json()
    assert len(data["items"]) == 2
    assert data["total"] == 2
    assert data["truncated"] is False


def test_rename_preview_targeted_file_ids(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    app, client = app_and_client
    headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    root = tmp_path / "music"
    _rename_settings(test_db, root)

    # 1 file needing a rename (wrong location)
    fid_wrong = _seed_rename_track(test_db, 1, "Artist1", root / "Wrong" / "1.flac")
    # 1 file already in place (needs_rename is False)
    fid_correct = _seed_rename_track(test_db, 2, "Artist2", root / "Artist2" / "Closer (2000)" / "02 - Song 2.flac")

    # Request with both existing file IDs plus an unknown ID
    resp = client.post(
        "/api/library/rename/preview",
        json={"file_ids": [fid_wrong, fid_correct, "unknown-file-id"]},
        headers=headers,
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 2
    assert data["truncated"] is False
    assert len(data["items"]) == 2

    by_id = {r["file_id"]: r for r in data["items"]}
    assert fid_wrong in by_id
    assert fid_correct in by_id
    assert "unknown-file-id" not in by_id

    assert by_id[fid_wrong]["needs_rename"] is True
    assert by_id[fid_correct]["needs_rename"] is False


def _apply_rename(client, headers, file_id: str):
    resp = client.post("/api/library/rename/apply", json={"file_ids": [file_id]}, headers=headers)
    assert resp.status_code == 200
    return resp.json()


def test_rename_apply_moves_cover_and_removes_old_folders(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    app, client = app_and_client
    headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    root = tmp_path / "music"
    _rename_settings(test_db, root)
    old = root / "Various Artists" / "Closer" / "x.flac"
    fid = _seed_rename_track(test_db, 1, "Artist1", old, create=True)
    (old.parent / "cover.jpg").write_bytes(b"jpg")

    res = _apply_rename(client, headers, fid)
    assert res["renamed_count"] == 1 and res["errors"] == []

    dest = root / "Artist1" / "Closer (2000)"
    assert (dest / "01 - Song 1.flac").exists()
    assert (dest / "cover.jpg").read_bytes() == b"jpg"
    assert not (root / "Various Artists" / "Closer").exists()
    assert not (root / "Various Artists").exists()
    assert root.exists()


def test_rename_apply_keeps_cover_when_destination_has_one(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    app, client = app_and_client
    headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    root = tmp_path / "music"
    _rename_settings(test_db, root)
    old = root / "Various Artists" / "Closer" / "x.flac"
    fid = _seed_rename_track(test_db, 1, "Artist1", old, create=True)
    (old.parent / "cover.jpg").write_bytes(b"old")
    dest = root / "Artist1" / "Closer (2000)"
    dest.mkdir(parents=True)
    (dest / "cover.jpg").write_bytes(b"new")

    res = _apply_rename(client, headers, fid)
    assert res["renamed_count"] == 1
    assert (old.parent / "cover.jpg").read_bytes() == b"old"
    assert (dest / "cover.jpg").read_bytes() == b"new"
    assert (dest / "01 - Song 1.flac").exists()


def test_rename_apply_leaves_folder_with_other_files(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    app, client = app_and_client
    headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    root = tmp_path / "music"
    _rename_settings(test_db, root)
    old = root / "Various Artists" / "Closer" / "x.flac"
    fid = _seed_rename_track(test_db, 1, "Artist1", old, create=True)
    other = old.parent / "other.flac"
    _create_minimal_flac(other)
    (old.parent / "cover.jpg").write_bytes(b"jpg")

    res = _apply_rename(client, headers, fid)
    assert res["renamed_count"] == 1
    assert other.exists()
    assert (old.parent / "cover.jpg").exists()
    assert not (root / "Artist1" / "Closer (2000)" / "cover.jpg").exists()


def test_rename_apply_never_removes_root(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    app, client = app_and_client
    headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    root = tmp_path / "music"
    _rename_settings(test_db, root)
    old = root / "x.flac"
    fid = _seed_rename_track(test_db, 1, "Artist1", old, create=True)

    res = _apply_rename(client, headers, fid)
    assert res["renamed_count"] == 1
    assert root.is_dir()
    assert (root / "Artist1" / "Closer (2000)" / "01 - Song 1.flac").exists()


# =========================================================================
# 10. Rename Safety Warnings Endpoint
# =========================================================================

def test_rename_safety_with_warnings(app_and_client, test_db: Database, test_config: Config, seeded_users):
    app, client = app_and_client
    admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)

    mock_server = MagicMock()
    mock_server.rename_warnings.return_value = ["Warning 1", "Warning 2"]

    with patch("trackseerr.api.routes.library.tagging.as_media_server", return_value=mock_server):
        res = client.get("/api/library/rename/safety", headers=admin_headers)

    assert res.status_code == 200
    assert res.json() == {"warnings": ["Warning 1", "Warning 2"]}


def test_rename_safety_no_media_server(app_and_client, test_db: Database, test_config: Config, seeded_users):
    app, client = app_and_client
    admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)

    app.dependency_overrides[get_plex_client] = lambda: None
    res = client.get("/api/library/rename/safety", headers=admin_headers)

    assert res.status_code == 200
    assert res.json() == {"warnings": []}


def test_rename_safety_forbidden_for_non_admin(app_and_client, test_db: Database, test_config: Config, seeded_users):
    _, client = app_and_client
    alice_headers = _auth_headers(seeded_users["alice"], test_db, test_config)

    res = client.get("/api/library/rename/safety", headers=alice_headers)
    assert res.status_code == 403


def test_max_owned_disc(test_db: Database):
    """max_owned_disc returns highest disc number among tracks with files, min 1."""
    # 1. Non-existent album
    assert test_db.max_owned_disc("unknown-album") == 1

    # 2. Album with tracks on disc 1 and 2, but no files
    test_db.upsert_library_artist({"id": "art-mod", "name": "Test Artist", "monitored": True})
    test_db.upsert_library_album({"id": "alb-mod", "artist_id": "art-mod", "title": "Test Album", "monitored": True})
    test_db.upsert_library_track({"id": "trk-mod-1", "album_id": "alb-mod", "artist_id": "art-mod", "title": "T1", "disc_number": 1})
    test_db.upsert_library_track({"id": "trk-mod-2", "album_id": "alb-mod", "artist_id": "art-mod", "title": "T2", "disc_number": 2})
    assert test_db.max_owned_disc("alb-mod") == 1

    # 3. Add file on disc 1
    test_db.upsert_library_file({
        "id": "fil-mod-1", "track_id": "trk-mod-1", "file_path": "/tmp/f1.flac",
        "relative_path": "f1.flac", "codec": "FLAC",
    })
    assert test_db.max_owned_disc("alb-mod") == 1

    # 4. Add file on disc 2
    test_db.upsert_library_file({
        "id": "fil-mod-2", "track_id": "trk-mod-2", "file_path": "/tmp/f2.flac",
        "relative_path": "f2.flac", "codec": "FLAC",
    })
    assert test_db.max_owned_disc("alb-mod") == 2

    # 5. Delete file on disc 2
    test_db.delete_library_file("fil-mod-2")
    assert test_db.max_owned_disc("alb-mod") == 1


def test_rename_preview_owned_disc_layout(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    """Rename preview disc layout follows owned files rather than catalog releases."""
    app, client = app_and_client
    headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    root = tmp_path / "music"
    test_db.update_media_management_settings({
        "root_folder_path": str(root),
        "standard_track_format": "{Album Title} ({Release Year})/{track:00} - {Track Title}",
        "multi_disc_track_format": "{Album Title} ({Release Year})/Disc {medium:00}/{track:00} - {Track Title}",
    })

    # Case 1: Catalog has discs 1-2, but files only on disc 1 -> NO "Disc 01" folder
    test_db.upsert_library_artist({"id": "ra-dn", "name": "Sonic Youth", "monitored": True})
    test_db.upsert_library_album({"id": "rb-dn", "artist_id": "ra-dn", "title": "Daydream Nation", "year": 1988, "monitored": True})
    test_db.upsert_library_track({
        "id": "rt-dn-1", "album_id": "rb-dn", "artist_id": "ra-dn",
        "title": "Teen Age Riot", "track_number": 1, "disc_number": 1, "monitored": True,
    })
    test_db.upsert_library_track({
        "id": "rt-dn-2", "album_id": "rb-dn", "artist_id": "ra-dn",
        "title": "Silver Rocket", "track_number": 1, "disc_number": 2, "monitored": True,
    })
    test_db.upsert_library_file({
        "id": "rf-dn-1", "track_id": "rt-dn-1",
        "file_path": str(root / "Sonic Youth" / "Daydream Nation (1988)" / "old_01.flac"),
        "relative_path": "old_01.flac", "codec": "FLAC",
    })

    resp = client.post("/api/library/rename/preview", json={"album_id": "rb-dn"}, headers=headers)
    assert resp.status_code == 200
    items = resp.json()["items"]
    assert len(items) == 1
    # Single-disc rip of 2-disc catalog release has NO "Disc 01" in proposed path
    prop_path = items[0]["proposed_path"]
    assert "Disc 01" not in prop_path
    assert prop_path.endswith("Sonic Youth/Daydream Nation (1988)/01 - Teen Age Riot.flac")

    # Case 2: Same album with files on both disc 1 and disc 2 -> both under "Disc 01"/"Disc 02"
    test_db.upsert_library_file({
        "id": "rf-dn-2", "track_id": "rt-dn-2",
        "file_path": str(root / "Sonic Youth" / "Daydream Nation (1988)" / "old_disc2.flac"),
        "relative_path": "old_disc2.flac", "codec": "FLAC",
    })

    resp2 = client.post("/api/library/rename/preview", json={"album_id": "rb-dn"}, headers=headers)
    assert resp2.status_code == 200
    items2 = {item["track_id"]: item["proposed_path"] for item in resp2.json()["items"]}
    assert len(items2) == 2
    assert "Disc 01" in items2["rt-dn-1"]
    assert items2["rt-dn-1"].endswith("Sonic Youth/Daydream Nation (1988)/Disc 01/01 - Teen Age Riot.flac")
    assert "Disc 02" in items2["rt-dn-2"]
    assert items2["rt-dn-2"].endswith("Sonic Youth/Daydream Nation (1988)/Disc 02/01 - Silver Rocket.flac")

    # Case 3: Album whose catalog is single-disc but files carry disc 1 and 2 -> Disc folders kept
    test_db.upsert_library_artist({"id": "ra-sd", "name": "Single Disc Artist", "monitored": True})
    test_db.upsert_library_album({
        "id": "rb-sd", "artist_id": "ra-sd", "title": "Single Disc Album", "year": 2020,
        "total_tracks": 2, "monitored": True,
    })
    test_db.upsert_library_track({
        "id": "rt-sd-1", "album_id": "rb-sd", "artist_id": "ra-sd",
        "title": "Side A", "track_number": 1, "disc_number": 1, "monitored": True,
    })
    test_db.upsert_library_track({
        "id": "rt-sd-2", "album_id": "rb-sd", "artist_id": "ra-sd",
        "title": "Side B", "track_number": 1, "disc_number": 2, "monitored": True,
    })
    test_db.upsert_library_file({
        "id": "rf-sd-1", "track_id": "rt-sd-1",
        "file_path": str(root / "Single Disc Artist" / "Single Disc Album (2020)" / "old_a.flac"),
        "relative_path": "old_a.flac", "codec": "FLAC",
    })
    test_db.upsert_library_file({
        "id": "rf-sd-2", "track_id": "rt-sd-2",
        "file_path": str(root / "Single Disc Artist" / "Single Disc Album (2020)" / "old_b.flac"),
        "relative_path": "old_b.flac", "codec": "FLAC",
    })

    resp3 = client.post("/api/library/rename/preview", json={"album_id": "rb-sd"}, headers=headers)
    assert resp3.status_code == 200
    items3 = {item["track_id"]: item["proposed_path"] for item in resp3.json()["items"]}
    assert len(items3) == 2
    assert "Disc 01" in items3["rt-sd-1"]
    assert items3["rt-sd-1"].endswith("Single Disc Artist/Single Disc Album (2020)/Disc 01/01 - Side A.flac")
    assert "Disc 02" in items3["rt-sd-2"]
    assert items3["rt-sd-2"].endswith("Single Disc Artist/Single Disc Album (2020)/Disc 02/01 - Side B.flac")


def test_rename_preview_observed_artist_folder(
    app_and_client, test_db: Database, test_config: Config, seeded_users, tmp_path: Path
):
    app, client = app_and_client
    headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    root = tmp_path / "music"
    _rename_settings(test_db, root)
    test_db.update_media_management_settings({"artist_folder_format": "{Artist Name}"})

    # Artist named "Crosby Stills and Nash", but files sit in "<root>/Crosby, Stills & Nash/"
    test_db.upsert_library_artist({
        "id": "csn",
        "name": "Crosby Stills and Nash",
        "monitored": True,
        "path": str(root / "Crosby Stills and Nash"),
    })
    test_db.upsert_library_album({
        "id": "csn-alb",
        "artist_id": "csn",
        "title": "Deja Vu",
        "year": 1970,
        "monitored": True,
    })
    test_db.upsert_library_track({
        "id": "csn-trk-1",
        "album_id": "csn-alb",
        "artist_id": "csn",
        "title": "Carry On",
        "track_number": 1,
        "disc_number": 1,
        "monitored": True,
    })
    test_db.upsert_library_track({
        "id": "csn-trk-2",
        "album_id": "csn-alb",
        "artist_id": "csn",
        "title": "Teach Your Children",
        "track_number": 2,
        "disc_number": 1,
        "monitored": True,
    })

    f1 = root / "Crosby, Stills & Nash" / "Deja Vu (1970)" / "01 - Carry On.flac"
    f2 = root / "Crosby, Stills & Nash" / "Deja Vu (1970)" / "02 - Teach Your Children.flac"
    test_db.upsert_library_file({
        "id": "csn-f1", "track_id": "csn-trk-1", "file_path": str(f1), "relative_path": f1.name, "codec": "FLAC",
    })
    test_db.upsert_library_file({
        "id": "csn-f2", "track_id": "csn-trk-2", "file_path": str(f2), "relative_path": f2.name, "codec": "FLAC",
    })

    # With rename_artist_folders=False, rename preview keeps "Crosby, Stills & Nash"
    resp = client.post("/api/library/rename/preview", json={"artist_id": "csn"}, headers=headers)
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 2
    assert all(r["proposed_path"].startswith(str(root / "Crosby, Stills & Nash") + "/") for r in data["items"])
    assert all(r["needs_rename"] is False for r in data["items"])

    # With rename_artist_folders on -> renders the name ("Crosby Stills and Nash")
    test_db.update_media_management_settings({"rename_artist_folders": True})
    resp_on = client.post("/api/library/rename/preview", json={"artist_id": "csn"}, headers=headers)
    assert resp_on.status_code == 200
    data_on = resp_on.json()
    assert data_on["total"] == 2
    assert all(r["proposed_path"].startswith(str(root / "Crosby Stills and Nash") + "/") for r in data_on["items"])
    assert all(r["reasons"] == ["artist_folder"] for r in data_on["items"])

    # Files in two folders -> majority wins
    test_db.update_media_management_settings({"rename_artist_folders": False})
    test_db.upsert_library_track({
        "id": "csn-trk-3",
        "album_id": "csn-alb",
        "artist_id": "csn",
        "title": "Our House",
        "track_number": 3,
        "disc_number": 1,
        "monitored": True,
    })
    f3 = root / "Other Folder" / "Deja Vu (1970)" / "03 - Our House.flac"
    test_db.upsert_library_file({
        "id": "csn-f3", "track_id": "csn-trk-3", "file_path": str(f3), "relative_path": f3.name, "codec": "FLAC",
    })

    resp_maj = client.post("/api/library/rename/preview", json={"artist_id": "csn"}, headers=headers)
    assert resp_maj.status_code == 200
    data_maj = resp_maj.json()
    assert data_maj["total"] == 3
    assert all(r["proposed_path"].startswith(str(root / "Crosby, Stills & Nash") + "/") for r in data_maj["items"])
    f3_row = next(r for r in data_maj["items"] if r["file_id"] == "csn-f3")
    assert f3_row["needs_rename"] is True
    assert "artist_folder" in f3_row["reasons"]

