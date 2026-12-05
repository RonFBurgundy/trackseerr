"""Unit tests for Lidarr REST API client extensions and LidarrMigrationJob."""

import time
from typing import Any
from unittest.mock import MagicMock, patch

import httpx
import pytest

from trackseerr.clients.lidarr import LidarrApiError, LidarrClient
from trackseerr.lidarr_migration import LidarrMigrationJob
from trackseerr.storage import Database
from tests.lidarr_fake import FakeLidarr

HTTPX = "trackseerr.clients.lidarr.httpx.Client"


@pytest.fixture
def db(tmp_path):
    """Provides an isolated SQLite Database instance."""
    db_file = tmp_path / "test_migration.db"
    database = Database(db_file)
    yield database
    database.close()


@pytest.fixture
def sample_lidarr_data() -> dict[str, list[dict[str, Any]]]:
    """Sample payload representing Lidarr API v1 entities."""
    return {
        "artists": [
            {
                "id": 101,
                "artistName": "Radiohead",
                "foreignArtistId": "mbid-art-101",
                "path": "/music/Radiohead",
                "monitored": True,
            },
            {
                "id": 102,
                "artistName": "Daft Punk",
                "foreignArtistId": "mbid-art-102",
                "path": "/music/Daft Punk",
                "monitored": False,
            },
        ],
        "albums": [
            {
                "id": 201,
                "artistId": 101,
                "title": "OK Computer",
                "foreignAlbumId": "mbid-alb-201",
                "releaseDate": "1997-05-21T00:00:00Z",
                "year": 1997,
                "monitored": True,
                "path": "/music/Radiohead/OK Computer",
            },
            {
                "id": 202,
                "artistId": 102,
                "title": "Discovery",
                "foreignAlbumId": "mbid-alb-202",
                "releaseDate": "2001-03-12T00:00:00Z",
                "monitored": True,
                "path": "/music/Daft Punk/Discovery",
            },
        ],
        "tracks": [
            {
                "id": 301,
                "artistId": 101,
                "albumId": 201,
                "trackFileId": 401,
                "mediumNumber": 1,
                "title": "Airbag",
                "trackNumber": 1,
                "discNumber": 1,
                "duration": 284000,
                "monitored": True,
                "foreignTrackId": "mbid-trk-301",
            },
            {
                "id": 302,
                "artistId": 101,
                "albumId": 201,
                "trackFileId": 402,
                "mediumNumber": 1,
                "title": "Paranoid Android",
                "trackNumber": 2,
                "discNumber": 1,
                "duration": 383000,
                "monitored": True,
                "foreignTrackId": "mbid-trk-302",
            },
            {
                "id": 303,
                "artistId": 102,
                "albumId": 202,
                "trackFileId": 0,
                "title": "One More Time",
                "trackNumber": 1,
                "discNumber": 1,
                "duration": 320000,
                "monitored": True,
                "foreignTrackId": "mbid-trk-303",
            },
        ],
        "track_files": [
            {
                "id": 401,
                "artistId": 101,
                "albumId": 201,
                "path": "/music/Radiohead/OK Computer/01 - Airbag.flac",
                "relativePath": "01 - Airbag.flac",
                "size": 31457280,
                "quality": {"quality": {"name": "FLAC 24bit"}},
                "mediaInfo": {
                    "audioCodec": "FLAC",
                    "audioBitrate": 1100,
                    "audioSampleRate": 96000,
                    "audioBitsPerSample": 24,
                },
            },
            {
                "id": 402,
                "artistId": 101,
                "albumId": 201,
                "path": "/music/Radiohead/OK Computer/02 - Paranoid Android.flac",
                "relativePath": "02 - Paranoid Android.flac",
                "size": 41943040,
                "quality": {"quality": {"name": "FLAC 16bit"}},
                "mediaInfo": {
                    "audioCodec": "FLAC",
                    "audioBitrate": 900,
                    "audioSampleRate": 44100,
                    "audioBitsPerSample": 16,
                },
            },
        ],
    }


def loaded_fake(data: dict[str, list[dict[str, Any]]]) -> FakeLidarr:
    """A FakeLidarr (strict about unfiltered track/trackfile calls) serving the given payload."""
    fake = FakeLidarr()
    fake.artists = data["artists"]
    fake.albums = data["albums"]
    fake.tracks = data["tracks"]
    fake.track_files = data["track_files"]
    return fake


def real_client() -> LidarrClient:
    return LidarrClient(base_url="http://lidarr:8686", api_key="test-key")


def count(db: Database, table: str) -> int:
    return db.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


