"""Unit tests for the sanitized library availability layer and discovery route status annotation."""

import uuid
from typing import Any
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
import pytest

from trackseerr import lidarr_library
from trackseerr.api.app import create_app
from trackseerr.api.dependencies import get_config, get_db, get_discovery_client, get_media_client
from trackseerr.api.routes.discovery import _visible_items, annotate_item_statuses
from trackseerr.auth import create_session_token, get_or_create_secret_key
from trackseerr.clients.plex import PlexClient
from trackseerr.config import Config
from trackseerr.library_availability import _foreign_id_availability, get_item_availability
from trackseerr.models import (
    LibraryAlbum,
    LibraryArtist,
    LibraryFile,
    LibraryTrack,
    MusicRequest,
)
from trackseerr.storage import Database


@pytest.fixture
def db(tmp_path):
    """Provides an isolated Database instance."""
    db_file = tmp_path / "test_avail.db"
    database = Database(db_file)
    yield database
    database.close()


def _populate_test_artist_and_album(
    db: Database,
    artist_name: str = "Daft Punk",
    album_title: str = "Discovery",
    num_tracks: int = 3,
) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    """Helper to seed an artist, album, and tracks."""
    art = db.upsert_library_artist(
        LibraryArtist(
            id=str(uuid.uuid4()),
            name=artist_name,
            foreign_artist_id="mbid-art-daft",
            monitored=True,
        )
    )
    alb = db.upsert_library_album(
        LibraryAlbum(
            id=str(uuid.uuid4()),
            artist_id=art["id"],
            title=album_title,
            foreign_album_id="mbid-alb-disc",
            year=2001,
            total_tracks=num_tracks,
            monitored=True,
        )
    )
    tracks = []
    track_names = ["One More Time", "Aerodynamic", "Digital Love"]
    for i in range(num_tracks):
        name = track_names[i] if i < len(track_names) else f"Track {i+1}"
        trk = db.upsert_library_track(
            LibraryTrack(
                id=str(uuid.uuid4()),
                album_id=alb["id"],
                artist_id=art["id"],
                title=name,
                track_number=i + 1,
                monitored=True,
                foreign_track_id=f"mbid-trk-{i+1}",
            )
        )
        tracks.append(trk)
    return art, alb, tracks


class TestLibraryAvailabilityLayer:
    """Verifies get_item_availability contract, non-leaking boundary, and resolution logic."""

    def test_single_track_meets_cutoff(self, db: Database):
        art, alb, tracks = _populate_test_artist_and_album(db)
        # Add file for track 1 that meets cutoff
        db.upsert_library_file(
            LibraryFile(
                id=str(uuid.uuid4()),
                track_id=tracks[0]["id"],
                file_path="/music/Daft Punk/Discovery/01 One More Time.flac",
                relative_path="01 One More Time.flac",
                codec="FLAC",
                quality_name="FLAC 24bit",
                cutoff_met=True,
            )
        )

        avail = get_item_availability(
            db, artist_name="Daft Punk", track_title="One More Time"
        )
        assert avail["in_library"] is True
        assert avail["status"] == "available"
        assert avail["quality"] == "FLAC 24bit"
        assert avail["file_count"] == 1
        assert avail["track_count"] == 1
        assert avail["monitored"] is True
        # Invariant check: No sensitive disk paths in output
        assert "file_path" not in avail
        assert "/music" not in str(avail)

    def test_single_track_cutoff_unmet(self, db: Database):
        art, alb, tracks = _populate_test_artist_and_album(db)
        # Add file for track 1 that fails cutoff
        db.upsert_library_file(
            LibraryFile(
                id=str(uuid.uuid4()),
                track_id=tracks[0]["id"],
                file_path="/music/Daft Punk/Discovery/01 One More Time.mp3",
                relative_path="01 One More Time.mp3",
                codec="MP3",
                quality_name="MP3 192",
                cutoff_met=False,
            )
        )

        avail = get_item_availability(
            db, artist_name="Daft Punk", track_title="One More Time"
        )
        assert avail["in_library"] is True
        assert avail["status"] == "cutoff_unmet"
        assert avail["quality"] == "MP3 192"

    def test_single_track_catalogued_missing_file(self, db: Database):
        art, alb, tracks = _populate_test_artist_and_album(db)
        # Track 2 has no file
        avail = get_item_availability(
            db, artist_name="Daft Punk", track_title="Aerodynamic"
        )
        assert avail["in_library"] is True
        assert avail["status"] == "missing"
        assert avail["quality"] is None
        assert avail["file_count"] == 0
        assert avail["track_count"] == 1

    def test_album_complete_partial_missing(self, db: Database):
        art, alb, tracks = _populate_test_artist_and_album(db, num_tracks=3)

        # 1. Missing (0 files for 3 tracks)
        avail_missing = get_item_availability(
            db, artist_name="Daft Punk", album_title="Discovery"
        )
        assert avail_missing["in_library"] is True
        assert avail_missing["status"] == "missing"
        assert avail_missing["file_count"] == 0
        assert avail_missing["track_count"] == 3

        # 2. Partial (1 file for 3 tracks)
        db.upsert_library_file(
            LibraryFile(
                id=str(uuid.uuid4()),
                track_id=tracks[0]["id"],
                file_path="/music/Daft Punk/Discovery/01.flac",
                relative_path="01.flac",
                codec="FLAC",
                quality_name="FLAC 16bit",
                cutoff_met=True,
            )
        )
        avail_partial = get_item_availability(
            db, artist_name="Daft Punk", album_title="Discovery"
        )
        assert avail_partial["in_library"] is True
        assert avail_partial["status"] == "partial"
        assert avail_partial["file_count"] == 1
        assert avail_partial["track_count"] == 3
        assert avail_partial["quality"] == "FLAC 16bit"

        # 3. Complete (files for all 3 tracks)
        for i in (1, 2):
            db.upsert_library_file(
                LibraryFile(
                    id=str(uuid.uuid4()),
                    track_id=tracks[i]["id"],
                    file_path=f"/music/Daft Punk/Discovery/0{i+1}.flac",
                    relative_path=f"0{i+1}.flac",
                    codec="FLAC",
                    quality_name="FLAC 16bit",
                    cutoff_met=True,
                )
            )

        avail_complete = get_item_availability(
            db, artist_name="Daft Punk", album_title="Discovery"
        )
        assert avail_complete["in_library"] is True
        assert avail_complete["status"] == "available"
        assert avail_complete["file_count"] == 3
        assert avail_complete["track_count"] == 3

    def test_artist_catalog_presence(self, db: Database):
        db.upsert_library_artist(
            LibraryArtist(
                id=str(uuid.uuid4()),
                name="Justice",
                monitored=True,
            )
        )
        avail = get_item_availability(db, artist_name="Justice")
        assert avail["in_library"] is True
        assert avail["status"] == "available"
        assert avail["monitored"] is True

    def test_item_not_in_library(self, db: Database):
        avail = get_item_availability(
            db, artist_name="The Beatles", album_title="Abbey Road"
        )
        assert avail["in_library"] is False
        assert avail["status"] == "none"
        assert avail["file_count"] == 0

    def test_foreign_id_resolution(self, db: Database):
        art, alb, tracks = _populate_test_artist_and_album(db)
        db.upsert_library_file(
            LibraryFile(
                id=str(uuid.uuid4()),
                track_id=tracks[0]["id"],
                file_path="/music/Daft Punk/Discovery/01.flac",
                relative_path="01.flac",
                codec="FLAC",
                quality_name="FLAC 24bit",
            )
        )

        # Lookup by foreign_track_id
        avail_trk = get_item_availability(db, foreign_id="mbid-trk-1")
        assert avail_trk["in_library"] is True
        assert avail_trk["status"] == "available"
        assert avail_trk["quality"] == "FLAC 24bit"

        # Lookup by foreign_artist_id
        avail_art = get_item_availability(db, foreign_id="mbid-art-daft")
        assert avail_art["in_library"] is True
        assert avail_art["status"] == "available"


