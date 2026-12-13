"""Tests for 'Getting it myself' (collecting_since) state, acquisition blocking, wanted queries, and API."""

from collections.abc import Generator
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from trackseerr.acquisition_coordinator import AcquisitionCoordinator
from trackseerr.activity_service import native_wanted
from trackseerr.api.app import create_app
from trackseerr.api.dependencies import get_config, get_db
from trackseerr.auth import create_session_token, get_or_create_secret_key
from trackseerr.collecting import blocks_automatic_grab
from trackseerr.config import Config
from trackseerr.item_history import (
    TRIGGER_ISSUE,
    TRIGGER_MANUAL,
    TRIGGER_REQUEST,
    TRIGGER_REQUEST_APPROVED,
    TRIGGER_RETRY,
    TRIGGER_RSS,
    TRIGGER_WANTED,
    GrabTrigger,
)
from trackseerr.models import AcquisitionSearchResult
from trackseerr.storage import Database


@pytest.fixture
def db(tmp_path: Path) -> Generator[Database, None, None]:
    database = Database(str(tmp_path / "collecting.db"))
    (tmp_path / "music").mkdir(exist_ok=True)
    database.update_media_management_settings(
        {"root_folder_path": str(tmp_path / "music"), "library_mode": "native"}
    )
    try:
        yield database
    finally:
        database.close()


@pytest.fixture
def config(tmp_path: Path) -> Config:
    return Config(plex_url="http://127.0.0.1:32400", plex_token="t", data_dir=str(tmp_path))


def _seed_album(
    db: Database,
    *,
    artist_id: str = "art-1",
    artist_name: str = "Radiohead",
    album_id: str = "alb-1",
    album_title: str = "OK Computer",
    track_ids: tuple[str, ...] = ("trk-1", "trk-2"),
    monitored: bool = True,
) -> None:
    db.upsert_library_artist({"id": artist_id, "name": artist_name, "monitored": True})
    db.upsert_library_album(
        {
            "id": album_id,
            "artist_id": artist_id,
            "title": album_title,
            "year": 1997,
            "release_date": "1997-05-21",
            "monitored": monitored,
        }
    )
    for idx, tid in enumerate(track_ids, start=1):
        db.upsert_library_track(
            {
                "id": tid,
                "album_id": album_id,
                "artist_id": artist_id,
                "title": f"Track {idx}",
                "track_number": idx,
                "disc_number": 1,
                "monitored": monitored,
            }
        )


def _cand(title: str = "Radiohead - OK Computer [FLAC]", did: str = "did-1") -> AcquisitionSearchResult:
    return AcquisitionSearchResult(
        download_id=did,
        title=title,
        artist="Radiohead",
        download_url="http://example.com/dl",
        size_bytes=1000,
        source="TestIdx",
        protocol="torrent",
        seeders=10,
    )


def _headers(db: Database, config: Config, *, admin: bool = True) -> dict[str, str]:
    user = db.upsert_user("a-1" if admin else "u-1", "admin_user" if admin else "user", "u@example.com", is_admin=admin)
    secret = get_or_create_secret_key(data_dir=config.data_dir)
    token = create_session_token(user_id=user["id"], username=user["username"], is_admin=admin, secret_key=secret)
    db.create_session(token, user["id"], {"auth": "test"})
    return {"Authorization": f"Bearer {token}"}


def _client(db: Database, config: Config) -> TestClient:
    app = create_app(db=db, config=config)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_config] = lambda: config
    return TestClient(app)


def test_set_and_clear_collecting_keeps_first_timestamp(db: Database) -> None:
    _seed_album(db)
    assert db.album_collecting_since("alb-1") is None
    assert db.set_album_collecting("missing-alb", True) is False

    assert db.set_album_collecting("alb-1", True) is True
    first_ts = db.album_collecting_since("alb-1")
    assert first_ts is not None

    db.conn.execute("UPDATE library_albums SET collecting_since = '2025-01-01 00:00:00' WHERE id = 'alb-1'")
    db.conn.commit()
    assert db.set_album_collecting("alb-1", True) is True
    assert db.album_collecting_since("alb-1") == "2025-01-01 00:00:00"

    assert db.set_album_collecting("alb-1", False) is True
    assert db.album_collecting_since("alb-1") is None


