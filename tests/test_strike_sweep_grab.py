"""Regression tests for Soulseek cooldowns and offline-peer handling across all grab paths."""

from datetime import datetime, timedelta, timezone
import logging
from typing import Any
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
import pytest

from trackseerr import delay_gate, pending_worker
from trackseerr.acquisition_coordinator import AcquisitionCoordinator
from trackseerr.api.app import create_app
from trackseerr.api.dependencies import get_config, get_db
from trackseerr.auth import create_session_token, get_or_create_secret_key
from trackseerr.clients.acquisition.base import PeerUnavailableError
from trackseerr.config import Config
from trackseerr.item_history import GrabTrigger
from trackseerr.models import (
    AcquisitionSearchResult,
    DownloadClientConfig,
    DownloadDriverType,
    MusicRequest,
    RequestStatus,
)
from trackseerr.storage import Database

T0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)


@pytest.fixture
def test_db():
    db = Database(":memory:")
    yield db
    db.close()


@pytest.fixture
def test_config(tmp_path):
    return Config(
        plex_url="http://127.0.0.1:32400",
        plex_token="test-token",
        data_dir=str(tmp_path),
        auto_approve_requests=True,
    )


@pytest.fixture
def app_and_client(test_db, test_config):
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


def _slskd_client(db: Database, cid: str = "cl-slskd", extra_settings_json: str | None = None) -> dict[str, Any]:
    return db.create_download_client(
        DownloadClientConfig(
            id=cid,
            name=cid,
            driver_type=DownloadDriverType.SLSKD,
            host_url="http://slskd:5030",
            priority=1,
            enabled=True,
            extra_settings_json=extra_settings_json,
        )
    )


def _slskd_candidate(
    user: str = "bob",
    filename: str = "Music/song.flac",
    title: str = "Artist - Song [FLAC]",
    artist: str = "Artist",
) -> AcquisitionSearchResult:
    encoded = filename.replace("/", "%2F")
    return AcquisitionSearchResult(
        download_id=f"{user}::{encoded}",
        title=title,
        artist=artist,
        item_type="track",
        source="slskd",
        protocol="slskd",
        size_bytes=25 * 1024 * 1024,
        extra={
            "username": user,
            "filename": filename,
            "peer": {"has_free_slot": True, "queue_length": 0, "upload_speed": 1000},
        },
    )


def _park_slskd_pending(
    db: Database,
    *,
    user: str = "bob",
    track_id: str | None = "trk-1",
    request_id: str | None = "req-1",
) -> dict[str, Any]:
    cand = _slskd_candidate(user=user)
    added_at = T0.isoformat().replace("+00:00", "Z")
    release_at = (T0 - timedelta(minutes=1)).isoformat().replace("+00:00", "Z")
    return db.upsert_pending_release(
        {
            "item_key": f"track:{track_id}" if track_id else "req:req-1",
            "title": cand.title,
            "artist_name": cand.artist,
            "item_type": "track",
            "track_id": track_id,
            "request_id": request_id,
            "quality": "FLAC 16bit",
            "added_at": added_at,
            "release_at": release_at,
            "payload": {
                "candidate": delay_gate.candidate_to_dict(cand),
                "score": 100,
                "item_title": "Song",
                "trigger": GrabTrigger("request").to_dict(),
            },
        }
    )


def test_pending_cooling_candidate_is_dropped(test_db):
    _slskd_client(test_db)
    test_db.upsert_user("u1", "alice", "alice@example.com")
    test_db.create_request(
        MusicRequest(
            id="req-1",
            user_id="u1",
            item_type="track",
            title="Song",
            artist="Artist",
            status=RequestStatus.PROCESSING,
        )
    )
    _park_slskd_pending(test_db, user="bob", track_id="trk-1", request_id="req-1")
    test_db.record_slskd_user_strike("bob", "Peer offline")

    driver = MagicMock()
    with patch("trackseerr.acquisition_coordinator.get_acquisition_driver", return_value=driver):
        stats = pending_worker.release_due(test_db, now=T0)

    assert stats["dropped"] == 1
    assert stats["released"] == 0
    assert test_db.list_pending_releases() == []
    driver.download.assert_not_called()


def test_pending_peer_offline_drops_without_counting_and_researches(test_db, caplog):
    _slskd_client(test_db)
    test_db.upsert_user("u1", "alice", "alice@example.com")
    test_db.create_request(
        MusicRequest(
            id="req-1",
            user_id="u1",
            item_type="track",
            title="Song",
            artist="Artist",
            status=RequestStatus.PROCESSING,
        )
    )
    row = _park_slskd_pending(test_db, user="bob", track_id="trk-1", request_id="req-1")

    driver = MagicMock()
    driver.download.side_effect = PeerUnavailableError("Soulseek user bob is offline", username="bob")

    with caplog.at_level(logging.INFO), \
            patch("trackseerr.acquisition_coordinator.get_acquisition_driver", return_value=driver), \
            patch("trackseerr.acquisition_worker._research_after_failure") as research:
        result = pending_worker.grab_pending(test_db, row)

    assert result["success"] is False
    assert result["peer_unavailable"] is True
    assert test_db.list_pending_releases() == []
    assert test_db.slskd_cooldown("bob::Music%2Fsong.flac") is not None
    research.assert_called_once()
    call_db, call_item, call_reason = research.call_args.args
    assert call_db is test_db
    assert call_item == {
        "id": row["id"],
        "track_id": "trk-1",
        "album_id": None,
        "request_id": "req-1",
    }
    assert call_reason == "peer offline"
    assert f"Dropped pending release {row['id']}: Soulseek user bob is offline" in caplog.text


