"""Tests for unowned cached artwork cleanup task and scheduler."""

import logging
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest

from tests.test_art_pipeline import _cfg, _jpeg, _thumb_files  # noqa: F401
from tests.test_library_api import (  # noqa: F401
    _auth_headers,
    app_and_client,
    seeded_users,
    test_config,
    test_db,
)
from trackseerr import art_cache_cleanup, art_pipeline, art_thumbs, library_manager, read_only, settings_store, task_manager
from trackseerr.mediacover import mediacover_service

pytestmark = pytest.mark.real_art_pipeline

NOW = datetime(2026, 12, 29, 0, 0, 0, tzinfo=timezone.utc)
OLD_ISO = (NOW - timedelta(days=100)).isoformat()
RECENT_ISO = (NOW - timedelta(days=10)).isoformat()


@pytest.fixture(autouse=True)
def _reset_shutdown_flag():
    task_manager._shutting_down.clear()
    yield
    task_manager._shutting_down.clear()


def _seed_album(
    test_db,
    album_id: str,
    artist_id: str = "art-1",
    *,
    monitored: int = 0,
    artist_monitored: int = 1,
    last_served_at: str | None = OLD_ISO,
    has_file: bool = False,
) -> Path:
    test_db.upsert_library_artist(
        {"id": artist_id, "name": f"Artist {artist_id}", "monitored": artist_monitored}
    )
    test_db.upsert_library_album(
        {
            "id": album_id,
            "artist_id": artist_id,
            "title": f"Album {album_id}",
            "monitored": monitored,
            "cover_url": "https://img.example/cover.jpg",
        }
    )
    if has_file:
        test_db.upsert_library_track(
            {"id": f"trk-{album_id}", "album_id": album_id, "artist_id": artist_id, "title": "Track 1"}
        )
        with test_db._lock:
            test_db.conn.execute("UPDATE library_tracks SET has_file = 1 WHERE id = ?", (f"trk-{album_id}",))
            test_db.conn.commit()
    cover = art_pipeline.cached_art_path("album", album_id)
    _jpeg(cover)
    art_thumbs.pregenerate(cover, art_pipeline.thumb_dir())
    version = art_thumbs.art_version(cover)
    test_db.set_library_art_version("album", album_id, version)
    if last_served_at is not None:
        with test_db._lock:
            test_db.conn.execute(
                "UPDATE library_albums SET art_last_served_at = ? WHERE id = ?",
                (last_served_at, album_id),
            )
            test_db.conn.commit()
    return cover


def _seed_artist(
    test_db,
    artist_id: str,
    *,
    monitored: int = 0,
    last_served_at: str | None = OLD_ISO,
) -> Path:
    test_db.upsert_library_artist(
        {
            "id": artist_id,
            "name": f"Artist {artist_id}",
            "monitored": monitored,
            "image_url": "https://img.example/artist.jpg",
        }
    )
    poster = art_pipeline.cached_art_path("artist", artist_id)
    _jpeg(poster)
    art_thumbs.pregenerate(poster, art_pipeline.thumb_dir())
    test_db.set_library_art_version("artist", artist_id, art_thumbs.art_version(poster))
    if last_served_at is not None:
        with test_db._lock:
            test_db.conn.execute(
                "UPDATE library_artists SET art_last_served_at = ? WHERE id = ?",
                (last_served_at, artist_id),
            )
            test_db.conn.commit()
    return poster


def test_unowned_old_cover_is_removed(test_db, tmp_path):
    cover = _seed_album(test_db, "alb-old", monitored=0, artist_monitored=1, last_served_at=OLD_ISO)
    assert len(_thumb_files(tmp_path)) == len(art_thumbs.THUMB_SIZES)

    stats = art_cache_cleanup.cleanup(test_db, now=NOW)
    assert stats["removed"] == 1
    assert stats["bytes_freed"] > 0
    assert not cover.exists()
    assert _thumb_files(tmp_path) == []
    assert test_db.get_library_album("alb-old")["art_version"] is None


def test_recently_served_cover_kept(test_db, tmp_path):
    cover = _seed_album(test_db, "alb-recent", monitored=0, last_served_at=RECENT_ISO)

    stats = art_cache_cleanup.cleanup(test_db, now=NOW)
    assert stats["removed"] == 0
    assert cover.exists()
    assert len(_thumb_files(tmp_path)) == len(art_thumbs.THUMB_SIZES)


