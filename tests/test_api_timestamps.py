"""Regression tests for UTC markers on API timestamps and UTC log/timestamp producers."""

from datetime import datetime, timezone
import json
import logging

from fastapi.testclient import TestClient

from trackseerr.api.app import create_app
from trackseerr.api.dependencies import get_config, get_db
from trackseerr.api.response_models import UtcJSONResponse, _mark_naive_timestamps
from trackseerr.api.routes.system.logs import LogRingBuffer
from trackseerr.auth import create_session_token, get_or_create_secret_key
from trackseerr.config import Config
from trackseerr.storage import Database


def test_naive_timestamp_gets_utc_marker():
    payload = {"created_at": "2026-12-28 13:10:19"}
    assert _mark_naive_timestamps(payload) == {"created_at": "2026-12-28T13:10:19Z"}
    assert json.loads(UtcJSONResponse(payload).body) == {"created_at": "2026-12-28T13:10:19Z"}


def test_fractional_and_t_separator():
    assert _mark_naive_timestamps({"created_at": "2026-12-28T13:10:19.123456"}) == {
        "created_at": "2026-12-28T13:10:19.123456Z"
    }


def test_aware_and_date_only_untouched():
    for raw in ("2026-12-28T13:10:19Z", "2026-12-28T13:10:19+00:00", "2026-12-28", "hello"):
        assert _mark_naive_timestamps({"ts": raw, "count": 7}) == {"ts": raw, "count": 7}
    assert _mark_naive_timestamps({"ts": None, "count": 0}) == {"ts": None, "count": 0}


def test_nested_model_list_and_dict_any():
    payload = {
        "items": [{"created_at": "2026-12-28 13:10:19"}],
        "meta": {"nested": {"at": "2026-12-28 07:05:00"}, "tags": ["2026-12-28T01:02:03", "keep"]},
    }
    assert _mark_naive_timestamps(payload) == {
        "items": [{"created_at": "2026-12-28T13:10:19Z"}],
        "meta": {"nested": {"at": "2026-12-28T07:05:00Z"}, "tags": ["2026-12-28T01:02:03Z", "keep"]},
    }


def test_openapi_keeps_response_fields(tmp_path, monkeypatch):
    monkeypatch.setenv("ENABLE_API_DOCS", "1")
    db = Database(":memory:")
    try:
        config = Config(plex_url="http://127.0.0.1:32400", plex_token="t", data_dir=str(tmp_path))
        app = create_app(db=db, config=config)
        api = TestClient(app)

        res = api.get("/api/openapi.json")
        assert res.status_code == 200
        schemas = res.json()["components"]["schemas"]
        assert "records" in schemas["SearchLogPage"]["properties"]
        assert "display_timezone" in schemas["MeResponse"]["properties"]
    finally:
        db.close()


def test_searches_endpoint_marks_created_at(tmp_path):
    db = Database(":memory:")
    try:
        config = Config(plex_url="http://127.0.0.1:32400", plex_token="t", data_dir=str(tmp_path))
        app = create_app(db=db, config=config)
        app.dependency_overrides[get_db] = lambda: db
        app.dependency_overrides[get_config] = lambda: config
        api = TestClient(app)

        admin = db.upsert_user("admin-1", "admin_user", "a@plex.tv", is_admin=True)
        secret = get_or_create_secret_key(data_dir=config.data_dir)
        token = create_session_token(
            user_id=admin["id"], username=admin["username"], is_admin=admin["is_admin"], secret_key=secret
        )
        db.create_session(token, admin["id"], {"auth": "test"})
        db.record_search(
            source_name="Prowlarr",
            source_type="torznab",
            query_artist="Artist",
            query_title="Title",
            result_count=1,
        )

        res = api.get("/api/activity/searches", headers={"Authorization": f"Bearer {token}"})
        assert res.status_code == 200
        records = res.json()["records"]
        assert len(records) == 1
        assert records[0]["created_at"].endswith("Z")
        assert "T" in records[0]["created_at"]
    finally:
        db.close()


def test_log_buffer_timestamp_is_utc():
    buf = LogRingBuffer(maxlen=10)
    record = logging.LogRecord(
        name="trackseerr.test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="hello",
        args=(),
        exc_info=None,
    )
    fixed_ts = datetime(2026, 12, 28, 13, 10, 19, tzinfo=timezone.utc).timestamp()
    record.created = fixed_ts
    buf.emit(record)
    assert len(buf.buffer) == 1
    assert buf.buffer[0]["timestamp"] == "2026-12-28T13:10:19Z"
