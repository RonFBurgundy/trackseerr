"""Tests for library in_progress flags driven by active_downloads."""

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import pytest

from trackseerr.api.app import create_app
from trackseerr.api.dependencies import get_config, get_db
from trackseerr.auth import create_session_token, get_or_create_secret_key
from trackseerr.config import Config
from trackseerr.library_activity import in_progress_ids
from trackseerr.models import DownloadClientConfig, DownloadDriverType, DownloadStatus
from trackseerr.storage import Database


@pytest.fixture
def test_db(tmp_path: Path):
    """Provides an isolated disk-backed Database for testing."""
    db_file = tmp_path / "test_library_in_progress.db"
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


def _seed_catalog(db: Database) -> None:
    db.create_download_client(
        DownloadClientConfig(
            id="client-1",
            name="Test Client",
            driver_type=DownloadDriverType.SLSKD,
            host_url="http://localhost:5030",
        )
    )
    db.upsert_library_artist({"id": "R1", "name": "Artist One", "clean_name": "artist one"})
    db.upsert_library_artist({"id": "R2", "name": "Artist Two", "clean_name": "artist two"})
    db.upsert_library_album({"id": "A1", "artist_id": "R1", "title": "Album One", "clean_name": "album one"})
    db.upsert_library_album({"id": "A2", "artist_id": "R2", "title": "Album Two", "clean_name": "album two"})
    db.upsert_library_track({"id": "T1", "artist_id": "R1", "album_id": "A1", "title": "Track One", "track_number": 1})
    db.upsert_library_track({"id": "T2", "artist_id": "R1", "album_id": "A1", "title": "Track Two", "track_number": 2})
    db.upsert_library_track({"id": "T3", "artist_id": "R2", "album_id": "A2", "title": "Track Three", "track_number": 1})


def _admin_headers(db: Database, config: Config) -> dict[str, str]:
    admin = db.upsert_user("admin-1", "admin_user", "admin@example.com", is_admin=True)
    secret = get_or_create_secret_key(data_dir=config.data_dir)
    token = create_session_token(
        user_id=admin["id"],
        username=admin["username"],
        is_admin=True,
        secret_key=secret,
    )
    db.create_session(token, admin["id"], {"auth": "test"})
    return {"Authorization": f"Bearer {token}"}


def test_track_download_lights_track_album_artist(test_db: Database) -> None:
    """A track download lights T1, A1 and R1, but not sibling T2 or unrelated A2/R2."""
    _seed_catalog(test_db)
    test_db.create_active_download(
        {
            "id": "dl-1",
            "client_id": "client-1",
            "title": "Track One",
            "artist": "Artist One",
            "item_type": "track",
            "status": DownloadStatus.DOWNLOADING.value,
            "track_id": "T1",
            "album_id": "A1",
        }
    )

    ids = in_progress_ids(test_db)
    assert ids.track_ids == {"T1"}
    assert ids.album_ids == {"A1"}
    assert ids.artist_ids == {"R1"}
    assert ids.direct_album_ids == set()


def test_album_download_lights_all_its_tracks(test_db: Database) -> None:
    """An album-level download (track_id IS NULL) lights A1, all A1 tracks, and R1."""
    _seed_catalog(test_db)
    test_db.create_active_download(
        {
            "id": "dl-alb-1",
            "client_id": "client-1",
            "title": "Album One",
            "artist": "Artist One",
            "item_type": "album",
            "status": DownloadStatus.QUEUED.value,
            "track_id": None,
            "album_id": "A1",
        }
    )

    ids = in_progress_ids(test_db)
    assert ids.track_ids == set()
    assert ids.album_ids == {"A1"}
    assert ids.artist_ids == {"R1"}
    assert ids.direct_album_ids == {"A1"}


