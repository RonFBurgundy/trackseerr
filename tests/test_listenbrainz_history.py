"""ListenBrainz history import: mapping, dedup against the play log, paging, state and task registration."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional
from unittest.mock import MagicMock

import pytest

from trackseerr import listenbrainz_auth, listenbrainz_history, task_manager
from trackseerr.api.routes.system import tasks as task_routes
from trackseerr.clients.import_lists.base import ImportListError
from trackseerr.storage import Database
from trackseerr.storage_common import SCHEMA_VERSION

TOKEN = "USERLBTOKEN-123"
BASE_TS = 1_700_000_000


class FakeListenBrainz:
    """``get_json`` stand-in that pages like the real API: newest first; with ``min_ts`` the oldest page after it."""

    def __init__(self) -> None:
        self.listens: list[dict[str, Any]] = []
        self.calls: list[dict[str, Any]] = []
        self.headers: list[dict[str, str]] = []

    def __call__(self, url: str, *, params: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
        assert url.endswith("/user/alice_lb/listens")
        self.calls.append(dict(params))
        self.headers.append(dict(headers))
        rows = sorted(self.listens, key=lambda r: r["listened_at"], reverse=True)
        if "max_ts" in params:
            rows = [r for r in rows if r["listened_at"] < params["max_ts"]]
        if "min_ts" in params:
            rows = [r for r in rows if r["listened_at"] > params["min_ts"]][-params["count"]:]
        else:
            rows = rows[: params["count"]]
        return {"payload": {"count": len(rows), "listens": rows}}


def _listen(ts: int, title: str = "", artist: str = "Band", **info: Any) -> dict[str, Any]:
    return {
        "listened_at": ts,
        "track_metadata": {"artist_name": artist, "track_name": title or f"Song {ts}", "additional_info": info},
    }


def _series(count: int, start: int = BASE_TS) -> list[dict[str, Any]]:
    return [_listen(start + i * 3600) for i in range(count)]


@pytest.fixture(autouse=True)
def _reset_auth():
    listenbrainz_auth.reset()
    yield
    listenbrainz_auth.reset()


@pytest.fixture(autouse=True)
def _reset_streaks():
    listenbrainz_history._transient_streak.clear()
    yield
    listenbrainz_history._transient_streak.clear()


@pytest.fixture
def db(tmp_path: Path):
    database = Database(str(tmp_path / "lbh.db"))
    try:
        yield database
    finally:
        database.close()


@pytest.fixture
def uid(db: Database) -> str:
    user_id = db.upsert_user("u1", "alice", "a@x.test", is_admin=False)["id"]
    db.upsert_scrobble_config(user_id, listenbrainz_username="alice_lb", listenbrainz_token=TOKEN)
    return user_id


@pytest.fixture
def lb(monkeypatch: pytest.MonkeyPatch) -> FakeListenBrainz:
    fake = FakeListenBrainz()
    monkeypatch.setattr(listenbrainz_history, "get_json", fake)
    return fake


def _rows(db: Database, source: Optional[str] = None) -> list[dict[str, Any]]:
    rows = [dict(r) for r in db.conn.execute("SELECT * FROM user_listens ORDER BY played_at").fetchall()]
    return [r for r in rows if source is None or r["source"] == source]


def _plex_row(db: Database, uid: str, artist: str, title: str, when: datetime) -> None:
    db.conn.execute(
        "INSERT INTO user_listens (user_id, artist, title, played_at, source) VALUES (?, ?, ?, ?, 'plex_history')",
        (uid, artist, title, when.isoformat(timespec="seconds")),
    )
    db.conn.commit()


def _run(db: Database) -> dict[str, int]:
    return listenbrainz_history.run_listenbrainz_history(db, MagicMock())


def test_listen_to_play_maps_fields() -> None:
    row = _listen(BASE_TS, "Title", "Artist", duration_ms=201000)
    row["track_metadata"]["release_name"] = "Album"
    play = listenbrainz_history.listen_to_play(row)
    assert play is not None
    assert (play.artist, play.title, play.album, play.ms_played) == ("Artist", "Title", "Album", 201000)
    assert play.played_at == datetime.fromtimestamp(BASE_TS, tz=timezone.utc)
    assert play.source == "listenbrainz_import"


def test_listen_to_play_skips_own_client() -> None:
    assert listenbrainz_history.listen_to_play(_listen(BASE_TS, submission_client="TrackSeerr")) is None
    assert listenbrainz_history.listen_to_play(_listen(BASE_TS, submission_client="navidrome")) is not None


def test_listen_to_play_skips_blank() -> None:
    assert listenbrainz_history.listen_to_play(_listen(BASE_TS, artist="  ")) is None
    row = _listen(BASE_TS)
    row["track_metadata"]["track_name"] = ""
    assert listenbrainz_history.listen_to_play(row) is None
    assert listenbrainz_history.listen_to_play({"listened_at": BASE_TS}) is None


def test_store_listens_skips_plex_row_with_feat_artist(db: Database, uid: str) -> None:
    when = datetime.fromtimestamp(BASE_TS, tz=timezone.utc)
    _plex_row(db, uid, "Walker & Royce", "Take Me To Your Leader", when)
    play = listenbrainz_history.listen_to_play(
        _listen(BASE_TS + 180, "Take Me to Your Leader", "Walker & Royce feat. Dances With White Girls")
    )
    assert listenbrainz_history.store_listens(db, uid, [play]) == (0, 1)
    assert len(_rows(db)) == 1


def test_store_listens_keeps_same_title_outside_window(db: Database, uid: str) -> None:
    when = datetime.fromtimestamp(BASE_TS, tz=timezone.utc)
    _plex_row(db, uid, "Band", "Again", when - timedelta(minutes=15))
    play = listenbrainz_history.listen_to_play(_listen(BASE_TS, "Again"))
    assert listenbrainz_history.store_listens(db, uid, [play]) == (1, 0)


def test_store_listens_forward_statuses_skipped(db: Database, uid: str) -> None:
    play = listenbrainz_history.listen_to_play(_listen(BASE_TS))
    listenbrainz_history.store_listens(db, uid, [play])
    row = _rows(db)[0]
    assert (row["lastfm_status"], row["listenbrainz_status"]) == ("skipped", "skipped")
    assert row["duration_ms"] is None


def test_store_listens_dedupes_within_batch(db: Database, uid: str) -> None:
    plays = [listenbrainz_history.listen_to_play(_listen(BASE_TS + d, "Twice")) for d in (0, 30)]
    assert listenbrainz_history.store_listens(db, uid, plays) == (1, 1)


def test_backfill_spans_runs(db: Database, uid: str, lb: FakeListenBrainz, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(listenbrainz_history, "PAGE_SIZE", 3)
    monkeypatch.setattr(listenbrainz_history, "MAX_PAGES_PER_RUN", 1)
    lb.listens = _series(8)
    for expected_rows, backfilling in ((3, 1), (6, 1), (8, 0)):
        result = _run(db)
        assert result["errors"] == 0
        assert result["backfilling"] == backfilling
        assert len(_rows(db)) == expected_rows
    state = db.get_listenbrainz_history_state(uid)
    assert state["backfill_done"] is True
    assert state["imported_total"] == 8
    assert state["newest_ts"] == lb.listens[-1]["listened_at"]
    assert state["oldest_ts"] == BASE_TS
    assert lb.headers[0] == {"Authorization": f"Token {TOKEN}"}


def test_forward_follow_uses_min_ts(
    db: Database, uid: str, lb: FakeListenBrainz, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(listenbrainz_history, "PAGE_SIZE", 3)
    lb.listens = _series(2)
    assert _run(db)["imported"] == 2
    newest = lb.listens[-1]["listened_at"]
    # more new listens than one page holds: all of them must arrive in the same run
    lb.listens += _series(7, start=newest + 3600)
    lb.calls.clear()
    result = _run(db)
    assert (result["imported"], result["duplicates"]) == (7, 0)
    assert lb.calls[0] == {"count": 3, "min_ts": newest}
    assert all("max_ts" not in c for c in lb.calls)
    assert len(_rows(db)) == 9
    assert db.get_listenbrainz_history_state(uid)["imported_total"] == 9


def test_empty_history_then_first_listens(db: Database, uid: str, lb: FakeListenBrainz) -> None:
    assert _run(db)["imported"] == 0
    assert db.get_listenbrainz_history_state(uid)["backfill_done"] is True
    lb.listens = _series(2)
    assert _run(db)["imported"] == 2


def test_disabled_switch_and_no_username_skipped(db: Database, uid: str, lb: FakeListenBrainz) -> None:
    other = db.upsert_user("u2", "bob", "b@x.test")["id"]
    db.upsert_scrobble_config(other, listenbrainz_token="t")
    off = db.upsert_user("u3", "cat", "c@x.test")["id"]
    db.upsert_scrobble_config(off, listenbrainz_username="cat_lb")
    gone = db.upsert_user("u4", "dan", "d@x.test")["id"]
    db.upsert_scrobble_config(gone, listenbrainz_username="dan_lb")
    db.conn.execute("UPDATE user_scrobble_configs SET listenbrainz_import_enabled = 0 WHERE user_id = ?", (off,))
    db.conn.execute("UPDATE users SET disabled = 1 WHERE id = ?", (gone,))
    db.conn.commit()
    assert [u["user_id"] for u in db.list_listenbrainz_import_users()] == [uid]
    assert _run(db)["users"] == 1


def test_error_saves_last_error_without_token(db: Database, uid: str, monkeypatch: pytest.MonkeyPatch) -> None:
    failing = MagicMock(side_effect=ImportListError("provider returned HTTP 401", status=401))
    monkeypatch.setattr(listenbrainz_history, "get_json", failing)
    result = _run(db)
    assert (result["users"], result["errors"], result["imported"]) == (1, 1, 0)
    state = db.get_listenbrainz_history_state(uid)
    assert state["last_error"] == "provider returned HTTP 401"
    assert TOKEN not in state["last_error"]
    assert state["backfill_done"] is False
    # one user's bad token does not pause ListenBrainz for the rest
    assert listenbrainz_auth.cooling_down() is False


def test_failure_midway_keeps_stored_pages_and_next_success_clears_error(
    db: Database, uid: str, lb: FakeListenBrainz, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(listenbrainz_history, "PAGE_SIZE", 3)
    lb.listens = _series(5)
    invalidate = MagicMock()
    monkeypatch.setattr(listenbrainz_history, "invalidate_user_discovery", invalidate)

    def _second_page_fails(url: str, *, params: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
        if "max_ts" in params:
            raise ImportListError("provider returned HTTP 503", status=503)
        return lb(url, params=params, headers=headers)

    monkeypatch.setattr(listenbrainz_history, "get_json", _second_page_fails)
    assert _run(db)["errors"] == 1
    assert len(_rows(db)) == 3
    assert db.get_listenbrainz_history_state(uid)["imported_total"] == 3
    invalidate.assert_called_once_with(db, uid)

    monkeypatch.setattr(listenbrainz_history, "get_json", lb)
    assert _run(db)["errors"] == 0
    state = db.get_listenbrainz_history_state(uid)
    assert state["last_error"] is None
    assert state["imported_total"] == 5


@pytest.mark.parametrize(
    "change",
    [{"listenbrainz_username": "other_lb"}, {"listenbrainz_username": None}, {"listenbrainz_import_enabled": False}],
)
@pytest.mark.parametrize("fetch_fails", [False, True])
def test_account_change_mid_run_stops_without_saving(
    db: Database,
    uid: str,
    lb: FakeListenBrainz,
    monkeypatch: pytest.MonkeyPatch,
    change: dict[str, Any],
    fetch_fails: bool,
) -> None:
    monkeypatch.setattr(listenbrainz_history, "PAGE_SIZE", 3)
    lb.listens = _series(8)

    def _change_during_second_page(url: str, *, params: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
        page = lb(url, params=params, headers=headers)
        if "max_ts" in params:
            # what PUT /config does while the request is in flight
            db.upsert_scrobble_config(uid, **change)
            db.delete_listenbrainz_history_state(uid)
            if fetch_fails:
                raise ImportListError("provider returned HTTP 503", status=503)
        return page

    monkeypatch.setattr(listenbrainz_history, "get_json", _change_during_second_page)
    result = _run(db)
    assert result["errors"] == int(fetch_fails)
    assert len(lb.calls) == 2
    assert len(_rows(db)) == 3
    assert db.get_listenbrainz_history_state(uid) is None


def test_cooling_down_skips_run(db: Database, uid: str, lb: FakeListenBrainz) -> None:
    listenbrainz_auth.note_failure(429)
    assert _run(db) == {"users": 0, "imported": 0, "duplicates": 0, "backfilling": 0, "errors": 0, "retrying": 0}
    assert lb.calls == []


def test_rate_limit_starts_cool_down(db: Database, uid: str, monkeypatch: pytest.MonkeyPatch) -> None:
    failing = MagicMock(side_effect=ImportListError("provider returned HTTP 429", status=429))
    monkeypatch.setattr(listenbrainz_history, "get_json", failing)
    assert _run(db)["errors"] == 1
    assert listenbrainz_auth.cooling_down() is True


def test_invalidates_discovery_only_when_imported(
    db: Database, uid: str, lb: FakeListenBrainz, monkeypatch: pytest.MonkeyPatch
) -> None:
    invalidate = MagicMock()
    monkeypatch.setattr(listenbrainz_history, "invalidate_user_discovery", invalidate)
    _run(db)
    invalidate.assert_not_called()
    lb.listens = _series(1)
    _run(db)
    invalidate.assert_called_once_with(db, uid)


def test_worker_records_task_run(db: Database, uid: str, lb: FakeListenBrainz) -> None:
    lb.listens = _series(2)
    assert listenbrainz_history.ListenBrainzHistoryWorker().run_once(db, MagicMock()) is True
    row = db.conn.execute(
        "SELECT * FROM task_runs WHERE task_id = 'listenbrainz_history' ORDER BY id DESC"
    ).fetchone()
    assert "imported=2" in dict(row)["message"]


def _busy() -> MagicMock:
    return MagicMock(side_effect=ImportListError("provider returned HTTP 502", status=502, transient=True))


def test_transient_error_not_counted_until_streak(db: Database, uid: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(listenbrainz_history, "get_json", _busy())
    for _ in range(3):
        result = _run(db)
        assert (result["errors"], result["retrying"]) == (0, 1)
    assert db.get_listenbrainz_history_state(uid)["last_error"] == "provider returned HTTP 502"
    result = _run(db)
    assert (result["errors"], result["retrying"]) == (1, 0)


def test_success_resets_transient_streak(
    db: Database, uid: str, lb: FakeListenBrainz, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(listenbrainz_history, "get_json", _busy())
    for _ in range(3):
        _run(db)
    monkeypatch.setattr(listenbrainz_history, "get_json", lb)
    _run(db)
    monkeypatch.setattr(listenbrainz_history, "get_json", _busy())
    result = _run(db)
    assert (result["errors"], result["retrying"]) == (0, 1)


def test_non_transient_error_counts_immediately(db: Database, uid: str, monkeypatch: pytest.MonkeyPatch) -> None:
    failing = MagicMock(side_effect=ImportListError("provider returned HTTP 404", status=404))
    monkeypatch.setattr(listenbrainz_history, "get_json", failing)
    result = _run(db)
    assert (result["errors"], result["retrying"]) == (1, 0)


def test_worker_transient_run_succeeds_with_retrying_message(
    db: Database, uid: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(listenbrainz_history, "get_json", _busy())
    assert listenbrainz_history.ListenBrainzHistoryWorker().run_once(db, MagicMock()) is True
    row = db.conn.execute(
        "SELECT * FROM task_runs WHERE task_id = 'listenbrainz_history' ORDER BY id DESC"
    ).fetchone()
    assert dict(row)["status"] == task_manager.STATUS_SUCCESS
    assert "retrying=1" in dict(row)["message"]


def test_summarize_run() -> None:
    base = {"users": 2, "imported": 0, "duplicates": 1, "backfilling": 0, "errors": 0, "retrying": 0}
    plain = "users=2, imported=0, duplicates=1, backfilling=0"
    assert listenbrainz_history.summarize_run(base) == (plain, None)
    assert listenbrainz_history.summarize_run({**base, "retrying": 1}) == (f"{plain}, retrying=1", None)
    assert listenbrainz_history.summarize_run({**base, "errors": 1}) == (plain, "1 user import(s) failed")
    assert listenbrainz_history.summarize_run({**base, "errors": 1, "imported": 3})[1] is None


def test_migration_v152_idempotent(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "v152.db"))
    try:
        assert SCHEMA_VERSION >= 152

        def _shape() -> list[tuple[Any, ...]]:
            return [
                tuple(r)[1:]
                for table in ("listenbrainz_history_state", "user_scrobble_configs")
                for r in db.conn.execute(f"PRAGMA table_info({table})").fetchall()
            ]

        fresh = _shape()
        with db._lock:
            cur = db.conn.cursor()
            cur.execute("DROP TABLE listenbrainz_history_state")
            cur.execute("ALTER TABLE user_scrobble_configs DROP COLUMN listenbrainz_import_enabled")
            db._migration_v152(cur)
            db._migration_v152(cur)
            db.conn.commit()
        assert _shape() == fresh
    finally:
        db.close()


def test_task_registered_pausable_and_manual() -> None:
    spec = task_manager.TASKS["listenbrainz_history"]
    assert spec.kind == task_manager.KIND_INTERVAL
    assert spec.default_interval_seconds == 900
    assert task_manager.WORKER_THREAD_TASKS["ListenBrainzHistoryWorkerThread"] == "listenbrainz_history"
    assert task_manager.WORKER_THREAD_TASKS["ManualListenBrainzHistoryTask"] == "listenbrainz_history"
    assert "listenbrainz_history" in task_manager.PAUSABLE_TASKS
    source = Path(task_routes.__file__).read_text(encoding="utf-8")
    assert 'elif task_id == "listenbrainz_history":' in source


def test_history_complete_flags(db: Database, uid: str) -> None:
    def save(done: bool) -> None:
        db.save_listenbrainz_history_state(
            uid, newest_ts=2, oldest_ts=1, backfill_done=done, last_run_at=None, last_error=None, imported_delta=0
        )

    assert db.listenbrainz_history_complete(uid) is False  # no state row yet
    save(False)
    assert db.listenbrainz_history_complete(uid) is False
    save(True)
    assert db.listenbrainz_history_complete(uid) is True
    db.upsert_scrobble_config(uid, listenbrainz_import_enabled=False)
    assert db.listenbrainz_history_complete(uid) is False
    db.upsert_scrobble_config(uid, listenbrainz_import_enabled=True, listenbrainz_username="  ")
    assert db.listenbrainz_history_complete(uid) is False
    db.upsert_scrobble_config(uid, listenbrainz_username="alice_lb")
    db.delete_listenbrainz_history_state(uid)
    assert db.get_listenbrainz_history_state(uid) is None
    assert db.listenbrainz_history_complete(uid) is False
