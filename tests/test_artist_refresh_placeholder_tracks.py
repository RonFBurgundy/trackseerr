"""Regression tests for replacing/removing placeholder track rows during artist refresh."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from trackseerr.artist_refresh import (
    _RefreshState,
    _drop_placeholder_rows,
    _hydrate_deezer_album_tracks,
    refresh_single_artist,
)
from trackseerr.clients.mbid_enricher import MbidEnricherClient
from trackseerr.mediacover import mediacover_service
from trackseerr.models import LibraryAlbum, LibraryArtist
from trackseerr.storage import Database


@pytest.fixture
def db(tmp_path: Path):
    database = Database(str(tmp_path / "test_placeholder_tracks.db"))
    yield database
    database.close()


def _seed_artist_and_album(
    db: Database,
    *,
    artist_id: str = "art-ph-1",
    album_id: str = "alb-ph-1",
    rg_id: str = "rg-ph-1",
) -> None:
    db.upsert_library_artist(
        LibraryArtist(id=artist_id, name="PH Artist", mbid="mbid-ph-art", monitored=True, monitor_option="all")
    )
    db.upsert_library_album(
        LibraryAlbum(
            id=album_id,
            artist_id=artist_id,
            title="PH Album",
            mb_release_group_id=rg_id,
            monitored=True,
        )
    )


def _make_enricher(*, default_tracks: list[dict]) -> MagicMock:
    enricher = MagicMock(spec=MbidEnricherClient)
    enricher.get_artist_details.return_value = {"id": "mbid-ph-art"}
    disco = [{"id": "rg-ph-1", "title": "PH Album", "album_type": "album", "year": 2025}]
    enricher.get_artist_discography.return_value = disco
    enricher.get_artist_discography_result.return_value = (disco, True)
    enricher.source_available.return_value = True
    enricher.stats.return_value = {"network_requests": 0, "cache_hits": 0}
    enricher.get_release_group_tracks.return_value = default_tracks
    return enricher


def _make_discovery() -> MagicMock:
    discovery = MagicMock()
    discovery.search_artist.return_value = None
    discovery.stats.return_value = {"network_requests": 0, "cache_hits": 0}
    return discovery


def _seed_track(
    db: Database,
    *,
    track_id: str,
    title: str,
    track_number: int,
    disc_number: int = 1,
    monitored: bool = True,
    mb_recording_id: str | None = None,
) -> None:
    db.upsert_library_track(
        {
            "id": track_id,
            "album_id": "alb-ph-1",
            "artist_id": "art-ph-1",
            "title": title,
            "track_number": track_number,
            "disc_number": disc_number,
            "monitored": monitored,
            "mb_recording_id": mb_recording_id,
        }
    )


def test_refresh_renames_placeholder_in_place(db: Database) -> None:
    _seed_artist_and_album(db)
    for idx in range(1, 4):
        _seed_track(db, track_id=f"ph-{idx}", title=f"Track {idx}", track_number=idx, monitored=True)

    enricher = _make_enricher(
        default_tracks=[
            {"track_number": 1, "disc_number": 1, "title": "Alpha", "duration_seconds": 180.0, "mb_recording_id": "rec-a"},
            {"track_number": 2, "disc_number": 1, "title": "Beta", "duration_seconds": 190.0, "mb_recording_id": "rec-b"},
            {"track_number": 3, "disc_number": 1, "title": "Gamma", "duration_seconds": 200.0, "mb_recording_id": "rec-c"},
        ]
    )
    discovery = _make_discovery()

    with patch.object(mediacover_service, "ensure_artwork", return_value=Path("/tmp/cover.jpg")):
        result = refresh_single_artist(artist_id="art-ph-1", db=db, enricher=enricher, discovery_client=discovery)

    assert result["success"] is True
    tracks = sorted(db.list_library_tracks(album_id="alb-ph-1", limit=100), key=lambda t: t["track_number"])
    assert len(tracks) == 3
    assert [t["id"] for t in tracks] == ["ph-1", "ph-2", "ph-3"]
    assert [t["title"] for t in tracks] == ["Alpha", "Beta", "Gamma"]
    assert all(bool(t["monitored"]) for t in tracks)


def test_refresh_removes_leftover_placeholders_when_real_rows_exist(db: Database) -> None:
    _seed_artist_and_album(db)
    _seed_track(db, track_id="real-1", title="Alpha", track_number=1, mb_recording_id="rec-a")
    _seed_track(db, track_id="real-2", title="Beta", track_number=2, mb_recording_id="rec-b")
    _seed_track(db, track_id="ph-1", title="Track 1", track_number=1)
    _seed_track(db, track_id="ph-2", title="Track 2", track_number=2)
    _seed_track(db, track_id="ph-3", title="Track 3", track_number=3)

    enricher = _make_enricher(
        default_tracks=[
            {"track_number": 1, "disc_number": 1, "title": "Alpha", "duration_seconds": 180.0, "mb_recording_id": "rec-a"},
            {"track_number": 2, "disc_number": 1, "title": "Beta", "duration_seconds": 190.0, "mb_recording_id": "rec-b"},
            {"track_number": 3, "disc_number": 1, "title": "Gamma", "duration_seconds": 200.0, "mb_recording_id": "rec-c"},
        ]
    )
    discovery = _make_discovery()

    with patch.object(mediacover_service, "ensure_artwork", return_value=Path("/tmp/cover.jpg")):
        result = refresh_single_artist(artist_id="art-ph-1", db=db, enricher=enricher, discovery_client=discovery)

    assert result["success"] is True
    tracks = sorted(db.list_library_tracks(album_id="alb-ph-1", limit=100), key=lambda t: t["track_number"])
    assert [t["title"] for t in tracks] == ["Alpha", "Beta", "Gamma"]
    assert all(not t["title"].startswith("Track ") for t in tracks)


def test_refresh_keeps_placeholder_with_file(db: Database) -> None:
    _seed_artist_and_album(db)
    _seed_track(db, track_id="ph-filed", title="Track 4", track_number=4)
    db.upsert_library_file(
        {
            "id": "file-ph-4",
            "track_id": "ph-filed",
            "file_path": "/music/PH Artist/PH Album/04 Track 4.flac",
            "relative_path": "04 Track 4.flac",
            "codec": "FLAC",
            "quality_name": "FLAC",
            "size_bytes": 1024,
        }
    )

    enricher = _make_enricher(
        default_tracks=[
            {"track_number": 1, "disc_number": 1, "title": "Alpha", "duration_seconds": 180.0, "mb_recording_id": "rec-a"},
        ]
    )
    discovery = _make_discovery()

    with patch.object(mediacover_service, "ensure_artwork", return_value=Path("/tmp/cover.jpg")):
        result = refresh_single_artist(artist_id="art-ph-1", db=db, enricher=enricher, discovery_client=discovery)

    assert result["success"] is True
    tracks = db.list_library_tracks(album_id="alb-ph-1", limit=100)
    by_id = {t["id"]: t for t in tracks}
    assert "ph-filed" in by_id
    assert by_id["ph-filed"]["title"] == "Track 4"
    assert db.get_library_file_for_track("ph-filed") is not None


def test_refresh_placeholder_tracklist_does_not_overwrite_real_titles(db: Database) -> None:
    _seed_artist_and_album(db)
    _seed_track(db, track_id="real-1", title="Alpha", track_number=1)
    _seed_track(db, track_id="real-2", title="Beta", track_number=2)

    enricher = _make_enricher(
        default_tracks=[
            {"track_number": 1, "disc_number": 1, "title": "Track 1", "duration_seconds": 180.0, "mb_recording_id": None},
            {"track_number": 2, "disc_number": 1, "title": "Track 2", "duration_seconds": 190.0, "mb_recording_id": None},
        ]
    )
    discovery = _make_discovery()

    with patch.object(mediacover_service, "ensure_artwork", return_value=Path("/tmp/cover.jpg")):
        result = refresh_single_artist(artist_id="art-ph-1", db=db, enricher=enricher, discovery_client=discovery)

    assert result["success"] is True
    tracks = sorted(db.list_library_tracks(album_id="alb-ph-1", limit=100), key=lambda t: t["track_number"])
    assert len(tracks) == 2
    assert [t["id"] for t in tracks] == ["real-1", "real-2"]
    assert [t["title"] for t in tracks] == ["Alpha", "Beta"]


def test_deezer_album_refresh_replaces_placeholders(db: Database) -> None:
    _seed_artist_and_album(db)
    for idx in range(1, 4):
        _seed_track(db, track_id=f"dz-ph-{idx}", title=f"Track {idx}", track_number=idx, monitored=True)

    discovery = _make_discovery()
    discovery.get_album_details.return_value = {
        "track_count": 3,
        "tracks": [
            {"id": "dz-1", "title": "Alpha", "track_number": 1, "disc_number": 1, "duration_seconds": 180.0},
            {"id": "dz-2", "title": "Beta", "track_number": 2, "disc_number": 1, "duration_seconds": 190.0},
            {"id": "dz-3", "title": "Gamma", "track_number": 3, "disc_number": 1, "duration_seconds": 200.0},
        ],
    }
    enricher = _make_enricher(default_tracks=[])
    st = _RefreshState(
        artist_id="art-ph-1",
        artist={"id": "art-ph-1", "name": "PH Artist", "monitor_option": "all"},
        db=db,
        enricher=enricher,
        discovery_client=discovery,
        force=False,
        artist_name="PH Artist",
        metadata_profile=None,
        mbid="mbid-ph-art",
        foreign_artist_id="dz-art-1",
    )

    _hydrate_deezer_album_tracks(st, "dz-alb-1", "alb-ph-1")

    tracks = sorted(db.list_library_tracks(album_id="alb-ph-1", limit=100), key=lambda t: t["track_number"])
    assert len(tracks) == 3
    assert [t["id"] for t in tracks] == ["dz-ph-1", "dz-ph-2", "dz-ph-3"]
    assert [t["title"] for t in tracks] == ["Alpha", "Beta", "Gamma"]
    assert all(bool(t["monitored"]) for t in tracks)


def test_refresh_cleans_stale_placeholders_when_album_has_real_untitled_track(db: Database) -> None:
    _seed_artist_and_album(db)
    _seed_track(db, track_id="real-1", title="Alpha", track_number=1, mb_recording_id="rec-a")
    _seed_track(db, track_id="real-2", title="Beta", track_number=2, mb_recording_id="rec-b")
    _seed_track(db, track_id="ph-1", title="Track 1", track_number=1)
    _seed_track(db, track_id="ph-2", title="Track 2", track_number=2)
    _seed_track(db, track_id="ph-4", title="Track 4", track_number=4)

    enricher = _make_enricher(
        default_tracks=[
            {"track_number": 1, "disc_number": 1, "title": "Alpha", "duration_seconds": 180.0, "mb_recording_id": "rec-a"},
            {"track_number": 2, "disc_number": 1, "title": "Beta", "duration_seconds": 190.0, "mb_recording_id": "rec-b"},
            {"track_number": 3, "disc_number": 1, "title": "Untitled", "duration_seconds": 200.0, "mb_recording_id": "rec-u"},
        ]
    )
    discovery = _make_discovery()

    with patch.object(mediacover_service, "ensure_artwork", return_value=Path("/tmp/cover.jpg")):
        result = refresh_single_artist(artist_id="art-ph-1", db=db, enricher=enricher, discovery_client=discovery)

    assert result["success"] is True
    tracks = sorted(db.list_library_tracks(album_id="alb-ph-1", limit=100), key=lambda t: t["track_number"])
    assert [t["title"] for t in tracks] == ["Alpha", "Beta", "Untitled"]
    assert [t["track_number"] for t in tracks] == [1, 2, 3]


def test_slot_map_prefers_fileless_placeholder_over_filed_placeholder(db: Database) -> None:
    _seed_artist_and_album(db)
    _seed_track(db, track_id="ph-fileless-2", title="Track 2", track_number=2, monitored=True)
    _seed_track(db, track_id="ph-filed-2", title="Track 2", track_number=2, monitored=True)
    db.upsert_library_file(
        {
            "id": "file-ph-2",
            "track_id": "ph-filed-2",
            "file_path": "/music/PH Artist/PH Album/02 Track 2.flac",
            "relative_path": "02 Track 2.flac",
            "codec": "FLAC",
            "quality_name": "FLAC",
            "size_bytes": 1024,
        }
    )

    enricher = _make_enricher(
        default_tracks=[
            {"track_number": 2, "disc_number": 1, "title": "Beta", "duration_seconds": 190.0, "mb_recording_id": "rec-b"},
        ]
    )
    discovery = _make_discovery()

    with patch.object(mediacover_service, "ensure_artwork", return_value=Path("/tmp/cover.jpg")):
        result = refresh_single_artist(artist_id="art-ph-1", db=db, enricher=enricher, discovery_client=discovery)

    assert result["success"] is True
    tracks = db.list_library_tracks(album_id="alb-ph-1", limit=100)
    by_id = {t["id"]: t for t in tracks}
    assert len(tracks) == 2
    assert by_id["ph-fileless-2"]["title"] == "Beta"
    assert by_id["ph-filed-2"]["title"] == "Track 2"
    assert db.get_library_file_for_track("ph-filed-2") is not None


def test_drop_placeholder_skips_active_download_and_delete_cleans_orphans(db: Database) -> None:
    _seed_artist_and_album(db)
    _seed_track(db, track_id="ph-active", title="Track 1", track_number=1)
    _seed_track(db, track_id="ph-orphan", title="Track 2", track_number=2)
    with db._lock:
        db.conn.execute(
            "INSERT INTO download_clients (id, name, driver_type, host_url) VALUES (?, ?, ?, ?)",
            ("dc-ph-1", "qBittorrent", "qbittorrent", "http://localhost:8080"),
        )
        db.conn.commit()
    db.create_active_download(
        {
            "id": "dl-ph-1",
            "client_id": "dc-ph-1",
            "title": "PH Artist - Track 1",
            "artist": "PH Artist",
            "item_type": "track",
            "status": "downloading",
            "track_id": "ph-active",
            "album_id": "alb-ph-1",
        }
    )

    _drop_placeholder_rows(db, "alb-ph-1", {(1, 3): "Gamma"})

    remaining_ids = {t["id"] for t in db.list_library_tracks(album_id="alb-ph-1", limit=100)}
    assert "ph-active" in remaining_ids
    assert "ph-orphan" not in remaining_ids

    with db._lock:
        db.conn.execute(
            "INSERT INTO users (id, username, email, password_hash) VALUES (?, ?, ?, ?)",
            ("user-ph-1", "phuser", "ph@example.com", "hash"),
        )
        db.conn.execute(
            "INSERT INTO pending_releases (item_key, title, artist_name, track_id, album_id, added_at, release_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                "key-ph-1",
                "PH Artist - Track 1",
                "PH Artist",
                "ph-active",
                "alb-ph-1",
                "2026-01-01T00:00:00Z",
                "2026-01-01T01:00:00Z",
            ),
        )
        db.conn.execute(
            "INSERT INTO media_issues (id, media_title, artist, issue_type, problem_details, user_id, track_id, album_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            ("iss-ph-1", "Track 1", "PH Artist", "audio", "broken", "user-ph-1", "ph-active", "alb-ph-1"),
        )
        db.conn.commit()

    assert db.delete_library_track("ph-active") is True
    with db._lock:
        pending_count = db.conn.execute(
            "SELECT COUNT(*) FROM pending_releases WHERE track_id = ?", ("ph-active",)
        ).fetchone()[0]
        issue_row = db.conn.execute(
            "SELECT track_id FROM media_issues WHERE id = ?", ("iss-ph-1",)
        ).fetchone()
    assert pending_count == 0
    assert issue_row is not None
    assert issue_row["track_id"] is None
