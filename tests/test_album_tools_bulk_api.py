"""Native album search, and the bulk album actions behind the artist page selection bar."""

from unittest.mock import MagicMock, patch

import pytest

from tests.test_activity_wanted import (  # noqa: F401
    _headers,
    _library,
    _lidarr_mode,
    admin_h,
    api,
    test_config,
    test_db,
    users,
)
from trackseerr.api.dependencies import get_lidarr_client
from trackseerr.backlog_worker import backlog_worker

SEARCH = "trackseerr.acquisition_coordinator.acquisition_coordinator.search_and_grab"


def _whole_album(db) -> None:
    """al-3 on a new artist: three monitored tracks, none with a file."""
    db.upsert_library_artist({"id": "ar-3", "name": "Gamma", "clean_name": "gamma", "monitored": True})
    db.upsert_library_album(
        {"id": "al-3", "artist_id": "ar-3", "title": "Third", "clean_title": "third", "year": 2005, "monitored": True}
    )
    for i in range(1, 4):
        db.upsert_library_track(
            {"id": f"t3-{i}", "album_id": "al-3", "artist_id": "ar-3", "title": f"Song {i}",
             "clean_title": f"song {i}", "track_number": i, "disc_number": 1, "monitored": True}
        )


def _user_h(db, config, users):
    return _headers(users["alice"], db, config)


def test_native_album_search_queues_wanted_rows(api, test_db, admin_h):
    _library(test_db)
    backlog_worker.pace_delay = 0
    with patch(SEARCH, return_value={"success": False, "message": "none"}) as search:
        res = api.post("/api/library/albums/al-2/search", headers=admin_h)
        assert res.status_code == 200
        assert res.json() == {"success": True, "message": "Searching for 2 songs"}
        backlog_worker.last_search_thread.join(timeout=5)
    assert {c.kwargs["track_id"] for c in search.call_args_list} == {"t-missing-b", "t-low"}


def test_native_album_search_fully_missing_uses_album_first(api, test_db, admin_h):
    _library(test_db)
    _whole_album(test_db)
    backlog_worker.pace_delay = 0
    with patch(SEARCH, return_value={"success": True, "release": "Gamma - Third [FLAC]"}) as search:
        res = api.post("/api/library/albums/al-3/search", headers=admin_h)
        assert res.json() == {"success": True, "message": "Searching for 3 songs"}
        backlog_worker.last_search_thread.join(timeout=5)
    assert search.call_count == 1
    kwargs = search.call_args.kwargs
    assert kwargs["item_type"] == "album" and kwargs["album_id"] == "al-3" and kwargs["title"] == "Third"


def test_native_album_search_nothing_wanted(api, test_db, admin_h):
    _library(test_db)
    test_db.upsert_library_album({"id": "al-4", "artist_id": "ar-1", "title": "Empty", "monitored": True})
    with patch(SEARCH) as search:
        res = api.post("/api/library/albums/al-4/search", headers=admin_h)
    assert res.status_code == 200
    assert res.json() == {"success": True, "message": "Nothing on this album is wanted"}
    search.assert_not_called()


def test_native_album_search_unknown_album_404(api, test_db, admin_h):
    assert api.post("/api/library/albums/nope/search", headers=admin_h).status_code == 404


def test_bulk_album_search(api, test_db, admin_h):
    _library(test_db)
    _whole_album(test_db)
    backlog_worker.pace_delay = 0
    with patch(SEARCH, return_value={"success": False, "message": "none"}) as search:
        res = api.post("/api/library/albums/search", json={"album_ids": ["al-1", "al-2", "al-3"]}, headers=admin_h)
        assert res.status_code == 200
        assert res.json() == {"success": True, "message": "Searching for 6 songs"}
        backlog_worker.last_search_thread.join(timeout=5)
    tracks = {c.kwargs["track_id"] for c in search.call_args_list if c.kwargs.get("item_type") == "track"}
    assert tracks == {"t-missing", "t-missing-b", "t-low", "t3-1", "t3-2", "t3-3"}


def test_bulk_album_search_1200_albums_queues_once(api, test_db, admin_h):
    _library(test_db)
    backlog_worker.pace_delay = 0
    ids = ["al-1", "al-2"] + [f"missing-{i}" for i in range(1198)]
    with patch(SEARCH, return_value={"success": False, "message": "none"}), patch.object(
        backlog_worker, "queue_wanted_search", wraps=backlog_worker.queue_wanted_search
    ) as queue:
        res = api.post("/api/library/albums/search", json={"album_ids": ids}, headers=admin_h)
        assert res.status_code == 200
        assert res.json()["success"] is True
        assert "already running" not in res.json()["message"]
        backlog_worker.last_search_thread.join(timeout=5)
    assert queue.call_count == 1


