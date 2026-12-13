"""Discover shows 'Getting it myself' and an admin can start it for an album that is not in the library yet."""

from collections.abc import Generator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from trackseerr.api.routes.discovery import _apply_item_status
from trackseerr.artist_profile import match_discography
from trackseerr.library_availability import get_item_availability
from trackseerr.models import MusicRequest, RequestStatus
from trackseerr.request_submission import RequestSubmission, run_submission_followups
from trackseerr.storage import Database

ARTIST = "Radiohead"
ALBUM = "OK Computer"
RS = "trackseerr.request_submission"


@pytest.fixture
def db(tmp_path: Path) -> Generator[Database, None, None]:
    database = Database(str(tmp_path / "collecting-discover.db"))
    (tmp_path / "music").mkdir(exist_ok=True)
    database.update_media_management_settings({"root_folder_path": str(tmp_path / "music"), "library_mode": "native"})
    try:
        yield database
    finally:
        database.close()


def _seed_album(db: Database, *, collecting: bool, with_file: bool = False, tracks: int = 2) -> str:
    db.upsert_library_artist({"id": "art-1", "name": ARTIST, "monitored": True})
    db.upsert_library_album(
        {"id": "alb-1", "artist_id": "art-1", "title": ALBUM, "year": 1997, "monitored": True, "total_tracks": tracks}
    )
    for n in range(1, tracks + 1):
        db.upsert_library_track(
            {"id": f"trk-{n}", "album_id": "alb-1", "artist_id": "art-1", "title": f"Song {n}", "track_number": n}
        )
    if with_file:
        for n in range(1, tracks + 1):
            db.upsert_library_file(
                {"id": f"f-{n}", "track_id": f"trk-{n}", "file_path": f"/music/{n}.flac", "quality_name": "FLAC"}
            )
    if collecting:
        db.conn.execute("UPDATE library_albums SET collecting_since = '2025-01-01 00:00:00' WHERE id = 'alb-1'")
        db.conn.commit()
    return "alb-1"


def test_album_availability_reports_collecting(db: Database) -> None:
    _seed_album(db, collecting=True)
    avail = get_item_availability(db, artist_name=ARTIST, album_title=ALBUM)
    assert avail["collecting"] is True


def test_track_availability_reports_collecting(db: Database) -> None:
    _seed_album(db, collecting=True)
    avail = get_item_availability(db, artist_name=ARTIST, track_title="Song 1")
    assert avail["collecting"] is True


def test_discovery_status_collecting_when_not_owned(db: Database) -> None:
    _seed_album(db, collecting=True)
    avail = get_item_availability(db, artist_name=ARTIST, album_title=ALBUM)
    item: dict[str, Any] = {"item_type": "album", "title": ALBUM, "artist": ARTIST}
    _apply_item_status(item, avail, {"id": "req-9", "status": "processing"})
    assert item["status"] == "collecting"
    assert item["request_id"] == "req-9"


def test_discovery_status_stays_available_when_fully_owned(db: Database) -> None:
    _seed_album(db, collecting=True, with_file=True)
    avail = get_item_availability(db, artist_name=ARTIST, album_title=ALBUM)
    item: dict[str, Any] = {"item_type": "album", "title": ALBUM, "artist": ARTIST}
    _apply_item_status(item, avail, None)
    assert item["status"] == "available"


def test_discovery_status_without_collecting_is_unchanged(db: Database) -> None:
    _seed_album(db, collecting=False)
    avail = get_item_availability(db, artist_name=ARTIST, album_title=ALBUM)
    item: dict[str, Any] = {"item_type": "album", "title": ALBUM, "artist": ARTIST}
    _apply_item_status(item, avail, None)
    assert item["status"] == "monitored"


def _lib_album(album_id: str, have: int, total: int, collecting: bool) -> dict[str, Any]:
    return {
        "id": album_id,
        "title": ALBUM,
        "year": 1997,
        "track_count": total,
        "track_file_count": have,
        "collecting": collecting,
    }


def test_profile_album_status_collecting() -> None:
    groups = {"albums": [{"id": "d1", "title": ALBUM, "release_date": "1997-05-21"}]}
    matched, library_only = match_discography(groups, [_lib_album("a1", 0, 12, True)])
    assert matched["albums"][0]["status"] == "collecting"
    assert library_only == []


def test_profile_album_partial_collecting_and_owned() -> None:
    _, partial = match_discography({}, [_lib_album("a1", 5, 12, True)])
    assert partial[0]["status"] == "collecting"
    _, owned = match_discography({}, [_lib_album("a1", 12, 12, True)])
    assert owned[0]["status"] == "in_library"
    _, plain = match_discography({}, [_lib_album("a1", 0, 12, False)])
    assert plain[0]["status"] == "missing"


# ------------------------------------------------------------------------------------------ starting it from Discover


def _submission(db: Database, user: dict[str, Any], item_type: str = "album") -> RequestSubmission:
    created = db.create_request(
        MusicRequest(
            id="req-1",
            user_id=user["id"],
            item_type=item_type,
            title=ALBUM,
            artist=ARTIST,
            album=ALBUM,
            status=RequestStatus.PROCESSING,
        )
    )
    return RequestSubmission(request=created, status=RequestStatus.PROCESSING)


def _fake_seed(db: Database) -> Any:
    def seed(_db: Database, req: dict[str, Any], **_kw: Any) -> None:
        db.upsert_library_artist({"id": "art-1", "name": ARTIST, "monitored": False})
        db.upsert_library_album(
            {"id": "alb-1", "artist_id": "art-1", "title": ALBUM, "year": 1997, "monitored": False}
        )
        db.set_request_catalog(req["id"], status="seeded", album_id="alb-1")

    return seed


