"""Comprehensive test suite for Arr-Grade Artist Refresh, MediaCover Caching, and Scheduled Tasks.

Validates:
1. MbidEnricherClient.get_release_group_tracks correctly parses multi-disc media, recordings, and track numbers.
2. MediaCoverService fetches, magic-byte validates, and caches images locally with atomic replacement.
3. MediaCoverService rejects SSRF targets and invalid/corrupt image bytes without writing to disk.
4. refresh_single_artist enriches metadata, discography, hydrates canonical tracks, and caches artwork.
5. ArtistRefreshWorker thread lifecycle management (start, is_running, get_status, stop, idempotency).
6. Scheduled tasks registry and worker dispatch for artist_metadata_refresh endpoint.
7. LibraryScanner auto-hydration background trigger for newly discovered artists.
8. Lidarr catalog migration mapping of artist and album artwork.
"""

from datetime import datetime, timezone
import os
from pathlib import Path
import threading
import time
from typing import Any
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
import pytest
import requests

from trackseerr.api.app import create_app
from trackseerr.api.dependencies import get_config, get_db
from trackseerr.artist_refresh import refresh_single_artist
from trackseerr.artist_refresh_worker import (
    ArtistRefreshWorker,
    artist_refresh_worker,
)
from trackseerr.auth import create_session_token, get_or_create_secret_key
from trackseerr.clients.lidarr import LidarrClient
from trackseerr.clients.mbid_enricher import MbidEnricherClient
from trackseerr.config import Config
from trackseerr.library_scanner import LibraryScanner
from trackseerr.lidarr_migration import LidarrMigrationJob
from trackseerr.mediacover import MediaCoverService, mediacover_service
from trackseerr.models import LibraryAlbum, LibraryArtist
from trackseerr.storage import Database

pytestmark = pytest.mark.real_mbid_enricher

@pytest.fixture
def test_db(tmp_path: Path):
    """Provides an isolated disk-backed Database for testing."""
    db_file = tmp_path / "test_refresh.db"
    db = Database(str(db_file))
    yield db
    db.close()


@pytest.fixture
def secret_key(tmp_path: Path) -> bytes:
    """Provides a consistent test secret key."""
    return get_or_create_secret_key(data_dir=str(tmp_path))


@pytest.fixture
def test_config(tmp_path: Path) -> Config:
    """Provides a test Config."""
    return Config(
        plex_url="http://127.0.0.1:32400",
        plex_token="test-token",
        data_dir=str(tmp_path),
        role="all-in-one",
    )


@pytest.fixture
def seeded_users(test_db: Database) -> dict[str, dict[str, Any]]:
    """Seeds admin and standard non-admin users in test database."""
    admin = test_db.upsert_user("admin-1", "admin_user", "admin@example.com", is_admin=True)
    alice = test_db.upsert_user("user-alice", "alice", "alice@example.com", is_admin=False)
    return {"admin": admin, "alice": alice}


def _create_auth_cookies(db: Database, user: dict[str, Any], secret_key: bytes) -> dict[str, str]:
    """Creates authenticated session cookie."""
    token = create_session_token(
        user_id=user["id"],
        username=user["username"],
        is_admin=user["is_admin"],
        secret_key=secret_key,
    )
    db.create_session(session_id=token, user_id=user["id"])
    return {"session_token": token}


@pytest.fixture
def app_and_client(test_db: Database, test_config: Config):
    """Creates a FastAPI test client with injected test database and config."""
    app = create_app(db=test_db, config=test_config)
    app.dependency_overrides[get_db] = lambda: test_db
    app.dependency_overrides[get_config] = lambda: test_config

    client = TestClient(app)
    return app, client


# =========================================================================
# Test 1: get_release_group_tracks parses media and recordings
# =========================================================================

def test_get_release_group_tracks_parses_media_and_recordings():
    """Validates that MbidEnricherClient queries /ws/2/release and correctly extracts

    multi-disc track numbers, positions, titles, duration, and recording MBIDs.
    """
    enricher = MbidEnricherClient(base_url="https://api.brainzmash.cc")

    mock_release_payload = {
        "releases": [
            {
                "id": "rel-the-wall-123",
                "title": "The Wall",
                "media": [
                    {
                        "position": 1,
                        "tracks": [
                            {
                                "position": 1,
                                "title": "In the Flesh?",
                                "length": 196000,
                                "recording": {"id": "rec-flesh-01"},
                            },
                            {
                                "position": 2,
                                "title": "The Thin Ice",
                                "length": 147500,
                                "recording": {"id": "rec-ice-02"},
                            },
                        ],
                    },
                    {
                        "position": 2,
                        "tracks": [
                            {
                                "position": 1,
                                "title": "Hey You",
                                "length": 280000,
                                "recording": {"id": "rec-hey-03"},
                            },
                            {
                                "position": 2,
                                "title": "Is There Anybody Out There?",
                                "length": None,
                                "recording": {"id": "rec-out-04"},
                            },
                        ],
                    },
                ],
            }
        ]
    }

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = mock_release_payload

    with patch.object(enricher, "_do_http_call", return_value=mock_resp) as mock_http:
        tracks = enricher.get_release_group_tracks("rg-the-wall-uuid")

        assert len(tracks) == 4
        # Disc 1, Track 1
        assert tracks[0]["track_number"] == 1
        assert tracks[0]["disc_number"] == 1
        assert tracks[0]["title"] == "In the Flesh?"
        assert tracks[0]["duration_seconds"] == 196.0
        assert tracks[0]["mb_recording_id"] == "rec-flesh-01"

        # Disc 1, Track 2
        assert tracks[1]["track_number"] == 2
        assert tracks[1]["disc_number"] == 1
        assert tracks[1]["title"] == "The Thin Ice"
        assert tracks[1]["duration_seconds"] == 147.5
        assert tracks[1]["mb_recording_id"] == "rec-ice-02"

        # Disc 2, Track 1
        assert tracks[2]["track_number"] == 1
        assert tracks[2]["disc_number"] == 2
        assert tracks[2]["title"] == "Hey You"
        assert tracks[2]["duration_seconds"] == 280.0
        assert tracks[2]["mb_recording_id"] == "rec-hey-03"

        # Disc 2, Track 2 (no duration length)
        assert tracks[3]["track_number"] == 2
        assert tracks[3]["disc_number"] == 2
        assert tracks[3]["title"] == "Is There Anybody Out There?"
        assert tracks[3]["duration_seconds"] is None
        assert tracks[3]["mb_recording_id"] == "rec-out-04"

        # Verify caching: subsequent call uses in-memory cache without repeating HTTP call
        cached_tracks = enricher.get_release_group_tracks("rg-the-wall-uuid")
        assert len(cached_tracks) == 4
        assert mock_http.call_count == 1


