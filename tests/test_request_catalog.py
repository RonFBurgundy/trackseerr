"""Tests for request-catalog-seed: approved requests become monitored catalog items."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from trackseerr.clients.discovery import DiscoveryClient, DiscoveryUpstreamError
from trackseerr.clients.mbid_enricher import MbidEnricherClient
from trackseerr.models import (
    LibraryAlbum,
    LibraryArtist,
    LibraryTrack,
    MusicRequest,
    RequestStatus,
)
from trackseerr.request_catalog import (
    _find_album,
    _item_matches_title,
    _match_album_track,
    _resolve_on_found_edition,
    _seed_track_request,
    seed_pending_request_catalog,
    seed_request_catalog,
)
from trackseerr.storage import Database


@pytest.fixture
def test_db(tmp_path: Path):
    """Provides an isolated Database instance configured for native mode."""
    db = Database(str(tmp_path / "test_req_catalog.db"))
    db.conn.execute(
        "INSERT OR IGNORE INTO download_clients (id, name, driver_type, host_url, enabled, priority) "
        "VALUES ('dl-test', 'Client', 'qbittorrent', 'http://127.0.0.1:8080', 1, 1)"
    )
    db.conn.execute(
        "INSERT OR IGNORE INTO indexers (id, name, indexer_type, host_url, categories, enabled, priority) "
        "VALUES ('idx-test', 'Indexer', 'torznab', 'http://127.0.0.1:9696', '3000', 1, 1)"
    )
    db.upsert_user("user-1", "testuser", "test@example.com", is_admin=True)
    db.conn.commit()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture
def mock_discovery():
    """Mock DiscoveryClient returning Daft Punk discography and track details."""
    client = MagicMock(spec=DiscoveryClient)

    def fake_get_artist_details(artist_id: str, force: bool = False) -> dict[str, Any]:
        return {
            "id": artist_id,
            "name": "Daft Punk",
            "albums": [
                {
                    "id": "deezer:album:302127",
                    "title": "Discovery",
                    "release_date": "2001-03-12",
                    "record_type": "album",
                },
                {
                    "id": "deezer:album:302128",
                    "title": "Random Access Memories",
                    "release_date": "2013-05-17",
                    "record_type": "album",
                },
            ],
            "singles_eps": [],
            "compilations": [],
        }

    def fake_get_album_details(album_id: str, force: bool = False) -> dict[str, Any] | None:
        if album_id == "deezer:album:302127":
            return {
                "id": "deezer:album:302127",
                "title": "Discovery",
                "artist": "Daft Punk",
                "artist_id": "deezer:artist:27",
                "tracks": [
                    {
                        "id": "deezer:track:3135553",
                        "title": "One More Time",
                        "track_number": 1,
                        "disc_number": 1,
                        "duration_seconds": 320.0,
                    },
                    {
                        "id": "deezer:track:3135554",
                        "title": "Aerodynamic",
                        "track_number": 2,
                        "disc_number": 1,
                        "duration_seconds": 212.0,
                    },
                ],
            }
        if album_id == "deezer:album:302128":
            return {
                "id": "deezer:album:302128",
                "title": "Random Access Memories",
                "artist": "Daft Punk",
                "artist_id": "deezer:artist:27",
                "tracks": [
                    {
                        "id": "deezer:track:3135560",
                        "title": "Give Life Back to Music",
                        "track_number": 1,
                        "disc_number": 1,
                        "duration_seconds": 275.0,
                    },
                    {
                        "id": "deezer:track:3135561",
                        "title": "Get Lucky",
                        "track_number": 8,
                        "disc_number": 1,
                        "duration_seconds": 369.0,
                    },
                ],
            }
        return None

    def fake_get_track_details(track_id: str) -> dict[str, Any] | None:
        if track_id == "deezer:track:3135553":
            return {
                "id": "deezer:track:3135553",
                "title": "One More Time",
                "artist": "Daft Punk",
                "album": "Discovery",
                "artist_discovery_id": "deezer:artist:27",
                "album_discovery_id": "deezer:album:302127",
            }
        return None

    def fake_search_artist(name: str) -> dict[str, Any] | None:
        if "daft" in name.lower():
            return {
                "id": "deezer:artist:27",
                "name": "Daft Punk",
            }
        return None

    client.get_artist_details.side_effect = fake_get_artist_details
    client.get_album_details.side_effect = fake_get_album_details
    client.get_track_details.side_effect = fake_get_track_details
    client.search_artist.side_effect = fake_search_artist
    return client


@pytest.fixture
def mock_enricher():
    """Mock MbidEnricherClient."""
    enricher = MagicMock(spec=MbidEnricherClient)
    enricher.source_available.return_value = False
    enricher.stats.return_value = {"network_requests": 0, "cache_hits": 0}
    enricher.lookup_artist_mbid.return_value = ("mbid-daft", 1.0, "deezer:artist:27")
    enricher.get_artist_details.return_value = {"id": "mbid-daft", "name": "Daft Punk"}
    return enricher


def _create_req(
    db: Database,
    *,
    req_id: str,
    artist: str,
    title: str,
    item_type: str = "track",
    album: str | None = None,
    foreign_id: str | None = None,
    status: RequestStatus = RequestStatus.PROCESSING,
    batch_id: str | None = None,
    batch_kind: str | None = None,
    trigger: str | None = None,
) -> dict[str, Any]:
    return db.create_request(
        MusicRequest(
            id=req_id,
            user_id="user-1",
            item_type=item_type,
            title=title,
            artist=artist,
            album=album,
            foreign_id=foreign_id,
            status=status,
            batch_id=batch_id,
            batch_kind=batch_kind,
            trigger=trigger,
        )
    )


def test_track_request_new_artist_monitors_only_that_track(test_db: Database, mock_discovery, mock_enricher) -> None:
    req = _create_req(
        test_db,
        req_id="req-1",
        artist="Daft Punk",
        title="One More Time",
        album="Discovery",
        foreign_id="deezer:track:3135553",
        item_type="track",
    )

    result = seed_request_catalog(test_db, req, discovery_client=mock_discovery, enricher=mock_enricher)
    assert result == "seeded"

    # Verify request row has catalog metadata
    row = test_db.conn.execute(
        "SELECT catalog_track_id, catalog_album_id, catalog_seeded_at, catalog_seed_status FROM music_requests WHERE id = ?",
        ("req-1",),
    ).fetchone()
    assert row[3] == "seeded"
    assert row[2] is not None
    assert row[0] is not None  # catalog_track_id
    assert row[1] is not None  # catalog_album_id

    # Verify artist is monitored
    artist = test_db.get_library_artist_by_name("Daft Punk")
    assert artist is not None
    assert artist["monitored"] == 1

    # Verify requested track and its album are monitored
    track = test_db.get_library_track(row[0])
    assert track is not None
    assert track["monitored"] == 1
    assert track["title"] == "One More Time"

    album = test_db.get_library_album(row[1])
    assert album is not None
    assert album["monitored"] == 1
    assert album["title"] == "Discovery"

    # Verify other track on Discovery is NOT monitored
    aerodynamic = test_db.get_library_track_by_title(album["id"], "Aerodynamic")
    assert aerodynamic is not None
    assert aerodynamic["monitored"] == 0

    # Verify other album is NOT monitored
    ram = test_db.get_library_album_by_title(artist["id"], "Random Access Memories")
    assert ram is not None
    assert ram["monitored"] == 0

    # Verify tracks on other album are NOT monitored
    ram_tracks = test_db.list_library_tracks(album_id=ram["id"])
    assert all(t["monitored"] == 0 for t in ram_tracks)


def test_track_request_resolves_to_owned_edition(test_db: Database, mock_discovery) -> None:
    # Seed artist and two albums
    test_db.upsert_library_artist({"id": "art-prince", "name": "Prince", "monitored": True})
    test_db.upsert_library_album({"id": "alb-orig", "artist_id": "art-prince", "title": "Sign O' The Times", "monitored": True})
    test_db.upsert_library_album({"id": "alb-deluxe", "artist_id": "art-prince", "title": "Sign O' The Times (Deluxe)", "monitored": False})

    # Owned track with file on original album
    test_db.upsert_library_track({
        "id": "trk-it-owned",
        "album_id": "alb-orig",
        "artist_id": "art-prince",
        "title": "It",
        "monitored": True,
    })
    test_db.upsert_library_file({
        "track_id": "trk-it-owned",
        "file_path": "/music/Prince/Sign O The Times/It.flac",
        "cutoff_met": True,
    })

    # File-less track on deluxe album, initially unmonitored
    test_db.upsert_library_track({
        "id": "trk-it-remaster",
        "album_id": "alb-deluxe",
        "artist_id": "art-prince",
        "title": "It - 2020 Remaster",
        "monitored": False,
    })

    req = _create_req(
        test_db,
        req_id="req-it",
        artist="Prince",
        title="It - 2020 Remaster",
        album="Sign O' The Times (Deluxe)",
        item_type="track",
    )

    status, track_id, album_id = _seed_track_request(test_db, req, "art-prince", mock_discovery)

    assert status == "seeded"
    assert track_id == "trk-it-owned"
    assert album_id == "alb-orig"

    # The file-less track must not be monitored
    remaster_track = test_db.get_library_track("trk-it-remaster")
    assert remaster_track is not None
    assert remaster_track["monitored"] == 0


def test_track_request_counts_in_wanted_missing(test_db: Database, mock_discovery, mock_enricher) -> None:
    stats_before = test_db.get_library_stats()
    assert stats_before["missing_track_count"] == 0

    req = _create_req(
        test_db,
        req_id="req-missing",
        artist="Daft Punk",
        title="One More Time",
        album="Discovery",
        foreign_id="deezer:track:3135553",
        item_type="track",
    )
    result = seed_request_catalog(test_db, req, discovery_client=mock_discovery, enricher=mock_enricher)
    assert result == "seeded"

    stats_after = test_db.get_library_stats()
    assert stats_after["missing_track_count"] == 1

    wanted_tracks, total = test_db.list_wanted("missing", 1, 50, "title", "asc")
    assert total == 1
    assert len(wanted_tracks) == 1
    assert wanted_tracks[0]["title"] == "One More Time"


def test_album_request_monitors_album_and_all_tracks(test_db: Database, mock_discovery, mock_enricher) -> None:
    req = _create_req(
        test_db,
        req_id="req-album",
        artist="Daft Punk",
        title="Discovery",
        album="Discovery",
        foreign_id="deezer:album:302127",
        item_type="album",
    )
    result = seed_request_catalog(test_db, req, discovery_client=mock_discovery, enricher=mock_enricher)
    assert result == "seeded"

    row = test_db.conn.execute(
        "SELECT catalog_track_id, catalog_album_id, catalog_seeded_at, catalog_seed_status FROM music_requests WHERE id = ?",
        ("req-album",),
    ).fetchone()
    assert row[3] == "seeded"
    assert row[1] is not None
    assert row[0] is None  # track_id is None for album request

    # Discovery has 2 tracks; both should be monitored
    album = test_db.get_library_album(row[1])
    assert album["monitored"] == 1
    tracks = test_db.list_library_tracks(album_id=album["id"])
    assert len(tracks) == 2
    assert all(t["monitored"] == 1 for t in tracks)

    # Missing track count should be 2
    stats = test_db.get_library_stats()
    assert stats["missing_track_count"] == 2

    # RAM should still be unmonitored
    artist = test_db.get_library_artist_by_name("Daft Punk")
    ram = test_db.get_library_album_by_title(artist["id"], "Random Access Memories")
    assert ram["monitored"] == 0


def test_discography_batch_monitors_each_requested_album(test_db: Database, mock_discovery, mock_enricher) -> None:
    batch_id = "batch-disco-1"
    req1 = _create_req(
        test_db,
        req_id="req-disco-1",
        artist="Daft Punk",
        title="Discovery",
        album="Discovery",
        foreign_id="deezer:album:302127",
        item_type="album",
        status=RequestStatus.PROCESSING,
        batch_id=batch_id,
        batch_kind="discography",
    )
    req2 = _create_req(
        test_db,
        req_id="req-disco-2",
        artist="Daft Punk",
        title="Random Access Memories",
        album="Random Access Memories",
        foreign_id="deezer:album:302128",
        item_type="album",
        status=RequestStatus.PROCESSING,
        batch_id=batch_id,
        batch_kind="discography",
    )

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("trackseerr.request_catalog.get_shared_discovery_client", lambda db: mock_discovery)
        mp.setattr("trackseerr.request_catalog.get_shared_enricher", lambda db: mock_enricher)
        counts = seed_pending_request_catalog(test_db, limit=50)

    assert counts.get("seeded") == 2

    # Artist ingested once (one library_artists row)
    artists = test_db.conn.execute("SELECT id, name, monitored FROM library_artists").fetchall()
    assert len(artists) == 1
    assert artists[0][1] == "Daft Punk"
    assert artists[0][2] == 1
    artist_id = artists[0][0]

    # Both albums monitored with all their tracks
    alb_discovery = test_db.get_library_album_by_title(artist_id, "Discovery")
    assert alb_discovery is not None
    assert alb_discovery["monitored"] == 1
    discovery_tracks = test_db.list_library_tracks(album_id=alb_discovery["id"])
    assert len(discovery_tracks) == 2
    assert all(t["monitored"] == 1 for t in discovery_tracks)

    alb_ram = test_db.get_library_album_by_title(artist_id, "Random Access Memories")
    assert alb_ram is not None
    assert alb_ram["monitored"] == 1
    ram_tracks = test_db.list_library_tracks(album_id=alb_ram["id"])
    assert len(ram_tracks) == 2
    assert all(t["monitored"] == 1 for t in ram_tracks)

    # missing_track_count equals the total tracks of both albums (2 + 2 = 4)
    stats = test_db.get_library_stats()
    assert stats["missing_track_count"] == 4

    # Both request rows seeded
    for req_id in (req1["id"], req2["id"]):
        row = test_db.conn.execute(
            "SELECT catalog_track_id, catalog_album_id, catalog_seeded_at, catalog_seed_status FROM music_requests WHERE id = ?",
            (req_id,),
        ).fetchone()
        assert row is not None
        assert row[3] == "seeded"
        assert row[2] is not None
        assert row[1] is not None
        assert row[0] is None


def test_discography_batch_album_outside_catalog_is_unmatched(test_db: Database, mock_discovery, mock_enricher) -> None:
    batch_id = "batch-disco-2"
    req_known = _create_req(
        test_db,
        req_id="req-known",
        artist="Daft Punk",
        title="Discovery",
        album="Discovery",
        foreign_id="deezer:album:302127",
        item_type="album",
        status=RequestStatus.PROCESSING,
        batch_id=batch_id,
        batch_kind="discography",
    )
    # Titleless album with unresolvable provider details stays unmatched (album requests with a title fall back to request metadata)
    req_unknown = _create_req(
        test_db,
        req_id="req-unknown",
        artist="Daft Punk",
        title="",
        album=None,
        foreign_id="deezer:album:99999999",
        item_type="album",
        status=RequestStatus.PROCESSING,
        batch_id=batch_id,
        batch_kind="discography",
    )

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("trackseerr.request_catalog.get_shared_discovery_client", lambda db: mock_discovery)
        mp.setattr("trackseerr.request_catalog.get_shared_enricher", lambda db: mock_enricher)
        counts = seed_pending_request_catalog(test_db, limit=50)

    assert counts.get("seeded") == 1
    assert counts.get("unmatched") == 1

    # Known one seeded
    row_known = test_db.conn.execute(
        "SELECT catalog_track_id, catalog_album_id, catalog_seeded_at, catalog_seed_status FROM music_requests WHERE id = ?",
        (req_known["id"],),
    ).fetchone()
    assert row_known is not None
    assert row_known[3] == "seeded"
    assert row_known[1] is not None

    # Unknown one unmatched
    row_unknown = test_db.conn.execute(
        "SELECT catalog_track_id, catalog_album_id, catalog_seeded_at, catalog_seed_status FROM music_requests WHERE id = ?",
        (req_unknown["id"],),
    ).fetchone()
    assert row_unknown is not None
    assert row_unknown[3] == "unmatched"
    assert row_unknown[1] is None

    # The artist's other albums stay unmonitored (RAM is known to discovery metadata, but wasn't requested)
    artist = test_db.get_library_artist_by_name("Daft Punk")
    assert artist is not None
    ram = test_db.get_library_album_by_title(artist["id"], "Random Access Memories")
    assert ram is not None
    assert ram["monitored"] == 0
    ram_tracks = test_db.list_library_tracks(album_id=ram["id"])
    assert all(t["monitored"] == 0 for t in ram_tracks)


def test_album_request_existing_unmonitored_artist(test_db: Database, mock_discovery, mock_enricher) -> None:
    # Pre-create artist and two albums with monitored=0
    test_db.upsert_library_artist(
        LibraryArtist(
            id="art-existing",
            name="Daft Punk",
            clean_name="daft punk",
            monitored=False,
            path="/music/Daft Punk",
        )
    )
    test_db.upsert_library_album(
        LibraryAlbum(
            id="alb-1",
            artist_id="art-existing",
            title="Discovery",
            clean_title="discovery",
            monitored=False,
            foreign_album_id="deezer:album:302127",
        )
    )
    test_db.upsert_library_album(
        LibraryAlbum(
            id="alb-2",
            artist_id="art-existing",
            title="Homework",
            clean_title="homework",
            monitored=False,
            foreign_album_id="deezer:album:99999",
        )
    )
    test_db.upsert_library_track(
        LibraryTrack(
            id="trk-1",
            artist_id="art-existing",
            album_id="alb-1",
            title="One More Time",
            clean_title="one more time",
            monitored=False,
        )
    )
    test_db.upsert_library_track(
        LibraryTrack(
            id="trk-2",
            artist_id="art-existing",
            album_id="alb-2",
            title="Da Funk",
            clean_title="da funk",
            monitored=False,
        )
    )

    req = _create_req(
        test_db,
        req_id="req-existing-art",
        artist="Daft Punk",
        title="Discovery",
        album="Discovery",
        foreign_id="deezer:album:302127",
        item_type="album",
    )
    result = seed_request_catalog(test_db, req, discovery_client=mock_discovery, enricher=mock_enricher)
    assert result == "seeded"

    # Artist must be monitored now
    assert test_db.get_library_artist("art-existing")["monitored"] == 1
    # Album 1 (Discovery) must be monitored and its track monitored
    assert test_db.get_library_album("alb-1")["monitored"] == 1
    assert test_db.get_library_track("trk-1")["monitored"] == 1
    # Album 2 (Homework) must still be UNMONITORED
    assert test_db.get_library_album("alb-2")["monitored"] == 0
    assert test_db.get_library_track("trk-2")["monitored"] == 0


def test_unmatched_track_records_unmatched(test_db: Database, mock_discovery, mock_enricher) -> None:
    req = _create_req(
        test_db,
        req_id="req-unmatched",
        artist="Daft Punk",
        title="Song That Does Not Exist",
        album="Discovery",
        foreign_id="deezer:track:99999999",
        item_type="track",
    )
    result = seed_request_catalog(test_db, req, discovery_client=mock_discovery, enricher=mock_enricher)
    assert result == "unmatched"

    row = test_db.conn.execute(
        "SELECT catalog_seed_status, catalog_seeded_at, catalog_track_id FROM music_requests WHERE id = ?",
        ("req-unmatched",),
    ).fetchone()
    assert row[0] == "unmatched"
    assert row[1] is not None
    assert row[2] is None


def test_unresolvable_artist_records_no_artist(test_db: Database, mock_discovery, mock_enricher) -> None:
    req = _create_req(
        test_db,
        req_id="req-no-artist",
        artist="Unresolvable Ghost Artist",
        title="Ghost Song",
        item_type="track",
    )
    result = seed_request_catalog(test_db, req, discovery_client=mock_discovery, enricher=mock_enricher)
    assert result == "no_artist"

    row = test_db.conn.execute(
        "SELECT catalog_seed_status, catalog_seeded_at FROM music_requests WHERE id = ?",
        ("req-no-artist",),
    ).fetchone()
    assert row[0] == "no_artist"
    assert row[1] is not None


def test_pending_request_not_seeded(test_db: Database, mock_discovery, mock_enricher) -> None:
    _create_req(
        test_db,
        req_id="req-pending",
        artist="Daft Punk",
        title="One More Time",
        status=RequestStatus.PENDING,
    )
    counts = seed_pending_request_catalog(test_db)
    assert counts == {}

    row = test_db.conn.execute(
        "SELECT catalog_seeded_at FROM music_requests WHERE id = ?",
        ("req-pending",),
    ).fetchone()
    assert row[0] is None


def test_seed_pending_honors_should_stop(test_db: Database, mock_discovery, mock_enricher) -> None:
    _create_req(
        test_db,
        req_id="req-stop-1",
        artist="Daft Punk",
        title="One More Time",
        foreign_id="deezer:track:3135553",
        status=RequestStatus.PROCESSING,
    )
    _create_req(
        test_db,
        req_id="req-stop-2",
        artist="Daft Punk",
        title="One More Time",
        foreign_id="deezer:track:3135553",
        status=RequestStatus.PROCESSING,
    )

    counts = seed_pending_request_catalog(test_db, should_stop=lambda: True)
    assert counts == {}

    rows = test_db.conn.execute(
        "SELECT catalog_seeded_at FROM music_requests WHERE id IN ('req-stop-1', 'req-stop-2')"
    ).fetchall()
    assert all(r[0] is None for r in rows)


def test_seed_pending_skips_already_seeded(test_db: Database, mock_discovery, mock_enricher) -> None:
    _create_req(
        test_db,
        req_id="req-skip-1",
        artist="Daft Punk",
        title="One More Time",
        foreign_id="deezer:track:3135553",
        status=RequestStatus.PROCESSING,
    )
    _create_req(
        test_db,
        req_id="req-skip-2",
        artist="Daft Punk",
        title="One More Time",
        foreign_id="deezer:track:3135553",
        status=RequestStatus.PROCESSING,
    )

    # Manually mark req-skip-1 as already seeded
    test_db.set_request_catalog("req-skip-1", status="seeded", track_id="trk-pre")

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("trackseerr.request_catalog.get_shared_discovery_client", lambda db: mock_discovery)
        mp.setattr("trackseerr.request_catalog.get_shared_enricher", lambda db: mock_enricher)
        counts = seed_pending_request_catalog(test_db)

    # Only req-skip-2 should have been seeded in this run
    assert counts.get("seeded") == 1
    row2 = test_db.conn.execute(
        "SELECT catalog_seed_status FROM music_requests WHERE id = ?", ("req-skip-2",)
    ).fetchone()
    assert row2[0] == "seeded"


def test_lidarr_mode_skipped(test_db: Database, mock_discovery, mock_enricher) -> None:
    test_db.update_media_management_settings({"library_mode": "lidarr"})
    req = _create_req(
        test_db,
        req_id="req-lidarr",
        artist="Daft Punk",
        title="One More Time",
        foreign_id="deezer:track:3135553",
        status=RequestStatus.PROCESSING,
    )
    result = seed_request_catalog(test_db, req, discovery_client=mock_discovery, enricher=mock_enricher)
    assert result == "skipped"

    row = test_db.conn.execute(
        "SELECT catalog_seed_status, catalog_seeded_at FROM music_requests WHERE id = ?",
        ("req-lidarr",),
    ).fetchone()
    assert row[0] == "skipped"
    assert row[1] is not None


def _seed_album_catalog(
    db: Database,
    *,
    artist_id: str,
    artist_name: str,
    album_id: str,
    album_title: str,
    track_titles: list[tuple[str, str]],
) -> None:
    db.upsert_library_artist({"id": artist_id, "name": artist_name, "monitored": False})
    db.upsert_library_album({
        "id": album_id,
        "artist_id": artist_id,
        "title": album_title,
        "album_type": "album",
        "monitored": False,
    })
    for idx, (tid, title) in enumerate(track_titles, start=1):
        db.upsert_library_track(
            LibraryTrack(
                id=tid,
                album_id=album_id,
                artist_id=artist_id,
                title=title,
                track_number=idx,
                disc_number=1,
                monitored=False,
            )
        )


def _assert_seeded_track(
    db: Database,
    req_id: str,
    *,
    expected_track_id: str,
    expected_album_id: str,
    expected_artist_id: str,
    unmonitored_siblings: list[str],
) -> None:
    row = db.conn.execute(
        "SELECT catalog_seed_status, catalog_track_id FROM music_requests WHERE id = ?",
        (req_id,),
    ).fetchone()
    assert row[0] == "seeded"
    assert row[1] == expected_track_id
    assert db.get_library_track(expected_track_id)["monitored"] is True
    assert db.get_library_album(expected_album_id)["monitored"] is True
    assert db.get_library_artist(expected_artist_id)["monitored"] is True
    for sib_id in unmonitored_siblings:
        assert db.get_library_track(sib_id)["monitored"] is False


def test_track_request_matches_feat_suffix(test_db: Database, mock_discovery, mock_enricher) -> None:
    _seed_album_catalog(
        test_db,
        artist_id="art-feat",
        artist_name="Sample Artist",
        album_id="alb-feat",
        album_title="Sample Album",
        track_titles=[("trk-funk", "Funk"), ("trk-other", "Other Track")],
    )
    req = _create_req(
        test_db,
        req_id="req-feat",
        artist="Sample Artist",
        title="Funk (feat. Shang-High)",
        album="Sample Album",
    )
    assert seed_request_catalog(test_db, req, discovery_client=mock_discovery, enricher=mock_enricher) == "seeded"
    _assert_seeded_track(
        test_db,
        "req-feat",
        expected_track_id="trk-funk",
        expected_album_id="alb-feat",
        expected_artist_id="art-feat",
        unmonitored_siblings=["trk-other"],
    )


def test_track_request_matches_ft_vs_feat(test_db: Database, mock_discovery, mock_enricher) -> None:
    _seed_album_catalog(
        test_db,
        artist_id="art-ft",
        artist_name="Night Artist",
        album_id="alb-ft",
        album_title="Night Album",
        track_titles=[("trk-dance", "Dance All Night (ft. Lily Fangz)"), ("trk-other", "Intro")],
    )
    req = _create_req(
        test_db,
        req_id="req-ft",
        artist="Night Artist",
        title="Dance All Night (feat. Lily Fangz)",
        album="Night Album",
    )
    assert seed_request_catalog(test_db, req, discovery_client=mock_discovery, enricher=mock_enricher) == "seeded"
    _assert_seeded_track(
        test_db,
        "req-ft",
        expected_track_id="trk-dance",
        expected_album_id="alb-ft",
        expected_artist_id="art-ft",
        unmonitored_siblings=["trk-other"],
    )


def test_track_request_matches_edit_suffix(test_db: Database, mock_discovery, mock_enricher) -> None:
    _seed_album_catalog(
        test_db,
        artist_id="art-edit",
        artist_name="Edit Artist",
        album_id="alb-edit",
        album_title="Edit Album",
        track_titles=[("trk-39", "39 Times (Confrontation)"), ("trk-other", "40 Times")],
    )
    req = _create_req(
        test_db,
        req_id="req-edit",
        artist="Edit Artist",
        title="39 Times (Confrontation) (Edit)",
        album="Edit Album",
    )
    assert seed_request_catalog(test_db, req, discovery_client=mock_discovery, enricher=mock_enricher) == "seeded"
    _assert_seeded_track(
        test_db,
        "req-edit",
        expected_track_id="trk-39",
        expected_album_id="alb-edit",
        expected_artist_id="art-edit",
        unmonitored_siblings=["trk-other"],
    )


def test_track_request_prefers_original_mix(test_db: Database, mock_discovery, mock_enricher) -> None:
    _seed_album_catalog(
        test_db,
        artist_id="art-orig",
        artist_name="Chaka Artist",
        album_id="alb-orig",
        album_title="Nobody Album",
        track_titles=[
            ("trk-orig", "Ain't Nobody (original mix)"),
            ("trk-ext", "Ain't Nobody (extended mix)"),
            ("trk-inst", "Ain't Nobody (extended instrumental mix)"),
        ],
    )
    req = _create_req(
        test_db,
        req_id="req-orig",
        artist="Chaka Artist",
        title="AIN'T NOBODY",
        album="Nobody Album",
    )
    assert seed_request_catalog(test_db, req, discovery_client=mock_discovery, enricher=mock_enricher) == "seeded"
    _assert_seeded_track(
        test_db,
        "req-orig",
        expected_track_id="trk-orig",
        expected_album_id="alb-orig",
        expected_artist_id="art-orig",
        unmonitored_siblings=["trk-ext", "trk-inst"],
    )


def test_track_request_single_version_accepted(test_db: Database, mock_discovery, mock_enricher) -> None:
    _seed_album_catalog(
        test_db,
        artist_id="art-single",
        artist_name="Love Artist",
        album_id="alb-single",
        album_title="Love Album",
        track_titles=[
            ("trk-ext", "I Don't Wanna Fall in Love (extended mix)"),
            ("trk-other", "Completely Different Song"),
        ],
    )
    req = _create_req(
        test_db,
        req_id="req-single",
        artist="Love Artist",
        title="I Don't Wanna Fall in Love",
        album="Love Album",
    )
    assert seed_request_catalog(test_db, req, discovery_client=mock_discovery, enricher=mock_enricher) == "seeded"
    _assert_seeded_track(
        test_db,
        "req-single",
        expected_track_id="trk-ext",
        expected_album_id="alb-single",
        expected_artist_id="art-single",
        unmonitored_siblings=["trk-other"],
    )


def test_track_request_ambiguous_mix_not_matched(test_db: Database, mock_discovery, mock_enricher) -> None:
    _seed_album_catalog(
        test_db,
        artist_id="art-ambig",
        artist_name="Kristine Artist",
        album_id="alb-ambig",
        album_title="Love Shy Album",
        track_titles=[
            ("trk-tuff", "Love Shy (Tuff Jam Classic vocal)"),
            ("trk-cut", "Love Shy (Cutfather & Joe 7)"),
        ],
    )
    req = _create_req(
        test_db,
        req_id="req-ambig",
        artist="Kristine Artist",
        title="Love Shy - Tuff Jam Vocal Mix",
        album="Love Shy Album",
    )
    assert seed_request_catalog(test_db, req, discovery_client=mock_discovery, enricher=mock_enricher) == "unmatched"
    row = test_db.conn.execute(
        "SELECT catalog_seed_status, catalog_track_id FROM music_requests WHERE id = ?",
        ("req-ambig",),
    ).fetchone()
    assert row[0] == "unmatched"
    assert row[1] is None
    assert test_db.get_library_track("trk-tuff")["monitored"] is False
    assert test_db.get_library_track("trk-cut")["monitored"] is False


def test_unmatched_request_retried_after_a_day(test_db: Database) -> None:
    _create_req(test_db, req_id="req-old-unmatched", artist="A", title="Song 1")
    _create_req(test_db, req_id="req-never-seeded", artist="A", title="Song 2")
    _create_req(test_db, req_id="req-old-seeded", artist="A", title="Song 3")

    stale_ts = (datetime.now(timezone.utc) - timedelta(hours=25)).isoformat()
    test_db.set_request_catalog("req-old-unmatched", status="unmatched")
    test_db.set_request_catalog("req-old-seeded", status="seeded", track_id="trk-1")
    test_db.conn.execute(
        "UPDATE music_requests SET catalog_seeded_at = ? WHERE id IN ('req-old-unmatched', 'req-old-seeded')",
        (stale_ts,),
    )
    test_db.conn.commit()

    due = test_db.list_requests_needing_catalog()
    due_ids = [r["id"] for r in due]
    assert due_ids == ["req-never-seeded", "req-old-unmatched"]


def test_unmatched_request_not_retried_within_a_day(test_db: Database) -> None:
    _create_req(test_db, req_id="req-recent-unmatched", artist="A", title="Song 1")
    test_db.set_request_catalog("req-recent-unmatched", status="unmatched")

    due = test_db.list_requests_needing_catalog()
    assert [r["id"] for r in due] == []


def test_delete_track_requeues_request(test_db: Database) -> None:
    test_db.upsert_library_artist(LibraryArtist(id="art-del", name="Artist", monitored=True))
    test_db.upsert_library_album(LibraryAlbum(id="alb-del", artist_id="art-del", title="Unknown Album"))
    test_db.upsert_library_track(
        LibraryTrack(id="trk-del", album_id="alb-del", artist_id="art-del", title="Song", track_number=1)
    )
    _create_req(test_db, req_id="req-del", artist="Artist", title="Song")
    test_db.set_request_catalog("req-del", status="seeded", track_id="trk-del", album_id="alb-del")
    assert [r["id"] for r in test_db.list_requests_needing_catalog()] == []

    assert test_db.delete_library_track("trk-del") is True

    due = test_db.list_requests_needing_catalog()
    assert [r["id"] for r in due] == ["req-del"]
    assert due[0]["catalog_track_id"] is None


def test_seed_playlist_track_request_without_album_matches_single_album(
    test_db: Database,
    mock_discovery: MagicMock,
    mock_enricher: MagicMock,
) -> None:
    test_db.upsert_library_artist(
        LibraryArtist(
            id="art-single",
            name="French Artist",
            foreign_artist_id="deezer:artist:900",
            monitored=True,
            monitor_option="none",
        )
    )
    test_db.upsert_library_album(
        LibraryAlbum(
            id="alb-single",
            artist_id="art-single",
            title="French Dip",
            foreign_album_id="deezer:album:9001",
            album_type="single",
            monitored=False,
        )
    )
    mock_discovery.get_album_details.side_effect = lambda album_id, force=False: (
        {
            "id": "deezer:album:9001",
            "title": "French Dip",
            "artist": "French Artist",
            "artist_id": "deezer:artist:900",
            "tracks": [
                {
                    "id": "deezer:track:90011",
                    "title": "French Dip",
                    "track_number": 1,
                    "disc_number": 1,
                    "duration_seconds": 180.0,
                },
                {
                    "id": "deezer:track:90012",
                    "title": "French Dip (Instrumental)",
                    "track_number": 2,
                    "disc_number": 1,
                    "duration_seconds": 180.0,
                },
            ],
        }
        if album_id == "deezer:album:9001"
        else None
    )

    req = _create_req(
        test_db,
        req_id="req-pl-single",
        artist="French Artist",
        title="French Dip",
        album=None,
        foreign_id=None,
        trigger="playlist",
    )
    res = seed_request_catalog(test_db, req, discovery_client=mock_discovery, enricher=mock_enricher)
    assert res == "seeded"

    row = test_db.conn.execute(
        "SELECT catalog_seed_status, catalog_track_id, catalog_album_id FROM music_requests WHERE id = ?",
        ("req-pl-single",),
    ).fetchone()
    assert row[0] == "seeded"
    assert row[2] == "alb-single"

    alb = test_db.get_library_album("alb-single")
    assert alb["monitored"] is True
    trk_main = test_db.get_library_track_by_foreign_id("deezer:track:90011", album_id="alb-single")
    trk_inst = test_db.get_library_track_by_foreign_id("deezer:track:90012", album_id="alb-single")
    assert trk_main is not None and trk_main["monitored"] is True
    assert trk_inst is not None and trk_inst["monitored"] is False


def test_seed_playlist_track_request_without_album_resolves_via_discovery_search(
    test_db: Database,
    mock_discovery: MagicMock,
    mock_enricher: MagicMock,
) -> None:
    mock_discovery.search.return_value = [
        {
            "id": "deezer:track:3135553",
            "title": "One More Time",
            "artist": "Daft Punk",
            "artist_discovery_id": "deezer:artist:27",
            "album": "Discovery",
            "album_discovery_id": "deezer:album:302127",
        }
    ]
    req = _create_req(
        test_db,
        req_id="req-pl-search",
        artist="Daft Punk",
        title="One More Time",
        album=None,
        foreign_id=None,
        trigger="playlist",
    )
    res = seed_request_catalog(test_db, req, discovery_client=mock_discovery, enricher=mock_enricher)
    assert res == "seeded"

    row = test_db.conn.execute(
        "SELECT catalog_seed_status, catalog_track_id, catalog_album_id FROM music_requests WHERE id = ?",
        ("req-pl-search",),
    ).fetchone()
    assert row[0] == "seeded"
    assert row[1] is not None
    assert row[2] is not None

    alb = test_db.get_library_album(row[2])
    assert alb["title"] == "Discovery"
    assert alb["monitored"] is True

    trk_one_more = test_db.get_library_track(row[1])
    assert trk_one_more["title"] == "One More Time"
    assert trk_one_more["monitored"] is True

    trk_aero = test_db.get_library_track_by_foreign_id("deezer:track:3135554", album_id=row[2])
    assert trk_aero is not None
    assert trk_aero["monitored"] is False


def test_item_matches_artist_shared_credit() -> None:
    from trackseerr.request_catalog import _item_matches_artist

    assert _item_matches_artist({"artist": "Angèle & Justice"}, "Justice", None) is True
    assert _item_matches_artist({"artist": "Angèle & Fcukers"}, "Justice", None) is False


def test_seed_playlist_track_request_shared_artist_credit_resolves_via_discovery_search(
    test_db: Database,
    mock_discovery: MagicMock,
    mock_enricher: MagicMock,
) -> None:
    mock_discovery.search.return_value = [
        {
            "id": "deezer:track:3135553",
            "title": "One More Time",
            "artist": "Daft Punk & Friend",
            "artist_discovery_id": "deezer:artist:27",
            "album": "Discovery",
            "album_discovery_id": "deezer:album:302127",
        }
    ]
    req = _create_req(
        test_db,
        req_id="req-pl-shared",
        artist="Daft Punk",
        title="One More Time",
        album=None,
        foreign_id=None,
        trigger="playlist",
    )
    res = seed_request_catalog(test_db, req, discovery_client=mock_discovery, enricher=mock_enricher)
    assert res == "seeded"


def test_seed_playlist_track_request_discovery_search_upserts_missing_album(
    test_db: Database,
    mock_discovery: MagicMock,
    mock_enricher: MagicMock,
) -> None:
    test_db.upsert_library_artist(
        LibraryArtist(
            id="art-missing-alb",
            name="Daft Punk",
            foreign_artist_id="deezer:artist:27",
            monitored=True,
            monitor_option="none",
        )
    )
    mock_discovery.search.return_value = [
        {
            "id": "deezer:track:3135553",
            "title": "One More Time",
            "artist": "Daft Punk",
            "artist_discovery_id": "deezer:artist:27",
            "album": "Discovery",
            "album_discovery_id": "deezer:album:302127",
        }
    ]
    req = _create_req(
        test_db,
        req_id="req-pl-upsert-alb",
        artist="Daft Punk",
        title="One More Time",
        album=None,
        foreign_id=None,
        trigger="playlist",
    )
    res = seed_request_catalog(test_db, req, discovery_client=mock_discovery, enricher=mock_enricher)
    assert res == "seeded"

    alb = test_db.get_library_album_by_foreign_id("deezer:album:302127")
    assert alb is not None
    assert alb["monitored"] is True

    trk_one_more = test_db.get_library_track_by_foreign_id("deezer:track:3135553", album_id=alb["id"])
    trk_aero = test_db.get_library_track_by_foreign_id("deezer:track:3135554", album_id=alb["id"])
    assert trk_one_more is not None and trk_one_more["monitored"] is True
    assert trk_aero is not None and trk_aero["monitored"] is False


def test_seed_playlist_track_request_album_with_remaster_suffix(
    test_db: Database,
    mock_discovery: MagicMock,
    mock_enricher: MagicMock,
) -> None:
    req = _create_req(
        test_db,
        req_id="req-remaster-trk",
        artist="Daft Punk",
        title="One More Time",
        album="Discovery (2006 Remaster)",
        foreign_id=None,
        trigger="playlist",
    )
    res = seed_request_catalog(test_db, req, discovery_client=mock_discovery, enricher=mock_enricher)
    assert res == "seeded"

    alb = test_db.get_library_album_by_foreign_id("deezer:album:302127")
    assert alb is not None
    assert alb["monitored"] is True
    trk = test_db.get_library_track_by_foreign_id("deezer:track:3135553", album_id=alb["id"])
    assert trk is not None and trk["monitored"] is True
    trk_aero = test_db.get_library_track_by_foreign_id("deezer:track:3135554", album_id=alb["id"])
    assert trk_aero is not None and trk_aero["monitored"] is False


def test_seed_album_request_with_deluxe_suffix(
    test_db: Database,
    mock_discovery: MagicMock,
    mock_enricher: MagicMock,
) -> None:
    req = _create_req(
        test_db,
        req_id="req-deluxe-alb",
        artist="Daft Punk",
        title="Random Access Memories (Deluxe Edition)",
        item_type="album",
        foreign_id=None,
    )
    res = seed_request_catalog(test_db, req, discovery_client=mock_discovery, enricher=mock_enricher)
    assert res == "seeded"

    alb = test_db.get_library_album_by_foreign_id("deezer:album:302128")
    assert alb is not None
    assert alb["monitored"] is True
    tracks = test_db.list_library_tracks(album_id=alb["id"])
    assert len(tracks) == 2
    assert all(t["monitored"] is True for t in tracks)


def test_seed_playlist_track_request_discovery_search_ignores_wrong_artist(
    test_db: Database,
    mock_discovery: MagicMock,
    mock_enricher: MagicMock,
) -> None:
    mock_discovery.search.return_value = [
        {
            "id": "deezer:track:999999",
            "title": "One More Time",
            "artist": "Wrong Cover Band",
            "artist_discovery_id": "deezer:artist:999",
            "album": "Covers",
            "album_discovery_id": "deezer:album:999",
        }
    ]
    req = _create_req(
        test_db,
        req_id="req-pl-wrong-artist",
        artist="Daft Punk",
        title="One More Time",
        album=None,
        foreign_id=None,
        trigger="playlist",
    )
    res = seed_request_catalog(test_db, req, discovery_client=mock_discovery, enricher=mock_enricher)
    assert res == "unmatched"

    row = test_db.conn.execute(
        "SELECT catalog_seed_status, catalog_track_id, catalog_album_id FROM music_requests WHERE id = ?",
        ("req-pl-wrong-artist",),
    ).fetchone()
    assert row[0] == "unmatched"
    assert row[1] is None
    assert row[2] is None


def test_seed_playlist_track_request_discovery_search_handles_upstream_error(
    test_db: Database,
    mock_discovery: MagicMock,
    mock_enricher: MagicMock,
) -> None:
    mock_discovery.search.side_effect = DiscoveryUpstreamError("Upstream unavailable")
    req = _create_req(
        test_db,
        req_id="req-pl-upstream-err",
        artist="Daft Punk",
        title="One More Time",
        album=None,
        foreign_id=None,
        trigger="playlist",
    )
    res = seed_request_catalog(test_db, req, discovery_client=mock_discovery, enricher=mock_enricher)
    assert res == "unmatched"

    row = test_db.conn.execute(
        "SELECT catalog_seed_status FROM music_requests WHERE id = ?",
        ("req-pl-upstream-err",),
    ).fetchone()
    assert row[0] == "unmatched"


def test_seed_track_request_skips_discovery_search_when_owned_under_related_artist(
    test_db: Database,
    mock_discovery: MagicMock,
    mock_enricher: MagicMock,
) -> None:
    test_db.upsert_library_artist(
        {
            "id": "art-elvis",
            "name": "Elvis Costello",
            "clean_name": "elvis costello",
            "monitored": True,
        }
    )
    test_db.upsert_library_artist(
        {
            "id": "art-attractions",
            "name": "Elvis Costello & The Attractions",
            "clean_name": "elvis costello the attractions",
            "monitored": False,
        }
    )
    test_db.upsert_library_album(
        {
            "id": "alb-elvis",
            "artist_id": "art-elvis",
            "title": "This Year's Model",
            "clean_title": "this years model",
            "monitored": True,
        }
    )
    test_db.upsert_library_track(
        {
            "id": "trk-hand-in-hand",
            "album_id": "alb-elvis",
            "artist_id": "art-elvis",
            "title": "Hand In Hand",
            "clean_title": "hand in hand",
            "track_number": 1,
            "monitored": True,
        }
    )
    test_db.upsert_library_file(
        {
            "id": "file-hand-in-hand",
            "track_id": "trk-hand-in-hand",
            "album_id": "alb-elvis",
            "artist_id": "art-elvis",
            "path": "/music/Elvis Costello/This Year's Model/01 Hand In Hand.flac",
            "size": 1000,
        }
    )

    req = _create_req(
        test_db,
        req_id="req-related-owned",
        artist="Elvis Costello & The Attractions",
        title="Hand In Hand",
        album=None,
        foreign_id=None,
    )
    res = seed_request_catalog(
        test_db,
        req,
        discovery_client=mock_discovery,
        enricher=mock_enricher,
    )
    assert res == "seeded"
    mock_discovery.search.assert_not_called()

    row = test_db.conn.execute(
        "SELECT catalog_seed_status, catalog_track_id, catalog_album_id FROM music_requests WHERE id = ?",
        ("req-related-owned",),
    ).fetchone()
    assert row[0] == "seeded"
    assert row[1] == "trk-hand-in-hand"
    assert row[2] == "alb-elvis"


def test_discovery_search_retries_with_core_title(
    test_db: Database,
    mock_discovery: MagicMock,
    mock_enricher: MagicMock,
) -> None:
    def _search_side_effect(query: str, **_kwargs: object) -> list[dict[str, str]]:
        if "Bonus Track" in query:
            return []
        return [
            {
                "id": "deezer:track:3135553",
                "title": "One More Time",
                "artist": "Daft Punk",
                "artist_discovery_id": "deezer:artist:27",
                "album": "Discovery",
                "album_discovery_id": "deezer:album:302127",
            }
        ]

    mock_discovery.search.side_effect = _search_side_effect
    req = _create_req(
        test_db,
        req_id="req-pl-retry-core",
        artist="Daft Punk",
        title="One More Time - Bonus Track",
        album=None,
        foreign_id=None,
        trigger="playlist",
    )
    res = seed_request_catalog(test_db, req, discovery_client=mock_discovery, enricher=mock_enricher)
    assert res == "seeded"
    assert mock_discovery.search.call_count == 2
    assert mock_discovery.search.call_args_list[1].args[0] == "Daft Punk One More Time"

    row = test_db.conn.execute(
        "SELECT catalog_seed_status, catalog_track_id, catalog_album_id FROM music_requests WHERE id = ?",
        ("req-pl-retry-core",),
    ).fetchone()
    assert row[0] == "seeded"
    assert row[1] is not None
    assert row[2] is not None

    trk = test_db.get_library_track(row[1])
    assert trk["title"] == "One More Time"
    assert trk["monitored"] is True


def test_discovery_search_single_query_when_title_has_no_suffix(
    test_db: Database,
    mock_discovery: MagicMock,
    mock_enricher: MagicMock,
) -> None:
    mock_discovery.search.return_value = []
    req = _create_req(
        test_db,
        req_id="req-pl-single-query",
        artist="Daft Punk",
        title="One More Time",
        album=None,
        foreign_id=None,
        trigger="playlist",
    )
    res = seed_request_catalog(test_db, req, discovery_client=mock_discovery, enricher=mock_enricher)
    assert res == "unmatched"
    assert mock_discovery.search.call_count == 1


def test_discovery_search_upstream_error_does_not_retry(
    test_db: Database,
    mock_discovery: MagicMock,
    mock_enricher: MagicMock,
) -> None:
    import requests

    mock_discovery.search.side_effect = requests.RequestException("upstream error")
    req = _create_req(
        test_db,
        req_id="req-pl-upstream-err",
        artist="Daft Punk",
        title="One More Time - Bonus Track",
        album=None,
        foreign_id=None,
        trigger="playlist",
    )
    res = seed_request_catalog(test_db, req, discovery_client=mock_discovery, enricher=mock_enricher)
    assert res == "unmatched"
    assert mock_discovery.search.call_count == 1


def test_discovery_search_tries_found_deluxe_edition(
    test_db: Database,
    mock_discovery: MagicMock,
    mock_enricher: MagicMock,
) -> None:
    test_db.upsert_library_artist(
        LibraryArtist(
            id="art-deluxe",
            name="Artist",
            foreign_artist_id="mbid-art-1",
            monitored=True,
            monitor_option="none",
        )
    )
    test_db.upsert_library_album(
        LibraryAlbum(
            id="alb-std",
            artist_id="art-deluxe",
            title="Album",
            foreign_album_id="mbid-std",
            album_type="album",
            monitored=False,
        )
    )
    test_db.upsert_library_track(
        LibraryTrack(
            id="trk-std-a",
            album_id="alb-std",
            artist_id="art-deluxe",
            title="A",
            track_number=1,
            disc_number=1,
            monitored=False,
        )
    )
    test_db.upsert_library_track(
        LibraryTrack(
            id="trk-std-b",
            album_id="alb-std",
            artist_id="art-deluxe",
            title="B",
            track_number=2,
            disc_number=1,
            monitored=False,
        )
    )

    mock_discovery.search.return_value = [
        {
            "id": "deezer:track:9991",
            "title": "Bonus Song (Bonus Track)",
            "artist": "Artist",
            "album": "Album (Deluxe)",
            "album_discovery_id": "deezer:album:999",
        }
    ]
    mock_discovery.get_album_details.side_effect = lambda album_id, force=False: (
        {
            "id": "deezer:album:999",
            "title": "Album (Deluxe)",
            "artist": "Artist",
            "tracks": [
                {"id": "deezer:track:999a", "title": "A", "track_number": 1, "disc_number": 1},
                {"id": "deezer:track:999b", "title": "B", "track_number": 2, "disc_number": 1},
                {
                    "id": "deezer:track:9991",
                    "title": "Bonus Song (Bonus Track)",
                    "track_number": 3,
                    "disc_number": 1,
                },
            ],
        }
        if album_id == "deezer:album:999"
        else None
    )

    req = _create_req(
        test_db,
        req_id="req-deluxe-bonus",
        artist="Artist",
        title="Bonus Song - Bonus Track",
        album=None,
        foreign_id=None,
        trigger="playlist",
    )
    res = seed_request_catalog(test_db, req, discovery_client=mock_discovery, enricher=mock_enricher)
    assert res == "seeded"

    row = test_db.conn.execute(
        "SELECT catalog_seed_status, catalog_track_id, catalog_album_id FROM music_requests WHERE id = ?",
        ("req-deluxe-bonus",),
    ).fetchone()
    assert row[0] == "seeded"
    assert row[2] != "alb-std"

    deluxe_alb = test_db.get_library_album(row[2])
    assert deluxe_alb is not None
    assert deluxe_alb["foreign_album_id"] == "deezer:album:999"
    assert deluxe_alb["monitored"] is True

    seeded_trk = test_db.get_library_track(row[1])
    assert seeded_trk is not None
    assert seeded_trk["monitored"] is True

    std_tracks = test_db.list_library_tracks(album_id="alb-std")
    assert len(std_tracks) == 2


def test_discovery_search_fills_thin_same_edition_album(
    test_db: Database,
    mock_discovery: MagicMock,
    mock_enricher: MagicMock,
) -> None:
    test_db.upsert_library_artist(
        LibraryArtist(
            id="art-strait",
            name="George Strait",
            foreign_artist_id="mbid-strait",
            monitored=True,
            monitor_option="none",
        )
    )
    test_db.upsert_library_album(
        LibraryAlbum(
            id="alb-pure-country",
            artist_id="art-strait",
            title="Pure Country",
            foreign_album_id=None,
            album_type="album",
            monitored=False,
        )
    )
    test_db.upsert_library_track(
        LibraryTrack(
            id="trk-thin-1",
            album_id="alb-pure-country",
            artist_id="art-strait",
            title="Heartland",
            track_number=1,
            disc_number=1,
            monitored=False,
        )
    )

    mock_discovery.search.return_value = [
        {
            "id": "deezer:track:6391301",
            "title": "Baby Your Baby",
            "artist": "George Strait",
            "album": "Pure Country",
            "album_discovery_id": "deezer:album:639130",
        }
    ]
    mock_discovery.get_album_details.side_effect = lambda album_id, force=False: (
        {
            "id": "deezer:album:639130",
            "title": "Pure Country",
            "artist": "George Strait",
            "tracks": [
                {"id": "deezer:track:6391300", "title": "Heartland", "track_number": 1, "disc_number": 1},
                {"id": "deezer:track:6391301", "title": "Baby Your Baby", "track_number": 2, "disc_number": 1},
                {"id": "deezer:track:6391302", "title": "I Cross My Heart", "track_number": 3, "disc_number": 1},
            ],
        }
        if album_id == "deezer:album:639130"
        else None
    )

    req = _create_req(
        test_db,
        req_id="req-pure-country",
        artist="George Strait",
        title='Baby Your Baby - From "Pure Country" Soundtrack',
        album=None,
        foreign_id=None,
        trigger="playlist",
    )
    res = seed_request_catalog(test_db, req, discovery_client=mock_discovery, enricher=mock_enricher)
    assert res == "seeded"

    row = test_db.conn.execute(
        "SELECT catalog_seed_status, catalog_track_id, catalog_album_id FROM music_requests WHERE id = ?",
        ("req-pure-country",),
    ).fetchone()
    assert row[0] == "seeded"
    assert row[2] == "alb-pure-country"

    alb = test_db.get_library_album("alb-pure-country")
    assert alb is not None
    assert alb["monitored"] is True

    tracks = test_db.list_library_tracks(album_id="alb-pure-country")
    assert len(tracks) >= 3
    seeded_trk = test_db.get_library_track(row[1])
    assert seeded_trk is not None
    assert seeded_trk["title"] == "Baby Your Baby"
    assert seeded_trk["monitored"] is True


def test_discovery_search_matches_unicode_fraction_title(
    test_db: Database,
    mock_discovery: MagicMock,
    mock_enricher: MagicMock,
) -> None:
    test_db.upsert_library_artist(
        LibraryArtist(
            id="art-frac",
            name="Fraction Artist",
            foreign_artist_id="mbid-frac",
            monitored=True,
            monitor_option="none",
        )
    )
    test_db.upsert_library_album(
        LibraryAlbum(
            id="alb-frac",
            artist_id="art-frac",
            title="Fraction Album",
            foreign_album_id="mbid-alb-frac",
            album_type="album",
            monitored=False,
        )
    )
    test_db.upsert_library_track(
        LibraryTrack(
            id="trk-frac-1",
            album_id="alb-frac",
            artist_id="art-frac",
            title="War at 33⅓",
            track_number=1,
            disc_number=1,
            monitored=False,
        )
    )

    mock_discovery.search.return_value = [
        {
            "id": "deezer:track:7771",
            "title": "War At 33 1/3",
            "artist": "Fraction Artist",
            "album": "Fraction Album",
            "album_discovery_id": "deezer:album:777",
        }
    ]

    req = _create_req(
        test_db,
        req_id="req-frac",
        artist="Fraction Artist",
        title="War At 33 1/3",
        album=None,
        foreign_id=None,
        trigger="playlist",
    )
    res = seed_request_catalog(test_db, req, discovery_client=mock_discovery, enricher=mock_enricher)
    assert res == "seeded"

    row = test_db.conn.execute(
        "SELECT catalog_seed_status, catalog_track_id, catalog_album_id FROM music_requests WHERE id = ?",
        ("req-frac",),
    ).fetchone()
    assert row[0] == "seeded"
    assert row[1] == "trk-frac-1"
    assert row[2] == "alb-frac"

    tracks = test_db.list_library_tracks(album_id="alb-frac")
    assert len(tracks) == 1
    assert tracks[0]["monitored"] is True


def test_album_track_match_rejects_remix_for_original() -> None:
    """_match_album_track must not match an original track to a remix request in strict mode."""
    tracks = [{"id": "1", "title": "The Recipe (Bonus Track)"}]
    assert _match_album_track(tracks, "The Recipe (Black Hippy Remix) - Bonus Track", strict_version=True) is None


def test_album_track_match_specific_remix_rejects_original_in_named_album() -> None:
    """_match_album_track must not match an original track to a specific remix request in default mode."""
    tracks = [{"id": "1", "title": "The Recipe (Bonus Track)"}]
    assert _match_album_track(tracks, "The Recipe (Black Hippy Remix) - Bonus Track") is None


def test_album_track_match_specific_remix_found_in_named_album() -> None:
    """_match_album_track picks the matching remix when both original and remix exist in default mode."""
    tracks = [
        {"id": "1", "title": "The Recipe (Bonus Track)"},
        {"id": "2", "title": "The Recipe (Black Hippy Remix)"},
    ]
    matched = _match_album_track(tracks, "The Recipe (Black Hippy Remix) - Bonus Track")
    assert matched is not None
    assert matched["id"] == "2"


def test_album_track_match_rejects_other_edit() -> None:
    """_match_album_track must not match a different edit/version in strict mode."""
    tracks = [{"id": "1", "title": "Kaleid (7'' Version)"}]
    assert _match_album_track(tracks, "Kaleid - 2006 Remaster", strict_version=True) is None


def test_album_track_match_lone_version_accepted_when_not_strict() -> None:
    """Named-album policy: a lone available version is accepted when strict_version is False."""
    tracks = [{"id": "1", "title": "Kaleid (7'' Version)"}]
    matched = _match_album_track(tracks, "Kaleid - 2006 Remaster")
    assert matched is not None
    assert matched["id"] == "1"


def test_album_track_match_picks_same_version_among_edits() -> None:
    """_match_album_track picks the matching version among multiple edits."""
    tracks = [
        {"id": "1", "title": "Kaleid (7'' Version)"},
        {"id": "2", "title": "Kaleid (2006 Remaster)"},
    ]
    matched = _match_album_track(tracks, "Kaleid - 2006 Remaster", strict_version=True)
    assert matched is not None
    assert matched["id"] == "2"


def test_album_track_match_accepts_bracket_vs_dash_mix() -> None:
    """_match_album_track matches identical mix qualifiers across bracket vs dash."""
    tracks = [{"id": "1", "title": "Love Shy (Tuff Jam Vocal Mix)"}]
    for strict in (False, True):
        matched = _match_album_track(tracks, "Love Shy - Tuff Jam Vocal Mix", strict_version=strict)
        assert matched is not None
        assert matched["id"] == "1"


def test_album_track_match_accepts_edit_noise() -> None:
    """_match_album_track matches when only noise like 'Edit' differs in punctuation."""
    tracks = [{"id": "1", "title": "All I Want Is The Bass (Edit)"}]
    for strict in (False, True):
        matched = _match_album_track(tracks, "All I Want Is The Bass - Edit", strict_version=strict)
        assert matched is not None
        assert matched["id"] == "1"


def test_item_title_rejects_original_for_remix_request() -> None:
    """_item_matches_title rejects original vs remix, but accepts matching qualifiers."""
    assert _item_matches_title("The Recipe (Bonus Track)", "The Recipe (Black Hippy Remix) - Bonus Track") is False
    assert _item_matches_title("The Recipe (Bonus Track)", "The Recipe - Bonus Track") is True


def test_discovery_search_rejects_mismatched_version_on_found_edition(
    test_db: Database,
    mock_discovery: MagicMock,
    mock_enricher: MagicMock,
) -> None:
    """Discovery search must not resolve a remix request onto an original/bonus track."""
    test_db.upsert_library_artist(
        LibraryArtist(
            id="art-deluxe-remix",
            name="Artist",
            foreign_artist_id="mbid-art-1",
            monitored=True,
            monitor_option="none",
        )
    )
    test_db.upsert_library_album(
        LibraryAlbum(
            id="alb-std-remix",
            artist_id="art-deluxe-remix",
            title="Album",
            foreign_album_id="mbid-std",
            album_type="album",
            monitored=False,
        )
    )
    test_db.upsert_library_track(
        LibraryTrack(
            id="trk-std-a",
            album_id="alb-std-remix",
            artist_id="art-deluxe-remix",
            title="A",
            track_number=1,
            disc_number=1,
            monitored=False,
        )
    )

    mock_discovery.search.return_value = [
        {
            "id": "deezer:track:9991",
            "title": "Bonus Song (Bonus Track)",
            "artist": "Artist",
            "album": "Album (Deluxe)",
            "album_discovery_id": "deezer:album:999",
        }
    ]
    mock_discovery.get_album_details.side_effect = lambda album_id, force=False: (
        {
            "id": "deezer:album:999",
            "title": "Album (Deluxe)",
            "artist": "Artist",
            "tracks": [
                {"id": "deezer:track:999a", "title": "A", "track_number": 1, "disc_number": 1},
                {
                    "id": "deezer:track:9991",
                    "title": "Bonus Song (Bonus Track)",
                    "track_number": 2,
                    "disc_number": 1,
                },
            ],
        }
        if album_id == "deezer:album:999"
        else None
    )

    req = _create_req(
        test_db,
        req_id="req-deluxe-remix",
        artist="Artist",
        title="Bonus Song (Big Remix) - Bonus Track",
        album=None,
        foreign_id=None,
        trigger="playlist",
    )
    res = seed_request_catalog(test_db, req, discovery_client=mock_discovery, enricher=mock_enricher)
    assert res == "unmatched"
    assert all(not t["monitored"] for t in test_db.list_library_tracks())


def test_find_album_prefers_requested_artist_title_over_foreign_id_elsewhere(test_db: Database) -> None:
    """When foreign_id matches an album under another artist, prefer the requested artist's title match."""
    collab_artist = test_db.upsert_library_artist(
        LibraryArtist(
            id="art-collab",
            name="Weiss (UK), Purple Disco Machine",
            foreign_artist_id="deezer:artist:collab",
            monitored=False,
        )
    )
    collab_album = test_db.upsert_library_album(
        LibraryAlbum(
            id="e49b0f11",
            artist_id=collab_artist["id"],
            title="Cosmic Stardust Disco",
            foreign_album_id="deezer:album:1134772941",
            monitored=False,
        )
    )
    requested_artist = test_db.upsert_library_artist(
        LibraryArtist(
            id="art-pdm",
            name="Purple Disco Machine",
            foreign_artist_id="deezer:artist:pdm",
            monitored=True,
        )
    )
    own_album = test_db.upsert_library_album(
        LibraryAlbum(
            id="0f7ecc4c",
            artist_id=requested_artist["id"],
            title="Cosmic Stardust Disco",
            foreign_album_id=None,
            monitored=False,
        )
    )

    found = _find_album(
        test_db,
        requested_artist["id"],
        "Cosmic Stardust Disco",
        foreign_id="deezer:album:1134772941",
    )
    assert found is not None
    assert found["id"] == own_album["id"]
    assert found["id"] != collab_album["id"]

    # When the requested artist has no matching title, _find_album must NOT fall back to another artist's album
    fallback = _find_album(
        test_db,
        requested_artist["id"],
        "Nonexistent Album Title",
        foreign_id="deezer:album:1134772941",
    )
    assert fallback is None


