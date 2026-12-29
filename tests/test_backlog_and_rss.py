"""Comprehensive tests for Wanted Backlog Worker and RSS Sync Worker.

Covers:
1. TorznabDriver.fetch_recent with XML parsing and fallback logic
2. WantedBacklogWorker polling, deduplication against active downloads, and pacing
3. RSSSyncWorker release scanning, request matching, quality evaluation, and grab dispatch
4. POST /api/requests/{request_id}/retry endpoint authorization and lifecycle
5. GET /api/system/status worker telemetry schema
"""

from unittest.mock import MagicMock, patch
import pytest
from fastapi.testclient import TestClient
import httpx

from trackseerr.acquisition_coordinator import (
    acquisition_coordinator,
    search_unavailable_reason,
    soulseek_offline_flagged,
    _set_soulseek_offline,
)
from trackseerr.api.app import create_app
from trackseerr.api.dependencies import get_config, get_db, get_lidarr_client, get_plex_client
from trackseerr.auth import create_session_token, get_or_create_secret_key
from trackseerr.backlog_worker import (
    WantedBacklogWorker,
    RSSSyncWorker,
    _matches_request,
    _missing_ref,
)
from trackseerr.clients.acquisition.torznab import TorznabDriver
from trackseerr.config import Config
from trackseerr.models import (
    AcquisitionSearchResult,
    ActiveDownload,
    DownloadStatus,
    MusicRequest,
    RequestStatus,
)
from trackseerr.storage import Database
from trackseerr.indexer_status import indexer_status


@pytest.fixture(autouse=True)
def _reset_indexer_backoff_state():
    indexer_status.reset()
    yield
    indexer_status.reset()


SAMPLE_TORZNAB_FEED_XML = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:torznab="http://torznab.com/schemas/2015/feed">
  <channel>
    <title>Prowlarr Recent Releases</title>
    <item>
      <title>Daft Punk - Random Access Memories (2013) [FLAC]</title>
      <guid>https://indexer.local/details/1001</guid>
      <link>https://indexer.local/dl/1001.torrent</link>
      <size>450000000</size>
      <enclosure url="magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567&amp;dn=Daft+Punk" length="450000000" type="application/x-bittorrent" />
      <torznab:attr name="seeders" value="42" />
      <torznab:attr name="peers" value="10" />
      <torznab:attr name="category" value="3040" />
    </item>
    <item>
      <title>Coldplay - Parachutes (2000) [MP3 320kbps]</title>
      <guid>https://indexer.local/details/1002</guid>
      <link>https://indexer.local/dl/1002.torrent</link>
      <size>105000000</size>
      <enclosure url="https://indexer.local/dl/1002.torrent" length="105000000" type="application/x-bittorrent" />
      <torznab:attr name="seeders" value="15" />
      <torznab:attr name="bitrate" value="320" />
      <torznab:attr name="category" value="3010" />
    </item>
  </channel>
</rss>
"""

EMPTY_TORZNAB_FEED_XML = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:torznab="http://torznab.com/schemas/2015/feed">
  <channel>
    <title>Empty Channel</title>
  </channel>
</rss>
"""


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
        user_request_quota=10,
        auto_approve_requests=False,
    )


@pytest.fixture
def seeded_users(test_db):
    """Seeds admin and standard user in test DB."""
    admin = test_db.upsert_user("admin-1", "admin_user", "admin@plex.tv", is_admin=True)
    alice = test_db.upsert_user("user-alice", "alice", "alice@plex.tv", is_admin=False)
    bob = test_db.upsert_user("user-bob", "bob", "bob@plex.tv", is_admin=False)
    return {"admin": admin, "alice": alice, "bob": bob}


def _auth_headers(user: dict, test_db: Database, config: Config) -> dict[str, str]:
    """Generates Bearer authorization header for test requests."""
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
def app_and_client(test_db, test_config):
    """Creates a FastAPI test client with injected DB and Config."""
    app = create_app(db=test_db, config=test_config)
    app.dependency_overrides[get_db] = lambda: test_db
    app.dependency_overrides[get_config] = lambda: test_config
    client = TestClient(app)
    return app, client


# =============================================================================
# 1. TorznabDriver.fetch_recent Tests
# =============================================================================


class TestTorznabFetchRecent:
    def test_fetch_recent_success_music_endpoint(self):
        """Validates fetch_recent parses items from t=music endpoint."""
        driver = TorznabDriver("http://prowlarr.local:9696/1", api_key="test-api-key")

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = SAMPLE_TORZNAB_FEED_XML

        with patch("httpx.Client.get", return_value=mock_resp) as mock_get:
            results = driver.fetch_recent(limit=50)

            assert len(results) == 2
            mock_get.assert_called_once()
            called_url = mock_get.call_args[0][0]
            assert "t=music" in called_url
            assert "limit=50" in called_url
            assert "apikey=test-api-key" in called_url

            r1 = results[0]
            assert r1.title == "Daft Punk - Random Access Memories (2013) [FLAC]"
            assert r1.artist == "Daft Punk"
            assert r1.album == "Random Access Memories"
            assert r1.size_bytes == 450000000
            assert r1.seeders == 42
            assert r1.magnet_url is not None
            assert r1.protocol == "torrent"

            r2 = results[1]
            assert r2.artist == "Coldplay"
            assert r2.album == "Parachutes"
            assert r2.seeders == 15
            assert r2.bit_rate == 320

    def test_fetch_recent_fallback_to_search_endpoint(self):
        """Validates fetch_recent falls back to t=search when t=music returns empty channel."""
        driver = TorznabDriver("http://prowlarr.local:9696/1", api_key="test-key")

        empty_resp = MagicMock()
        empty_resp.status_code = 200
        empty_resp.text = EMPTY_TORZNAB_FEED_XML

        success_resp = MagicMock()
        success_resp.status_code = 200
        success_resp.text = SAMPLE_TORZNAB_FEED_XML

        with patch("httpx.Client.get", side_effect=[empty_resp, success_resp]) as mock_get:
            results = driver.fetch_recent(limit=100)

            assert len(results) == 2
            assert mock_get.call_count == 2
            first_url = mock_get.call_args_list[0][0][0]
            second_url = mock_get.call_args_list[1][0][0]
            assert "t=music" in first_url
            assert "t=search" in second_url

    def test_fetch_recent_ssrf_rejection(self):
        """Validates fetch_recent immediately blocks unsafe SSRF targets."""
        driver = TorznabDriver("http://169.254.169.254/latest/meta-data")
        results = driver.fetch_recent()
        assert results == []

    def test_fetch_recent_network_error_resilience(self):
        """Validates fetch_recent returns empty list without crashing on network timeout."""
        driver = TorznabDriver("http://prowlarr.local:9696/1")
        with patch("httpx.Client.get", side_effect=httpx.ConnectTimeout("Timed out")):
            results = driver.fetch_recent()
            assert results == []


# =============================================================================
# 2. WantedBacklogWorker Tests
# =============================================================================


