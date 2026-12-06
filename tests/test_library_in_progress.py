"""Tests for library in_progress flags driven by active_downloads."""

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import pytest

from trackseerr.api.app import create_app
from trackseerr.api.dependencies import get_config, get_db
from trackseerr.auth import create_session_token, get_or_create_secret_key
from trackseerr.config import Config
from trackseerr.library_activity import annotate_in_progress, in_progress_ids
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
    tracks = [{"id": "T1", "album_id": "A1"}, {"id": "T2", "album_id": "A1"}, {"id": "T3", "album_id": "A2"}]
    albums = [{"id": "A1"}, {"id": "A2"}]
    artists = [{"id": "R1"}, {"id": "R2"}]

    annotate_in_progress(test_db, "track", tracks, ids)
    annotate_in_progress(test_db, "album", albums, ids)
    annotate_in_progress(test_db, "artist", artists, ids)

    assert [t["in_progress"] for t in tracks] == [True, False, False]
    assert [a["in_progress"] for a in albums] == [True, False]
    assert [r["in_progress"] for r in artists] == [True, False]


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
    tracks = [{"id": "T1", "album_id": "A1"}, {"id": "T2", "album_id": "A1"}, {"id": "T3", "album_id": "A2"}]
    albums = [{"id": "A1"}, {"id": "A2"}]
    artists = [{"id": "R1"}, {"id": "R2"}]

    annotate_in_progress(test_db, "track", tracks, ids)
    annotate_in_progress(test_db, "album", albums, ids)
    annotate_in_progress(test_db, "artist", artists, ids)

    assert [t["in_progress"] for t in tracks] == [True, True, False]
    assert [a["in_progress"] for a in albums] == [True, False]
    assert [r["in_progress"] for r in artists] == [True, False]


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


def test_routes_expose_in_progress(test_db: Database, test_config: Config) -> None:
    """Paged and detail library routes return in_progress=True on active items and False elsewhere."""
    _seed_catalog(test_db)
    test_db.create_active_download(
        {
            "id": "dl-route-1",
            "client_id": "client-1",
            "title": "Track One",
            "artist": "Artist One",
            "item_type": "track",
            "status": DownloadStatus.IMPORTING.value,
            "track_id": "T1",
            "album_id": "A1",
        }
    )

    app = create_app(db=test_db, config=test_config)
    app.dependency_overrides[get_db] = lambda: test_db
    app.dependency_overrides[get_config] = lambda: test_config
    client = TestClient(app)
    headers = _admin_headers(test_db, test_config)

    albums_resp = client.get("/api/library/albums/paged", headers=headers)
    assert albums_resp.status_code == 200
    albums_by_id: dict[str, Any] = {item["id"]: item for item in albums_resp.json()["records"]}
    assert albums_by_id["A1"]["in_progress"] is True
    assert albums_by_id["A2"]["in_progress"] is False

    tracks_resp = client.get("/api/library/tracks/paged", params={"album_id": "A1"}, headers=headers)
    assert tracks_resp.status_code == 200
    tracks_by_id: dict[str, Any] = {item["id"]: item for item in tracks_resp.json()["records"]}
    assert tracks_by_id["T1"]["in_progress"] is True
    assert tracks_by_id["T2"]["in_progress"] is False

    artists_resp = client.get("/api/library/artists/paged", headers=headers)
    assert artists_resp.status_code == 200
    artists_by_id: dict[str, Any] = {item["id"]: item for item in artists_resp.json()["records"]}
    assert artists_by_id["R1"]["in_progress"] is True
    assert artists_by_id["R2"]["in_progress"] is False

    artist_detail = client.get("/api/library/artists/R1", headers=headers)
    assert artist_detail.status_code == 200
    artist_json = artist_detail.json()
    assert artist_json["in_progress"] is True
    assert {a["id"]: a["in_progress"] for a in artist_json["albums"]} == {"A1": True}

    album_detail = client.get("/api/library/albums/A1", headers=headers)
    assert album_detail.status_code == 200
    album_json = album_detail.json()
    assert album_json["in_progress"] is True
    assert {t["id"]: t["in_progress"] for t in album_json["tracks"]} == {"T1": True, "T2": False}
