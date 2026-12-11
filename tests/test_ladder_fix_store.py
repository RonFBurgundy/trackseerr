"""Regression tests for Soulseek ladder storage fixes (ladder-fix-store)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from trackseerr.models import (
    ActiveDownload,
    DownloadClientConfig,
    DownloadDriverType,
    DownloadStatus,
)
from trackseerr.storage import Database
from trackseerr.storage_common import _merge_track_rows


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


def _seed_slskd_client(db: Database, client_id: str = "cl-1") -> None:
    db.create_download_client(
        DownloadClientConfig(
            id=client_id,
            name="slskd",
            driver_type=DownloadDriverType.SLSKD,
            host_url="http://slskd:5030",
        )
    )


def _seed_request(db: Database, request_id: str, user_id: str = "u-1") -> None:
    db.upsert_user(user_id, f"user_{user_id}", f"{user_id}@example.com")
    with db._lock:
        db.conn.execute(
            "INSERT INTO music_requests (id, user_id, item_type, title, artist) VALUES (?, ?, 'track', 'Song', 'Artist')",
            (request_id, user_id),
        )
        db.conn.commit()


def test_mixed_case_keys_escalate_one_row(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "mixed_case.db"))
    try:
        # Converted lowercase row (info_hash is stored lowercase by add_to_blocklist) then mixed-case strike -> 2.
        db.add_to_blocklist(
            source_title="Alice Song [FLAC]",
            release_guid=None,
            info_hash="Alice::Music%2FSong.flac",
            reason="Soulseek transfer Failed",
        )
        assert db.convert_slskd_peer_blocks() == {"converted": 1, "kept": 0}

        res = db.record_slskd_strike("Alice::Music%2FSong.flac", "Soulseek transfer Rejected")
        assert res["strikes"] == 2

        with db.reader() as conn:
            rows = conn.execute("SELECT strike_key, strikes FROM slskd_peer_strikes").fetchall()
        assert [(r["strike_key"], r["strikes"]) for r in rows] == [("alice::music%2fsong.flac", 2)]

        # Reverse order: mixed-case strike first, then lowercase strike escalates the same row.
        res1 = db.record_slskd_strike("Bob::Music%2FTrack.flac", "Timed out")
        res2 = db.record_slskd_strike("bob::music%2ftrack.flac", "Rejected")
        assert res1["strikes"] == 1
        assert res2["strikes"] == 2

        cd = db.slskd_cooldown("BOB::MUSIC%2FTRACK.FLAC")
        assert cd is not None and cd["strikes"] == 2

        db.clear_slskd_strikes("Bob::Music%2FTrack.flac")
        assert db.slskd_cooldown("bob::music%2ftrack.flac") is None
    finally:
        db.close()


def test_user_strike_cools_files_regardless_of_case(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "user_case.db"))
    try:
        res = db.record_slskd_user_strike("Alice", "Peer offline")
        assert res["strikes"] == 1

        for candidate in (
            "alice::music%2fa.flac",
            "Alice::Music%2FA.flac",
            "ALICE::%2FOther.mp3",
        ):
            cd = db.slskd_cooldown(candidate)
            assert cd is not None
            assert cd["strikes"] == 1
            assert cd["reason"] == "Peer offline"

        res2 = db.record_slskd_user_strike("  ALICE  ", "User offline again")
        assert res2["strikes"] == 2
        cd2 = db.slskd_cooldown("alice::%2Fx.flac")
        assert cd2 is not None and cd2["strikes"] == 2
    finally:
        db.close()


def test_wake_user_clears_strikes_and_makes_pins_due(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "wake_user.db"))
    try:
        rel_a1 = "Alice::%2FRare1.flac"
        rel_a2 = "alice::%2FRare2.flac"
        rel_unpinned = "Alice::%2FUnpinned.flac"
        rel_bob = "Bob::%2FBob.flac"

        db.pin_slskd_source(
            release_id=rel_a1,
            username="Alice",
            filename="/Rare1.flac",
            title="Rare 1",
        )
        db.pin_slskd_source(
            release_id=rel_a2,
            username="alice",
            filename="/Rare2.flac",
            title="Rare 2",
        )
        db.pin_slskd_source(
            release_id=rel_bob,
            username="Bob",
            filename="/Bob.flac",
            title="Bob Song",
        )

        db.strike_slskd_pin(rel_a1)
        db.strike_slskd_pin(rel_a2)
        db.strike_slskd_pin(rel_bob)
        db.record_slskd_user_strike("Alice", "Peer offline")
        db.record_slskd_strike(rel_a1, "Rejected")
        db.record_slskd_strike(rel_a2, "Timed out")
        db.record_slskd_strike(rel_unpinned, "Timed out")
        db.record_slskd_user_strike("Bob", "Peer offline")
        db.record_slskd_strike(rel_bob, "Rejected")

        assert db.list_due_slskd_pins() == []

        woken = db.make_slskd_pins_due_for_user("ALICE")
        assert woken == 2

        due_ids = {p["release_id"] for p in db.list_due_slskd_pins()}
        assert due_ids == {rel_a1, rel_a2}

        assert db.slskd_cooldown(rel_a1) is None
        assert db.slskd_cooldown(rel_a2) is None
        assert db.slskd_cooldown("Alice::%2FBrandNew.flac") is None  # user strike cleared
        assert db.slskd_cooldown(rel_unpinned) is not None  # unpinned file strike preserved
        assert db.slskd_cooldown(rel_bob) is not None
        assert db.slskd_cooldown("bob::%2Fother.flac") is not None
    finally:
        db.close()


def test_credit_false_keeps_strikes_pins_and_stats(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "credit_false.db"))
    try:
        _seed_library_tracks(db, "trk-1")
        _seed_request(db, "req-1")
        _seed_slskd_client(db)

        release_id = "Alice::%2FSong.flac"
        db.create_active_download(
            ActiveDownload(
                id="dl-1",
                request_id="req-1",
                title="Artist - Song",
                artist="Artist",
                client_id="cl-1",
                download_hash=release_id,
                track_id="trk-1",
                status=DownloadStatus.DOWNLOADING.value,
            )
        )

        db.record_slskd_attempt("Alice")
        db.record_slskd_strike(release_id, "Transfer stalled")
        db.record_slskd_user_strike("Alice", "Peer offline")
        db.pin_slskd_source(release_id=release_id, track_id="trk-1", username="Alice", filename="/Song.flac", title="Song")
        db.pin_slskd_source(release_id="bob::%2Falt.flac", track_id="trk-1", username="bob", filename="/alt.flac", title="Song")
        db.pin_slskd_source(release_id="carol::%2Freq.flac", request_id="req-1", username="carol", filename="/req.flac", title="Song")

        assert db.update_download_status("dl-1", status="imported", credit_slskd=False) is True

        dl = db.get_active_download("dl-1")
        assert dl is not None and dl["status"] == "imported"
        assert db.slskd_user_reliability("Alice") == {"attempts": 1, "successes": 0}
        assert db.slskd_cooldown(release_id) is not None
        assert db.slskd_cooldown("Alice::%2Fother.flac") is not None
        assert db.get_slskd_pin(release_id) is not None
        assert db.get_slskd_pin("bob::%2Falt.flac") is not None
        assert db.get_slskd_pin("carol::%2Freq.flac") is not None
    finally:
        db.close()


def test_import_drops_request_only_pins(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "req_pins.db"))
    try:
        _seed_request(db, "req-1")
        _seed_request(db, "req-2", user_id="u-2")
        _seed_slskd_client(db)

        db.create_active_download(
            ActiveDownload(
                id="dl-1",
                request_id="req-1",
                title="Artist - Song",
                artist="Artist",
                client_id="cl-1",
                download_hash="bob::%2Fwinner.flac",
                track_id=None,
                status=DownloadStatus.DOWNLOADING.value,
            )
        )

        db.pin_slskd_source(
            release_id="ann::%2Fother.flac",
            track_id=None,
            request_id="req-1",
            username="ann",
            filename="/other.flac",
            title="Song",
        )
        db.pin_slskd_source(
            release_id="carol::%2Fkeep.flac",
            track_id=None,
            request_id="req-2",
            username="carol",
            filename="/keep.flac",
            title="Other Song",
        )

        assert db.update_download_status("dl-1", status="imported") is True
        assert db.get_slskd_pin("ann::%2Fother.flac") is None
        assert db.get_slskd_pin("carol::%2Fkeep.flac") is not None
    finally:
        db.close()


def test_delete_slskd_pin(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "del_pin.db"))
    try:
        rel_a = "bob::%2Fa.flac"
        rel_b = "ann::%2Fb.flac"
        db.pin_slskd_source(release_id=rel_a, username="bob", filename="/a.flac", title="A")
        db.pin_slskd_source(release_id=rel_b, username="ann", filename="/b.flac", title="B")

        assert db.stamp_slskd_pin_tried(rel_a) is True
        pin_a = db.get_slskd_pin(rel_a)
        assert pin_a is not None and pin_a["last_tried_at"] is not None
        assert [p["release_id"] for p in db.list_due_slskd_pins()] == [rel_b, rel_a]
        assert db.stamp_slskd_pin_tried("missing::%2Fx.flac") is False

        assert db.delete_slskd_pin(rel_a) == 1
        assert db.get_slskd_pin(rel_a) is None
        assert db.get_slskd_pin(rel_b) is not None
        assert db.delete_slskd_pin(rel_a) == 0
    finally:
        db.close()


def test_merge_track_rows_keeps_pins(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "merge_pins.db"))
    try:
        _seed_library_tracks(db, "trk-keep", "trk-dupe")
        db.pin_slskd_source(
            release_id="bob::%2Fdupe.flac",
            track_id="trk-dupe",
            username="bob",
            filename="/dupe.flac",
            title="Song",
        )
        db.pin_slskd_source(
            release_id="ann::%2Fkeep.flac",
            track_id="trk-keep",
            username="ann",
            filename="/keep.flac",
            title="Song",
        )

        with db._lock:
            cur = db.conn.cursor()
            _merge_track_rows(cur, "trk-keep", ["trk-dupe"])
            db.conn.commit()

        pin_dupe = db.get_slskd_pin("bob::%2Fdupe.flac")
        pin_keep = db.get_slskd_pin("ann::%2Fkeep.flac")
        assert pin_dupe is not None and pin_dupe["track_id"] == "trk-keep"
        assert pin_keep is not None and pin_keep["track_id"] == "trk-keep"
        with db.reader() as conn:
            assert conn.execute("SELECT 1 FROM library_tracks WHERE id = 'trk-dupe'").fetchone() is None
    finally:
        db.close()


def test_convert_skips_malformed_ids(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "malformed.db"))
    try:
        b_empty_guid = db.add_to_blocklist(
            source_title="Malformed 1",
            release_guid="::foo.flac",
            reason="Soulseek transfer Failed",
        )
        b_ws_guid = db.add_to_blocklist(
            source_title="Malformed 2",
            release_guid="   ::bar.flac",
            reason="Soulseek transfer Failed",
        )
        b_empty_hash = db.add_to_blocklist(
            source_title="Malformed 3",
            release_guid=None,
            info_hash="::baz.flac",
            reason="Soulseek transfer Failed",
        )
        b_no_sep = db.add_to_blocklist(
            source_title="No Sep",
            release_guid="plain-guid",
            reason="Soulseek transfer Failed",
        )
        b_good = db.add_to_blocklist(
            source_title="Valid",
            release_guid="Alice::%2FGood.flac",
            reason="Soulseek transfer Failed",
        )

        res = db.convert_slskd_peer_blocks()
        assert res == {"converted": 1, "kept": 3}

        assert db.get_blocklist_item(b_empty_guid["id"]) is not None
        assert db.get_blocklist_item(b_ws_guid["id"]) is not None
        assert db.get_blocklist_item(b_empty_hash["id"]) is not None
        assert db.get_blocklist_item(b_no_sep["id"]) is not None
        assert db.get_blocklist_item(b_good["id"]) is None

        with db.reader() as conn:
            keys = [r["strike_key"] for r in conn.execute("SELECT strike_key FROM slskd_peer_strikes").fetchall()]
        assert keys == ["alice::%2fgood.flac"]
    finally:
        db.close()


def test_migration_v119_lowercases_and_merges_keys(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "mig_v119.db"))
    try:
        t1 = (datetime.now(timezone.utc) + timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S")
        t2 = (datetime.now(timezone.utc) + timedelta(hours=4)).strftime("%Y-%m-%d %H:%M:%S")
        t3 = (datetime.now(timezone.utc) + timedelta(hours=8)).strftime("%Y-%m-%d %H:%M:%S")

        with db._lock:
            cur = db.conn.cursor()
            cur.execute("DROP INDEX IF EXISTS idx_active_downloads_request")
            cur.execute(
                """
                INSERT INTO slskd_peer_strikes (
                    strike_key, username, strikes, last_reason, first_strike_at, last_strike_at, retry_after
                ) VALUES
                    ('Alice::Music%2FSong.flac', 'Alice', 3, 'Timed out', '2026-01-01 00:00:00', '2026-01-03 00:00:00', ?),
                    ('alice::music%2fsong.flac', 'alice', 1, 'Rejected', '2026-01-02 00:00:00', '2026-01-02 00:00:00', ?),
                    ('Bob::Dir%2FTrack.mp3', 'Bob', 2, 'Offline', '2026-01-01 00:00:00', '2026-01-02 00:00:00', ?),
                    ('Carol::X.flac', 'Carol', 2, 'Older', '2026-01-01 00:00:00', '2026-01-02 00:00:00', ?),
                    ('CAROL::x.flac', 'CAROL', 2, 'Newer', '2026-01-01 00:00:00', '2026-01-03 00:00:00', ?)
                """,
                (t1, t2, t1, t1, t3),
            )
            db._migration_v119(cur)
            db._migration_v119(cur)  # idempotent
            db.conn.commit()

        with db.reader() as conn:
            rows = {
                r["strike_key"]: dict(r)
                for r in conn.execute("SELECT * FROM slskd_peer_strikes").fetchall()
            }
            idx = conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index' AND name = 'idx_active_downloads_request'"
            ).fetchone()

        assert idx is not None
        assert set(rows.keys()) == {"alice::music%2fsong.flac", "bob::dir%2ftrack.mp3", "carol::x.flac"}

        alice = rows["alice::music%2fsong.flac"]
        assert alice["strikes"] == 3
        assert alice["retry_after"] == t2
        assert alice["first_strike_at"] == "2026-01-01 00:00:00"
        assert alice["last_strike_at"] == "2026-01-03 00:00:00"

        bob = rows["bob::dir%2ftrack.mp3"]
        assert bob["strikes"] == 2
        assert bob["retry_after"] == t1

        carol = rows["carol::x.flac"]
        assert carol["strikes"] == 2
        assert carol["retry_after"] == t3
    finally:
        db.close()
