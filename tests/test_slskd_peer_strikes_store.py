"""Tests for Soulseek peer strikes, cooldowns, and peer-scoped blocklist rows."""

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from trackseerr.storage import Database


def test_strikes_escalate_and_go_final(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "strikes.db"))
    try:
        r1 = db.record_slskd_strike(
            "bob::%2Fmusic%2Fa.flac",
            "Peer never started the transfer",
            limit=3,
            cooldowns_minutes=(360, 1440),
            window_days=14,
        )
        r2 = db.record_slskd_strike(
            "bob::%2Fmusic%2Fa.flac",
            "Transfer stalled at 10%",
            limit=3,
            cooldowns_minutes=(360, 1440),
            window_days=14,
        )
        r3 = db.record_slskd_strike(
            "bob::%2Fmusic%2Fa.flac",
            "Soulseek transfer Rejected",
            limit=3,
            cooldowns_minutes=(360, 1440),
            window_days=14,
        )
        assert r1["strikes"] == 1 and r1["final"] is False and r1["limit"] == 3
        assert r2["strikes"] == 2 and r2["final"] is False
        assert r3["strikes"] == 3 and r3["final"] is True
        assert r2["retry_after"] > r1["retry_after"]
        assert r3["retry_after"] >= r2["retry_after"]
    finally:
        db.close()


def test_strike_window_resets_old_strikes(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "window.db"))
    try:
        release_id = "bob::%2Fa.flac"
        db.record_slskd_strike(
            release_id, "Peer never started the transfer", limit=3, cooldowns_minutes=(360, 1440), window_days=14
        )
        old_ts = (datetime.now(timezone.utc) - timedelta(days=15)).strftime("%Y-%m-%d %H:%M:%S")
        with db._lock:
            db.conn.execute(
                "UPDATE slskd_peer_strikes SET last_strike_at = ? WHERE strike_key = ?",
                (old_ts, release_id.lower()),
            )
            db.conn.commit()

        r = db.record_slskd_strike(
            release_id, "Transfer stalled at 5%", limit=3, cooldowns_minutes=(360, 1440), window_days=14
        )
        assert r["strikes"] == 1
        assert r["final"] is False
    finally:
        db.close()


def test_peer_offline_cools_every_file_of_that_user(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "offline.db"))
    try:
        db.record_slskd_user_strike("bob", "Peer offline")
        bob_cd = db.slskd_cooldown("bob::%2Fa.flac")
        assert bob_cd is not None
        assert bob_cd["reason"] == "Peer offline"
        assert bob_cd["strikes"] == 1
        assert db.slskd_cooldown("ann::%2Fa.flac") is None
    finally:
        db.close()


def test_cooldown_expires(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "expired.db"))
    try:
        release_id = "bob::%2Fa.flac"
        db.record_slskd_strike(
            release_id, "Transfer stalled at 0%", limit=3, cooldowns_minutes=(360,), window_days=14
        )
        past_ts = (datetime.now(timezone.utc) - timedelta(minutes=5)).strftime("%Y-%m-%d %H:%M:%S")
        with db._lock:
            db.conn.execute(
                "UPDATE slskd_peer_strikes SET retry_after = ? WHERE strike_key = ?",
                (past_ts, release_id.lower()),
            )
            db.conn.commit()
        assert db.slskd_cooldown(release_id) is None
    finally:
        db.close()


def test_clear_slskd_strikes_removes_release_row(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "clear.db"))
    try:
        release_id = "bob::%2Fa.flac"
        db.record_slskd_strike(
            release_id, "Transfer stalled at 0%", limit=3, cooldowns_minutes=(360,), window_days=14
        )
        assert db.slskd_cooldown(release_id) is not None
        db.clear_slskd_strikes(release_id)
        assert db.slskd_cooldown(release_id) is None
    finally:
        db.close()


def test_peer_scope_row_not_matched_by_title(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "peer_scope.db"))
    try:
        db.add_to_blocklist(source_title="X [FLAC]", release_guid="bob::p", scope="peer", reason="Peer offline")
        assert db.find_blocklist_entry(release_title="X [FLAC]", release_guid="ann::p") is None
        found = db.find_blocklist_entry(release_title="X [FLAC]", release_guid="bob::p")
        assert found is not None
        assert found["scope"] == "peer"
    finally:
        db.close()


def test_release_scope_still_matches_title(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "release_scope.db"))
    try:
        db.add_to_blocklist(source_title="Artist - Song [FLAC]", release_guid="bob::p", scope="release")
        found = db.find_blocklist_entry(release_title="artist - song [flac]", release_guid="ann::p")
        assert found is not None
        assert found["scope"] == "release"
    finally:
        db.close()


def test_add_to_blocklist_rejects_invalid_scope(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "invalid_scope.db"))
    try:
        with pytest.raises(ValueError):
            db.add_to_blocklist(source_title="X", scope="invalid")
    finally:
        db.close()


def test_soften_converts_only_peer_failures_and_is_idempotent(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "soften.db"))
    try:
        b1 = db.add_to_blocklist(
            source_title="Track 1 [FLAC]",
            release_guid="bob::%2F1.flac",
            reason="Peer never started the transfer (Queued, Remotely) after 15 min",
        )
        b2 = db.add_to_blocklist(
            source_title="Track 2 [FLAC]",
            release_guid="ann::%2F2.flac",
            reason="Soulseek transfer Rejected",
        )
        b3 = db.add_to_blocklist(
            source_title="Track 3 [FLAC]",
            release_guid="dan::%2F3.flac",
            reason="Wrong song (duration mismatch)",
        )
        b4 = db.add_to_blocklist(
            source_title="Track 4 [FLAC]",
            release_guid="torrent-guid-123",
            reason="Peer never started the transfer",
        )

        res1 = db.convert_slskd_peer_blocks()
        assert res1 == {"converted": 2, "kept": 1}

        assert db.get_blocklist_item(b1["id"]) is None
        assert db.get_blocklist_item(b2["id"]) is None
        assert db.slskd_cooldown("bob::%2F1.flac") is not None
        assert db.slskd_cooldown("ann::%2F2.flac") is not None
        assert db.get_blocklist_item(b3["id"])["scope"] == "release"
        assert db.get_blocklist_item(b4["id"])["scope"] == "release"

        res2 = db.convert_slskd_peer_blocks()
        assert res2 == {"converted": 0, "kept": 1}
    finally:
        db.close()