class TestLidarrClientExtensions:
    """Verifies the new REST API helper endpoints added to LidarrClient."""

    def test_get_all_artists_success(self):
        client = LidarrClient(base_url="http://lidarr:8686", api_key="test-key")
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = [{"id": 1, "artistName": "Radiohead"}]

        with patch("httpx.Client.get", return_value=mock_resp) as mock_get:
            res = client.get_all_artists()
            assert len(res) == 1
            assert res[0]["artistName"] == "Radiohead"
            mock_get.assert_called_once()
            args, kwargs = mock_get.call_args
            assert args[0] == "http://lidarr:8686/api/v1/artist"
            assert kwargs["headers"]["X-Api-Key"] == "test-key"

    def test_get_all_albums_with_artist_id(self):
        client = LidarrClient(base_url="http://lidarr:8686", api_key="test-key")
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = [{"id": 2, "title": "Kid A"}]

        with patch("httpx.Client.get", return_value=mock_resp) as mock_get:
            res = client.get_all_albums(artist_id=1)
            assert len(res) == 1
            assert res[0]["title"] == "Kid A"
            mock_get.assert_called_once()
            _, kwargs = mock_get.call_args
            assert kwargs["params"] == {"artistId": 1}

    def test_get_all_tracks_with_filters(self):
        client = LidarrClient(base_url="http://lidarr:8686", api_key="test-key")
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = [{"id": 3, "title": "Everything in Its Right Place"}]

        with patch("httpx.Client.get", return_value=mock_resp) as mock_get:
            res = client.get_all_tracks(artist_id=1, album_id=2)
            assert len(res) == 1
            _, kwargs = mock_get.call_args
            assert kwargs["params"] == {"artistId": 1, "albumId": 2}

    def test_get_all_track_files_with_error(self):
        client = LidarrClient(base_url="http://lidarr:8686", api_key="test-key")
        mock_resp = MagicMock()
        mock_resp.status_code = 500

        with patch("httpx.Client.get", return_value=mock_resp):
            res = client.get_all_track_files()
            assert res == []