class TestWantedBacklogWorker:
    def test_backlog_worker_start_stop_lifecycle(self, test_db):
        """Tests start, running state, duplicate start rejection, and clean stop."""
        worker = WantedBacklogWorker()
        assert worker.is_running() is False

        started = worker.start(db=test_db, interval_seconds=3600, pace_delay=0.1)
        assert started is True
        assert worker.is_running() is True

        # Second start should be rejected
        started_again = worker.start(db=test_db)
        assert started_again is False

        worker.stop(timeout=2.0)
        assert worker.is_running() is False

    def test_missing_sweep_skips_track_owned_under_other_edition(self, test_db, seeded_users):
        """Monitored missing tracks owned under another album edition are skipped in the sweep."""
        worker = WantedBacklogWorker()
        worker.pace_delay = 0.01

        # Seed enabled indexer and download client so search gate passes
        test_db.create_indexer(
            {
                "id": "idx-sweep-1",
                "name": "Prowlarr",
                "indexer_type": "torznab",
                "host_url": "http://127.0.0.1:9696/1",
                "api_key": "key",
                "enabled": True,
            }
        )
        test_db.create_download_client(
            {
                "id": "c-sweep-1",
                "name": "qBit",
                "driver_type": "qbittorrent",
                "host_url": "http://127.0.0.1:8080",
                "enabled": True,
            }
        )

        # Seed artist, two albums, one owned track with a file, one monitored file-less remaster
        test_db.upsert_library_artist({"id": "art-prince", "name": "Prince", "monitored": True})
        test_db.upsert_library_album({"id": "alb-orig", "artist_id": "art-prince", "title": "Sign O' The Times", "monitored": True})
        test_db.upsert_library_album({"id": "alb-deluxe", "artist_id": "art-prince", "title": "Sign O' The Times (Super Deluxe Edition)", "monitored": True})

        # Owned track with file on original album
        test_db.upsert_library_track({
            "id": "trk-owned",
            "album_id": "alb-orig",
            "artist_id": "art-prince",
            "title": "U Got the Look",
            "monitored": True,
        })
        test_db.upsert_library_file({
            "track_id": "trk-owned",
            "file_path": "/music/Prince/Sign O The Times/U Got the Look.flac",
            "cutoff_met": True,
        })

        # Monitored file-less track on deluxe album
        test_db.upsert_library_track({
            "id": "trk-remaster",
            "album_id": "alb-deluxe",
            "artist_id": "art-prince",
            "title": "U Got The Look - 2020 Remaster",
            "monitored": True,
        })

        mock_grab = MagicMock(return_value={"success": True, "download_id": "dl-auto-1"})

        with patch.object(acquisition_coordinator, "search_and_grab", mock_grab):
            items = worker._collect_sweep_items(test_db)
            assert items is not None
            assert all(item[8] != "trk-remaster" for item in items)

            stats = worker.poll_once(test_db)
            assert mock_grab.call_count == 0
            assert stats["items_grabbed"] == 0
            assert test_db.get_library_track("trk-remaster")["monitored"] is False

    def _seed_owned_request(self, test_db, seeded_users, *, file_cutoff_met, linked, title="Whole Lot of BS"):
        test_db.upsert_library_artist({"id": "art-fk", "name": "Funkadelic", "monitored": True})
        test_db.upsert_library_album({"id": "alb-fk", "artist_id": "art-fk", "title": "Cosmic Slop", "monitored": True})
        test_db.upsert_library_track({
            "id": "trk-fk", "album_id": "alb-fk", "artist_id": "art-fk",
            "title": "Whole Lot of BS - 1972 Version", "monitored": True,
        })
        test_db.upsert_library_file({
            "track_id": "trk-fk", "file_path": "/music/Funkadelic/bs.mp3",
            "quality_name": "MP3-320", "cutoff_met": file_cutoff_met,
        })
        test_db.create_request(MusicRequest(
            id="req-fk", user_id=seeded_users["alice"]["id"], item_type="track", title=title,
            artist="Funkadelic", status=RequestStatus.PROCESSING,
        ))
        if linked:
            test_db.set_request_catalog("req-fk", status="seeded", track_id="trk-fk", album_id="alb-fk")

    def _collect_request_items(self, test_db):
        worker = WantedBacklogWorker()
        with patch.object(acquisition_coordinator, "search_and_grab", MagicMock()):
            items = worker._collect_sweep_items(test_db)
        assert items is not None
        return [i for i in items if i[4] == "req-fk"]

    def test_request_owned_below_cutoff_searches_as_upgrade(self, test_db, seeded_users):
        self._seed_owned_request(test_db, seeded_users, file_cutoff_met=False, linked=False,
                                 title="Whole Lot of BS - 1972 Version")
        items = self._collect_request_items(test_db)
        assert len(items) == 1
        assert items[0][7] is not None
        req = test_db.get_request("req-fk")
        assert req["cutoff_met"] == 0
        assert req["current_quality"]

    def test_request_linked_track_file_counts_as_owned(self, test_db, seeded_users):
        self._seed_owned_request(test_db, seeded_users, file_cutoff_met=True, linked=True,
                                 title="Totally Different Title")
        assert self._collect_request_items(test_db) == []
        req = test_db.get_request("req-fk")
        assert req["status"] == "available"

    def test_missing_sweep_keeps_monitoring_when_multiple_editions_allowed(self, test_db, seeded_users):
        """Setting allow_multiple_editions True keeps missing tracks monitored and searched."""
        test_db.update_media_management_settings({"allow_multiple_editions": True})
        worker = WantedBacklogWorker()
        worker.pace_delay = 0.01

        # Seed enabled indexer and download client so search gate passes
        test_db.create_indexer(
            {
                "id": "idx-sweep-2",
                "name": "Prowlarr",
                "indexer_type": "torznab",
                "host_url": "http://127.0.0.1:9696/1",
                "api_key": "key",
                "enabled": True,
            }
        )
        test_db.create_download_client(
            {
                "id": "c-sweep-2",
                "name": "qBit",
                "driver_type": "qbittorrent",
                "host_url": "http://127.0.0.1:8080",
                "enabled": True,
            }
        )

        test_db.upsert_library_artist({"id": "art-prince-2", "name": "Prince", "monitored": True})
        test_db.upsert_library_album({"id": "alb-orig-2", "artist_id": "art-prince-2", "title": "Sign O' The Times", "monitored": True})
        test_db.upsert_library_album({"id": "alb-deluxe-2", "artist_id": "art-prince-2", "title": "Sign O' The Times (Super Deluxe Edition)", "monitored": True})

        test_db.upsert_library_track({
            "id": "trk-owned-2",
            "album_id": "alb-orig-2",
            "artist_id": "art-prince-2",
            "title": "U Got the Look",
            "monitored": True,
        })
        test_db.upsert_library_file({
            "track_id": "trk-owned-2",
            "file_path": "/music/Prince/Sign O The Times/U Got the Look.flac",
            "cutoff_met": True,
        })

        test_db.upsert_library_track({
            "id": "trk-remaster-2",
            "album_id": "alb-deluxe-2",
            "artist_id": "art-prince-2",
            "title": "U Got The Look - 2020 Remaster",
            "monitored": True,
        })

        mock_grab = MagicMock(return_value={"success": True, "download_id": "dl-auto-2"})

        with patch.object(acquisition_coordinator, "search_and_grab", mock_grab):
            items = worker._collect_sweep_items(test_db)
            assert items is not None
            assert any(item[8] == "trk-remaster-2" for item in items)

            stats = worker.poll_once(test_db)
            assert mock_grab.call_count == 1
            assert stats["items_grabbed"] == 1
            assert test_db.get_library_track("trk-remaster-2")["monitored"] is True

    def test_missing_sweep_respects_duration_for_owned_check(self, test_db, seeded_users):
        """Wanted track 251s vs owned same title 243.9s (>5s difference) is not treated as owned; remains monitored and searched."""
        worker = WantedBacklogWorker()
        worker.pace_delay = 0.01

        # Seed enabled indexer and download client so search gate passes
        test_db.create_indexer(
            {
                "id": "idx-sweep-dur",
                "name": "Prowlarr",
                "indexer_type": "torznab",
                "host_url": "http://127.0.0.1:9696/1",
                "api_key": "key",
                "enabled": True,
            }
        )
        test_db.create_download_client(
            {
                "id": "c-sweep-dur",
                "name": "qBit",
                "driver_type": "qbittorrent",
                "host_url": "http://127.0.0.1:8080",
                "enabled": True,
            }
        )

        test_db.upsert_library_artist({"id": "art-dur", "name": "Artist Dur", "monitored": True})
        test_db.upsert_library_album({"id": "alb-dur-1", "artist_id": "art-dur", "title": "Album One", "monitored": True})
        test_db.upsert_library_album({"id": "alb-dur-2", "artist_id": "art-dur", "title": "Album Two", "monitored": True})

        # Owned track on Album One: duration 243.9s
        test_db.upsert_library_track({
            "id": "trk-owned-dur",
            "album_id": "alb-dur-1",
            "artist_id": "art-dur",
            "title": "Song Title",
            "duration_seconds": 243.9,
            "monitored": True,
        })
        test_db.upsert_library_file({
            "track_id": "trk-owned-dur",
            "file_path": "/music/Artist Dur/Album One/Song Title.flac",
            "cutoff_met": True,
        })

        # Monitored file-less track on Album Two: duration 251.0s (difference is 7.1s > 5s)
        test_db.upsert_library_track({
            "id": "trk-wanted-dur",
            "album_id": "alb-dur-2",
            "artist_id": "art-dur",
            "title": "Song Title",
            "duration_seconds": 251.0,
            "monitored": True,
        })

        mock_grab = MagicMock(return_value={"success": True, "download_id": "dl-auto-dur"})

        with patch.object(acquisition_coordinator, "search_and_grab", mock_grab):
            items = worker._collect_sweep_items(test_db)
            assert items is not None
            assert any(item[8] == "trk-wanted-dur" for item in items)

            stats = worker.poll_once(test_db)
            assert mock_grab.call_count == 1
            assert stats["items_grabbed"] == 1
            assert test_db.get_library_track("trk-wanted-dur")["monitored"] is True

    def test_backlog_worker_poll_once_finds_unfulfilled_and_executes_search(self, test_db, seeded_users):
        """Validates poll_once finds unfulfilled requests and missing tracks, updating statuses."""
        worker = WantedBacklogWorker()
        worker.pace_delay = 0.01

        # 1. Seed unfulfilled request
        req = MusicRequest(
            id="req-sweep-1",
            user_id=seeded_users["alice"]["id"],
            item_type="album",
            title="Discovery",
            artist="Daft Punk",
            album="Discovery",
            status=RequestStatus.PENDING,
        )
        test_db.create_request(req)

        # Seed enabled indexer and download client so search gate passes
        test_db.create_indexer(
            {
                "id": "idx-sweep-1",
                "name": "Prowlarr",
                "indexer_type": "torznab",
                "host_url": "http://127.0.0.1:9696/1",
                "api_key": "key",
                "enabled": True,
            }
        )
        test_db.create_download_client(
            {
                "id": "c-sweep-1",
                "name": "qBit",
                "driver_type": "qbittorrent",
                "host_url": "http://127.0.0.1:8080",
                "enabled": True,
            }
        )

        # 2. Seed unmonitored missing track
        test_db.upsert_playlist("pl-1", "My Playlist", "spotify")
        test_db.record_sync_result(
            playlist_id="pl-1",
            status="success",
            missing_tracks=[
                {
                    "title": "One More Time",
                    "artist": "Daft Punk",
                    "album": "Discovery",
                    "url": "http://spotify/track/1",
                }
            ],
        )

        mock_grab = MagicMock(return_value={"success": True, "download_id": "dl-auto-1"})

        with patch.object(acquisition_coordinator, "search_and_grab", mock_grab):
            stats = worker.poll_once(test_db)

            assert stats["items_checked"] == 2
            assert stats["items_grabbed"] == 2
            assert stats["errors"] == 0
            assert mock_grab.call_count == 2

            # Verify request status transitioned to processing
            updated_req = test_db.get_request("req-sweep-1")
            assert updated_req is not None
            assert updated_req["status"] == "processing"

            # Verify missing track status transitioned to grabbed
            missing_tracks = test_db.get_missing_tracks()
            assert len(missing_tracks) == 1
            assert missing_tracks[0]["lidarr_status"] == "grabbed"

            # Verify telemetry status
            status_dict = worker.get_status()
            assert status_dict["items_checked"] == 2
            assert status_dict["items_grabbed"] == 2
            assert status_dict["last_run_at"] is not None

    def test_backlog_sweep_stops_when_soulseek_goes_offline(self, test_db, seeded_users):
        worker = WantedBacklogWorker()
        worker.pace_delay = 0.0

        for i in range(1, 4):
            req = MusicRequest(
                id=f"req-sweep-offline-{i}",
                user_id=seeded_users["alice"]["id"],
                item_type="track",
                title=f"Track {i}",
                artist="Artist",
                status=RequestStatus.PENDING,
            )
            test_db.create_request(req)

        test_db.create_download_client(
            {
                "id": "c-slskd",
                "name": "slskd",
                "driver_type": "slskd",
                "host_url": "http://127.0.0.1:5030",
                "enabled": True,
            }
        )

        _set_soulseek_offline(False)

        def mock_search_and_grab(*args, **kwargs):
            _set_soulseek_offline(True)
            return {"success": False}

        with patch.object(acquisition_coordinator, "search_and_grab", side_effect=mock_search_and_grab) as mock_grab, \
             patch("trackseerr.acquisition_coordinator.soulseek_offline_reason", return_value=None):
            stats = worker.poll_once(test_db)
            assert mock_grab.call_count == 1
            assert stats["items_checked"] == 1

        events = test_db.conn.execute("SELECT * FROM system_events WHERE event_type = 'backlog_sweep'").fetchall()
        assert len(events) >= 1
        assert "stopped: Soulseek is not connected" in events[-1]["message"]
        assert events[-1]["severity"] == "warning"

    def test_backlog_sweep_continues_when_indexers_remain(self, test_db, seeded_users):
        worker = WantedBacklogWorker()
        worker.pace_delay = 0.0

        for i in range(1, 4):
            req = MusicRequest(
                id=f"req-sweep-cont-{i}",
                user_id=seeded_users["alice"]["id"],
                item_type="track",
                title=f"Track {i}",
                artist="Artist",
                status=RequestStatus.PENDING,
            )
            test_db.create_request(req)

        test_db.create_download_client(
            {
                "id": "c-slskd",
                "name": "slskd",
                "driver_type": "slskd",
                "host_url": "http://127.0.0.1:5030",
                "enabled": True,
            }
        )
        test_db.create_indexer(
            {
                "id": "idx-torznab-1",
                "name": "TorrentLeech",
                "indexer_type": "torznab",
                "host_url": "http://prowlarr:9696",
                "enabled": True,
            }
        )
        test_db.create_download_client(
            {
                "id": "c-qbit-1",
                "name": "qBittorrent",
                "driver_type": "qbittorrent",
                "host_url": "http://qbittorrent:8080",
                "enabled": True,
            }
        )

        _set_soulseek_offline(False)

        def mock_search_and_grab(*args, **kwargs):
            _set_soulseek_offline(True)
            return {"success": False}

        with patch.object(acquisition_coordinator, "search_and_grab", side_effect=mock_search_and_grab) as mock_grab, \
             patch("trackseerr.acquisition_coordinator.soulseek_offline_reason", return_value=None):
            stats = worker.poll_once(test_db)
            assert mock_grab.call_count == 3
            assert stats["items_checked"] == 3

        events = test_db.conn.execute("SELECT * FROM system_events WHERE event_type = 'backlog_sweep'").fetchall()
        assert len(events) >= 1
        assert "stopped" not in events[-1]["message"].lower()

    def test_backlog_poll_skips_when_soulseek_offline(self, test_db, seeded_users):
        worker = WantedBacklogWorker()
        worker.pace_delay = 0.0

        req = MusicRequest(
            id="req-sweep-gate-1",
            user_id=seeded_users["alice"]["id"],
            item_type="track",
            title="Track 1",
            artist="Artist",
            status=RequestStatus.PENDING,
        )
        test_db.create_request(req)

        test_db.create_download_client(
            {
                "id": "c-slskd",
                "name": "slskd",
                "driver_type": "slskd",
                "host_url": "http://127.0.0.1:5030",
                "enabled": True,
            }
        )

        with patch("trackseerr.acquisition_coordinator.soulseek_offline_reason", return_value="Soulseek is not connected (slskd is not logged in)"), \
             patch.object(acquisition_coordinator, "search_and_grab") as mock_grab:
            res = worker.poll_once(test_db)
            assert res.get("skipped") == "Soulseek is not connected (slskd is not logged in)"
            assert mock_grab.call_count == 0

    def test_backlog_poll_clears_stale_offline_flag_before_sweep(self, test_db, seeded_users):
        worker = WantedBacklogWorker()
        worker.pace_delay = 0.0

        for idx in (1, 2):
            req = MusicRequest(
                id=f"req-stale-flag-{idx}",
                user_id=seeded_users["alice"]["id"],
                item_type="track",
                title=f"Track {idx}",
                artist="Artist",
                status=RequestStatus.PENDING,
            )
            test_db.create_request(req)

        _set_soulseek_offline(True)
        assert soulseek_offline_flagged() is True

        searched = []

        def mock_search_and_grab(artist, title, *args, **kwargs):
            searched.append((artist, title))
            return {"success": True}

        with patch("trackseerr.backlog_worker._gate_search", return_value=None), \
             patch.object(acquisition_coordinator, "search_and_grab", side_effect=mock_search_and_grab) as mock_grab:
            stats = worker.poll_once(test_db)
            assert mock_grab.call_count == 2
            assert stats["items_checked"] == 2
            assert soulseek_offline_flagged() is False
            assert len(searched) == 2

    def test_backlog_worker_poll_once_skips_active_downloads(self, test_db, seeded_users):
        """Validates poll_once skips requests and tracks that already have active transfers."""
        worker = WantedBacklogWorker()
        worker.pace_delay = 0.01

        # 1. Seed request with active download
        req = MusicRequest(
            id="req-active-1",
            user_id=seeded_users["alice"]["id"],
            item_type="album",
            title="Currents",
            artist="Tame Impala",
            album="Currents",
            status=RequestStatus.PROCESSING,
        )
        test_db.create_request(req)

        test_db.create_download_client(
            {
                "id": "c1",
                "name": "qBit",
                "driver_type": "qbittorrent",
                "host_url": "http://127.0.0.1:8080",
                "enabled": True,
            }
        )

        active_dl = ActiveDownload(
            id="dl-100",
            request_id="req-active-1",
            client_id="c1",
            download_hash="hash-100",
            title="Tame Impala - Currents",
            artist="Tame Impala",
            item_type="album",
            status=DownloadStatus.DOWNLOADING.value,
        )
        test_db.create_active_download(active_dl)

        # 2. Seed missing track that matches an active download
        test_db.upsert_playlist("pl-2", "Indie Playlist", "spotify")
        test_db.record_sync_result(
            playlist_id="pl-2",
            status="success",
            missing_tracks=[
                {
                    "title": "Tame Impala - Currents",
                    "artist": "Tame Impala",
                    "album": "Currents",
                    "url": "http://spotify/track/2",
                }
            ],
        )

        mock_grab = MagicMock()
        with patch.object(acquisition_coordinator, "search_and_grab", mock_grab):
            stats = worker.poll_once(test_db)
            assert stats["items_checked"] == 0
            assert stats["items_grabbed"] == 0
            mock_grab.assert_not_called()

    def test_sweep_skips_track_with_completed_download(self, test_db, seeded_users):
        """An active download in status 'completed' suppresses a duplicate sweep search for that artist/title."""
        worker = WantedBacklogWorker()
        worker.pace_delay = 0.01

        test_db.create_download_client(
            {
                "id": "c-comp-1",
                "name": "qBit",
                "driver_type": "qbittorrent",
                "host_url": "http://127.0.0.1:8080",
                "enabled": True,
            }
        )
        test_db.create_active_download(
            ActiveDownload(
                id="dl-comp-1",
                client_id="c-comp-1",
                download_hash="hash-comp-1",
                title="Tame Impala - Currents",
                artist="Tame Impala",
                item_type="track",
                status=DownloadStatus.COMPLETED.value,
            )
        )
        test_db.upsert_playlist("pl-comp-1", "Indie Playlist", "spotify")
        test_db.record_sync_result(
            playlist_id="pl-comp-1",
            status="success",
            missing_tracks=[
                {
                    "title": "Tame Impala - Currents",
                    "artist": "Tame Impala",
                    "album": "Currents",
                    "url": "http://spotify/track/comp-1",
                }
            ],
        )

        items = worker._collect_sweep_items(test_db)
        assert items is not None
        assert all(
            (it[0].strip().lower(), it[1].strip().lower()) != ("tame impala", "tame impala - currents")
            for it in items
        )

    def test_sweep_ignores_completed_download_already_imported(self, test_db, seeded_users):
        """A completed download with placed_files (already imported, still seeding) does not block sweep."""
        worker = WantedBacklogWorker()
        worker.pace_delay = 0.01

        test_db.create_download_client(
            {
                "id": "c-comp-2",
                "name": "qBit",
                "driver_type": "qbittorrent",
                "host_url": "http://127.0.0.1:8080",
                "enabled": True,
            }
        )
        test_db.create_active_download(
            ActiveDownload(
                id="dl-comp-2",
                client_id="c-comp-2",
                download_hash="hash-comp-2",
                title="Tame Impala - Currents",
                artist="Tame Impala",
                item_type="track",
                status=DownloadStatus.COMPLETED.value,
            )
        )
        test_db.set_download_placed_files("dl-comp-2", ["/music/Tame Impala/Currents.flac"], "copy")
        test_db.upsert_playlist("pl-comp-2", "Indie Playlist", "spotify")
        test_db.record_sync_result(
            playlist_id="pl-comp-2",
            status="success",
            missing_tracks=[
                {
                    "title": "Tame Impala - Currents",
                    "artist": "Tame Impala",
                    "album": "Currents",
                    "url": "http://spotify/track/comp-2",
                }
            ],
        )

        items = worker._collect_sweep_items(test_db)
        assert items is not None
        assert any(
            (it[0].strip().lower(), it[1].strip().lower()) == ("tame impala", "tame impala - currents")
            for it in items
        )

    def test_sweep_dedupes_same_song_on_two_editions(self, test_db, seeded_users):
        """Two monitored missing catalog tracks with the same artist and title are deduped to one sweep item."""
        worker = WantedBacklogWorker()
        worker.pace_delay = 0.01

        test_db.create_indexer(
            {
                "id": "idx-dedupe-1",
                "name": "Prowlarr",
                "indexer_type": "torznab",
                "host_url": "http://127.0.0.1:9696/1",
                "api_key": "key",
                "enabled": True,
            }
        )
        test_db.create_download_client(
            {
                "id": "c-dedupe-1",
                "name": "qBit",
                "driver_type": "qbittorrent",
                "host_url": "http://127.0.0.1:8080",
                "enabled": True,
            }
        )
        test_db.upsert_library_artist({"id": "art-bj", "name": "Blank & Jones", "monitored": True})
        test_db.upsert_library_album({"id": "alb-ed-1", "artist_id": "art-bj", "title": "Relax Edition 1", "monitored": True})
        test_db.upsert_library_album({"id": "alb-ed-2", "artist_id": "art-bj", "title": "Relax Edition 2", "monitored": True})
        test_db.upsert_library_track({
            "id": "trk-ed-1",
            "album_id": "alb-ed-1",
            "artist_id": "art-bj",
            "title": "All My Life (Blank & Jones Balearic ambient remix)",
            "monitored": True,
        })
        test_db.upsert_library_track({
            "id": "trk-ed-2",
            "album_id": "alb-ed-2",
            "artist_id": "art-bj",
            "title": "All My Life (Blank & Jones Balearic ambient remix)",
            "monitored": True,
        })

        items = worker._collect_sweep_items(test_db)
        assert items is not None
        matching = [
            it for it in items
            if it[0].strip().lower() == "blank & jones"
            and it[1].strip().lower() == "all my life (blank & jones balearic ambient remix)"
        ]
        assert len(matching) == 1
        assert matching[0][8] == "trk-ed-1"

    def test_sweep_skips_backed_off_item(self, test_db, seeded_users):
        worker = WantedBacklogWorker()
        worker.pace_delay = 0.0

        test_db.create_indexer(
            {
                "id": "idx-sweep-bo",
                "name": "Prowlarr",
                "indexer_type": "torznab",
                "host_url": "http://127.0.0.1:9696/1",
                "api_key": "key",
                "enabled": True,
            }
        )
        test_db.create_download_client(
            {
                "id": "c-sweep-bo",
                "name": "qBit",
                "driver_type": "qbittorrent",
                "host_url": "http://127.0.0.1:8080",
                "enabled": True,
            }
        )

        req_a = MusicRequest(
            id="req-bo-a",
            user_id=seeded_users["alice"]["id"],
            item_type="track",
            title="Track A",
            artist="Artist A",
            status=RequestStatus.PENDING,
        )
        req_b = MusicRequest(
            id="req-bo-b",
            user_id=seeded_users["alice"]["id"],
            item_type="track",
            title="Track B",
            artist="Artist B",
            status=RequestStatus.PENDING,
        )
        test_db.create_request(req_a)
        test_db.create_request(req_b)

        # Seed 10 recent search_log rows for item A (last one 1 h ago)
        for _ in range(10):
            test_db.record_search(
                source_name="slskd",
                source_type="slskd",
                query_artist="Artist A",
                query_title="Track A",
                rung=1,
                request_id="req-bo-a",
            )
        test_db.conn.execute("UPDATE search_log SET created_at = datetime('now', '-1 hour') WHERE request_id = 'req-bo-a'")
        test_db.conn.commit()

        mock_grab = MagicMock(return_value={"success": True, "download_id": "dl-auto-1"})
        with patch.object(acquisition_coordinator, "search_and_grab", mock_grab):
            stats = worker.poll_once(test_db)
            assert mock_grab.call_count == 1
            assert mock_grab.call_args[1]["title"] == "Track B"
            assert stats["items_backed_off"] == 1
            assert stats["items_checked"] == 1

        events = test_db.conn.execute("SELECT * FROM system_events WHERE event_type = 'backlog_sweep'").fetchall()
        assert len(events) >= 1
        assert "1 skipped (searched often with no luck)" in events[-1]["message"]

    def test_sweep_backs_off_playlist_missing_track(self, test_db):
        worker = WantedBacklogWorker()
        worker.pace_delay = 0.0

        test_db.create_indexer(
            {
                "id": "idx-sweep-pl-bo",
                "name": "Prowlarr",
                "indexer_type": "torznab",
                "host_url": "http://127.0.0.1:9696/1",
                "api_key": "key",
                "enabled": True,
            }
        )
        test_db.create_download_client(
            {
                "id": "c-sweep-pl-bo",
                "name": "qBit",
                "driver_type": "qbittorrent",
                "host_url": "http://127.0.0.1:8080",
                "enabled": True,
            }
        )

        test_db.upsert_playlist("pl-bo-1", "Playlist Backoff", "spotify")
        test_db.record_sync_result(
            playlist_id="pl-bo-1",
            status="success",
            missing_tracks=[
                {
                    "title": "Track A",
                    "artist": "Artist A",
                    "album": "Album A",
                    "url": "http://spotify/track/a",
                },
                {
                    "title": "Track B",
                    "artist": "Artist B",
                    "album": "Album B",
                    "url": "http://spotify/track/b",
                },
            ],
        )
        missing_tracks = test_db.get_missing_tracks()
        missing_a = next(t for t in missing_tracks if t["title"] == "Track A")
        id_a = missing_a["id"]

        for _ in range(10):
            test_db.record_search(
                source_name="slskd",
                source_type="slskd",
                query_artist="Artist A",
                query_title="Track A",
                rung=1,
                trigger_ref="missing:artist a|track a",
            )
        test_db.conn.execute(
            "UPDATE search_log SET created_at = datetime('now', '-1 hour') WHERE trigger_ref = ?",
            ("missing:artist a|track a",),
        )
        test_db.conn.commit()

        mock_grab = MagicMock(return_value={"success": True, "download_id": "dl-auto-1"})
        with patch.object(acquisition_coordinator, "search_and_grab", mock_grab):
            stats = worker._sweep(test_db)
            assert mock_grab.call_count == 1
            assert mock_grab.call_args[1]["title"] == "Track B"
            assert stats["items_backed_off"] == 1
            assert stats["items_checked"] == 1

    def test_sweep_tags_missing_search_with_trigger_ref(self, test_db):
        worker = WantedBacklogWorker()
        worker.pace_delay = 0.0

        test_db.create_indexer(
            {
                "id": "idx-sweep-pl-tag",
                "name": "Prowlarr",
                "indexer_type": "torznab",
                "host_url": "http://127.0.0.1:9696/1",
                "api_key": "key",
                "enabled": True,
            }
        )
        test_db.create_download_client(
            {
                "id": "c-sweep-pl-tag",
                "name": "qBit",
                "driver_type": "qbittorrent",
                "host_url": "http://127.0.0.1:8080",
                "enabled": True,
            }
        )

        test_db.upsert_playlist("pl-tag-1", "Playlist Tag", "spotify")
        test_db.record_sync_result(
            playlist_id="pl-tag-1",
            status="success",
            missing_tracks=[
                {
                    "title": "Track Missing",
                    "artist": "Artist Missing",
                    "album": "Album Missing",
                    "url": "http://spotify/track/missing",
                },
            ],
        )

        mock_grab = MagicMock(return_value={"success": True, "download_id": "dl-auto-2"})
        with patch.object(acquisition_coordinator, "search_and_grab", mock_grab):
            stats = worker._sweep(test_db)
            assert mock_grab.call_count == 1
            trigger = mock_grab.call_args[1]["trigger"]
            assert trigger.ref == "missing:artist missing|track missing"
            assert trigger.kind == "wanted"
            assert trigger.label == "Wanted search"

    def test_sweep_backoff_survives_missing_track_resync(self, test_db):
        worker = WantedBacklogWorker()
        worker.pace_delay = 0.0

        test_db.create_indexer(
            {
                "id": "idx-sweep-pl-resync",
                "name": "Prowlarr",
                "indexer_type": "torznab",
                "host_url": "http://127.0.0.1:9696/1",
                "api_key": "key",
                "enabled": True,
            }
        )
        test_db.create_download_client(
            {
                "id": "c-sweep-pl-resync",
                "name": "qBit",
                "driver_type": "qbittorrent",
                "host_url": "http://127.0.0.1:8080",
                "enabled": True,
            }
        )

        test_db.upsert_playlist("pl-resync-1", "Playlist Resync", "spotify")
        test_db.record_sync_result(
            playlist_id="pl-resync-1",
            status="success",
            missing_tracks=[
                {
                    "title": "Track A",
                    "artist": "Artist A",
                    "album": "Album A",
                    "url": "http://spotify/track/a",
                },
            ],
        )
        missing_tracks_before = test_db.get_missing_tracks()
        orig_id = missing_tracks_before[0]["id"]

        for _ in range(10):
            test_db.record_search(
                source_name="slskd",
                source_type="slskd",
                query_artist="Artist A",
                query_title="Track A",
                rung=1,
                trigger_ref="missing:artist a|track a",
            )
        test_db.conn.execute(
            "UPDATE search_log SET created_at = datetime('now', '-1 hour') WHERE trigger_ref = ?",
            ("missing:artist a|track a",),
        )
        test_db.conn.commit()

        # Simulate playlist re-sync: old missing_tracks row deleted, new row added with new id
        test_db.conn.execute("DELETE FROM missing_tracks WHERE id = ?", (orig_id,))
        test_db.conn.commit()
        test_db.record_sync_result(
            playlist_id="pl-resync-1",
            status="success",
            missing_tracks=[
                {
                    "title": "Track A",
                    "artist": "Artist A",
                    "album": "Album A",
                    "url": "http://spotify/track/a",
                },
            ],
        )
        missing_tracks_after = test_db.get_missing_tracks()
        assert missing_tracks_after[0]["id"] != orig_id

        mock_grab = MagicMock(return_value={"success": True, "download_id": "dl-auto-3"})
        with patch.object(acquisition_coordinator, "search_and_grab", mock_grab):
            stats = worker._sweep(test_db)
            mock_grab.assert_not_called()
            assert stats["items_backed_off"] == 1

    def test_missing_ref_normalizes_and_rejects_blank(self):
        assert _missing_ref(" Weaver Beats ", "Lean") == "missing:weaver beats|lean"
        assert _missing_ref("", "x") is None
        assert _missing_ref("a", None) is None
        assert _missing_ref("   ", "x") is None
        assert _missing_ref("a", "   ") is None
        assert _missing_ref(None, "x") is None

    def test_sweep_backoff_does_not_affect_manual_search(self, test_db, seeded_users):
        worker = WantedBacklogWorker()
        worker.pace_delay = 0.0

        test_db.create_indexer(
            {
                "id": "idx-sweep-bo-man",
                "name": "Prowlarr",
                "indexer_type": "torznab",
                "host_url": "http://127.0.0.1:9696/1",
                "api_key": "key",
                "enabled": True,
            }
        )
        test_db.create_download_client(
            {
                "id": "c-sweep-bo-man",
                "name": "qBit",
                "driver_type": "qbittorrent",
                "host_url": "http://127.0.0.1:8080",
                "enabled": True,
            }
        )

        req_a = MusicRequest(
            id="req-bo-man-a",
            user_id=seeded_users["alice"]["id"],
            item_type="track",
            title="Track A",
            artist="Artist A",
            status=RequestStatus.PENDING,
        )
        test_db.create_request(req_a)

        # Seed 10 recent search_log rows for item A (last one 1 h ago)
        for _ in range(10):
            test_db.record_search(
                source_name="slskd",
                source_type="slskd",
                query_artist="Artist A",
                query_title="Track A",
                rung=1,
                request_id="req-bo-man-a",
            )
        test_db.conn.execute("UPDATE search_log SET created_at = datetime('now', '-1 hour') WHERE request_id = 'req-bo-man-a'")
        test_db.conn.commit()

        target_a = {
            "artist": "Artist A",
            "title": "Track A",
            "request_id": "req-bo-man-a",
        }

        mock_grab = MagicMock(return_value={"success": True, "download_id": "dl-man-1"})
        with patch.object(acquisition_coordinator, "search_and_grab", mock_grab):
            queued = worker.search_wanted_tracks(test_db, [target_a])
            assert queued == 1
            if worker.last_search_thread:
                worker.last_search_thread.join(timeout=5.0)
            mock_grab.assert_called_once()
            assert mock_grab.call_args[1]["title"] == "Track A"


