"""Album collect state (At home copies, plan, collecting) stays consistent across merges, bulk edits and plan changes."""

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


from trackseerr.artist_repair import merge_single_album_into


def _headers(db: Database, config: Config) -> dict[str, str]:
    user = db.upsert_user("a-1", "admin_user", "u@example.com", is_admin=True)
    secret = get_or_create_secret_key(data_dir=config.data_dir)
    token = create_session_token(user_id=user["id"], username=user["username"], is_admin=True, secret_key=secret)
    db.create_session(token, user["id"], {"auth": "test"})
    return {"Authorization": f"Bearer {token}"}


def _client(db: Database, config: Config) -> TestClient:
    app = create_app(db=db, config=config)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_config] = lambda: config
    return TestClient(app)


def _album(db: Database, album_id: str) -> dict:
    row = db.get_library_album(album_id)
    assert row is not None
    return row


def _second_album(db: Database, album_id: str = "alb-2", tracks: tuple[str, ...] = ("t-x",)) -> None:
    db.upsert_library_album(
        {"id": album_id, "artist_id": "art-1", "title": "OK Computer (dup)", "monitored": True}
    )
    for i, tid in enumerate(tracks, start=1):
        db.upsert_library_track(
            {"id": tid, "album_id": album_id, "artist_id": "art-1", "title": f"Dup {i}", "track_number": i,
             "disc_number": 1, "monitored": True}
        )


# --- 1. merges carry the collect state ---------------------------------------------------------------------------


def test_merge_single_album_keeps_cd_plan_and_collecting(db: Database) -> None:
    _seed_album(db)
    _second_album(db)
    db.set_album_physical("alb-2", ["cd"], "rip")
    assert _album(db, "alb-2")["collecting_since"]
    assert merge_single_album_into(db, "alb-2", "alb-1") == "merged"
    assert db.get_library_album("alb-2") is None
    kept = _album(db, "alb-1")
    assert db.get_album_physical(["alb-1"]) == {"alb-1": ["cd"]}
    assert kept["physical_plan"] == "rip"
    assert kept["collecting_since"]


def test_merge_does_not_override_keepers_own_plan(db: Database) -> None:
    _seed_album(db)
    _second_album(db)
    db.set_album_physical("alb-1", ["vinyl"], "download")
    db.set_album_physical("alb-2", ["cd"], "none")
    assert merge_single_album_into(db, "alb-2", "alb-1") == "merged"
    assert _album(db, "alb-1")["physical_plan"] == "download"
    assert db.get_album_physical(["alb-1"])["alb-1"] == ["cd", "vinyl"]


# --- 2. unmonitoring clears collecting ---------------------------------------------------------------------------


def test_bulk_unmonitor_clears_collecting(db: Database) -> None:
    _seed_album(db)
    db.set_album_collecting("alb-1", True)
    db.bulk_set_albums_monitored(["alb-1"], False, by_hand=True)
    assert _album(db, "alb-1")["collecting_since"] is None


def test_artist_unmonitor_cascade_clears_collecting(db: Database) -> None:
    _seed_album(db)
    db.set_album_collecting("alb-1", True)
    db.set_artist_monitored("art-1", False, cascade_children=True, by_hand=True)
    assert _album(db, "alb-1")["collecting_since"] is None


# --- 3. recompute respects user intent ---------------------------------------------------------------------------


def test_recompute_leaves_plan_none_album_unmonitored(db: Database) -> None:
    _seed_album(db)
    db.set_album_physical("alb-1", ["cd"], "none")
    assert _album(db, "alb-1")["monitored"] == 0
    db.bulk_edit_library_artists(["art-1"], monitor_option="all", apply_monitor_to_albums=True)
    assert _album(db, "alb-1")["monitored"] == 0


def test_recompute_leaves_collecting_and_by_hand_albums(db: Database) -> None:
    _seed_album(db)
    db.set_album_collecting("alb-1", True)
    db.bulk_edit_library_artists(["art-1"], monitor_option="none", apply_monitor_to_albums=True)
    assert _album(db, "alb-1")["monitored"] == 1
    assert _album(db, "alb-1")["collecting_since"]


# --- 4. shared by-hand monitoring path ---------------------------------------------------------------------------


def test_collecting_on_unhydrated_album_hydrates_tracks(db: Database, config: Config) -> None:
    _seed_album(db, track_ids=())
    client = _client(db, config)
    with patch("trackseerr.api.routes.library.albums.hydrate_album_tracks") as hyd:
        res = client.put("/api/library/albums/alb-1/collecting", json={"collecting": True}, headers=_headers(db, config))
    assert res.status_code == 200, res.text
    hyd.assert_called_once()
    assert hyd.call_args.args[2] == "alb-1"


def test_collecting_monitors_unmonitored_parent_artist(db: Database, config: Config) -> None:
    _seed_album(db)
    db.set_artist_monitored("art-1", False, cascade_children=False)
    client = _client(db, config)
    with patch("trackseerr.api.routes.library.albums.hydrate_album_tracks"):
        res = client.put("/api/library/albums/alb-1/collecting", json={"collecting": True}, headers=_headers(db, config))
    assert res.status_code == 200, res.text
    assert db.get_library_artist("art-1")["monitored"]