# =========================================================================
# Test 2: mediacover_service caches and validates image
# =========================================================================

def test_mediacover_service_caches_and_validates_image(tmp_path: Path):
    """Verifies that MediaCoverService downloads valid JPEG artwork, checks magic bytes,

    atomically writes to cache, and serves subsequent requests from disk without network calls.
    """
    service = MediaCoverService(base_dir=tmp_path)
    valid_jpeg = b"\xff\xd8\xff\xe0" + b"\x00" * 50

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.iter_content.return_value = [valid_jpeg[:20], valid_jpeg[20:]]

    remote_url = "https://coverartarchive.org/release-group/rg-1/front-500.jpg"

    with patch("requests.get", return_value=mock_resp) as mock_get:
        # First call: downloads and caches
        result_path = service.ensure_artwork("artist_poster", "artist-uuid-1", remote_url, block=True)
        assert result_path is not None
        assert result_path.is_file()
        assert result_path.read_bytes() == valid_jpeg
        assert mock_get.call_count == 1

        # Second call: returns cached path directly without network request
        cached_path = service.ensure_artwork("artist_poster", "artist-uuid-1", remote_url)
        assert cached_path == result_path
        assert mock_get.call_count == 1


# =========================================================================
# Test 3: mediacover_service rejects unsafe and invalid bytes
# =========================================================================

def test_mediacover_service_rejects_unsafe_and_invalid_bytes(tmp_path: Path):
    """Verifies SSRF blocking for private/loopback/cloud IPs and rejection of corrupt

    or non-image payloads.
    """
    service = MediaCoverService(base_dir=tmp_path)

    # 1. SSRF URL rejection
    ssrf_urls = [
        "http://127.0.0.1:8080/secret.jpg",
        "http://localhost:3000/avatar.png",
        "http://10.0.0.1/admin.jpg",
        "http://192.168.1.50/cam.jpg",
        "http://172.16.0.1/internal.jpg",
        "http://169.254.169.254/latest/meta-data",
        "ftp://example.com/image.jpg",
        "file:///etc/passwd",
    ]

    for bad_url in ssrf_urls:
        target = service.get_artist_poster_path(f"artist-{hash(bad_url)}")
        success = service.cache_image(target, bad_url)
        assert success is False
        assert not target.exists()

    # 2. Corrupt / non-image payload rejection (status 200 but not JPEG/PNG/WEBP)
    invalid_payloads = [
        b"<html><body>502 Bad Gateway</body></html>",
        b"plain text content not an image header",
        b"\xff\xd8\xff",  # Too short (< 12 bytes)
        b"RIFF\x00\x00\x00\x00NOTW",  # Bad WEBP header
    ]

    for idx, payload in enumerate(invalid_payloads):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.iter_content.return_value = [payload]

        target = tmp_path / f"invalid_{idx}.jpg"
        with patch("requests.get", return_value=mock_resp):
            success = service.cache_image(target, f"https://example.com/img_{idx}.jpg")
            assert success is False
            assert not target.exists()


# =========================================================================
# Test 4: refresh_single_artist hydrates tracks and caches artwork
# =========================================================================

def test_refresh_single_artist_hydrates_tracks_and_caches_artwork(test_db: Database, tmp_path: Path):
    """Tests refresh_single_artist enriching metadata, creating albums and tracks,

    invoking artwork caching, and populating monitored missing tracks.
    """
    # 1. Create artist in test_db with known MBID
    artist_id = "artist-pf-1"
    test_db.upsert_library_artist(
        LibraryArtist(
            id=artist_id,
            name="Pink Floyd",
            mbid="mbid-pink-floyd",
            monitored=True,
            monitor_option="all",
        )
    )

    # 2. Setup mock enricher
    mock_enricher = MagicMock(spec=MbidEnricherClient)
    mock_enricher.get_artist_details.return_value = {
        "id": "mbid-pink-floyd",
        "country": "GB",
        "official_genres": ["Progressive Rock", "Psychedelic Rock"],
        "bio": "Legendary English progressive rock band",
    }
    mock_enricher.get_artist_discography.return_value = [
        {
            "id": "rg-dark-side-123",
            "title": "The Dark Side of the Moon",
            "album_type": "album",
            "year": 1973,
            "cover_url": "https://coverartarchive.org/release-group/rg-dark-side-123/front-500.jpg",
        }
    ]
    mock_enricher.get_artist_discography_result.return_value = (
        mock_enricher.get_artist_discography.return_value,
        True,
    )
    mock_enricher.source_available.return_value = True
    mock_enricher.stats.return_value = {"network_requests": 0, "cache_hits": 0}
    mock_enricher.get_release_group_tracks.return_value = [
        {
            "track_number": 1,
            "disc_number": 1,
            "title": "Speak to Me",
            "duration_seconds": 65.0,
            "mb_recording_id": "rec-speak-01",
        },
        {
            "track_number": 2,
            "disc_number": 1,
            "title": "Breathe",
            "duration_seconds": 169.0,
            "mb_recording_id": "rec-breathe-02",
        },
        {
            "track_number": 3,
            "disc_number": 1,
            "title": "Time",
            "duration_seconds": 425.0,
            "mb_recording_id": "rec-time-03",
        },
    ]

    mock_discovery = MagicMock()
    mock_discovery.search_artist.return_value = None
    mock_discovery.stats.return_value = {"network_requests": 0, "cache_hits": 0}

    # 3. Patch mediacover_service to track image caching calls
    with patch.object(mediacover_service, "ensure_artwork", return_value=Path("/tmp/cover.jpg")) as mock_cover:
        result = refresh_single_artist(
            artist_id=artist_id,
            db=test_db,
            enricher=mock_enricher,
            discovery_client=mock_discovery,
        )

        assert result["success"] is True

        # Verify artist enrichment in DB
        artist = test_db.get_library_artist(artist_id)
        assert artist is not None
        assert artist["country"] == "GB"
        assert "progressive rock" in artist["genres"]
        assert artist["bio"] == "Legendary English progressive rock band"

        # Verify album creation in DB
        albums = test_db.list_library_albums(artist_id=artist_id)
        assert len(albums) == 1
        album = albums[0]
        assert album["title"] == "The Dark Side of the Moon"
        assert album["year"] == 1973
        assert album["mb_release_group_id"] == "rg-dark-side-123"
        assert album["monitored"] == 1

        # Verify canonical track hydration in DB
        tracks = test_db.list_library_tracks(album_id=album["id"])
        assert len(tracks) == 3
        track_titles = {t["title"] for t in tracks}
        assert track_titles == {"Speak to Me", "Breathe", "Time"}

        for t in tracks:
            assert t["monitored"] == 1
            assert t["mb_recording_id"] is not None

        # Verify unacquired missing tracks query returns all 3 hydrated tracks
        missing_tracks = test_db.get_monitored_missing_catalog_tracks()
        assert len(missing_tracks) >= 3
        missing_titles = {t["track_title"] for t in missing_tracks}
        assert {"Speak to Me", "Breathe", "Time"}.issubset(missing_titles)

        # Album covers are no longer downloaded inline during refresh (owned/monitored covers come from schedule_precache)
        album_cover_calls = [c for c in mock_cover.call_args_list if c.args and c.args[0] == "album_cover"]
        assert album_cover_calls == []