class TestLidarrMigrationJob:
    """Verifies LidarrMigrationJob state management, ingestion, and mode switching."""

    def test_migration_job_initial_state(self):
        job = LidarrMigrationJob()
        assert not job.is_running()
        status = job.get_status()
        assert status["status"] == "idle"
        assert status["is_migrating"] is False
        assert status["artists_migrated"] == 0

    def test_start_migration_records_task_run(self, db: Database, sample_lidarr_data):
        job = LidarrMigrationJob()
        with patch(HTTPX, loaded_fake(sample_lidarr_data)):
            assert job.start_migration(db, real_client(), auto_switch_mode=False) is True
            assert job._thread is not None
            job._thread.join(timeout=10)
        row = db.latest_task_runs()["lidarr_migration"]
        assert row["status"] == "success"
        assert "artists" in row["message"]

    def test_failed_migration_records_failed_run(self, db: Database):
        job = LidarrMigrationJob()
        client = real_client()
        with patch.object(LidarrClient, "get_all_artists", side_effect=LidarrApiError("lidarr down")):
            assert job.start_migration(db, client, auto_switch_mode=False) is True
            assert job._thread is not None
            job._thread.join(timeout=10)
        assert db.latest_task_runs()["lidarr_migration"]["status"] == "failed"

    def test_progress_snapshot_counts(self, db: Database, sample_lidarr_data):
        job = LidarrMigrationJob()
        with patch(HTTPX, loaded_fake(sample_lidarr_data)):
            job.run_migration(db, real_client(), auto_switch_mode=False)
        processed, total, message = job.progress_snapshot()
        assert processed == total == len(sample_lidarr_data["artists"])
        assert "artists" in message

    def test_single_with_same_clean_title_does_not_merge_into_album(self, db: Database):
        data = {
            "artists": [{"id": 101, "artistName": "Ramones", "foreignArtistId": "mbid-ram", "monitored": True}],
            "albums": [
                {"id": 1, "artistId": 101, "title": "Ramones", "foreignAlbumId": "rg-a",
                 "albumType": "Album", "year": 1976, "monitored": True},
                {"id": 2, "artistId": 101, "title": "R.A.M.O.N.E.S.", "foreignAlbumId": "rg-b",
                 "albumType": "Single", "year": 1996, "monitored": True},
            ],
            "tracks": [
                {"id": 11, "artistId": 101, "albumId": 1, "trackFileId": 21, "title": "Blitzkrieg Bop",
                 "trackNumber": 1, "discNumber": 1, "monitored": True},
                {"id": 12, "artistId": 101, "albumId": 2, "trackFileId": 22, "title": "R.A.M.O.N.E.S.",
                 "trackNumber": 1, "discNumber": 1, "monitored": True},
            ],
            "track_files": [
                {"id": 21, "artistId": 101, "albumId": 1, "path": "/m/Ramones/1976/01.flac",
                 "relativePath": "01.flac", "size": 1, "quality": {"quality": {"name": "FLAC"}}},
                {"id": 22, "artistId": 101, "albumId": 2, "path": "/m/Ramones/1996/01.flac",
                 "relativePath": "01.flac", "size": 1, "quality": {"quality": {"name": "FLAC"}}},
            ],
        }
        with patch(HTTPX, loaded_fake(data)):
            LidarrMigrationJob().run_migration(db, real_client(), auto_switch_mode=False)
        art = db.get_library_artist_by_name("Ramones")
        albums = db.list_library_albums(artist_id=art["id"])
        assert len(albums) == 2
        album = db.get_library_album_by_release_group_id("rg-a")
        single = db.get_library_album_by_release_group_id("rg-b")
        assert album["id"] != single["id"]
        assert album["title"] == "Ramones"
        assert album["year"] == 1976
        assert [t["title"] for t in db.list_library_tracks(album_id=album["id"])] == ["Blitzkrieg Bop"]
        assert single["title"] == "R.A.M.O.N.E.S."
        assert single["album_type"] == "single"

    def test_lidarr_import_implausible_year_falls_back_to_release_date(self, db: Database):
        data = {
            "artists": [{"id": 101, "artistName": "Ramones", "foreignArtistId": "mbid-ram", "monitored": True}],
            "albums": [
                {"id": 1, "artistId": 101, "title": "Ramones", "foreignAlbumId": "rg-a",
                 "albumType": "Album", "year": 1884, "releaseDate": "1976-04-23T00:00:00Z", "monitored": True},
            ],
            "tracks": [],
            "track_files": [],
        }
        with patch(HTTPX, loaded_fake(data)):
            LidarrMigrationJob().run_migration(db, real_client(), auto_switch_mode=False)
        assert db.get_library_album_by_release_group_id("rg-a")["year"] == 1976

    def test_album_type_imported_from_lidarr(self, db: Database, sample_lidarr_data):
        sample_lidarr_data["albums"][0]["albumType"] = "EP"
        sample_lidarr_data["albums"][0]["secondaryTypes"] = [{"name": "Live"}, "Compilation"]
        with patch(HTTPX, loaded_fake(sample_lidarr_data)):
            LidarrMigrationJob().run_migration(db, real_client(), auto_switch_mode=False)
        ep = db.get_library_album_by_release_group_id("mbid-alb-201")
        assert ep["album_type"] == "ep"
        assert ep["secondary_types"] == ["live", "compilation"]
        default = db.get_library_album_by_release_group_id("mbid-alb-202")
        assert default["album_type"] == "album"
        assert default["secondary_types"] in (None, [])

    def test_import_uses_remote_image_urls(self, db: Database, sample_lidarr_data):
        sample_lidarr_data["artists"][0]["images"] = [
            {"coverType": "poster", "url": "/MediaCover/1/poster.jpg?lastWrite=1",
             "remoteUrl": "https://assets.fanart.tv/x.jpg"}
        ]
        sample_lidarr_data["albums"][0]["images"] = [
            {"coverType": "cover", "url": "/MediaCover/Albums/2/cover.jpg",
             "remoteUrl": "https://coverartarchive.org/release/y/front.jpg"}
        ]
        with patch(HTTPX, loaded_fake(sample_lidarr_data)):
            LidarrMigrationJob().run_migration(db, real_client(), auto_switch_mode=False)
        art = db.get_library_artist_by_name("Radiohead")
        assert art["image_url"] == "https://assets.fanart.tv/x.jpg"
        alb = db.get_library_album_by_title(art["id"], "OK Computer")
        assert alb["cover_url"] == "https://coverartarchive.org/release/y/front.jpg"

    def test_import_drops_relative_image_without_remote(self, db: Database, sample_lidarr_data):
        sample_lidarr_data["artists"][0]["images"] = [
            {"coverType": "poster", "url": "/MediaCover/1/poster.jpg?lastWrite=1"}
        ]
        sample_lidarr_data["albums"][0]["images"] = [
            {"coverType": "cover", "url": "/MediaCover/Albums/2/cover.jpg"}
        ]
        with patch(HTTPX, loaded_fake(sample_lidarr_data)):
            LidarrMigrationJob().run_migration(db, real_client(), auto_switch_mode=False)
        art = db.get_library_artist_by_name("Radiohead")
        assert art["image_url"] is None
        alb = db.get_library_album_by_title(art["id"], "OK Computer")
        assert alb["cover_url"] is None

    def test_run_migration_full_ingestion(self, db: Database, sample_lidarr_data):
        fake = loaded_fake(sample_lidarr_data)

        # Ensure starting mode is lidarr
        db.update_media_management_settings({"library_mode": "lidarr"})
        assert db.get_media_management_settings()["library_mode"] == "lidarr"

        job = LidarrMigrationJob()
        with patch(HTTPX, fake):
            res = job.run_migration(db, real_client(), auto_switch_mode=True)

        assert res["status"] == "completed"
        assert res["is_migrating"] is False
        assert not any(p.startswith("track?albumId=") for p in fake.paths("GET"))
        assert res["artists_migrated"] == 2
        assert res["albums_migrated"] == 2
        assert res["tracks_migrated"] == 3
        assert res["files_migrated"] == 2
        assert res["completed_at"] is not None

        # Verify auto-switch mode switched to native
        settings = db.get_media_management_settings()
        assert settings["library_mode"] == "native"

        # Verify database contents
        art1 = db.get_library_artist_by_name("Radiohead")
        assert art1 is not None
        assert art1["foreign_artist_id"] == "mbid-art-101"
        assert art1["monitored"] == 1

        art2 = db.get_library_artist_by_name("Daft Punk")
        assert art2 is not None
        assert art2["monitored"] == 0

        alb1 = db.get_library_album_by_title(art1["id"], "OK Computer")
        assert alb1 is not None
        assert alb1["year"] == 1997
        assert alb1["foreign_album_id"] == "mbid-alb-201"

        trk1 = db.get_library_track_by_title(alb1["id"], "Airbag", track_number=1)
        assert trk1 is not None
        assert trk1["duration_seconds"] == 284.0

        trk2 = db.get_library_track_by_title(alb1["id"], "Paranoid Android", track_number=2)
        assert trk2 is not None
        assert trk2["duration_seconds"] == 383.0

        # Verify track files
        file1 = db.get_library_file_for_track(trk1["id"])
        assert file1 is not None
        assert file1["codec"] == "FLAC"
        assert file1["sample_rate"] == 96000
        assert file1["bits_per_sample"] == 24
        assert file1["quality_name"] == "FLAC 24bit"
        assert file1["size_bytes"] == 31457280

        file2 = db.get_library_file_for_track(trk2["id"])
        assert file2 is not None
        assert file2["quality_name"] == "FLAC 16bit"

        # Track 3 has no file in sample data
        alb2 = db.get_library_album_by_title(art2["id"], "Discovery")
        trk3 = db.get_library_track_by_title(alb2["id"], "One More Time", track_number=1)
        assert trk3 is not None
        assert db.get_library_file_for_track(trk3["id"]) is None

    def test_run_migration_auto_switch_mode_false(self, db: Database, sample_lidarr_data):
        fake = loaded_fake(sample_lidarr_data)

        db.update_media_management_settings({"library_mode": "lidarr"})
        job = LidarrMigrationJob()
        with patch(HTTPX, fake):
            res = job.run_migration(db, real_client(), auto_switch_mode=False)

        assert res["status"] == "completed"
        # Mode should remain lidarr
        assert db.get_media_management_settings()["library_mode"] == "lidarr"

    def test_migration_cancellation(self, db: Database, sample_lidarr_data):
        db.update_media_management_settings({"library_mode": "lidarr"})

        # 1. Pre-set cancel event
        job = LidarrMigrationJob()
        job.cancel()
        with patch(HTTPX, loaded_fake(sample_lidarr_data)):
            res = job.run_migration(db, real_client(), auto_switch_mode=True)
        assert res["status"] == "cancelled"
        assert res["is_migrating"] is False

        # 2. Mid-migration cancel: signal while the first artist's albums are fetched
        job2 = LidarrMigrationJob()
        fake = loaded_fake(sample_lidarr_data)
        original = fake._respond

        def cancelling(method: str, url: str, body: Any = None) -> httpx.Response:
            if "/album?" in url:
                job2.cancel()
            return original(method, url, body)

        fake._respond = cancelling  # type: ignore[method-assign]
        with patch(HTTPX, fake):
            res2 = job2.run_migration(db, real_client(), auto_switch_mode=True)
        assert res2["status"] == "cancelled"
        assert res2["is_migrating"] is False
        assert db.get_media_management_settings()["library_mode"] == "lidarr"

    def test_migration_job_start_background_and_prevent_concurrency(self, db: Database):
        mock_client = MagicMock(spec=LidarrClient)
        # Slow artist retrieval to simulate active background task
        def slow_artists():
            time.sleep(0.1)
            return []

        mock_client.get_all_artists.side_effect = slow_artists
        mock_client._get_list.return_value = []

        job = LidarrMigrationJob()
        started = job.start_migration(db, mock_client)
        assert started is True
        assert job.is_running()

        # Second start while running must return False
        started_again = job.start_migration(db, mock_client)
        assert started_again is False

        # Wait for thread to finish
        if job._thread:
            job._thread.join(timeout=2.0)

        assert not job.is_running()
        assert job.get_status()["status"] == "completed"

    def test_migration_error_handling(self, db: Database):
        mock_client = MagicMock(spec=LidarrClient)
        mock_client.get_all_artists.side_effect = RuntimeError("Network timeout to Lidarr")

        job = LidarrMigrationJob()
        res = job.run_migration(db, mock_client)

        assert res["status"] == "failed"
        assert "Network timeout" in str(res["error"])
        assert res["is_migrating"] is False