# =============================================================================
# 3. RSSSyncWorker Tests
# =============================================================================


class TestRSSSyncWorker:
    def test_rss_skips_paused_indexer(self, test_db):
        """Validates that RSSSyncWorker skips indexers currently paused by backoff."""
        worker = RSSSyncWorker()
        test_db.create_indexer(
            {
                "id": "idx-rss-paused",
                "name": "Paused Indexer",
                "indexer_type": "torznab",
                "host_url": "http://127.0.0.1:9696",
                "enabled": True,
            }
        )

        indexer_status.record_failure("idx-rss-paused", RuntimeError("error 1"))
        indexer_status.record_failure("idx-rss-paused", RuntimeError("error 2"))
        assert indexer_status.paused_until("idx-rss-paused") is not None

        mock_driver = MagicMock()
        with patch("trackseerr.backlog_worker.get_indexer_driver", return_value=mock_driver):
            res = worker._fetch_recent_releases({"id": "idx-rss-paused", "name": "Paused Indexer"})
            assert res is None
            mock_driver.fetch_recent.assert_not_called()

    def test_rss_worker_start_stop_lifecycle(self, test_db):
        """Tests start, running state, and clean stop of RSSSyncWorker."""
        worker = RSSSyncWorker()
        assert worker.is_running() is False

        started = worker.start(db=test_db, interval_seconds=900)
        assert started is True
        assert worker.is_running() is True

        worker.stop(timeout=2.0)
        assert worker.is_running() is False

    def test_rss_worker_poll_once_matches_wanted_and_dispatches_grab(self, test_db, seeded_users):
        """Validates poll_once scans recent releases, matches wanted request, and dispatches grab."""
        worker = RSSSyncWorker()

        # 1. Seed enabled indexer and qBittorrent client
        test_db.create_indexer(
            {
                "id": "idx-rss-1",
                "name": "Local Indexer",
                "indexer_type": "torznab",
                "host_url": "http://127.0.0.1:9696",
                "enabled": True,
            }
        )
        test_db.create_download_client(
            {
                "id": "c-qbit-1",
                "name": "Main qBittorrent",
                "driver_type": "qbittorrent",
                "host_url": "http://127.0.0.1:8080",
                "enabled": True,
                "priority": 1,
            }
        )

        # 2. Seed wanted request
        req = MusicRequest(
            id="req-rss-target",
            user_id=seeded_users["bob"]["id"],
            item_type="album",
            title="Random Access Memories",
            artist="Daft Punk",
            album="Random Access Memories",
            status=RequestStatus.PENDING,
        )
        test_db.create_request(req)

        # 3. Mock indexer fetch_recent returning 1 non-match and 1 match
        candidate_non_match = AcquisitionSearchResult(
            download_id="dl-other",
            title="The Cure - Disintegration (1989) [FLAC]",
            artist="The Cure",
            album="Disintegration",
            size_bytes=300000000,
            protocol="torrent",
        )
        candidate_match = AcquisitionSearchResult(
            download_id="dl-daft",
            title="Daft Punk - Random Access Memories (2013) [FLAC 16bit]",
            artist="Daft Punk",
            album="Random Access Memories",
            size_bytes=420000000,
            protocol="torrent",
            download_url="magnet:?xt=urn:btih:daftpunkhash123",
            extra={"indexer_name": "Local Indexer"},
        )

        mock_idx_driver = MagicMock()
        mock_idx_driver.fetch_recent.return_value = [candidate_non_match, candidate_match]

        mock_client_driver = MagicMock()
        mock_client_driver.download.return_value = "daftpunkhash123"

        with patch("trackseerr.backlog_worker.get_indexer_driver", return_value=mock_idx_driver), \
             patch("trackseerr.backlog_worker.get_acquisition_driver", return_value=mock_client_driver):

            stats = worker.poll_once(test_db)

            assert stats["releases_scanned"] == 2
            assert stats["grabs_triggered"] == 1
            assert stats["errors"] == 0

            # Verify active download was recorded in database
            downloads = test_db.list_active_downloads()
            assert len(downloads) == 1
            dl = downloads[0]
            assert dl["request_id"] == "req-rss-target"
            assert dl["client_id"] == "c-qbit-1"
            assert dl["download_hash"] == "daftpunkhash123"
            assert dl["status"] == "queued"

            # The grab lands in history with indexer / quality / protocol, and on the queue row too
            history, total = test_db.list_download_history(1, 10, "asc")
            assert total == 1 and history[0]["event"] == "grabbed"
            assert history[0]["download_id"] == dl["id"]
            assert history[0]["indexer"] == "Local Indexer" and history[0]["protocol"] == "torrent"
            assert history[0]["quality"]
            queue_row = test_db.get_native_queue_item(dl["id"])
            assert queue_row["indexer"] == "Local Indexer" and queue_row["protocol"] == "torrent" and queue_row["quality"]

            # Verify request status transitioned to processing
            updated_req = test_db.get_request("req-rss-target")
            assert updated_req is not None
            assert updated_req["status"] == "processing"

    def test_rss_worker_quality_profile_rejection(self, test_db, seeded_users):
        """Validates that candidate releases rejected by the quality profile are not grabbed."""
        worker = RSSSyncWorker()

        test_db.create_indexer(
            {
                "id": "idx-q-1",
                "name": "Indexer",
                "indexer_type": "torznab",
                "host_url": "http://127.0.0.1:9696",
                "enabled": True,
            }
        )
        test_db.create_download_client(
            {
                "id": "c-qbit-2",
                "name": "qBit",
                "driver_type": "qbittorrent",
                "host_url": "http://127.0.0.1:8080",
                "enabled": True,
            }
        )

        req = MusicRequest(
            id="req-q-reject",
            user_id=seeded_users["alice"]["id"],
            item_type="album",
            title="Ok Computer",
            artist="Radiohead",
            album="Ok Computer",
            status=RequestStatus.PENDING,
        )
        test_db.create_request(req)

        # Mock candidate with unacceptable format
        candidate_bad_quality = AcquisitionSearchResult(
            download_id="dl-bad",
            title="Radiohead - OK Computer (1997) [MP3 192kbps]",
            artist="Radiohead",
            album="OK Computer",
            size_bytes=80000000,
            protocol="torrent",
        )

        mock_idx_driver = MagicMock()
        mock_idx_driver.fetch_recent.return_value = [candidate_bad_quality]

        # Mock evaluate_release returning unacceptable
        mock_eval = MagicMock()
        mock_eval.is_acceptable = False
        mock_eval.rejection_reasons = ["MP3 192 not allowed in profile"]

        with patch("trackseerr.backlog_worker.get_indexer_driver", return_value=mock_idx_driver), \
             patch("trackseerr.backlog_worker.evaluate_release", return_value=mock_eval):

            stats = worker.poll_once(test_db)
            assert stats["releases_scanned"] == 1
            assert stats["grabs_triggered"] == 0

            # No download should be recorded
            assert len(test_db.list_active_downloads()) == 0