def test_refresh_does_not_download_album_covers(test_db: Database):
    """refresh_single_artist never calls mediacover_service.ensure_artwork('album_cover', ...); it delegates to schedule_precache."""
    artist_id = "artist-no-cover-dl"
    test_db.upsert_library_artist(
        LibraryArtist(
            id=artist_id,
            name="Cover Skip Band",
            mbid="mbid-cover-skip",
            monitored=True,
            monitor_option="all",
        )
    )

    mock_enricher = MagicMock(spec=MbidEnricherClient)
    mock_enricher.get_artist_details.return_value = {"id": "mbid-cover-skip"}
    mock_enricher.get_artist_discography_result.return_value = (
        [
            {
                "id": "rg-skip-1",
                "title": "Album One",
                "album_type": "album",
                "year": 2020,
                "cover_url": "https://coverartarchive.org/release-group/rg-skip-1/front-500.jpg",
            },
            {
                "id": "rg-skip-2",
                "title": "Album Two",
                "album_type": "album",
                "year": 2021,
                "cover_url": "https://coverartarchive.org/release-group/rg-skip-2/front-500.jpg",
            },
        ],
        True,
    )
    mock_enricher.source_available.return_value = True
    mock_enricher.stats.return_value = {"network_requests": 0, "cache_hits": 0}
    mock_enricher.get_release_group_tracks.return_value = []

    mock_discovery = MagicMock()
    mock_discovery.search_artist.return_value = None
    mock_discovery.get_artist_details.return_value = {
        "albums": [
            {"id": "dz-1", "title": "Deezer Album", "cover_url": "https://cdn.example/dz-1.jpg"}
        ]
    }
    mock_discovery.stats.return_value = {"network_requests": 0, "cache_hits": 0}

    with (
        patch.object(mediacover_service, "ensure_artwork", return_value=Path("/tmp/art.jpg")) as mock_cover,
        patch("trackseerr.artist_refresh.art_pipeline.schedule_precache") as mock_precache,
    ):
        result = refresh_single_artist(
            artist_id=artist_id,
            db=test_db,
            enricher=mock_enricher,
            discovery_client=mock_discovery,
        )

    assert result["success"] is True
    album_cover_calls = [c for c in mock_cover.call_args_list if c.args and c.args[0] == "album_cover"]
    assert album_cover_calls == []
    mock_precache.assert_called_once_with(test_db, artist_id)


def test_refresh_matches_existing_track_by_recording_id(test_db: Database):
    """A Lidarr-imported track (same recording id, differently spelled title) is reused, not duplicated."""
    artist_id = "artist-rec-1"
    test_db.upsert_library_artist(
        LibraryArtist(id=artist_id, name="Band", mbid="mbid-band", monitored=True, monitor_option="all")
    )
    test_db.upsert_library_album(
        {"id": "alb-rec", "artist_id": artist_id, "title": "Album", "mb_release_group_id": "rg-rec", "monitored": True}
    )
    test_db.upsert_library_track(
        {
            "id": "trk-rec",
            "album_id": "alb-rec",
            "artist_id": artist_id,
            "title": "Song (2011 Remaster)",
            "track_number": 1,
            "monitored": True,
            "mb_recording_id": "rec-1",
        }
    )
    test_db.upsert_library_file(
        {
            "id": "f-rec",
            "track_id": "trk-rec",
            "file_path": "/m/song.flac",
            "relative_path": "song.flac",
            "codec": "FLAC",
            "quality_name": "FLAC",
            "size_bytes": 1,
        }
    )
    enricher = MagicMock(spec=MbidEnricherClient)
    enricher.get_artist_details.return_value = {"id": "mbid-band"}
    disco = [{"id": "rg-rec", "title": "Album", "album_type": "album", "year": 2011}]
    enricher.get_artist_discography.return_value = disco
    enricher.get_artist_discography_result.return_value = (disco, True)
    enricher.source_available.return_value = True
    enricher.stats.return_value = {"network_requests": 0, "cache_hits": 0}
    enricher.get_release_group_tracks.return_value = [
        {"track_number": 1, "disc_number": 1, "title": "Song", "duration_seconds": 60.0, "mb_recording_id": "rec-1"}
    ]
    discovery = MagicMock()
    discovery.search_artist.return_value = None
    discovery.stats.return_value = {"network_requests": 0, "cache_hits": 0}
    with patch.object(mediacover_service, "ensure_artwork", return_value=Path("/tmp/cover.jpg")):
        result = refresh_single_artist(artist_id=artist_id, db=test_db, enricher=enricher, discovery_client=discovery)
    assert result["success"] is True
    tracks = test_db.list_library_tracks(album_id="alb-rec")
    assert len(tracks) == 1
    assert tracks[0]["id"] == "trk-rec"
    with test_db._lock:
        n = test_db.conn.execute("SELECT COUNT(*) FROM library_files WHERE track_id = 'trk-rec'").fetchone()[0]
    assert n == 1