def two_artist_payload() -> dict[str, list[dict[str, Any]]]:
    """Two artists, each with two albums, two tracks per album and a file per track."""
    data: dict[str, list[dict[str, Any]]] = {"artists": [], "albums": [], "tracks": [], "track_files": []}
    for a_idx, name in enumerate(("Radiohead", "Daft Punk")):
        artist_id = 101 + a_idx
        data["artists"].append(
            {"id": artist_id, "artistName": name, "foreignArtistId": f"mbid-art-{artist_id}", "monitored": True}
        )
        for b_idx in range(2):
            album_id = 201 + a_idx * 10 + b_idx
            data["albums"].append(
                {"id": album_id, "artistId": artist_id, "title": f"{name} Album {b_idx}", "monitored": True}
            )
            for t_idx in range(2):
                track_id = 300 + a_idx * 100 + b_idx * 10 + t_idx
                data["tracks"].append(
                    {"id": track_id, "artistId": artist_id, "albumId": album_id,
                     "title": f"{name} {b_idx}-{t_idx}", "trackNumber": t_idx + 1,
                     "trackFileId": track_id + 1000}
                )
                data["track_files"].append(
                    {"id": track_id + 1000, "albumId": album_id, "artistId": artist_id, "path": f"/music/{name}/{b_idx}/{t_idx}.flac",
                     "size": 1, "mediaInfo": {"audioCodec": "FLAC"}}
                )
    return data


