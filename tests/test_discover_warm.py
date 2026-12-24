"""Tests for the scheduled Discover and taste map warm-up."""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from trackseerr import discover_warm as dw
from trackseerr import for_me, task_manager, taste_map
from trackseerr.storage import Database


@pytest.fixture
def db(tmp_path: Path) -> Generator[Database, None, None]:
    database = Database(str(tmp_path / "warm.db"))
    try:
        yield database
    finally:
        database.close()


@pytest.fixture(autouse=True)
def _stub_client(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dw, "get_shared_discovery_client", lambda _db: MagicMock())


def _user(db: Database, uid: str, disabled: bool = False) -> None:
    db.upsert_user(uid, uid, f"{uid}@x.test", is_admin=False)
    if disabled:
        db.conn.execute("UPDATE users SET disabled = 1 WHERE id = ?", (uid,))
        db.conn.commit()


def _patch(monkeypatch: pytest.MonkeyPatch, *, snapshots: dict[str, Any] | None = None, stale: bool = False):
    built: list[str] = []
    maps: list[str] = []
    snaps = snapshots or {}
    monkeypatch.setattr(for_me, "load_snapshot", lambda _db, uid: snaps.get(uid))
    monkeypatch.setattr(for_me, "is_stale", lambda snap, now=None: stale)
    monkeypatch.setattr(for_me, "get_or_build", lambda db, cfg, disc, user, force=False, **k: built.append(user["id"]))
    monkeypatch.setattr(taste_map, "warm_taste_map", lambda db, disc, uid, window="365d", config=None: maps.append(uid) or True)
    return built, maps


def test_warms_missing_snapshot(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    _user(db, "u1")
    built, maps = _patch(monkeypatch)
    counts = dw.run_discover_warm(db, MagicMock())
    assert built == ["u1"] and maps == ["u1"]
    assert counts["discover_built"] == 1 and counts["maps_built"] == 1 and counts["failed"] == 0


def test_skips_fresh_snapshot(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    _user(db, "u1")
    built, maps = _patch(monkeypatch, snapshots={"u1": {"rows": [], "built_at": "x"}}, stale=False)
    counts = dw.run_discover_warm(db, MagicMock())
    assert built == [] and maps == ["u1"]
    assert counts["discover_built"] == 0


def test_skips_disabled_users(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    _user(db, "u1")
    _user(db, "u2", disabled=True)
    built, maps = _patch(monkeypatch)
    counts = dw.run_discover_warm(db, MagicMock())
    assert built == ["u1"] and maps == ["u1"] and counts["users"] == 1


def test_one_user_failure_does_not_stop_others(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    _user(db, "u1")
    _user(db, "u2")
    built, maps = _patch(monkeypatch)

    def flaky(db_, cfg, disc, user, force=False, **k):
        if user["id"] == "u1":
            raise ValueError("boom")
        built.append(user["id"])

    monkeypatch.setattr(for_me, "get_or_build", flaky)
    counts = dw.run_discover_warm(db, MagicMock())
    assert built == ["u2"] and maps == ["u2"]
    assert counts["failed"] == 1 and counts["users"] == 2


def test_skips_user_with_running_build(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    _user(db, "u1")
    built, maps = _patch(monkeypatch)
    for_me._BUILDING.add("u1")
    try:
        dw.run_discover_warm(db, MagicMock())
    finally:
        for_me._BUILDING.discard("u1")
    assert built == [] and maps == ["u1"]


def test_map_warmed_after_discover(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    _user(db, "u1")
    order: list[str] = []
    monkeypatch.setattr(for_me, "load_snapshot", lambda _db, uid: None)
    monkeypatch.setattr(for_me, "get_or_build", lambda *a, **k: order.append("discover"))
    monkeypatch.setattr(taste_map, "warm_taste_map", lambda *a, **k: order.append("map") or True)
    dw.run_discover_warm(db, MagicMock())
    assert order == ["discover", "map"]


def test_read_only_run_is_skipped(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    _user(db, "u1")
    built, maps = _patch(monkeypatch)
    monkeypatch.setattr(dw, "is_read_only", lambda: True)
    result = dw._run_locked(db, MagicMock())
    assert "read-only" in result["message"] and built == [] and maps == []


def test_run_recorded_logs_a_task_run(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    _user(db, "u1")
    _patch(monkeypatch)
    dw._run_recorded(db, task_manager.TRIGGER_MANUAL, config=MagicMock())
    row = db.conn.execute("SELECT * FROM task_runs WHERE task_id = 'discover_warm'").fetchone()
    assert row is not None


def test_worker_registered_in_task_manager() -> None:
    spec = task_manager.TASKS.get("discover_warm")
    assert spec is not None and spec.name == "Discover Warm-up"
    assert task_manager.WORKER_THREAD_TASKS["DiscoverWarmWorkerThread"] == "discover_warm"
    assert task_manager.WORKER_THREAD_TASKS["ManualDiscoverWarmTask"] == "discover_warm"
    assert dw.WORKER_INITIAL_DELAY_SECONDS == 120.0 and dw.WORKER_INTERVAL_SECONDS == 6 * 3600.0


def test_warmup_rebuilds_after_version_bump(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    _user(db, "u1")
    for_me.save_snapshot(db, "u1", [])
    built: list[str] = []
    monkeypatch.setattr(for_me, "get_or_build", lambda db, cfg, disc, user, force=False, **k: built.append(user["id"]))
    monkeypatch.setattr(taste_map, "warm_taste_map", lambda *a, **k: True)
    dw.run_discover_warm(db, MagicMock())
    assert built == []
    monkeypatch.setattr(for_me, "SNAPSHOT_VERSION", for_me.SNAPSHOT_VERSION + 1)
    dw.run_discover_warm(db, MagicMock())
    assert built == ["u1"]
