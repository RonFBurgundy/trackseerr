"""POST /api/library/albums/{id}/delete-files: recycles an album's files and keeps the album and tracks."""

from pathlib import Path
from unittest.mock import patch

from tests.test_library_api import (  # noqa: F401
    _auth_headers,
    _create_minimal_flac,
    app_and_client,
    seeded_users,
    test_config,
    test_db,
)


def _seed(test_db, tmp_path: Path) -> None:
    test_db.update_media_management_settings(
        {"root_folder_path": str(tmp_path), "recycle_bin_path": str(tmp_path / "bin")}
    )
    test_db.upsert_library_artist({"id": "art-1", "name": "Artist 1"})
    test_db.upsert_library_album({"id": "alb-1", "artist_id": "art-1", "title": "Album 1", "monitored": True})
    test_db.upsert_library_track(
        {"id": "trk-1", "album_id": "alb-1", "artist_id": "art-1", "title": "Track 1", "monitored": True}
    )


def test_delete_files_recycles_and_keeps_album_and_tracks(
    app_and_client, test_db, test_config, seeded_users, tmp_path: Path
):
    _, client = app_and_client
    headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    _seed(test_db, tmp_path)
    song = tmp_path / "song.flac"
    _create_minimal_flac(song)
    test_db.upsert_library_file({"id": "fl-1", "track_id": "trk-1", "file_path": str(song)})

    with patch("trackseerr.api.routes.library.albums.request_library_refresh") as refresh:
        resp = client.post("/api/library/albums/alb-1/delete-files", headers=headers)

    assert resp.status_code == 200
    assert resp.json() == {"deleted": 1, "kept": [], "skipped": 0, "unmonitored": 0}
    assert not song.exists()
    assert any((tmp_path / "bin").rglob("song.flac"))
    assert test_db.get_library_file("fl-1") is None
    assert test_db.get_library_album("alb-1") is not None
    track = test_db.get_library_track("trk-1")
    assert track is not None and track["monitored"] is True
    refresh.assert_called_once()


def test_delete_files_keeps_file_in_client_folder(
    app_and_client, test_db, test_config, seeded_users, tmp_path: Path
):
    _, client = app_and_client
    headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    _seed(test_db, tmp_path)
    seeding = tmp_path / "downloads" / "song.flac"
    seeding.parent.mkdir()
    _create_minimal_flac(seeding)
    test_db.upsert_library_file({"id": "fl-1", "track_id": "trk-1", "file_path": str(seeding)})

    with patch("trackseerr.api.routes.library._shared._client_roots", return_value=[seeding.parent]), patch(
        "trackseerr.api.routes.library.albums.request_library_refresh"
    ):
        resp = client.post("/api/library/albums/alb-1/delete-files", headers=headers)

    assert resp.status_code == 200
    body = resp.json()
    assert body["deleted"] == 0
    assert len(body["kept"]) == 1
    assert body["kept"][0]["path"] == str(seeding)
    assert "download folder" in body["kept"][0]["reason"]
    assert seeding.exists()
    assert test_db.get_library_file("fl-1") is not None
    assert test_db.get_library_album("alb-1") is not None


def test_delete_files_unknown_album_404(app_and_client, test_db, test_config, seeded_users):
    _, client = app_and_client
    headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    resp = client.post("/api/library/albums/nope/delete-files", headers=headers)
    assert resp.status_code == 404


def test_delete_files_requires_admin(app_and_client, test_db, test_config, seeded_users, tmp_path: Path):
    _, client = app_and_client
    _seed(test_db, tmp_path)
    headers = _auth_headers(seeded_users["alice"], test_db, test_config)
    resp = client.post("/api/library/albums/alb-1/delete-files", headers=headers)
    assert resp.status_code in (401, 403)


def _seed_two_tracks(test_db, tmp_path: Path) -> tuple[Path, Path]:
    _seed(test_db, tmp_path)
    test_db.upsert_library_track(
        {"id": "trk-2", "album_id": "alb-1", "artist_id": "art-1", "title": "Track 2", "monitored": True}
    )
    a, b = tmp_path / "a.flac", tmp_path / "b.flac"
    _create_minimal_flac(a)
    _create_minimal_flac(b)
    test_db.upsert_library_file({"id": "fl-1", "track_id": "trk-1", "file_path": str(a)})
    test_db.upsert_library_file({"id": "fl-2", "track_id": "trk-2", "file_path": str(b)})
    return a, b