def test_owned_album_never_touched(test_db):
    cover = _seed_album(test_db, "alb-owned", monitored=0, last_served_at=OLD_ISO, has_file=True)
    listed_ids = {r["id"] for r in test_db.list_unowned_art_rows("album")}
    assert "alb-owned" not in listed_ids

    stats = art_cache_cleanup.cleanup(test_db, now=NOW)
    assert stats["removed"] == 0
    assert cover.exists()


def test_monitored_album_never_touched(test_db):
    cover = _seed_album(test_db, "alb-mon", monitored=1, last_served_at=OLD_ISO, has_file=False)
    listed_ids = {r["id"] for r in test_db.list_unowned_art_rows("album")}
    assert "alb-mon" not in listed_ids

    stats = art_cache_cleanup.cleanup(test_db, now=NOW)
    assert stats["removed"] == 0
    assert cover.exists()


def test_null_last_served_is_stamped_not_deleted(test_db):
    cover = _seed_album(test_db, "alb-null", monitored=0, last_served_at=None)

    stats = art_cache_cleanup.cleanup(test_db, now=NOW)
    assert stats["removed"] == 0
    assert stats["stamped"] == 1
    assert cover.exists()
    stamped_raw = test_db.get_library_album("alb-null")["art_last_served_at"]
    assert stamped_raw is not None
    expected = NOW - timedelta(days=76)
    assert abs((datetime.fromisoformat(stamped_raw) - expected).total_seconds()) <= 60


def test_never_viewed_cover_removed_after_grace(test_db):
    cover = _seed_album(test_db, "alb-grace", monitored=0, last_served_at=None)

    first = art_cache_cleanup.cleanup(test_db, now=NOW)
    assert first["stamped"] == 1
    assert cover.exists()

    early = art_cache_cleanup.cleanup(test_db, now=NOW + timedelta(days=13))
    assert early["removed"] == 0
    assert cover.exists()

    expired = art_cache_cleanup.cleanup(test_db, now=NOW + timedelta(days=15))
    assert expired["removed"] == 1
    assert not cover.exists()


def test_viewed_after_stamp_is_kept(test_db):
    cover = _seed_album(test_db, "alb-viewed", monitored=0, last_served_at=None)

    art_cache_cleanup.cleanup(test_db, now=NOW)
    assert test_db.mark_library_art_served("album", "alb-viewed", (NOW + timedelta(days=10)).isoformat())

    stats = art_cache_cleanup.cleanup(test_db, now=NOW + timedelta(days=15))
    assert stats["removed"] == 0
    assert cover.exists()


def test_stamps_are_batched_per_page(test_db):
    for i in range(3):
        _seed_album(test_db, f"alb-batch-{i}", monitored=0, last_served_at=None)

    seen_batches: list[int] = []
    orig_stamp = test_db.stamp_art_served_if_null

    def spy_stamp(kind: str, item_ids: list[tuple[str, str | None]], stamp_iso: str) -> int:
        seen_batches.append(len(item_ids))
        return orig_stamp(kind, item_ids, stamp_iso)

    with (
        patch.object(test_db, "stamp_art_served_if_null", side_effect=spy_stamp),
        patch.object(test_db, "mark_library_art_served", wraps=test_db.mark_library_art_served) as mark_spy,
    ):
        stats = art_cache_cleanup.cleanup(test_db, now=NOW, batch=2)

    assert stats["stamped"] == 3
    assert seen_batches == [2, 1]
    assert mark_spy.call_count == 0


def test_stamp_art_served_if_null_skips_set_rows(test_db):
    _seed_album(test_db, "alb-set", monitored=0, last_served_at=RECENT_ISO)
    _seed_album(test_db, "alb-unset-1", monitored=0, last_served_at=None)
    _seed_album(test_db, "alb-unset-2", monitored=0, last_served_at=None)

    stamp_iso = NOW.isoformat()
    assert test_db.stamp_art_served_if_null("album", [], stamp_iso) == 0
    changed = test_db.stamp_art_served_if_null(
        "album", [("alb-set", None), ("alb-unset-1", None), ("alb-unset-2", None)], stamp_iso
    )
    assert changed == 2
    assert test_db.get_library_album("alb-set")["art_last_served_at"] == RECENT_ISO
    assert test_db.get_library_album("alb-unset-1")["art_last_served_at"] == stamp_iso
    assert test_db.get_library_album("alb-unset-2")["art_last_served_at"] == stamp_iso


