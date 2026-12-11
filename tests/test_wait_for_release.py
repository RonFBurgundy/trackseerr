"""Regression tests for skipping unreleased albums and requests in search/sweep paths."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from trackseerr.api.routes.requests import _native_dispatch_one
from trackseerr.backlog_worker import WantedBacklogWorker, _SweepCollect
from trackseerr.config import Config
from trackseerr.models import MusicRequest, RequestStatus
from trackseerr.request_submission import submit_track_request
from trackseerr.storage import Database


@pytest.fixture
def test_db():
    db = Database(":memory:")
    yield db
    db.close()


@pytest.fixture
def test_config(tmp_path):
    return Config(plex_url="http://127.0.0.1:32400", plex_token="t", data_dir=str(tmp_path))


def _seed_album_track(
    db: Database,
    *,
    artist_id: str,
    album_id: str,
    track_id: str,
    album_title: str,
    track_title: str,
    release_date: str | None = None,
    year: int | None = None,
) -> None:
    db.upsert_library_album(
        {
            "id": album_id,
            "artist_id": artist_id,
            "title": album_title,
            "release_date": release_date,
            "year": year,
            "monitored": True,
        }
    )
    db.upsert_library_track(
        {
            "id": track_id,
            "album_id": album_id,
            "artist_id": artist_id,
            "title": track_title,
            "monitored": True,
        }
    )


def _setup_native_mode(db: Database) -> None:
    db.update_media_management_settings({"library_mode": "native"})
    db.create_download_client(
        {
            "id": "dc-1",
            "name": "qbit",
            "client_type": "qbittorrent",
            "host": "http://localhost:8080",
            "enabled": True,
        }
    )
    db.create_indexer(
        {
            "id": "idx-1",
            "name": "prowlarr",
            "indexer_type": "torznab",
            "url": "http://localhost:9696",
            "api_key": "k",
            "enabled": True,
        }
    )


def test_missing_catalog_skips_future_album(test_db: Database) -> None:
    """ISO-with-time future and future year-only are excluded; past, NULL, and this year's year-only are included."""
    today = datetime.now(timezone.utc).date()
    future_iso = f"{(today + timedelta(days=30)).isoformat()}T08:00:00Z"
    past_iso = (today - timedelta(days=30)).isoformat()

    test_db.upsert_library_artist({"id": "art-1", "name": "Test Artist", "monitored": True})
    _seed_album_track(
        test_db,
        artist_id="art-1",
        album_id="alb-future-iso",
        track_id="trk-future-iso",
        album_title="Future ISO",
        track_title="Future ISO Track",
        release_date=future_iso,
    )
    _seed_album_track(
        test_db,
        artist_id="art-1",
        album_id="alb-past",
        track_id="trk-past",
        album_title="Past Album",
        track_title="Past Track",
        release_date=past_iso,
    )
    _seed_album_track(
        test_db,
        artist_id="art-1",
        album_id="alb-null",
        track_id="trk-null",
        album_title="Null Date Album",
        track_title="Null Date Track",
        release_date=None,
        year=None,
    )
    _seed_album_track(
        test_db,
        artist_id="art-1",
        album_id="alb-future-yr",
        track_id="trk-future-yr",
        album_title="Future Year",
        track_title="Future Year Track",
        release_date=None,
        year=today.year + 2,
    )
    _seed_album_track(
        test_db,
        artist_id="art-1",
        album_id="alb-this-yr",
        track_id="trk-this-yr",
        album_title="This Year",
        track_title="This Year Track",
        release_date=None,
        year=today.year,
    )

    rows = test_db.get_monitored_missing_catalog_tracks(limit=50)
    ids = {r["track_id"] for r in rows}
    assert ids == {"trk-past", "trk-null", "trk-this-yr"}