def test_excluded_album_returns_409_on_collecting_and_physical(db: Database, config: Config) -> None:
    _seed_album(db, monitored=False)
    db.add_exclusion(scope="album", artist_name="Radiohead", title="OK Computer")
    client = _client(db, config)
    headers = _headers(db, config)
    with patch("trackseerr.api.routes.library.albums.hydrate_album_tracks"):
        assert client.put("/api/library/albums/alb-1/collecting", json={"collecting": True}, headers=headers).status_code == 409
        res = client.put("/api/library/albums/alb-1/physical", json={"formats": ["cd"], "plan": "rip"}, headers=headers)
    assert res.status_code == 409
    assert db.get_album_physical(["alb-1"]) == {}
    assert _album(db, "alb-1")["collecting_since"] is None


# --- 5. plan follows later user actions --------------------------------------------------------------------------


def test_plan_follows_collecting_off_monitored_on_and_off(db: Database, config: Config) -> None:
    _seed_album(db)
    client = _client(db, config)
    headers = _headers(db, config)
    db.set_album_physical("alb-1", ["cd"], "rip")
    with patch("trackseerr.api.routes.library.albums.hydrate_album_tracks"):
        assert client.put("/api/library/albums/alb-1/collecting", json={"collecting": False}, headers=headers).status_code == 200
        assert _album(db, "alb-1")["physical_plan"] == "download"

        db.set_album_physical("alb-1", ["cd"], "none")
        assert client.put("/api/library/albums/alb-1/monitored", json={"monitored": True}, headers=headers).status_code == 200
        assert _album(db, "alb-1")["physical_plan"] == "download"

        db.set_album_physical("alb-1", ["cd"], "rip")
        assert client.put("/api/library/albums/alb-1/monitored", json={"monitored": False}, headers=headers).status_code == 200
    assert _album(db, "alb-1")["physical_plan"] == "none"
    assert _album(db, "alb-1")["collecting_since"] is None


def test_set_album_physical_plan_has_no_side_effects(db: Database) -> None:
    _seed_album(db)
    assert db.set_album_physical_plan("alb-1", "rip")
    row = _album(db, "alb-1")
    assert row["physical_plan"] == "rip" and row["collecting_since"] is None and row["monitored"] == 1
    assert not db.set_album_physical_plan("nope", "rip")


# --- 6. bulk plan-only -------------------------------------------------------------------------------------------


def test_bulk_plan_only_keeps_formats_and_skips_albums_without_copies(db: Database, config: Config) -> None:
    _seed_album(db)
    _second_album(db)
    db.set_album_physical("alb-1", ["cd", "vinyl"], "download")
    client = _client(db, config)
    with patch("trackseerr.api.routes.library.albums.hydrate_album_tracks"):
        res = client.post(
            "/api/library/albums/bulk-edit",
            json={"album_ids": ["alb-1", "alb-2"], "physical_plan": "rip"},
            headers=_headers(db, config),
        )
    assert res.status_code == 200, res.text
    assert res.json()["albums_updated"] == 1
    assert db.get_album_physical(["alb-1", "alb-2"]) == {"alb-1": ["cd", "vinyl"]}
    assert _album(db, "alb-1")["physical_plan"] == "rip"
    assert _album(db, "alb-1")["collecting_since"]
    assert _album(db, "alb-2")["physical_plan"] is None


def test_bulk_add_does_not_reapply_existing_plan(db: Database, config: Config) -> None:
    _seed_album(db)
    db.set_album_physical("alb-1", ["cd"], "none")
    client = _client(db, config)
    with patch("trackseerr.api.routes.library.albums.hydrate_album_tracks"):
        res = client.post(
            "/api/library/albums/bulk-edit",
            json={"album_ids": ["alb-1"], "physical_formats": ["vinyl"], "physical_mode": "add"},
            headers=_headers(db, config),
        )
    assert res.status_code == 200, res.text
    assert db.get_album_physical(["alb-1"])["alb-1"] == ["cd", "vinyl"]
    row = _album(db, "alb-1")
    assert row["physical_plan"] == "none"
    assert row["monitored"] == 0


def test_bulk_edit_with_nothing_to_change_is_400(db: Database, config: Config) -> None:
    _seed_album(db)
    res = _client(db, config).post(
        "/api/library/albums/bulk-edit", json={"album_ids": ["alb-1"]}, headers=_headers(db, config)
    )
    assert res.status_code == 400


def test_bulk_plan_skips_excluded_albums(db: Database, config: Config) -> None:
    _seed_album(db)
    db.set_album_physical("alb-1", ["cd"], "none")
    db.add_exclusion(scope="album", artist_name="Radiohead", title="OK Computer")
    with patch("trackseerr.api.routes.library.albums.hydrate_album_tracks"):
        res = _client(db, config).post(
            "/api/library/albums/bulk-edit",
            json={"album_ids": ["alb-1"], "physical_plan": "rip"},
            headers=_headers(db, config),
        )
    assert res.status_code == 200, res.text
    assert res.json() == {"albums_updated": 0, "skipped_excluded": 1}
    assert _album(db, "alb-1")["physical_plan"] == "none"