def test_refresh_does_not_relink_album_to_other_release_group_with_same_clean_title(test_db: Database):
    """A single sharing the album's title (different RG) must never overwrite the existing album."""
    artist_id = "artist-wild-1"
    test_db.upsert_library_artist(
        LibraryArtist(id=artist_id, name="Flo Rida", mbid="mbid-flo", monitored=True, monitor_option="all")
    )
    test_db.upsert_library_album(
        {"id": "alb-wild", "artist_id": artist_id, "title": "Wild Ones", "year": 2012,
         "mb_release_group_id": "rg-album", "monitored": True}
    )
    enricher = MagicMock(spec=MbidEnricherClient)
    enricher.get_artist_details.return_value = {"id": "mbid-flo"}
    disco = [{"id": "rg-single", "title": "Wild Ones", "album_type": "single", "year": 2011}]
    enricher.get_artist_discography.return_value = disco
    enricher.get_artist_discography_result.return_value = (disco, True)
    enricher.source_available.return_value = True
    enricher.stats.return_value = {"network_requests": 0, "cache_hits": 0}
    enricher.get_release_group_tracks.return_value = []
    enricher.resolve_release_group.return_value = None
    with patch.object(mediacover_service, "ensure_artwork", return_value=Path("/tmp/cover.jpg")):
        result = refresh_single_artist(
            artist_id=artist_id, db=test_db, enricher=enricher, discovery_client=MagicMock()
        )
    assert result["success"] is True
    original = test_db.get_library_album("alb-wild")
    assert original["mb_release_group_id"] == "rg-album"
    assert original["year"] == 2012
    assert original["album_type"] == "album"
    single = test_db.get_library_album_by_release_group_id("rg-single")
    assert single is not None
    assert single["id"] != "alb-wild"
    assert single["year"] == 2011


def _deezer_upsert(db: Database, album: dict[str, Any]) -> None:
    from trackseerr.artist_refresh import _RefreshState, _upsert_deezer_album

    artist = db.get_library_artist("artist-yr")
    st = _RefreshState(
        artist_id="artist-yr", db=db, enricher=MagicMock(), discovery_client=MagicMock(), force=False,
        artist=artist, artist_name="Band", metadata_profile=None, foreign_artist_id=None, mbid=None,
    )
    assert _upsert_deezer_album(st, "albums", album, set()) is not None


def _year_artist_with_album(db: Database, year: Any, release_date: Any) -> None:
    db.upsert_library_artist(
        LibraryArtist(id="artist-yr", name="Band", mbid="mbid-yr", monitored=True, monitor_option="all")
    )
    db.upsert_library_album(
        {"id": "alb-yr", "artist_id": "artist-yr", "title": "Album", "foreign_album_id": "dz-1",
         "year": year, "release_date": release_date, "monitored": True}
    )


def test_deezer_refresh_keeps_original_year_over_reissue(test_db: Database):
    _year_artist_with_album(test_db, 1971, "1971-11-08")
    _deezer_upsert(test_db, {"id": "dz-1", "title": "Album", "release_date": "2011-05-02"})
    alb = test_db.get_library_album("alb-yr")
    assert alb["year"] == 1971
    assert alb["release_date"] == "1971-11-08"


def test_deezer_refresh_fills_missing_year(test_db: Database):
    _year_artist_with_album(test_db, None, None)
    _deezer_upsert(test_db, {"id": "dz-1", "title": "Album", "release_date": "1975-02-03"})
    alb = test_db.get_library_album("alb-yr")
    assert alb["year"] == 1975
    assert alb["release_date"] == "1975-02-03"


def test_deezer_refresh_replaces_implausible_year(test_db: Database):
    _year_artist_with_album(test_db, 1884, "1884-01-01")
    _deezer_upsert(test_db, {"id": "dz-1", "title": "Album", "release_date": "1975-02-03"})
    alb = test_db.get_library_album("alb-yr")
    assert alb["year"] == 1975
    assert alb["release_date"] == "1975-02-03"


def test_mb_release_group_earlier_date_replaces_later_year(test_db: Database):
    from trackseerr.artist_refresh import _update_album_from_release_group

    _year_artist_with_album(test_db, 2005, "2005-06-01")
    existing = test_db.get_library_album("alb-yr")
    rg = {"id": "rg-yr", "title": "Album", "first_release_date": "1999-03-01", "year": 1999}
    _update_album_from_release_group(test_db, existing, rg, "rg-yr")
    alb = test_db.get_library_album("alb-yr")
    assert alb["year"] == 1999
    assert alb["release_date"] == "1999-03-01"

    later = {"id": "rg-yr", "title": "Album", "first_release_date": "2011-01-01", "year": 2011}
    _update_album_from_release_group(test_db, alb, later, "rg-yr")
    assert test_db.get_library_album("alb-yr")["year"] == 1999


# =========================================================================
# Test 5: artist_refresh_worker lifecycle and status
# =========================================================================

def test_artist_refresh_worker_lifecycle_and_status(test_db: Database):
    """Tests ArtistRefreshWorker background thread start, double-start guard,

    is_running check, status inspection, and graceful stop.
    """
    worker = ArtistRefreshWorker()

    # Initial state
    assert worker.is_running() is False
    init_status = worker.get_status()
    assert init_status["running"] is False
    assert init_status["artists_checked"] == 0

    # Start worker thread with small pace delay
    started = worker.start(
        db=test_db,
        interval_seconds=3600,
        pace_delay=0.05,
    )
    assert started is True
    assert worker.is_running() is True

    # Guard: starting already-running worker returns False
    double_start = worker.start(db=test_db)
    assert double_start is False

    # Check status snapshot while running
    status = worker.get_status()
    assert status["running"] is True
    assert status["interval_seconds"] == 3600
    assert status["pace_delay"] == 0.05

    # Stop worker gracefully
    worker.stop()
    assert worker.is_running() is False
    stopped_status = worker.get_status()
    assert stopped_status["running"] is False


