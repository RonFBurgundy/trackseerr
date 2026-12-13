"""Every automatic grab path (RSS, sweep, delayed grabs, requests) respects 'Getting it myself'."""

from collections.abc import Generator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from trackseerr import pending_worker
from trackseerr.api.routes.requests import _native_dispatch_one
from trackseerr.backlog_worker import RSSSyncWorker, WantedBacklogWorker
from trackseerr.models import AcquisitionSearchResult, MusicRequest, RequestStatus
from trackseerr.storage import Database

ARTIST = "Radiohead"
ALBUM = "OK Computer"


@pytest.fixture
def db(tmp_path: Path) -> Generator[Database, None, None]:
    database = Database(str(tmp_path / "grab-paths.db"))
    (tmp_path / "music").mkdir(exist_ok=True)
    database.update_media_management_settings({"root_folder_path": str(tmp_path / "music"), "library_mode": "native"})
    try:
        yield database
    finally:
        database.close()


def _seed_album(db: Database, *, album_id: str, artist: str, title: str, collecting: bool) -> None:
    artist_id = f"art-{album_id}"
    db.upsert_library_artist({"id": artist_id, "name": artist, "monitored": True})
    db.upsert_library_album(
        {"id": album_id, "artist_id": artist_id, "title": title, "year": 1997, "monitored": True}
    )
    if collecting:
        # Direct update: set_album_collecting() would also drop parked releases, which one test needs to keep.
        db.conn.execute("UPDATE library_albums SET collecting_since = '2025-01-01 00:00:00' WHERE id = ?", (album_id,))
        db.conn.commit()


def _album_request(db: Database, req_id: str, artist: str, title: str) -> None:
    user = db.upsert_user("u-1", "alice", "alice@example.com", is_admin=False)
    db.create_request(
        MusicRequest(
            id=req_id,
            user_id=user["id"],
            item_type="album",
            title=title,
            artist=artist,
            album=title,
            status=RequestStatus.PENDING,
        )
    )


def _rss_candidate(artist: str, title: str) -> AcquisitionSearchResult:
    return AcquisitionSearchResult(
        download_id=f"dl-{title}",
        title=f"{artist} - {title} [FLAC]",
        artist=artist,
        album=title,
        size_bytes=300_000_000,
        protocol="torrent",
    )


def _poll_rss(db: Database, candidates: list[AcquisitionSearchResult]) -> MagicMock:
    """Runs one RSS poll over ``candidates`` and returns the mocked ``dispatch_with_failover``."""
    db.create_indexer(
        {"id": "idx-1", "name": "Indexer", "indexer_type": "torznab", "host_url": "http://127.0.0.1:9696", "enabled": True}
    )
    indexer_driver = MagicMock()
    indexer_driver.fetch_recent.return_value = candidates
    dispatch = MagicMock(return_value=({"id": "c-1", "name": "qBit"}, "hash-1"))
    with (
        patch("trackseerr.backlog_worker._gate_search", return_value=None),
        patch("trackseerr.backlog_worker.get_indexer_driver", return_value=indexer_driver),
        patch("trackseerr.backlog_worker.get_acquisition_driver", return_value=MagicMock()),
        patch("trackseerr.backlog_worker.acquisition_coordinator.dispatch_with_failover", dispatch),
    ):
        RSSSyncWorker().poll_once(db)
    return dispatch


def test_rss_poll_skips_collecting_album_request(db: Database) -> None:
    _seed_album(db, album_id="alb-1", artist=ARTIST, title=ALBUM, collecting=True)
    _album_request(db, "req-1", ARTIST, ALBUM)

    dispatch = _poll_rss(db, [_rss_candidate(ARTIST, ALBUM)])

    dispatch.assert_not_called()
    assert db.list_pending_releases() == []


def test_rss_poll_still_grabs_other_albums(db: Database) -> None:
    _seed_album(db, album_id="alb-1", artist=ARTIST, title=ALBUM, collecting=True)
    _seed_album(db, album_id="alb-2", artist=ARTIST, title="Kid A", collecting=False)
    _album_request(db, "req-1", ARTIST, ALBUM)
    _album_request(db, "req-2", ARTIST, "Kid A")

    dispatch = _poll_rss(db, [_rss_candidate(ARTIST, ALBUM), _rss_candidate(ARTIST, "Kid A")])

    assert dispatch.call_count == 1
    assert dispatch.call_args.args[1].title == f"{ARTIST} - Kid A [FLAC]"


