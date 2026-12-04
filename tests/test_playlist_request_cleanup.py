"""Tests for one-time startup playlist request cleanup."""

from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any

import pytest

from trackseerr import cli
from trackseerr.models import MusicRequest, RequestStatus
from trackseerr.playlist_request_cleanup import (
    CLEANUP_KV_KEY,
    reopen_wrong_version_requests,
    run_startup_playlist_request_cleanup,
    start_startup_playlist_request_cleanup,
    unstamp_orphaned_playlist_tracks,
)
from trackseerr.storage import Database


@pytest.fixture
def test_db(tmp_path: Path):
    """Isolated Database instance with a test user."""
    db = Database(str(tmp_path / "test_playlist_cleanup.db"))
    db.upsert_user("user-1", "testuser", "test@example.com", is_admin=True)
    try:
        yield db
    finally:
        db.close()


def _seed_library_track(
    db: Database,
    *,
    track_id: str = "trk-1",
    title: str = "Lucky Star",
    artist: str = "Madonna",
    album: str = "Madonna",
    file_path: str = "/music/Madonna/Madonna/01 Lucky Star.flac",
) -> None:
    db.upsert_library_artist({"id": f"art-{track_id}", "name": artist})
    db.upsert_library_album({"id": f"alb-{track_id}", "artist_id": f"art-{track_id}", "title": album})
    db.upsert_library_track(
        {
            "id": track_id,
            "album_id": f"alb-{track_id}",
            "artist_id": f"art-{track_id}",
            "title": title,
            "track_number": 1,
            "disc_number": 1,
            "duration_seconds": 180.0,
        }
    )
    db.upsert_library_file(
        {
            "id": f"file-{track_id}",
            "track_id": track_id,
            "file_path": file_path,
            "relative_path": Path(file_path).name,
            "codec": "flac",
            "quality_name": "FLAC",
            "size_bytes": 123456,
        }
    )


def _create_req(
    db: Database,
    *,
    req_id: str,
    artist: str,
    title: str,
    item_type: str = "track",
    status: RequestStatus = RequestStatus.AVAILABLE,
    trigger: str | None = "playlist",
    created_at: str | None = None,
    seed_catalog: bool = False,
) -> dict[str, Any]:
    req = db.create_request(
        MusicRequest(
            id=req_id,
            user_id="user-1",
            item_type=item_type,
            title=title,
            artist=artist,
            status=status,
            trigger=trigger,
        )
    )
    if created_at is not None:
        with db._lock:
            db.conn.execute("UPDATE music_requests SET created_at = ? WHERE id = ?", (created_at, req_id))
            db.conn.commit()
    if seed_catalog:
        with db._lock:
            db.conn.execute(
                """
                UPDATE music_requests
                SET catalog_track_id = 'cat-trk-1',
                    catalog_album_id = 'cat-alb-1',
                    catalog_seeded_at = '2026-10-01T00:00:00Z',
                    catalog_seed_status = 'seeded'
                WHERE id = ?
                """,
                (req_id,),
            )
            db.conn.commit()
    return db.get_request(req_id) or req


def _seed_playlist_missing(
    db: Database,
    *,
    playlist_id: str = "pl-1",
    mode: str | None = "track",
    title: str = "Runaway",
    artist: str = "Kanye West",
    album: str = "My Beautiful Dark Twisted Fantasy",
    stamped: bool = True,
) -> int:
    db.upsert_playlist(playlist_id, "Mix", creator_id="user-1")
    if mode is None:
        with db._lock:
            db.conn.execute("UPDATE playlists SET monitor_mode = NULL WHERE id = ?", (playlist_id,))
            db.conn.commit()
    else:
        db.set_playlist_monitor_mode(playlist_id, mode)
    db.record_sync_result(playlist_id, "success", [{"title": title, "artist": artist, "album": album}])
    row_id = int(db.get_missing_tracks(playlist_id)[0]["id"])
    if stamped:
        db.mark_missing_tracks_list_applied([row_id])
    return row_id


def test_reopens_specific_version_request_closed_by_other_version(test_db: Database) -> None:
    _seed_library_track(test_db, track_id="trk-1", artist="Madonna", title="Lucky Star")
    _create_req(
        test_db,
        req_id="req-1",
        artist="Madonna",
        title="Lucky Star - US ReMix Version",
        seed_catalog=True,
    )

    reopened = reopen_wrong_version_requests(test_db)
    assert reopened == 1

    updated = test_db.get_request("req-1")
    assert updated is not None
    assert updated["status"] == RequestStatus.PROCESSING.value
    with test_db.reader() as conn:
        raw = conn.execute(
            "SELECT catalog_track_id, catalog_album_id, catalog_seeded_at, catalog_seed_status "
            "FROM music_requests WHERE id = ?",
            ("req-1",),
        ).fetchone()
    assert raw is not None
    assert raw["catalog_track_id"] is None
    assert raw["catalog_album_id"] is None
    assert raw["catalog_seeded_at"] is None
    assert raw["catalog_seed_status"] is None


def test_plain_request_with_only_extended_owned_untouched(test_db: Database) -> None:
    _seed_library_track(test_db, track_id="trk-1", artist="Janet Jackson", title="Control (Extended Mix)")
    _create_req(test_db, req_id="req-1", artist="Janet Jackson", title="Control")

    assert reopen_wrong_version_requests(test_db) == 0
    assert test_db.get_request("req-1")["status"] == RequestStatus.AVAILABLE.value


def test_request_with_no_trace_in_library_untouched(test_db: Database) -> None:
    _create_req(test_db, req_id="req-1", artist="La Bouche", title="Fallin In Love - Butch Remix")

    assert reopen_wrong_version_requests(test_db) == 0
    assert test_db.get_request("req-1")["status"] == RequestStatus.AVAILABLE.value


