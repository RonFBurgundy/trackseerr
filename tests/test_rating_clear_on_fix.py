"""Tests for clearing Plex star ratings when a low-rating issue is resolved."""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
import requests
from plexapi.exceptions import NotFound

from tests.test_rating_issues import _cfg, _make_plex_adapter, _make_record, _plex_track
from trackseerr import rating_issues as ri
from trackseerr.media_servers import registry, server_settings
from trackseerr.storage import Database
from trackseerr.storage_common import SCHEMA_VERSION


@pytest.fixture
def db(tmp_path: Path) -> Generator[Database, None, None]:
    database = Database(str(tmp_path / "rating_clear.db"))
    try:
        yield database
    finally:
        database.close()


def _handle_with_items(
    tracks: list[Any],
    items_by_id: dict[int, Any] | None = None,
    *,
    fetch_error: BaseException | None = None,
    call_log: list[str] | None = None,
) -> SimpleNamespace:
    def _search(**_kwargs: Any) -> list[Any]:
        if call_log is not None:
            call_log.append("search")
        return list(tracks)

    def _fetch_item(rating_key: int) -> Any:
        if call_log is not None:
            call_log.append("fetchItem")
        if fetch_error is not None:
            raise fetch_error
        if items_by_id is not None and rating_key in items_by_id:
            return items_by_id[rating_key]
        raise NotFound("not found")

    section = SimpleNamespace(type="artist", title="Music", search=_search)
    return SimpleNamespace(
        library=SimpleNamespace(sections=lambda: [section]),
        fetchItem=_fetch_item,
    )


def _seed_low_rating_issue(
    db: Database,
    *,
    server_id: str = "plex-1",
    item_id: str = "101",
    clear_on_fix: bool = True,
) -> str:
    db.upsert_user("u1", "alice", "alice@x.test", is_admin=False)
    if db.get_media_server_row(server_id) is None:
        db.insert_media_server_row(
            {
                "id": server_id,
                "kind": "plex",
                "name": "Home Plex",
                "url": "http://plex:32400",
                "api_key": "tok-1",
                "rating_issue_clear_on_fix": clear_on_fix,
            }
        )
    issue_id = "iss-low-1"
    db.create_issue(
        {
            "id": issue_id,
            "user_id": "u1",
            "media_title": "Bad Song",
            "artist": "Some Artist",
            "issue_type": "low_rating",
            "problem_details": "Rated 1 star in Home Plex.",
        }
    )
    db.upsert_rating_flag(server_id, "u1", item_id, 1.0, None, issue_id)
    return issue_id


def test_resolving_low_rating_requests_clear(db: Database) -> None:
    issue_id = _seed_low_rating_issue(db)

    assert db.set_issue_status(issue_id, "resolved", "admin-1", True) is True

    flag = db.get_rating_flag("plex-1", "u1", "101")
    assert flag is not None
    assert flag["clear_requested"] == 1
    assert len(db.list_rating_clears("plex-1", "u1")) == 1


def test_wont_fix_does_not_request_clear(db: Database) -> None:
    issue_id = _seed_low_rating_issue(db)

    assert db.set_issue_status(issue_id, "wont_fix", "admin-1", True) is True

    flag = db.get_rating_flag("plex-1", "u1", "101")
    assert flag is not None
    assert flag["clear_requested"] == 0
    assert db.list_rating_clears("plex-1", "u1") == []


def test_other_issue_types_ignored(db: Database) -> None:
    db.upsert_user("u1", "alice", "alice@x.test", is_admin=False)
    db.create_issue(
        {
            "id": "iss-corrupt-1",
            "user_id": "u1",
            "media_title": "Broken Song",
            "artist": "Some Artist",
            "issue_type": "corrupted_file",
            "problem_details": "Clicks in audio.",
        }
    )
    # Unrelated low_rating flag should remain untouched.
    db.upsert_rating_flag("plex-1", "u1", "101", 1.0, None, "iss-other")

    assert db.set_issue_status("iss-corrupt-1", "resolved", "admin-1", True) is True

    flag = db.get_rating_flag("plex-1", "u1", "101")
    assert flag is not None
    assert flag["clear_requested"] == 0