def test_find_album_foreign_id_same_artist_wins(test_db: Database) -> None:
    """When foreign_id matches an album belonging to the requested artist, return it immediately."""
    requested_artist = test_db.upsert_library_artist(
        LibraryArtist(
            id="art-pdm",
            name="Purple Disco Machine",
            foreign_artist_id="deezer:artist:pdm",
            monitored=True,
        )
    )
    fid_album = test_db.upsert_library_album(
        LibraryAlbum(
            id="alb-fid",
            artist_id=requested_artist["id"],
            title="Cosmic Stardust Disco (Deluxe)",
            foreign_album_id="deezer:album:1134772941",
            monitored=False,
        )
    )
    test_db.upsert_library_album(
        LibraryAlbum(
            id="alb-title",
            artist_id=requested_artist["id"],
            title="Cosmic Stardust Disco",
            foreign_album_id=None,
            monitored=False,
        )
    )

    found = _find_album(
        test_db,
        requested_artist["id"],
        "Cosmic Stardust Disco",
        foreign_id="deezer:album:1134772941",
    )
    assert found is not None
    assert found["id"] == fid_album["id"]


def test_bug3_seed_album_request_creates_hydrates_and_monitors_missing_album(
    test_db: Database,
    mock_discovery: MagicMock,
    mock_enricher: MagicMock,
) -> None:
    """BUG-3: Seeding an album request for an existing artist whose catalog lacks the album creates, hydrates, and monitors it."""
    test_db.upsert_library_artist(
        LibraryArtist(
            id="art-existing",
            name="Daft Punk",
            clean_name="daft punk",
            monitored=True,
            path="/music/Daft Punk",
        )
    )
    test_db.upsert_library_album(
        LibraryAlbum(
            id="alb-homework",
            artist_id="art-existing",
            title="Homework",
            clean_title="homework",
            monitored=False,
            foreign_album_id="deezer:album:99999",
        )
    )

    req = _create_req(
        test_db,
        req_id="req-bug3-album",
        artist="Daft Punk",
        title="Discovery",
        album="Discovery",
        foreign_id="deezer:album:302127",
        item_type="album",
    )
    result = seed_request_catalog(test_db, req, discovery_client=mock_discovery, enricher=mock_enricher)
    assert result == "seeded"

    row = test_db.conn.execute(
        "SELECT catalog_seed_status, catalog_album_id FROM music_requests WHERE id = ?",
        ("req-bug3-album",),
    ).fetchone()
    assert row is not None
    assert row[0] == "seeded"
    assert row[1] is not None

    created_alb = test_db.get_library_album(row[1])
    assert created_alb is not None
    assert created_alb["artist_id"] == "art-existing"
    assert created_alb["title"] == "Discovery"
    assert created_alb["foreign_album_id"] == "deezer:album:302127"
    assert created_alb["monitored"] is True

    tracks = test_db.list_library_tracks(album_id=created_alb["id"])
    assert len(tracks) == 2
    assert all(t["monitored"] is True for t in tracks)

    # Sibling unrequested album stays unmonitored
    homework = test_db.get_library_album("alb-homework")
    assert homework is not None
    assert homework["monitored"] is False


