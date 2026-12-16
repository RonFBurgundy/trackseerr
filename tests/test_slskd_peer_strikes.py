"""End-to-end tests for Soulseek peer strikes, cooldowns, and offline peer fallback."""

from unittest.mock import MagicMock, patch

import httpx
import pytest

from tests.audio_fixtures import write_mp3
from trackseerr.acquisition_coordinator import AcquisitionCoordinator
from trackseerr.acquisition_worker import AcquisitionWorker
from trackseerr.clients.acquisition.base import PeerUnavailableError
from trackseerr.clients.acquisition.slskd import SlskdDriver
from trackseerr.item_history import GrabTrigger
from trackseerr.media_servers import refresh_scheduler
from trackseerr.models import (
    AcquisitionSearchResult,
    ActiveDownload,
    DownloadClientConfig,
    DownloadDriverType,
    DownloadStatus,
    MusicRequest,
    NotificationEvent,
    QualityProfile,
    QualityProfileItem,
    RequestStatus,
)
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


def _client_row(
    db: Database,
    cid: str = "cl-slskd",
    driver_type: DownloadDriverType | str = DownloadDriverType.SLSKD,
    priority: int = 1,
    extra_settings_json: str | None = None,
) -> dict:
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


def _dl(
    db: Database,
    *,
    download_id: str = "dl-s1",
    client_id: str = "cl-slskd",
    download_hash: str = "user1::Music%2Fsong.flac",
    created_min_ago: int = 16,
    status: str = "queued",
    progress: float = 0.0,
    track_id: str | None = "trk-1",
    request_id: str | None = None,
) -> dict:
    db.conn.execute("PRAGMA foreign_keys = OFF")
    row = db.create_active_download(
        ActiveDownload(
            id=download_id,
            title="Artist - Song [FLAC]",
            artist="Artist",
            client_id=client_id,
            download_hash=download_hash,
            status=status,
            track_id=track_id,
            request_id=request_id,
        )
    )
    db.conn.execute(
        "UPDATE active_downloads SET progress = ?, "
        "created_at = datetime('now', ?), progress_updated_at = datetime('now', ?) WHERE id = ?",
        (progress, f"-{created_min_ago} minutes", f"-{created_min_ago} minutes", download_id),
    )
    db.conn.commit()
    return row


def _poll(db: Database, tmp_path, status_dict: dict, download_id: str = "dl-s1"):
    driver = MagicMock()
    driver.get_status.return_value = {"size_bytes": 1000, "error_message": None, **status_dict}
    driver.cancel.return_value = True
    driver.cleanup_completed.return_value = True
    with patch("trackseerr.acquisition_worker.get_acquisition_driver", return_value=driver):
        AcquisitionWorker().poll_once(db=db, staging_dir=str(tmp_path))
    return driver, db.get_active_download(download_id)


def test_queue_timeout_strikes_without_blocklist(test_db, tmp_path):
    _client_row(test_db)
    _dl(test_db, created_min_ago=16)
    target = {"track_id": "trk-1"}

    with patch("trackseerr.backlog_worker.backlog_worker.queue_wanted_search", return_value={"queued": 1}) as q, \
            patch.object(Database, "list_wanted_search_targets", return_value=[target]), \
            patch.object(Database, "get_library_track", return_value={"album_id": "alb-1"}), \
            patch.object(Database, "wanted_track_ids_for_albums", return_value=["trk-1"]), \
            patch("trackseerr.acquisition_worker.notification_dispatcher.dispatch") as notify:
        driver, row = _poll(
            test_db, tmp_path, {"status": "queued", "progress": 0.0, "remote_state": "Queued, Remotely"}
        )

    assert row["status"] == DownloadStatus.FAILED.value
    assert "trying another source (skipped until " in row["error_message"]
    driver.cancel.assert_called_once_with("user1::Music%2Fsong.flac")
    q.assert_called_once()
    assert q.call_args.args[1] == [target]
    assert test_db.list_blocklist() == []
    cooldown = test_db.slskd_cooldown("user1::Music%2Fsong.flac")
    assert cooldown is not None and cooldown["strikes"] == 1
    assert cooldown["retry_after"] in row["error_message"]
    notify.assert_not_called()