def test_artist_with_owned_album_kept(test_db):
    poster = _seed_artist(test_db, "art-owned", monitored=0, last_served_at=OLD_ISO)
    _seed_album(
        test_db,
        "alb-in-owned-art",
        artist_id="art-owned",
        monitored=0,
        artist_monitored=0,
        last_served_at=RECENT_ISO,
        has_file=True,
    )
    listed_ids = {r["id"] for r in test_db.list_unowned_art_rows("artist")}
    assert "art-owned" not in listed_ids

    stats = art_cache_cleanup.cleanup(test_db, now=NOW)
    assert stats["removed"] == 0
    assert poster.exists()


def test_unowned_artist_removed(test_db, tmp_path):
    poster = _seed_artist(test_db, "art-unowned", monitored=0, last_served_at=OLD_ISO)

    stats = art_cache_cleanup.cleanup(test_db, now=NOW)
    assert stats["removed"] == 1
    assert stats["bytes_freed"] > 0
    assert not poster.exists()
    assert _thumb_files(tmp_path) == []
    assert test_db.get_library_artist("art-unowned")["art_version"] is None


def test_cleanup_stops_when_asked(test_db):
    _seed_album(test_db, "alb-stop", monitored=0, last_served_at=OLD_ISO)
    stats = art_cache_cleanup.cleanup(test_db, now=NOW, should_stop=lambda: True)
    assert stats["checked"] == 0


def test_task_registered_and_manual_run(app_and_client, test_db, test_config, seeded_users):
    assert "unowned_art_cleanup" in task_manager.TASKS
    assert "unowned_art_cleanup" in task_manager.PAUSABLE_TASKS

    _, client = app_and_client
    h = _auth_headers(seeded_users["admin"], test_db, test_config)
    tasks = client.get("/api/system/tasks", headers=h).json()
    assert "unowned_art_cleanup" in {t["id"] for t in tasks}

    with patch.object(
        art_cache_cleanup,
        "cleanup",
        return_value={"checked": 0, "removed": 0, "stamped": 0, "bytes_freed": 0},
    ) as cl:
        r = client.post("/api/system/tasks/unowned_art_cleanup/run", headers=h)
        assert r.status_code == 200
        for _ in range(100):
            if cl.called:
                break
            time.sleep(0.02)
    assert cl.called


def test_unlink_error_is_logged_and_skipped(test_db, caplog):
    cover = _seed_album(test_db, "alb-perm", monitored=0, last_served_at=OLD_ISO)
    real_unlink = Path.unlink

    def fake_unlink(self: Path, missing_ok: bool = False) -> None:
        if self == cover:
            raise PermissionError("denied")
        real_unlink(self, missing_ok=missing_ok)

    with caplog.at_level(logging.WARNING, logger=art_cache_cleanup.logger.name):
        with patch.object(Path, "unlink", fake_unlink):
            stats = art_cache_cleanup.cleanup(test_db, now=NOW)

    assert stats["removed"] == 0
    assert cover.exists()
    assert any("denied" in rec.message and str(cover) in rec.message for rec in caplog.records)


def test_stamp_replaces_garbled_value(test_db):
    _seed_album(test_db, "alb-empty", monitored=0, last_served_at="")
    _seed_album(test_db, "alb-bad", monitored=0, last_served_at="not-a-date")
    _seed_album(test_db, "alb-raced", monitored=0, last_served_at=RECENT_ISO)

    stamp_iso = NOW.isoformat()
    changed = test_db.stamp_art_served_if_null(
        "album",
        [("alb-empty", ""), ("alb-bad", "not-a-date"), ("alb-raced", "not-a-date")],
        stamp_iso,
    )
    assert changed == 2
    assert test_db.get_library_album("alb-empty")["art_last_served_at"] == stamp_iso
    assert test_db.get_library_album("alb-bad")["art_last_served_at"] == stamp_iso
    assert test_db.get_library_album("alb-raced")["art_last_served_at"] == RECENT_ISO