def test_rss_collecting_lookup_memoised_per_poll(db: Database) -> None:
    _seed_album(db, album_id="alb-1", artist=ARTIST, title=ALBUM, collecting=True)
    worker = RSSSyncWorker()
    req = {"id": "req-1", "artist": ARTIST, "title": ALBUM, "item_type": "album"}
    cand = _rss_candidate(ARTIST, ALBUM)
    with patch("trackseerr.backlog_worker.blocks_automatic_grab", return_value={"album_id": "alb-1"}) as lookup:
        assert worker._rss_blocked_by_collecting(db, cand, req, MagicMock()) is True
        assert worker._rss_blocked_by_collecting(db, cand, req, MagicMock()) is True
    assert lookup.call_count == 1


def _sweep_item(track_id: str = "trk-1") -> tuple[Any, ...]:
    return (ARTIST, "Track 1", ALBUM, "track", None, None, None, None, track_id, "alb-1")


def test_sweep_collecting_item_not_marked_searched_and_not_paced() -> None:
    worker = WantedBacklogWorker()
    worker.pace_delay = 5.0
    db = MagicMock()
    stats = {"items_checked": 0, "items_grabbed": 0, "errors": 0, "items_collecting": 0}
    result = {"success": False, "collecting": True, "message": "Getting it myself"}
    with (
        patch("trackseerr.backlog_worker.acquisition_coordinator.search_and_grab", return_value=result),
        patch.object(worker._stop_event, "wait") as wait,
    ):
        worker._search_sweep_item(db, _sweep_item(), stats)

    assert stats["items_collecting"] == 1
    assert stats["errors"] == 0
    db.mark_tracks_searched.assert_not_called()
    wait.assert_not_called()


def test_sweep_normal_item_is_marked_searched() -> None:
    worker = WantedBacklogWorker()
    worker.pace_delay = 0.0
    db = MagicMock()
    stats = {"items_checked": 0, "items_grabbed": 0, "errors": 0, "items_collecting": 0}
    with (
        patch("trackseerr.backlog_worker.acquisition_coordinator.search_and_grab", return_value={"success": False}),
        patch("trackseerr.backlog_worker.acquisition_coordinator.soulseek_offline_flagged", return_value=False),
    ):
        worker._search_sweep_item(db, _sweep_item(), stats)
    db.mark_tracks_searched.assert_called_once_with(["trk-1"])


def test_pending_album_row_blocked_by_title_and_dropped_cleanly(db: Database, caplog: pytest.LogCaptureFixture) -> None:
    _seed_album(db, album_id="alb-1", artist=ARTIST, title=ALBUM, collecting=True)
    db.upsert_pending_release(
        {
            "item_key": "album:alb-1-by-title",
            "item_type": "album",
            "artist_name": ARTIST,
            "title": f"{ARTIST} - {ALBUM} [FLAC]",
            "album": None,  # album-type rows keep the album title in the payload item_title only
            "payload": {
                "item_title": ALBUM,
                "candidate": {"download_id": "dl-1", "title": f"{ARTIST} - {ALBUM} [FLAC]", "artist": ARTIST},
            },
            "added_at": "2026-01-01T00:00:00Z",
            "release_at": "2026-01-01T00:00:00Z",
        }
    )
    row = db.list_pending_releases()[0]

    with patch("trackseerr.acquisition_coordinator.get_acquisition_driver") as driver:
        with caplog.at_level("INFO"):
            result = pending_worker.grab_pending(db, row)
    driver.assert_not_called()

    assert result["collecting"] is True
    assert db.list_pending_releases() == []  # dropped, not restored
    assert not [r for r in caplog.records if r.levelname in {"WARNING", "ERROR"}]

    stats_row = {**row, "id": row["id"]}
    assert stats_row["attempts"] == 0