# =============================================================================
# 4. POST /api/requests/{id}/retry Endpoint Tests
# =============================================================================


class TestRetryRequestEndpoint:
    def test_retry_request_admin_success(self, app_and_client, seeded_users, test_db, test_config):
        """Admin can retry any request; executes search_and_grab and returns processing status."""
        _, client = app_and_client
        admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)

        # Create request owned by Alice
        req = MusicRequest(
            id="req-retry-1",
            user_id=seeded_users["alice"]["id"],
            item_type="album",
            title="Kid A",
            artist="Radiohead",
            album="Kid A",
            status=RequestStatus.PENDING,
        )
        test_db.create_request(req)

        # Seed native client and indexer
        test_db.create_download_client(
            {
                "id": "c-retry",
                "name": "qBit",
                "driver_type": "qbittorrent",
                "host_url": "http://127.0.0.1:8080",
                "enabled": True,
            }
        )
        test_db.create_indexer(
            {
                "id": "idx-retry",
                "name": "Torznab",
                "indexer_type": "torznab",
                "host_url": "http://127.0.0.1:9696",
                "enabled": True,
            }
        )

        mock_grab = MagicMock(return_value={"success": True, "download_id": "dl-retried-99", "release": "Radiohead - Kid A [FLAC]"})

        with patch.object(acquisition_coordinator, "search_and_grab", mock_grab):
            resp = client.post("/api/requests/req-retry-1/retry", headers=admin_headers)

            assert resp.status_code == 200
            data = resp.json()
            assert data["success"] is True
            assert data["status"] == "processing"
            assert data["download_id"] == "dl-retried-99"
            assert "Kid A" in data["message"]

            # Request in DB is updated to processing
            updated = test_db.get_request("req-retry-1")
            assert updated is not None
            assert updated["status"] == "processing"

    def test_retry_request_owner_forbidden(self, app_and_client, seeded_users, test_db, test_config):
        """Retry is admin-only: even the owner of a request cannot trigger it."""
        _, client = app_and_client
        alice_headers = _auth_headers(seeded_users["alice"], test_db, test_config)

        req = MusicRequest(
            id="req-alice-own",
            user_id=seeded_users["alice"]["id"],
            item_type="track",
            title="Idioteque",
            artist="Radiohead",
            status=RequestStatus.PENDING,
        )
        test_db.create_request(req)

        resp = client.post("/api/requests/req-alice-own/retry", headers=alice_headers)
        assert resp.status_code == 403
        assert test_db.get_request("req-alice-own")["status"] == "pending"

    def test_retry_request_non_owner_forbidden(self, app_and_client, seeded_users, test_db, test_config):
        """Non-admin user cannot retry a request owned by someone else."""
        _, client = app_and_client
        bob_headers = _auth_headers(seeded_users["bob"], test_db, test_config)

        req = MusicRequest(
            id="req-alice-secret",
            user_id=seeded_users["alice"]["id"],
            item_type="album",
            title="In Rainbows",
            artist="Radiohead",
            status=RequestStatus.PENDING,
        )
        test_db.create_request(req)

        resp = client.post("/api/requests/req-alice-secret/retry", headers=bob_headers)
        assert resp.status_code == 403
        assert "Administrator access required" in resp.json()["detail"]

    def test_retry_request_already_available_bad_request(self, app_and_client, seeded_users, test_db, test_config):
        """Retrying an already available/fulfilled request returns HTTP 400."""
        _, client = app_and_client
        admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)

        req = MusicRequest(
            id="req-avail",
            user_id=seeded_users["alice"]["id"],
            item_type="album",
            title="Amnesiac",
            artist="Radiohead",
            status=RequestStatus.AVAILABLE,
        )
        test_db.create_request(req)

        resp = client.post("/api/requests/req-avail/retry", headers=admin_headers)
        assert resp.status_code == 400
        assert "already fulfilled and available" in resp.json()["detail"]

    def test_retry_request_fallback_to_lidarr(self, app_and_client, seeded_users, test_db, test_config):
        """When native search yields no grab, retrying dispatches to Lidarr queue."""
        app, client = app_and_client
        admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)

        mock_lidarr = MagicMock()
        app.dependency_overrides[get_lidarr_client] = lambda: mock_lidarr
        test_db.update_media_management_settings({"library_mode": "lidarr"})

        req = MusicRequest(
            id="req-lidarr-retry",
            user_id=seeded_users["admin"]["id"],
            item_type="album",
            title="Hail to the Thief",
            artist="Radiohead",
            status=RequestStatus.PENDING,
        )
        test_db.create_request(req)

        with patch(
            "trackseerr.lidarr_queue.lidarr_worker.start_trickle", return_value={"status": "started"}
        ) as mock_trickle:
            resp = client.post("/api/requests/req-lidarr-retry/retry", headers=admin_headers)

            assert resp.status_code == 200
            data = resp.json()
            assert data["success"] is True
            assert data["status"] == "processing"
            assert "Lidarr" in data["message"]
            mock_trickle.assert_called_once()

    def test_retry_request_not_found(self, app_and_client, seeded_users, test_db, test_config):
        """Retrying a nonexistent request returns HTTP 404."""
        _, client = app_and_client
        admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)

        resp = client.post("/api/requests/req-ghost-999/retry", headers=admin_headers)
        assert resp.status_code == 404