def test_bug11_foreign_id_store_filters_by_artist_id(test_db: Database) -> None:
    """BUG-11: Optional artist_id filter on foreign-id lookups isolates the requested artist from collab rows."""
    test_db.upsert_library_artist(LibraryArtist(id="art-collab", name="Weiss (UK), Purple Disco Machine", monitored=False))
    test_db.upsert_library_artist(LibraryArtist(id="art-pdm", name="Purple Disco Machine", monitored=True))
    test_db.upsert_library_album(
        LibraryAlbum(
            id="alb-collab",
            artist_id="art-collab",
            title="Cosmic Stardust Disco",
            foreign_album_id="deezer:album:1134772941",
            monitored=False,
        )
    )
    test_db.upsert_library_album(
        LibraryAlbum(
            id="alb-pdm",
            artist_id="art-pdm",
            title="Cosmic Stardust Disco",
            foreign_album_id="deezer:album:1134772941",
            monitored=False,
        )
    )
    test_db.upsert_library_track(
        LibraryTrack(
            id="trk-collab",
            album_id="alb-collab",
            artist_id="art-collab",
            title="Hypnotized",
            foreign_track_id="deezer:track:777",
            monitored=False,
        )
    )
    test_db.upsert_library_track(
        LibraryTrack(
            id="trk-pdm",
            album_id="alb-pdm",
            artist_id="art-pdm",
            title="Hypnotized",
            foreign_track_id="deezer:track:777",
            monitored=False,
        )
    )

    alb = test_db.get_library_album_by_foreign_id("deezer:album:1134772941", artist_id="art-pdm")
    assert alb is not None
    assert alb["id"] == "alb-pdm"

    trk = test_db.get_library_track_by_foreign_id("deezer:track:777", artist_id="art-pdm")
    assert trk is not None
    assert trk["id"] == "trk-pdm"