def test_manual_grab_offline_peer_records_cooldown_and_400(app_and_client, test_db, test_config):
    _, client = app_and_client
    headers = _admin_headers(test_db, test_config)
    _slskd_client(test_db, cid="slskd-1", extra_settings_json='{"offline_cooldown_minutes": 45}')

    driver = MagicMock()
    driver.download.side_effect = PeerUnavailableError("Soulseek user bob is offline", username="bob")

    grab_payload = {
        "release": {
            "id": "bob::Music%2Fsong.flac",
            "title": "Artist - Song [FLAC]",
            "indexer_name": "slskd",
            "protocol": "p2p",
            "size_bytes": 25_000_000,
            "parsed_quality": "FLAC 16bit",
            "is_acceptable": True,
            "score": 900,
            "meets_cutoff": True,
            "extra": {"username": "bob", "filename": "Music/song.flac", "size": 25_000_000},
        },
        "artist": "Artist",
        "title": "Song",
        "client_id": "slskd-1",
    }

    with patch("trackseerr.api.routes.acquisition.get_acquisition_driver", return_value=driver):
        resp = client.post("/api/acquisition/grab", headers=headers, json=grab_payload)

    assert resp.status_code == 400
    assert resp.json()["detail"] == "Soulseek user bob is offline right now — pick another result"
    cooldown = test_db.slskd_cooldown("bob::Music%2Fsong.flac")
    assert cooldown is not None
    assert cooldown["reason"] == "Peer offline"


def test_fallback_exhausted_sets_request_outcome(test_db):
    _slskd_client(test_db, cid="slskd-1")
    test_db.upsert_user("u1", "alice", "alice@example.com")
    test_db.create_request(
        MusicRequest(
            id="req-1",
            user_id="u1",
            item_type="track",
            title="Song",
            artist="Artist",
            status=RequestStatus.PROCESSING,
        )
    )
    bob = _slskd_candidate(user="bob", filename="Music/song1.flac")
    ann = _slskd_candidate(user="ann", filename="Music/song2.flac")

    def fake_download(cand: AcquisitionSearchResult) -> str:
        user = (cand.extra or {}).get("username")
        raise PeerUnavailableError(f"Soulseek user {user} is offline", username=user)

    driver = MagicMock()
    driver.download.side_effect = fake_download

    coordinator = AcquisitionCoordinator()
    with patch.object(coordinator, "search_with_fallback", return_value=[bob, ann]), \
            patch("trackseerr.acquisition_coordinator.get_acquisition_driver", return_value=driver):
        res = coordinator.search_and_grab(
            artist="Artist",
            title="Song",
            item_type="track",
            request_id="req-1",
            db=test_db,
            trigger=GrabTrigger("request"),
        )

    assert res["success"] is False
    assert res["peer_unavailable"] is True
    req = test_db.get_request("req-1")
    assert req["status_reason"] == "peer_offline"
    assert req["status_message"] == "Every Soulseek user with this song was offline; will try again"


def test_manual_banned_term_fallback_keeps_flagged_cooling_result(app_and_client, test_db, test_config):
    _, client = app_and_client
    headers = _admin_headers(test_db, test_config)
    _slskd_client(test_db, cid="slskd-1")
    test_db.record_slskd_user_strike("bob", "Peer offline")

    bob_cand = _slskd_candidate(
        user="bob",
        filename="Music/Nightlight.flac",
        title="UniqueBannedArtist - Nightlight [FLAC]",
        artist="UniqueBannedArtist",
    )

    sl_driver = MagicMock()

    def fake_search(artist: str, title: str | None = None, album: str | None = None, **kwargs: Any):
        if kwargs.get("query_text"):
            return [bob_cand]
        return []

    sl_driver.search.side_effect = fake_search

    with patch("trackseerr.acquisition_coordinator.get_acquisition_driver", return_value=sl_driver):
        resp = client.post(
            "/api/acquisition/search",
            headers=headers,
            json={"artist": "UniqueBannedArtist", "title": "Nightlight"},
        )

    assert resp.status_code == 200
    releases = resp.json()["results"]
    assert len(releases) == 1
    rel = releases[0]
    assert rel["id"] == "bob::Music%2FNightlight.flac"
    assert rel["is_acceptable"] is False
    assert rel["blocklist"]["reason"] == "Cooling down: Peer offline"
    assert rel["rejection_reasons"][0] == "Blocklisted: Cooling down: Peer offline"