# =============================================================================
# 5. System Status Telemetry Tests
# =============================================================================


class TestSystemStatusWorkerTelemetry:
    def test_system_status_includes_backlog_and_rss_workers(self, app_and_client, seeded_users, test_db, test_config):
        """GET /api/system/status includes backlog_worker and rss_worker status dictionaries."""
        app, client = app_and_client
        admin_headers = _auth_headers(seeded_users["admin"], test_db, test_config)

        mock_plex = MagicMock()
        mock_plex.test_connection.return_value = (True, "Plex Online")
        app.dependency_overrides[get_plex_client] = lambda: mock_plex

        resp = client.get("/api/system/status", headers=admin_headers)
        assert resp.status_code == 200

        data = resp.json()
        assert "workers" in data
        workers = data["workers"]

        # Check backlog_worker
        assert "backlog_worker" in workers
        bw = workers["backlog_worker"]
        assert isinstance(bw, dict)
        assert "running" in bw
        assert "interval_seconds" in bw
        assert "items_checked" in bw
        assert "items_grabbed" in bw

        # Check rss_worker
        assert "rss_worker" in workers
        rw = workers["rss_worker"]
        assert isinstance(rw, dict)
        assert "running" in rw
        assert "interval_seconds" in rw
        assert "releases_scanned" in rw
        assert "grabs_triggered" in rw