def test_third_strike_blocklists_peer_scope_only(test_db, tmp_path):
    _client_row(test_db)
    guid = "user1::Music%2Fsong.flac"
    test_db.record_slskd_strike(guid, "Peer never started the transfer")
    test_db.record_slskd_strike(guid, "Transfer stalled at 5%")
    _dl(test_db, created_min_ago=20, download_hash=guid)

    with patch("trackseerr.backlog_worker.backlog_worker.queue_wanted_search", return_value={"queued": 1}), \
            patch.object(Database, "list_wanted_search_targets", return_value=[{"track_id": "trk-1"}]), \
            patch("trackseerr.acquisition_worker.notification_dispatcher.dispatch") as notify:
        driver, row = _poll(
            test_db, tmp_path, {"status": "queued", "progress": 0.0, "remote_state": "Queued, Remotely"}
        )

    assert row["status"] == DownloadStatus.FAILED.value
    driver.cancel.assert_called_once_with(guid)
    notify.assert_not_called()
    assert test_db.list_blocklist() == []
    cooldown = test_db.slskd_cooldown(guid)
    assert cooldown is not None and cooldown["strikes"] == 3
    assert f"trying another source (skipped until {cooldown['retry_after']})" in row["error_message"]


def test_non_peer_failure_keeps_release_blocklist(test_db, tmp_path):
    _client_row(test_db, cid="cl-slskd", driver_type=DownloadDriverType.SLSKD)
    _dl(test_db, download_id="dl-wrong", client_id="cl-slskd", download_hash="user1::Music%2Fwrong.flac")
    _, sl_row = _poll(
        test_db,
        tmp_path,
        {"status": "failed", "progress": 100.0, "error_message": "Wrong song (duration mismatch)"},
        download_id="dl-wrong",
    )
    assert sl_row["status"] == DownloadStatus.FAILED.value

    _client_row(test_db, cid="cl-qbit", driver_type=DownloadDriverType.QBITTORRENT)
    _dl(test_db, download_id="dl-tor", client_id="cl-qbit", download_hash="deadbeef" * 5)
    _, tor_row = _poll(
        test_db,
        tmp_path,
        {"status": "failed", "progress": 0.0, "error_message": "Torrent metadata failed"},
        download_id="dl-tor",
    )
    assert tor_row["status"] == DownloadStatus.FAILED.value

    entries = test_db.list_blocklist()
    assert len(entries) == 2
    assert all(e["scope"] == "release" for e in entries)


def test_strike_window_from_env(test_db, tmp_path, monkeypatch):
    monkeypatch.setenv("SLSKD_LADDER_MINUTES", "15,90")
    _client_row(test_db)
    guid = "user1::Music%2Fsong.flac"
    test_db.record_slskd_strike(guid, "Peer never started the transfer", cooldowns_minutes=(15, 90))
    _dl(test_db, created_min_ago=20, download_hash=guid)

    with patch("trackseerr.acquisition_worker.notification_dispatcher.dispatch") as notify:
        _, row = _poll(test_db, tmp_path, {"status": "queued", "progress": 0.0})

    assert row["status"] == DownloadStatus.FAILED.value
    notify.assert_not_called()
    assert test_db.list_blocklist() == []
    cooldown = test_db.slskd_cooldown(guid)
    assert cooldown is not None and cooldown["strikes"] == 2
    assert f"trying another source (skipped until {cooldown['retry_after']})" in row["error_message"]


def _seed_slskd_candidates(test_db: Database):
    _client_row(test_db, cid="slskd-1", driver_type="slskd")
    test_db.record_slskd_user_strike("bob", "Peer offline")
    bob_cand = AcquisitionSearchResult(
        download_id="bob::Music%2Fsong.flac",
        title="Artist - Song [FLAC]",
        artist="Artist",
        item_type="track",
        source="slskd",
        protocol="slskd",
        size_bytes=25 * 1024 * 1024,
        extra={"username": "bob", "filename": "Music/song.flac"},
    )
    ann_cand = AcquisitionSearchResult(
        download_id="ann::Music%2Fsong.flac",
        title="Artist - Song [FLAC]",
        artist="Artist",
        item_type="track",
        source="slskd",
        protocol="slskd",
        size_bytes=25 * 1024 * 1024,
        extra={"username": "ann", "filename": "Music/song.flac"},
    )
    return bob_cand, ann_cand