class TestPerArtistImport:
    """The import walks Lidarr artist by artist, as a real Lidarr only answers filtered track/trackfile calls."""

    def test_migration_imports_tracks_and_files_per_artist(self, db: Database):
        fake = loaded_fake(two_artist_payload())
        db.update_media_management_settings({"library_mode": "lidarr"})

        with patch(HTTPX, fake):
            res = LidarrMigrationJob().run_migration(db, real_client())

        assert res["status"] == "completed"
        assert (res["artists_migrated"], res["albums_migrated"], res["tracks_migrated"], res["files_migrated"]) == (
            2, 4, 8, 8,
        )
        assert count(db, "library_albums") == 4
        assert count(db, "library_tracks") == 8
        assert count(db, "library_files") == 8
        assert db.get_media_management_settings()["library_mode"] == "native"

    def test_unfiltered_track_call_is_never_made(self, db: Database):
        fake = loaded_fake(two_artist_payload())
        with patch(HTTPX, fake):
            res = LidarrMigrationJob().run_migration(db, real_client())

        assert res["status"] == "completed"
        paths = fake.paths("GET")
        for path in paths:
            if path.split("?")[0] in ("track", "trackfile"):
                assert "?" in path and path.split("?")[1].split("=")[0] in ("albumId", "artistId"), path
        assert not [p for p in paths if p in ("track", "trackfile", "album")]
        assert not any(p.startswith("track?albumId=") for p in paths)
        assert [p for p in paths if p.startswith("track?artistId=")] == ["track?artistId=101", "track?artistId=102"]
        assert any(p.startswith("trackfile?artistId=") for p in paths)

    def test_album_fetch_timeout_fails_without_switching(self, db: Database):
        fake = loaded_fake(two_artist_payload())
        fake.raise_on[("GET", "album?artistId=102")] = httpx.ReadTimeout("slow")
        db.update_media_management_settings({"library_mode": "lidarr"})

        with patch(HTTPX, fake):
            res = LidarrMigrationJob().run_migration(db, real_client())

        assert res["status"] == "failed"
        assert res["is_migrating"] is False
        assert "Daft Punk" in res["error"]
        assert "album?artistId=102" in res["error"]
        assert db.get_media_management_settings()["library_mode"] == "lidarr"
        radiohead = db.get_library_artist_by_name("Radiohead")
        assert db.get_library_album_by_title(radiohead["id"], "Radiohead Album 0") is not None

    def test_trackfile_400_fails_without_switching(self, db: Database):
        fake = loaded_fake(two_artist_payload())
        fake.fail[("GET", "trackfile?artistId=102")] = 400
        db.update_media_management_settings({"library_mode": "lidarr"})

        with patch(HTTPX, fake):
            res = LidarrMigrationJob().run_migration(db, real_client())

        assert res["status"] == "failed"
        assert "HTTP 400" in res["error"]
        assert "trackfile?artistId=102" in res["error"]
        assert "Daft Punk" in res["error"]
        assert db.get_media_management_settings()["library_mode"] == "lidarr"
        radiohead = db.get_library_artist_by_name("Radiohead")
        album = db.get_library_album_by_title(radiohead["id"], "Radiohead Album 0")
        assert db.get_library_track_by_title(album["id"], "Radiohead 0-0", track_number=1) is not None

    def test_rerun_after_failure_is_idempotent(self, db: Database):
        fake = loaded_fake(two_artist_payload())
        fake.fail[("GET", "trackfile?artistId=102")] = 400
        db.update_media_management_settings({"library_mode": "lidarr"})

        with patch(HTTPX, fake):
            first = LidarrMigrationJob().run_migration(db, real_client())
            assert first["status"] == "failed"
            fake.fail.clear()
            second = LidarrMigrationJob().run_migration(db, real_client())

        assert second["status"] == "completed"
        assert second["error"] is None
        assert count(db, "library_artists") == 2
        assert count(db, "library_albums") == 4
        assert count(db, "library_tracks") == 8
        assert count(db, "library_files") == 8
        assert db.get_media_management_settings()["library_mode"] == "native"

    def test_empty_artist_list_is_rechecked_and_fails_on_outage(self, db: Database):
        fake = FakeLidarr()
        fake.fail[("GET", "artist")] = 500
        db.update_media_management_settings({"library_mode": "lidarr"})

        with patch(HTTPX, fake):
            res = LidarrMigrationJob().run_migration(db, real_client())

        assert res["status"] == "failed"
        assert "HTTP 500" in res["error"]
        assert db.get_media_management_settings()["library_mode"] == "lidarr"

    def test_migration_fetches_tracks_once_per_artist(self, db: Database):
        data: dict[str, list[dict[str, Any]]] = {"artists": [], "albums": [], "tracks": [], "track_files": []}
        data["artists"].append({"id": 7, "artistName": "Solo", "foreignArtistId": "mbid-7", "monitored": True})
        for album_id in (21, 22, 23):
            data["albums"].append({"id": album_id, "artistId": 7, "title": f"Album {album_id}", "monitored": True})
            for n in (1, 2):
                data["tracks"].append(
                    {"id": album_id * 10 + n, "artistId": 7, "albumId": album_id,
                     "title": f"T{album_id}-{n}", "trackNumber": n}
                )
        data["tracks"].append({"id": 999, "artistId": 7, "albumId": 4040, "title": "Orphan", "trackNumber": 1})
        fake = loaded_fake(data)

        with patch(HTTPX, fake), patch.object(
            LidarrClient, "fetch_album_tracks", side_effect=AssertionError("per-album fetch")
        ):
            res = LidarrMigrationJob().run_migration(db, real_client(), auto_switch_mode=False)

        assert res["status"] == "completed"
        assert [p for p in fake.paths("GET") if p.startswith("track?")] == ["track?artistId=7"]
        assert res["tracks_migrated"] == 6
        artist = db.get_library_artist_by_name("Solo")
        for album_id in (21, 22, 23):
            album = db.get_library_album_by_title(artist["id"], f"Album {album_id}")
            assert db.get_library_track_by_title(album["id"], f"T{album_id}-1", track_number=1) is not None
            assert db.get_library_track_by_title(album["id"], f"T{album_id}-2", track_number=2) is not None
        assert count(db, "library_tracks") == 6

    def test_migration_artist_track_fetch_error_fails_with_artist_context(self, db: Database):
        fake = loaded_fake(two_artist_payload())
        fake.fail[("GET", "track?artistId=102")] = 500
        db.update_media_management_settings({"library_mode": "lidarr"})

        with patch(HTTPX, fake):
            res = LidarrMigrationJob().run_migration(db, real_client())

        assert res["status"] == "failed"
        assert "track?artistId=102" in res["error"]
        assert "artist 'Daft Punk'" in res["error"]
        assert db.get_media_management_settings()["library_mode"] == "lidarr"