# =============================================================================
# 6. Search Readiness Gate Tests
# =============================================================================


class TestSearchReadinessGate:
    def test_reason_none_with_torznab_indexer_and_qbittorrent_client(self, test_db):
        """When an enabled torznab indexer and enabled qbittorrent client exist, reason is None."""
        test_db.create_indexer({
            "name": "Prowlarr Torrent",
            "indexer_type": "torznab",
            "host_url": "http://127.0.0.1:9696/1",
            "api_key": "key",
            "enabled": True,
        })
        test_db.create_download_client({
            "name": "qBittorrent",
            "driver_type": "qbittorrent",
            "host_url": "http://127.0.0.1:8080",
            "enabled": True,
        })
        assert search_unavailable_reason(test_db) is None

    def test_reason_none_with_only_slskd_client(self, test_db):
        """When only an enabled slskd client is configured, reason is None."""
        test_db.create_download_client({
            "name": "slskd",
            "driver_type": "slskd",
            "host_url": "http://127.0.0.1:5030",
            "api_key": "key",
            "enabled": True,
        })
        assert search_unavailable_reason(test_db) is None

    def test_reason_when_nothing_configured(self, test_db):
        """When no indexers and no clients exist, reason indicates no indexers or Soulseek client."""
        reason = search_unavailable_reason(test_db)
        assert reason == "no indexers or Soulseek client configured"

    def test_reason_when_usenet_indexer_has_only_torrent_client(self, test_db):
        """When only usenet indexers exist with a torrent client, returns usenet client missing reason."""
        test_db.create_indexer({
            "name": "Newznab",
            "indexer_type": "newznab",
            "host_url": "http://127.0.0.1:5076",
            "api_key": "key",
            "enabled": True,
        })
        test_db.create_download_client({
            "name": "qBittorrent",
            "driver_type": "qbittorrent",
            "host_url": "http://127.0.0.1:8080",
            "enabled": True,
        })
        reason = search_unavailable_reason(test_db)
        assert reason == "no download client for usenet indexers"

    def test_disabled_indexer_and_client_do_not_count(self, test_db):
        """Disabled indexers and clients are ignored when determining readiness."""
        test_db.create_indexer({
            "name": "Torznab Disabled",
            "indexer_type": "torznab",
            "host_url": "http://127.0.0.1:9696/1",
            "api_key": "key",
            "enabled": False,
        })
        test_db.create_download_client({
            "name": "qBittorrent Disabled",
            "driver_type": "qbittorrent",
            "host_url": "http://127.0.0.1:8080",
            "enabled": False,
        })
        reason = search_unavailable_reason(test_db)
        assert reason == "no indexers or Soulseek client configured"

    def test_backlog_poll_skips_without_sources_and_logs_once(self, test_db, caplog):
        """WantedBacklogWorker skips when not ready, logs INFO only once on repeats, and does not call _sweep."""
        worker = WantedBacklogWorker()
        caplog.clear()

        with patch.object(worker, "_sweep") as mock_sweep:
            with caplog.at_level("INFO"):
                res1 = worker.poll_once(test_db)
                assert res1.get("skipped") == "no indexers or Soulseek client configured"
                assert res1.get("items_checked") == 0
                mock_sweep.assert_not_called()

                res2 = worker.poll_once(test_db)
                assert res2.get("skipped") == "no indexers or Soulseek client configured"
                mock_sweep.assert_not_called()

        info_logs = [r for r in caplog.records if r.levelname == "INFO" and "WantedBacklogWorker" in r.message]
        assert len(info_logs) == 1
        assert "no indexers or Soulseek client configured — skipping" in info_logs[0].message

    def test_rss_poll_skips_without_sources(self, test_db):
        """RSSSyncWorker skips when not ready and does not call _sync."""
        worker = RSSSyncWorker()

        with patch.object(worker, "_sync") as mock_sync:
            res = worker.poll_once(test_db)
            assert res.get("skipped") == "no indexers or Soulseek client configured"
            assert res.get("releases_scanned") == 0
            assert res.get("grabs_triggered") == 0
            mock_sync.assert_not_called()

    def test_search_wanted_tracks_returns_zero_without_sources(self, test_db):
        """search_wanted_tracks returns 0 without calling mark_tracks_searched when gated."""
        worker = WantedBacklogWorker()
        targets = [{"artist": "Daft Punk", "title": "Get Lucky", "track_id": "trk-1"}]

        with patch.object(test_db, "mark_tracks_searched") as mock_mark:
            res = worker.search_wanted_tracks(test_db, targets)
            assert res == 0
            mock_mark.assert_not_called()

    def test_backlog_poll_runs_when_sources_exist(self, test_db):
        """WantedBacklogWorker executes _sweep when sources exist."""
        test_db.create_indexer({
            "name": "Prowlarr Torrent",
            "indexer_type": "torznab",
            "host_url": "http://127.0.0.1:9696/1",
            "api_key": "key",
            "enabled": True,
        })
        test_db.create_download_client({
            "name": "qBittorrent",
            "driver_type": "qbittorrent",
            "host_url": "http://127.0.0.1:8080",
            "enabled": True,
        })

        worker = WantedBacklogWorker()
        with patch.object(worker, "_sweep", return_value={"items_checked": 1, "items_grabbed": 0, "errors": 0}) as mock_sweep:
            res = worker.poll_once(test_db)
            assert "skipped" not in res
            assert res.get("items_checked") == 1
            mock_sweep.assert_called_once()