def test_cooling_candidate_skipped_in_search(test_db):
    bob_cand, ann_cand = _seed_slskd_candidates(test_db)
    sl_driver = MagicMock()
    sl_driver.search.return_value = [bob_cand, ann_cand]

    with patch("trackseerr.acquisition_coordinator.get_acquisition_driver", return_value=sl_driver):
        results = AcquisitionCoordinator().search_all_indexers("Artist", "Song", db=test_db)
    assert [r.download_id for r in results] == ["ann::Music%2Fsong.flac"]

    profile = QualityProfile(
        id="p1",
        name="Lossless",
        cutoff="FLAC 16bit",
        items=[QualityProfileItem(quality="FLAC 16bit", allowed=True)],
    )
    ranked = AcquisitionCoordinator().evaluate_and_rank([bob_cand, ann_cand], profile, db=test_db, item_type="track")
    assert [cand.download_id for cand, _ in ranked] == ["ann::Music%2Fsong.flac"]


def test_cooling_candidate_flagged_in_manual_search(test_db):
    bob_cand, ann_cand = _seed_slskd_candidates(test_db)
    sl_driver = MagicMock()
    sl_driver.search.return_value = [bob_cand, ann_cand]

    with patch("trackseerr.acquisition_coordinator.get_acquisition_driver", return_value=sl_driver):
        results = AcquisitionCoordinator().search_all_indexers(
            "Artist", "Song", db=test_db, include_blocklisted=True
        )
    by_id = {r.download_id: r for r in results}
    assert set(by_id) == {"bob::Music%2Fsong.flac", "ann::Music%2Fsong.flac"}
    assert by_id["bob::Music%2Fsong.flac"].extra["blocklisted"] is True
    assert by_id["bob::Music%2Fsong.flac"].extra["blocklist"] == {
        "reason": "Cooling down: Peer offline",
        "created_at": None,
        "indexer": None,
    }
    assert not (by_id["ann::Music%2Fsong.flac"].extra or {}).get("blocklisted")


def test_offline_peer_raises_peer_unavailable():
    driver = SlskdDriver(host_url="http://slskd:5030", api_key="secret")
    mock_resp = MagicMock(status_code=500, text="User bob appears to be offline")
    mock_client = MagicMock()
    mock_client.__enter__.return_value = mock_client
    mock_client.post.return_value = mock_resp

    single = AcquisitionSearchResult(
        download_id="bob::Music%2Fsong.flac",
        title="Artist - Song [FLAC]",
        artist="Artist",
        source="slskd",
        protocol="slskd",
        size_bytes=1234,
        extra={"username": "bob", "filename": "Music/song.flac", "size": 1234},
    )
    folder = AcquisitionSearchResult(
        download_id="bob::dir::Music%2FAlbum",
        title="Album [FLAC]",
        artist="Artist",
        item_type="album",
        source="slskd",
        protocol="slskd",
        size_bytes=2468,
        extra={
            "username": "bob",
            "files": [{"filename": "Music/Album/01.flac", "size": 1234}, {"filename": "Music/Album/02.flac", "size": 1234}],
        },
    )

    with patch("trackseerr.clients.acquisition.slskd.httpx.Client", return_value=mock_client):
        with pytest.raises(PeerUnavailableError) as single_exc:
            driver.download(single)
        assert single_exc.value.username == "bob"
        assert single_exc.value.reason == "peer_offline"

        with pytest.raises(PeerUnavailableError) as folder_exc:
            driver.download(folder)
        assert folder_exc.value.username == "bob"
        assert folder_exc.value.reason == "peer_offline"


def _enqueue_candidates():
    single = AcquisitionSearchResult(
        download_id="bob::Music%2Fsong.flac",
        title="Artist - Song [FLAC]",
        artist="Artist",
        source="slskd",
        protocol="slskd",
        size_bytes=1234,
        extra={"username": "bob", "filename": "Music/song.flac", "size": 1234},
    )
    folder = AcquisitionSearchResult(
        download_id="bob::dir::Music%2FAlbum",
        title="Album [FLAC]",
        artist="Artist",
        item_type="album",
        source="slskd",
        protocol="slskd",
        size_bytes=2468,
        extra={
            "username": "bob",
            "files": [{"filename": "Music/Album/01.flac", "size": 1234}, {"filename": "Music/Album/02.flac", "size": 1234}],
        },
    )
    return single, folder


def _enqueue_client(*, resp=None, side_effect=None):
    mock_client = MagicMock()
    mock_client.__enter__.return_value = mock_client
    if resp is not None:
        mock_client.post.return_value = resp
    if side_effect is not None:
        mock_client.post.side_effect = side_effect
    return mock_client