def test_setting_collecting_drops_pending_releases(db: Database) -> None:
    _seed_album(db)
    db.upsert_pending_release(
        {
            "item_key": "album:alb-1",
            "item_type": "album",
            "artist_name": "Radiohead",
            "title": "OK Computer",
            "album_id": "alb-1",
            "added_at": "2026-01-01T00:00:00Z",
            "release_at": "2099-01-01T00:00:00Z",
        }
    )
    db.upsert_pending_release(
        {
            "item_key": "track:trk-1",
            "item_type": "track",
            "artist_name": "Radiohead",
            "title": "Track 1",
            "track_id": "trk-1",
            "added_at": "2026-01-01T00:00:00Z",
            "release_at": "2099-01-01T00:00:00Z",
        }
    )
    assert db.set_album_collecting("alb-1", True) is True
    rows = db.conn.execute("SELECT id FROM pending_releases").fetchall()
    assert rows == []


@pytest.mark.parametrize("kind", [TRIGGER_WANTED, TRIGGER_REQUEST, TRIGGER_RSS])
def test_search_and_grab_skips_collecting_album_for_automatic_trigger(db: Database, kind: str) -> None:
    _seed_album(db)
    db.set_album_collecting("alb-1", True)

    coord = AcquisitionCoordinator()
    with patch.object(coord, "search_all_indexers") as mock_search, patch(
        "trackseerr.acquisition_coordinator.get_acquisition_driver"
    ) as mock_driver:
        res = coord.search_and_grab(
            artist="Radiohead",
            title="Track 1",
            album="OK Computer",
            item_type="track",
            track_id="trk-1",
            album_id="alb-1",
            db=db,
            trigger=GrabTrigger(kind),
        )

    assert res["success"] is False
    assert res["collecting"] is True
    assert "Getting it myself" in res["message"]
    mock_search.assert_not_called()
    mock_driver.assert_not_called()


def test_manual_trigger_still_grabs_collecting_album(db: Database) -> None:
    _seed_album(db)
    db.set_album_collecting("alb-1", True)

    coord = AcquisitionCoordinator()
    with patch.object(coord, "_search_and_grab", return_value={"success": True}) as mock_inner:
        res = coord.search_and_grab(
            artist="Radiohead",
            title="OK Computer",
            item_type="album",
            album_id="alb-1",
            db=db,
            trigger=GrabTrigger(TRIGGER_MANUAL),
        )

    assert res == {"success": True}
    mock_inner.assert_called_once()


def test_grab_candidate_skips_collecting_album_resolved_by_track_id(db: Database) -> None:
    _seed_album(db)
    db.set_album_collecting("alb-1", True)

    coord = AcquisitionCoordinator()
    with patch("trackseerr.acquisition_coordinator.get_acquisition_driver") as mock_driver:
        res = coord.grab_candidate(
            db,
            _cand(),
            parsed_quality="FLAC",
            score=100,
            artist="Radiohead",
            album=None,
            item_type="track",
            request_id=None,
            track_id="trk-1",
            album_id=None,
            trigger=GrabTrigger(TRIGGER_RSS),
        )

    assert res["success"] is False
    assert res["collecting"] is True
    mock_driver.assert_not_called()


def test_grab_candidate_skips_collecting_album_resolved_by_names(db: Database) -> None:
    _seed_album(db)
    db.set_album_collecting("alb-1", True)

    coord = AcquisitionCoordinator()
    with patch("trackseerr.acquisition_coordinator.get_acquisition_driver") as mock_driver:
        res = coord.grab_candidate(
            db,
            _cand(),
            parsed_quality="FLAC",
            score=100,
            artist="Radiohead",
            album="OK Computer",
            item_type="album",
            request_id=None,
            track_id=None,
            album_id=None,
            trigger=GrabTrigger(TRIGGER_WANTED),
        )

    assert res["success"] is False
    assert res["collecting"] is True
    mock_driver.assert_not_called()