class TestDiscoveryRouteAnnotation:
    """Verifies annotate_item_statuses behavior under native vs lidarr library modes."""

    def test_annotate_native_mode_prioritization(self, db: Database):
        db.update_media_management_settings({"library_mode": "native"})
        art, alb, tracks = _populate_test_artist_and_album(db)
        db.upsert_library_file(
            LibraryFile(
                id=str(uuid.uuid4()),
                track_id=tracks[0]["id"],
                file_path="/music/Daft Punk/Discovery/01.flac",
                relative_path="01.flac",
                codec="FLAC",
                quality_name="FLAC 24bit",
            )
        )

        # Seed user for request foreign key
        db.upsert_user(user_id="user-1", username="testuser")

        # Existing request for an item NOT yet in the library catalog
        db.create_request(
            MusicRequest(
                id="req-2",
                user_id="user-1",
                item_type="track",
                title="Robot Rock",
                artist="Daft Punk",
                foreign_id="disc-track-2",
            )
        )

        items = [
            {"id": "disc-track-1", "type": "track", "title": "One More Time", "artist": "Daft Punk"},
            {"id": "disc-track-2", "type": "track", "title": "Robot Rock", "artist": "Daft Punk"},
            {"id": "disc-track-9", "type": "track", "title": "Around the World", "artist": "Daft Punk"},
            {"id": "disc-track-missing", "type": "track", "title": "Aerodynamic", "artist": "Daft Punk"},
        ]

        mock_plex = MagicMock(spec=PlexClient)
        annotated = annotate_item_statuses(
            items, db=db, plex_client=mock_plex, user={"id": "user-1"}
        )

        # 1. Item 1 is in native library with file -> available
        assert annotated[0]["status"] == "available"
        assert annotated[0]["quality"] == "FLAC 24bit"

        # 2. Item 2 is not in library, but has pending request -> requested
        assert annotated[1]["status"] == "requested"
        assert annotated[1]["request_id"] == "req-2"

        # 3. Item 3 is neither -> none
        assert annotated[2]["status"] == "none"

        # 4. Item 4 is in catalog (monitored) without file -> monitored
        assert annotated[3]["status"] == "monitored"

        # In native mode, items in the native library ("One More Time", "Aerodynamic")
        # short-circuit without querying Plex
        searched_queries = [
            c.kwargs.get("query")
            for c in mock_plex.search_library_tracks.call_args_list
            if "query" in c.kwargs
        ]
        assert "one more time" not in searched_queries
        assert "aerodynamic" not in searched_queries

    def test_annotate_lidarr_mode_fallback_to_plex(self, db: Database):
        db.update_media_management_settings({"library_mode": "lidarr"})

        mock_plex = MagicMock(spec=PlexClient)
        mock_plex.search_library_tracks.return_value = [
            {"title": "Harder, Better, Faster, Stronger", "artist": "Daft Punk"}
        ]

        items = [
            {
                "id": "disc-track-3",
                "type": "track",
                "title": "Harder, Better, Faster, Stronger",
                "artist": "Daft Punk",
            }
        ]

        annotated = annotate_item_statuses(items, db=db, plex_client=mock_plex)

        # In Lidarr mode, Plex was queried and item found
        mock_plex.search_library_tracks.assert_called_once()
        assert annotated[0]["status"] == "in_library"

    def test_catalog_row_without_files_shows_request_status(self, db: Database):
        db.update_media_management_settings({"library_mode": "native"})
        art = db.upsert_library_artist(
            LibraryArtist(
                id="art-pdm",
                name="Purple Disco Machine",
                foreign_artist_id="deezer:artist:pdm",
                monitored=True,
            )
        )
        db.upsert_library_album(
            LibraryAlbum(
                id="0f7ecc4c",
                artist_id=art["id"],
                title="Cosmic Stardust Disco",
                foreign_album_id="deezer:album:1134772941",
                monitored=False,
            )
        )
        db.upsert_user(user_id="user-1", username="testuser")
        db.create_request(
            MusicRequest(
                id="req-8335557706ab",
                user_id="user-1",
                item_type="album",
                title="Cosmic Stardust Disco",
                artist="Purple Disco Machine",
                foreign_id="deezer:album:1134772941",
                status="processing",
            )
        )

        items = [
            {
                "id": "deezer:album:1134772941",
                "type": "album",
                "title": "Cosmic Stardust Disco",
                "artist": "Purple Disco Machine",
            }
        ]
        annotated = annotate_item_statuses(items, db=db)
        assert annotated[0]["status"] == "processing"
        assert annotated[0]["request_id"] == "req-8335557706ab"

    def test_bug_12_monitored_catalog_row_without_files_is_monitored(self, db: Database):
        db.update_media_management_settings({"library_mode": "native"})
        art = db.upsert_library_artist(
            LibraryArtist(
                id="art-pdm",
                name="Purple Disco Machine",
                foreign_artist_id="deezer:artist:pdm",
                monitored=True,
            )
        )
        db.upsert_library_album(
            LibraryAlbum(
                id="alb-mon",
                artist_id=art["id"],
                title="Monitored Album",
                foreign_album_id="deezer:album:mon1",
                monitored=True,
            )
        )

        items = [
            {
                "id": "deezer:album:mon1",
                "type": "album",
                "title": "Monitored Album",
                "artist": "Purple Disco Machine",
            }
        ]
        annotated = annotate_item_statuses(items, db=db)
        assert annotated[0]["status"] == "monitored"
        assert "request_id" not in annotated[0]

    def test_unmonitored_catalog_row_without_files_is_requestable(self, db: Database):
        db.update_media_management_settings({"library_mode": "native"})
        art = db.upsert_library_artist(
            LibraryArtist(
                id="art-pdm",
                name="Purple Disco Machine",
                foreign_artist_id="deezer:artist:pdm",
                monitored=False,
            )
        )
        db.upsert_library_album(
            LibraryAlbum(
                id="alb-unmon",
                artist_id=art["id"],
                title="Unmonitored Album",
                foreign_album_id="deezer:album:unmon1",
                monitored=False,
            )
        )

        items = [
            {
                "id": "deezer:album:unmon1",
                "type": "album",
                "title": "Unmonitored Album",
                "artist": "Purple Disco Machine",
            }
        ]
        annotated = annotate_item_statuses(items, db=db)
        assert annotated[0]["status"] == "none"
        assert "request_id" not in annotated[0]

    def test_item_with_files_stays_in_library(self, db: Database):
        db.update_media_management_settings({"library_mode": "native"})
        art, alb, tracks = _populate_test_artist_and_album(db)
        db.upsert_library_file(
            LibraryFile(
                id=str(uuid.uuid4()),
                track_id=tracks[0]["id"],
                file_path="/music/Daft Punk/Discovery/01.flac",
                relative_path="01.flac",
                codec="FLAC",
                quality_name="FLAC 24bit",
                cutoff_met=True,
            )
        )
        db.upsert_user(user_id="user-1", username="testuser")
        db.create_request(
            MusicRequest(
                id="req-avail",
                user_id="user-1",
                item_type="track",
                title="One More Time",
                artist="Daft Punk",
                foreign_id="disc-track-1",
                status="processing",
            )
        )

        items = [
            {
                "id": "disc-track-1",
                "type": "track",
                "title": "One More Time",
                "artist": "Daft Punk",
            }
        ]
        annotated = annotate_item_statuses(items, db=db)
        assert annotated[0]["status"] == "available"
        assert annotated[0]["quality"] == "FLAC 24bit"
        assert annotated[0]["request_id"] == "req-avail"

    def test_gateway_core_avail_without_files_applies_same_rule(self, db: Database):
        core_annotations = [
            {"id": "deezer:album:1134772941", "status": "processing", "request_id": "req-gw-1", "quality": None},
            {"id": "deezer:album:mon2", "status": "monitored", "request_id": None, "quality": None},
            {"id": "deezer:album:unmon2", "status": "none", "request_id": None, "quality": None},
        ]
        items = [
            {
                "id": "deezer:album:1134772941",
                "type": "album",
                "title": "Cosmic Stardust Disco",
                "artist": "Purple Disco Machine",
            },
            {
                "id": "deezer:album:mon2",
                "type": "album",
                "title": "Monitored No Files",
                "artist": "Purple Disco Machine",
            },
            {
                "id": "deezer:album:unmon2",
                "type": "album",
                "title": "Unmonitored No Files",
                "artist": "Purple Disco Machine",
            },
        ]
        mock_core = MagicMock()
        mock_core.annotate_items.return_value = core_annotations
        with patch("trackseerr.api.routes.discovery._gateway_core_client", return_value=mock_core):
            annotated = annotate_item_statuses(items, db=db)

        mock_core.annotate_items.assert_called_once()
        assert annotated[0]["status"] == "processing"
        assert annotated[0]["request_id"] == "req-gw-1"
        assert annotated[1]["status"] == "monitored"
        assert annotated[2]["status"] == "none"