def test_bug11_resolve_on_found_edition_and_find_track_prefer_own_artist(
    test_db: Database,
    mock_discovery: MagicMock,
) -> None:
    """BUG-11: _resolve_on_found_edition and _find_track prefer the requested artist before falling back elsewhere."""
    from trackseerr.request_catalog import _find_track, _resolve_on_found_edition

    test_db.upsert_library_artist(LibraryArtist(id="art-collab", name="Weiss (UK), Purple Disco Machine", monitored=False))
    test_db.upsert_library_artist(LibraryArtist(id="art-pdm", name="Purple Disco Machine", monitored=True))

    test_db.upsert_library_album(
        LibraryAlbum(
            id="alb-collab-dlx",
            artist_id="art-collab",
            title="Cosmic Stardust Disco (Deluxe)",
            foreign_album_id="deezer:album:ed999",
            monitored=False,
        )
    )
    test_db.upsert_library_track(
        LibraryTrack(
            id="trk-collab-only",
            album_id="alb-collab-dlx",
            artist_id="art-collab",
            title="Hypnotized",
            foreign_track_id="deezer:track:777",
            monitored=False,
        )
    )

    pdm_base = test_db.upsert_library_album(
        LibraryAlbum(
            id="alb-pdm-std",
            artist_id="art-pdm",
            title="Cosmic Stardust Disco",
            foreign_album_id="deezer:album:std1",
            monitored=False,
        )
    )
    test_db.upsert_library_track(
        LibraryTrack(
            id="trk-pdm-own",
            album_id="alb-pdm-std",
            artist_id="art-pdm",
            title="Hypnotized",
            foreign_track_id=None,
            monitored=False,
        )
    )

    mock_discovery.get_track_details.return_value = None
    mock_discovery.get_album_details.side_effect = lambda album_id, force=False: (
        {
            "id": "deezer:album:ed999",
            "title": "Cosmic Stardust Disco (Deluxe)",
            "tracks": [{"id": "deezer:track:888", "title": "Bonus Disco", "track_number": 1, "disc_number": 1}],
        }
        if album_id == "deezer:album:ed999"
        else None
    )

    # _find_track prefers own artist's title match over collab artist's foreign_track_id hit
    req_own = {"artist": "Purple Disco Machine", "title": "Hypnotized", "foreign_id": "deezer:track:777"}
    found_own = _find_track(test_db, req_own, "art-pdm", mock_discovery, allow_discovery_search=False)
    assert found_own is not None
    assert found_own["id"] == "trk-pdm-own"

    # When own artist has no matching track at all, _find_track must NOT fall back to another artist's track
    req_fallback = {"artist": "Purple Disco Machine", "title": "Nonexistent Track", "foreign_id": "deezer:track:777"}
    found_fallback = _find_track(test_db, req_fallback, "art-pdm", mock_discovery, allow_discovery_search=False)
    assert found_fallback is None

    # _resolve_on_found_edition must create/use requested artist's edition rather than collab's album
    cand = {
        "id": "deezer:track:888",
        "title": "Bonus Disco",
        "album": "Cosmic Stardust Disco (Deluxe)",
        "album_discovery_id": "deezer:album:ed999",
    }
    resolved = _resolve_on_found_edition(test_db, mock_discovery, "art-pdm", pdm_base, cand, "Bonus Disco")
    assert resolved is not None
    assert resolved["artist_id"] == "art-pdm"
    assert resolved["album_id"] != "alb-collab-dlx"