def test_bug6_rss_skips_held_release_blocklist_and_exclusions(test_db, seeded_users):
    """RSSSyncWorker rejects candidates previously held for the request, blocklisted, or excluded."""
    worker = RSSSyncWorker()
    test_db.create_indexer({
        "id": "idx-rss-b6",
        "name": "Local Indexer",
        "indexer_type": "torznab",
        "host_url": "http://127.0.0.1:9696",
        "enabled": True,
    })
    test_db.create_download_client({
        "id": "c-qbit-b6",
        "name": "qBittorrent",
        "driver_type": "qbittorrent",
        "host_url": "http://127.0.0.1:8080",
        "enabled": True,
        "priority": 1,
    })
    uid = seeded_users["bob"]["id"]
    test_db.create_request(
        MusicRequest(
            id="req-held", user_id=uid, item_type="album",
            title="Discovery", artist="Daft Punk", album="Discovery", status=RequestStatus.PROCESSING,
        )
    )
    test_db.create_request(
        MusicRequest(
            id="req-blk", user_id=uid, item_type="album",
            title="Homework", artist="Daft Punk", album="Homework", status=RequestStatus.PROCESSING,
        )
    )
    test_db.create_request(
        MusicRequest(
            id="req-exc", user_id=uid, item_type="album",
            title="Human After All", artist="Daft Punk", album="Human After All", status=RequestStatus.PROCESSING,
        )
    )
    # 1. Held release for req-held
    test_db.record_download_event(
        "held", request_id="req-held", release_title="Daft Punk - Discovery (2001) [FLAC]", info_hash="heldhash1",
    )
    # 2. Blocklisted release for req-blk
    test_db.add_to_blocklist(source_title="Daft Punk - Homework (1997) [FLAC]", info_hash="blkhash2", reason="bad")
    # 3. Exclusion for req-exc
    test_db.add_exclusion("album", "Daft Punk", "Human After All")

    candidates = [
        AcquisitionSearchResult(
            download_id="dl-held", title="Daft Punk - Discovery (2001) [FLAC]",
            artist="Daft Punk", album="Discovery", size_bytes=300_000_000, protocol="torrent",
            download_url="magnet:?xt=urn:btih:heldhash1",
        ),
        AcquisitionSearchResult(
            download_id="dl-blk", title="Daft Punk - Homework (1997) [FLAC]",
            artist="Daft Punk", album="Homework", size_bytes=300_000_000, protocol="torrent",
            download_url="magnet:?xt=urn:btih:blkhash2",
        ),
        AcquisitionSearchResult(
            download_id="dl-exc", title="Daft Punk - Human After All (2005) [FLAC]",
            artist="Daft Punk", album="Human After All", size_bytes=300_000_000, protocol="torrent",
        ),
    ]
    mock_idx = MagicMock()
    mock_idx.fetch_recent.return_value = candidates
    mock_dl = MagicMock()
    with patch("trackseerr.backlog_worker.get_indexer_driver", return_value=mock_idx), patch(
        "trackseerr.backlog_worker.get_acquisition_driver", return_value=mock_dl
    ):
        stats = worker.poll_once(test_db)
    assert stats["releases_scanned"] == 3
    assert stats["grabs_triggered"] == 0
    mock_dl.download.assert_not_called()


