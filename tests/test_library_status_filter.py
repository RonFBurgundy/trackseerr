"""Tests for the library status-light filter in library_paging and browse routes."""

from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from trackseerr import library_paging
from trackseerr.api.app import create_app
from trackseerr.api.dependencies import get_config, get_db
from trackseerr.auth import create_session_token, get_or_create_secret_key
from trackseerr.config import Config
from trackseerr.storage import Database


@pytest.fixture
def test_db():
    db = Database(":memory:")
    yield db
    db.close()


@pytest.fixture
def test_config(tmp_path):
    return Config(plex_url="http://127.0.0.1:32400", plex_token="t", data_dir=str(tmp_path))


@pytest.fixture
def api(test_db, test_config):
    app = create_app(db=test_db, config=test_config)
    app.dependency_overrides[get_db] = lambda: test_db
    app.dependency_overrides[get_config] = lambda: test_config
    return TestClient(app)


@pytest.fixture
def admin_h(test_db, test_config):
    user = test_db.upsert_user("admin-1", "admin_user", "admin@plex.tv", is_admin=True)
    secret = get_or_create_secret_key(data_dir=test_config.data_dir)
    token = create_session_token(
        user_id=user["id"], username=user["username"], is_admin=user["is_admin"], secret_key=secret
    )
    test_db.create_session(token, user["id"], {"auth": "test"})
    return {"Authorization": f"Bearer {token}"}


