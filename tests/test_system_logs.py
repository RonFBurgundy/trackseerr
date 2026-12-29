"""Tests for system logs endpoints and UTC timestamp emission."""

import json
import logging
import re
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from trackseerr.api.app import create_app
from trackseerr.api.dependencies import get_config, get_db
from trackseerr.api.routes.system.logs import LogRingBuffer, log_ring_buffer
from trackseerr.auth import create_session_token, get_or_create_secret_key
from trackseerr.config import Config
from trackseerr.storage import Database

_UTC_ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


def _admin_client(tmp_path):
    db = Database(":memory:")
    config = Config(plex_url="http://127.0.0.1:32400", plex_token="test-plex-token", data_dir=str(tmp_path))
    app = create_app(db=db, config=config)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_config] = lambda: config
    client = TestClient(app)

    admin = db.upsert_user("admin-1", "admin_user", "a@plex.tv", is_admin=True)
    secret = get_or_create_secret_key(data_dir=config.data_dir)
    token = create_session_token(
        user_id=admin["id"], username=admin["username"], is_admin=admin["is_admin"], secret_key=secret
    )
    db.create_session(token, admin["id"], {"auth": "test"})
    return db, client, {"Authorization": f"Bearer {token}"}


def test_log_ring_buffer_emits_utc_z_timestamp():
    buf = LogRingBuffer(maxlen=10)
    record = logging.LogRecord(
        name="trackseerr.system_logs_test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="utc buffer check",
        args=(),
        exc_info=None,
    )
    record.created = datetime(2026, 12, 28, 13, 10, 19, tzinfo=timezone.utc).timestamp()
    buf.emit(record)

    assert len(buf.buffer) == 1
    assert buf.buffer[0]["timestamp"] == "2026-12-28T13:10:19Z"


def test_system_logs_and_sse_connected_emit_utc_timestamps(tmp_path):
    db, client, headers = _admin_client(tmp_path)
    try:
        log_ring_buffer.clear()
        logger = logging.getLogger("trackseerr.system_logs_route_test")
        logger.setLevel(logging.INFO)
        if log_ring_buffer not in logger.handlers and log_ring_buffer not in logging.getLogger().handlers:
            logger.addHandler(log_ring_buffer)
        logger.info("system logs route utc test")

        resp = client.get("/api/system/logs", headers=headers)
        assert resp.status_code == 200
        entries = resp.json()
        assert len(entries) >= 1
        assert all(_UTC_ISO_RE.match(entry["timestamp"]) for entry in entries)

        with patch("starlette.requests.Request.is_disconnected", AsyncMock(return_value=True)):
            stream_resp = client.get("/api/system/logs/stream", headers=headers)
            assert stream_resp.status_code == 200
            data_lines = [line for line in stream_resp.text.splitlines() if line.startswith("data: ")]
            assert len(data_lines) >= 1
            payload = json.loads(data_lines[0].removeprefix("data: "))
            assert payload["type"] == "connected"
            assert _UTC_ISO_RE.match(payload["timestamp"])
    finally:
        log_ring_buffer.clear()
        db.close()
