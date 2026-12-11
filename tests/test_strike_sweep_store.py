"""Regression tests for Soulseek strike sweep: matching, lifecycle, transient errors, and Activity API scope."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import pytest
from fastapi.testclient import TestClient

from trackseerr.acquisition_worker import AcquisitionWorker
from trackseerr.api.app import create_app
from trackseerr.api.dependencies import get_config, get_db
from trackseerr.auth import create_session_token, get_or_create_secret_key
from trackseerr.clients.acquisition.slskd import SlskdDriver, SlskdTransientError
from trackseerr.config import Config
from trackseerr.download_store import is_slskd_peer_failure
from trackseerr.models import (
    ActiveDownload,
    DownloadClientConfig,
    DownloadDriverType,
    DownloadStatus,
)
from trackseerr.storage import Database


@pytest.mark.parametrize(
    ("reason", "expected"),
    [
        ("Soulseek transfer Failed", True),
        ("Soulseek transfer Cancelled, TimedOut", True),
        ("soulseek transfer queued, rejected", True),
        ("2 of 10 files failed: Soulseek transfer Rejected", True),
        ("3 of 9 files failed: The remote peer closed the connection", True),
        ("Peer never started the transfer (Queued, Remotely) after 15 min", True),
        ("File not shared.", True),
        ("Connection refused by peer", True),
        ("Transfer failed unexpectedly", True),
        ("Download timed out waiting for peer", True),
        ("Transfer canceled remotely", True),
        ("User appears to be offline", True),
        ("Wrong song (X / Y); blocklisted and searching again", False),
        ("Different version (live remix)", False),
        ("Bitrate check failed: 128 kbps below minimum", False),
        ("Already own this file's song as X", False),
        ("Import security check failed: path outside root", False),
        ("Archive limits exceeded: too many files", False),
        ("Removed from the queue and blocklisted by an administrator", False),
    ],
)
def test_peer_failure_matches_driver_strings(reason: str, expected: bool) -> None:
    assert is_slskd_peer_failure(reason) is expected


def test_imported_status_clears_strike(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "x.db"))
    try:
        release_id = "bob::%2Fa.flac"
        db.create_download_client(
            DownloadClientConfig(
                id="cl-1",
                name="Client",
                driver_type=DownloadDriverType.SLSKD,
                host_url="http://slskd:5030",
            )
        )
        db.create_active_download(
            ActiveDownload(
                id="dl-1",
                title="Artist - Song",
                artist="Artist",
                client_id="cl-1",
                download_hash=release_id,
                status=DownloadStatus.DOWNLOADING.value,
            )
        )
        db.record_slskd_strike(
            release_id,
            "Soulseek transfer Rejected",
            limit=3,
            cooldowns_minutes=(360, 1440),
            window_days=14,
        )
        assert db.slskd_cooldown(release_id) is not None

        assert db.update_download_status("dl-1", status="imported") is True
        assert db.slskd_cooldown(release_id) is None
    finally:
        db.close()


def test_remove_from_blocklist_clears_strike(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "x.db"))
    try:
        release_id = "bob::%2Fa.flac"
        db.record_slskd_strike(
            release_id,
            "Soulseek transfer Rejected",
            limit=3,
            cooldowns_minutes=(360, 1440),
            window_days=14,
        )
        assert db.slskd_cooldown(release_id) is not None

        item = db.add_to_blocklist(
            source_title="Artist - Song [FLAC]",
            release_guid=release_id,
            info_hash=release_id,
            scope="peer",
            reason="Soulseek transfer Rejected",
        )
        assert db.remove_from_blocklist(item["id"]) is True
        assert db.slskd_cooldown(release_id) is None
    finally:
        db.close()


def test_old_strikes_pruned_on_next_strike(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "x.db"))
    try:
        old_key = "oldpeer::%2Fold.flac"
        fresh_key = "fresh::%2Fnew.flac"
        db.record_slskd_strike(
            old_key, "Soulseek transfer Failed", limit=3, cooldowns_minutes=(360, 1440), window_days=14
        )
        db.record_slskd_user_strike("ghost", "Peer offline")
        db.record_slskd_strike(
            fresh_key, "Soulseek transfer Failed", limit=3, cooldowns_minutes=(360, 1440), window_days=14
        )

        old_ts = (datetime.now(timezone.utc) - timedelta(days=20)).strftime("%Y-%m-%d %H:%M:%S")
        with db._lock:
            db.conn.execute(
                "UPDATE slskd_peer_strikes SET last_strike_at = ?, retry_after = ? WHERE strike_key IN (?, ?)",
                (old_ts, old_ts, old_key.lower(), "ghost::"),
            )
            db.conn.commit()

        db.record_slskd_strike(
            "other::%2Fx.flac", "Soulseek transfer Failed", limit=3, cooldowns_minutes=(360, 1440), window_days=14
        )

        with db.reader() as conn:
            remaining = {r["strike_key"] for r in conn.execute("SELECT strike_key FROM slskd_peer_strikes").fetchall()}

        assert old_key.lower() not in remaining
        assert "ghost::" not in remaining
        assert fresh_key.lower() in remaining
        assert "other::%2fx.flac" in remaining
    finally:
        db.close()


def test_soften_matches_info_hash_only_rows(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "x.db"))
    try:
        b_peer = db.add_to_blocklist(
            source_title="Track 1 [FLAC]",
            release_guid=None,
            info_hash="bob::%2F1.flac",
            reason="Soulseek transfer Failed",
        )
        b_content = db.add_to_blocklist(
            source_title="Track 2 [FLAC]",
            release_guid=None,
            info_hash="bob::%2F2.flac",
            reason="Wrong song (duration mismatch)",
        )

        res = db.convert_slskd_peer_blocks()
        assert res == {"converted": 1, "kept": 1}
        assert db.get_blocklist_item(b_peer["id"]) is None
        assert db.slskd_cooldown("bob::%2F1.flac") is not None
        assert db.get_blocklist_item(b_content["id"])["scope"] == "release"
    finally:
        db.close()


def test_slskd_http_502_is_transient() -> None:
    driver = SlskdDriver("http://slskd.local:5030", api_key="secretkey")
    resp = MagicMock()
    resp.status_code = 502
    resp.text = "Bad Gateway"

    with patch("httpx.Client.get", return_value=resp), pytest.raises(SlskdTransientError):
        driver.get_status("bob::%2Fa.flac")


def test_slskd_http_error_is_transient_and_state_error_prefixed() -> None:
    driver = SlskdDriver("http://slskd.local:5030", api_key="secretkey")
    with (
        patch("httpx.Client.get", side_effect=httpx.ConnectError("connection reset")),
        pytest.raises(SlskdTransientError),
    ):
        driver.get_status("bob::%2Fa.flac")

    payload = [
        {
            "username": "bob",
            "directories": [
                {
                    "directory": "Music",
                    "files": [
                        {
                            "id": "t1",
                            "filename": "Music/a.flac",
                            "state": "Completed, Errored",
                            "error": "The remote peer closed the connection",
                            "size": 1000,
                            "bytesTransferred": 0,
                        }
                    ],
                }
            ],
        }
    ]
    ok_resp = MagicMock()
    ok_resp.status_code = 200
    ok_resp.json.return_value = payload
    with patch("httpx.Client.get", return_value=ok_resp):
        status = driver.get_status("bob::Music%2Fa.flac")
    assert status["status"] == DownloadStatus.FAILED.value
    assert status["error_message"] == "Soulseek transfer Errored (The remote peer closed the connection)"


def test_worker_skips_poll_on_transient_error(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "x.db"))
    try:
        db.create_download_client(
            DownloadClientConfig(
                id="cl-1",
                name="Client",
                driver_type=DownloadDriverType.SLSKD,
                host_url="http://slskd:5030",
            )
        )
        db.create_active_download(
            ActiveDownload(
                id="dl-s1",
                title="Artist - Song",
                artist="Artist",
                client_id="cl-1",
                download_hash="user1::Music%2Fsong.flac",
                status=DownloadStatus.QUEUED.value,
            )
        )
        driver = MagicMock()
        driver.get_status.side_effect = SlskdTransientError("slskd returned HTTP 502")
        with patch("trackseerr.acquisition_worker.get_acquisition_driver", return_value=driver):
            AcquisitionWorker().poll_once(db=db, staging_dir=str(tmp_path))

        row = db.get_active_download("dl-s1")
        assert row is not None
        assert row["status"] == DownloadStatus.QUEUED.value
        assert row["error_message"] is None
        assert db.list_blocklist() == []
        assert db.slskd_cooldown("user1::Music%2Fsong.flac") is None
    finally:
        db.close()


def test_activity_blocklist_includes_scope(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "x.db"))
    try:
        cfg = Config(plex_url="http://127.0.0.1:32400", plex_token="t", data_dir=str(tmp_path))
        admin = db.upsert_user("admin-1", "admin_user", "admin@plex.tv", is_admin=True)
        secret = get_or_create_secret_key(data_dir=cfg.data_dir)
        token = create_session_token(
            user_id=admin["id"], username=admin["username"], is_admin=True, secret_key=secret
        )
        db.create_session(token, admin["id"], {"auth": "test"})
        headers = {"Authorization": f"Bearer {token}"}

        app = create_app(db=db, config=cfg)
        app.dependency_overrides[get_db] = lambda: db
        app.dependency_overrides[get_config] = lambda: cfg
        client = TestClient(app)

        db.add_to_blocklist(
            source_title="Peer Rel",
            artist="Alpha",
            album="Alpha Album",
            release_guid="bob::%2F1.flac",
            protocol="slskd",
            scope="peer",
            reason="Soulseek transfer Rejected",
        )
        db.add_to_blocklist(
            source_title="Bad Rel",
            artist="Bravo",
            album="Bravo Album",
            release_guid="tor-1",
            protocol="torrent",
            scope="release",
            reason="Wrong song",
        )

        res = client.get("/api/activity/blocklist?sort_key=artist&sort_dir=asc", headers=headers)
        assert res.status_code == 200
        records = res.json()["records"]
        assert len(records) == 2
        assert records[0]["artist"] == "Alpha" and records[0]["scope"] == "peer"
        assert records[1]["artist"] == "Bravo" and records[1]["scope"] == "release"
    finally:
        db.close()
