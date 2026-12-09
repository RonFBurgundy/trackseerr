"""Regression tests for reaudit-fix-store."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from trackseerr.acquisition_import import ImportPipelineMixin
from trackseerr.models import (
    ActiveDownload,
    DownloadClientConfig,
    DownloadDriverType,
    DownloadStatus,
)
from trackseerr.storage import Database


def _seed_slskd_client(db: Database, client_id: str = "cl-1") -> None:
    db.create_download_client(
        DownloadClientConfig(
            id=client_id,
            name="slskd",
            driver_type=DownloadDriverType.SLSKD,
            host_url="http://slskd:5030",
        )
    )


def test_twin_import_credits_slskd_once(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "test.db"))
    try:
        _seed_slskd_client(db)
        now = datetime.now(timezone.utc)
        db.create_active_download(
            ActiveDownload(
                id="dl-1",
                client_id="cl-1",
                title="Song",
                artist="Artist",
                status=DownloadStatus.COMPLETED.value,
                download_hash="UserA::/music/song.flac",
            )
        )
        db.update_download_status("dl-1", status=DownloadStatus.IMPORTED.value)
        db.create_active_download(
            ActiveDownload(
                id="dl-2",
                client_id="cl-1",
                title="Song",
                artist="Artist",
                status=DownloadStatus.COMPLETED.value,
                download_hash="UserA::/music/song.flac",
            )
        )

        pipeline = ImportPipelineMixin()
        pipeline._sync_wait_started = {}
        job = SimpleNamespace(
            download_id="dl-2",
            client_id="cl-1",
            request_id=None,
            item={"id": "dl-2", "client_id": "cl-1", "error_message": ""},
        )
        with (
            patch("trackseerr.acquisition_import._find_importing_twin", return_value="dl-1"),
            patch.object(pipeline, "_set_request_wait_message"),
        ):
            assert pipeline._source_not_arrived(db, job, "/nonexistent/path") is True

        row = db.conn.execute("SELECT successes FROM slskd_user_stats").fetchone()
        assert row is not None
        assert row["successes"] == 1
    finally:
        db.close()


def test_remove_from_blocklist_clears_user_key(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "test.db"))
    try:
        db.add_to_blocklist(
            source_title="Song",
            release_guid="UserA::/music/song.flac",
            info_hash="UserA::/music/song.flac",
            reason="failed",
        )
        blocklist_id = db.conn.execute("SELECT id FROM download_blocklist").fetchone()["id"]
        now = datetime.now(timezone.utc).isoformat()
        with db._lock:
            db.conn.execute(
                "INSERT INTO slskd_peer_strikes (strike_key, username, strikes, last_reason, first_strike_at, last_strike_at) "
                "VALUES ('usera::/music/song.flac', 'UserA', 1, 'failed', ?, ?)",
                (now, now),
            )
            db.conn.execute(
                "INSERT INTO slskd_peer_strikes (strike_key, username, strikes, last_reason, first_strike_at, last_strike_at) "
                "VALUES ('usera::', 'UserA', 2, 'timeout', ?, ?)",
                (now, now),
            )
            db.conn.commit()

        assert db.remove_from_blocklist(blocklist_id) is True
        remaining = [
            r["strike_key"]
            for r in db.conn.execute("SELECT strike_key FROM slskd_peer_strikes").fetchall()
        ]
        assert remaining == []
    finally:
        db.close()


def test_normalize_slskd_strike_keys_merges_non_ascii(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "test.db"))
    try:
        now = datetime.now(timezone.utc).isoformat()
        with db._lock:
            db.conn.execute(
                "INSERT INTO slskd_peer_strikes (strike_key, username, strikes, last_reason, first_strike_at, last_strike_at) "
                "VALUES ('Élodie::/a.flac', 'Élodie', 2, 'timeout', ?, ?)",
                (now, now),
            )
            db.conn.execute(
                "INSERT INTO slskd_peer_strikes (strike_key, username, strikes, last_reason, first_strike_at, last_strike_at) "
                "VALUES ('élodie::/a.flac', 'élodie', 1, 'failed', ?, ?)",
                (now, now),
            )
            db.conn.commit()

        cur = db.conn.cursor()
        db._normalize_slskd_strike_keys(cur)
        db.conn.commit()

        rows = db.conn.execute(
            "SELECT strike_key, strikes FROM slskd_peer_strikes"
        ).fetchall()
        assert [(r["strike_key"], r["strikes"]) for r in rows] == [("élodie::/a.flac", 2)]
    finally:
        db.close()