def test_mark_served_heals_garbled_value(test_db):
    _seed_album(test_db, "alb-mark-empty", monitored=0, last_served_at="")
    _seed_album(test_db, "alb-mark-bad", monitored=0, last_served_at="not-a-date")

    now_iso = NOW.isoformat()
    assert test_db.mark_library_art_served("album", "alb-mark-empty", now_iso) is True
    assert test_db.mark_library_art_served("album", "alb-mark-bad", now_iso) is True
    assert test_db.get_library_album("alb-mark-empty")["art_last_served_at"] == now_iso
    assert test_db.get_library_album("alb-mark-bad")["art_last_served_at"] == now_iso


def test_mark_served_skips_recent(test_db):
    recent = (NOW - timedelta(hours=12)).isoformat()
    _seed_album(test_db, "alb-mark-recent", monitored=0, last_served_at=recent)

    assert test_db.mark_library_art_served("album", "alb-mark-recent", NOW.isoformat()) is False
    assert test_db.get_library_album("alb-mark-recent")["art_last_served_at"] == recent


def test_set_library_art_versions_batch(test_db):
    _seed_album(test_db, "alb-ver-1", monitored=0, last_served_at=RECENT_ISO)
    _seed_album(test_db, "alb-ver-2", monitored=0, last_served_at=RECENT_ISO)
    before_u1 = test_db.get_library_album("alb-ver-1")["updated_at"]
    before_u2 = test_db.get_library_album("alb-ver-2")["updated_at"]

    changed = test_db.set_library_art_versions("album", [("alb-ver-1", "v-new-1"), ("alb-ver-2", None)])
    assert changed == 2
    alb1 = test_db.get_library_album("alb-ver-1")
    alb2 = test_db.get_library_album("alb-ver-2")
    assert alb1["art_version"] == "v-new-1"
    assert alb2["art_version"] is None
    assert alb1["updated_at"] == before_u1
    assert alb2["updated_at"] == before_u2


def test_list_library_art_ids(test_db):
    _seed_album(test_db, "alb-ids-1", artist_id="art-ids-1", monitored=0, artist_monitored=0)
    _seed_album(test_db, "alb-ids-2", artist_id="art-ids-2", monitored=0, artist_monitored=0)

    assert test_db.list_library_art_ids("artist") == {"art-ids-1", "art-ids-2"}
    assert test_db.list_library_art_ids("album") == {"alb-ids-1", "alb-ids-2"}


def test_unowned_artist_query_excludes_artist_with_owned_album(test_db):
    _seed_artist(test_db, "art-has-owned", monitored=0, last_served_at=OLD_ISO)
    _seed_album(
        test_db,
        "alb-owned-trk",
        artist_id="art-has-owned",
        monitored=0,
        artist_monitored=0,
        has_file=True,
    )
    _seed_artist(test_db, "art-no-owned", monitored=0, last_served_at=OLD_ISO)
    _seed_album(
        test_db,
        "alb-unowned-trk",
        artist_id="art-no-owned",
        monitored=0,
        artist_monitored=0,
        has_file=False,
    )

    unowned_ids = {r["id"] for r in test_db.list_unowned_art_rows("artist")}
    assert "art-has-owned" not in unowned_ids
    assert "art-no-owned" in unowned_ids
    assert test_db.count_unowned_art_rows("artist") == 1


def test_cleanup_skips_when_backfill_holds_lock(test_db):
    _seed_album(test_db, "alb-lock", monitored=0, last_served_at=OLD_ISO)
    with art_pipeline.ART_MAINTENANCE_LOCK:
        result = art_cache_cleanup.run_cleanup_task(test_db, "manual")

    assert result is None
    assert test_db.list_task_runs(art_cache_cleanup.TASK_ID, "") == []


def test_cleanup_noop_in_read_only(test_db):
    cover = _seed_album(test_db, "alb-ro", monitored=0, last_served_at=OLD_ISO)
    with patch.object(read_only, "is_read_only", return_value=True):
        result = art_cache_cleanup.run_cleanup_task(test_db, "manual")

    assert result is None
    assert cover.exists()
    assert test_db.list_task_runs(art_cache_cleanup.TASK_ID, "") == []