def test_bug10_skip_owned_track_request_marks_available_when_upgrades_disabled(test_db, seeded_users):
    """_skip_owned_track_request marks owned below-cutoff track requests AVAILABLE when upgrades are disabled."""
    worker = WantedBacklogWorker()
    worker.pace_delay = 0.0
    test_db.create_indexer({
        "id": "idx-b10", "name": "Indexer", "indexer_type": "torznab", "host_url": "http://127.0.0.1:9696", "enabled": True,
    })
    test_db.create_download_client({
        "id": "c-b10", "name": "qBit", "driver_type": "qbittorrent", "host_url": "http://127.0.0.1:8080", "enabled": True,
    })
    test_db.upsert_library_artist({"id": "art-b10", "name": "Artist B10", "monitored": False})
    test_db.upsert_library_album({"id": "alb-b10", "artist_id": "art-b10", "title": "Album B10", "monitored": False})
    test_db.upsert_library_track({
        "id": "trk-b10", "album_id": "alb-b10", "artist_id": "art-b10",
        "title": "Song B10", "track_number": 1, "disc_number": 1, "monitored": False,
    })
    test_db.upsert_library_file({
        "id": "f-b10", "track_id": "trk-b10", "file_path": "/music/b10.mp3",
        "relative_path": "b10.mp3", "codec": "mp3", "quality_name": "MP3 192", "size_bytes": 1000, "cutoff_met": False,
    })
    uid = seeded_users["alice"]["id"]

    # Case 1: global enable_quality_upgrades = False
    test_db.get_media_management_settings()
    test_db.update_media_management_settings({"enable_quality_upgrades": False})
    test_db.create_request(
        MusicRequest(
            id="req-b10-global", user_id=uid, item_type="track",
            title="Song B10", artist="Artist B10", album="Album B10", status=RequestStatus.PROCESSING,
        )
    )
    test_db.set_request_catalog("req-b10-global", status="matched", track_id="trk-b10", album_id="alb-b10")
    with patch.object(acquisition_coordinator, "search_and_grab") as mock_grab:
        worker._sweep(test_db)
    mock_grab.assert_not_called()
    stored = test_db.get_request("req-b10-global")
    assert stored is not None and stored["status"] == "available" and stored["cutoff_met"] == 0

    # Case 2: global enable_quality_upgrades = True, profile upgrade_allowed = False
    test_db.delete_request("req-b10-global")
    test_db.update_media_management_settings({"enable_quality_upgrades": True})
    no_upg_prof = test_db.upsert_quality_profile({
        "id": "prof-no-upg", "name": "No Upgrades", "cutoff": "FLAC", "items": [], "upgrade_allowed": False,
    })
    test_db.create_request(
        MusicRequest(
            id="req-b10-prof", user_id=uid, item_type="track",
            title="Song B10", artist="Artist B10", album="Album B10",
            status=RequestStatus.PROCESSING, quality_profile_id=no_upg_prof["id"],
        )
    )
    test_db.set_request_catalog("req-b10-prof", status="matched", track_id="trk-b10", album_id="alb-b10")
    with patch.object(acquisition_coordinator, "search_and_grab") as mock_grab:
        worker._sweep(test_db)
    mock_grab.assert_not_called()
    stored_prof = test_db.get_request("req-b10-prof")
    assert stored_prof is not None and stored_prof["status"] == "available" and stored_prof["cutoff_met"] == 0

    # Case 3: when both global and profile upgrades are allowed, it stays processing and searches as an upgrade
    test_db.delete_request("req-b10-prof")
    test_db.create_request(
        MusicRequest(
            id="req-b10-upg", user_id=uid, item_type="track",
            title="Song B10", artist="Artist B10", album="Album B10",
            status=RequestStatus.PROCESSING,
        )
    )
    test_db.set_request_catalog("req-b10-upg", status="matched", track_id="trk-b10", album_id="alb-b10")
    with patch.object(acquisition_coordinator, "search_and_grab", return_value={"success": False}) as mock_grab:
        worker._sweep(test_db)
    assert mock_grab.call_count == 1
    assert mock_grab.call_args.kwargs["request_id"] == "req-b10-upg"
    assert mock_grab.call_args.kwargs["min_score"] is not None
    # owned below cutoff with upgrades enabled: available (matches get_cutoff_unmet_requests), still searched
    assert test_db.get_request("req-b10-upg")["status"] == "available"



def test_owned_below_cutoff_request_is_available_when_upgrades_enabled(test_db, seeded_users):
    worker = WantedBacklogWorker()
    worker.pace_delay = 0.0
    test_db.create_indexer({
        "id": "idx-i1", "name": "Indexer", "indexer_type": "torznab", "host_url": "http://127.0.0.1:9696", "enabled": True,
    })
    test_db.create_download_client({
        "id": "c-i1", "name": "qBit", "driver_type": "qbittorrent", "host_url": "http://127.0.0.1:8080", "enabled": True,
    })
    test_db.upsert_library_artist({"id": "art-i1", "name": "Artist I1", "monitored": False})
    test_db.upsert_library_album({"id": "alb-i1", "artist_id": "art-i1", "title": "Album I1", "monitored": False})
    test_db.upsert_library_track({
        "id": "trk-i1", "album_id": "alb-i1", "artist_id": "art-i1", "title": "Song I1", "track_number": 1,
        "disc_number": 1, "monitored": False,
    })
    test_db.upsert_library_file({
        "id": "f-i1", "track_id": "trk-i1", "file_path": "/music/i1.mp3", "relative_path": "i1.mp3", "codec": "mp3",
        "quality_name": "MP3 192", "size_bytes": 1000, "cutoff_met": False,
    })
    test_db.update_media_management_settings({"enable_quality_upgrades": True})
    test_db.create_request(
        MusicRequest(
            id="req-i1", user_id=seeded_users["alice"]["id"], item_type="track", title="Song I1", artist="Artist I1",
            album="Album I1", status=RequestStatus.PROCESSING,
        )
    )
    test_db.set_request_catalog("req-i1", status="matched", track_id="trk-i1", album_id="alb-i1")
    with patch.object(acquisition_coordinator, "search_and_grab", return_value={"success": False}) as mock_grab:
        worker._sweep(test_db)
    assert mock_grab.call_args.kwargs["min_score"] is not None
    stored = test_db.get_request("req-i1")
    assert stored["status"] == "available" and stored["cutoff_met"] == 0