def test_failed_to_connect_raises_peer_unavailable():
    driver = SlskdDriver(host_url="http://slskd:5030", api_key="secret")
    text = "Failed to connect to user bob: Failed to establish a direct or indirect message connection to bob (85.1.1.1)"
    mock_client = _enqueue_client(resp=MagicMock(status_code=500, text=text))
    with patch("trackseerr.clients.acquisition.slskd.httpx.Client", return_value=mock_client):
        for cand in _enqueue_candidates():
            with pytest.raises(PeerUnavailableError) as exc:
                driver.download(cand)
            assert exc.value.username == "bob"


def test_enqueue_timeout_raises_peer_unavailable():
    driver = SlskdDriver(host_url="http://slskd:5030", api_key="secret")
    mock_client = _enqueue_client(side_effect=httpx.ReadTimeout("timed out"))
    with patch("trackseerr.clients.acquisition.slskd.httpx.Client", return_value=mock_client):
        for cand in _enqueue_candidates():
            with pytest.raises(PeerUnavailableError) as exc:
                driver.download(cand)
            assert exc.value.username == "bob"


def test_slskd_connect_error_is_not_peer_unavailable():
    driver = SlskdDriver(host_url="http://slskd:5030", api_key="secret")
    mock_client = _enqueue_client(side_effect=httpx.ConnectError("refused"))
    with patch("trackseerr.clients.acquisition.slskd.httpx.Client", return_value=mock_client):
        for cand in _enqueue_candidates():
            with pytest.raises(httpx.ConnectError):
                driver.download(cand)


def test_other_500_still_runtime_error():
    driver = SlskdDriver(host_url="http://slskd:5030", api_key="secret")
    mock_client = _enqueue_client(resp=MagicMock(status_code=500, text="Internal error"))
    with patch("trackseerr.clients.acquisition.slskd.httpx.Client", return_value=mock_client):
        for cand in _enqueue_candidates():
            with pytest.raises(RuntimeError):
                driver.download(cand)


def test_offline_peer_does_not_back_off_client(test_db):
    _client_row(test_db, cid="slskd-1", driver_type="slskd", priority=1)
    _client_row(test_db, cid="slskd-2", driver_type="slskd", priority=2)
    offline, other = MagicMock(), MagicMock()
    offline.download.side_effect = PeerUnavailableError("Soulseek user bob is offline", username="bob")
    cand = AcquisitionSearchResult(
        download_id="bob::Music%2Fsong.flac",
        title="Artist - Song [FLAC]",
        artist="Artist",
        source="slskd",
        protocol="slskd",
    )
    coordinator = AcquisitionCoordinator()
    with pytest.raises(PeerUnavailableError):
        coordinator.dispatch_with_failover(test_db, cand, lambda cfg: offline if cfg["id"] == "slskd-1" else other)
    other.download.assert_not_called()
    assert coordinator._client_available("slskd-1")


def test_offline_peer_falls_back_to_next_user(test_db):
    _client_row(test_db, cid="slskd-1", driver_type="slskd")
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
    bob1 = AcquisitionSearchResult(
        download_id="bob::Music%2Fsong1.flac",
        title="Artist - Song [FLAC]",
        artist="Artist",
        item_type="track",
        source="slskd",
        protocol="slskd",
        size_bytes=25 * 1024 * 1024,
        extra={"username": "bob", "filename": "Music/song1.flac", "peer": {"has_free_slot": True, "queue_length": 0, "upload_speed": 1000}},
    )
    bob2 = AcquisitionSearchResult(
        download_id="bob::Music%2Fsong2.flac",
        title="Artist - Song (Alt) [FLAC]",
        artist="Artist",
        item_type="track",
        source="slskd",
        protocol="slskd",
        size_bytes=25 * 1024 * 1024,
        extra={"username": "bob", "filename": "Music/song2.flac", "peer": {"has_free_slot": True, "queue_length": 1, "upload_speed": 900}},
    )
    ann = AcquisitionSearchResult(
        download_id="ann::Music%2Fsong.flac",
        title="Artist - Song [FLAC]",
        artist="Artist",
        item_type="track",
        source="slskd",
        protocol="slskd",
        size_bytes=25 * 1024 * 1024,
        extra={"username": "ann", "filename": "Music/song.flac", "peer": {"has_free_slot": False, "queue_length": 5, "upload_speed": 100}},
    )

    attempted: list[str] = []

    def fake_download(cand: AcquisitionSearchResult) -> str:
        attempted.append(cand.download_id)
        user = (cand.extra or {}).get("username")
        if user == "bob":
            raise PeerUnavailableError("Soulseek user bob is offline", username="bob")
        return cand.download_id

    driver = MagicMock()
    driver.download.side_effect = fake_download

    coordinator = AcquisitionCoordinator()
    with patch.object(coordinator, "search_with_fallback", return_value=[bob1, bob2, ann]), \
            patch("trackseerr.acquisition_coordinator.get_acquisition_driver", return_value=driver):
        res = coordinator.search_and_grab(
            artist="Artist",
            title="Song",
            item_type="track",
            request_id="req-1",
            db=test_db,
            trigger=GrabTrigger("request"),
        )

    assert res["success"] is True
    assert res["download_hash"] == "ann::Music%2Fsong.flac"
    assert attempted == ["bob::Music%2Fsong1.flac", "ann::Music%2Fsong.flac"]
    assert test_db.slskd_cooldown("bob::Music%2Fsong2.flac") is not None
    assert test_db.slskd_cooldown("ann::Music%2Fsong.flac") is None
    req = test_db.get_request("req-1")
    assert req["status_reason"] is None