def test_cleanup_noop_in_lidarr_mode(test_db):
    cover = _seed_album(test_db, "alb-lidarr", monitored=0, last_served_at=OLD_ISO)
    test_db.update_media_management_settings({"library_mode": library_manager.MODE_LIDARR})
    result = art_cache_cleanup.run_cleanup_task(test_db, "manual")

    assert result is None
    assert cover.exists()
    assert test_db.list_task_runs(art_cache_cleanup.TASK_ID, "") == []


def test_cover_unlink_failure_keeps_thumbs(test_db, tmp_path):
    cover = _seed_album(test_db, "alb-perm-thumbs", monitored=0, last_served_at=OLD_ISO)
    thumbs_before = _thumb_files(tmp_path)
    version_before = test_db.get_library_album("alb-perm-thumbs")["art_version"]
    assert len(thumbs_before) == len(art_thumbs.THUMB_SIZES)
    assert version_before is not None

    real_unlink = Path.unlink

    def fake_unlink(self: Path, missing_ok: bool = False) -> None:
        if self == cover:
            raise PermissionError("denied")
        real_unlink(self, missing_ok=missing_ok)

    with patch.object(Path, "unlink", fake_unlink):
        stats = art_cache_cleanup.cleanup(test_db, now=NOW)

    assert stats["removed"] == 0
    assert cover.exists()
    assert _thumb_files(tmp_path) == thumbs_before
    assert test_db.get_library_album("alb-perm-thumbs")["art_version"] == version_before


def test_versions_written_in_batches(test_db):
    for i in range(3):
        _seed_album(test_db, f"alb-vbatch-{i}", monitored=0, last_served_at=OLD_ISO)

    seen_batches: list[int] = []
    orig_batch = test_db.set_library_art_versions

    def spy_batch(kind: str, updates: list[tuple[str, str | None]]) -> int:
        seen_batches.append(len(updates))
        return orig_batch(kind, updates)

    with (
        patch.object(test_db, "set_library_art_versions", side_effect=spy_batch),
        patch.object(test_db, "set_library_art_version", wraps=test_db.set_library_art_version) as single_spy,
    ):
        stats = art_cache_cleanup.cleanup(test_db, now=NOW, batch=2)

    assert stats["removed"] == 3
    assert seen_batches == [2, 1]
    assert single_spy.call_count == 0
    for i in range(3):
        assert test_db.get_library_album(f"alb-vbatch-{i}")["art_version"] is None


def test_orphan_cover_removed_after_7_days(test_db, tmp_path):
    # Live row (recent) should stay untouched.
    live_cover = _seed_album(test_db, "alb-live", monitored=0, last_served_at=RECENT_ISO)
    live_thumbs = set(_thumb_files(tmp_path))

    # Orphan album cover, 8 days old -> removed along with its thumbnails.
    old_orphan = mediacover_service.get_album_cover_path("alb-orphan-old")
    _jpeg(old_orphan)
    old_ts = (NOW - timedelta(days=8)).timestamp()
    os.utime(old_orphan, (old_ts, old_ts))
    art_thumbs.pregenerate(old_orphan, art_pipeline.thumb_dir())
    old_orphan_thumbs = set(_thumb_files(tmp_path)) - live_thumbs
    assert len(old_orphan_thumbs) == len(art_thumbs.THUMB_SIZES)

    # Orphan album cover, 2 days old -> kept.
    young_orphan = mediacover_service.get_album_cover_path("alb-orphan-young")
    _jpeg(young_orphan)
    young_ts = (NOW - timedelta(days=2)).timestamp()
    os.utime(young_orphan, (young_ts, young_ts))

    # Orphan artist banner, 8 days old -> removed.
    old_artist_banner = mediacover_service.get_artist_banner_path("art-orphan-old")
    _jpeg(old_artist_banner)
    os.utime(old_artist_banner, (old_ts, old_ts))

    stats = art_cache_cleanup.cleanup(test_db, now=NOW)
    assert stats["orphans_removed"] == 2
    assert stats["bytes_freed"] > 0
    assert not old_orphan.exists()
    assert not old_artist_banner.exists()
    assert all(not p.exists() for p in old_orphan_thumbs)
    assert young_orphan.exists()
    assert live_cover.exists()
    assert all(p.exists() for p in live_thumbs)