class TestTrackFileLinking:
    """Lidarr links files to tracks via TrackResource.trackFileId, not a trackId on the file."""

    def _run(self, db: Database, payload: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
        fake = loaded_fake(payload)
        with patch(HTTPX, fake):
            return LidarrMigrationJob().run_migration(db, real_client())

    def test_files_link_via_track_trackfileid(self, db: Database):
        payload = two_artist_payload()
        res = self._run(db, payload)

        assert res["status"] == "completed"
        assert res["files_migrated"] == len(payload["track_files"])
        rows = db.conn.execute(
            "SELECT t.title AS title, f.file_path AS path FROM library_files f JOIN library_tracks t ON t.id = f.track_id"
        ).fetchall()
        linked = {r["title"]: r["path"] for r in rows}
        assert len(linked) == len(payload["track_files"])
        for trk in payload["tracks"]:
            tf = next(f for f in payload["track_files"] if f["id"] == trk["trackFileId"])
            assert linked[trk["title"]] == tf["path"]
        wanted, total = db.list_wanted("missing", 1, 500, "artist", "asc")
        assert total == 0 and wanted == []

    def test_track_with_zero_trackfileid_stays_missing(self, db: Database):
        payload = two_artist_payload()
        payload["tracks"][0]["trackFileId"] = 0
        payload["track_files"] = payload["track_files"][1:]
        res = self._run(db, payload)

        assert res["status"] == "completed"
        assert count(db, "library_files") == len(payload["track_files"])
        wanted, total = db.list_wanted("missing", 1, 500, "artist", "asc")
        assert total == 1
        assert wanted[0]["title"] == payload["tracks"][0]["title"]

    def test_medium_number_and_string_track_number(self, db: Database):
        payload = two_artist_payload()
        payload["tracks"][0].update({"mediumNumber": 2, "trackNumber": "A1", "absoluteTrackNumber": 5})
        self._run(db, payload)

        row = db.conn.execute(
            "SELECT disc_number, track_number FROM library_tracks WHERE title = ?",
            (payload["tracks"][0]["title"],),
        ).fetchone()
        assert (row["disc_number"], row["track_number"]) == (2, 5)


class TestTrackMonitoringFollowsLidarr:
    """Lidarr tracks have no monitored flag; imported tracks follow their album and artist."""

    def _run(self, db: Database, payload: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
        for trk in payload["tracks"]:
            trk.pop("monitored", None)
        fake = loaded_fake(payload)
        with patch(HTTPX, fake):
            return LidarrMigrationJob().run_migration(db, real_client())

    @staticmethod
    def _strip_files(payload: dict[str, list[dict[str, Any]]], album_id: int) -> None:
        for trk in payload["tracks"]:
            if trk["albumId"] == album_id:
                trk["trackFileId"] = 0
        payload["track_files"] = [f for f in payload["track_files"] if f["albumId"] != album_id]

    @staticmethod
    def _flags(db: Database, title_prefix: str) -> list[int]:
        rows = db.conn.execute(
            "SELECT monitored FROM library_tracks WHERE title LIKE ?", (title_prefix + "%",)
        ).fetchall()
        return [r["monitored"] for r in rows]

    def test_tracks_on_unmonitored_album_are_unmonitored(self, db: Database):
        payload = two_artist_payload()
        payload["albums"][0]["monitored"] = False
        self._strip_files(payload, payload["albums"][0]["id"])
        self._run(db, payload)

        assert self._flags(db, "Radiohead 0-") == [0, 0]
        assert self._flags(db, "Radiohead 1-") == [1, 1]
        wanted, total = db.list_wanted("missing", 1, 500, "artist", "asc")
        assert total == 0 and wanted == []

    def test_unmonitored_artist_tracks_are_unmonitored(self, db: Database):
        payload = two_artist_payload()
        payload["artists"][0]["monitored"] = False
        self._run(db, payload)

        assert self._flags(db, "Radiohead ") == [0, 0, 0, 0]
        assert self._flags(db, "Daft Punk ") == [1, 1, 1, 1]

    def test_missing_count_only_counts_monitored_albums(self, db: Database):
        payload = two_artist_payload()
        payload["artists"] = payload["artists"][:1]
        payload["albums"] = payload["albums"][:2]
        payload["tracks"] = [t for t in payload["tracks"] if t["artistId"] == 101]
        payload["track_files"] = [f for f in payload["track_files"] if f["artistId"] == 101]
        payload["albums"][1]["monitored"] = False
        self._strip_files(payload, payload["albums"][1]["id"])
        dropped = payload["tracks"][0]["trackFileId"]
        payload["tracks"][0]["trackFileId"] = 0
        payload["track_files"] = [f for f in payload["track_files"] if f["id"] != dropped]
        self._run(db, payload)

        assert db.get_library_stats()["missing_track_count"] == 1
        _, total = db.list_wanted("missing", 1, 500, "artist", "asc")
        assert total == 1

    def test_reimport_resyncs_track_monitoring(self, db: Database):
        payload = two_artist_payload()
        self._run(db, payload)
        assert self._flags(db, "Radiohead 0-") == [1, 1]

        payload["albums"][0]["monitored"] = False
        self._run(db, payload)
        assert self._flags(db, "Radiohead 0-") == [0, 0]
        assert self._flags(db, "Radiohead 1-") == [1, 1]


class TestImportMonitoring:
    """Imported artists must not monitor the whole discography."""

    def _run(self, db: Database, payload: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
        fake = loaded_fake(payload)
        with patch(HTTPX, fake):
            return LidarrMigrationJob().run_migration(db, real_client())

    def test_import_sets_release_group_and_future_option(self, db: Database):
        payload = two_artist_payload()
        payload["artists"][0]["monitorNewItems"] = "all"
        payload["albums"][0]["foreignAlbumId"] = "rg-201"
        payload["tracks"][0]["foreignRecordingId"] = "rec-300"
        self._run(db, payload)

        artist = db.get_library_artist_by_name("Radiohead")
        assert artist["monitor_option"] == "future"
        album = db.get_library_album_by_release_group_id("rg-201")
        assert album is not None
        row = db.conn.execute(
            "SELECT mb_recording_id FROM library_tracks WHERE title = ?", (payload["tracks"][0]["title"],)
        ).fetchone()
        assert row["mb_recording_id"] == "rec-300"

    def test_monitor_new_items_none_maps_to_none(self, db: Database):
        payload = two_artist_payload()
        payload["artists"][0]["monitorNewItems"] = "none"
        self._run(db, payload)
        assert db.get_library_artist_by_name("Radiohead")["monitor_option"] == "none"

    def test_reimport_unmonitors_albums_not_in_lidarr(self, db: Database):
        from trackseerr.models import LibraryAlbum, LibraryTrack

        payload = two_artist_payload()
        self._run(db, payload)
        artist = db.get_library_artist_by_name("Radiohead")
        extra = db.upsert_library_album(
            LibraryAlbum(id="extra-album", artist_id=str(artist["id"]), title="Back Catalog", monitored=True)
        )
        db.upsert_library_track(
            LibraryTrack(id="extra-track", album_id=str(extra["id"]), artist_id=str(artist["id"]),
                         title="Old Song", track_number=1, monitored=True)
        )

        self._run(db, payload)

        alb = db.conn.execute("SELECT monitored FROM library_albums WHERE id = 'extra-album'").fetchone()
        trk = db.conn.execute("SELECT monitored FROM library_tracks WHERE id = 'extra-track'").fetchone()
        assert alb["monitored"] == 0 and trk["monitored"] == 0
        imported = db.conn.execute(
            "SELECT COUNT(*) FROM library_albums WHERE artist_id = ? AND monitored = 1", (str(artist["id"]),)
        ).fetchone()[0]
        assert imported == 2

    def test_refresh_after_import_does_not_monitor_back_catalog(self):
        from trackseerr.library_monitoring import album_monitored_for_option

        assert album_monitored_for_option(
            "future", artist_monitored=True, album_type="Album", has_files=False,
            release_date="1997-05-21", artist_added_at="2026-10-11",
        ) is False


def _identity_payload(tracks: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """One artist, one album, the given tracks (id/title/trackNumber/mediumNumber) each with its own file."""
    data: dict[str, list[dict[str, Any]]] = {
        "artists": [{"id": 101, "artistName": "Zero 7", "foreignArtistId": "mbid-art-z7", "monitored": True}],
        "albums": [{"id": 201, "artistId": 101, "title": "Simple Things", "monitored": True}],
        "tracks": [],
        "track_files": [],
    }
    for trk in tracks:
        data["tracks"].append(
            {"artistId": 101, "albumId": 201, "trackFileId": trk["id"] + 1000,
             "foreignTrackId": f"mbid-trk-{trk['id']}", **trk}
        )
        data["track_files"].append(
            {"id": trk["id"] + 1000, "albumId": 201, "artistId": 101, "path": f"/m/z7/{trk['id']}.flac",
             "relativePath": f"{trk['id']}.flac", "size": 1, "mediaInfo": {"audioCodec": "FLAC"}}
        )
    return data


def _file_rows(db: Database) -> dict[str, dict[str, Any]]:
    rows = db.conn.execute(
        "SELECT f.file_path AS path, t.title AS title, t.disc_number AS disc, t.track_number AS num "
        "FROM library_files f JOIN library_tracks t ON t.id = f.track_id"
    ).fetchall()
    return {r["path"]: dict(r) for r in rows}


def _run_import(db: Database, payload: dict[str, list[dict[str, Any]]]) -> None:
    with patch(HTTPX, loaded_fake(payload)):
        LidarrMigrationJob().run_migration(db, real_client(), auto_switch_mode=False)


class TestTrackIdentity:
    """Lidarr tracks are told apart by foreignTrackId; titles never merge them."""

    def test_same_title_on_two_discs_stays_two_tracks(self, db: Database):
        payload = _identity_payload([
            {"id": 1, "title": "In the Waiting Line", "trackNumber": 8, "mediumNumber": 1},
            {"id": 2, "title": "In the Waiting Line (Dorfmeister con Madrid de los Austrias dub)",
             "trackNumber": 8, "mediumNumber": 2},
        ])
        _run_import(db, payload)

        assert count(db, "library_tracks") == 2
        files = _file_rows(db)
        assert files["/m/z7/1.flac"] == {
            "path": "/m/z7/1.flac", "title": "In the Waiting Line", "disc": 1, "num": 8}
        assert files["/m/z7/2.flac"]["title"].endswith("dub)")
        assert (files["/m/z7/2.flac"]["disc"], files["/m/z7/2.flac"]["num"]) == (2, 8)

    def test_many_identical_titles_stay_separate(self, db: Database):
        payload = _identity_payload(
            [{"id": n, "title": "[silence]", "trackNumber": n, "mediumNumber": 1} for n in range(90, 100)]
        )
        _run_import(db, payload)

        assert count(db, "library_tracks") == 10
        assert count(db, "library_files") == 10
        assert db.conn.execute("SELECT COUNT(DISTINCT track_id) FROM library_files").fetchone()[0] == 10

    def test_reimport_repairs_merged_tracks(self, db: Database):
        payload = _identity_payload([
            {"id": 1, "title": "In the Waiting Line", "trackNumber": 8, "mediumNumber": 1},
            {"id": 2, "title": "In the Waiting Line (Dorfmeister con Madrid de los Austrias dub)",
             "trackNumber": 8, "mediumNumber": 2},
            {"id": 3, "title": "[silence]", "trackNumber": 90, "mediumNumber": 1},
            {"id": 4, "title": "[silence]", "trackNumber": 91, "mediumNumber": 1},
        ])
        _run_import(db, payload)

        # Recreate what the old title-matching import left behind: one row per merged pair, both files on it,
        # carrying the last writer's foreign id but the first writer's title/disc/number.
        for keep, drop in (("mbid-trk-2", "mbid-trk-1"), ("mbid-trk-4", "mbid-trk-3")):
            keep_row = db.conn.execute("SELECT id FROM library_tracks WHERE foreign_track_id = ?", (keep,)).fetchone()
            drop_row = db.conn.execute(
                "SELECT id, title, clean_title, disc_number, track_number FROM library_tracks "
                "WHERE foreign_track_id = ?", (drop,)
            ).fetchone()
            db.conn.execute("UPDATE library_files SET track_id = ? WHERE track_id = ?", (keep_row["id"], drop_row["id"]))
            db.conn.execute("DELETE FROM library_tracks WHERE id = ?", (drop_row["id"],))
            db.conn.execute(
                "UPDATE library_tracks SET title = ?, clean_title = ?, disc_number = ?, track_number = ? WHERE id = ?",
                (drop_row["title"], drop_row["clean_title"], drop_row["disc_number"], drop_row["track_number"],
                 keep_row["id"]),
            )
        db.conn.commit()
        assert count(db, "library_tracks") == 2

        _run_import(db, payload)

        assert count(db, "library_tracks") == 4
        files = _file_rows(db)
        assert db.conn.execute("SELECT COUNT(DISTINCT track_id) FROM library_files").fetchone()[0] == 4
        assert (files["/m/z7/1.flac"]["title"], files["/m/z7/1.flac"]["disc"]) == ("In the Waiting Line", 1)
        assert (files["/m/z7/2.flac"]["disc"], files["/m/z7/2.flac"]["num"]) == (2, 8)
        assert files["/m/z7/2.flac"]["title"].endswith("dub)")
        assert (files["/m/z7/3.flac"]["num"], files["/m/z7/4.flac"]["num"]) == (90, 91)

    def test_import_scores_cutoff_against_default_profile(self, db: Database):
        default_prof = db.get_default_quality_profile()
        assert default_prof["cutoff"] == "FLAC 16bit"

        payload: dict[str, list[dict[str, Any]]] = {
            "artists": [
                {"id": 101, "artistName": "Zero 7", "foreignArtistId": "mbid-art-z7", "monitored": True},
            ],
            "albums": [
                {"id": 201, "artistId": 101, "title": "Simple Things", "monitored": True},
            ],
            "tracks": [
                {
                    "id": 1,
                    "artistId": 101,
                    "albumId": 201,
                    "trackFileId": 1001,
                    "title": "I Have Seen",
                    "trackNumber": 1,
                    "mediumNumber": 1,
                    "foreignTrackId": "mbid-trk-1",
                },
                {
                    "id": 2,
                    "artistId": 101,
                    "albumId": 201,
                    "trackFileId": 1002,
                    "title": "Polaris",
                    "trackNumber": 2,
                    "mediumNumber": 1,
                    "foreignTrackId": "mbid-trk-2",
                },
            ],
            "track_files": [
                {
                    "id": 1001,
                    "albumId": 201,
                    "artistId": 101,
                    "path": "/m/z7/01.mp3",
                    "relativePath": "01.mp3",
                    "size": 5_000_000,
                    "quality": {"quality": {"name": "MP3-320"}},
                    "mediaInfo": {"audioCodec": "MP3", "audioBitrate": 320},
                },
                {
                    "id": 1002,
                    "albumId": 201,
                    "artistId": 101,
                    "path": "/m/z7/02.flac",
                    "relativePath": "02.flac",
                    "size": 25_000_000,
                    "quality": {"quality": {"name": "FLAC"}},
                    "mediaInfo": {"audioCodec": "FLAC", "audioBitrate": 900},
                },
            ],
        }

        _run_import(db, payload)

        mp3_row = db.get_library_file_by_path("/m/z7/01.mp3")
        flac_row = db.get_library_file_by_path("/m/z7/02.flac")
        assert mp3_row is not None
        assert mp3_row["quality_name"] == "MP3-320"
        assert mp3_row["cutoff_met"] is False
        assert flac_row is not None
        assert flac_row["quality_name"] == "FLAC"
        assert flac_row["cutoff_met"] is True