def test_finished_states_do_not_light(test_db: Database) -> None:
    """failed, warning, imported, and unlinked downloads do not light any records."""
    _seed_catalog(test_db)
    for idx, status_val in enumerate(
        (DownloadStatus.FAILED.value, DownloadStatus.WARNING.value, DownloadStatus.IMPORTED.value),
        start=1,
    ):
        test_db.create_active_download(
            {
                "id": f"dl-done-{idx}",
                "client_id": "client-1",
                "title": f"Done {idx}",
                "artist": "Artist One",
                "item_type": "track",
                "status": status_val,
                "track_id": "T1",
                "album_id": "A1",
            }
        )
    test_db.create_active_download(
        {
            "id": "dl-unlinked",
            "client_id": "client-1",
            "title": "Unlinked",
            "artist": "Artist One",
            "item_type": "track",
            "status": DownloadStatus.IMPORTING.value,
            "track_id": None,
            "album_id": None,
        }
    )

    ids = in_progress_ids(test_db)
    assert ids.track_ids == set()
    assert ids.album_ids == set()
    assert ids.artist_ids == set()
    assert ids.direct_album_ids == set()


def _client_and_headers(test_db: Database, test_config: Config) -> tuple[TestClient, dict[str, str]]:
    app = create_app(db=test_db, config=test_config)
    app.dependency_overrides[get_db] = lambda: test_db
    app.dependency_overrides[get_config] = lambda: test_config
    return TestClient(app), _admin_headers(test_db, test_config)


def test_in_progress_endpoint(test_db: Database, test_config: Config) -> None:
    """GET /api/library/in-progress returns sorted IDs for a track download and an album download."""
    _seed_catalog(test_db)
    test_db.create_active_download(
        {
            "id": "dl-track-1",
            "client_id": "client-1",
            "title": "Track One",
            "artist": "Artist One",
            "item_type": "track",
            "status": DownloadStatus.IMPORTING.value,
            "track_id": "T1",
            "album_id": "A1",
        }
    )
    test_db.create_active_download(
        {
            "id": "dl-album-2",
            "client_id": "client-1",
            "title": "Album Two",
            "artist": "Artist Two",
            "item_type": "album",
            "status": DownloadStatus.DOWNLOADING.value,
            "track_id": None,
            "album_id": "A2",
        }
    )

    client, headers = _client_and_headers(test_db, test_config)
    resp = client.get("/api/library/in-progress", headers=headers)
    assert resp.status_code == 200
    assert resp.json() == {
        "track_ids": ["T1"],
        "album_ids": ["A1", "A2"],
        "album_download_ids": ["A2"],
        "artist_ids": ["R1", "R2"],
    }


def test_in_progress_endpoint_empty(test_db: Database, test_config: Config) -> None:
    """GET /api/library/in-progress returns four empty lists when no live downloads exist."""
    _seed_catalog(test_db)
    client, headers = _client_and_headers(test_db, test_config)
    resp = client.get("/api/library/in-progress", headers=headers)
    assert resp.status_code == 200
    assert resp.json() == {
        "track_ids": [],
        "album_ids": [],
        "album_download_ids": [],
        "artist_ids": [],
    }