def test_delete_selected_files_only(app_and_client, test_db, test_config, seeded_users, tmp_path: Path):
    _, client = app_and_client
    headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    a, b = _seed_two_tracks(test_db, tmp_path)

    with patch("trackseerr.api.routes.library.albums.request_library_refresh"):
        resp = client.post("/api/library/albums/alb-1/delete-files", headers=headers, json={"file_ids": ["fl-2"]})

    assert resp.status_code == 200
    assert resp.json() == {"deleted": 1, "kept": [], "skipped": 0, "unmonitored": 0}
    assert a.exists() and not b.exists()
    assert test_db.get_library_file("fl-1") is not None
    assert test_db.get_library_file("fl-2") is None


def test_delete_ignores_files_from_other_albums(app_and_client, test_db, test_config, seeded_users, tmp_path: Path):
    _, client = app_and_client
    headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    a, _b = _seed_two_tracks(test_db, tmp_path)
    test_db.upsert_library_album({"id": "alb-2", "artist_id": "art-1", "title": "Album 2", "monitored": True})
    test_db.upsert_library_track(
        {"id": "trk-3", "album_id": "alb-2", "artist_id": "art-1", "title": "Track 3", "monitored": True}
    )
    other = tmp_path / "other.flac"
    _create_minimal_flac(other)
    test_db.upsert_library_file({"id": "fl-3", "track_id": "trk-3", "file_path": str(other)})

    with patch("trackseerr.api.routes.library.albums.request_library_refresh"):
        resp = client.post(
            "/api/library/albums/alb-1/delete-files", headers=headers, json={"file_ids": ["fl-1", "fl-3", "nope"]}
        )

    assert resp.status_code == 200
    assert resp.json() == {"deleted": 1, "kept": [], "skipped": 2, "unmonitored": 0}
    assert not a.exists()
    assert other.exists()
    assert test_db.get_library_file("fl-3") is not None


def test_delete_without_body_still_deletes_all(app_and_client, test_db, test_config, seeded_users, tmp_path: Path):
    _, client = app_and_client
    headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    a, b = _seed_two_tracks(test_db, tmp_path)

    with patch("trackseerr.api.routes.library.albums.request_library_refresh"):
        resp = client.post("/api/library/albums/alb-1/delete-files", headers=headers)

    assert resp.status_code == 200
    assert resp.json()["deleted"] == 2
    assert not a.exists() and not b.exists()


def test_delete_selected_and_unmonitor(app_and_client, test_db, test_config, seeded_users, tmp_path: Path):
    _, client = app_and_client
    headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    _seed_two_tracks(test_db, tmp_path)

    with patch("trackseerr.api.routes.library.albums.request_library_refresh"):
        resp = client.post(
            "/api/library/albums/alb-1/delete-files", headers=headers, json={"file_ids": ["fl-2"], "unmonitor": True}
        )

    assert resp.status_code == 200
    assert resp.json()["deleted"] == 1 and resp.json()["unmonitored"] == 1
    assert test_db.get_library_track("trk-2")["monitored"] in (False, 0)
    assert test_db.get_library_track("trk-1")["monitored"] in (True, 1)
    assert test_db.get_library_album("alb-1")["monitored"] in (True, 1)


def test_unmonitor_skips_kept_files(app_and_client, test_db, test_config, seeded_users, tmp_path: Path):
    _, client = app_and_client
    headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    _seed(test_db, tmp_path)
    seeding = tmp_path / "downloads" / "song.flac"
    seeding.parent.mkdir()
    _create_minimal_flac(seeding)
    test_db.upsert_library_file({"id": "fl-1", "track_id": "trk-1", "file_path": str(seeding)})

    with patch("trackseerr.api.routes.library._shared._client_roots", return_value=[seeding.parent]), patch(
        "trackseerr.api.routes.library.albums.request_library_refresh"
    ):
        resp = client.post("/api/library/albums/alb-1/delete-files", headers=headers, json={"unmonitor": True})

    assert resp.status_code == 200
    assert resp.json()["deleted"] == 0 and resp.json()["unmonitored"] == 0
    assert test_db.get_library_track("trk-1")["monitored"] in (True, 1)
    assert test_db.get_library_album("alb-1")["monitored"] in (True, 1)


def test_unmonitor_all_tracks_unmonitors_album(app_and_client, test_db, test_config, seeded_users, tmp_path: Path):
    _, client = app_and_client
    headers = _auth_headers(seeded_users["admin"], test_db, test_config)
    _seed_two_tracks(test_db, tmp_path)

    with patch("trackseerr.api.routes.library.albums.request_library_refresh"):
        resp = client.post("/api/library/albums/alb-1/delete-files", headers=headers, json={"unmonitor": True})

    assert resp.json()["unmonitored"] == 2
    assert test_db.get_library_album("alb-1")["monitored"] in (False, 0)