def test_nit1_monitoring_album_monitors_unmonitored_artist_without_cascade(test_db: Database, tmp_path: Path) -> None:
    """NIT-1: Monitoring an album (single or bulk) also monitors its unmonitored parent artist without child cascade."""
    from fastapi.testclient import TestClient

    from trackseerr.api.app import create_app
    from trackseerr.api.dependencies import get_config, get_db, get_lidarr_client, require_admin
    from trackseerr.config import Config

    test_db.upsert_library_artist(LibraryArtist(id="art-nit1", name="Justice", monitored=False))
    test_db.upsert_library_album(LibraryAlbum(id="alb-cross", artist_id="art-nit1", title="Cross", monitored=False))
    test_db.upsert_library_album(LibraryAlbum(id="alb-avd", artist_id="art-nit1", title="AVD", monitored=False))
    test_db.upsert_library_track(
        LibraryTrack(id="trk-cross-1", album_id="alb-cross", artist_id="art-nit1", title="Genesis", monitored=False)
    )

    cfg = Config(plex_url="http://127.0.0.1:32400", plex_token="t", data_dir=str(tmp_path))
    app = create_app(db=test_db, config=cfg)
    app.dependency_overrides[get_db] = lambda: test_db
    app.dependency_overrides[get_config] = lambda: cfg
    app.dependency_overrides[get_lidarr_client] = lambda: None
    app.dependency_overrides[require_admin] = lambda: {"id": "user-1", "username": "testuser", "is_admin": True}
    client = TestClient(app)

    resp = client.put("/api/library/albums/alb-cross/monitored", json={"monitored": True, "cascade_tracks": True})
    assert resp.status_code == 200
    assert test_db.get_library_artist("art-nit1")["monitored"] is True
    assert test_db.get_library_album("alb-cross")["monitored"] is True
    assert test_db.get_library_album("alb-avd")["monitored"] is False

    # Bulk-monitoring an album on another unmonitored artist also monitors its parent artist without cascading siblings
    test_db.upsert_library_artist(LibraryArtist(id="art-nit1-b", name="Air", monitored=False))
    test_db.upsert_library_album(LibraryAlbum(id="alb-moon", artist_id="art-nit1-b", title="Moon Safari", monitored=False))
    test_db.upsert_library_album(LibraryAlbum(id="alb-10k", artist_id="art-nit1-b", title="10 000 Hz Legend", monitored=False))
    test_db.upsert_library_track(
        LibraryTrack(id="trk-moon-1", album_id="alb-moon", artist_id="art-nit1-b", title="La Femme d'Argent", monitored=False)
    )
    resp_bulk = client.post("/api/library/albums/bulk-edit", json={"album_ids": ["alb-moon"], "monitored": True})
    assert resp_bulk.status_code == 200
    assert test_db.get_library_artist("art-nit1-b")["monitored"] is True
    assert test_db.get_library_album("alb-moon")["monitored"] is True
    assert test_db.get_library_album("alb-10k")["monitored"] is False