def test_release_due_counts_collecting_as_dropped_not_failed(db: Database) -> None:
    _seed_album(db, album_id="alb-1", artist=ARTIST, title=ALBUM, collecting=True)
    db.upsert_pending_release(
        {
            "item_key": "album:alb-1-by-title",
            "item_type": "album",
            "artist_name": ARTIST,
            "title": f"{ARTIST} - {ALBUM} [FLAC]",
            "payload": {"item_title": ALBUM, "candidate": {"download_id": "dl-1", "title": "x", "artist": ARTIST}},
            "added_at": "2026-01-01T00:00:00Z",
            "release_at": "2026-01-01T00:00:00Z",
        }
    )
    with patch.object(pending_worker, "stale_reason", return_value=None):
        stats = pending_worker.release_due(db)
    assert stats["failed"] == 0
    assert stats["dropped"] == 1
    assert db.list_pending_releases() == []


def test_request_gets_collecting_outcome(db: Database) -> None:
    _seed_album(db, album_id="alb-1", artist=ARTIST, title=ALBUM, collecting=True)
    _album_request(db, "req-1", ARTIST, ALBUM)
    req = db.get_request("req-1")
    assert req is not None
    result = {"success": False, "collecting": True, "message": "Getting it myself"}

    with (
        patch("trackseerr.api.routes.requests.seed_request_catalog"),
        patch("trackseerr.api.routes.requests.acquisition_coordinator.search_and_grab", return_value=result),
    ):
        _native_dispatch_one(db, req, None)

    stored = db.get_request("req-1")
    assert stored is not None
    assert stored["status_reason"] == "collecting"
    assert stored["status_message"] == "Getting it myself: the admin is buying or ripping this"


def test_collecting_outcome_cleared_on_later_grab(db: Database) -> None:
    _album_request(db, "req-1", ARTIST, ALBUM)
    db.set_request_outcome("req-1", "collecting", "Getting it myself: the admin is buying or ripping this", schedule=False)
    worker = WantedBacklogWorker()
    worker.pace_delay = 0.0
    stats = {"items_checked": 0, "items_grabbed": 0, "errors": 0, "items_collecting": 0}
    item = (ARTIST, ALBUM, ALBUM, "album", "req-1", None, None, None, None, None)

    with patch(
        "trackseerr.backlog_worker.acquisition_coordinator.search_and_grab", return_value={"success": True}
    ):
        worker._search_sweep_item(db, item, stats)

    stored = db.get_request("req-1")
    assert stored is not None
    assert stats["items_grabbed"] == 1
    assert stored["status_reason"] is None
    assert stored["status_message"] is None


def test_bug5_catalog_linked_track_request_respects_collecting_across_paths(db: Database) -> None:
    from trackseerr.acquisition_coordinator import acquisition_coordinator
    from trackseerr.config import Config
    from trackseerr.item_history import TRIGGER_REQUEST_APPROVED, GrabTrigger
    from trackseerr.request_submission import RequestSubmission, run_submission_followups

    _seed_album(db, album_id="alb-1", artist=ARTIST, title=ALBUM, collecting=True)
    db.upsert_library_track(
        {"id": "trk-1", "album_id": "alb-1", "artist_id": "art-alb-1", "title": "Airbag", "track_number": 1, "disc_number": 1}
    )
    user = db.upsert_user("u-1", "alice", "alice@example.com", is_admin=False)
    req = db.create_request(
        MusicRequest(
            id="req-cat",
            user_id=user["id"],
            item_type="track",
            title="Airbag",
            artist=ARTIST,
            album=None,
            status=RequestStatus.PROCESSING,
        )
    )
    db.set_request_catalog("req-cat", status="matched", track_id="trk-1", album_id="alb-1")

    # 1. RSS poll blocks catalog-linked track request even when request.album is None
    dispatch = _poll_rss(
        db,
        [
            AcquisitionSearchResult(
                download_id="dl-airbag",
                title=f"{ARTIST} - Airbag [FLAC]",
                artist=ARTIST,
                album=None,
                size_bytes=40_000_000,
                protocol="torrent",
            )
        ],
    )
    dispatch.assert_not_called()

    # 2. Sweep blocks via catalog track_id/album_id
    worker = WantedBacklogWorker()
    worker.pace_delay = 0.0
    db.create_indexer(
        {"id": "idx-sw", "name": "Idx", "indexer_type": "torznab", "host_url": "http://127.0.0.1:9696", "enabled": True}
    )
    db.create_download_client(
        {"id": "cl-sw", "name": "qBit", "driver_type": "qbittorrent", "host_url": "http://127.0.0.1:8080", "enabled": True}
    )
    with patch.object(acquisition_coordinator, "search_with_fallback", return_value=[]) as search_mock:
        stats = worker._sweep(db)
    assert stats["items_collecting"] >= 1
    search_mock.assert_not_called()

    # 3. Request submission followup passes catalog ids and gets blocked
    sub = RequestSubmission(request=req, status=RequestStatus.PROCESSING)
    with (
        patch("trackseerr.request_submission.native_is_configured", return_value=True),
        patch("trackseerr.request_submission._seed_catalog_quietly"),
        patch.object(acquisition_coordinator, "search_with_fallback", return_value=[]) as sub_search,
    ):
        run_submission_followups(db, user, sub, config=Config(plex_url="x", plex_token="t"))
    sub_search.assert_not_called()
    assert db.get_request("req-cat")["status_reason"] == "collecting"

    # 4. Approve dispatch passes catalog ids and gets blocked
    db.set_request_outcome("req-cat", None, None)
    with (
        patch("trackseerr.api.routes.requests.seed_request_catalog"),
        patch.object(acquisition_coordinator, "search_with_fallback", return_value=[]) as appr_search,
    ):
        _native_dispatch_one(db, req, None)
    appr_search.assert_not_called()
    assert db.get_request("req-cat")["status_reason"] == "collecting"