def test_artist_refresh_in_cycle_only_during_refresh(test_db: Database, monkeypatch):
    import threading
    import time

    worker = ArtistRefreshWorker()
    entered = threading.Event()
    release = threading.Event()

    def fake_refresh_once(**kwargs):
        entered.set()
        release.wait(timeout=5.0)
        return {"artists_checked": 0, "network_requests": 0, "cache_hits": 0}

    monkeypatch.setattr(worker, "refresh_once", fake_refresh_once)
    worker.start(db=test_db, interval_seconds=3600, initial_delay=0)
    try:
        assert entered.wait(timeout=2.0)
        assert worker.in_cycle() is True
        assert worker.get_status()["in_cycle"] is True

        release.set()
        deadline = time.monotonic() + 2.0
        while worker.in_cycle() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert worker.in_cycle() is False
        assert worker.get_status()["in_cycle"] is False
        assert worker.is_running() is True
    finally:
        release.set()
        worker.stop()


def test_artist_refresh_in_cycle_cleared_on_error(test_db: Database, monkeypatch):
    import threading
    import time

    worker = ArtistRefreshWorker()
    entered = threading.Event()

    def failing_refresh_once(**kwargs):
        entered.set()
        raise RuntimeError("boom")

    monkeypatch.setattr(worker, "refresh_once", failing_refresh_once)
    worker.start(db=test_db, interval_seconds=3600, initial_delay=0)
    try:
        assert entered.wait(timeout=2.0)
        deadline = time.monotonic() + 2.0
        while worker.in_cycle() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert worker.in_cycle() is False
        assert worker.is_running() is True
    finally:
        worker.stop()


def test_refresh_once_warms_profile_cache(test_db: Database):
    art_id = "art-warm-1"
    test_db.upsert_library_artist(
        LibraryArtist(
            id=art_id,
            name="Radiohead",
            mbid="mbid-radiohead",
            monitored=True,
        )
    )

    enricher = MagicMock()
    enricher.source_available.return_value = True
    enricher.stats.return_value = {}

    discovery = MagicMock()

    worker = ArtistRefreshWorker()
    worker.pace_delay = 0.0

    with (
        patch("trackseerr.artist_refresh.refresh_single_artist", return_value={"success": True}),
        patch("trackseerr.artist_profile.warm_profile_cache") as mock_warm,
    ):
        res = worker.refresh_once(
            test_db,
            discovery_client=discovery,
            enricher=enricher,
            artist_ids=[art_id],
        )

    mock_warm.assert_called_once_with(test_db, discovery, art_id)
    assert res.get("artists_checked") == 1


def test_refresh_once_survives_warm_failure(test_db: Database):
    art_id = "art-warm-2"
    test_db.upsert_library_artist(
        LibraryArtist(
            id=art_id,
            name="Radiohead",
            mbid="mbid-radiohead",
            monitored=True,
        )
    )

    enricher = MagicMock()
    enricher.source_available.return_value = True
    enricher.stats.return_value = {}

    worker = ArtistRefreshWorker()
    worker.pace_delay = 0.0

    with (
        patch("trackseerr.artist_refresh.refresh_single_artist", return_value={"success": True}),
        patch("trackseerr.artist_profile.warm_profile_cache", side_effect=requests.ConnectionError("fail")),
    ):
        res = worker.refresh_once(
            test_db,
            discovery_client=MagicMock(),
            enricher=enricher,
            artist_ids=[art_id],
        )

    assert res.get("artists_checked") == 1


# =========================================================================
# Test 6: system scheduled task artist_metadata_refresh
# =========================================================================

def test_system_scheduled_task_artist_metadata_refresh(
    app_and_client,
    seeded_users: dict[str, dict[str, Any]],
    secret_key: bytes,
    test_db: Database,
):
    """Verifies that artist_metadata_refresh is listed in GET /api/system/tasks,

    can be triggered via POST /api/system/tasks/artist_metadata_refresh/run,
    and returns 400 for cancel attempts.
    """
    _, client = app_and_client
    admin_cookies = _create_auth_cookies(test_db, seeded_users["admin"], secret_key)
    alice_cookies = _create_auth_cookies(test_db, seeded_users["alice"], secret_key)

    # 1. Non-admin GET /api/system/tasks returns 403
    resp_forbidden = client.get("/api/system/tasks", cookies=alice_cookies)
    assert resp_forbidden.status_code == 403

    # 2. Admin GET /api/system/tasks contains artist_metadata_refresh
    resp_tasks = client.get("/api/system/tasks", cookies=admin_cookies)
    assert resp_tasks.status_code == 200
    tasks = resp_tasks.json()
    task_map = {t["id"]: t for t in tasks}

    assert "artist_metadata_refresh" in task_map
    ar_task = task_map["artist_metadata_refresh"]
    assert ar_task["name"] == "Artist Metadata & Discography Refresh"
    assert ar_task["interval"] == "Every 24h"
    assert ar_task["can_trigger"] is True
    assert ar_task["can_cancel"] is False

    # 3. Trigger task manually via POST /run
    with patch.object(artist_refresh_worker, "refresh_once") as mock_refresh:
        resp_run = client.post(
            "/api/system/tasks/artist_metadata_refresh/run",
            cookies=admin_cookies,
        )
        assert resp_run.status_code == 200
        run_data = resp_run.json()
        assert run_data["success"] is True
        assert "dispatched" in run_data["message"]

        # Give background thread a moment to invoke worker
        time.sleep(0.1)
        mock_refresh.assert_called_once()

    # 4. Attempt cancellation returns 400 (can_cancel=False)
    resp_cancel = client.post(
        "/api/system/tasks/artist_metadata_refresh/cancel",
        cookies=admin_cookies,
    )
    assert resp_cancel.status_code == 400
    assert "does not support cancellation" in resp_cancel.json()["detail"]