def test_bug12b_admin_unmonitor_closes_linked_open_requests_without_deleting(
    test_db: Database,
    tmp_path: Path,
) -> None:
    """BUG-12 scenario B: Admin unmonitoring an album/track closes linked open requests so they stop showing active."""
    from fastapi.testclient import TestClient

    from trackseerr.api.app import create_app
    from trackseerr.api.dependencies import get_config, get_db, get_lidarr_client, require_admin
    from trackseerr.api.routes.discovery import annotate_item_statuses
    from trackseerr.config import Config

    test_db.upsert_library_artist(LibraryArtist(id="art-b12", name="Disclosure", monitored=True))
    test_db.upsert_library_album(
        LibraryAlbum(id="alb-settle", artist_id="art-b12", title="Settle", monitored=True, foreign_album_id="deezer:album:501")
    )
    test_db.upsert_library_album(
        LibraryAlbum(id="alb-caracal", artist_id="art-b12", title="Caracal", monitored=True, foreign_album_id="deezer:album:502")
    )
    test_db.upsert_library_track(
        LibraryTrack(id="trk-latch", album_id="alb-settle", artist_id="art-b12", title="Latch", monitored=True)
    )
    test_db.upsert_library_track(
        LibraryTrack(id="trk-omen", album_id="alb-caracal", artist_id="art-b12", title="Omen", monitored=True)
    )

    req_alb = _create_req(
        test_db, req_id="req-b12-alb", artist="Disclosure", title="Settle", item_type="album", foreign_id="deezer:album:501"
    )
    test_db.set_request_catalog(req_alb["id"], status="seeded", album_id="alb-settle")

    req_trk = _create_req(
        test_db, req_id="req-b12-trk", artist="Disclosure", title="Omen", album="Caracal", item_type="track"
    )
    test_db.set_request_catalog(req_trk["id"], status="seeded", track_id="trk-omen", album_id="alb-caracal")

    req_done = _create_req(
        test_db,
        req_id="req-b12-done",
        artist="Disclosure",
        title="Settle",
        item_type="album",
        status=RequestStatus.AVAILABLE,
    )
    test_db.set_request_catalog(req_done["id"], status="seeded", album_id="alb-settle")

    cfg = Config(plex_url="http://127.0.0.1:32400", plex_token="t", data_dir=str(tmp_path))
    app = create_app(db=test_db, config=cfg)
    app.dependency_overrides[get_db] = lambda: test_db
    app.dependency_overrides[get_config] = lambda: cfg
    app.dependency_overrides[get_lidarr_client] = lambda: None
    app.dependency_overrides[require_admin] = lambda: {"id": "user-1", "username": "testuser", "is_admin": True}
    client = TestClient(app)

    # Admin unmonitors album Settle -> open album request marked rejected/unmonitored (not deleted), available request untouched
    resp_alb = client.put("/api/library/albums/alb-settle/monitored", json={"monitored": False, "cascade_tracks": True})
    assert resp_alb.status_code == 200
    after_alb = test_db.get_request("req-b12-alb")
    assert after_alb is not None
    assert after_alb["status"] == "rejected"
    assert after_alb["status_reason"] == "unmonitored"
    assert after_alb["status_message"] == "Unmonitored in library"
    assert test_db.get_request("req-b12-done")["status"] == "available"

    # Discovery no longer shows Settle as requested or processing
    ann_alb = annotate_item_statuses(
        [{"id": "deezer:album:501", "item_type": "album", "artist": "Disclosure", "title": "Settle"}],
        db=test_db,
        config=cfg,
    )
    assert ann_alb[0]["status"] not in ("requested", "processing")

    # Automated (by_hand=False) track unmonitor does NOT reject open request
    test_db.set_track_monitored("trk-omen", False)
    assert test_db.get_request("req-b12-trk")["status"] == "processing"

    # Re-monitor then admin unmonitors track Omen -> linked open track request marked rejected/unmonitored
    test_db.set_track_monitored("trk-omen", True)
    resp_trk = client.put("/api/library/tracks/trk-omen/monitored", json={"monitored": False})
    assert resp_trk.status_code == 200
    after_trk = test_db.get_request("req-b12-trk")
    assert after_trk is not None
    assert after_trk["status"] == "rejected"
    assert after_trk["status_reason"] == "unmonitored"

    monitored_linked, open_requests = test_db.get_request_monitor_lookup()
    assert ("disclosure", "omen") not in monitored_linked
    assert ("disclosure", "omen") not in open_requests