def test_bulk_album_search_validates_ids(api, admin_h):
    assert api.post("/api/library/albums/search", json={"album_ids": []}, headers=admin_h).status_code == 422
    too_many = {"album_ids": [f"a{i}" for i in range(5001)]}
    assert api.post("/api/library/albums/search", json=too_many, headers=admin_h).status_code == 422


def test_bulk_edit_collecting_on_and_off(api, test_db, admin_h):
    _library(test_db)
    test_db.set_album_monitored("al-1", False, cascade_tracks=True)
    test_db.set_album_physical_plan("al-2", "rip")
    with patch("trackseerr.api.routes.library.albums.hydrate_album_tracks"):
        on = api.post(
            "/api/library/albums/bulk-edit", json={"album_ids": ["al-1", "al-2"], "collecting": True}, headers=admin_h
        )
    assert on.status_code == 200 and on.json()["albums_updated"] == 2
    for alb in ("al-1", "al-2"):
        row = test_db.get_library_album(alb)
        assert row["collecting_since"] and row["monitored"]
    off = api.post(
        "/api/library/albums/bulk-edit", json={"album_ids": ["al-1", "al-2"], "collecting": False}, headers=admin_h
    )
    assert off.status_code == 200 and off.json()["albums_updated"] == 2
    assert not test_db.get_library_album("al-1")["collecting_since"]
    assert test_db.get_library_album("al-2")["physical_plan"] == "download"  # the single route's rip -> download


def test_bulk_edit_collecting_skips_excluded_album(api, test_db, admin_h):
    _library(test_db)
    api.post("/api/exclusions", json={"library_album_id": "al-1"}, headers=admin_h)
    with patch("trackseerr.api.routes.library.albums.hydrate_album_tracks"):
        res = api.post(
            "/api/library/albums/bulk-edit", json={"album_ids": ["al-1", "al-2"], "collecting": True}, headers=admin_h
        )
    assert res.status_code == 200
    assert res.json() == {"albums_updated": 1, "skipped_excluded": 1}


def test_bulk_edit_with_nothing_to_change_is_400(api, test_db, admin_h):
    _library(test_db)
    assert api.post("/api/library/albums/bulk-edit", json={"album_ids": ["al-1"]}, headers=admin_h).status_code == 400


def test_bulk_exclude_albums_and_skip_existing(api, test_db, admin_h):
    _library(test_db)
    first = api.post(
        "/api/library/albums/bulk-exclude", json={"album_ids": ["al-1", "nope"], "reason": "bootleg"}, headers=admin_h
    )
    assert first.status_code == 200 and first.json() == {"excluded": 1, "skipped": 1}
    assert not test_db.get_library_album("al-1")["monitored"]
    items, total = test_db.list_exclusions(scope="album")
    assert total == 1 and items[0]["title"] == "First" and items[0]["reason"] == "bootleg"
    again = api.post("/api/library/albums/bulk-exclude", json={"album_ids": ["al-1", "al-2"]}, headers=admin_h)
    assert again.json() == {"excluded": 1, "skipped": 1}
    assert test_db.list_exclusions(scope="album")[1] == 2


def test_bulk_add_to_collection_skips_existing(api, test_db, admin_h):
    _library(test_db)
    col = test_db.upsert_library_collection({"id": "col-1", "name": "Faves"})
    test_db.add_album_to_collection("col-1", "al-1")
    res = api.post(
        f"/api/library/collections/{col['id']}/albums/bulk",
        json={"album_ids": ["al-1", "al-2", "nope"]},
        headers=admin_h,
    )
    assert res.status_code == 200 and res.json() == {"added": 1, "skipped": 2}
    assert {a["id"] for a in test_db.get_collection_albums("col-1")} == {"al-1", "al-2"}
    assert api.post("/api/library/collections/zzz/albums/bulk", json={"album_ids": ["al-1"]}, headers=admin_h).status_code == 404


@pytest.mark.parametrize(
    "path,body",
    [
        ("/api/library/albums/al-1/search", None),
        ("/api/library/albums/search", {"album_ids": ["al-1"]}),
        ("/api/library/albums/bulk-edit", {"album_ids": ["al-1"], "collecting": True}),
        ("/api/library/albums/bulk-exclude", {"album_ids": ["al-1"]}),
        ("/api/library/collections/col-1/albums/bulk", {"album_ids": ["al-1"]}),
    ],
)
def test_new_routes_are_admin_only(api, test_db, test_config, users, path, body):
    _library(test_db)
    headers = _user_h(test_db, test_config, users)
    res = api.post(path, json=body, headers=headers) if body is not None else api.post(path, headers=headers)
    assert res.status_code == 403
    assert test_db.get_library_album("al-1")["monitored"]
    assert test_db.list_exclusions(scope="album")[1] == 0


