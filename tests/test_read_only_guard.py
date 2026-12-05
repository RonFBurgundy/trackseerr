"""Tests for process-wide READ_ONLY=1 outbound action guards."""

import logging
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from trackseerr.acquisition_coordinator import AcquisitionCoordinator
from trackseerr.api.routes.sync import SyncState
from trackseerr.clients.scrobbler import LastFmClient, ListenBrainzClient
from trackseerr.config import Config
from trackseerr.item_history import GrabTrigger
from trackseerr.models import AcquisitionSearchResult, NotificationEvent
from trackseerr.notifications import NotificationDispatcher
from trackseerr.read_only import ReadOnlyBlocked, _blocked_actions, log_blocked
from trackseerr.storage import Database


@pytest.fixture
def mem_db() -> Database:
    db = Database(":memory:")
    yield db
    db.close()


def _sample_candidate() -> AcquisitionSearchResult:
    return AcquisitionSearchResult(
        download_id="t1",
        title="Radiohead - Karma Police [FLAC]",
        artist="Radiohead",
        item_type="track",
        source="torznab",
        protocol="torrent",
    )


def test_search_all_indexers_returns_empty_without_calling_indexers(
    monkeypatch: pytest.MonkeyPatch, mem_db: Database
) -> None:
    monkeypatch.setenv("READ_ONLY", "1")
    coord = AcquisitionCoordinator()
    with (
        patch("trackseerr.acquisition_coordinator._search_indexers", MagicMock()) as mock_idx,
        patch("trackseerr.acquisition_coordinator._search_pack_index", MagicMock()) as mock_pack,
        patch("trackseerr.acquisition_coordinator._search_slskd", MagicMock()) as mock_slskd,
    ):
        results = coord.search_all_indexers("Radiohead", title="Karma Police", db=mem_db)
    assert results == []
    mock_idx.assert_not_called()
    mock_pack.assert_not_called()
    mock_slskd.assert_not_called()


def test_dispatch_with_failover_blocked(
    monkeypatch: pytest.MonkeyPatch, mem_db: Database
) -> None:
    monkeypatch.setenv("READ_ONLY", "1")
    coord = AcquisitionCoordinator()
    driver_factory = MagicMock()
    with pytest.raises(ReadOnlyBlocked, match="READ_ONLY=1: outbound action blocked"):
        coord.dispatch_with_failover(mem_db, _sample_candidate(), driver_factory=driver_factory)
    driver_factory.assert_not_called()


def test_grab_candidate_blocked(
    monkeypatch: pytest.MonkeyPatch, mem_db: Database
) -> None:
    monkeypatch.setenv("READ_ONLY", "1")
    coord = AcquisitionCoordinator()
    with patch("trackseerr.acquisition_coordinator.get_acquisition_driver", MagicMock()) as mock_driver:
        with pytest.raises(ReadOnlyBlocked, match="READ_ONLY=1: outbound action blocked"):
            coord.grab_candidate(
                mem_db,
                _sample_candidate(),
                parsed_quality="FLAC",
                score=100,
                artist="Radiohead",
                album="OK Computer",
                item_type="track",
                request_id="req-1",
                track_id="trk-1",
                album_id=None,
                trigger=GrabTrigger(kind="manual"),
            )
    mock_driver.assert_not_called()


def test_notification_dispatch_blocked(
    monkeypatch: pytest.MonkeyPatch, mem_db: Database
) -> None:
    monkeypatch.setenv("READ_ONLY", "1")
    dispatcher = NotificationDispatcher()
    with (
        patch.object(dispatcher, "_run_dispatch", MagicMock()) as mock_run,
        patch.object(dispatcher, "_send_discord", MagicMock()) as mock_discord,
    ):
        res = dispatcher.dispatch(NotificationEvent.DOWNLOAD_STARTED, {"artist": "Radiohead"}, db=mem_db)
        ok_chan, msg_chan = dispatcher.test_channel("discord", {"webhook_url": "https://example.com/hook"})
        ok_push, msg_push = dispatcher.send_push_test(mem_db, "user-1")
    assert res is None
    mock_run.assert_not_called()
    mock_discord.assert_not_called()
    assert ok_chan is False
    assert "READ_ONLY=1" in msg_chan
    assert ok_push is False
    assert "READ_ONLY=1" in msg_push


def test_execute_sync_blocked(
    monkeypatch: pytest.MonkeyPatch, mem_db: Database, tmp_path: Path
) -> None:
    monkeypatch.setenv("READ_ONLY", "1")
    state = SyncState()
    cfg = Config(plex_url="http://127.0.0.1:32400", plex_token="t", data_dir=str(tmp_path), read_only=True)
    plex_client = MagicMock()
    spotify_client = MagicMock()
    deezer_client = MagicMock()

    result = state.execute_sync(mem_db, cfg, plex_client, spotify_client, deezer_client)
    assert result == {"status": "read_only"}
    plex_client.sync_playlist.assert_not_called()
    spotify_client.fetch_all_playlists.assert_not_called()
    deezer_client.fetch_all_playlists.assert_not_called()


def test_scrobble_blocked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("READ_ONLY", "1")
    session = MagicMock()
    lfm = LastFmClient(api_key="k", api_secret="s", session=session)
    res = lfm.scrobble("Radiohead", "Karma Police", 1700000000, "sess-key", album="OK Computer")
    assert res == {}
    session.request.assert_not_called()

    lb = ListenBrainzClient(session=session)
    lb_res = lb.submit_listen("tok", "Radiohead", "Karma Police", release="OK Computer", timestamp=1700000000)
    assert lb_res is None
    session.request.assert_not_called()


def test_guards_inactive_when_not_read_only(
    monkeypatch: pytest.MonkeyPatch, mem_db: Database
) -> None:
    monkeypatch.delenv("READ_ONLY", raising=False)
    coord = AcquisitionCoordinator()
    expected = [_sample_candidate()]
    with (
        patch("trackseerr.acquisition_coordinator._search_indexers", return_value=expected) as mock_idx,
        patch("trackseerr.acquisition_coordinator._search_pack_index", return_value=[]),
        patch("trackseerr.acquisition_coordinator._search_slskd", return_value=[]),
    ):
        results = coord.search_all_indexers("Radiohead", title="Karma Police", db=mem_db)
    mock_idx.assert_called_once()
    assert len(results) == 1
    assert results[0].download_id == "t1"


def test_log_blocked_once(caplog: pytest.LogCaptureFixture) -> None:
    action = "unit_test_unique_action"
    _blocked_actions.discard(action)
    try:
        with caplog.at_level(logging.WARNING, logger="trackseerr.read_only"):
            log_blocked(action)
            log_blocked(action)
        matching = [r for r in caplog.records if action in r.getMessage()]
        assert len(matching) == 1
        assert matching[0].levelno == logging.WARNING
        assert matching[0].getMessage() == f"READ_ONLY=1: blocked {action}"
    finally:
        _blocked_actions.discard(action)