def test_successful_import_clears_strikes(test_db, tmp_path):
    downloads_dir = tmp_path / "downloads"
    music_dir = tmp_path / "music"
    downloads_dir.mkdir()
    music_dir.mkdir()
    source_dir = downloads_dir / "Artist - Song"
    source_dir.mkdir()
    track = source_dir / "01 - Song.mp3"
    write_mp3(track)

    settings = test_db.get_media_management_settings()
    settings["root_folder_path"] = str(music_dir)
    test_db.update_media_management_settings(settings)

    _client_row(test_db)
    guid = "user1::Music%2Fsong.flac"
    test_db.record_slskd_strike(guid, "Peer never started the transfer", limit=3, cooldowns_minutes=(360, 1440), window_days=14)
    assert test_db.slskd_cooldown(guid) is not None

    _dl(test_db, status="completed", progress=100.0, download_hash=guid, track_id=None)

    driver = MagicMock()
    driver.get_status.return_value = {
        "status": "completed",
        "progress": 100.0,
        "size_bytes": track.stat().st_size,
        "source_path": str(source_dir),
        "error_message": None,
    }
    driver.get_download_roots.return_value = [str(downloads_dir)]
    driver.cleanup_completed.return_value = True

    mock_meta = {
        "artist": "Artist",
        "title": "Song",
        "album": "Album",
        "file_path": str(track),
        "extension": ".mp3",
        "track_number": 1,
        "year": 2022,
        "disc_number": 1,
        "total_discs": 1,
    }

    with patch("trackseerr.acquisition_worker.get_acquisition_driver", return_value=driver), \
            patch("trackseerr.acquisition_import.inspect_audio_file", return_value=mock_meta), \
            patch("trackseerr.acquisition_catalog.inspect_audio_file", return_value=mock_meta):
        stats = AcquisitionWorker().poll_once(db=test_db, staging_dir=str(downloads_dir))

    assert stats["imported"] == 1
    assert test_db.get_active_download("dl-s1")["status"] == DownloadStatus.IMPORTED.value
    assert test_db.slskd_cooldown(guid) is None


def test_offline_peer_fallback_caps_at_three_attempts_and_restores_pending(test_db):
    _client_row(test_db, cid="slskd-1", driver_type="slskd", extra_settings_json='{"offline_cooldown_minutes": 15}')

    def _cand(user: str, speed: int) -> AcquisitionSearchResult:
        return AcquisitionSearchResult(
            download_id=f"{user}::Music%2Fsong.flac",
            title="Artist - Song [FLAC]",
            artist="Artist",
            item_type="track",
            source="slskd",
            protocol="slskd",
            size_bytes=25 * 1024 * 1024,
            extra={"username": user, "filename": "Music/song.flac", "peer": {"has_free_slot": True, "queue_length": 0, "upload_speed": speed}},
        )

    cands = [_cand("u1", 400), _cand("u2", 300), _cand("u3", 200), _cand("u4", 100)]
    attempted: list[str] = []

    def always_offline(cand: AcquisitionSearchResult) -> str:
        user = (cand.extra or {}).get("username") or ""
        attempted.append(user)
        raise PeerUnavailableError(f"Soulseek user {user} is offline", username=user)

    driver = MagicMock()
    driver.download.side_effect = always_offline
    claimed = {"id": "pend-1"}
    decision = MagicMock(grab=True, claimed=claimed)

    coordinator = AcquisitionCoordinator()
    with patch.object(coordinator, "search_with_fallback", return_value=cands), \
            patch("trackseerr.acquisition_coordinator.get_acquisition_driver", return_value=driver), \
            patch("trackseerr.acquisition_coordinator.delay_gate.apply_gate", return_value=decision) as gate_mock, \
            patch.object(test_db, "restore_pending_release") as restore_mock:
        res = coordinator.search_and_grab(
            artist="Artist",
            title="Song",
            item_type="track",
            db=test_db,
            trigger=GrabTrigger("request"),
        )

    assert res["success"] is False
    assert res["peer_unavailable"] is True
    assert attempted == ["u1", "u2", "u3"]
    gate_mock.assert_called_once()
    restore_mock.assert_called_once_with(claimed)
    assert test_db.slskd_cooldown("u1::Music%2Fsong.flac") is not None
    assert test_db.slskd_cooldown("u4::Music%2Fsong.flac") is None