# =========================================================================
# Test 7: LibraryScanner triggers auto-hydration for newly created artists
# =========================================================================

@pytest.mark.real_scanner_hydration
def test_library_scanner_triggers_auto_hydration_for_new_artists(test_db: Database, tmp_path: Path):
    """Validates that LibraryScanner.scan() launches a background auto-hydration thread

    when new artists are discovered and created.
    """
    scanner = LibraryScanner()

    # Create dummy music folder with an audio file
    root = tmp_path / "music"
    artist_dir = root / "Queen" / "A Night at the Opera"
    artist_dir.mkdir(parents=True, exist_ok=True)
    audio_file = artist_dir / "01 - Bohemian Rhapsody.flac"
    audio_file.write_bytes(b"\x00" * 100)

    # Mock inspect_audio_file to return Queen metadata
    mock_meta = {
        "title": "Bohemian Rhapsody",
        "artist": "Queen",
        "album": "A Night at the Opera",
        "track_number": 1,
        "disc_number": 1,
        "codec": "FLAC",
        "duration": 354.0,
        "quality_full": "FLAC",
        "file_path": str(audio_file),
        "musicbrainz_artistid": "mbid-queen-123",
        "musicbrainz_albumid": None,
        "musicbrainz_releasegroupid": None,
        "musicbrainz_trackid": None,
        "isrc": None,
    }

    with patch("trackseerr.library_scanner.inspect_audio_file", return_value=mock_meta), \
         patch("trackseerr.artist_refresh_worker.artist_refresh_worker.refresh_once") as mock_refresh:

        res = scanner.scan(db=test_db, root_folder=str(root))
        assert res["status"] == "completed"
        assert res["artists_created"] == 1

        # Check that artist was created
        queen = test_db.get_library_artist_by_name("Queen")
        assert queen is not None

        # Give background thread time to start
        time.sleep(0.15)
        mock_refresh.assert_called_once()
        call_kwargs = mock_refresh.call_args.kwargs
        assert call_kwargs.get("artist_ids") == [queen["id"]]


def test_artist_refresh_worker_refresh_once_not_stubbed_by_default():
    """Regression test"""
    from trackseerr.artist_refresh_worker import artist_refresh_worker
    assert artist_refresh_worker.refresh_once.__name__ == "refresh_once"


def test_library_scanner_auto_hydration_neutralized_without_marker(test_db: Database, tmp_path: Path):
    scanner = LibraryScanner()
    root = tmp_path / "music"
    artist_dir = root / "Queen" / "A Night at the Opera"
    artist_dir.mkdir(parents=True, exist_ok=True)
    audio_file = artist_dir / "01 - Bohemian Rhapsody.flac"
    audio_file.write_bytes(b"\x00" * 100)
    mock_meta = {"title": "Bohemian Rhapsody", "artist": "Queen", "album": "A Night at the Opera", "track_number": 1, "disc_number": 1, "codec": "FLAC", "duration": 354.0, "quality_full": "FLAC", "file_path": str(audio_file), "musicbrainz_artistid": "mbid-queen-123", "musicbrainz_albumid": None, "musicbrainz_releasegroupid": None, "musicbrainz_trackid": None, "isrc": None}
    with patch("trackseerr.library_scanner.inspect_audio_file", return_value=mock_meta), \
         patch("trackseerr.artist_refresh_worker.artist_refresh_worker.refresh_once") as mock_refresh:
        res = scanner.scan(db=test_db, root_folder=str(root))
        assert res["status"] == "completed"
        assert res["artists_created"] == 1
        time.sleep(0.15)
        mock_refresh.assert_not_called()

    # Regression check: threading.Thread is no longer replaced globally.
    # Subclasses and Thread.start work as expected without RuntimeError: thread.__init__() not called.
    timer = threading.Timer(0.01, lambda: None)
    timer.start()
    timer.join()
    assert issubclass(threading.Timer, threading.Thread)
    assert callable(threading.Thread.start)


# =========================================================================
# Test 8: Lidarr migration maps artist and album artwork
# =========================================================================

def test_lidarr_migration_maps_artist_and_album_artwork(test_db: Database):
    """Validates that LidarrMigrationJob extracts and stores poster/banner for artists

    and cover artwork for albums from Lidarr API images payload.
    """
    job = LidarrMigrationJob()

    mock_lidarr = MagicMock(spec=LidarrClient)
    mock_lidarr.get_all_artists.return_value = [
        {
            "id": 101,
            "artistName": "Radiohead",
            "foreignArtistId": "a74b1b7f-71a5-4011-9441-d0b5e4122711",
            "path": "/music/Radiohead",
            "monitored": True,
            "images": [
                {"coverType": "poster", "url": "https://lidarr.local/MediaCover/Artists/101/poster.jpg"},
                {"coverType": "banner", "url": "https://lidarr.local/MediaCover/Artists/101/banner.jpg"},
                {"coverType": "fanart", "url": "https://lidarr.local/MediaCover/Artists/101/fanart.jpg"},
            ],
        }
    ]
    okc_albums = [
        {
            "id": 201,
            "artistId": 101,
            "title": "OK Computer",
            "foreignAlbumId": "album-mbid-okc",
            "year": 1997,
            "monitored": True,
            "images": [
                {"coverType": "cover", "url": "https://lidarr.local/MediaCover/Albums/201/cover.jpg"}
            ],
        }
    ]
    mock_lidarr.fetch_artist_albums.side_effect = lambda artist_id, **kw: [
        a for a in okc_albums if a["artistId"] == artist_id
    ]
    mock_lidarr.fetch_album_tracks.side_effect = lambda album_id, **kw: []
    mock_lidarr.fetch_artist_track_files.side_effect = lambda artist_id, **kw: []

    res = job.run_migration(db=test_db, lidarr_client=mock_lidarr, auto_switch_mode=False)
    assert res["status"] == "completed"
    assert res["artists_migrated"] == 1
    assert res["albums_migrated"] == 1

    # Verify artist has mapped poster and banner URLs
    artist = test_db.get_library_artist_by_name("Radiohead")
    assert artist is not None
    assert artist["image_url"] == "https://lidarr.local/MediaCover/Artists/101/poster.jpg"
    assert artist["banner_url"] == "https://lidarr.local/MediaCover/Artists/101/banner.jpg"

    # Verify album has mapped cover URL
    album = test_db.get_library_album_by_title(artist["id"], "OK Computer")
    assert album is not None
    assert album["cover_url"] == "https://lidarr.local/MediaCover/Albums/201/cover.jpg"


