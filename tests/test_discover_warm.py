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


def test_history_maps_warmed_for_users_with_listens(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    _user(db, "u1")
    windows: list[str] = []
    timeline_calls: list[str] = []
    monkeypatch.setattr(for_me, "load_snapshot", lambda _db, uid: None)
    monkeypatch.setattr(for_me, "get_or_build", lambda *a, **k: None)
    monkeypatch.setattr(
        taste_map, "_listens_summary", lambda _db, _uid: (5, "2020-01-01T00:00:00+00:00", "2026-12-01T00:00:00+00:00")
    )
    monkeypatch.setattr(taste_map, "warm_taste_map", lambda _db, _d, _u, window, _c: windows.append(window) or True)
    monkeypatch.setattr(taste_map, "build_taste_map_timeline", lambda _db, _d, uid, _c: timeline_calls.append(uid))
    result = dw.run_discover_warm(db, MagicMock())
    assert windows == ["365d", "all", "time"]
    assert timeline_calls == ["u1"]
    assert result["maps_built"] == 3


def test_history_maps_skipped_without_listens(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    _user(db, "u1")
    windows: list[str] = []
    timeline_calls: list[str] = []
    monkeypatch.setattr(for_me, "load_snapshot", lambda _db, uid: None)
    monkeypatch.setattr(for_me, "get_or_build", lambda *a, **k: None)
    monkeypatch.setattr(taste_map, "_listens_summary", lambda _db, _uid: (0, None, None))
    monkeypatch.setattr(taste_map, "warm_taste_map", lambda _db, _d, _u, window, _c: windows.append(window) or True)
    monkeypatch.setattr(taste_map, "build_taste_map_timeline", lambda _db, _d, uid, _c: timeline_calls.append(uid))
    result = dw.run_discover_warm(db, MagicMock())
    assert windows == ["365d"]
    assert timeline_calls == []
    assert result["maps_built"] == 1


def test_finding_13_history_maps_warmed_for_shareable_fallback_users(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    _user(db, "u1")
    windows: list[str] = []
    timeline_calls: list[str] = []
    monkeypatch.setattr(for_me, "load_snapshot", lambda _db, uid: None)
    monkeypatch.setattr(for_me, "get_or_build", lambda *a, **k: None)
    monkeypatch.setattr(taste_map, "_listens_summary", lambda _db, _uid: (5, "2020-01-01T00:00:00+00:00", "2024-01-01T00:00:00+00:00"))
    monkeypatch.setattr(dw.taste_profile, "profile_source", lambda _db, _uid: "library")
    monkeypatch.setattr(taste_map, "warm_taste_map", lambda _db, _d, _u, window, _c: windows.append(window) or True)
    monkeypatch.setattr(taste_map, "build_taste_map_timeline", lambda _db, _d, uid, _c: timeline_calls.append(uid))
    dw.run_discover_warm(db, MagicMock())
    assert windows == ["365d", "all", "time"]
    assert timeline_calls == ["u1"]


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


def _listen(db: Database, uid: str, days_ago: float) -> None:
    from datetime import datetime, timedelta, timezone

    when = datetime.now(timezone.utc) - timedelta(days=days_ago)
    db.insert_listen(uid, "Artist", f"Song {uid}", played_at=when)


def _fallback(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Builds save a snapshot (like the real thing); every user without personal data has library-fallback taste."""
    built: list[str] = []
    maps: list[str] = []

    def fake_build(db, cfg, disc, user, force=False, **k):
        built.append(user["id"])
        for_me.save_snapshot(db, user["id"], [{"key": "r", "items": []}], meta={"spotlight_history": ["x"]})

    def fake_map(db, disc, uid, window="365d", config=None):
        maps.append(uid)
        taste_map.MbMetadataStore(db).put(taste_map._cache_key(db, uid, window), "taste_map", {"status": "ready", "artists": []}, 600)
        return True

    monkeypatch.setattr(for_me, "get_or_build", fake_build)
    monkeypatch.setattr(taste_map, "warm_taste_map", fake_map)
    monkeypatch.setattr(dw.taste_profile, "profile_source", lambda db, uid: "library")
    monkeypatch.setattr(dw, "_test_maps", maps, raising=False)
    return built


def test_personal_users_warmed_first(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    for uid in ("a", "b", "c", "d"):
        _user(db, uid)
    _listen(db, "d", 1)  # last by name, but the only one with listening data
    built = _fallback(monkeypatch)
    dw.run_discover_warm(db, MagicMock())
    assert built[0] == "d"


def test_order_by_recent_activity(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    for uid in ("a", "b", "c"):
        _user(db, uid)
    _listen(db, "a", 30)
    _listen(db, "b", 1)
    _listen(db, "c", 10)
    ordered = dw._ordered_candidates(db, db.list_users())
    assert [c.user["id"] for c in ordered] == ["b", "c", "a"]
    assert all(c.personal for c in ordered)


def test_fallback_users_share_one_build(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    for uid in ("a", "b", "c"):
        _user(db, uid)
    built = _fallback(monkeypatch)
    counts = dw.run_discover_warm(db, MagicMock())
    assert built == ["a"]  # one real build; b and c got copies
    assert counts["discover_built"] == 3 and counts["maps_built"] == 3 and counts["failed"] == 0
    for uid in ("b", "c"):
        snap = for_me.load_snapshot(db, uid)
        assert snap is not None and snap["rows"] == [{"key": "r", "items": []}]
        hit, cached = taste_map.MbMetadataStore(db).get(taste_map._cache_key(db, uid, "365d"))
        assert hit and cached["status"] == "ready"
    assert dw._test_maps == ["a"]


def test_fallback_share_skipped_for_users_with_feedback(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    for uid in ("a", "b", "c"):
        _user(db, uid)
    db.add_discovery_feedback("b", "hide_artist", "Somebody")
    built = _fallback(monkeypatch)
    dw.run_discover_warm(db, MagicMock())
    assert built[0] == "b"  # feedback counts as personal data, so b goes first and builds alone
    assert sorted(built) == ["a", "b"]  # a built once and shared with c
    assert for_me.load_snapshot(db, "c") is not None
    cands = {c.user["id"]: c for c in dw._ordered_candidates(db, db.list_users())}
    assert not cands["b"].shareable and cands["a"].shareable and cands["c"].shareable


def test_finding_7_admin_never_shareable(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    db.upsert_user("admin-1", "admin-1", "admin@x.test", is_admin=True)
    _user(db, "u1")
    built = _fallback(monkeypatch)
    dw.run_discover_warm(db, MagicMock())
    cands = {c.user["id"]: c for c in dw._ordered_candidates(db, db.list_users())}
    assert not cands["admin-1"].shareable
    assert cands["u1"].shareable
    assert sorted(built) == ["admin-1", "u1"]


def test_finding_14_discover_warm_uses_utc_date(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    from datetime import datetime, timezone

    class _FakeDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 6, 15, 23, 30, tzinfo=tz or timezone.utc)

    monkeypatch.setattr(dw, "datetime", _FakeDatetime)
    seen_from_dates: list[str | None] = []
    monkeypatch.setattr(db, "list_saved_concert_shows", lambda _uid, from_date=None: seen_from_dates.append(from_date) or [])
    _user(db, "u1")
    dw._has_personal_data(db, "u1")
    assert seen_from_dates == ["2026-06-15"]