def _make_auth_client(
    db: Database,
    tmp_path: Any,
    discovery_mock: MagicMock,
) -> tuple[TestClient, dict[str, str]]:
    cfg = Config(
        plex_url="http://127.0.0.1:32400",
        plex_token="t",
        data_dir=str(tmp_path),
        auto_approve_requests=False,
    )
    db.upsert_user(user_id="user-1", username="alice", email="a@x.tv", is_admin=False)
    app = create_app(db=db, config=cfg)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_config] = lambda: cfg
    app.dependency_overrides[get_discovery_client] = lambda: discovery_mock
    app.dependency_overrides[get_media_client] = lambda: None
    key = get_or_create_secret_key(data_dir=cfg.data_dir)
    token = create_session_token(user_id="user-1", username="alice", is_admin=False, secret_key=key)
    db.create_session(token, "user-1", {"auth": "test"})
    return TestClient(app), {"Authorization": f"Bearer {token}"}


class TestCanonicalStatusRegressions:
    """Regression tests for BUG-2, BUG-5, BUG-6, BUG-7, BUG-11, BUG-12, BUG-13, INCONSISTENCY-2, INCONSISTENCY-5."""

    def test_bug_2_active_request_beats_terminal_and_newer_beats_older(self, db: Database):
        db.update_media_management_settings({"library_mode": "native"})
        db.upsert_user(user_id="user-1", username="alice")

        # 1. Older rejected + newer pending -> pending ('requested') wins
        db.create_request(
            MusicRequest(
                id="req-old-rej",
                user_id="user-1",
                item_type="album",
                title="Re-requested Album",
                artist="Artist One",
                foreign_id="deezer:album:201",
                status="rejected",
            )
        )
        db.create_request(
            MusicRequest(
                id="req-new-pend",
                user_id="user-1",
                item_type="album",
                title="Re-requested Album",
                artist="Artist One",
                foreign_id="deezer:album:201",
                status="pending",
            )
        )

        # 2. Older active processing + newer rejected -> active processing beats terminal
        db.create_request(
            MusicRequest(
                id="req-old-proc",
                user_id="user-1",
                item_type="album",
                title="Active Beats Terminal",
                artist="Artist Two",
                foreign_id="deezer:album:202",
                status="processing",
            )
        )
        db.create_request(
            MusicRequest(
                id="req-new-rej",
                user_id="user-1",
                item_type="album",
                title="Active Beats Terminal",
                artist="Artist Two",
                foreign_id="deezer:album:202",
                status="rejected",
            )
        )

        # 3. Two terminal requests -> newest wins (available > older rejected)
        db.create_request(
            MusicRequest(
                id="req-term-old",
                user_id="user-1",
                item_type="album",
                title="Terminal Tie",
                artist="Artist Three",
                foreign_id="deezer:album:203",
                status="rejected",
            )
        )
        db.create_request(
            MusicRequest(
                id="req-term-new",
                user_id="user-1",
                item_type="album",
                title="Terminal Tie",
                artist="Artist Three",
                foreign_id="deezer:album:203",
                status="available",
            )
        )

        # Set deterministic timestamps so ordering does not rely on clock granularity
        with db._lock:
            db.conn.execute(
                "UPDATE music_requests SET created_at = '2026-01-01T00:00:00+00:00' WHERE id IN ('req-old-rej', 'req-old-proc', 'req-term-old')"
            )
            db.conn.execute(
                "UPDATE music_requests SET created_at = '2026-02-01T00:00:00+00:00' WHERE id IN ('req-new-pend', 'req-new-rej', 'req-term-new')"
            )
            db.conn.commit()

        items = [
            {"id": "deezer:album:201", "type": "album", "title": "Re-requested Album", "artist": "Artist One"},
            {"id": "deezer:album:202", "type": "album", "title": "Active Beats Terminal", "artist": "Artist Two"},
            {"id": "deezer:album:203", "type": "album", "title": "Terminal Tie", "artist": "Artist Three"},
        ]
        annotated = annotate_item_statuses(items, db=db, user={"id": "user-1"})
        assert annotated[0]["status"] == "requested"
        assert annotated[0]["request_id"] == "req-new-pend"
        assert annotated[1]["status"] == "processing"
        assert annotated[1]["request_id"] == "req-old-proc"
        assert annotated[2]["status"] == "available"
        assert annotated[2]["request_id"] == "req-term-new"

    def test_bug_13_item_type_normalization_and_user_scoping(self, db: Database):
        db.update_media_management_settings({"library_mode": "native"})
        db.upsert_user(user_id="user-a", username="alice")
        db.upsert_user(user_id="user-b", username="bob")

        # Track request for "Thriller" must not mark album "Thriller"
        db.create_request(
            MusicRequest(
                id="req-thriller-track",
                user_id="user-a",
                item_type="track",
                title="Thriller",
                artist="Michael Jackson",
                foreign_id=None,
                status="processing",
            )
        )
        # Album request with edition marker matches clean album title
        db.create_request(
            MusicRequest(
                id="req-deluxe-album",
                user_id="user-a",
                item_type="album",
                title="Discovery (Deluxe Edition)",
                artist="Daft Punk",
                foreign_id=None,
                status="processing",
            )
        )
        # Accented/punctuated track request matches folded discovery track
        db.create_request(
            MusicRequest(
                id="req-bjork",
                user_id="user-a",
                item_type="track",
                title="Jóga!",
                artist="Björk",
                foreign_id=None,
                status="processing",
            )
        )
        # User-scoped rejected & pending requests belonging only to user-a
        db.create_request(
            MusicRequest(
                id="req-a-rejected",
                user_id="user-a",
                item_type="album",
                title="Rejected Album",
                artist="Some Band",
                foreign_id="deezer:album:901",
                status="rejected",
            )
        )
        db.create_request(
            MusicRequest(
                id="req-a-pending",
                user_id="user-a",
                item_type="album",
                title="Pending Album",
                artist="Some Band",
                foreign_id="deezer:album:902",
                status="pending",
            )
        )

        items = [
            {"id": "deezer:album:thriller", "type": "album", "title": "Thriller", "artist": "Michael Jackson"},
            {"id": "deezer:track:thriller", "type": "track", "title": "Thriller", "artist": "Michael Jackson"},
            {"id": "deezer:album:disc", "type": "album", "title": "Discovery", "artist": "Daft Punk"},
            {"id": "deezer:track:joga", "type": "track", "title": "Joga", "artist": "Bjork"},
            {"id": "deezer:album:901", "type": "album", "title": "Rejected Album", "artist": "Some Band"},
            {"id": "deezer:album:902", "type": "album", "title": "Pending Album", "artist": "Some Band"},
        ]

        for_a = annotate_item_statuses(items, db=db, user={"id": "user-a"})
        for_b = annotate_item_statuses(items, db=db, user={"id": "user-b"})

        # Item type isolation & normalization apply globally for processing requests
        assert for_a[0]["status"] == "none"
        assert for_a[1]["status"] == "processing"
        assert for_a[2]["status"] == "processing"
        assert for_a[3]["status"] == "processing"
        assert for_b[0]["status"] == "none"
        assert for_b[1]["status"] == "processing"
        assert for_b[2]["status"] == "processing"
        assert for_b[3]["status"] == "processing"

        # Rejected and pending requests apply only to requesting user-a
        assert for_a[4]["status"] == "rejected"
        assert for_a[5]["status"] == "requested"
        assert for_b[4]["status"] == "none"
        assert for_b[5]["status"] == "none"

    def test_bug_5_visible_items_hides_cutoff_unmet(self, db: Database):
        db.update_media_management_settings({"library_mode": "native"})
        art, alb, tracks = _populate_test_artist_and_album(db, num_tracks=3)
        db.upsert_library_file(
            LibraryFile(
                id="f-avail",
                track_id=tracks[0]["id"],
                file_path="/music/01.flac",
                relative_path="01.flac",
                codec="FLAC",
                quality_name="FLAC 24bit",
                cutoff_met=True,
            )
        )
        db.upsert_library_file(
            LibraryFile(
                id="f-cutoff",
                track_id=tracks[1]["id"],
                file_path="/music/02.mp3",
                relative_path="02.mp3",
                codec="MP3",
                quality_name="MP3 192",
                cutoff_met=False,
            )
        )
        items = [
            {"id": "t1", "type": "track", "title": "One More Time", "artist": "Daft Punk"},
            {"id": "t2", "type": "track", "title": "Aerodynamic", "artist": "Daft Punk"},
            {"id": "t3", "type": "track", "title": "Around the World", "artist": "Daft Punk"},
            {"id": "a1", "type": "album", "title": "Discovery", "artist": "Daft Punk"},
        ]
        visible = _visible_items(items, db=db, plex_client=None, config=None, user={"id": "user-1"})
        visible_ids = [item["id"] for item in visible]
        assert "t1" not in visible_ids  # available
        assert "t2" not in visible_ids  # cutoff_unmet
        assert "t3" in visible_ids  # unowned
        assert "a1" in visible_ids  # partial

    def test_inconsistency_5_artist_matches_by_library_name(self, db: Database):
        db.update_media_management_settings({"library_mode": "native"})
        db.upsert_library_artist(
            LibraryArtist(
                id="art-disk",
                name="Radiohead",
                foreign_artist_id=None,
                monitored=True,
            )
        )
        items = [
            {"id": "deezer:artist:399", "item_type": "artist", "title": "Radiohead", "artist": "Radiohead"},
            {"id": "deezer:artist:400", "item_type": "artist", "title": "Radiohead"},
            {"id": "deezer:artist:999", "item_type": "artist", "title": "Unknown Artist", "artist": "Unknown Artist"},
        ]
        annotated = annotate_item_statuses(items, db=db, user={"id": "admin-1", "is_admin": True})
        assert annotated[0]["status"] == "in_library"
        assert annotated[0]["library_artist_id"] == "art-disk"
        assert annotated[1]["status"] == "in_library"
        assert annotated[1]["library_artist_id"] == "art-disk"
        assert annotated[2]["status"] == "none"

    def test_inconsistency_2_album_detail_propagates_status_to_unowned_tracks(self, db: Database, tmp_path):
        db.update_media_management_settings({"library_mode": "native"})
        art, alb, tracks = _populate_test_artist_and_album(db, num_tracks=2)
        # Track 1 has a file; Track 2 is unmonitored and has no file
        db.upsert_library_file(
            LibraryFile(
                id="f-1",
                track_id=tracks[0]["id"],
                file_path="/music/01.flac",
                relative_path="01.flac",
                codec="FLAC",
                quality_name="FLAC 16bit",
                cutoff_met=True,
            )
        )
        db.set_track_monitored(tracks[1]["id"], False)

        # Remote album with active processing request
        db.upsert_user(user_id="user-1", username="alice")
        db.create_request(
            MusicRequest(
                id="req-remote-alb",
                user_id="user-1",
                item_type="album",
                title="Cosmic Stardust Disco",
                artist="Purple Disco Machine",
                foreign_id="deezer:album:555",
                status="processing",
            )
        )
        # Seed a separate native album with 0 files + monitored=True (no request) for library:album test
        alb_mon = db.upsert_library_album(
            LibraryAlbum(
                id="alb-lib-mon",
                artist_id=art["id"],
                title="Homework",
                monitored=True,
                total_tracks=2,
            )
        )
        t_owned = db.upsert_library_track(
            LibraryTrack(
                id="trk-hw-1",
                album_id=alb_mon["id"],
                artist_id=art["id"],
                title="Daftendirekt",
                track_number=1,
                monitored=True,
            )
        )
        t_unowned = db.upsert_library_track(
            LibraryTrack(
                id="trk-hw-2",
                album_id=alb_mon["id"],
                artist_id=art["id"],
                title="WDPK 83.7 FM",
                track_number=2,
                monitored=False,
            )
        )
        # Leave Homework with 0 files so album itself resolves to 'monitored'
        assert t_owned["id"] and t_unowned["id"]

        discovery_mock = MagicMock()
        discovery_mock.get_album_details.return_value = {
            "id": "deezer:album:555",
            "item_type": "album",
            "title": "Cosmic Stardust Disco",
            "artist": "Purple Disco Machine",
            "tracks": [
                {"id": "deezer:track:1", "title": "One More Time", "artist": "Daft Punk"},
                {"id": "deezer:track:2", "title": "Unowned Song", "artist": "Purple Disco Machine"},
            ],
        }
        client, headers = _make_auth_client(db, tmp_path, discovery_mock)

        # 1. Remote album detail inherits 'processing' onto unowned track, keeps owned track 'available'
        resp = client.get("/api/discovery/album/deezer:album:555", headers=headers)
        assert resp.status_code == 200
        payload = resp.json()
        assert payload["status"] == "processing"
        assert payload["tracks"][0]["status"] == "available"
        assert payload["tracks"][1]["status"] == "processing"

        # 2. Native library album detail inherits 'monitored' onto unmonitored unowned tracks
        with patch("trackseerr.for_me.artist_discovery_id", return_value=None):
            resp_lib = client.get(f"/api/discovery/album/library:album:{alb_mon['id']}", headers=headers)
        assert resp_lib.status_code == 200
        lib_payload = resp_lib.json()
        assert lib_payload["status"] == "monitored"
        assert [t["status"] for t in lib_payload["tracks"]] == ["monitored", "monitored"]

    def test_bug_7_track_detail_includes_album_status(self, db: Database, tmp_path):
        db.update_media_management_settings({"library_mode": "native"})
        db.upsert_user(user_id="user-1", username="alice")
        db.create_request(
            MusicRequest(
                id="req-parent-alb",
                user_id="user-1",
                item_type="album",
                title="Random Access Memories",
                artist="Daft Punk",
                foreign_id="deezer:album:777",
                status="processing",
            )
        )
        discovery_mock = MagicMock()
        discovery_mock.get_track_details.return_value = {
            "id": "deezer:track:77701",
            "item_type": "track",
            "title": "Give Life Back to Music",
            "artist": "Daft Punk",
            "album": "Random Access Memories",
            "album_discovery_id": "deezer:album:777",
        }
        client, headers = _make_auth_client(db, tmp_path, discovery_mock)

        resp = client.get("/api/discovery/track/deezer:track:77701", headers=headers)
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "processing"
        assert body["album_status"] == "processing"

        # Also verify an owned parent album reports 'available'
        art, alb, tracks = _populate_test_artist_and_album(db, num_tracks=1)
        db.upsert_library_file(
            LibraryFile(
                id="f-disc-1",
                track_id=tracks[0]["id"],
                file_path="/music/Daft Punk/Discovery/01.flac",
                relative_path="01.flac",
                codec="FLAC",
                quality_name="FLAC 24bit",
                cutoff_met=True,
            )
        )
        discovery_mock.get_track_details.return_value = {
            "id": "deezer:track:30212701",
            "item_type": "track",
            "title": "One More Time",
            "artist": "Daft Punk",
            "album": "Discovery",
            "album_discovery_id": "deezer:album:302127",
        }
        resp_owned = client.get("/api/discovery/track/deezer:track:30212701", headers=headers)
        assert resp_owned.status_code == 200
        assert resp_owned.json()["album_status"] == "available"

    def test_bug_11_foreign_id_availability_prefers_files_and_artist(self, db: Database):
        # Collab artist inserted first with 0-file album/track sharing foreign IDs
        collab = db.upsert_library_artist(
            LibraryArtist(id="art-collab", name="Weiss (UK), Purple Disco Machine", monitored=False)
        )
        solo = db.upsert_library_artist(
            LibraryArtist(id="art-solo", name="Purple Disco Machine", monitored=True)
        )
        db.upsert_library_album(
            LibraryAlbum(
                id="alb-collab-empty",
                artist_id=collab["id"],
                title="Cosmic Stardust Disco",
                foreign_album_id="deezer:album:shared-1",
                total_tracks=1,
                monitored=False,
            )
        )
        alb_solo = db.upsert_library_album(
            LibraryAlbum(
                id="alb-solo-filed",
                artist_id=solo["id"],
                title="Cosmic Stardust Disco",
                foreign_album_id="deezer:album:shared-1",
                total_tracks=1,
                monitored=True,
            )
        )
        trk_collab_empty = db.upsert_library_track(
            LibraryTrack(
                id="trk-collab-empty",
                album_id="alb-collab-empty",
                artist_id=collab["id"],
                title="Track A",
                foreign_track_id="deezer:track:shared-t1",
                monitored=False,
            )
        )
        trk_solo_filed = db.upsert_library_track(
            LibraryTrack(
                id="trk-solo-filed",
                album_id=alb_solo["id"],
                artist_id=solo["id"],
                title="Track A",
                foreign_track_id="deezer:track:shared-t1",
                monitored=True,
            )
        )
        assert trk_collab_empty["id"]
        db.upsert_library_file(
            LibraryFile(
                id="f-solo-1",
                track_id=trk_solo_filed["id"],
                file_path="/music/PDM/01.flac",
                relative_path="01.flac",
                codec="FLAC",
                quality_name="FLAC 24bit",
                cutoff_met=True,
            )
        )

        # Foreign-ID lookup without artist prefers the row with files over the earlier empty collab row
        alb_avail = get_item_availability(db, foreign_id="deezer:album:shared-1")
        assert alb_avail["status"] == "available"
        assert alb_avail["file_count"] == 1
        assert alb_avail["quality"] == "FLAC 24bit"

        trk_avail = get_item_availability(db, foreign_id="deezer:track:shared-t1")
        assert trk_avail["status"] == "available"
        assert trk_avail["file_count"] == 1

        # When both rows have 0 files, supplying artist_clean prefers the matching artist's row
        db.upsert_library_album(
            LibraryAlbum(
                id="alb-collab-unmon",
                artist_id=collab["id"],
                title="Shared Empty",
                foreign_album_id="deezer:album:shared-empty",
                total_tracks=5,
                monitored=False,
            )
        )
        db.upsert_library_album(
            LibraryAlbum(
                id="alb-solo-mon",
                artist_id=solo["id"],
                title="Shared Empty",
                foreign_album_id="deezer:album:shared-empty",
                total_tracks=5,
                monitored=True,
            )
        )
        artist_scoped = _foreign_id_availability(
            db, "deezer:album:shared-empty", artist_clean="Purple Disco Machine"
        )
        assert artist_scoped is not None
        assert artist_scoped["monitored"] is True

    def test_bug_6_lidarr_mode_uses_cached_snapshots(self, db: Database):
        db.update_media_management_settings({"library_mode": "lidarr"})
        db.upsert_user(user_id="user-1", username="alice")
        db.create_request(
            MusicRequest(
                id="req-lidarr-ram",
                user_id="user-1",
                item_type="album",
                title="Random Access Memories",
                artist="Daft Punk",
                foreign_id="deezer:album:ram",
                status="processing",
            )
        )

        artist_rows = [
            lidarr_library.artist_row(
                {
                    "id": 10,
                    "artistName": "Daft Punk",
                    "foreignArtistId": "056e4f3e-d505-4dad-8ec1-d04f521cbb56",
                    "monitored": True,
                    "statistics": {"albumCount": 4, "trackCount": 40, "trackFileCount": 20},
                }
            )
        ]
        album_rows = [
            lidarr_library.album_row(
                {
                    "id": 101,
                    "artistId": 10,
                    "artist": {"id": 10, "artistName": "Daft Punk"},
                    "title": "Discovery",
                    "monitored": True,
                    "statistics": {"trackCount": 14, "trackFileCount": 14},
                }
            ),
            lidarr_library.album_row(
                {
                    "id": 102,
                    "artistId": 10,
                    "artist": {"id": 10, "artistName": "Daft Punk"},
                    "title": "Homework",
                    "monitored": True,
                    "statistics": {"trackCount": 16, "trackFileCount": 4},
                }
            ),
            lidarr_library.album_row(
                {
                    "id": 103,
                    "artistId": 10,
                    "artist": {"id": 10, "artistName": "Daft Punk"},
                    "title": "Human After All",
                    "monitored": True,
                    "statistics": {"trackCount": 10, "trackFileCount": 0},
                }
            ),
            lidarr_library.album_row(
                {
                    "id": 104,
                    "artistId": 10,
                    "artist": {"id": 10, "artistName": "Daft Punk"},
                    "title": "Alive 2007",
                    "monitored": False,
                    "statistics": {"trackCount": 13, "trackFileCount": 0},
                }
            ),
            lidarr_library.album_row(
                {
                    "id": 105,
                    "artistId": 10,
                    "artist": {"id": 10, "artistName": "Daft Punk"},
                    "title": "Random Access Memories",
                    "monitored": True,
                    "statistics": {"trackCount": 13, "trackFileCount": 0},
                }
            ),
        ]

        def _fake_snapshot(kind: str, _client: Any) -> list[lidarr_library.Row]:
            return artist_rows if kind == "artists" else album_rows

        items = [
            {"id": "deezer:artist:27", "type": "artist", "title": "Daft Punk", "artist": "Daft Punk"},
            {"id": "deezer:album:disc", "type": "album", "title": "Discovery (Deluxe Edition)", "artist": "Daft Punk"},
            {"id": "deezer:album:hw", "type": "album", "title": "Homework", "artist": "Daft Punk"},
            {"id": "deezer:album:haa", "type": "album", "title": "Human After All", "artist": "Daft Punk"},
            {"id": "deezer:album:alive", "type": "album", "title": "Alive 2007", "artist": "Daft Punk"},
            {"id": "deezer:album:ram", "type": "album", "title": "Random Access Memories", "artist": "Daft Punk"},
        ]

        with (
            patch("trackseerr.api.routes.discovery.build_lidarr_client", return_value=MagicMock()),
            patch("trackseerr.api.routes.discovery.lidarr_library.snapshot", side_effect=_fake_snapshot),
        ):
            annotated = annotate_item_statuses(items, db=db, user={"id": "user-1"})

        assert annotated[0]["status"] == "in_library"
        assert annotated[1]["status"] == "in_library"
        assert annotated[2]["status"] == "partial"
        assert annotated[3]["status"] == "monitored"
        assert annotated[4]["status"] == "none"
        assert annotated[5]["status"] == "processing"
        assert annotated[5]["request_id"] == "req-lidarr-ram"

    def test_new2_pending_request_visible_to_managers_rejected_owner_only(self, db: Database):
        from trackseerr.models import UserPermission

        db.update_media_management_settings({"library_mode": "native"})
        db.upsert_user(user_id="owner", username="owner")
        db.upsert_user(user_id="other", username="other")
        db.create_request(
            MusicRequest(
                id="req-pend",
                user_id="owner",
                item_type="album",
                title="Pending LP",
                artist="Some Artist",
                foreign_id="deezer:album:p1",
                status="pending",
            )
        )
        db.create_request(
            MusicRequest(
                id="req-rej",
                user_id="owner",
                item_type="album",
                title="Rejected LP",
                artist="Some Artist",
                foreign_id="deezer:album:r1",
                status="rejected",
            )
        )
        items = [
            {"id": "deezer:album:p1", "type": "album", "title": "Pending LP", "artist": "Some Artist"},
            {"id": "deezer:album:r1", "type": "album", "title": "Rejected LP", "artist": "Some Artist"},
        ]

        # Direct admin sees pending, not other user's rejected
        admin_out = annotate_item_statuses(items, db=db, user={"id": "admin-1", "is_admin": True})
        assert admin_out[0]["status"] == "requested" and admin_out[0]["request_id"] == "req-pend"
        assert admin_out[1]["status"] == "none"

        # Non-forwarded request manager sees pending, not other user's rejected
        mgr_out = annotate_item_statuses(
            items,
            db=db,
            user={"id": "mgr-1", "is_admin": False, "permissions": int(UserPermission.MANAGE_REQUESTS)},
        )
        assert mgr_out[0]["status"] == "requested" and mgr_out[0]["request_id"] == "req-pend"
        assert mgr_out[1]["status"] == "none"

        # Forwarded gateway principal never sees other user's pending or rejected (even if flags set)
        fwd_out = annotate_item_statuses(
            items,
            db=db,
            user={
                "id": "other",
                "is_admin": True,
                "permissions": int(UserPermission.ADMIN | UserPermission.MANAGE_REQUESTS),
                "forwarded": True,
            },
        )
        assert fwd_out[0]["status"] == "none"
        assert fwd_out[1]["status"] == "none"

        # Owner still sees both pending and rejected
        owner_out = annotate_item_statuses(items, db=db, user={"id": "owner"})
        assert owner_out[0]["status"] == "requested"
        assert owner_out[1]["status"] == "rejected"

    def test_new8_ampersand_match_key_and_core_annotate_plex_client(self, db: Database, tmp_path):
        db.update_media_management_settings({"library_mode": "native"})
        db.upsert_user(user_id="user-1", username="alice")
        db.create_request(
            MusicRequest(
                id="req-sg",
                user_id="user-1",
                item_type="track",
                title="Rock & Roll",
                artist="Simon & Garfunkel",
                foreign_id=None,
                status="processing",
            )
        )
        annotated = annotate_item_statuses(
            [{"id": "deezer:track:sg1", "type": "track", "title": "Rock and Roll", "artist": "Simon and Garfunkel"}],
            db=db,
            user={"id": "user-1"},
        )
        assert annotated[0]["status"] == "processing"
        assert annotated[0]["request_id"] == "req-sg"

        # Core POST /api/library/availability/annotate injects get_media_client for Plex fallback
        mock_plex = MagicMock(spec=PlexClient)
        mock_plex.search_library_tracks.return_value = [
            {"title": "Bridge Over Troubled Water", "artist": "Simon & Garfunkel"}
        ]
        cfg = Config(
            plex_url="http://127.0.0.1:32400",
            plex_token="t",
            data_dir=str(tmp_path),
            role="core",
            internal_core_secret="s" * 40,
        )
        app = create_app(db=db, config=cfg)
        app.dependency_overrides[get_db] = lambda: db
        app.dependency_overrides[get_config] = lambda: cfg
        app.dependency_overrides[get_media_client] = lambda: mock_plex
        key = get_or_create_secret_key(data_dir=cfg.data_dir)
        token = create_session_token(user_id="user-1", username="alice", is_admin=False, secret_key=key)
        db.create_session(token, "user-1", {"auth": "test"})
        client = TestClient(app)

        resp = client.post(
            "/api/library/availability/annotate",
            json={
                "items": [
                    {
                        "id": "deezer:track:botw",
                        "item_type": "track",
                        "title": "Bridge Over Troubled Water",
                        "artist": "Simon & Garfunkel",
                    }
                ]
            },
            headers={"Authorization": f"Bearer {token}"},
        )
        assert resp.status_code == 200
        assert resp.json()["items"][0]["status"] == "in_library"
        mock_plex.search_library_tracks.assert_called_once()

    def test_build_album_availability_uses_single_joined_query(self, db: Database):
        from trackseerr.library_availability import _build_album_availability

        _art, alb, tracks = _populate_test_artist_and_album(db, num_tracks=10)
        for i in range(4):
            db.upsert_library_file(
                LibraryFile(
                    id=f"f-join-{i}",
                    track_id=tracks[i]["id"],
                    file_path=f"/music/Daft Punk/Discovery/0{i + 1}.flac",
                    relative_path=f"0{i + 1}.flac",
                    codec="FLAC",
                    quality_name="FLAC 16bit",
                    cutoff_met=True,
                )
            )
        # Add a second file for track 0 to verify replacement rows do not inflate file_count
        db.upsert_library_file(
            LibraryFile(
                id="f-join-0-dup",
                track_id=tracks[0]["id"],
                file_path="/music/Daft Punk/Discovery/01-dup.flac",
                relative_path="01-dup.flac",
                codec="FLAC",
                quality_name="FLAC 24bit",
                cutoff_met=True,
            )
        )

        queries: list[str] = []
        with db.reader() as conn:
            conn.set_trace_callback(queries.append)
        try:
            with patch.object(db, "get_library_file_for_track", wraps=db.get_library_file_for_track) as spy_file:
                avail = _build_album_availability(db, alb)
        finally:
            with db.reader() as conn:
                conn.set_trace_callback(None)

        assert spy_file.call_count == 0
        assert len(queries) == 1
        assert avail["in_library"] is True
        assert avail["status"] == "partial"
        assert avail["file_count"] == 4
        assert avail["track_count"] == 10
        assert avail["quality"] == "FLAC 16bit"

    def test_annotation_context_reuses_lidarr_snapshots_and_detail_routes_load_requests_once(
        self, db: Database, tmp_path
    ):
        from trackseerr.api.routes.discovery import build_annotation_context

        # 1. Lidarr mode: shared context fetches each snapshot kind at most once across calls
        db.update_media_management_settings({"library_mode": "lidarr"})
        artist_rows = [
            lidarr_library.artist_row(
                {"id": 10, "artistName": "Daft Punk", "monitored": True, "statistics": {"trackFileCount": 10}}
            )
        ]
        album_rows = [
            lidarr_library.album_row(
                {
                    "id": 101,
                    "artistId": 10,
                    "artist": {"id": 10, "artistName": "Daft Punk"},
                    "title": "Discovery",
                    "monitored": True,
                    "statistics": {"trackCount": 14, "trackFileCount": 14},
                }
            )
        ]

        with (
            patch("trackseerr.api.routes.discovery.build_lidarr_client", return_value=MagicMock()),
            patch(
                "trackseerr.api.routes.discovery.lidarr_library.snapshot",
                side_effect=lambda kind, _c: artist_rows if kind == "artists" else album_rows,
            ) as mock_snap,
            patch.object(db, "list_requests", wraps=db.list_requests) as spy_reqs,
        ):
            ctx = build_annotation_context(db, None, {"id": "user-1"})
            out1 = annotate_item_statuses(
                [{"id": "deezer:album:1", "type": "album", "title": "Discovery", "artist": "Daft Punk"}],
                db=db,
                user={"id": "user-1"},
                context=ctx,
            )
            out2 = annotate_item_statuses(
                [
                    {"id": "deezer:album:2", "type": "album", "title": "Discovery", "artist": "Daft Punk"},
                    {"id": "deezer:artist:1", "type": "artist", "title": "Daft Punk", "artist": "Daft Punk"},
                ],
                db=db,
                user={"id": "user-1"},
                context=ctx,
            )

        assert spy_reqs.call_count == 1
        assert [c.args[0] for c in mock_snap.call_args_list] == ["albums", "artists"]
        assert out1[0]["status"] == "in_library"
        assert out2[0]["status"] == "in_library"
        assert out2[1]["status"] == "in_library"

        # 2. Album and artist detail routes each call db.list_requests exactly once
        db.update_media_management_settings({"library_mode": "native"})
        discovery_mock = MagicMock()
        discovery_mock.get_album_details.return_value = {
            "id": "deezer:album:900",
            "item_type": "album",
            "title": "Some Album",
            "artist": "Some Artist",
            "tracks": [
                {"id": "deezer:track:901", "title": "Track 1", "artist": "Some Artist"},
                {"id": "deezer:track:902", "title": "Track 2", "artist": "Some Artist"},
            ],
        }
        discovery_mock.get_artist_details.return_value = {
            "id": "deezer:artist:900",
            "name": "Some Artist",
            "albums": [{"id": "deezer:album:900", "title": "Some Album", "artist": "Some Artist"}],
            "singles_eps": [{"id": "deezer:album:901", "title": "Some Single", "artist": "Some Artist"}],
            "compilations": [{"id": "deezer:album:902", "title": "Some Comp", "artist": "Some Artist"}],
        }
        client, headers = _make_auth_client(db, tmp_path, discovery_mock)

        with patch.object(db, "list_requests", wraps=db.list_requests) as spy_album_reqs:
            resp_alb = client.get("/api/discovery/album/deezer:album:900", headers=headers)
        assert resp_alb.status_code == 200
        assert spy_album_reqs.call_count == 1

        with patch.object(db, "list_requests", wraps=db.list_requests) as spy_art_reqs:
            resp_art = client.get("/api/discovery/artist/deezer:artist:900", headers=headers)
        assert resp_art.status_code == 200
        assert spy_art_reqs.call_count == 1

    def test_get_track_propagates_album_status_but_preserves_owned_and_active_track_status(
        self, db: Database, tmp_path
    ):
        db.update_media_management_settings({"library_mode": "native"})
        art, _alb, _tracks = _populate_test_artist_and_album(db, num_tracks=2)
        # Own "One More Time" on a separate compilation album so "Discovery" itself remains unfiled ('processing')
        alb_comp = db.upsert_library_album(
            LibraryAlbum(
                id="alb-daft-club",
                artist_id=art["id"],
                title="Daft Club",
                monitored=True,
                total_tracks=1,
            )
        )
        trk_comp = db.upsert_library_track(
            LibraryTrack(
                id="trk-comp-omt",
                album_id=alb_comp["id"],
                artist_id=art["id"],
                title="One More Time",
                track_number=1,
                monitored=True,
            )
        )
        db.upsert_library_file(
            LibraryFile(
                id="f-owned-trk",
                track_id=trk_comp["id"],
                file_path="/music/Daft Punk/Daft Club/01.flac",
                relative_path="01.flac",
                codec="FLAC",
                quality_name="FLAC 16bit",
                cutoff_met=True,
            )
        )
        # Native album with 0 files + monitored=True -> album_status is 'monitored'
        alb_mon = db.upsert_library_album(
            LibraryAlbum(
                id="alb-mon-only",
                artist_id=art["id"],
                title="Human After All",
                monitored=True,
                total_tracks=2,
            )
        )
        db.upsert_library_track(
            LibraryTrack(
                id="trk-mon-unowned",
                album_id=alb_mon["id"],
                artist_id=art["id"],
                title="Robot Rock",
                track_number=1,
                monitored=False,
            )
        )
        db.upsert_user(user_id="user-1", username="alice")
        db.create_request(
            MusicRequest(
                id="req-ram",
                user_id="user-1",
                item_type="album",
                title="Random Access Memories",
                artist="Daft Punk",
                foreign_id="deezer:album:777",
                status="pending",
            )
        )
        # Track on Random Access Memories that is already monitored in library without file -> inherits 'requested'
        alb_ram = db.upsert_library_album(
            LibraryAlbum(
                id="alb-ram",
                artist_id=art["id"],
                title="Random Access Memories",
                foreign_album_id="deezer:album:777",
                monitored=True,
                total_tracks=2,
            )
        )
        db.upsert_library_track(
            LibraryTrack(
                id="trk-ram-mon",
                album_id=alb_ram["id"],
                artist_id=art["id"],
                title="Instant Crush",
                foreign_track_id="deezer:track:77702",
                track_number=2,
                monitored=True,
            )
        )
        # Processing request on Discovery (where track 0 is already 'available')
        db.create_request(
            MusicRequest(
                id="req-disc-proc",
                user_id="user-1",
                item_type="album",
                title="Discovery",
                artist="Daft Punk",
                foreign_id="deezer:album:302127",
                status="processing",
            )
        )

        discovery_mock = MagicMock()
        discovery_mock.get_track_details.side_effect = lambda tid: {
            "deezer:track:haa1": {
                "id": "deezer:track:haa1",
                "item_type": "track",
                "title": "Robot Rock",
                "artist": "Daft Punk",
                "album": "Human After All",
                "album_discovery_id": "deezer:album:haa",
            },
            "deezer:track:77702": {
                "id": "deezer:track:77702",
                "item_type": "track",
                "title": "Instant Crush",
                "artist": "Daft Punk",
                "album": "Random Access Memories",
                "album_discovery_id": "deezer:album:777",
            },
            "deezer:track:30212701": {
                "id": "deezer:track:30212701",
                "item_type": "track",
                "title": "One More Time",
                "artist": "Daft Punk",
                "album": "Discovery",
                "album_discovery_id": "deezer:album:302127",
            },
        }[tid]
        client, headers = _make_auth_client(db, tmp_path, discovery_mock)

        # Unowned track inherits parent 'monitored'
        res_mon = client.get("/api/discovery/track/deezer:track:haa1", headers=headers)
        assert res_mon.status_code == 200
        assert res_mon.json()["album_status"] == "monitored"
        assert res_mon.json()["status"] == "monitored"

        # Monitored track inherits parent 'requested'
        res_req = client.get("/api/discovery/track/deezer:track:77702", headers=headers)
        assert res_req.status_code == 200
        assert res_req.json()["album_status"] == "requested"
        assert res_req.json()["status"] == "requested"

        # Owned track stays 'available' even when parent album has a 'processing' request
        res_own = client.get("/api/discovery/track/deezer:track:30212701", headers=headers)
        assert res_own.status_code == 200
        assert res_own.json()["album_status"] == "processing"
        assert res_own.json()["status"] == "available"
        # The parent album's live request state travels with the track so every surface labels it the same.
        assert res_own.json()["album_request_status"] == "processing"

    def test_library_album_detail_forwarded_uses_plain_cover_url_and_narrows_gateway_relay(
        self, db: Database, tmp_path
    ):
        from trackseerr.api.routes.discovery import _library_album_detail
        from trackseerr.clients.core_client import CoreClient

        db.update_media_management_settings({"library_mode": "native"})
        art = db.upsert_library_artist(LibraryArtist(id="art-cov", name="Daft Punk", monitored=True))
        db.upsert_library_album(
            LibraryAlbum(
                id="alb-cov",
                artist_id=art["id"],
                title="Discovery",
                cover_url="https://cdn.example/discovery.jpg",
                monitored=True,
                total_tracks=1,
            )
        )
        db.set_library_art_version("album", "alb-cov", "v42")
        db.upsert_library_track(
            LibraryTrack(id="trk-cov", album_id="alb-cov", artist_id=art["id"], title="One More Time", track_number=1)
        )

        discovery_mock = MagicMock()
        discovery_mock.get_album_details.return_value = None
        cfg = Config(
            plex_url="http://127.0.0.1:32400",
            plex_token="t",
            data_dir=str(tmp_path / "core"),
        )
        with patch("trackseerr.for_me.artist_discovery_id", return_value=None):
            direct = _library_album_detail(
                "library:album:alb-cov",
                discovery_mock,
                db,
                None,
                cfg,
                {"id": "user-1", "is_admin": False},
            )
            forwarded = _library_album_detail(
                "library:album:alb-cov",
                discovery_mock,
                db,
                None,
                cfg,
                {"id": "user-1", "is_admin": False, "forwarded": True},
            )
        assert direct["cover_url"] == "/api/library/albums/alb-cov/cover?v=v42"
        assert forwarded["cover_url"] == "https://cdn.example/discovery.jpg"

        # Gateway only relays library:album:*, never arbitrary library:* prefixes
        gw_cfg = Config(
            plex_url="http://127.0.0.1:32400",
            plex_token="t",
            data_dir=str(tmp_path / "gw"),
            role="gateway",
            internal_core_secret="s" * 32,
            trackseerr_core_url="http://core.internal:5251",
        )
        db.upsert_user(user_id="user-1", username="alice", email="a@x.tv", is_admin=False)
        gw_app = create_app(db=db, config=gw_cfg)
        gw_app.dependency_overrides[get_db] = lambda: db
        gw_app.dependency_overrides[get_config] = lambda: gw_cfg
        gw_app.dependency_overrides[get_discovery_client] = lambda: discovery_mock
        gw_app.dependency_overrides[get_media_client] = lambda: None
        key = get_or_create_secret_key(data_dir=gw_cfg.data_dir)
        token = create_session_token(user_id="user-1", username="alice", is_admin=False, secret_key=key)
        db.create_session(token, "user-1", {"auth": "test"})
        gw_client = TestClient(gw_app)

        with patch.object(CoreClient, "get_discovery_album") as spy_relay:
            res = gw_client.get(
                "/api/discovery/album/library:foo",
                headers={"Authorization": f"Bearer {token}"},
            )
        assert res.status_code == 404
        assert spy_relay.call_count == 0

    def test_get_album_and_get_artist_coalesce_annotate_item_statuses(self, db: Database, tmp_path):
        db.update_media_management_settings({"library_mode": "native"})
        db.upsert_user(user_id="user-1", username="alice")
        db.create_request(
            MusicRequest(
                id="req-alb-c",
                user_id="user-1",
                item_type="album",
                title="Coalesced Album",
                artist="Coalesced Artist",
                foreign_id="deezer:album:100",
                status="processing",
            )
        )
        db.create_request(
            MusicRequest(
                id="req-comp-c",
                user_id="user-1",
                item_type="album",
                title="Coalesced Comp",
                artist="Coalesced Artist",
                foreign_id="deezer:album:102",
                status="pending",
            )
        )

        discovery_mock = MagicMock()
        discovery_mock.get_album_details.return_value = {
            "id": "deezer:album:100",
            "item_type": "album",
            "title": "Coalesced Album",
            "artist": "Coalesced Artist",
            "tracks": [
                {"id": "deezer:track:1001", "title": "T1", "artist": "Coalesced Artist"},
                {"id": "deezer:track:1002", "title": "T2", "artist": "Coalesced Artist"},
            ],
        }
        discovery_mock.get_artist_details.return_value = {
            "id": "deezer:artist:100",
            "name": "Coalesced Artist",
            "albums": [{"id": "deezer:album:100", "title": "Coalesced Album", "artist": "Coalesced Artist"}],
            "singles_eps": [{"id": "deezer:album:101", "title": "Coalesced Single", "artist": "Coalesced Artist"}],
            "compilations": [{"id": "deezer:album:102", "title": "Coalesced Comp", "artist": "Coalesced Artist"}],
        }
        client, headers = _make_auth_client(db, tmp_path, discovery_mock)

        with patch(
            "trackseerr.api.routes.discovery.annotate_item_statuses",
            wraps=annotate_item_statuses,
        ) as spy_ann:
            resp_alb = client.get("/api/discovery/album/deezer:album:100", headers=headers)
        assert resp_alb.status_code == 200
        assert spy_ann.call_count == 1
        assert len(spy_ann.call_args.args[0]) == 3
        alb_body = resp_alb.json()
        assert alb_body["status"] == "processing"
        assert [t["status"] for t in alb_body["tracks"]] == ["processing", "processing"]

        with patch(
            "trackseerr.api.routes.discovery.annotate_item_statuses",
            wraps=annotate_item_statuses,
        ) as spy_art_ann:
            resp_art = client.get("/api/discovery/artist/deezer:artist:100", headers=headers)
        assert resp_art.status_code == 200
        assert spy_art_ann.call_count == 1
        assert len(spy_art_ann.call_args.args[0]) == 3
        art_body = resp_art.json()
        assert [a["status"] for a in art_body["albums"]] == ["processing"]
        assert [a["status"] for a in art_body["singles_eps"]] == ["none"]
        assert [a["status"] for a in art_body["compilations"]] == ["requested"]

    def test_annotation_context_rebuilds_lookups_for_different_user(self, db: Database):
        from trackseerr.api.routes.discovery import build_annotation_context

        db.update_media_management_settings({"library_mode": "native"})
        db.upsert_user(user_id="user-1", username="alice")
        db.upsert_user(user_id="user-2", username="bob")
        db.upsert_user(user_id="admin-1", username="root", is_admin=True)
        db.create_request(
            MusicRequest(
                id="req-u1-pend",
                user_id="user-1",
                item_type="album",
                title="Pending Album",
                artist="Artist One",
                foreign_id="deezer:album:p1",
                status="pending",
            )
        )
        db.create_request(
            MusicRequest(
                id="req-u1-rej",
                user_id="user-1",
                item_type="album",
                title="Rejected Album",
                artist="Artist One",
                foreign_id="deezer:album:r1",
                status="rejected",
            )
        )
        items = [
            {"id": "deezer:album:p1", "item_type": "album", "title": "Pending Album", "artist": "Artist One"},
            {"id": "deezer:album:r1", "item_type": "album", "title": "Rejected Album", "artist": "Artist One"},
        ]

        with patch.object(db, "list_requests", wraps=db.list_requests) as spy_reqs:
            ctx = build_annotation_context(db, None, {"id": "user-1", "is_admin": False})
            assert (ctx.user_id, ctx.can_manage) == ("user-1", False)
            out_u1 = annotate_item_statuses(
                items, db=db, user={"id": "user-1", "is_admin": False}, context=ctx
            )
            assert [it["status"] for it in out_u1] == ["requested", "rejected"]
            assert spy_reqs.call_count == 1

            # Reusing ctx for another non-admin user rebuilds lookups and hides user-1's pending/rejected
            out_u2 = annotate_item_statuses(
                items, db=db, user={"id": "user-2", "is_admin": False}, context=ctx
            )
            assert [it["status"] for it in out_u2] == ["none", "none"]
            assert (ctx.user_id, ctx.can_manage) == ("user-2", False)
            assert spy_reqs.call_count == 2

            # Reusing ctx for an admin rebuilds lookups because can_manage changed (sees pending, not rejected)
            out_admin = annotate_item_statuses(
                items, db=db, user={"id": "admin-1", "is_admin": True}, context=ctx
            )
            assert [it["status"] for it in out_admin] == ["requested", "none"]
            assert (ctx.user_id, ctx.can_manage) == ("admin-1", True)
            assert spy_reqs.call_count == 3

    def test_b7_availability_annotate_returns_request_status(self, db: Database, tmp_path):
        from fastapi.testclient import TestClient
        from trackseerr.api.app import create_app
        from trackseerr.api.dependencies import get_config, get_db, get_media_client
        from trackseerr.auth import create_session_token, get_or_create_secret_key
        from trackseerr.config import Config

        db.upsert_user("user-1", "alice", "alice@example.com", is_admin=False)
        db.create_request(
            MusicRequest(
                id="req-b7-pend",
                user_id="user-1",
                item_type="album",
                title="Pending B7",
                artist="Artist One",
                foreign_id="deezer:album:b7p",
                status="pending",
            )
        )
        db.create_request(
            MusicRequest(
                id="req-b7-del",
                user_id="user-1",
                item_type="album",
                title="Deleted B7",
                artist="Artist One",
                foreign_id="deezer:album:b7d",
                status="available",
            )
        )
        db.set_request_outcome("req-b7-del", "files_deleted", "Files deleted", schedule=False)

        cfg = Config(
            plex_url="http://127.0.0.1:32400",
            plex_token="t",
            data_dir=str(tmp_path),
            role="core",
            internal_core_secret="s" * 40,
        )
        app = create_app(db=db, config=cfg)
        app.dependency_overrides[get_db] = lambda: db
        app.dependency_overrides[get_config] = lambda: cfg
        app.dependency_overrides[get_media_client] = lambda: None
        key = get_or_create_secret_key(data_dir=cfg.data_dir)
        token = create_session_token(user_id="user-1", username="alice", is_admin=False, secret_key=key)
        db.create_session(token, "user-1", {"auth": "test"})
        client = TestClient(app)

        resp = client.post(
            "/api/library/availability/annotate",
            json={
                "items": [
                    {"id": "deezer:album:b7p", "item_type": "album", "title": "Pending B7", "artist": "Artist One"},
                    {"id": "deezer:album:b7d", "item_type": "album", "title": "Deleted B7", "artist": "Artist One"},
                ]
            },
            headers={"Authorization": f"Bearer {token}"},
        )
        assert resp.status_code == 200, resp.text
        items = resp.json()["items"]
        assert items[0]["request_id"] == "req-b7-pend" and items[0]["request_status"] == "pending"
        assert items[1]["request_id"] == "req-b7-del" and items[1]["request_status"] == "deleted"