def test_bug11_album_request_for_solo_artist_ignores_collab_album_and_creates_own(
    test_db: Database,
    mock_discovery: MagicMock,
    mock_enricher: MagicMock,
) -> None:
    """BUG-11: Seeding an album request for a solo artist creates/monitors on solo artist even if collab holds foreign_album_id."""
    test_db.upsert_library_artist(
        LibraryArtist(id="art-collab", name="Weiss (UK), Purple Disco Machine", monitored=False)
    )
    test_db.upsert_library_album(
        LibraryAlbum(
            id="alb-collab",
            artist_id="art-collab",
            title="Cosmic Stardust Disco",
            foreign_album_id="deezer:album:1134772941",
            monitored=False,
        )
    )
    test_db.upsert_library_artist(
        LibraryArtist(
            id="art-pdm",
            name="Purple Disco Machine",
            foreign_artist_id="deezer:artist:pdm",
            monitored=True,
        )
    )

    mock_discovery.get_album_details.side_effect = lambda album_id, force=False: (
        {
            "id": "deezer:album:1134772941",
            "title": "Cosmic Stardust Disco",
            "artist": "Purple Disco Machine",
            "artist_id": "deezer:artist:pdm",
            "tracks": [
                {"id": "deezer:track:101", "title": "Cosmic Intro", "track_number": 1, "disc_number": 1},
                {"id": "deezer:track:102", "title": "Stardust", "track_number": 2, "disc_number": 1},
            ],
        }
        if album_id == "deezer:album:1134772941"
        else None
    )

    req = _create_req(
        test_db,
        req_id="req-bug11-solo-alb",
        artist="Purple Disco Machine",
        title="Cosmic Stardust Disco",
        album="Cosmic Stardust Disco",
        foreign_id="deezer:album:1134772941",
        item_type="album",
    )
    assert seed_request_catalog(test_db, req, discovery_client=mock_discovery, enricher=mock_enricher) == "seeded"

    row = test_db.conn.execute(
        "SELECT catalog_seed_status, catalog_album_id FROM music_requests WHERE id = ?",
        ("req-bug11-solo-alb",),
    ).fetchone()
    assert row is not None
    assert row[0] == "seeded"
    assert row[1] is not None
    assert row[1] != "alb-collab"

    solo_alb = test_db.get_library_album(row[1])
    assert solo_alb is not None
    assert solo_alb["artist_id"] == "art-pdm"
    assert solo_alb["monitored"] is True
    solo_tracks = test_db.list_library_tracks(album_id=solo_alb["id"])
    assert len(solo_tracks) == 2
    assert all(t["artist_id"] == "art-pdm" and t["monitored"] is True for t in solo_tracks)

    collab_alb = test_db.get_library_album("alb-collab")
    assert collab_alb is not None
    assert collab_alb["monitored"] is False