def _run(db: Database, user: dict[str, Any], *, item_type: str = "album", collecting: bool = True) -> MagicMock:
    submission = _submission(db, user, item_type)
    grab = MagicMock(return_value={"success": False, "message": "none"})
    with (
        patch(f"{RS}.native_is_configured", return_value=True),
        patch(f"{RS}.seed_request_catalog", side_effect=_fake_seed(db)),
        patch(f"{RS}.get_shared_discovery_client", return_value=None),
        patch(f"{RS}.get_shared_enricher", return_value=None),
        patch(f"{RS}.notification_dispatcher"),
        patch(f"{RS}.acquisition_coordinator.search_and_grab", grab),
    ):
        run_submission_followups(db, user, submission, collecting=collecting)
    return grab


def test_admin_collecting_request_seeds_marks_and_skips_search(db: Database) -> None:
    admin = db.upsert_user("u-admin", "admin", "admin@example.com", is_admin=True)
    grab = _run(db, admin)
    grab.assert_not_called()
    assert db.album_collecting_since("alb-1")
    req = db.get_request("req-1")
    assert req["status_reason"] == "collecting"
    assert db.get_library_album("alb-1")["monitored"]


def test_non_admin_collecting_flag_is_ignored(db: Database) -> None:
    user = db.upsert_user("u-1", "alice", "alice@example.com", is_admin=False)
    grab = _run(db, user)
    grab.assert_called_once()
    assert db.album_collecting_since("alb-1") is None


def test_collecting_ignored_for_tracks(db: Database) -> None:
    admin = db.upsert_user("u-admin", "admin", "admin@example.com", is_admin=True)
    grab = _run(db, admin, item_type="track")
    grab.assert_called_once()


def test_lidarr_mode_ignores_collecting(db: Database) -> None:
    db.update_media_management_settings({"library_mode": "lidarr"})
    admin = db.upsert_user("u-admin", "admin", "admin@example.com", is_admin=True)
    submission = _submission(db, admin)
    with (
        patch(f"{RS}.dispatch_to_lidarr") as to_lidarr,
        patch(f"{RS}.seed_request_catalog") as seed,
        patch(f"{RS}.notification_dispatcher"),
    ):
        run_submission_followups(db, admin, submission, collecting=True)
    to_lidarr.assert_called_once()
    seed.assert_not_called()


def test_collecting_without_seeded_album_still_skips_search(db: Database) -> None:
    admin = db.upsert_user("u-admin", "admin", "admin@example.com", is_admin=True)
    submission = _submission(db, admin)
    grab = MagicMock()
    with (
        patch(f"{RS}.native_is_configured", return_value=True),
        patch(f"{RS}.seed_request_catalog"),
        patch(f"{RS}.get_shared_discovery_client", return_value=None),
        patch(f"{RS}.get_shared_enricher", return_value=None),
        patch(f"{RS}.notification_dispatcher"),
        patch(f"{RS}.acquisition_coordinator.search_and_grab", grab),
    ):
        run_submission_followups(db, admin, submission, collecting=True)
    grab.assert_not_called()
    assert db.get_request("req-1")["status_reason"] == "collecting"


def test_admin_discover_item_carries_library_album_id(db: Database) -> None:
    from trackseerr.api.routes.discovery import annotate_item_statuses

    _seed_album(db, collecting=False, with_file=True)
    item = {"id": "deezer:album:1", "type": "album", "title": ALBUM, "artist": ARTIST}
    admin = annotate_item_statuses([item], db=db, user={"id": 1, "is_admin": True})
    assert admin[0]["library_album_id"] == "alb-1"
    user = annotate_item_statuses([item], db=db, user={"id": 2, "is_admin": False})
    assert "library_album_id" not in user[0]


@pytest.mark.parametrize("req_status", ["pending", "approved", "processing", "available", "rejected"])
def test_items_carry_request_status(req_status: str) -> None:
    item: dict[str, Any] = {"item_type": "album", "title": ALBUM, "artist": ARTIST}
    _apply_item_status(item, None, {"id": "req-1", "status": req_status})
    assert item["request_id"] == "req-1"
    assert item["request_status"] == req_status


def test_items_without_request_have_no_request_status() -> None:
    item: dict[str, Any] = {"item_type": "album", "title": ALBUM, "artist": ARTIST}
    _apply_item_status(item, None, None)
    assert "request_id" not in item and "request_status" not in item


def test_rejected_request_status_exposed_even_when_library_has_it(db: Database) -> None:
    _seed_album(db, collecting=True)
    avail = get_item_availability(db, artist_name=ARTIST, album_title=ALBUM)
    item: dict[str, Any] = {"item_type": "album", "title": ALBUM, "artist": ARTIST}
    _apply_item_status(item, avail, {"id": "req-7", "status": "rejected"})
    assert item["request_id"] == "req-7"
    assert item["request_status"] == "rejected"


def test_core_annotations_carry_request_status() -> None:
    from trackseerr.api.routes.discovery import _copy_core_annotations

    items = [{"title": "A", "request_status": "stale"}, {"title": "B", "request_status": "stale"}]
    out = _copy_core_annotations(
        items,
        [{"status": "rejected", "request_id": "r1", "request_status": "rejected"}, {"status": "none"}],
    )
    assert out[0]["request_status"] == "rejected"
    assert "request_status" not in out[1]