def test_right_version_owned_untouched(test_db: Database) -> None:
    _seed_library_track(test_db, track_id="trk-1", artist="Kristine Blond", title="Love Shy (Tuff Jam Vocal Mix)")
    _create_req(test_db, req_id="req-1", artist="Kristine Blond", title="Love Shy - Tuff Jam Vocal Mix")

    assert reopen_wrong_version_requests(test_db) == 0
    assert test_db.get_request("req-1")["status"] == RequestStatus.AVAILABLE.value


def test_only_newest_duplicate_reopened(test_db: Database) -> None:
    _seed_library_track(test_db, track_id="trk-1", artist="Pulp", title="Common People")
    _create_req(
        test_db,
        req_id="req-old",
        artist="Pulp",
        title="Common People - Full Length Version",
        created_at="2026-10-01 10:00:00",
    )
    _create_req(
        test_db,
        req_id="req-new",
        artist="Pulp",
        title="Common People - Full Length Version",
        created_at="2026-10-02 10:00:00",
    )

    assert reopen_wrong_version_requests(test_db) == 1
    assert test_db.get_request("req-new")["status"] == RequestStatus.PROCESSING.value
    assert test_db.get_request("req-old")["status"] == RequestStatus.AVAILABLE.value


def test_non_playlist_request_untouched(test_db: Database) -> None:
    _seed_library_track(test_db, track_id="trk-1", artist="Madonna", title="Lucky Star")
    _create_req(
        test_db,
        req_id="req-1",
        artist="Madonna",
        title="Lucky Star - US ReMix Version",
        trigger="api",
    )

    assert reopen_wrong_version_requests(test_db) == 0
    assert test_db.get_request("req-1")["status"] == RequestStatus.AVAILABLE.value


def test_unstamps_orphaned_missing_track(test_db: Database) -> None:
    _seed_playlist_missing(test_db, playlist_id="pl-1", mode="track", artist="Kanye West", title="Runaway")

    assert unstamp_orphaned_playlist_tracks(test_db) == 1
    rows = test_db.get_missing_tracks("pl-1")
    assert len(rows) == 1
    assert rows[0]["list_applied_at"] is None


def test_stamped_row_with_request_untouched(test_db: Database) -> None:
    _seed_playlist_missing(test_db, playlist_id="pl-1", mode="track", artist="Kanye West", title="Runaway")
    _create_req(test_db, req_id="req-1", artist="Kanye West", title="Runaway", status=RequestStatus.PROCESSING)

    assert unstamp_orphaned_playlist_tracks(test_db) == 0
    assert test_db.get_missing_tracks("pl-1")[0]["list_applied_at"] is not None


def test_stamped_row_owned_untouched(test_db: Database) -> None:
    _seed_library_track(test_db, track_id="trk-1", artist="Kanye West", title="Runaway", album="MBDTF")
    _seed_playlist_missing(test_db, playlist_id="pl-1", mode="track", artist="Kanye West", title="Runaway")

    assert unstamp_orphaned_playlist_tracks(test_db) == 0
    assert test_db.get_missing_tracks("pl-1")[0]["list_applied_at"] is not None


def test_marker_prevents_second_run(test_db: Database) -> None:
    _seed_library_track(test_db, track_id="trk-1", artist="Madonna", title="Lucky Star")
    _create_req(test_db, req_id="req-1", artist="Madonna", title="Lucky Star - US ReMix Version")
    _seed_playlist_missing(test_db, playlist_id="pl-1", mode="track", artist="Kanye West", title="Runaway")

    assert run_startup_playlist_request_cleanup(test_db) is True
    assert test_db.get_kv(CLEANUP_KV_KEY) is not None
    assert test_db.get_request("req-1")["status"] == RequestStatus.PROCESSING.value
    assert test_db.get_missing_tracks("pl-1")[0]["list_applied_at"] is None

    # Seed new candidates after the first run; a second run must be a no-op.
    _create_req(test_db, req_id="req-2", artist="Madonna", title="Lucky Star - Dub Version")
    _seed_playlist_missing(test_db, playlist_id="pl-2", mode="track", artist="Daft Punk", title="One More Time")

    assert run_startup_playlist_request_cleanup(test_db) is False
    assert start_startup_playlist_request_cleanup(test_db) is None
    assert test_db.get_request("req-2")["status"] == RequestStatus.AVAILABLE.value
    assert test_db.get_missing_tracks("pl-2")[0]["list_applied_at"] is not None


def test_skipped_in_lidarr_mode(test_db: Database) -> None:
    test_db.update_media_management_settings({"library_mode": "lidarr"})
    _seed_library_track(test_db, track_id="trk-1", artist="Madonna", title="Lucky Star")
    _create_req(test_db, req_id="req-1", artist="Madonna", title="Lucky Star - US ReMix Version")
    _seed_playlist_missing(test_db, playlist_id="pl-1", mode="track", artist="Kanye West", title="Runaway")

    assert run_startup_playlist_request_cleanup(test_db) is False
    assert start_startup_playlist_request_cleanup(test_db) is None
    assert test_db.get_kv(CLEANUP_KV_KEY) is None
    assert test_db.get_request("req-1")["status"] == RequestStatus.AVAILABLE.value
    assert test_db.get_missing_tracks("pl-1")[0]["list_applied_at"] is not None


def test_cli_start_core_workers_invokes_playlist_request_cleanup() -> None:
    src = inspect.getsource(cli._start_core_workers)
    assert "start_startup_playlist_request_cleanup" in src