def _seed_status_library(db: Database) -> None:
    # R1: monitored, has complete A1, upgrade A2, missing+active A3
    db.upsert_library_artist({"id": "R1", "name": "Alpha Artist", "monitored": True})
    # R2: unmonitored, no files, future-dated A4
    db.upsert_library_artist({"id": "R2", "name": "Beta Artist", "monitored": False})
    # R3: monitored, ended, complete A5
    db.upsert_library_artist({"id": "R3", "name": "Gamma Artist", "monitored": True, "end_year": 2015})

    db.upsert_library_album(
        {"id": "A1", "artist_id": "R1", "title": "Complete Album", "release_date": "2020-01-01", "year": 2020, "monitored": True}
    )
    db.upsert_library_album(
        {"id": "A2", "artist_id": "R1", "title": "Upgrade Album", "release_date": "2021-01-01", "year": 2021, "monitored": True}
    )
    db.upsert_library_album(
        {"id": "A3", "artist_id": "R1", "title": "Missing Album", "release_date": "2022-01-01", "year": 2022, "monitored": True}
    )
    db.upsert_library_album(
        {"id": "A4", "artist_id": "R2", "title": "Future Album", "release_date": "2099-01-01", "year": 2099, "monitored": False}
    )
    db.upsert_library_album(
        {"id": "A5", "artist_id": "R3", "title": "Ended Complete", "release_date": "2010-01-01", "year": 2010, "monitored": True}
    )
    # A6: future-dated album of monitored artist R1
    db.upsert_library_album(
        {"id": "A6", "artist_id": "R1", "title": "Monitored Future", "release_date": "2099-01-01", "year": 2099, "monitored": True}
    )
    # A7: unmonitored owned album (with below-cutoff file) of unmonitored artist R2
    db.upsert_library_album(
        {"id": "A7", "artist_id": "R2", "title": "Unmonitored Owned", "release_date": "2019-01-01", "year": 2019, "monitored": False}
    )

    tracks = [
        ("T1", "A1", "R1", "Track 1", 1, True),
        ("T2", "A1", "R1", "Track 2", 2, True),
        ("T3", "A2", "R1", "Track 3", 1, True),
        ("T4", "A2", "R1", "Track 4", 2, True),
        ("T5", "A3", "R1", "Track 5", 1, True),
        ("T6", "A3", "R1", "Track 6", 2, True),
        ("T7", "A4", "R2", "Track 7", 1, False),
        ("T8", "A5", "R3", "Track 8", 1, True),
        ("T9", "A6", "R1", "Track 9", 1, True),
        ("T10", "A7", "R2", "Track 10", 1, False),
    ]
    for tid, aid, arid, title, num, mon in tracks:
        db.upsert_library_track(
            {"id": tid, "album_id": aid, "artist_id": arid, "title": title, "track_number": num, "monitored": mon}
        )

    files = [
        ("F1", "T1", 1),
        ("F2", "T2", 1),
        ("F3", "T3", 0),  # below cutoff
        ("F4", "T4", 1),
        ("F5", "T5", 1),
        ("F8", "T8", 1),
        ("F10", "T10", 0),  # unmonitored owned, below cutoff
    ]
    for fid, tid, cutoff_met in files:
        db.upsert_library_file(
            {
                "id": fid,
                "track_id": tid,
                "file_path": f"/music/{tid}.flac",
                "relative_path": f"{tid}.flac",
                "codec": "FLAC",
                "quality_name": "FLAC",
                "size_bytes": 10_000_000,
                "cutoff_met": cutoff_met,
            }
        )

    with db._lock:
        db.conn.execute("UPDATE library_artists SET end_year = ? WHERE id = ?", (2015, "R3"))
        db.conn.execute(
            "INSERT INTO download_clients (id, name, driver_type, host_url) VALUES (?, ?, ?, ?)",
            ("client-1", "Deezer", "deezer", "http://localhost"),
        )
        db.conn.execute(
            """
            INSERT INTO active_downloads (
                id, client_id, title, artist, item_type, status, track_id, album_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ("dl-1", "client-1", "Track 6", "Alpha Artist", "track", "downloading", "T6", "A3"),
        )
        db.conn.commit()


@pytest.fixture
def status_db(test_db):
    _seed_status_library(test_db)
    return test_db


@pytest.mark.parametrize(
    ("status_val", "expected_ids"),
    [
        ("monitored", {"R1", "R3"}),
        ("unmonitored", {"R2"}),
        ("missing", {"R1"}),
        ("upgrade", {"R1"}),
        ("done", {"R3"}),
        ("active", {"R1"}),
        ("upcoming", {"R1", "R2"}),
        ("ended", {"R3"}),
    ],
)
def test_page_library_artists_status(status_db, status_val, expected_ids):
    rows, total = library_paging.page_library(
        status_db, "artists", 1, 50, "name", "asc", status=status_val
    )
    assert {r["id"] for r in rows} == expected_ids
    assert total == len(expected_ids)


@pytest.mark.parametrize(
    ("status_val", "expected_ids"),
    [
        ("monitored", {"A1", "A2", "A3", "A5", "A6"}),
        ("unmonitored", {"A7"}),
        ("missing", {"A3", "A6"}),
        ("upgrade", {"A2"}),
        ("done", {"A1", "A5"}),
        ("active", {"A3"}),
        ("upcoming", {"A6"}),
    ],
)
def test_page_library_albums_status(status_db, status_val, expected_ids):
    rows, total = library_paging.page_library(
        status_db, "albums", 1, 50, "title", "asc", status=status_val
    )
    assert {r["id"] for r in rows} == expected_ids
    assert total == len(expected_ids)


@pytest.mark.parametrize(
    ("status_val", "expected_ids"),
    [
        ("monitored", {"T1", "T2", "T3", "T4", "T5", "T6", "T8", "T9"}),
        ("unmonitored", {"T10"}),
        ("missing", {"T6", "T9"}),
        ("upgrade", {"T3"}),
        ("done", {"T1", "T2", "T4", "T5", "T8"}),
        ("active", {"T6"}),
        ("upcoming", {"T9"}),
    ],
)
def test_page_library_tracks_status(status_db, status_val, expected_ids):
    rows, total = library_paging.page_library(
        status_db, "tracks", 1, 50, "title", "asc", status=status_val
    )
    assert {r["id"] for r in rows} == expected_ids
    assert total == len(expected_ids)


def test_status_routes_and_422(api, status_db, admin_h):
    res_artists = api.get("/api/library/artists/paged", headers=admin_h, params={"status": "ended"})
    assert res_artists.status_code == 200, res_artists.text
    assert [r["id"] for r in res_artists.json()["records"]] == ["R3"]

    res_albums = api.get("/api/library/albums/paged", headers=admin_h, params={"status": "upgrade"})
    assert res_albums.status_code == 200, res_albums.text
    assert [r["id"] for r in res_albums.json()["records"]] == ["A2"]

    res_tracks = api.get("/api/library/tracks/paged", headers=admin_h, params={"status": "missing"})
    assert res_tracks.status_code == 200, res_tracks.text
    assert [r["id"] for r in res_tracks.json()["records"]] == ["T6", "T9"]

    res_index = api.get("/api/library/artists/index", headers=admin_h, params={"status": "done"})
    assert res_index.status_code == 200, res_index.text
    assert res_index.json()["total"] == 1

    res_bogus = api.get("/api/library/tracks/paged", headers=admin_h, params={"status": "bogus"})
    assert res_bogus.status_code == 422

    res_bogus_idx = api.get("/api/library/albums/index", headers=admin_h, params={"status": "ended"})
    assert res_bogus_idx.status_code == 422


def test_status_lidarr_returns_409(api, status_db, admin_h):
    with patch("trackseerr.api.routes.library.browse._is_lidarr", return_value=True):
        for path in (
            "/api/library/artists/paged",
            "/api/library/artists/index",
            "/api/library/albums/paged",
            "/api/library/albums/index",
            "/api/library/tracks/paged",
            "/api/library/tracks/index",
        ):
            res = api.get(path, headers=admin_h, params={"status": "missing"})
            assert res.status_code == 409, (path, res.text)


def test_artists_without_albums_or_tracks_are_hidden(test_db):
    test_db.upsert_library_artist({"id": "R-ALBUM", "name": "Album Artist", "monitored": True})
    test_db.upsert_library_album(
        {"id": "A1", "artist_id": "R-ALBUM", "title": "Owned Album", "release_date": "2020-01-01", "year": 2020, "monitored": True}
    )

    from trackseerr.clients.mbid_enricher import VARIOUS_ARTISTS_MBID
    test_db.upsert_library_artist({"id": "R-VA", "name": "Various Artists", "mbid": VARIOUS_ARTISTS_MBID, "monitored": False})
    test_db.upsert_library_album(
        {"id": "A-VA", "artist_id": "R-VA", "title": "VA Compilation", "release_date": "2020-01-01", "year": 2020, "monitored": False}
    )

    test_db.upsert_library_artist({"id": "R-TRACK", "name": "Track Only Artist", "monitored": False})
    test_db.upsert_library_track(
        {"id": "T1", "artist_id": "R-TRACK", "album_id": "A-VA", "title": "Standalone Track", "monitored": False}
    )

    test_db.upsert_library_artist({"id": "R-CREDIT", "name": "Credited Only Artist", "monitored": False})

    rows, total = library_paging.page_library(test_db, "artists", 1, 50, "name", "asc")
    assert {r["id"] for r in rows} == {"R-ALBUM", "R-TRACK", "R-VA"}
    assert total == 3

    unmon_rows, unmon_total = library_paging.page_library(
        test_db, "artists", 1, 50, "name", "asc", status="unmonitored"
    )
    assert {r["id"] for r in unmon_rows} == {"R-TRACK", "R-VA"}
    assert unmon_total == 2

    stats = test_db.get_library_stats()
    assert stats["artist_count"] == 3
    assert stats["monitored_artist_count"] == 1
    assert stats["unmonitored_artist_count"] == 2


def test_unmonitored_missing_track_is_done_not_missing(test_db):
    """An album whose only missing track is unmonitored is done, not missing (and same for its artist)."""
    test_db.upsert_library_artist({"id": "R-UNMON", "name": "Unmonitored Missing Artist", "monitored": True})
    test_db.upsert_library_album(
        {
            "id": "A-UNMON",
            "artist_id": "R-UNMON",
            "title": "Album With Unmonitored Bonus",
            "release_date": "2020-01-01",
            "year": 2020,
            "monitored": True,
        }
    )
    test_db.upsert_library_track(
        {"id": "T-FILED", "album_id": "A-UNMON", "artist_id": "R-UNMON", "title": "Main Track", "track_number": 1, "monitored": True}
    )
    test_db.upsert_library_track(
        {"id": "T-UNMON", "album_id": "A-UNMON", "artist_id": "R-UNMON", "title": "Bonus Track", "track_number": 2, "monitored": False}
    )
    test_db.upsert_library_file(
        {
            "id": "F-FILED",
            "track_id": "T-FILED",
            "file_path": "/music/main.flac",
            "relative_path": "main.flac",
            "codec": "FLAC",
            "quality_name": "FLAC",
            "size_bytes": 10_000_000,
            "cutoff_met": 1,
        }
    )

    alb_missing, _ = library_paging.page_library(test_db, "albums", 1, 50, "title", "asc", status="missing")
    alb_done, _ = library_paging.page_library(test_db, "albums", 1, 50, "title", "asc", status="done")
    assert {r["id"] for r in alb_missing} == set()
    assert {r["id"] for r in alb_done} == {"A-UNMON"}

    art_missing, _ = library_paging.page_library(test_db, "artists", 1, 50, "name", "asc", status="missing")
    art_done, _ = library_paging.page_library(test_db, "artists", 1, 50, "name", "asc", status="done")
    assert {r["id"] for r in art_missing} == set()
    assert {r["id"] for r in art_done} == {"R-UNMON"}