def test_bug11_admin_upgrade_playlist_and_retry_exempt_from_collecting(db: Database, tmp_path: Path) -> None:
    from fastapi.testclient import TestClient
    from trackseerr.acquisition_coordinator import acquisition_coordinator
    from trackseerr.api.app import create_app
    from trackseerr.api.dependencies import get_config, get_db
    from trackseerr.auth import create_session_token, get_or_create_secret_key
    from trackseerr.collecting import blocks_automatic_grab
    from trackseerr.config import Config
    from trackseerr.item_history import TRIGGER_PLAYLIST, TRIGGER_RETRY, TRIGGER_UPGRADE, GrabTrigger

    _seed_album(db, album_id="alb-1", artist=ARTIST, title=ALBUM, collecting=True)
    db.upsert_library_track(
        {"id": "trk-1", "album_id": "alb-1", "artist_id": "art-alb-1", "title": "Airbag", "track_number": 1, "disc_number": 1}
    )

    assert blocks_automatic_grab(db, GrabTrigger(TRIGGER_UPGRADE, actor_user_id="admin-1"), album_id="alb-1") is None
    # a playlist sync always carries its owner as actor, and must still respect "Getting it myself"
    assert blocks_automatic_grab(db, GrabTrigger(TRIGGER_PLAYLIST, actor_user_id="admin-1"), album_id="alb-1") is not None
    assert blocks_automatic_grab(db, GrabTrigger(TRIGGER_UPGRADE), album_id="alb-1") is not None
    assert blocks_automatic_grab(db, GrabTrigger(TRIGGER_PLAYLIST), album_id="alb-1") is not None

    # Explicit admin retry of a playlist-sourced request preserves TRIGGER_RETRY and bypasses collecting
    admin = db.upsert_user("admin-1", "admin", "admin@example.com", is_admin=True)
    db.create_request(
        MusicRequest(
            id="req-pl-retry",
            user_id=admin["id"],
            item_type="track",
            title="Airbag",
            artist=ARTIST,
            album=None,
            status=RequestStatus.PROCESSING,
            trigger=TRIGGER_PLAYLIST,
            trigger_ref="pl-1",
            trigger_label="Road Trip",
        )
    )
    db.set_request_catalog("req-pl-retry", status="matched", track_id="trk-1", album_id="alb-1")
    cfg = Config(plex_url="http://127.0.0.1:32400", plex_token="t", data_dir=str(tmp_path))
    app = create_app(db=db, config=cfg)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_config] = lambda: cfg
    client = TestClient(app)
    token = create_session_token(admin["id"], admin["username"], True, get_or_create_secret_key(data_dir=cfg.data_dir))
    db.create_session(token, admin["id"], {"auth": "test"})
    headers = {"Authorization": f"Bearer {token}"}

    with (
        patch("trackseerr.api.routes.requests.native_is_configured", return_value=True),
        patch.object(acquisition_coordinator, "search_with_fallback", return_value=[]) as retry_search,
    ):
        resp = client.post("/api/requests/req-pl-retry/retry", headers=headers)
    assert resp.status_code == 200
    assert retry_search.called
    ctx = retry_search.call_args.kwargs["context"]
    assert ctx.trigger_kind == TRIGGER_RETRY
    assert ctx.track_id == "trk-1" and ctx.album_id == "alb-1"