def test_refresh_repairs_lidarr_local_artist_image(test_db: Database):
    """An artist whose stored image_url is a Lidarr-local /MediaCover/ path gets the refreshed remote image."""
    from trackseerr.artist_refresh import _apply_deezer_artist_art, _RefreshState

    test_db.upsert_library_artist(
        LibraryArtist(id="art-mc", name="Radiohead", monitored=True, monitor_option="all",
                      image_url="/MediaCover/1966/poster.jpg?lastWrite=1")
    )
    st = _RefreshState(
        artist_id="art-mc", db=test_db, enricher=MagicMock(), discovery_client=MagicMock(), force=False,
        artist=test_db.get_library_artist("art-mc"), artist_name="Radiohead", metadata_profile=None,
        foreign_artist_id=None, mbid=None,
    )
    _apply_deezer_artist_art(st, {"image_url": "https://cdn.deezer.test/radiohead.jpg"})
    assert test_db.get_library_artist("art-mc")["image_url"] == "https://cdn.deezer.test/radiohead.jpg"


def _twin_refresh(test_db: Database, mb_tracks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Seeds an owned 'Butterflies' (1-11, 194 s, no mbid) and refreshes with ``mb_tracks``; returns album tracks."""
    test_db.upsert_library_artist(
        LibraryArtist(id="art-tw", name="Mac", mbid="mbid-mac", monitored=True, monitor_option="all")
    )
    test_db.upsert_library_album(
        {"id": "alb-tw", "artist_id": "art-tw", "title": "Divine", "mb_release_group_id": "rg-tw", "monitored": True}
    )
    test_db.upsert_library_track(
        {
            "id": "trk-owned", "album_id": "alb-tw", "artist_id": "art-tw", "title": "Butterflies",
            "clean_title": "butterflies", "track_number": 11, "disc_number": 1,
            "duration_seconds": 194.0, "monitored": True,
        }
    )
    test_db.upsert_library_file(
        {
            "id": "f-owned", "track_id": "trk-owned", "file_path": "/m/b.flac", "relative_path": "b.flac",
            "codec": "FLAC", "quality_name": "FLAC", "size_bytes": 1,
        }
    )
    enricher = MagicMock(spec=MbidEnricherClient)
    enricher.get_artist_details.return_value = {"id": "mbid-mac"}
    disco = [{"id": "rg-tw", "title": "Divine", "album_type": "album", "year": 2016}]
    enricher.get_artist_discography.return_value = disco
    enricher.get_artist_discography_result.return_value = (disco, True)
    enricher.source_available.return_value = True
    enricher.stats.return_value = {"network_requests": 0, "cache_hits": 0}
    enricher.get_release_group_tracks.return_value = mb_tracks
    discovery = MagicMock()
    discovery.search_artist.return_value = None
    discovery.stats.return_value = {"network_requests": 0, "cache_hits": 0}
    with patch.object(mediacover_service, "ensure_artwork", return_value=Path("/tmp/cover.jpg")):
        assert refresh_single_artist(artist_id="art-tw", db=test_db, enricher=enricher, discovery_client=discovery)["success"] is True
    return test_db.list_library_tracks(album_id="alb-tw", limit=100)


def test_hydration_reuses_owned_track_with_other_number(test_db: Database):
    tracks = _twin_refresh(
        test_db,
        [{"track_number": 3, "disc_number": 1, "title": "Butterflies", "duration_seconds": 194.0,
          "mb_recording_id": "rec-X"}],
    )
    rows = [t for t in tracks if t["title"] == "Butterflies"]
    assert len(rows) == 1
    assert rows[0]["id"] == "trk-owned"
    assert rows[0]["track_number"] == 11
    assert rows[0]["mb_recording_id"] == "rec-X"


def test_hydration_new_title_still_added(test_db: Database):
    tracks = _twin_refresh(
        test_db,
        [{"track_number": 4, "disc_number": 1, "title": "Brand New", "duration_seconds": 100.0,
          "mb_recording_id": "rec-new"}],
    )
    assert {t["title"] for t in tracks} >= {"Butterflies", "Brand New"}
    assert len([t for t in tracks if t["title"] == "Brand New"]) == 1


def test_refresh_skips_discography_for_various_artists(test_db: Database):
    from trackseerr.clients.mbid_enricher import VARIOUS_ARTISTS_MBID

    artist_id = "art-va"
    test_db.upsert_library_artist(
        LibraryArtist(
            id=artist_id,
            name="Various Artists",
            mbid=VARIOUS_ARTISTS_MBID,
            monitored=True,
            monitor_option="future",
        )
    )
    enricher = MagicMock(spec=MbidEnricherClient)
    enricher.source_available.return_value = True
    enricher.get_artist_details.return_value = {"id": VARIOUS_ARTISTS_MBID, "name": "Various Artists"}
    enricher.stats.return_value = {"network_requests": 0, "cache_hits": 0}

    discovery = MagicMock()
    discovery.stats.return_value = {"network_requests": 0, "cache_hits": 0}

    with patch.object(mediacover_service, "ensure_artwork", return_value=Path("/tmp/cover.jpg")):
        result = refresh_single_artist(
            artist_id=artist_id,
            db=test_db,
            enricher=enricher,
            discovery_client=discovery,
        )

    assert result["success"] is True
    enricher.get_artist_discography_result.assert_not_called()
    enricher.get_artist_discography.assert_not_called()
    discovery.get_artist_details.assert_not_called()
    assert test_db.list_library_albums(artist_id=artist_id) == []


def test_refresh_normal_artist_still_syncs(test_db: Database):
    artist_id = "art-normal-sync"
    test_db.upsert_library_artist(
        LibraryArtist(
            id=artist_id,
            name="Normal Artist",
            mbid="mbid-normal-sync",
            monitored=True,
            monitor_option="all",
        )
    )
    enricher = MagicMock(spec=MbidEnricherClient)
    enricher.source_available.return_value = True
    enricher.get_artist_details.return_value = {"id": "mbid-normal-sync", "name": "Normal Artist"}
    disco = [{"id": "rg-norm-1", "title": "Normal Album", "album_type": "album", "year": 2020}]
    enricher.get_artist_discography.return_value = disco
    enricher.get_artist_discography_result.return_value = (disco, True)
    enricher.get_release_group_tracks.return_value = []
    enricher.stats.return_value = {"network_requests": 0, "cache_hits": 0}

    discovery = MagicMock()
    discovery.stats.return_value = {"network_requests": 0, "cache_hits": 0}

    with patch.object(mediacover_service, "ensure_artwork", return_value=Path("/tmp/cover.jpg")):
        result = refresh_single_artist(
            artist_id=artist_id,
            db=test_db,
            enricher=enricher,
            discovery_client=discovery,
        )

    assert result["success"] is True
    enricher.get_artist_discography_result.assert_called_once()
    albums = test_db.list_library_albums(artist_id=artist_id)
    assert len(albums) == 1
    assert albums[0]["title"] == "Normal Album"


@pytest.mark.real_artist_art_fill
def test_refresh_fills_artist_picture_for_musicbrainz_artist(test_db: Database):
    artist_id = "art-mb-pic"
    test_db.upsert_library_artist(
        LibraryArtist(
            id=artist_id,
            name="The Cure",
            mbid="mbid-the-cure",
            monitored=True,
            monitor_option="all",
        )
    )
    enricher = MagicMock(spec=MbidEnricherClient)
    enricher.source_available.return_value = True
    enricher.get_artist_details.return_value = {"id": "mbid-the-cure", "name": "The Cure"}
    disco = [{"id": "rg-cure-1", "title": "Disintegration", "album_type": "album", "year": 1989}]
    enricher.get_artist_discography.return_value = disco
    enricher.get_artist_discography_result.return_value = (disco, True)
    enricher.get_release_group_tracks.return_value = []
    enricher.stats.return_value = {"network_requests": 0, "cache_hits": 0}

    discovery = MagicMock()
    discovery.stats.return_value = {"network_requests": 0, "cache_hits": 0}
    discovery.search_artist.return_value = {
        "id": "999",
        "name": "Cure, The",
        "image_url": "https://e-cdns-images.dzcdn.net/images/artist/cure/500x500.jpg",
        "banner_url": "https://e-cdns-images.dzcdn.net/images/artist/cure/1000x1000.jpg",
    }

    with patch.object(mediacover_service, "ensure_artwork", return_value=Path("/tmp/cover.jpg")):
        result = refresh_single_artist(
            artist_id=artist_id,
            db=test_db,
            enricher=enricher,
            discovery_client=discovery,
        )

    assert result["success"] is True
    updated = test_db.get_library_artist(artist_id)
    assert updated["image_url"] == "https://e-cdns-images.dzcdn.net/images/artist/cure/500x500.jpg"
    assert updated["banner_url"] == "https://e-cdns-images.dzcdn.net/images/artist/cure/1000x1000.jpg"
    assert updated["foreign_artist_id"] is None


@pytest.mark.real_artist_art_fill
def test_refresh_skips_picture_for_name_mismatch(test_db: Database):
    artist_id = "art-mb-mismatch"
    test_db.upsert_library_artist(
        LibraryArtist(
            id=artist_id,
            name="The Cure",
            mbid="mbid-the-cure-2",
            monitored=True,
            monitor_option="all",
        )
    )
    enricher = MagicMock(spec=MbidEnricherClient)
    enricher.source_available.return_value = True
    enricher.get_artist_details.return_value = {"id": "mbid-the-cure-2", "name": "The Cure"}
    disco = [{"id": "rg-cure-2", "title": "Pornography", "album_type": "album", "year": 1982}]
    enricher.get_artist_discography.return_value = disco
    enricher.get_artist_discography_result.return_value = (disco, True)
    enricher.get_release_group_tracks.return_value = []
    enricher.stats.return_value = {"network_requests": 0, "cache_hits": 0}

    discovery = MagicMock()
    discovery.stats.return_value = {"network_requests": 0, "cache_hits": 0}
    discovery.search_artist.return_value = {
        "id": "888",
        "name": "Cure Tribute Band",
        "image_url": "https://e-cdns-images.dzcdn.net/images/artist/wrong/500x500.jpg",
    }

    with patch.object(mediacover_service, "ensure_artwork", return_value=Path("/tmp/cover.jpg")):
        result = refresh_single_artist(
            artist_id=artist_id,
            db=test_db,
            enricher=enricher,
            discovery_client=discovery,
        )

    assert result["success"] is True
    updated = test_db.get_library_artist(artist_id)
    assert not updated.get("image_url")
    assert updated["foreign_artist_id"] is None


def test_mediacover_sends_trackseerr_user_agent(tmp_path: Path):
    """MediaCoverService sends the honest Trackseerr/<version> User-Agent header."""
    service = MediaCoverService(base_dir=tmp_path)
    valid_jpeg = b"\xff\xd8\xff\xe0" + b"\x00" * 50

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.iter_content.return_value = [valid_jpeg]

    remote_url = "https://coverartarchive.org/release-group/rg-ua/front-500.jpg"
    with patch("requests.get", return_value=mock_resp) as mock_get:
        result_path = service.ensure_artwork("artist_poster", "artist-ua-1", remote_url, block=True)

    assert result_path is not None
    assert mock_get.call_count == 1
    sent_ua = mock_get.call_args.kwargs["headers"]["User-Agent"]
    assert sent_ua.startswith("Trackseerr/")
    assert "TrackSeerr" not in sent_ua
    assert "Lidarr" not in sent_ua
