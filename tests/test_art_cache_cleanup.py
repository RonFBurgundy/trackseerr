"""Tests for unowned cached artwork cleanup task and scheduler."""

import logging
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
from trackseerr import art_cache_cleanup, art_pipeline, art_thumbs, task_manager

pytestmark = pytest.mark.real_art_pipeline

NOW = datetime(2026, 12, 29, 0, 0, 0, tzinfo=timezone.utc)
OLD_ISO = (NOW - timedelta(days=100)).isoformat()
RECENT_ISO = (NOW - timedelta(days=10)).isoformat()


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
    assert test_db.get_library_album("alb-null")["art_last_served_at"] == NOW.isoformat()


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