@pytest.mark.parametrize(
    "path,body",
    [
        ("/api/library/albums/search", {"album_ids": ["al-1"]}),
        ("/api/library/albums/bulk-exclude", {"album_ids": ["al-1"]}),
        ("/api/library/collections/col-1/albums/bulk", {"album_ids": ["al-1"]}),
    ],
)
def test_new_routes_are_native_only(api, test_db, admin_h, path, body):
    _lidarr_mode(test_db)
    assert api.post(path, json=body, headers=admin_h).status_code == 409


def test_lidarr_album_search_unchanged(api, test_db, admin_h):
    _lidarr_mode(test_db)
    lidarr = MagicMock()
    api.app.dependency_overrides[get_lidarr_client] = lambda: lidarr
    with patch("trackseerr.api.routes.library.albums.lidarr_library.search_album") as search, patch(SEARCH) as grab:
        res = api.post("/api/library/albums/7/search", headers=admin_h)
    assert res.status_code == 200
    assert res.json() == {"success": True, "message": "Search queued in Lidarr"}
    search.assert_called_once()
    grab.assert_not_called()


def test_unreleased_album_search_queues_nothing(api, test_db, admin_h):
    _library(test_db)
    _whole_album(test_db)
    test_db.upsert_library_album(
        {"id": "al-3", "artist_id": "ar-3", "title": "Third", "year": 2999, "release_date": "2999-01-01", "monitored": True}
    )
    with patch(SEARCH) as search:
        one = api.post("/api/library/albums/al-3/search", headers=admin_h)
        bulk = api.post("/api/library/albums/search", json={"album_ids": ["al-3"]}, headers=admin_h)
    assert one.json() == {"success": True, "message": "This album isn't out yet, so it isn't searched."}
    assert bulk.status_code == 200
    search.assert_not_called()
    assert test_db.wanted_track_ids_for_albums(["al-3"]) == []


def test_b6_bulk_edit_albums_caps_dedupes_and_chunks(api, test_db, admin_h):
    from trackseerr.api.routes.library.albums import _filter_excluded_albums, _monitor_parent_artists_for_albums

    _library(test_db)
    assert api.post("/api/library/albums/bulk-edit", json={"album_ids": [], "monitored": True}, headers=admin_h).status_code == 422
    too_many = {"album_ids": [f"a{i}" for i in range(501)], "monitored": True}
    assert api.post("/api/library/albums/bulk-edit", json=too_many, headers=admin_h).status_code == 422

    # Duplicate album_ids are deduplicated before updating
    res = api.post(
        "/api/library/albums/bulk-edit",
        json={"album_ids": ["al-1", "al-1", "al-2"], "collecting": True},
        headers=admin_h,
    )
    assert res.status_code == 200
    assert res.json()["albums_updated"] == 2

    # Chunking works cleanly past SQLite's 500-item batch boundaries
    test_db.upsert_library_artist({"id": "ar-bulk", "name": "Bulk Artist", "monitored": False})
    bulk_ids = []
    for i in range(505):
        aid = f"bulk-alb-{i}"
        test_db.upsert_library_album({"id": aid, "artist_id": "ar-bulk", "title": f"Album {i}", "monitored": True})
        bulk_ids.append(aid)
    allowed, skipped = _filter_excluded_albums(test_db, bulk_ids)
    assert len(allowed) == 505 and skipped == 0
    _monitor_parent_artists_for_albums(test_db, bulk_ids)
    assert test_db.get_library_artist("ar-bulk")["monitored"] in (True, 1)


def test_nit1_b13_bulk_edit_does_not_double_count_skipped_excluded(api, test_db, admin_h):
    _library(test_db)
    api.post("/api/exclusions", json={"library_album_id": "al-1"}, headers=admin_h)
    with patch("trackseerr.api.routes.library.albums.hydrate_album_tracks"):
        res = api.post(
            "/api/library/albums/bulk-edit",
            json={"album_ids": ["al-1", "al-2"], "monitored": True, "collecting": True},
            headers=admin_h,
        )
    assert res.status_code == 200
    assert res.json() == {"albums_updated": 1, "skipped_excluded": 1}