def test_cutoff_unmet_counts(test_db: Database, test_config: Config) -> None:
    """cutoff_unmet_track_count counts distinct tracks with cutoff_met=0 on artists and albums."""
    test_db.upsert_library_artist({"id": "R1", "name": "Artist One", "clean_name": "artist one"})
    test_db.upsert_library_album({"id": "A1", "artist_id": "R1", "title": "Album One", "clean_name": "album one"})
    test_db.upsert_library_album({"id": "A2", "artist_id": "R1", "title": "Album Two", "clean_name": "album two"})

    test_db.upsert_library_track({"id": "T1", "artist_id": "R1", "album_id": "A1", "title": "Unmet", "track_number": 1})
    test_db.upsert_library_track({"id": "T2", "artist_id": "R1", "album_id": "A1", "title": "Met", "track_number": 2})
    test_db.upsert_library_track({"id": "T3", "artist_id": "R1", "album_id": "A1", "title": "No File", "track_number": 3})
    test_db.upsert_library_track({"id": "T4", "artist_id": "R1", "album_id": "A2", "title": "A2 Met", "track_number": 1})

    test_db.upsert_library_file({
        "id": "F1", "track_id": "T1", "file_path": "/music/t1.mp3",
        "relative_path": "t1.mp3", "codec": "MP3", "quality_name": "MP3-320", "cutoff_met": 0,
    })
    test_db.upsert_library_file({
        "id": "F2", "track_id": "T2", "file_path": "/music/t2.flac",
        "relative_path": "t2.flac", "codec": "FLAC", "quality_name": "FLAC", "cutoff_met": 1,
    })
    test_db.upsert_library_file({
        "id": "F4", "track_id": "T4", "file_path": "/music/t4.flac",
        "relative_path": "t4.flac", "codec": "FLAC", "quality_name": "FLAC", "cutoff_met": 1,
    })

    client, headers = _client_and_headers(test_db, test_config)

    artists_paged = client.get("/api/library/artists/paged", headers=headers)
    assert artists_paged.status_code == 200
    assert artists_paged.json()["records"][0]["cutoff_unmet_track_count"] == 1

    artist_detail = client.get("/api/library/artists/R1", headers=headers)
    assert artist_detail.status_code == 200
    artist_json = artist_detail.json()
    assert artist_json["cutoff_unmet_track_count"] == 1
    assert {a["id"]: a["cutoff_unmet_track_count"] for a in artist_json["albums"]} == {"A1": 1, "A2": 0}

    albums_paged = client.get("/api/library/albums/paged", headers=headers)
    assert albums_paged.status_code == 200
    assert {a["id"]: a["cutoff_unmet_track_count"] for a in albums_paged.json()["records"]} == {"A1": 1, "A2": 0}

    album_detail = client.get("/api/library/albums/A1", headers=headers)
    assert album_detail.status_code == 200
    assert album_detail.json()["cutoff_unmet_track_count"] == 1


def test_missing_monitored_track_counts_endpoints(test_db: Database, test_config: Config) -> None:
    """missing_track_count on paged and detail endpoints counts only monitored tracks on monitored albums."""
    test_db.upsert_library_artist({"id": "R1", "name": "Artist One", "clean_name": "artist one", "monitored": True})
    test_db.upsert_library_album({"id": "A1", "artist_id": "R1", "title": "Monitored Album", "clean_name": "monitored album", "monitored": True})
    test_db.upsert_library_album({"id": "A2", "artist_id": "R1", "title": "Unmonitored Album", "clean_name": "unmonitored album", "monitored": False})

    test_db.upsert_library_track({"id": "T1", "artist_id": "R1", "album_id": "A1", "title": "Filed", "track_number": 1, "monitored": True})
    test_db.upsert_library_track({"id": "T2", "artist_id": "R1", "album_id": "A1", "title": "Missing Mon", "track_number": 2, "monitored": True})
    test_db.upsert_library_track({"id": "T3", "artist_id": "R1", "album_id": "A1", "title": "Missing Unmon", "track_number": 3, "monitored": False})
    test_db.upsert_library_track({"id": "T4", "artist_id": "R1", "album_id": "A2", "title": "Unmon Album Track", "track_number": 1, "monitored": True})

    test_db.upsert_library_file({
        "id": "F1", "track_id": "T1", "file_path": "/music/t1.flac",
        "relative_path": "t1.flac", "codec": "FLAC", "quality_name": "FLAC", "cutoff_met": 1,
    })

    client, headers = _client_and_headers(test_db, test_config)

    artists_paged = client.get("/api/library/artists/paged", headers=headers)
    assert artists_paged.status_code == 200
    assert artists_paged.json()["records"][0]["missing_track_count"] == 1

    artist_detail = client.get("/api/library/artists/R1", headers=headers)
    assert artist_detail.status_code == 200
    artist_json = artist_detail.json()
    assert artist_json["missing_track_count"] == 1
    assert {a["id"]: a["missing_track_count"] for a in artist_json["albums"]} == {"A1": 1, "A2": 0}

    albums_paged = client.get("/api/library/albums/paged", headers=headers)
    assert albums_paged.status_code == 200
    assert {a["id"]: a["missing_track_count"] for a in albums_paged.json()["records"]} == {"A1": 1, "A2": 0}

    album_detail = client.get("/api/library/albums/A1", headers=headers)
    assert album_detail.status_code == 200
    assert album_detail.json()["missing_track_count"] == 1
