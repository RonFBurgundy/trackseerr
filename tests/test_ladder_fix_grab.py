"""Regression tests for Soulseek sole-source detection, attempt counting, fallback case handling, and wrong-song credit."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from trackseerr import delay_gate
from trackseerr.acquisition_coordinator import (
    AcquisitionCoordinator,
    _pin_sole_slskd_source,
    _sole_slskd_source,
)
from trackseerr.acquisition_import import _ImportJob, _PollContext
from trackseerr.acquisition_worker import AcquisitionWorker
from trackseerr.api.app import create_app
from trackseerr.api.dependencies import get_config, get_db
from trackseerr.auth import create_session_token, get_or_create_secret_key
from trackseerr.clients.acquisition.base import PeerUnavailableError
from trackseerr.config import Config
from trackseerr.item_history import GrabTrigger
from trackseerr.media_servers import refresh_scheduler
from trackseerr.models import (
    AcquisitionSearchResult,
    ActiveDownload,
    DownloadClientConfig,
    DownloadDriverType,
    DownloadStatus,
    MusicRequest,
    QualityProfile,
    QualityProfileItem,
    RequestStatus,
)
from trackseerr.quality import EvaluationResult
from trackseerr.storage import Database


@pytest.fixture(autouse=True)
def _reset_refresh_scheduler():
    refresh_scheduler.reset_for_tests()
    yield
    refresh_scheduler.reset_for_tests()


@pytest.fixture
def test_db():
    db = Database(":memory:")
    yield db
    db.close()


@pytest.fixture
def test_config(tmp_path: Path) -> Config:
    return Config(
        plex_url="http://127.0.0.1:32400",
        plex_token="test-token",
        data_dir=str(tmp_path),
        auto_approve_requests=True,
    )


@pytest.fixture
def app_and_client(test_db: Database, test_config: Config):
    app = create_app(db=test_db, config=test_config)
    app.dependency_overrides[get_db] = lambda: test_db
    app.dependency_overrides[get_config] = lambda: test_config
    return app, TestClient(app)


def _admin_headers(test_db: Database, config: Config) -> dict[str, str]:
    admin = test_db.upsert_user("admin-1", "admin_user", "admin@plex.tv", is_admin=True)
    secret = get_or_create_secret_key(data_dir=config.data_dir)
    token = create_session_token(
        user_id=admin["id"],
        username=admin["username"],
        is_admin=True,
        secret_key=secret,
    )
    test_db.create_session(token, admin["id"], {"auth": "test"})
    return {"Authorization": f"Bearer {token}"}


def _client_row(
    db: Database,
    cid: str = "slskd-1",
    driver_type: DownloadDriverType | str = DownloadDriverType.SLSKD,
    priority: int = 1,
    extra_settings_json: str | None = None,
) -> dict[str, Any]:
    return db.create_download_client(
        DownloadClientConfig(
            id=cid,
            name=cid,
            driver_type=driver_type,
            host_url="http://slskd:5030",
            priority=priority,
            enabled=True,
            extra_settings_json=extra_settings_json,
        )
    )


def _slskd_candidate(
    user: str,
    filename: str = "Music/song.flac",
    *,
    title: str = "Artist - Song [FLAC]",
    item_type: str = "track",
    download_id: str | None = None,
    has_free_slot: bool = True,
    queue_length: int = 0,
    upload_speed: int = 1000,
) -> AcquisitionSearchResult:
    encoded = filename.replace("/", "%2F")
    return AcquisitionSearchResult(
        download_id=download_id or f"{user}::{encoded}",
        title=title,
        artist="Artist",
        item_type=item_type,
        source="slskd",
        protocol="slskd",
        size_bytes=25 * 1024 * 1024,
        extra={
            "username": user,
            "filename": filename,
            "peer": {
                "has_free_slot": has_free_slot,
                "queue_length": queue_length,
                "upload_speed": upload_speed,
            },
        },
    )


def _torrent_candidate(
    download_id: str = "tor-1",
    title: str = "Artist - Song [FLAC]",
) -> AcquisitionSearchResult:
    return AcquisitionSearchResult(
        download_id=download_id,
        title=title,
        artist="Artist",
        item_type="track",
        source="torznab",
        protocol="torrent",
        seeders=5,
        size_bytes=25 * 1024 * 1024,
    )


def _lossless_profile() -> QualityProfile:
    return QualityProfile(
        id="p1",
        name="Lossless",
        cutoff="FLAC 16bit",
        items=[QualityProfileItem(quality="FLAC 16bit", allowed=True)],
    )


def _parse_utc(ts: str) -> datetime:
    return datetime.strptime(ts[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)


def _seed_track(db: Database, track_id: str, title: str = "Song") -> None:
    db.upsert_library_artist({"id": "art-1", "name": "Artist"})
    db.upsert_library_album({"id": "alb-1", "artist_id": "art-1", "title": "Album"})
    db.upsert_library_track({"id": track_id, "album_id": "alb-1", "artist_id": "art-1", "title": title})


def _eval_ok() -> EvaluationResult:
    return EvaluationResult(
        is_acceptable=True,
        parsed_quality="FLAC 16bit",
        score=900,
        rejection_reasons=[],
        meets_cutoff=True,
    )


def test_cooling_alternatives_prevent_sole_source_pin(test_db: Database):
    _client_row(test_db, cid="slskd-1", driver_type="slskd")
    _seed_track(test_db, "trk-1", "Song")
    _seed_track(test_db, "trk-2", "Other Song")
    # peer2 is currently cooling down; peer1 is still available
    test_db.record_slskd_user_strike("peer2", "Peer offline")

    peer1 = _slskd_candidate("peer1", "Music/song.flac", title="Artist - Song [FLAC]")
    peer2 = _slskd_candidate("peer2", "Music/song.flac", title="Artist - Song [FLAC]")

    grab_driver = MagicMock()
    grab_driver.download.side_effect = lambda cand: cand.download_id

    coordinator = AcquisitionCoordinator()
    with patch("trackseerr.acquisition_coordinator._search_indexers", return_value=[]), \
            patch("trackseerr.acquisition_coordinator._search_pack_index", return_value=[]), \
            patch("trackseerr.acquisition_coordinator._search_slskd", return_value=[peer1, peer2]), \
            patch("trackseerr.acquisition_coordinator.get_acquisition_driver", return_value=grab_driver), \
            patch("trackseerr.acquisition_coordinator.notification_dispatcher.dispatch"):
        res = coordinator.search_and_grab(
            artist="Artist",
            title="Song",
            item_type="track",
            track_id="trk-1",
            db=test_db,
            trigger=GrabTrigger("request"),
        )

    assert res["success"] is True
    assert test_db.get_slskd_pin(peer1.download_id) is None

    # A blocklisted non-Soulseek release also prevents pinning the remaining Soulseek user
    tor = _torrent_candidate("tor-blocked", title="Artist - Other Song (Bad Rip) [FLAC]")
    test_db.add_to_blocklist(
        source_title=tor.title,
        artist="Artist",
        release_guid=tor.download_id,
        reason="Bad release",
    )
    peer3 = _slskd_candidate("peer3", "Music/other.flac", title="Artist - Other Song [FLAC]")

    with patch("trackseerr.acquisition_coordinator._search_indexers", return_value=[tor]), \
            patch("trackseerr.acquisition_coordinator._search_pack_index", return_value=[]), \
            patch("trackseerr.acquisition_coordinator._search_slskd", return_value=[peer3]), \
            patch("trackseerr.acquisition_coordinator.get_acquisition_driver", return_value=grab_driver), \
            patch("trackseerr.acquisition_coordinator.notification_dispatcher.dispatch"):
        res2 = coordinator.search_and_grab(
            artist="Artist",
            title="Other Song",
            item_type="track",
            track_id="trk-2",
            db=test_db,
            trigger=GrabTrigger("request"),
        )

    assert res2["success"] is True
    assert test_db.get_slskd_pin(peer3.download_id) is None

    # Direct helper checks
    ev = _eval_ok()
    assert _sole_slskd_source([(peer1, ev)], {"peer2"}) is None
    assert _sole_slskd_source([(peer1, ev)], {"*non-slskd*"}) is None
    assert _sole_slskd_source([(peer1, ev)], {"peer1"}) == "peer1"


def test_true_sole_source_still_pins(test_db: Database):
    _client_row(test_db, cid="slskd-1", driver_type="slskd")
    _seed_track(test_db, "trk-rare", "Rare Song")
    rare_a = _slskd_candidate("rareuser", "Music/rare_good.flac", title="Artist - Rare Song [FLAC]")
    rare_b = _slskd_candidate("rareuser", "Music/rare_bad.flac", title="Artist - Rare Song (Corrupt) [FLAC]")
    # Another file from the SAME user is blocklisted; rareuser is still the sole source
    test_db.add_to_blocklist(
        source_title=rare_b.title,
        artist="Artist",
        release_guid=rare_b.download_id,
        reason="Corrupt file",
    )

    grab_driver = MagicMock()
    grab_driver.download.return_value = rare_a.download_id

    coordinator = AcquisitionCoordinator()
    with patch("trackseerr.acquisition_coordinator._search_indexers", return_value=[]), \
            patch("trackseerr.acquisition_coordinator._search_pack_index", return_value=[]), \
            patch("trackseerr.acquisition_coordinator._search_slskd", return_value=[rare_a, rare_b]), \
            patch("trackseerr.acquisition_coordinator.get_acquisition_driver", return_value=grab_driver), \
            patch("trackseerr.acquisition_coordinator.notification_dispatcher.dispatch"):
        res = coordinator.search_and_grab(
            artist="Artist",
            title="Rare Song",
            item_type="track",
            track_id="trk-rare",
            db=test_db,
            trigger=GrabTrigger("request"),
        )

    assert res["success"] is True
    pin = test_db.get_slskd_pin(rare_a.download_id)
    assert pin is not None
    assert pin["username"] == "rareuser"
    assert pin["filename"] == "Music/rare_good.flac"


def test_folder_candidate_never_pinned(test_db: Database):
    ev = _eval_ok()

    album_cand = _slskd_candidate(
        "folderuser",
        "Music/Album",
        title="Artist - Album [FLAC]",
        item_type="album",
        download_id="folderuser::dir::Music%2FAlbum",
    )
    _pin_sole_slskd_source(
        test_db,
        [(album_cand, ev)],
        album_cand,
        ev,
        artist="Artist",
        track_id=None,
        album_id="alb-1",
        request_id="req-1",
    )
    assert test_db.get_slskd_pin(album_cand.download_id) is None

    # Even if item_type were "track", a ::dir:: download_id must never be pinned
    dir_track_cand = _slskd_candidate(
        "folderuser",
        "Music/Album",
        title="Artist - Song [FLAC]",
        item_type="track",
        download_id="folderuser::dir::Music%2FAlbum",
    )
    _pin_sole_slskd_source(
        test_db,
        [(dir_track_cand, ev)],
        dir_track_cand,
        ev,
        artist="Artist",
        track_id="trk-1",
        album_id=None,
        request_id="req-1",
    )
    assert test_db.get_slskd_pin(dir_track_cand.download_id) is None


def test_unreliable_flag_cleared_on_rerank(test_db: Database):
    for _ in range(10):
        test_db.record_slskd_attempt("flaky")
    for _ in range(10):
        test_db.record_slskd_attempt("solid")
    for _ in range(5):
        test_db.record_slskd_success("solid")

    flaky = _slskd_candidate("flaky", "Music/song.flac")
    solid = _slskd_candidate("solid", "Music/song.flac")
    coord = AcquisitionCoordinator()
    profile = _lossless_profile()

    # Ranked alongside a reliable peer -> flaky is flagged peer_unreliable
    ranked = coord.evaluate_and_rank([flaky, solid], profile, db=test_db, item_type="track")
    assert len(ranked) == 2
    assert flaky.extra.get("peer_unreliable") is True

    # Re-ranked as the sole source -> stale peer_unreliable flag is stripped
    solo_ranked = coord.evaluate_and_rank([flaky], profile, db=test_db, item_type="track")
    assert len(solo_ranked) == 1
    assert "peer_unreliable" not in flaky.extra

    # Flag again alongside solid, then recover reliability >= 10%, then re-rank -> cleared
    coord.evaluate_and_rank([flaky, solid], profile, db=test_db, item_type="track")
    assert flaky.extra.get("peer_unreliable") is True
    test_db.record_slskd_success("flaky")  # 1/10 = 10% -> no longer < 0.10
    coord.evaluate_and_rank([flaky, solid], profile, db=test_db, item_type="track")
    assert "peer_unreliable" not in flaky.extra


def test_unreliable_flag_not_in_pending_payload(test_db: Database):
    cand = _slskd_candidate("flaky", "Music/song.flac")
    cand.extra["peer_unreliable"] = True

    serialized = delay_gate.candidate_to_dict(cand)
    assert "peer_unreliable" not in (serialized.get("extra") or {})
    assert serialized["extra"]["username"] == "flaky"
    # Original candidate object retains its in-memory extra
    assert cand.extra.get("peer_unreliable") is True

    delay_profile = {
        "id": "dp-1",
        "name": "Wait for torrent",
        "preferred_protocol": "torrent",
        "delays": {"usenet": 0, "torrent": 0, "soulseek": 60},
        "bypass_if_highest_quality": False,
        "bypass_if_above_score": None,
        "tags": [],
        "is_default": True,
    }
    ev = _eval_ok()
    decision = delay_gate.apply_gate(
        test_db,
        profile=delay_profile,
        top_tier=None,
        candidate=cand,
        result=ev,
        rank=(1, 0, 900),
        artist="Artist",
        item_title="Song",
        album=None,
        item_type="track",
        request_id="req-1",
        album_id=None,
        track_id="trk-1",
        quality_profile_id="p1",
        upgrade_floor=None,
        trigger=GrabTrigger("request"),
    )
    assert decision.grab is False
    rows = test_db.list_pending_releases()
    assert len(rows) == 1
    stored_extra = rows[0]["payload"]["candidate"].get("extra") or {}
    assert "peer_unreliable" not in stored_extra
    assert stored_extra["username"] == "flaky"


def test_offline_dispatch_counts_attempt(test_db: Database):
    _client_row(test_db, cid="slskd-1", driver_type="slskd")
    cand = _slskd_candidate("bob", "Music/song.flac")

    driver = MagicMock()
    driver.download.side_effect = PeerUnavailableError("Soulseek user bob is offline", username="bob")

    coordinator = AcquisitionCoordinator()
    with patch("trackseerr.acquisition_coordinator.get_acquisition_driver", return_value=driver):
        res = coordinator.grab_candidate(
            test_db,
            cand,
            parsed_quality="FLAC 16bit",
            score=900,
            artist="Artist",
            album=None,
            item_type="track",
            request_id=None,
            track_id="trk-1",
            album_id=None,
            trigger=GrabTrigger("request"),
        )

    assert res["success"] is False
    assert res["peer_unavailable"] is True
    assert test_db.slskd_user_reliability("bob") == {"attempts": 1, "successes": 0}
    assert test_db.slskd_cooldown("bob::Music%2Fsong.flac") is not None


def test_manual_grab_counts_attempt_and_uses_ladder(
    app_and_client, test_db: Database, test_config: Config, monkeypatch
):
    _, client = app_and_client
    headers = _admin_headers(test_db, test_config)
    monkeypatch.setenv("SLSKD_STRIKE_WINDOW_DAYS", "14")
    _client_row(
        test_db,
        cid="slskd-1",
        driver_type="slskd",
        extra_settings_json='{"ladder_minutes": [15, 45, 180]}',
    )

    def _payload(user: str, filename: str = "Music/song.flac", client_id: str | None = "slskd-1") -> dict[str, Any]:
        encoded = filename.replace("/", "%2F")
        body: dict[str, Any] = {
            "release": {
                "id": f"{user}::{encoded}",
                "title": "Artist - Song [FLAC]",
                "indexer_name": "slskd",
                "protocol": "p2p",
                "size_bytes": 25_000_000,
                "parsed_quality": "FLAC 16bit",
                "is_acceptable": True,
                "score": 900,
                "meets_cutoff": True,
                "extra": {"username": user, "filename": filename, "size": 25_000_000},
            },
            "artist": "Artist",
            "title": "Song",
        }
        if client_id is not None:
            body["client_id"] = client_id
        return body

    # 1. Offline manual grab uses configured ladder (15 min -> 45 min) and counts failed attempts
    offline_driver = MagicMock()
    offline_driver.download.side_effect = PeerUnavailableError("Soulseek user bob is offline", username="bob")

    for strike_idx, expected_min in ((1, 15), (2, 45)):
        before = datetime.now(timezone.utc)
        with patch("trackseerr.api.routes.acquisition.get_acquisition_driver", return_value=offline_driver), \
                patch.object(test_db, "record_slskd_user_strike", wraps=test_db.record_slskd_user_strike) as spy_strike:
            resp = client.post("/api/acquisition/grab", headers=headers, json=_payload("bob"))
        after = datetime.now(timezone.utc)

        assert resp.status_code == 400
        spy_strike.assert_called_once_with(
            "bob",
            "Peer offline",
            cooldowns_minutes=(15, 45, 180),
            window_days=14,
        )
        cd = test_db.slskd_cooldown("bob::Music%2Fsong.flac")
        assert cd is not None
        assert cd["strikes"] == strike_idx
        delta_before = (_parse_utc(cd["retry_after"]) - before).total_seconds() / 60.0
        delta_after = (_parse_utc(cd["retry_after"]) - after).total_seconds() / 60.0
        assert expected_min - 1.0 <= delta_before <= expected_min + 1.0
        assert expected_min - 1.0 <= delta_after <= expected_min + 1.0
        assert test_db.slskd_user_reliability("bob") == {"attempts": strike_idx, "successes": 0}

    # 2. Successful manual Soulseek grab counts a dispatch attempt
    ok_driver = MagicMock()
    ok_driver.download.return_value = "alice::Music%2Fsong.flac"
    with patch("trackseerr.api.routes.acquisition.get_acquisition_driver", return_value=ok_driver):
        resp_ok = client.post("/api/acquisition/grab", headers=headers, json=_payload("alice"))

    assert resp_ok.status_code == 200
    assert test_db.slskd_user_reliability("alice") == {"attempts": 1, "successes": 0}


def test_mixed_case_fallback_filters_user(test_db: Database):
    _client_row(test_db, cid="slskd-1", driver_type="slskd")
    _seed_track(test_db, "trk-1", "Song")
    a1 = _slskd_candidate("Alice", "Music/a1.flac", upload_speed=5000)
    a2 = _slskd_candidate("alice", "Music/a2.flac", upload_speed=4000)
    a3 = _slskd_candidate("ALICE", "Music/a3.flac", upload_speed=3000)
    bob = _slskd_candidate("bob", "Music/b.flac", upload_speed=1000)

    tried: list[str] = []

    def fake_download(cand: AcquisitionSearchResult) -> str:
        user = (cand.extra or {}).get("username", "")
        tried.append(user)
        if user.lower() == "alice":
            raise PeerUnavailableError("Soulseek user Alice is offline", username="Alice")
        return cand.download_id

    driver = MagicMock()
    driver.download.side_effect = fake_download

    coordinator = AcquisitionCoordinator()
    with patch.object(coordinator, "search_with_fallback", return_value=[a1, a2, a3, bob]), \
            patch("trackseerr.acquisition_coordinator.get_acquisition_driver", return_value=driver), \
            patch("trackseerr.acquisition_coordinator.notification_dispatcher.dispatch"):
        res = coordinator.search_and_grab(
            artist="Artist",
            title="Song",
            item_type="track",
            track_id="trk-1",
            db=test_db,
            trigger=GrabTrigger("request"),
        )

    assert res["success"] is True
    assert res["download_hash"] == bob.download_id
    # Only Alice (once) and bob should be tried; alice/ALICE variants were skipped
    assert tried == ["Alice", "bob"]


def test_peer_offline_note_cleared_after_success(test_db: Database):
    _client_row(test_db, cid="slskd-1", driver_type="slskd")
    test_db.upsert_user("u1", "alice", "alice@example.com")
    test_db.create_request(
        MusicRequest(
            id="req-off",
            user_id="u1",
            item_type="track",
            title="Song",
            artist="Artist",
            status=RequestStatus.PROCESSING,
        )
    )
    test_db.set_request_outcome(
        "req-off",
        "peer_offline",
        "Every Soulseek user with this song was offline; will try again",
        schedule=False,
    )

    cand = _slskd_candidate("onlinepeer", "Music/song.flac")
    driver = MagicMock()
    driver.download.return_value = cand.download_id

    coordinator = AcquisitionCoordinator()
    with patch.object(coordinator, "search_with_fallback", return_value=[cand]), \
            patch("trackseerr.acquisition_coordinator.get_acquisition_driver", return_value=driver), \
            patch("trackseerr.acquisition_coordinator.notification_dispatcher.dispatch"):
        res = coordinator.search_and_grab(
            artist="Artist",
            title="Song",
            item_type="track",
            request_id="req-off",
            db=test_db,
            trigger=GrabTrigger("request"),
        )

    assert res["success"] is True
    req = test_db.get_request("req-off")
    assert req is not None
    assert req["status_reason"] is None
    assert req["status_message"] is None


def test_wrong_song_discard_does_not_credit_user(test_db: Database, tmp_path: Path):
    client_cfg = _client_row(test_db, cid="slskd-1", driver_type="slskd")
    test_db.upsert_user("u1", "alice", "alice@example.com")
    test_db.upsert_library_artist({"id": "art-1", "name": "Artist"})
    test_db.upsert_library_album({"id": "alb-1", "artist_id": "art-1", "title": "Album"})
    test_db.upsert_library_track({"id": "trk-wanted", "album_id": "alb-1", "artist_id": "art-1", "title": "Wanted Song"})
    test_db.create_request(
        MusicRequest(
            id="req-w1",
            user_id="u1",
            item_type="track",
            title="Wanted Song",
            artist="Artist",
            status=RequestStatus.PROCESSING,
        )
    )

    # Path A: acquisition_import._settle_duplicate with satisfied=False
    dl_hash_a = "shady::Music%2Fwrong_a.flac"
    test_db.record_slskd_attempt("shady")
    test_db.record_slskd_user_strike("shady", "Stalled earlier")
    test_db.pin_slskd_source(
        release_id=dl_hash_a,
        track_id="trk-wanted",
        album_id=None,
        request_id="req-w1",
        username="shady",
        filename="Music/wrong_a.flac",
        size_bytes=1024,
        title="Artist - Wanted Song [FLAC]",
        artist="Artist",
        quality="FLAC 16bit",
        score=900,
    )
    dl_a = test_db.create_active_download(
        ActiveDownload(
            id="dl-wrong-a",
            request_id="req-w1",
            client_id="slskd-1",
            download_hash=dl_hash_a,
            title="Artist - Wanted Song [FLAC]",
            artist="Artist",
            item_type="track",
            status=DownloadStatus.COMPLETED.value,
            track_id="trk-wanted",
        )
    )
    fake_file_a = tmp_path / "wrong_a.flac"
    fake_file_a.write_bytes(b"fake")

    driver = MagicMock()
    driver.cleanup_completed.return_value = True
    worker = AcquisitionWorker()
    ctx = _PollContext(
        media_settings={},
        write_tags=False,
        embed_art=False,
        save_cover=False,
        plex_client=None,
        lidarr_mode=False,
    )
    job = _ImportJob(
        item=dl_a,
        download_id="dl-wrong-a",
        client_id="slskd-1",
        client_config=client_cfg,
        driver=driver,
        driver_type="slskd",
        import_mode="move",
        status_dict={"status": "completed"},
        target_lookup=dl_hash_a,
        db=test_db,
        duplicate_files=[str(fake_file_a)],
        duplicate_owned_title="Other Song",
        duplicate_is_twin=False,
    )
    worker._settle_duplicate(test_db, ctx, job)

    row_a = test_db.get_active_download("dl-wrong-a")
    assert row_a["status"] == DownloadStatus.IMPORTED.value
    assert "different song" in (row_a["error_message"] or "")
    assert test_db.slskd_user_reliability("shady") == {"attempts": 1, "successes": 0}
    assert test_db.slskd_cooldown(dl_hash_a) is not None
    assert test_db.get_slskd_pin(dl_hash_a) is not None

    # Path B: acquisition_worker._clear_parked_download with satisfied=False
    dl_hash_b = "shady2::Music%2Fwrong_b.flac"
    test_db.record_slskd_attempt("shady2")
    test_db.record_slskd_user_strike("shady2", "Stalled earlier")
    test_db.pin_slskd_source(
        release_id=dl_hash_b,
        track_id="trk-wanted",
        album_id=None,
        request_id="req-w1",
        username="shady2",
        filename="Music/wrong_b.flac",
        size_bytes=1024,
        title="Artist - Wanted Song [FLAC]",
        artist="Artist",
        quality="FLAC 16bit",
        score=900,
    )
    dl_b = test_db.create_active_download(
        ActiveDownload(
            id="dl-wrong-b",
            request_id="req-w1",
            client_id="slskd-1",
            download_hash=dl_hash_b,
            title="Artist - Wanted Song [FLAC]",
            artist="Artist",
            item_type="track",
            status=DownloadStatus.WARNING.value,
            track_id="trk-wanted",
        )
    )
    fake_file_b = tmp_path / "wrong_b.flac"
    fake_file_b.write_bytes(b"fake")

    with patch("trackseerr.acquisition_worker.get_acquisition_driver", return_value=driver), \
            patch.object(worker, "_find_duplicate_owned_title", return_value="Other Song"):
        worker._clear_parked_download(
            test_db,
            dl_b,
            [str(fake_file_b)],
            driver_type="slskd",
            import_mode="move",
            satisfied=False,
        )

    row_b = test_db.get_active_download("dl-wrong-b")
    assert row_b["status"] == DownloadStatus.IMPORTED.value
    assert "different song" in (row_b["error_message"] or "")
    assert test_db.slskd_user_reliability("shady2") == {"attempts": 1, "successes": 0}
    assert test_db.slskd_cooldown(dl_hash_b) is not None
    assert test_db.get_slskd_pin(dl_hash_b) is not None
