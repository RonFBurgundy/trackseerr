"""Tests for trackseerr.missing_state.annotate_monitor_state."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import pytest

from trackseerr.missing_state import annotate_monitor_state
from trackseerr.models import MusicRequest, RequestStatus
from trackseerr.storage import Database


@pytest.fixture
def db(tmp_path: Path) -> Database:
    database = Database(str(tmp_path / "missing_state.db"))
    database.upsert_user("user-1", "test_user", "u@example.com")
    database.upsert_user("admin-1", "admin_user", "a@example.com", is_admin=True)
    return database


def _seed_library_track(
    db: Database,
    *,
    track_id: str = "trk-1",
    title: str = "Karma Police",
    artist: str = "Radiohead",
    album: str = "OK Computer",
    monitored: int = 1,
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
            "monitored": monitored,
        }
    )


def _create_req(
    db: Database,
    *,
    req_id: str,
    artist: str,
    title: str,
    status: RequestStatus = RequestStatus.PROCESSING,
    catalog_track_id: Optional[str] = None,
    catalog_album_id: Optional[str] = None,
) -> None:
    db.create_request(
        MusicRequest(
            id=req_id,
            user_id="user-1",
            item_type="track",
            title=title,
            artist=artist,
            status=status,
        )
    )
    if catalog_track_id is not None:
        db.set_request_catalog(
            req_id,
            status="linked",
            track_id=catalog_track_id,
            album_id=catalog_album_id,
        )


def _seed_missing(db: Database, tracks: list[dict[str, str]], playlist_id: str = "pl-1") -> list[dict]:
    db.upsert_playlist(playlist_id, name="Mix", creator_id="admin-1")
    db.record_sync_result(playlist_id, "partial", missing_tracks=tracks)
    return db.get_missing_tracks(playlist_id=playlist_id)


def test_native_monitored_via_request_link(db: Database) -> None:
    _seed_library_track(db, track_id="trk-1", title="Airbag (2017 Remaster)", artist="Radiohead", monitored=1)
    _create_req(
        db,
        req_id="req-1",
        artist="radiohead",
        title="airbag",
        status=RequestStatus.APPROVED,
        catalog_track_id="trk-1",
        catalog_album_id="alb-trk-1",
    )
    rows = _seed_missing(db, [{"title": "Airbag", "artist": "Radiohead", "album": "OK Computer"}])
    annotated = annotate_monitor_state(db, rows)
    assert annotated[0]["monitor_state"] == "monitored"


def test_native_monitored_via_catalog_title_match(db: Database) -> None:
    _seed_library_track(db, track_id="trk-1", title="Karma Police", artist="Radiohead", monitored=1)
    _seed_library_track(db, track_id="trk-2", title="Lucky", artist="Radiohead", monitored=0)
    rows = _seed_missing(
        db,
        [
            {"title": "karma police", "artist": "Radiohead", "album": "OK Computer"},
            {"title": "Lucky", "artist": "Radiohead", "album": "OK Computer"},
        ],
    )
    annotated = {r["title"]: r["monitor_state"] for r in annotate_monitor_state(db, rows)}
    assert annotated["karma police"] == "monitored"
    assert annotated["Lucky"] == "not_monitored"


def test_native_other_version_not_counted(db: Database) -> None:
    _seed_library_track(db, track_id="trk-1", title="Song (Remix)", artist="Artist A", monitored=1)
    rows = _seed_missing(db, [{"title": "Song", "artist": "Artist A", "album": "Album"}])
    annotated = annotate_monitor_state(db, rows)
    assert annotated[0]["monitor_state"] == "not_monitored"


def test_open_request_is_requested(db: Database) -> None:
    _create_req(db, req_id="req-p", artist="Artist A", title="Pending Song", status=RequestStatus.PENDING)
    _create_req(db, req_id="req-a", artist="Artist A", title="Approved Song", status=RequestStatus.APPROVED)
    _create_req(db, req_id="req-r", artist="Artist A", title="Processing Song", status=RequestStatus.PROCESSING)
    rows = _seed_missing(
        db,
        [
            {"title": "Pending Song", "artist": "artist a"},
            {"title": "Approved Song", "artist": "Artist A"},
            {"title": "Processing Song", "artist": "Artist A"},
        ],
    )
    annotated = annotate_monitor_state(db, rows)
    assert all(r["monitor_state"] == "requested" for r in annotated)


def test_alias_target_request_is_requested(db: Database) -> None:
    db.upsert_track_alias(
        "Song (Remastered)",
        "Band",
        "alias",
        "pending",
        target_title="Song",
        target_artist="Band",
    )
    _create_req(db, req_id="req-alias-p", artist="Band", title="Song", status=RequestStatus.PENDING)
    rows = _seed_missing(db, [{"title": "Song (Remastered)", "artist": "Band"}])
    annotated = annotate_monitor_state(db, rows)
    assert annotated[0]["monitor_state"] == "requested"
    assert annotated[0]["title"] == "Song (Remastered)"


def test_approved_alias_target_request_is_requested(db: Database) -> None:
    db.upsert_track_alias(
        "Song (Remastered)",
        "Band",
        "alias",
        "approved",
        target_title="Song",
        target_artist="Band",
    )
    _create_req(db, req_id="req-alias-a", artist="Band", title="Song", status=RequestStatus.PENDING)
    rows = _seed_missing(db, [{"title": "Song (Remastered)", "artist": "Band"}])
    annotated = annotate_monitor_state(db, rows)
    assert annotated[0]["monitor_state"] == "requested"
    assert annotated[0]["title"] == "Song (Remastered)"


def test_ignore_alias_does_not_redirect(db: Database) -> None:
    db.upsert_track_alias(
        "Song (Remastered)",
        "Band",
        "ignore",
        "approved",
        target_title="Song",
        target_artist="Band",
    )
    _create_req(db, req_id="req-alias-i", artist="Band", title="Song", status=RequestStatus.PENDING)
    rows = _seed_missing(db, [{"title": "Song (Remastered)", "artist": "Band"}])
    annotated = annotate_monitor_state(db, rows)
    assert annotated[0]["monitor_state"] == "not_monitored"


def test_rejected_alias_does_not_redirect(db: Database) -> None:
    db.upsert_track_alias(
        "Song (Remastered)",
        "Band",
        "alias",
        "rejected",
        target_title="Song",
        target_artist="Band",
    )
    _create_req(db, req_id="req-alias-r", artist="Band", title="Song", status=RequestStatus.PENDING)
    rows = _seed_missing(db, [{"title": "Song (Remastered)", "artist": "Band"}])
    annotated = annotate_monitor_state(db, rows)
    assert annotated[0]["monitor_state"] == "not_monitored"


def test_available_request_without_catalog_is_not_monitored(db: Database) -> None:
    _create_req(db, req_id="req-1", artist="Artist A", title="Done Song", status=RequestStatus.AVAILABLE)
    rows = _seed_missing(db, [{"title": "Done Song", "artist": "Artist A"}])
    annotated = annotate_monitor_state(db, rows)
    assert annotated[0]["monitor_state"] == "not_monitored"


def test_grabbed_status_wins(db: Database) -> None:
    _seed_library_track(db, track_id="trk-1", title="Grabbed Song", artist="Artist A", monitored=1)
    _create_req(db, req_id="req-1", artist="Artist A", title="Grabbed Song", status=RequestStatus.PENDING)
    rows = _seed_missing(db, [{"title": "Grabbed Song", "artist": "Artist A"}])
    rows[0]["lidarr_status"] = "grabbed"
    annotated = annotate_monitor_state(db, rows)
    assert annotated[0]["monitor_state"] == "grabbed"

    db.update_media_management_settings({"library_mode": "lidarr"})
    annotated_lidarr = annotate_monitor_state(db, rows)
    assert annotated_lidarr[0]["monitor_state"] == "grabbed"


def test_lidarr_mode_uses_lidarr_status(db: Database) -> None:
    db.update_media_management_settings({"library_mode": "lidarr"})
    _seed_library_track(db, track_id="trk-1", title="Unmonitored In Lidarr", artist="Artist A", monitored=1)
    _create_req(db, req_id="req-1", artist="Artist A", title="Open Req Song", status=RequestStatus.PENDING)

    rows = _seed_missing(
        db,
        [
            {"title": "Monitored In Lidarr", "artist": "Artist A"},
            {"title": "Unmonitored In Lidarr", "artist": "Artist A"},
            {"title": "Open Req Song", "artist": "Artist A"},
        ],
    )
    rows_by_title = {r["title"]: r for r in rows}
    rows_by_title["Monitored In Lidarr"]["lidarr_status"] = "monitored"

    annotated = {r["title"]: r["monitor_state"] for r in annotate_monitor_state(db, rows)}
    assert annotated["Monitored In Lidarr"] == "monitored"
    assert annotated["Unmonitored In Lidarr"] == "not_monitored"
    assert annotated["Open Req Song"] == "requested"


def test_batch_queries(db: Database) -> None:
    artists = ["Artist One", "Artist Two", "Artist Three"]
    for idx, artist in enumerate(artists):
        _seed_library_track(db, track_id=f"trk-{idx}", title=f"Track {idx}-0", artist=artist, monitored=1)

    _create_req(db, req_id="req-batch", artist="Artist Two", title="Track 1-1", status=RequestStatus.PENDING)

    missing_payload = [
        {"title": f"Track {idx}-{n}", "artist": artist}
        for idx, artist in enumerate(artists)
        for n in range(100)
    ]
    rows = _seed_missing(db, missing_payload)
    assert len(rows) == 300

    annotated = annotate_monitor_state(db, rows)
    by_key = {(r["artist"], r["title"]): r["monitor_state"] for r in annotated}
    assert by_key[("Artist One", "Track 0-0")] == "monitored"
    assert by_key[("Artist Two", "Track 1-0")] == "monitored"
    assert by_key[("Artist Three", "Track 2-0")] == "monitored"
    assert by_key[("Artist Two", "Track 1-1")] == "requested"
    assert by_key[("Artist One", "Track 0-50")] == "not_monitored"