def test_missing_catalog_query_excludes_collecting_album(db: Database) -> None:
    _seed_album(db, album_id="alb-1", album_title="OK Computer", track_ids=("trk-1",))
    _seed_album(db, artist_id="art-1", artist_name="Radiohead", album_id="alb-2", album_title="Kid A", track_ids=("trk-2",))
    db.set_album_collecting("alb-1", True)

    missing = db.get_monitored_missing_catalog_tracks(limit=50)
    assert [row["album_id"] for row in missing] == ["alb-2"]


def test_cutoff_catalog_query_excludes_collecting_album(db: Database) -> None:
    _seed_album(db, album_id="alb-1", album_title="OK Computer", track_ids=("trk-1",))
    _seed_album(db, artist_id="art-1", artist_name="Radiohead", album_id="alb-2", album_title="Kid A", track_ids=("trk-2",))
    db.upsert_library_file({"id": "file-1", "track_id": "trk-1", "file_path": "/music/t1.mp3", "cutoff_met": False})
    db.upsert_library_file({"id": "file-2", "track_id": "trk-2", "file_path": "/music/t2.mp3", "cutoff_met": False})
    db.set_album_collecting("alb-1", True)

    cutoff = db.get_cutoff_unmet_catalog_tracks(limit=50)
    assert [row["album_id"] for row in cutoff] == ["alb-2"]


def test_wanted_list_flags_collecting_rows(db: Database) -> None:
    _seed_album(db, album_id="alb-1", album_title="OK Computer", track_ids=("trk-1", "trk-2"))
    db.upsert_library_file({"id": "file-2", "track_id": "trk-2", "file_path": "/music/t2.mp3", "cutoff_met": False})
    db.set_album_collecting("alb-1", True)

    missing_page = native_wanted(db, "missing", page=1, page_size=50, sort_key="title", sort_dir="asc")
    assert len(missing_page["records"]) == 1
    assert missing_page["records"][0]["collecting"] is True

    cutoff_page = native_wanted(db, "cutoff", page=1, page_size=50, sort_key="title", sort_dir="asc")
    assert len(cutoff_page["records"]) == 1
    assert cutoff_page["records"][0]["collecting"] is True


def test_clear_collected_albums_when_all_monitored_tracks_have_files(db: Database) -> None:
    _seed_album(db, album_id="alb-1", track_ids=("trk-1", "trk-2"))
    db.set_album_collecting("alb-1", True)

    # Only one of two monitored tracks has a file -> stays collecting
    db.upsert_library_file({"id": "file-1", "track_id": "trk-1", "file_path": "/music/t1.mp3"})
    assert db.clear_collected_albums() == 0
    assert db.album_collecting_since("alb-1") is not None

    # Second monitored track gets a file -> clears collecting
    db.upsert_library_file({"id": "file-2", "track_id": "trk-2", "file_path": "/music/t2.mp3"})
    assert db.clear_collected_albums() == 1
    assert db.album_collecting_since("alb-1") is None


def test_put_collecting_route_sets_and_clears(db: Database, config: Config) -> None:
    _seed_album(db)
    client = _client(db, config)
    headers = _headers(db, config, admin=True)

    res_set = client.put("/api/library/albums/alb-1/collecting", json={"collecting": True}, headers=headers)
    assert res_set.status_code == 200
    body_set = res_set.json()
    assert body_set["id"] == "alb-1"
    assert body_set["collecting_since"] is not None

    res_clear = client.put("/api/library/albums/alb-1/collecting", json={"collecting": False}, headers=headers)
    assert res_clear.status_code == 200
    body_clear = res_clear.json()
    assert body_clear["id"] == "alb-1"
    assert body_clear.get("collecting_since") is None


def test_put_collecting_route_404(db: Database, config: Config) -> None:
    client = _client(db, config)
    headers = _headers(db, config, admin=True)

    res = client.put("/api/library/albums/does-not-exist/collecting", json={"collecting": True}, headers=headers)
    assert res.status_code == 404


def test_put_collecting_route_lidarr_mode_409(db: Database, config: Config) -> None:
    db.update_media_management_settings({"library_mode": "lidarr"})
    client = _client(db, config)
    headers = _headers(db, config, admin=True)

    res = client.put("/api/library/albums/alb-1/collecting", json={"collecting": True}, headers=headers)
    assert res.status_code == 409
    assert "Lidarr" in res.json()["detail"]