def test_sweep_clears_rating_and_forgets_flag(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    issue_id = _seed_low_rating_issue(db, item_id="101")
    db.set_issue_status(issue_id, "resolved", "admin-1", True)

    call_log: list[str] = []
    tracks: list[Any] = []
    rate_mock = MagicMock(side_effect=lambda *_a, **_k: call_log.append("rate"))
    plex_item = SimpleNamespace(userRating=2.0, rate=rate_mock)
    handle = _handle_with_items(tracks, {101: plex_item}, call_log=call_log)
    rec = _make_record(clear_on_fix=True)
    adapter = _make_plex_adapter({"alice": handle})
    monkeypatch.setattr(registry, "media_servers", lambda _role, _cfg=None: [(rec, adapter)])

    res = ri.run_rating_issue_sweep(db, _cfg())

    assert res["cleared"] == 1
    assert res["issues"] == 0
    rate_mock.assert_called_once_with(None)
    assert call_log.index("rate") < call_log.index("search")
    assert db.get_rating_flag("plex-1", "u1", "101") is None

    # A later sweep with no low ratings creates no new issue.
    res2 = ri.run_rating_issue_sweep(db, _cfg())
    assert res2["cleared"] == 0
    assert res2["issues"] == 0
    assert len(db.list_issues()) == 1


def test_item_gone_counts_as_cleared(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    issue_id = _seed_low_rating_issue(db, item_id="101")
    db.set_issue_status(issue_id, "resolved", "admin-1", True)

    handle = _handle_with_items([], fetch_error=NotFound("gone"))
    rec = _make_record(clear_on_fix=True)
    adapter = _make_plex_adapter({"alice": handle})
    monkeypatch.setattr(registry, "media_servers", lambda _role, _cfg=None: [(rec, adapter)])

    res = ri.run_rating_issue_sweep(db, _cfg())

    assert res["cleared"] == 1
    assert db.get_rating_flag("plex-1", "u1", "101") is None


def test_plex_error_keeps_flag(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    issue_id = _seed_low_rating_issue(db, item_id="101")
    db.set_issue_status(issue_id, "resolved", "admin-1", True)

    rate_mock = MagicMock(side_effect=requests.ConnectionError("plex down"))
    plex_item = SimpleNamespace(userRating=2.0, rate=rate_mock)
    handle = _handle_with_items([_plex_track("101", 2.0)], {101: plex_item})
    rec = _make_record(clear_on_fix=True)
    adapter = _make_plex_adapter({"alice": handle})
    monkeypatch.setattr(registry, "media_servers", lambda _role, _cfg=None: [(rec, adapter)])

    res = ri.run_rating_issue_sweep(db, _cfg())

    assert res["cleared"] == 0
    assert res["issues"] == 0
    flag = db.get_rating_flag("plex-1", "u1", "101")
    assert flag is not None
    assert flag["clear_requested"] == 1


def test_switch_off_keeps_rating(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    issue_id = _seed_low_rating_issue(db, item_id="101")
    db.set_issue_status(issue_id, "resolved", "admin-1", True)

    rate_mock = MagicMock()
    plex_item = SimpleNamespace(userRating=2.0, rate=rate_mock)
    handle = _handle_with_items([_plex_track("101", 2.0)], {101: plex_item})
    rec = _make_record(clear_on_fix=False)
    adapter = _make_plex_adapter({"alice": handle})
    monkeypatch.setattr(registry, "media_servers", lambda _role, _cfg=None: [(rec, adapter)])

    res = ri.run_rating_issue_sweep(db, _cfg())

    assert res["cleared"] == 0
    assert res["issues"] == 0
    rate_mock.assert_not_called()
    flag = db.get_rating_flag("plex-1", "u1", "101")
    assert flag is not None
    assert len(db.list_issues()) == 1


def test_migration_v148_idempotent(db: Database) -> None:
    assert SCHEMA_VERSION >= 148
    with db._lock:
        cur = db.conn.cursor()
        db._migration_v148(cur)
        db._migration_v148(cur)
        db.conn.commit()
        server_cols = {r[1] for r in cur.execute("PRAGMA table_info(media_servers)").fetchall()}
        flag_cols = {r[1] for r in cur.execute("PRAGMA table_info(media_rating_flags)").fetchall()}

    assert "rating_issue_clear_on_fix" in server_cols
    assert "clear_requested" in flag_cols


def test_reopen_resets_clear_requested(db: Database) -> None:
    issue_id = _seed_low_rating_issue(db)
    assert db.set_issue_status(issue_id, "resolved", "admin-1", True) is True
    flag = db.get_rating_flag("plex-1", "u1", "101")
    assert flag is not None and flag["clear_requested"] == 1

    assert db.set_issue_status(issue_id, "open", "u1", False) is True
    flag_reopened = db.get_rating_flag("plex-1", "u1", "101")
    assert flag_reopened is not None and flag_reopened["clear_requested"] == 0

    assert db.set_issue_status(issue_id, "resolved", "admin-1", True) is True
    assert db.set_issue_status(issue_id, "in_progress", "admin-1", True) is True
    flag_in_progress = db.get_rating_flag("plex-1", "u1", "101")
    assert flag_in_progress is not None and flag_in_progress["clear_requested"] == 0


def test_resolve_with_clear_switch_off_requests_nothing(db: Database) -> None:
    issue_id = _seed_low_rating_issue(db, clear_on_fix=False)

    assert db.set_issue_status(issue_id, "resolved", "admin-1", True) is True

    flag = db.get_rating_flag("plex-1", "u1", "101")
    assert flag is not None
    assert flag["clear_requested"] == 0
    assert db.list_rating_clears("plex-1", "u1") == []


def test_migration_v149_idempotent(db: Database) -> None:
    assert SCHEMA_VERSION >= 149
    with db._lock:
        cur = db.conn.cursor()
        db._migration_v149(cur)
        db._migration_v149(cur)
        db.conn.commit()
        indexes = {
            r[0]
            for r in cur.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index'"
            ).fetchall()
        }

    assert "idx_media_issues_track" in indexes
    assert "idx_media_issues_album" in indexes
    assert "idx_media_rating_flags_issue" in indexes


def test_settings_round_trip_clear_on_fix(db: Database) -> None:
    cfg = _cfg()
    created = server_settings.save(
        db,
        cfg,
        {
            "kind": "plex",
            "name": "Plex Default",
            "url": "http://plex:32400",
            "api_key": "tok-1",
            "use_rating_issues": True,
        },
    )
    assert created["rating_issue_clear_on_fix"] is True

    updated = server_settings.save(
        db,
        cfg,
        {
            "id": created["id"],
            "kind": "plex",
            "name": "Plex Default",
            "url": "http://plex:32400",
            "api_key": "tok-1",
            "use_rating_issues": True,
            "rating_issue_clear_on_fix": False,
        },
    )
    assert updated["rating_issue_clear_on_fix"] is False

    records = registry.load_records(cfg, db)
    matched = [r for r in records if r.id == created["id"]]
    assert len(matched) == 1
    assert matched[0].rating_issue_clear_on_fix is False


def test_clear_keeps_newer_high_rating(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    issue_id = _seed_low_rating_issue(db, item_id="101")
    db.set_issue_status(issue_id, "resolved", "admin-1", True)

    rate_mock = MagicMock()
    plex_item = SimpleNamespace(userRating=10.0, rate=rate_mock)
    handle = _handle_with_items([], {101: plex_item})
    rec = _make_record(clear_on_fix=True)
    adapter = _make_plex_adapter({"alice": handle})
    monkeypatch.setattr(registry, "media_servers", lambda _role, _cfg=None: [(rec, adapter)])

    res = ri.run_rating_issue_sweep(db, _cfg())

    rate_mock.assert_not_called()
    assert res["cleared"] == 1
    assert res["issues"] == 0
    assert db.get_rating_flag("plex-1", "u1", "101") is None


def test_clear_not_applied_yet_no_duplicate_issue(
    db: Database, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    issue_id = _seed_low_rating_issue(db, item_id="101")
    db.set_issue_status(issue_id, "resolved", "admin-1", True)

    rate_mock = MagicMock()
    plex_item = SimpleNamespace(userRating=2.0, rate=rate_mock)
    handle = _handle_with_items([_plex_track("101", 2.0)], {101: plex_item})
    rec = _make_record(clear_on_fix=True)
    adapter = _make_plex_adapter({"alice": handle})
    monkeypatch.setattr(registry, "media_servers", lambda _role, _cfg=None: [(rec, adapter)])

    with caplog.at_level("WARNING"):
        res = ri.run_rating_issue_sweep(db, _cfg())

    rate_mock.assert_called_once_with(None)
    assert res["cleared"] == 0
    assert res["issues"] == 0
    assert len(db.list_issues()) == 1
    flag = db.get_rating_flag("plex-1", "u1", "101")
    assert flag is not None
    assert flag["clear_requested"] == 1
    assert any("still appears low" in msg for msg in caplog.messages)
