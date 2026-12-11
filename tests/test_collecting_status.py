"""'Getting it myself' status bucket, per-record counts and track row flag (native mode)."""

from collections.abc import Generator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from trackseerr.api.app import create_app
from trackseerr.api.dependencies import get_config, get_db
from trackseerr.auth import create_session_token, get_or_create_secret_key
from trackseerr.config import Config
from trackseerr.storage import Database


@pytest.fixture
def db(tmp_path: Path) -> Generator[Database, None, None]:
    database = Database(str(tmp_path / "collecting_status.db"))
    (tmp_path / "music").mkdir(exist_ok=True)
    database.update_media_management_settings({"root_folder_path": str(tmp_path / "music"), "library_mode": "native"})
    try:
        yield database
    finally:
        database.close()


@pytest.fixture
def config(tmp_path: Path) -> Config:
    return Config(plex_url="http://127.0.0.1:32400", plex_token="t", data_dir=str(tmp_path))


def _seed(db: Database) -> None:
    """Artist A: alb-c (collecting, 2 missing tracks), alb-m (plain missing, 1 track). Artist B: alb-o (missing only)."""
    db.upsert_library_artist({"id": "art-a", "name": "Artist A", "monitored": True})
    db.upsert_library_artist({"id": "art-b", "name": "Artist B", "monitored": True})
    for alb, art, title in (("alb-c", "art-a", "Collect"), ("alb-m", "art-a", "Plain"), ("alb-o", "art-b", "Other")):
        db.upsert_library_album({"id": alb, "artist_id": art, "title": title, "year": 2000, "monitored": True})
    for tid, alb, art in (
        ("t-c1", "alb-c", "art-a"),
        ("t-c2", "alb-c", "art-a"),
        ("t-m1", "alb-m", "art-a"),
        ("t-o1", "alb-o", "art-b"),
    ):
        db.upsert_library_track(
            {"id": tid, "album_id": alb, "artist_id": art, "title": tid, "track_number": 1, "disc_number": 1, "monitored": True}
        )
    assert db.set_album_collecting("alb-c", True)


def _client(db: Database, config: Config) -> tuple[TestClient, dict[str, str]]:
    app = create_app(db=db, config=config)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_config] = lambda: config
    user = db.upsert_user("a-1", "admin_user", "u@example.com", is_admin=True)
    secret = get_or_create_secret_key(data_dir=config.data_dir)
    token = create_session_token(user_id=user["id"], username=user["username"], is_admin=True, secret_key=secret)
    db.create_session(token, user["id"], {"auth": "test"})
    return TestClient(app), {"Authorization": f"Bearer {token}"}


def _ids(res) -> set[str]:
    assert res.status_code == 200, res.text
    return {str(r["id"]) for r in res.json()["records"]}


def test_album_buckets(db: Database, config: Config) -> None:
    _seed(db)
    client, h = _client(db, config)
    assert _ids(client.get("/api/library/albums/paged?status=collecting", headers=h)) == {"alb-c"}
    assert _ids(client.get("/api/library/albums/paged?status=missing", headers=h)) == {"alb-m", "alb-o"}


def test_track_buckets(db: Database, config: Config) -> None:
    _seed(db)
    client, h = _client(db, config)
    assert _ids(client.get("/api/library/tracks/paged?status=collecting", headers=h)) == {"t-c1", "t-c2"}
    assert _ids(client.get("/api/library/tracks/paged?status=missing", headers=h)) == {"t-m1", "t-o1"}


def test_artist_buckets(db: Database, config: Config) -> None:
    _seed(db)
    client, h = _client(db, config)
    assert _ids(client.get("/api/library/artists/paged?status=collecting", headers=h)) == {"art-a"}
    # Artist A still has a plain missing album; Artist B is missing too.
    assert _ids(client.get("/api/library/artists/paged?status=missing", headers=h)) == {"art-a", "art-b"}


def test_artist_with_only_collecting_missing_leaves_missing_bucket(db: Database, config: Config) -> None:
    _seed(db)
    db.conn.execute("UPDATE library_albums SET monitored = 0 WHERE id = 'alb-m'")
    db.conn.commit()
    client, h = _client(db, config)
    assert _ids(client.get("/api/library/artists/paged?status=missing", headers=h)) == {"art-b"}
    assert _ids(client.get("/api/library/artists/paged?status=collecting", headers=h)) == {"art-a"}


def test_counts_on_lists_and_details(db: Database, config: Config) -> None:
    _seed(db)
    client, h = _client(db, config)
    artists = {r["id"]: r for r in client.get("/api/library/artists/paged", headers=h).json()["records"]}
    assert artists["art-a"]["missing_track_count"] == 3
    assert artists["art-a"]["collecting_missing_track_count"] == 2
    assert artists["art-b"]["collecting_missing_track_count"] == 0
    albums = {r["id"]: r for r in client.get("/api/library/albums/paged", headers=h).json()["records"]}
    assert albums["alb-c"]["collecting_missing_track_count"] == 2
    assert albums["alb-m"]["collecting_missing_track_count"] == 0

    art = client.get("/api/library/artists/art-a", headers=h).json()
    assert art["collecting_missing_track_count"] == 2
    assert {a["id"]: a["collecting_missing_track_count"] for a in art["albums"]} == {"alb-c": 2, "alb-m": 0}
    alb = client.get("/api/library/albums/alb-c", headers=h).json()
    assert alb["collecting_missing_track_count"] == 2


def test_album_collecting_on_track_rows(db: Database, config: Config) -> None:
    _seed(db)
    client, h = _client(db, config)
    rows = {r["id"]: r for r in client.get("/api/library/tracks/paged", headers=h).json()["records"]}
    assert rows["t-c1"]["album_collecting"] is True
    assert rows["t-m1"]["album_collecting"] is False


def test_unknown_status_still_rejected(db: Database, config: Config) -> None:
    _seed(db)
    client, h = _client(db, config)
    assert client.get("/api/library/albums/paged?status=bogus", headers=h).status_code >= 400


def test_lidarr_mode_rejects_status_filter(db: Database, config: Config) -> None:
    _seed(db)
    db.update_media_management_settings({"library_mode": "lidarr"})
    client, h = _client(db, config)
    res = client.get("/api/library/tracks/paged?status=collecting", headers=h)
    assert res.status_code == 409


def test_done_buckets_exclude_collecting_missing(db: Database, config: Config) -> None:
    """A partially owned album/artist with missing tracks on a 'Getting it myself' album is never Done."""
    _seed(db)
    db.upsert_library_file({"id": "f-c1", "track_id": "t-c1", "file_path": "/music/c1.flac", "quality_name": "FLAC"})
    db.conn.execute("UPDATE library_albums SET monitored = 0 WHERE id = 'alb-m'")
    db.conn.commit()
    client, h = _client(db, config)
    assert _ids(client.get("/api/library/albums/paged?status=done", headers=h)) == set()
    assert _ids(client.get("/api/library/artists/paged?status=done", headers=h)) == set()
    # Fully owned once the collecting album is complete.
    db.upsert_library_file({"id": "f-c2", "track_id": "t-c2", "file_path": "/music/c2.flac", "quality_name": "FLAC"})
    assert _ids(client.get("/api/library/albums/paged?status=done", headers=h)) == {"alb-c"}
    assert _ids(client.get("/api/library/artists/paged?status=done", headers=h)) == {"art-a"}