def test_search_all_missing_skips_future_but_explicit_ids_do_not(test_db: Database) -> None:
    """Bulk search-all missing skips unreleased albums, while explicit track_ids and Wanted list UI keep them."""
    today = datetime.now(timezone.utc).date()
    future_iso = f"{(today + timedelta(days=45)).isoformat()}T08:00:00Z"
    past_iso = (today - timedelta(days=10)).isoformat()

    test_db.upsert_library_artist({"id": "art-2", "name": "Artist Two", "monitored": True})
    _seed_album_track(
        test_db,
        artist_id="art-2",
        album_id="alb-fut",
        track_id="trk-fut",
        album_title="Unreleased",
        track_title="Future Song",
        release_date=future_iso,
    )
    _seed_album_track(
        test_db,
        artist_id="art-2",
        album_id="alb-rel",
        track_id="trk-rel",
        album_title="Released",
        track_title="Released Song",
        release_date=past_iso,
    )

    bulk_targets = test_db.list_wanted_search_targets(kind="missing")
    assert {r["track_id"] for r in bulk_targets} == {"trk-rel"}

    explicit_targets = test_db.list_wanted_search_targets(track_ids=["trk-fut"])
    assert [r["track_id"] for r in explicit_targets] == ["trk-fut"]

    ui_rows, ui_total = test_db.list_wanted("missing", page=1, page_size=50, sort_key="artist", sort_dir="asc")
    assert ui_total == 2
    assert {r["track_id"] for r in ui_rows} == {"trk-fut", "trk-rel"}


def test_auto_approved_request_for_future_album_skips_search(
    test_db: Database, test_config: Config, caplog: pytest.LogCaptureFixture
) -> None:
    """Auto-approved submission and manual approval dispatch skip immediate search for unreleased albums."""
    _setup_native_mode(test_db)
    admin = test_db.upsert_user("admin-1", "admin_user", "admin@plex.tv", is_admin=True)
    future_day = (datetime.now(timezone.utc).date() + timedelta(days=60)).isoformat()
    future_iso = f"{future_day}T08:00:00Z"

    caplog.set_level("INFO")
    with (
        patch("trackseerr.request_submission.seed_request_catalog") as mock_sub_seed,
        patch("trackseerr.request_submission.acquisition_coordinator.search_and_grab") as mock_sub_grab,
    ):
        sub = submit_track_request(
            test_db,
            test_config,
            admin,
            title="Private Lives",
            artist="Death from Above 1979",
            album="Private Lives",
            item_type="album",
            release_date=future_iso,
        )
        mock_sub_seed.assert_called_once()
        mock_sub_grab.assert_not_called()

    assert not sub.grabbed
    assert sub.request["status"] == RequestStatus.PROCESSING.value
    assert f"Not released until {future_day}; will search after release" in caplog.text

    caplog.clear()
    with (
        patch("trackseerr.api.routes.requests.seed_request_catalog"),
        patch("trackseerr.api.routes.requests.acquisition_coordinator.search_and_grab") as mock_disp_grab,
    ):
        _native_dispatch_one(test_db, sub.request, actor_user_id=admin["id"])
        mock_disp_grab.assert_not_called()

    assert f"Not released until {future_day}; will search after release" in caplog.text


def test_sweep_skips_request_until_release(test_db: Database) -> None:
    """Backlog sweep skips approved requests whose release date or linked catalog album is in the future."""
    _setup_native_mode(test_db)
    admin = test_db.upsert_user("admin-1", "admin_user", "admin@plex.tv", is_admin=True)
    today = datetime.now(timezone.utc).date()
    future_iso = f"{(today + timedelta(days=20)).isoformat()}T08:00:00Z"
    past_iso = (today - timedelta(days=5)).isoformat()

    req_direct = test_db.create_request(
        MusicRequest(
            id="req-future-direct",
            user_id=admin["id"],
            item_type="album",
            title="Future Direct",
            artist="Engelwood",
            album="Future Direct",
            status=RequestStatus.PROCESSING,
            release_date=future_iso,
        )
    )

    test_db.upsert_library_artist({"id": "art-cat", "name": "Catalog Artist", "monitored": False})
    test_db.upsert_library_album(
        {
            "id": "alb-cat-future",
            "artist_id": "art-cat",
            "title": "Catalog Future",
            "release_date": future_iso,
            "monitored": False,
        }
    )
    req_linked = test_db.create_request(
        MusicRequest(
            id="req-future-linked",
            user_id=admin["id"],
            item_type="album",
            title="Catalog Future",
            artist="Catalog Artist",
            album="Catalog Future",
            status=RequestStatus.PROCESSING,
            release_date=None,
        )
    )
    test_db.set_request_catalog(req_linked["id"], status="matched", album_id="alb-cat-future")

    req_released = test_db.create_request(
        MusicRequest(
            id="req-released",
            user_id=admin["id"],
            item_type="album",
            title="Already Out",
            artist="Released Artist",
            album="Already Out",
            status=RequestStatus.PROCESSING,
            release_date=past_iso,
        )
    )

    worker = WantedBacklogWorker()
    ctx = _SweepCollect(db=test_db, stats={})
    unfulfilled = worker._collect_unfulfilled_requests(ctx)
    worker._append_request_items(ctx, unfulfilled)
    assert [item[4] for item in ctx.items_to_search] == [req_released["id"]]

    # Once the release date arrives (moves to past), the sweep includes req_direct.
    test_db.conn.execute(
        "UPDATE music_requests SET release_date = ? WHERE id = ?",
        (past_iso, req_direct["id"]),
    )
    test_db.conn.commit()
    ctx2 = _SweepCollect(db=test_db, stats={})
    unfulfilled2 = worker._collect_unfulfilled_requests(ctx2)
    worker._append_request_items(ctx2, unfulfilled2)
    assert {item[4] for item in ctx2.items_to_search} == {req_released["id"], req_direct["id"]}