def test_orphan_sweep_skipped_when_cancelled(test_db):
    old_orphan = mediacover_service.get_album_cover_path("alb-orphan-cancel")
    _jpeg(old_orphan)
    old_ts = (NOW - timedelta(days=8)).timestamp()
    os.utime(old_orphan, (old_ts, old_ts))

    stats = art_cache_cleanup.cleanup(test_db, now=NOW, should_stop=lambda: True)
    assert stats["orphans_removed"] == 0
    assert old_orphan.exists()


def test_shutdown_stop_records_interrupted_message(test_db):
    _seed_album(test_db, "alb-shutdown", monitored=0, last_served_at=OLD_ISO)
    stats = art_cache_cleanup.run_cleanup_task(test_db, "scheduled", should_stop=lambda: True)
    assert stats is not None
    runs = test_db.list_task_runs(art_cache_cleanup.TASK_ID, "", limit=1)
    assert runs and runs[0]["status"] == "cancelled"
    assert runs[0]["message"] == settings_store.INTERRUPTED_RUN_MESSAGE == "interrupted by restart"


def test_user_cancel_message_prefix(test_db):
    def fake_cleanup(db, should_stop=None, handle=None):
        assert should_stop is not None
        assert task_manager.request_cancel(art_cache_cleanup.TASK_ID) is True
        assert should_stop() is True
        return {"checked": 2, "removed": 1, "stamped": 0, "bytes_freed": 500_000, "orphans_removed": 0}

    with patch.object(art_cache_cleanup, "cleanup", side_effect=fake_cleanup):
        stats = art_cache_cleanup.run_cleanup_task(test_db, "manual")

    assert stats is not None
    runs = test_db.list_task_runs(art_cache_cleanup.TASK_ID, "", limit=1)
    assert runs and runs[0]["status"] == "cancelled"
    assert runs[0]["message"].startswith("interrupted; ")


def test_view_between_page_and_unlink_keeps_cover(test_db):
    cover = _seed_album(test_db, "alb-raced-view", monitored=0, last_served_at=OLD_ISO)
    orig_list = test_db.list_unowned_art_rows

    def list_then_view(kind: str, after_id: str = "", limit: int = 500):
        rows = orig_list(kind, after_id, limit)
        if kind == "album" and any(r["id"] == "alb-raced-view" for r in rows):
            test_db.mark_library_art_served("album", "alb-raced-view", RECENT_ISO)
        return rows

    with patch.object(test_db, "list_unowned_art_rows", side_effect=list_then_view):
        stats = art_cache_cleanup.cleanup(test_db, now=NOW)

    assert stats["removed"] == 0
    assert cover.exists()
    assert test_db.get_library_album("alb-raced-view")["art_version"] is not None


def test_monitored_between_page_and_unlink_keeps_cover(test_db):
    cover = _seed_album(test_db, "alb-raced-mon", monitored=0, last_served_at=OLD_ISO)
    orig_list = test_db.list_unowned_art_rows

    def list_then_monitor(kind: str, after_id: str = "", limit: int = 500):
        rows = orig_list(kind, after_id, limit)
        if kind == "album" and any(r["id"] == "alb-raced-mon" for r in rows):
            with test_db._lock:
                test_db.conn.execute("UPDATE library_albums SET monitored = 1 WHERE id = ?", ("alb-raced-mon",))
                test_db.conn.commit()
        return rows

    with patch.object(test_db, "list_unowned_art_rows", side_effect=list_then_monitor):
        stats = art_cache_cleanup.cleanup(test_db, now=NOW)

    assert stats["removed"] == 0
    assert cover.exists()
    assert test_db.get_library_album("alb-raced-mon")["art_version"] is not None


def test_unowned_artist_banner_removed(test_db, tmp_path):
    poster = _seed_artist(test_db, "art-banner", monitored=0, last_served_at=OLD_ISO)
    banner = mediacover_service.get_artist_banner_path("art-banner")
    _jpeg(banner, w=1200, h=400, color=(10, 40, 200))
    poster_size = poster.stat().st_size
    banner_size = banner.stat().st_size

    stats = art_cache_cleanup.cleanup(test_db, now=NOW)

    assert stats["removed"] == 1
    assert not poster.exists()
    assert not banner.exists()
    assert _thumb_files(tmp_path) == []
    assert stats["bytes_freed"] >= poster_size + banner_size