def test_bug11_resolve_on_found_edition_and_track_request_do_not_steal_collab_rows(
    test_db: Database,
    mock_discovery: MagicMock,
    mock_enricher: MagicMock,
) -> None:
    """BUG-11: _resolve_on_found_edition without album title and _find_track never attach to another artist's row."""
    from trackseerr.request_catalog import _resolve_on_found_edition

    test_db.upsert_library_artist(
        LibraryArtist(id="art-collab", name="Weiss (UK), Purple Disco Machine", monitored=False)
    )
    test_db.upsert_library_album(
        LibraryAlbum(
            id="alb-collab-ed",
            artist_id="art-collab",
            title="Collab Edition",
            foreign_album_id="deezer:album:ed999",
            monitored=False,
        )
    )
    test_db.upsert_library_track(
        LibraryTrack(
            id="trk-collab-777",
            album_id="alb-collab-ed",
            artist_id="art-collab",
            title="Hypnotized",
            foreign_track_id="deezer:track:777",
            monitored=False,
        )
    )
    test_db.upsert_library_artist(
        LibraryArtist(
            id="art-pdm",
            name="Purple Disco Machine",
            foreign_artist_id="deezer:artist:pdm",
            monitored=True,
        )
    )
    pdm_base = test_db.upsert_library_album(
        LibraryAlbum(
            id="alb-pdm-base",
            artist_id="art-pdm",
            title="Base Album",
            foreign_album_id="deezer:album:base1",
            monitored=False,
        )
    )

    cand_no_title = {
        "id": "deezer:track:888",
        "title": "Bonus Disco",
        "album": "",
        "album_discovery_id": "deezer:album:ed999",
    }
    assert _resolve_on_found_edition(test_db, mock_discovery, "art-pdm", pdm_base, cand_no_title, "Bonus Disco") is None

    from trackseerr.request_catalog import _find_track

    mock_discovery.get_track_details.return_value = None
    assert (
        _find_track(
            test_db,
            {"artist": "Purple Disco Machine", "title": "Hypnotized", "foreign_id": "deezer:track:777"},
            "art-pdm",
            mock_discovery,
            allow_discovery_search=False,
        )
        is None
    )

    mock_discovery.get_track_details.side_effect = lambda tid: (
        {
            "id": "deezer:track:777",
            "title": "Hypnotized",
            "artist": "Purple Disco Machine",
            "album": "Solo Edition",
            "artist_discovery_id": "deezer:artist:pdm",
            "album_discovery_id": "deezer:album:solo777",
        }
        if tid == "deezer:track:777"
        else None
    )
    mock_discovery.get_album_details.side_effect = lambda aid, force=False: (
        {
            "id": "deezer:album:solo777",
            "title": "Solo Edition",
            "artist": "Purple Disco Machine",
            "artist_id": "deezer:artist:pdm",
            "tracks": [{"id": "deezer:track:777", "title": "Hypnotized", "track_number": 1, "disc_number": 1}],
        }
        if aid == "deezer:album:solo777"
        else None
    )

    req = _create_req(
        test_db,
        req_id="req-bug11-solo-trk",
        artist="Purple Disco Machine",
        title="Hypnotized",
        foreign_id="deezer:track:777",
        item_type="track",
    )
    assert seed_request_catalog(test_db, req, discovery_client=mock_discovery, enricher=mock_enricher) == "seeded"

    row = test_db.conn.execute(
        "SELECT catalog_track_id, catalog_album_id FROM music_requests WHERE id = ?",
        ("req-bug11-solo-trk",),
    ).fetchone()
    assert row is not None
    assert row[0] is not None and row[0] != "trk-collab-777"
    assert row[1] is not None and row[1] != "alb-collab-ed"
    solo_trk = test_db.get_library_track(row[0])
    assert solo_trk is not None
    assert solo_trk["artist_id"] == "art-pdm"
    assert solo_trk["monitored"] is True
    assert test_db.get_library_track("trk-collab-777")["monitored"] is False


def test_bug3_create_missing_album_falls_back_without_foreign_id_and_on_upstream_error(
    test_db: Database,
    mock_discovery: MagicMock,
    mock_enricher: MagicMock,
) -> None:
    """BUG-3 edge: Missing foreign_id or transient provider failure still creates and monitors an album from request metadata."""
    test_db.upsert_library_artist(
        LibraryArtist(id="art-existing", name="Daft Punk", clean_name="daft punk", monitored=True)
    )

    req_no_fid = test_db.create_request(
        MusicRequest(
            id="req-bug3-nofid",
            user_id="user-1",
            item_type="album",
            title="Local Only Album",
            artist="Daft Punk",
            album="Local Only Album",
            foreign_id=None,
            release_date="2024-05-01",
            cover_url="https://img.test/local.jpg",
            status=RequestStatus.PROCESSING,
        )
    )
    assert seed_request_catalog(test_db, req_no_fid, discovery_client=mock_discovery, enricher=mock_enricher) == "seeded"

    row_no_fid = test_db.conn.execute(
        "SELECT catalog_seed_status, catalog_album_id FROM music_requests WHERE id = ?",
        ("req-bug3-nofid",),
    ).fetchone()
    assert row_no_fid is not None and row_no_fid[0] == "seeded" and row_no_fid[1] is not None
    alb_no_fid = test_db.get_library_album(row_no_fid[1])
    assert alb_no_fid is not None
    assert alb_no_fid["artist_id"] == "art-existing"
    assert alb_no_fid["title"] == "Local Only Album"
    assert alb_no_fid["foreign_album_id"] is None
    assert alb_no_fid["release_date"] == "2024-05-01"
    assert alb_no_fid["year"] == 2024
    assert alb_no_fid["cover_url"] == "https://img.test/local.jpg"
    assert alb_no_fid["monitored"] is True

    mock_discovery.get_album_details.side_effect = DiscoveryUpstreamError("transient 503")
    req_err = test_db.create_request(
        MusicRequest(
            id="req-bug3-err",
            user_id="user-1",
            item_type="album",
            title="Transient Failure Album",
            artist="Daft Punk",
            album="Transient Failure Album",
            foreign_id="deezer:album:555000",
            release_date="2025-02-10",
            cover_url="https://img.test/fail.jpg",
            status=RequestStatus.PROCESSING,
        )
    )
    assert seed_request_catalog(test_db, req_err, discovery_client=mock_discovery, enricher=mock_enricher) == "seeded"

    row_err = test_db.conn.execute(
        "SELECT catalog_seed_status, catalog_album_id FROM music_requests WHERE id = ?",
        ("req-bug3-err",),
    ).fetchone()
    assert row_err is not None and row_err[0] == "seeded" and row_err[1] is not None
    alb_err = test_db.get_library_album(row_err[1])
    assert alb_err is not None
    assert alb_err["artist_id"] == "art-existing"
    assert alb_err["title"] == "Transient Failure Album"
    assert alb_err["foreign_album_id"] == "deezer:album:555000"
    assert alb_err["release_date"] == "2025-02-10"
    assert alb_err["year"] == 2025
    assert alb_err["cover_url"] == "https://img.test/fail.jpg"
    assert alb_err["monitored"] is True


def test_create_missing_album_falls_back_when_provider_returns_none(
    test_db: Database,
    mock_enricher: MagicMock,
) -> None:
    """Audit3 #3: When DiscoveryClient.get_album_details returns None (failure or unsupported id), fall back to request metadata."""

    class _NoneDetailsDiscoveryClient:
        def get_album_details(self, album_id: str, force: bool = False) -> None:
            return None

    test_db.upsert_library_artist(
        LibraryArtist(id="art-none-details", name="Daft Punk", clean_name="daft punk", monitored=True)
    )
    req = test_db.create_request(
        MusicRequest(
            id="req-audit3-none-details",
            user_id="user-1",
            item_type="album",
            title="Unsupported Id Album",
            artist="Daft Punk",
            album="Unsupported Id Album",
            foreign_id="spotify:album:abc123",
            release_date="2023-11-17",
            cover_url="https://img.test/unsupported.jpg",
            status=RequestStatus.PROCESSING,
        )
    )
    client_stub: Any = _NoneDetailsDiscoveryClient()
    assert seed_request_catalog(test_db, req, discovery_client=client_stub, enricher=mock_enricher) == "seeded"

    row = test_db.conn.execute(
        "SELECT catalog_seed_status, catalog_album_id FROM music_requests WHERE id = ?",
        ("req-audit3-none-details",),
    ).fetchone()
    assert row is not None and row[0] == "seeded" and row[1] is not None
    alb = test_db.get_library_album(row[1])
    assert alb is not None
    assert alb["artist_id"] == "art-none-details"
    assert alb["title"] == "Unsupported Id Album"
    assert alb["foreign_album_id"] == "spotify:album:abc123"
    assert alb["release_date"] == "2023-11-17"
    assert alb["year"] == 2023
    assert alb["cover_url"] == "https://img.test/unsupported.jpg"
    assert alb["monitored"] is True


def test_resolve_on_found_edition_reuses_existing_edition_without_or_different_foreign_id(
    test_db: Database,
    mock_discovery: MagicMock,
) -> None:
    """Audit3 #4: _resolve_on_found_edition reuses an existing edition (None or different foreign_id) instead of duplicating it."""
    test_db.upsert_library_artist(
        LibraryArtist(id="art-ed", name="Daft Punk", clean_name="daft punk", monitored=True)
    )
    alb_std = test_db.upsert_library_album(
        LibraryAlbum(
            id="alb-std",
            artist_id="art-ed",
            title="Discovery",
            foreign_album_id="mbid-std",
            monitored=False,
        )
    )
    test_db.upsert_library_album(
        LibraryAlbum(
            id="alb-deluxe-nofid",
            artist_id="art-ed",
            title="Discovery (Deluxe)",
            foreign_album_id=None,
            monitored=False,
        )
    )
    test_db.upsert_library_album(
        LibraryAlbum(
            id="alb-deluxe-mbid",
            artist_id="art-ed",
            title="Homework (Deluxe)",
            foreign_album_id="mbid-hw-deluxe",
            monitored=False,
        )
    )

    mock_discovery.get_album_details.side_effect = lambda album_id, force=False: {
        "deezer:album:999": {
            "id": "deezer:album:999",
            "title": "Discovery (Deluxe)",
            "artist": "Daft Punk",
            "tracks": [{"id": "deezer:track:9991", "title": "Bonus Song", "track_number": 1, "disc_number": 1}],
        },
        "deezer:album:888": {
            "id": "deezer:album:888",
            "title": "Homework (Deluxe)",
            "artist": "Daft Punk",
            "tracks": [{"id": "deezer:track:8881", "title": "Remix Bonus", "track_number": 1, "disc_number": 1}],
        },
    }.get(album_id)

    trk_nofid = _resolve_on_found_edition(
        test_db,
        mock_discovery,
        "art-ed",
        alb_std,
        {
            "id": "deezer:track:9991",
            "title": "Bonus Song",
            "album": "Discovery (Deluxe)",
            "album_discovery_id": "deezer:album:999",
        },
        "Bonus Song",
    )
    assert trk_nofid is not None
    assert trk_nofid["album_id"] == "alb-deluxe-nofid"

    trk_mbid = _resolve_on_found_edition(
        test_db,
        mock_discovery,
        "art-ed",
        alb_std,
        {
            "id": "deezer:track:8881",
            "title": "Remix Bonus",
            "album": "Homework (Deluxe)",
            "album_discovery_id": "deezer:album:888",
        },
        "Remix Bonus",
    )
    assert trk_mbid is not None
    assert trk_mbid["album_id"] == "alb-deluxe-mbid"
    assert len(test_db.list_library_albums(artist_id="art-ed")) == 3