def test_inconsistency6_unreleased_deferral_records_outcome_idempotently(
    test_db: Database,
    test_config: Config,
) -> None:
    """INCONSISTENCY-6: All three unreleased deferral paths record status_reason/status_message idempotently."""
    _setup_native_mode(test_db)
    admin = test_db.upsert_user("admin-1", "admin_user", "admin@plex.tv", is_admin=True)
    future_day = (datetime.now(timezone.utc).date() + timedelta(days=35)).isoformat()
    future_iso = f"{future_day}T08:00:00Z"
    expected_msg = f"Waiting for release on {future_day}"

    # 1. request_submission._native_followup records outcome
    with (
        patch("trackseerr.request_submission.seed_request_catalog"),
        patch("trackseerr.request_submission.acquisition_coordinator.search_and_grab") as mock_sub_grab,
    ):
        sub = submit_track_request(
            test_db,
            test_config,
            admin,
            title="Upcoming One",
            artist="Artist Future",
            album="Upcoming One",
            item_type="album",
            release_date=future_iso,
        )
        mock_sub_grab.assert_not_called()

    saved_sub = test_db.get_request(sub.request["id"])
    assert saved_sub is not None
    assert saved_sub["status_reason"] == "unreleased"
    assert saved_sub["status_message"] == expected_msg
    assert saved_sub["next_attempt_at"] is None

    # 2. requests._native_dispatch_one records outcome for manually approved future request
    manual_req = test_db.create_request(
        MusicRequest(
            id="req-inc6-dispatch",
            user_id=admin["id"],
            item_type="album",
            title="Upcoming Two",
            artist="Artist Future",
            album="Upcoming Two",
            status=RequestStatus.PROCESSING,
            release_date=future_iso,
        )
    )
    with (
        patch("trackseerr.api.routes.requests.seed_request_catalog"),
        patch("trackseerr.api.routes.requests.acquisition_coordinator.search_and_grab") as mock_disp_grab,
    ):
        _native_dispatch_one(test_db, manual_req, actor_user_id=admin["id"])
        mock_disp_grab.assert_not_called()

    saved_disp = test_db.get_request(manual_req["id"])
    assert saved_disp is not None
    assert saved_disp["status_reason"] == "unreleased"
    assert saved_disp["status_message"] == expected_msg
    assert saved_disp["next_attempt_at"] is None

    # 3. backlog_worker._append_request_items records outcome on first sweep, does not rewrite on second sweep
    sweep_req = test_db.create_request(
        MusicRequest(
            id="req-inc6-sweep",
            user_id=admin["id"],
            item_type="album",
            title="Upcoming Three",
            artist="Artist Future",
            album="Upcoming Three",
            status=RequestStatus.PROCESSING,
            release_date=future_iso,
        )
    )
    worker = WantedBacklogWorker()
    ctx1 = _SweepCollect(db=test_db, stats={})
    worker._append_request_items(ctx1, worker._collect_unfulfilled_requests(ctx1))
    saved_sweep = test_db.get_request(sweep_req["id"])
    assert saved_sweep is not None
    assert saved_sweep["status_reason"] == "unreleased"
    assert saved_sweep["status_message"] == expected_msg
    assert saved_sweep["next_attempt_at"] is None

    # Second sweep: every unreleased request already has the same outcome, so set_request_outcome is not called
    with patch.object(test_db, "set_request_outcome", wraps=test_db.set_request_outcome) as spy_outcome:
        ctx2 = _SweepCollect(db=test_db, stats={})
        worker._append_request_items(ctx2, worker._collect_unfulfilled_requests(ctx2))
        spy_outcome.assert_not_called()