def test_put_collecting_route_non_admin_403(db: Database, config: Config) -> None:
    _seed_album(db)
    client = _client(db, config)
    headers = _headers(db, config, admin=False)

    res = client.put("/api/library/albums/alb-1/collecting", json={"collecting": True}, headers=headers)
    assert res.status_code == 403

def test_setting_collecting_monitors_album_and_tracks(db: Database) -> None:
    _seed_album(db, monitored=False)
    assert db.set_album_collecting("alb-1", True) is True
    assert db.get_library_album("alb-1")["monitored"] is True
    rows = db.conn.execute("SELECT monitored FROM library_tracks WHERE album_id = 'alb-1'").fetchall()
    assert rows and all(int(r["monitored"]) == 1 for r in rows)


def test_unmonitoring_album_clears_collecting(db: Database) -> None:
    _seed_album(db)
    db.set_album_collecting("alb-1", True)
    assert db.album_collecting_since("alb-1") is not None
    assert db.set_album_monitored("alb-1", False) is True
    assert db.album_collecting_since("alb-1") is None


def test_clear_collected_skips_album_without_monitored_tracks(db: Database) -> None:
    _seed_album(db, track_ids=())
    db.set_album_collecting("alb-1", True)
    assert db.clear_collected_albums() == 0
    assert db.album_collecting_since("alb-1") is not None


def test_setting_collecting_drops_idless_pending_rows_matched_by_name(db: Database) -> None:
    _seed_album(db)
    base = {"added_at": "2026-01-01T00:00:00Z", "release_at": "2099-01-01T00:00:00Z"}
    db.upsert_pending_release(
        {**base, "item_key": "n:1", "item_type": "album", "artist_name": "RADIOHEAD", "title": "ok computer"}
    )
    db.upsert_pending_release(
        {**base, "item_key": "n:2", "item_type": "track", "artist_name": "Radiohead", "title": "Karma Police",
         "album": "OK Computer"}
    )
    db.upsert_pending_release(
        {**base, "item_key": "n:3", "item_type": "album", "artist_name": "Radiohead", "title": "Kid A"}
    )
    db.set_album_collecting("alb-1", True)
    keys = [r["item_key"] for r in db.conn.execute("SELECT item_key FROM pending_releases").fetchall()]
    assert keys == ["n:3"]


def test_retry_issue_and_admin_wanted_search_bypass(db: Database) -> None:
    _seed_album(db)
    db.set_album_collecting("alb-1", True)
    for trig in (
        GrabTrigger(TRIGGER_RETRY),
        GrabTrigger(TRIGGER_ISSUE),
        GrabTrigger(TRIGGER_WANTED, actor_user_id="a-1"),
    ):
        assert blocks_automatic_grab(db, trig, album_id="alb-1") is None


def test_scheduled_wanted_and_request_approved_blocked(db: Database) -> None:
    _seed_album(db)
    db.set_album_collecting("alb-1", True)
    for trig in (GrabTrigger(TRIGGER_WANTED), GrabTrigger(TRIGGER_REQUEST_APPROVED)):
        hit = blocks_automatic_grab(db, trig, album_id="alb-1")
        assert hit is not None and hit["album_id"] == "alb-1"


def test_by_name_hits_any_collecting_edition(db: Database) -> None:
    _seed_album(db, album_id="alb-1", track_ids=("trk-1",))
    db.upsert_library_album(
        {"id": "alb-2", "artist_id": "art-1", "title": "OK Computer", "year": 2017, "monitored": True}
    )
    db.upsert_library_track(
        {"id": "trk-9", "album_id": "alb-2", "artist_id": "art-1", "title": "T", "track_number": 1,
         "disc_number": 1, "monitored": True}
    )
    db.set_album_collecting("alb-2", True)
    hit = blocks_automatic_grab(db, GrabTrigger(TRIGGER_RSS), artist="Radiohead", album="OK Computer")
    assert hit is not None and hit["album_id"] == "alb-2"