def test_cleanup_shutdown_flag_records_interrupted(test_db):
    def fake_cleanup(db, should_stop=None, handle=None):
        assert should_stop is not None
        task_manager.begin_shutdown()
        task_manager.cancel_all_manual_runs()
        assert should_stop() is True
        return {"checked": 1, "removed": 0, "stamped": 0, "bytes_freed": 0, "orphans_removed": 0}

    with patch.object(art_cache_cleanup, "cleanup", side_effect=fake_cleanup):
        stats = art_cache_cleanup.run_cleanup_task(test_db, "scheduled")

    assert stats is not None
    runs = test_db.list_task_runs(art_cache_cleanup.TASK_ID, "", limit=1)
    assert runs and runs[0]["status"] == "cancelled"
    assert runs[0]["message"] == settings_store.INTERRUPTED_RUN_MESSAGE == "interrupted by restart"


def test_file_imported_before_unlink_keeps_cover(test_db):
    cover = _seed_album(test_db, "alb-raced-import", monitored=0, last_served_at=OLD_ISO)
    orig_list = test_db.list_unowned_art_rows

    def list_then_import(kind: str, after_id: str = "", limit: int = 500):
        rows = orig_list(kind, after_id, limit)
        if kind == "album" and any(r["id"] == "alb-raced-import" for r in rows):
            test_db.upsert_library_track(
                {"id": "trk-raced-import", "album_id": "alb-raced-import", "artist_id": "art-1", "title": "Imported"}
            )
            with test_db._lock:
                test_db.conn.execute("UPDATE library_tracks SET has_file = 1 WHERE id = ?", ("trk-raced-import",))
                test_db.conn.commit()
        return rows

    with patch.object(test_db, "list_unowned_art_rows", side_effect=list_then_import):
        stats = art_cache_cleanup.cleanup(test_db, now=NOW)

    assert stats["removed"] == 0
    assert cover.exists()
    assert test_db.get_library_album("alb-raced-import")["art_version"] is not None


def test_artist_with_monitored_album_not_eligible(test_db):
    poster = _seed_artist(test_db, "art-mon-alb", monitored=0, last_served_at=OLD_ISO)
    test_db.upsert_library_album(
        {"id": "alb-mon-child", "artist_id": "art-mon-alb", "title": "Monitored Child", "monitored": 1}
    )

    assert test_db.list_unowned_art_rows("artist") == []
    assert art_cache_cleanup._still_eligible_for_deletion(test_db, "artist", "art-mon-alb", NOW) is False

    stats = art_cache_cleanup.cleanup(test_db, now=NOW)
    assert stats["removed"] == 0
    assert poster.exists()


def test_store_album_has_files_and_artist_has_owned_or_monitored_album(test_db):
    test_db.upsert_library_artist({"id": "art-helper", "name": "Helper Artist", "monitored": 0})
    test_db.upsert_library_album({"id": "alb-helper", "artist_id": "art-helper", "title": "Helper", "monitored": 0})

    assert test_db.album_has_files("alb-helper") is False
    assert test_db.artist_has_owned_or_monitored_album("art-helper") is False

    test_db.upsert_library_album({"id": "alb-helper-mon", "artist_id": "art-helper", "title": "Mon", "monitored": 1})
    assert test_db.artist_has_owned_or_monitored_album("art-helper") is True

    test_db.upsert_library_track(
        {"id": "trk-helper", "album_id": "alb-helper", "artist_id": "art-helper", "title": "Owned"}
    )
    with test_db._lock:
        test_db.conn.execute("UPDATE library_tracks SET has_file = 1 WHERE id = ?", ("trk-helper",))
        test_db.conn.commit()
    assert test_db.album_has_files("alb-helper") is True

    # Owned album alone (no monitored album) also makes artist_has_owned_or_monitored_album True.
    with test_db._lock:
        test_db.conn.execute("UPDATE library_albums SET monitored = 0 WHERE id = ?", ("alb-helper-mon",))
        test_db.conn.commit()
    assert test_db.artist_has_owned_or_monitored_album("art-helper") is True