# --- own Soulseek account is never searched or downloaded from ---


def _http_client(app_json=None, *, get_exc=None, status=200):
    client = MagicMock()
    client.__enter__.return_value = client
    if get_exc is not None:
        client.get.side_effect = get_exc
    else:
        resp = MagicMock(status_code=status, text="x")
        resp.json.return_value = app_json
        client.get.return_value = resp
    return client


def _own_payload():
    def user(name):
        return {
            "username": name,
            "queueLength": 0,
            "uploadSpeed": 1_000_000,
            "files": [{"filename": f"Music\\\\{name}\\\\a.flac", "extension": "flac", "size": 1}],
        }

    return [user("Dj-PopParon"), user("alice")]


def test_own_username_read_from_application_and_cached():
    driver = SlskdDriver(host_url="http://slskd:5030", api_key="k")
    client = _http_client({"user": {"username": "dj-popparon"}})
    with patch("trackseerr.clients.acquisition.slskd.httpx.Client", return_value=client):
        assert driver.get_own_username() == "dj-popparon"
        assert driver.get_own_username() == "dj-popparon"
    assert client.get.call_count == 1


def test_search_drops_own_account_case_insensitively():
    driver = SlskdDriver(host_url="http://slskd:5030", api_key="k")
    client = _http_client({"user": {"username": "dj-popparon"}})
    with patch("trackseerr.clients.acquisition.slskd.httpx.Client", return_value=client):
        results = driver._parse_responses(_own_payload(), "A", "a", None)
    assert {r.extra["username"] for r in results} == {"alice"}
    assert driver.own_files_dropped == 1


def test_download_from_own_account_raises_without_posting():
    driver = SlskdDriver(host_url="http://slskd:5030", api_key="k")
    client = _http_client({"user": {"username": "dj-popparon"}})
    cand = AcquisitionSearchResult(
        download_id="DJ-popparon::x.flac",
        title="t",
        artist="a",
        item_type="track",
        size_bytes=1,
        source="slskd",
        protocol="slskd",
        extra={"username": "DJ-popparon", "filename": "x.flac", "size": 1},
    )
    with patch("trackseerr.clients.acquisition.slskd.httpx.Client", return_value=client):
        with pytest.raises(PeerUnavailableError, match="own account"):
            driver.download(cand)
    client.post.assert_not_called()


def test_unreadable_own_username_means_no_filtering():
    driver = SlskdDriver(host_url="http://slskd:5030", api_key="k")
    client = _http_client(get_exc=httpx.ConnectError("down"))
    with patch("trackseerr.clients.acquisition.slskd.httpx.Client", return_value=client):
        results = driver._parse_responses(_own_payload(), "A", "a", None)
    assert {r.extra["username"] for r in results} == {"Dj-PopParon", "alice"}
    assert driver.get_own_username() is None


def test_pinned_rare_source_from_own_account_is_dropped(test_db):
    from trackseerr import slskd_pinned
    from tests.test_slskd_pinned_retry import _pin, _seed_slskd_client, _seed_track

    _seed_slskd_client(test_db)
    _seed_track(test_db)
    _pin(test_db, release_id="Dj-PopParon::Music%2Fa.flac", username="Dj-PopParon")
    driver = SlskdDriver(host_url="http://slskd:5030", api_key="k")
    driver._own_username = "dj-popparon"
    grab = MagicMock()
    with (
        patch.object(slskd_pinned, "get_acquisition_driver", return_value=driver),
        patch.object(slskd_pinned.acquisition_coordinator, "grab_candidate", grab),
    ):
        counts = slskd_pinned.retry_due_pins(test_db)
    assert counts["dropped"] == 1
    grab.assert_not_called()
    assert test_db.slskd_pins_for_user("Dj-PopParon") == []
