"""v140 Discover event log: store, rest rule, freshness, migration, and how for_me applies them."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from trackseerr import for_me
from trackseerr.storage import SCHEMA_VERSION, Database


@pytest.fixture
def db(tmp_path: Path):
    database = Database(str(tmp_path / "discover_events.db"))
    database.upsert_user("u1", "alice", "alice@example.com", is_admin=False)
    try:
        yield database
    finally:
        database.close()


def _event(db: Database, artist: str, event: str, ago: str, row: str = "because:0") -> None:
    db.conn.execute(
        "INSERT INTO user_discover_events (user_id, row_key, artist_key, event, created_at) "
        "VALUES ('u1', ?, ?, ?, datetime('now', ?))",
        (row, artist, event, ago),
    )
    db.conn.commit()


def test_schema_version_and_table(db: Database) -> None:
    assert SCHEMA_VERSION >= 140
    cols = {r[1] for r in db.conn.execute("PRAGMA table_info(user_discover_events)").fetchall()}
    assert cols == {"user_id", "row_key", "artist_key", "event", "created_at"}
    idx = {r[1] for r in db.conn.execute("PRAGMA index_list(user_discover_events)").fetchall()}
    assert {"idx_user_discover_events_user_artist", "idx_user_discover_events_created"} <= idx


def test_migration_v140_is_idempotent_and_matches_schema(db: Database) -> None:
    cur = db.conn.cursor()
    db._migration_v140(cur)
    db._migration_v140(cur)
    with pytest.raises(Exception):
        db.conn.execute("INSERT INTO user_discover_events (user_id, row_key, artist_key, event) VALUES ('u1', 'r', 'a', 'bogus')")
    fresh_sql = Path(__file__).resolve().parent.parent / "trackseerr" / "storage_schema.sql"
    assert "CREATE TABLE user_discover_events" in fresh_sql.read_text()


def test_discover_event_store_validates_prunes_and_dedups_shown(db: Database) -> None:
    assert db.add_discover_event("u1", "r", "  ", "shown") is False
    with pytest.raises(ValueError):
        db.add_discover_event("u1", "r", "x", "bogus")
    db.add_discover_event("u1", "r", "old", "opened")
    db.conn.execute("UPDATE user_discover_events SET created_at = datetime('now', '-100 days')")
    db.conn.commit()
    db._discover_pruned_at.clear()
    assert db.add_discover_event("u1", "r", "new", "opened") is True
    assert [r[0] for r in db.conn.execute("SELECT artist_key FROM user_discover_events").fetchall()] == ["new"]
    assert db.add_discover_shown("u1", "r", "k") is True
    assert db.add_discover_shown("u1", "r", "k") is False  # one per artist per row per 24 h


def test_rested_after_three_days_untouched(db: Database) -> None:
    for ago in ("-1 days", "-2 days", "-3 days"):
        _event(db, "tired", "shown", ago)
    for ago in ("-1 days", "-2 days"):
        _event(db, "twice", "shown", ago)
    for ago in ("-1 days", "-2 days", "-3 days"):
        _event(db, "engaged", "shown", ago)
    _event(db, "engaged", "opened", "-1 days")
    for ago in ("-1 days", "-2 days", "-3 days"):
        _event(db, "gem only", "shown", ago, row="gems")
    for _ in range(4):  # many views on the same day still count as one day
        _event(db, "same day", "shown", "-1 hours")
    rested, _fresh = db.discover_rest_state("u1")
    assert rested == {"tired"}


def test_rest_lifts_after_fourteen_days(db: Database) -> None:
    for ago in ("-20 days", "-19 days", "-18 days"):
        _event(db, "back", "shown", ago)
    for ago in ("-16 days", "-15 days", "-13 days"):
        _event(db, "still resting", "shown", ago)
    rested, _fresh = db.discover_rest_state("u1")
    assert rested == {"still resting"}


def test_fresh_bonus_first_day(db: Database) -> None:
    _event(db, "new today", "shown", "-2 hours")
    _event(db, "older", "shown", "-3 days")
    _event(db, "older", "shown", "-2 hours")
    _rested, fresh = db.discover_rest_state("u1")
    assert fresh == {"new today"}


def test_rest_state_is_per_user(db: Database) -> None:
    db.upsert_user("u2", "bob", "bob@example.com", is_admin=False)
    for ago in ("-1 days", "-2 days", "-3 days"):
        _event(db, "tired", "shown", ago)
    assert db.discover_rest_state("u2") == (set(), set())


def test_for_me_rows_skip_rested_and_pass_fresh(db: Database, monkeypatch) -> None:
    seen: dict = {}

    def fake_score(*_a, **kw):
        seen.update(kw)
        return []

    monkeypatch.setattr(for_me.recommend, "score_candidates", fake_score)
    for ago in ("-1 days", "-2 days", "-3 days"):
        _event(db, "tired", "shown", ago)
    _event(db, "new today", "shown", "-1 hours")
    ctx = for_me._RowCtx([], for_me.FeedbackView(), None)
    ctx.rested, ctx.fresh = for_me._load_rest_state(db, "u1")
    for_me._scored_rels(db, MagicMock(), [("S", 1.0)], ctx, mode="balanced", exclude={"seed"}, limit=10)
    assert seen["exclude"] == {"seed", "tired"}
    assert seen["fresh_keys"] == frozenset({"new today"})


def test_load_rest_state_survives_db_error(monkeypatch) -> None:
    import sqlite3

    broken = MagicMock()
    broken.discover_rest_state.side_effect = sqlite3.OperationalError("locked")
    assert for_me._load_rest_state(broken, "u1") == (frozenset(), frozenset())


def test_shown_dedupe_is_per_row(db: Database) -> None:
    assert db.add_discover_shown("u1", "gems", "k") is True
    assert db.add_discover_shown("u1", "because:0", "k") is True
    assert db.add_discover_shown("u1", "gems", "k") is False
    assert db.add_discover_shown("u1", "because:0", "k") is False
    assert db.conn.execute("SELECT COUNT(*) FROM user_discover_events").fetchone()[0] == 2
