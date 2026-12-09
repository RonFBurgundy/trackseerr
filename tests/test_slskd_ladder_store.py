"""Tests for Soulseek timeout ladders, user reliability stats, pinned sources, and peer block conversion."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from trackseerr.models import ActiveDownload, DownloadClientConfig, DownloadDriverType, DownloadStatus
from trackseerr.storage import Database
from trackseerr.storage_common import SLSKD_LADDER_MINUTES


def _parse_ts(ts: str) -> datetime:
    return datetime.fromisoformat(ts).replace(tzinfo=timezone.utc)


def _seed_library_tracks(db: Database, *track_ids: str) -> None:
    with db._lock:
        db.conn.execute(
            "INSERT OR IGNORE INTO library_artists (id, name, clean_name) VALUES ('art-1', 'Artist', 'artist')"
        )
        db.conn.execute(
            "INSERT OR IGNORE INTO library_albums (id, artist_id, title, clean_title) "
            "VALUES ('alb-1', 'art-1', 'Album', 'album')"
        )
        for idx, tid in enumerate(track_ids, start=1):
            db.conn.execute(
                "INSERT INTO library_tracks (id, album_id, artist_id, title, clean_title, track_number) "
                "VALUES (?, 'alb-1', 'art-1', ?, ?, ?)",
                (tid, f"Song {idx}", f"song {idx}", idx),
            )
        db.conn.commit()


def test_file_ladder_escalates_and_stays_weekly(tmp_path: Path) -> None:
    assert SLSKD_LADDER_MINUTES == (60, 360, 1440, 10080)
    db = Database(str(tmp_path / "ladder.db"))
    try:
        release_id = "bob::%2Fmusic%2Fa.flac"
        expected_minutes = [60, 360, 1440, 10080, 10080]
        got_minutes: list[int] = []

        for step, expected_min in enumerate(expected_minutes, start=1):
            before = datetime.now(timezone.utc)
            res = db.record_slskd_strike(release_id, f"Failure {step}")
            after = datetime.now(timezone.utc)

            assert res["strikes"] == step
            assert res["limit"] is None
            assert res["final"] is False
            got_minutes.append(res["cooldown_minutes"])

            retry_dt = _parse_ts(res["retry_after"])
            lo = before + timedelta(minutes=expected_min) - timedelta(seconds=5)
            hi = after + timedelta(minutes=expected_min) + timedelta(seconds=5)
            assert lo <= retry_dt <= hi

        assert got_minutes == expected_minutes
    finally:
        db.close()


def test_user_strike_escalates_and_cools_all_files(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "user_ladder.db"))
    try:
        expected_minutes = [60, 360, 1440, 10080, 10080]
        for step, expected_min in enumerate(expected_minutes, start=1):
            res = db.record_slskd_user_strike("bob", "Peer offline")
            assert res["strikes"] == step
            assert res["final"] is False
            assert res["cooldown_minutes"] == expected_min

        cd_a = db.slskd_cooldown("bob::%2Fmusic%2Fa.flac")
        cd_b = db.slskd_cooldown("bob::%2Fother%2Fb.mp3")
        assert cd_a is not None and cd_a["strikes"] == 5 and cd_a["reason"] == "Peer offline"
        assert cd_b is not None and cd_b["strikes"] == 5 and cd_b["reason"] == "Peer offline"
        assert db.slskd_cooldown("ann::%2Fmusic%2Fa.flac") is None
    finally:
        db.close()


def test_import_resets_user_and_file_and_drops_pins(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "import_reset.db"))
    try:
        _seed_library_tracks(db, "trk-1", "trk-2")
        release_id = "bob::%2Fsong.flac"

        db.create_download_client(
            DownloadClientConfig(
                id="cl-1",
                name="slskd",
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
                track_id="trk-1",
                status=DownloadStatus.DOWNLOADING.value,
            )
        )

        db.record_slskd_attempt("bob")
        db.record_slskd_strike(release_id, "Transfer stalled at 5%")
        db.record_slskd_user_strike("bob", "Peer offline")
        assert db.slskd_cooldown(release_id) is not None
        assert db.slskd_cooldown("bob::%2Fother.flac") is not None

        db.pin_slskd_source(
            release_id=release_id,
            track_id=None,
            album_id=None,
            request_id=None,
            username="bob",
            filename="/song.flac",
            size_bytes=1000,
            title="Song",
            artist="Artist",
            quality="FLAC",
            score=100,
        )
        db.pin_slskd_source(
            release_id="ann::%2Fsong.flac",
            track_id="trk-1",
            album_id="alb-1",
            request_id=None,
            username="ann",
            filename="/song.flac",
            size_bytes=1000,
            title="Song",
            artist="Artist",
            quality="FLAC",
            score=90,
        )
        db.pin_slskd_source(
            release_id="carol::%2Fother.flac",
            track_id="trk-2",
            album_id="alb-1",
            request_id=None,
            username="carol",
            filename="/other.flac",
            size_bytes=1000,
            title="Other",
            artist="Artist",
            quality="FLAC",
            score=80,
        )

        assert db.update_download_status("dl-1", status="imported") is True
        assert db.slskd_cooldown(release_id) is None
        assert db.slskd_cooldown("bob::%2Fother.flac") is None
        assert db.slskd_user_reliability("bob") == {"attempts": 1, "successes": 1}
        assert db.get_slskd_pin(release_id) is None
        assert db.get_slskd_pin("ann::%2Fsong.flac") is None
        assert db.get_slskd_pin("carol::%2Fother.flac") is not None
    finally:
        db.close()


def test_reliability_window_resets_after_30_days(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "reliability.db"))
    try:
        assert db.slskd_user_reliability("bob") == {"attempts": 0, "successes": 0}

        db.record_slskd_attempt("Bob")
        db.record_slskd_attempt("bob")
        db.record_slskd_success("BOB")
        assert db.slskd_user_reliability("bob") == {"attempts": 2, "successes": 1}

        old_ts = (datetime.now(timezone.utc) - timedelta(days=31)).strftime("%Y-%m-%d %H:%M:%S")
        with db._lock:
            db.conn.execute(
                "UPDATE slskd_user_stats SET window_started_at = ? WHERE username_lower = ?",
                (old_ts, "bob"),
            )
            db.conn.commit()

        assert db.slskd_user_reliability("bob") == {"attempts": 0, "successes": 0}

        db.record_slskd_attempt("bob")
        assert db.slskd_user_reliability("bob") == {"attempts": 1, "successes": 0}

        with db._lock:
            db.conn.execute(
                "UPDATE slskd_user_stats SET window_started_at = ? WHERE username_lower = ?",
                (old_ts, "bob"),
            )
            db.conn.commit()

        db.record_slskd_success("bob")
        assert db.slskd_user_reliability("bob") == {"attempts": 0, "successes": 1}
    finally:
        db.close()


def test_pin_lifecycle(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "pins.db"))
    try:
        _seed_library_tracks(db, "trk-1", "trk-2")
        rel_a = "bob::%2Frare_a.flac"
        rel_b = "ann::%2Frare_b.flac"
        rel_c = "bob::%2Frare_c.flac"

        db.pin_slskd_source(
            release_id=rel_a,
            track_id="trk-1",
            album_id="alb-1",
            request_id="req-1",
            username="bob",
            filename="/rare_a.flac",
            size_bytes=12345,
            title="Rare Song",
            artist="Artist",
            quality="FLAC",
            score=75,
        )
        db.pin_slskd_source(
            release_id=rel_b,
            track_id="trk-1",
            album_id="alb-1",
            request_id="req-1",
            username="ann",
            filename="/rare_b.flac",
            size_bytes=23456,
            title="Rare Song",
            artist="Artist",
            quality="FLAC",
            score=80,
        )
        db.pin_slskd_source(
            release_id=rel_c,
            track_id="trk-2",
            album_id="alb-1",
            request_id=None,
            username="bob",
            filename="/rare_c.flac",
            size_bytes=34567,
            title="Other Song",
            artist="Artist",
            quality="FLAC",
            score=60,
        )

        pin_a = db.get_slskd_pin(rel_a)
        assert pin_a is not None
        assert pin_a["username"] == "bob"
        assert pin_a["strikes"] == 0
        assert pin_a["retry_after"] is None

        due = db.list_due_slskd_pins()
        assert {p["release_id"] for p in due} == {rel_a, rel_b, rel_c}

        bob_pins = db.slskd_pins_for_user("BOB")
        assert {p["release_id"] for p in bob_pins} == {rel_a, rel_c}

        s1 = db.strike_slskd_pin(rel_a)
        assert s1["strikes"] == 1
        assert s1["cooldown_minutes"] == 60
        assert s1["last_tried_at"] is not None
        assert rel_a not in {p["release_id"] for p in db.list_due_slskd_pins()}

        # Re-pinning updates metadata while preserving strikes and retry_after.
        db.pin_slskd_source(
            release_id=rel_a,
            track_id="trk-1",
            album_id="alb-1",
            request_id="req-2",
            username="bob",
            filename="/rare_a.flac",
            size_bytes=12345,
            title="Rare Song (Updated)",
            artist="Artist",
            quality="FLAC",
            score=95,
        )
        pin_a2 = db.get_slskd_pin(rel_a)
        assert pin_a2 is not None
        assert pin_a2["strikes"] == 1
        assert pin_a2["retry_after"] == s1["retry_after"]
        assert pin_a2["score"] == 95
        assert pin_a2["title"] == "Rare Song (Updated)"

        # Make rel_a due with an older last_tried_at than rel_b (which gets a newer timestamp).
        older = (datetime.now(timezone.utc) - timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S")
        newer = (datetime.now(timezone.utc) - timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S")
        with db._lock:
            db.conn.execute(
                "UPDATE slskd_pinned_sources SET retry_after = ?, last_tried_at = ? WHERE release_id = ?",
                (older, older, rel_a),
            )
            db.conn.execute(
                "UPDATE slskd_pinned_sources SET retry_after = ?, last_tried_at = ? WHERE release_id = ?",
                (older, newer, rel_b),
            )
            db.conn.commit()

        ordered_due = [p["release_id"] for p in db.list_due_slskd_pins()]
        assert ordered_due == [rel_c, rel_a, rel_b]

        dropped = db.drop_slskd_pins_for_track("trk-1")
        assert dropped == 2
        assert db.get_slskd_pin(rel_a) is None
        assert db.get_slskd_pin(rel_b) is None
        assert db.get_slskd_pin(rel_c) is not None
    finally:
        db.close()


def test_convert_peer_blocks_to_strikes_idempotent(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "convert.db"))
    try:
        b_rel = db.add_to_blocklist(
            source_title="Track 1 [FLAC]",
            release_guid="bob::%2F1.flac",
            scope="release",
            reason="Peer never started the transfer (Queued, Remotely) after 15 min",
        )
        b_peer = db.add_to_blocklist(
            source_title="Track 2 [FLAC]",
            release_guid="ann::%2F2.flac",
            scope="peer",
            reason="Soulseek transfer Rejected",
        )
        b_wrong = db.add_to_blocklist(
            source_title="Track 3 [FLAC]",
            release_guid="dan::%2F3.flac",
            scope="release",
            reason="Wrong song (duration mismatch)",
        )
        b_torrent = db.add_to_blocklist(
            source_title="Track 4 [FLAC]",
            release_guid="torrent-guid-123",
            scope="release",
            reason="Peer never started the transfer",
        )

        old_created = (datetime.now(timezone.utc) - timedelta(days=2)).strftime("%Y-%m-%d %H:%M:%S")
        expected_old_retry = (datetime.now(timezone.utc) - timedelta(days=2) + timedelta(minutes=60)).strftime(
            "%Y-%m-%d %H:%M:%S"
        )
        with db._lock:
            db.conn.execute(
                "UPDATE download_blocklist SET created_at = ? WHERE id = ?",
                (old_created, b_rel["id"]),
            )
            db.conn.commit()

        res1 = db.convert_slskd_peer_blocks()
        assert res1 == {"converted": 2, "kept": 1}

        assert db.get_blocklist_item(b_rel["id"]) is None
        assert db.get_blocklist_item(b_peer["id"]) is None
        assert db.get_blocklist_item(b_wrong["id"]) is not None
        assert db.get_blocklist_item(b_torrent["id"]) is not None

        with db.reader() as conn:
            bob_row = conn.execute(
                "SELECT * FROM slskd_peer_strikes WHERE strike_key = ?",
                ("bob::%2F1.flac",),
            ).fetchone()
            ann_row = conn.execute(
                "SELECT * FROM slskd_peer_strikes WHERE strike_key = ?",
                ("ann::%2F2.flac",),
            ).fetchone()

        assert bob_row is not None
        assert bob_row["strikes"] == 1
        assert bob_row["first_strike_at"] == old_created
        assert bob_row["last_strike_at"] == old_created
        assert bob_row["retry_after"] == expected_old_retry
        assert db.slskd_cooldown("bob::%2F1.flac") is None  # old block already expired

        assert ann_row is not None
        assert ann_row["strikes"] == 1
        assert db.slskd_cooldown("ann::%2F2.flac") is not None  # recent block still cooling down

        res2 = db.convert_slskd_peer_blocks()
        assert res2 == {"converted": 0, "kept": 1}
    finally:
        db.close()
