"""Tests for the manual Deezer/iTunes to MusicBrainz id relink task."""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from trackseerr import discovery_relink as dr
from trackseerr import task_manager
from trackseerr.storage import Database

ARTIST_MBID = "11111111-1111-4111-8111-111111111111"
RG_MBID = "22222222-2222-4222-8222-222222222222"
RG_MBID_2 = "33333333-3333-4333-8333-333333333333"


@pytest.fixture
def db(tmp_path: Path) -> Generator[Database, None, None]:
    database = Database(str(tmp_path / "relink.db"))
    database.upsert_user("u1", "u1", "u1@x.test", is_admin=False)
    try:
        yield database
    finally:
        database.close()


@pytest.fixture
def enricher(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    mock = MagicMock()
    mock.resolve_artist_mbid.return_value = (True, None)
    mock.artist_exact_hit_count.return_value = None
    mock.search_release_groups.return_value = []
    mock.search_recordings.return_value = []
    monkeypatch.setattr(dr, "get_shared_enricher", lambda _db: mock)
    return mock


def _request(db: Database, rid: str, foreign_id: str, artist: str, title: str, item_type: str = "album") -> None:
    db.conn.execute(
        "INSERT INTO music_requests (id, user_id, item_type, title, artist, foreign_id) VALUES (?, 'u1', ?, ?, ?, ?)",
        (rid, item_type, title, artist, foreign_id),
    )
    db.conn.commit()


def _library_album(db: Database, artist: str, title: str, rg_mbid: str | None) -> None:
    db.conn.execute(
        "INSERT INTO library_artists (id, name, clean_name) VALUES ('a1', ?, ?)",
        (artist, dr.clean_library_name(artist)),
    )
    db.conn.execute(
        "INSERT INTO library_albums (id, artist_id, title, clean_title, mb_release_group_id) VALUES ('al1', 'a1', ?, ?, ?)",
        (title, dr.clean_library_name(title), rg_mbid),
    )
    db.conn.commit()


def _foreign(db: Database, rid: str) -> str:
    return db.conn.execute("SELECT foreign_id FROM music_requests WHERE id = ?", (rid,)).fetchone()["foreign_id"]


def _hit(rg_id: str, title: str, artist: str) -> dict[str, Any]:
    return {"id": rg_id, "title": title, "artist_credit": artist, "is_various": False}


def test_relinks_via_library_mbid(db: Database, enricher: MagicMock) -> None:
    _library_album(db, "Radiohead", "OK Computer", RG_MBID)
    _request(db, "r1", "deezer:album:123", "Radiohead", "OK Computer")
    out = dr.run_relink(db)
    assert out["relinked"] == 1 and out["left"] == 0
    assert _foreign(db, "r1") == f"musicbrainz:release-group:{RG_MBID}"
    enricher.search_release_groups.assert_not_called()


def test_relinks_via_confident_unique_match(db: Database, enricher: MagicMock) -> None:
    _request(db, "r1", "itunes:album:9", "Radiohead", "Kid A")
    enricher.search_release_groups.return_value = [
        _hit(RG_MBID, "Kid A", "Radiohead"),
        _hit(RG_MBID_2, "Kid A Mnesia", "Radiohead"),
    ]
    out = dr.run_relink(db)
    assert out["relinked"] == 1
    assert _foreign(db, "r1") == f"musicbrainz:release-group:{RG_MBID}"


def test_relinks_artist_by_unique_name(db: Database, enricher: MagicMock) -> None:
    _request(db, "r1", "deezer:artist:5", "Radiohead", "Radiohead", item_type="artist")
    enricher.resolve_artist_mbid.return_value = (True, ARTIST_MBID)
    enricher.artist_exact_hit_count.return_value = 1
    dr.run_relink(db)
    assert _foreign(db, "r1") == f"musicbrainz:artist:{ARTIST_MBID}"


def test_ambiguous_left_untouched(db: Database, enricher: MagicMock) -> None:
    _request(db, "r1", "deezer:album:1", "Radiohead", "Kid A")
    _request(db, "r2", "deezer:artist:2", "Common", "Common", item_type="artist")
    enricher.search_release_groups.return_value = [
        _hit(RG_MBID, "Kid A", "Radiohead"),
        _hit(RG_MBID_2, "Kid A", "Radiohead"),
    ]
    enricher.resolve_artist_mbid.return_value = (True, ARTIST_MBID)
    enricher.artist_exact_hit_count.return_value = 3
    out = dr.run_relink(db)
    assert out["relinked"] == 0 and out["left"] == 2
    assert _foreign(db, "r1") == "deezer:album:1" and _foreign(db, "r2") == "deezer:artist:2"


def test_idempotent_second_run(db: Database, enricher: MagicMock) -> None:
    _library_album(db, "Radiohead", "OK Computer", RG_MBID)
    _request(db, "r1", "deezer:album:123", "Radiohead", "OK Computer")
    first = dr.run_relink(db)
    second = dr.run_relink(db)
    assert first["relinked"] == 1
    assert second["relinked"] == 0 and second["skipped"] == 1 and second["examined"] == 0


def test_dry_run_writes_nothing(db: Database, enricher: MagicMock) -> None:
    _library_album(db, "Radiohead", "OK Computer", RG_MBID)
    _request(db, "r1", "deezer:album:123", "Radiohead", "OK Computer")
    out = dr.run_relink(db, dry_run=True)
    assert out["relinked"] == 1 and out["dry_run"] is True
    assert out["samples"] == [
        {"table": "music_requests", "id": "r1", "from": "deezer:album:123", "to": f"musicbrainz:release-group:{RG_MBID}"}
    ]
    assert _foreign(db, "r1") == "deezer:album:123"
    assert db.get_kv(dr.CURSOR_KEY) is None


def test_read_only_refuses(db: Database, enricher: MagicMock, monkeypatch: pytest.MonkeyPatch) -> None:
    _library_album(db, "Radiohead", "OK Computer", RG_MBID)
    _request(db, "r1", "deezer:album:123", "Radiohead", "OK Computer")
    monkeypatch.setenv("READ_ONLY", "1")
    out = dr.run_relink(db)
    assert "read-only" in out["message"] and out["relinked"] == 0
    assert _foreign(db, "r1") == "deezer:album:123"
    assert "read-only" in dr._run_locked(db, None)["message"]


def test_bounded_and_resumable(db: Database, enricher: MagicMock) -> None:
    for i in range(3):
        _request(db, f"r{i}", f"deezer:album:{i}", "Nobody", f"Title {i}")
    first = dr.run_relink(db, max_rows=2)
    assert first["examined"] == 2 and first["left"] == 2
    second = dr.run_relink(db, max_rows=2)
    assert second["examined"] == 1  # picked up at the third row
    third = dr.run_relink(db, max_rows=2)
    assert third["examined"] == 2  # table finished, so the cursor started over


def test_issue_and_alias_columns_relink(db: Database, enricher: MagicMock) -> None:
    _library_album(db, "Radiohead", "OK Computer", RG_MBID)
    db.conn.execute(
        "INSERT INTO media_issues (id, media_title, artist, issue_type, problem_details, user_id, discovery_id, item_type) "
        "VALUES ('i1', 'OK Computer', 'Radiohead', 'x', 'y', 'u1', 'deezer:album:7', 'album')"
    )
    db.conn.commit()
    dr.run_relink(db)
    row = db.conn.execute("SELECT discovery_id FROM media_issues WHERE id = 'i1'").fetchone()
    assert row["discovery_id"] == f"musicbrainz:release-group:{RG_MBID}"


def test_task_registry_completeness() -> None:
    spec = task_manager.TASKS["discovery_relink"]
    assert spec.kind == task_manager.KIND_MANUAL and spec.group == task_manager.GROUP_METADATA
    assert spec.name == "Relink Deezer/iTunes ids"
    assert task_manager.WORKER_THREAD_TASKS["ManualDiscoveryRelinkTask"] == "discovery_relink"


def test_run_recorded_logs_manual_run(db: Database, enricher: MagicMock) -> None:
    dr._run_recorded(db, task_manager.TRIGGER_MANUAL)
    row = db.conn.execute("SELECT * FROM task_runs WHERE task_id = 'discovery_relink'").fetchone()
    assert row is not None and "Relinked 0" in (row["message"] or "")


def test_manual_dry_run_keeps_last_result_and_writes_nothing(db: Database, enricher: MagicMock) -> None:
    dr._last_run.clear()
    _library_album(db, "Radiohead", "OK Computer", RG_MBID)
    _request(db, "r1", "deezer:album:123", "Radiohead", "OK Computer")
    assert dr.last_result() is None
    dr._run_locked(db, None, None, True)
    result = dr.last_result()
    assert result is not None and result["dry_run"] is True and result["changed"] == 1
    assert result["has_collections"] is False
    assert result["examples"] == [
        {"name": "music_requests r1", "before": "deezer:album:123", "after": f"musicbrainz:release-group:{RG_MBID}"}
    ]
    assert _foreign(db, "r1") == "deezer:album:123"
    dr._last_run.clear()


def test_relinks_track_via_mb_recording_id_when_foreign_track_id_missing(db: Database, enricher: MagicMock) -> None:
    rec_mbid = "44444444-4444-4444-8444-444444444444"
    _library_album(db, "Radiohead", "OK Computer", RG_MBID)
    db.conn.execute(
        "INSERT INTO library_tracks (id, album_id, artist_id, title, clean_title, mb_recording_id, foreign_track_id) "
        "VALUES ('t1', 'al1', 'a1', 'Paranoid Android', ?, ?, NULL)",
        (dr.clean_library_name("Paranoid Android"), rec_mbid),
    )
    db.conn.commit()
    _request(db, "r1", "deezer:track:123", "Radiohead", "Paranoid Android", item_type="track")

    out = dr.run_relink(db)
    assert out["relinked"] == 1 and out["left"] == 0
    assert _foreign(db, "r1") == f"musicbrainz:recording:{rec_mbid}"
    enricher.search_recordings.assert_not_called()