def test_missing_grab_trigger_is_explicit_admin_and_bypasses_collecting(db: Database) -> None:
    from trackseerr.api.routes.missing import _playlist_trigger
    from trackseerr.collecting import blocks_automatic_grab

    _seed_album(db, album_id="alb-1", artist=ARTIST, title=ALBUM, collecting=True)
    trigger = _playlist_trigger(db, {"playlist_id": None}, {"id": "admin-1", "username": "admin"})
    assert trigger.kind == "wanted"
    assert trigger.actor_user_id and trigger.ref is None
    assert blocks_automatic_grab(db, trigger, album_id="alb-1") is None


def test_backlog_sweep_closes_fulfilled_album_request_before_clearing_collecting(db: Database) -> None:
    _seed_album(db, album_id="alb-1", artist=ARTIST, title=ALBUM, collecting=True)
    db.upsert_library_track(
        {"id": "trk-1", "album_id": "alb-1", "artist_id": "art-alb-1", "title": "Airbag", "track_number": 1, "monitored": True}
    )
    db.upsert_library_file({"track_id": "trk-1", "file_path": "/m/trk-1.flac", "cutoff_met": True})
    _album_request(db, "req-alb", ARTIST, ALBUM)
    db.update_request_status("req-alb", RequestStatus.PROCESSING)
    db.set_request_catalog("req-alb", status="matched", album_id="alb-1")
    worker = WantedBacklogWorker()
    worker.pace_delay = 0.0
    from trackseerr.acquisition_coordinator import acquisition_coordinator

    with patch.object(acquisition_coordinator, "search_and_grab", return_value={"success": False}) as grab:
        worker._sweep(db)
    grab.assert_not_called()
    assert db.get_request("req-alb")["status"] == "available"


def test_rss_delay_gate_passes_catalog_ids_and_upgrade_floor(db: Database) -> None:
    from types import SimpleNamespace

    from trackseerr import delay_gate
    from trackseerr.models import QualityProfile

    _seed_album(db, album_id="alb-1", artist=ARTIST, title=ALBUM, collecting=False)
    db.upsert_library_track(
        {"id": "trk-1", "album_id": "alb-1", "artist_id": "art-alb-1", "title": "Airbag", "track_number": 1}
    )
    req = {
        "id": "req-1", "artist": ARTIST, "title": "Airbag", "album": None, "item_type": "track",
        "catalog_track_id": "trk-1", "catalog_album_id": "alb-1", "status": "available", "cutoff_met": 0,
        "current_quality": "MP3 192", "quality_profile_id": None,
    }
    cand = SimpleNamespace(artist=ARTIST, title="x", protocol="torrent")
    worker = RSSSyncWorker()
    decision = SimpleNamespace(grab=True, claimed=None, reason="")
    prof = MagicMock(spec=QualityProfile)
    with (
        patch.object(delay_gate, "apply_gate", return_value=decision) as gate,
        patch.object(delay_gate, "resolve_delay_profile", return_value={"preferred_protocol": None}),
        patch.object(delay_gate, "highest_allowed_tier", return_value=1),
        patch("trackseerr.backlog_worker.prepare_profile"),
        patch("trackseerr.backlog_worker.candidate_rank", return_value=1),
        patch("trackseerr.backlog_worker.current_upgrade_floor", return_value=42),
    ):
        worker._delay_gate_rss_candidate(db, cand, req, MagicMock(), prof, [], MagicMock())
    kw = gate.call_args.kwargs
    assert (kw["track_id"], kw["album_id"], kw["upgrade_floor"]) == ("trk-1", "alb-1", 42)
