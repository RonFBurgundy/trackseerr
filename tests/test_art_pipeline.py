"""Lidarr-style art: derivatives pre-generated when art lands, versioned immutable URLs, backfill, pre-cache."""

import os
import shutil
import sqlite3
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image
import pytest

from trackseerr.api.dependencies import get_discovery_client, get_mbid_enricher
from trackseerr import art_pipeline, art_thumbs, lidarr_library
from trackseerr.library_scanner import library_scanner
from trackseerr.mediacover import mediacover_service
from trackseerr.storage import SCHEMA_VERSION, Database
from tests.test_library_api import (  # noqa: F401  (fixtures + helpers shared with the library API suite)
    _auth_headers,
    app_and_client,
    seeded_users,
    test_config,
    test_db,
)

# This module exercises the real schedulers (conftest stubs them for every other test); each test drains its pools.
pytestmark = pytest.mark.real_art_pipeline

IMMUTABLE = "private, max-age=31536000, immutable"
REVALIDATED = "private, max-age=86400"


@pytest.fixture(autouse=True)
def _cfg(tmp_path, monkeypatch):
    base = tmp_path / "cfg"
    monkeypatch.setattr(mediacover_service, "base_dir", base)
    monkeypatch.setattr(mediacover_service, "artists_dir", base / "mediacover" / "artists")
    monkeypatch.setattr(mediacover_service, "albums_dir", base / "mediacover" / "albums")


@pytest.fixture(autouse=True)
def _reset_shutdown_flag():
    from trackseerr import task_manager

    task_manager._shutting_down.clear()
    yield
    task_manager._shutting_down.clear()


def _jpeg(path: Path, w=900, h=900, color=(200, 30, 30)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (w, h), color).save(path, "JPEG")


def _settle(db: Database, kind: str, item_id: str) -> dict:
    """Registers the art the route would serve (queued thumbnails and the published version included)."""
    row = db.get_library_artist(item_id) if kind == "artist" else db.get_library_album(item_id)
    art_pipeline.register_served_art(db, kind, row, db.get_media_management_settings())
    assert art_thumbs.wait_idle(5)
    return db.get_library_artist(item_id) if kind == "artist" else db.get_library_album(item_id)


def _thumb_files(tmp_path) -> list[Path]:
    d = tmp_path / "cfg" / "mediacover" / "thumbs"
    return sorted(d.glob("*.jpg")) if d.exists() else []


@pytest.fixture
def album(test_db, tmp_path):
    d = tmp_path / "music" / "Band" / "Alb"
    _jpeg(d / "cover.jpg")
    test_db.update_media_management_settings({"root_folder_path": str(tmp_path / "music")})
    art = test_db.upsert_library_artist({"id": "art-p", "name": "Band", "path": str(d.parent)})
    alb = test_db.upsert_library_album(
        {"id": "alb-p", "artist_id": art["id"], "title": "Alb", "path": str(d), "cover_url": "/api/library/albums/alb-p/cover"}
    )
    return alb, d / "cover.jpg"




# ------------------------------------------------------------------------------------------------ pre-generation


def test_derivatives_generated_when_remote_art_is_cached_and_no_lazy_resize_afterwards(
    app_and_client, test_db, test_config, seeded_users, tmp_path
):
    _, client = app_and_client
    h = _auth_headers(seeded_users["admin"], test_db, test_config)
    art = test_db.upsert_library_artist({"id": "art-r", "name": "R"})
    test_db.upsert_library_album(
        {"id": "alb-r", "artist_id": art["id"], "title": "Remote", "cover_url": "https://img.example/c.jpg"}
    )

    def fake_cache(self, target, url, *a, **kw):
        _jpeg(target)
        return True

    with patch("trackseerr.mediacover.MediaCoverService.cache_image", fake_cache):
        art_pipeline.cache_remote_art(
            test_db, "album", test_db.get_library_album("alb-r"), test_db.get_media_management_settings()
        )
        assert mediacover_service.wait_idle(5)
    assert len(_thumb_files(tmp_path)) == len(art_thumbs.THUMB_SIZES)  # made by the download hook
    version = test_db.get_library_album("alb-r")["art_version"]
    assert version

    with patch.object(art_thumbs, "_resize", wraps=art_thumbs._resize) as spy:
        for size in (250, 500):
            r = client.get(f"/api/library/albums/alb-r/cover?v={version}&size={size}", headers=h)
            assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    assert spy.call_count == 0


def test_scanner_registers_folder_art_version_and_thumbs(test_db, album, tmp_path):
    alb, cover = album
    library_scanner._register_art(test_db, "album", alb, test_db.get_media_management_settings())
    assert art_thumbs.wait_idle(5)
    assert test_db.get_library_album(alb["id"])["art_version"] == art_thumbs.art_version(cover)
    assert art_thumbs.has_all_thumbs(cover, art_pipeline.thumb_dir())


# ------------------------------------------------------------------------------------------------ backfill


def test_backfill_is_idempotent_and_resumable(test_db, album, tmp_path):
    alb, cover = album
    _jpeg(mediacover_service.get_artist_poster_path("art-p"))
    first = art_pipeline.backfill(test_db, delay=0)
    assert first["scanned"] >= 2 and first["generated"] == 2 and first["versioned"] == 2
    before = {p: p.stat().st_mtime_ns for p in _thumb_files(tmp_path)}
    assert len(before) == 2 * len(art_thumbs.THUMB_SIZES)

    with patch.object(art_thumbs, "_resize") as resize:
        second = art_pipeline.backfill(test_db, delay=0)
    assert resize.call_count == 0
    assert second["generated"] == 0 and second["versioned"] == 0
    assert {p: p.stat().st_mtime_ns for p in _thumb_files(tmp_path)} == before

    # Resumable: lose one derivative and one version, the next pass repairs only that.
    _thumb_files(tmp_path)[0].unlink()
    test_db.set_library_art_version("album", alb["id"], None)
    third = art_pipeline.backfill(test_db, delay=0)
    assert third["generated"] == 1 and third["versioned"] == 1
    assert len(_thumb_files(tmp_path)) == 2 * len(art_thumbs.THUMB_SIZES)


def test_backfill_prunes_thumbs_of_moved_art(test_db, album, tmp_path):
    _jpeg(mediacover_service.get_artist_poster_path("art-p"))
    art_pipeline.backfill(test_db, delay=0)
    expected_thumbs = set(_thumb_files(tmp_path))
    assert len(expected_thumbs) == 2 * len(art_thumbs.THUMB_SIZES)

    orphan = art_pipeline.thumb_dir() / ("a" * 20 + "-1-2-250.jpg")
    orphan.write_bytes(b"orphan-bytes")
    old = time.time() - 8 * 24 * 3600
    os.utime(orphan, (old, old))

    stats = art_pipeline.backfill(test_db, delay=0)
    assert stats["pruned"] == 1
    assert stats["pruned_bytes"] == len(b"orphan-bytes")
    assert not orphan.exists()
    assert set(_thumb_files(tmp_path)) == expected_thumbs


def test_backfill_keeps_current_thumbs_even_if_old(test_db, album, tmp_path):
    art_pipeline.backfill(test_db, delay=0)
    thumbs = _thumb_files(tmp_path)
    assert thumbs
    old = time.time() - 30 * 24 * 3600
    for thumb in thumbs:
        os.utime(thumb, (old, old))

    stats = art_pipeline.backfill(test_db, delay=0)
    assert stats["pruned"] == 0
    assert _thumb_files(tmp_path) == thumbs


def test_interrupted_backfill_does_not_prune(test_db, album, tmp_path):
    orphan = art_pipeline.thumb_dir() / ("b" * 20 + "-1-2-250.jpg")
    orphan.parent.mkdir(parents=True, exist_ok=True)
    orphan.write_bytes(b"orphan-bytes")
    old = time.time() - 8 * 24 * 3600
    os.utime(orphan, (old, old))

    art_pipeline.backfill(test_db, delay=0, should_stop=lambda: True)
    assert orphan.exists()


def test_backfill_prune_disabled(test_db, album, tmp_path):
    orphan = art_pipeline.thumb_dir() / ("c" * 20 + "-1-2-250.jpg")
    orphan.parent.mkdir(parents=True, exist_ok=True)
    orphan.write_bytes(b"orphan-bytes")
    old = time.time() - 8 * 24 * 3600
    os.utime(orphan, (old, old))

    stats = art_pipeline.backfill(test_db, delay=0, prune_orphans=False)
    assert stats["pruned"] == 0
    assert orphan.exists()


def test_backfill_stops_when_asked(test_db, album):
    assert art_pipeline.backfill(test_db, delay=0, should_stop=lambda: True)["scanned"] == 0


def test_backfill_reports_generate_time(test_db, album):
    stats = art_pipeline.backfill(test_db, delay=0)
    assert stats["generated"] >= 1
    assert stats["generate_ms"] >= 0

    fake_stats = {
        "scanned": 5,
        "generated": 2,
        "versioned": 1,
        "pruned": 0,
        "pruned_bytes": 0,
        "generate_ms": 500,
    }
    with patch.object(art_pipeline, "backfill", return_value=fake_stats):
        art_pipeline.run_backfill_task(test_db, "manual")
    rows = test_db.list_task_runs("art_thumbnail_backfill", "2000-01-01T00:00:00")
    assert rows and "250 ms per generated item" in rows[0]["message"]


def test_count_library_art_rows(test_db, album):
    assert test_db.count_library_art_rows("artist") >= 1
    assert test_db.count_library_art_rows("album") >= 1


def test_backfill_reports_progress_on_handle(test_db, album):
    from trackseerr import task_manager

    _jpeg(mediacover_service.get_artist_poster_path("art-p"))
    handle = task_manager.RunHandle()
    art_pipeline.backfill(test_db, delay=0, handle=handle)
    expected_total = test_db.count_library_art_rows("artist") + test_db.count_library_art_rows("album")
    assert handle.progress_total == expected_total
    assert handle.progress_current == expected_total
    assert handle.stage == "Removing unused thumbnails"


def test_backfill_progress_visible_in_tasks_api_while_running(test_db):
    from trackseerr import task_manager
    from trackseerr.api.routes.system.tasks import _task_progress

    def fake_backfill(db, should_stop=None, handle=None, on_progress=None, paused=None):
        assert handle is not None
        handle.set_progress(3, 10)
        progress = _task_progress("art_thumbnail_backfill", True)
        assert progress is not None
        assert progress.current == 3
        assert progress.total == 10
        return {"scanned": 3, "generated": 0, "versioned": 0}

    with patch.object(art_pipeline, "backfill", side_effect=fake_backfill):
        stats = art_pipeline.run_backfill_task(test_db, "manual")
    assert stats == {"scanned": 3, "generated": 0, "versioned": 0}
    assert task_manager.manual_run_progress("art_thumbnail_backfill") is None


def test_cancel_button_stops_backfill(test_db):
    from trackseerr import task_manager

    def fake_backfill(db, should_stop=None, handle=None, on_progress=None, paused=None):
        assert should_stop is not None
        assert task_manager.request_cancel("art_thumbnail_backfill") is True
        assert should_stop() is True
        return {"scanned": 1, "generated": 0, "versioned": 0}

    with patch.object(art_pipeline, "backfill", side_effect=fake_backfill):
        stats = art_pipeline.run_backfill_task(test_db, "manual")

    assert stats is not None
    assert stats.get("interrupted") == 1
    runs = test_db.list_task_runs("art_thumbnail_backfill", "", limit=1)
    assert runs and runs[0]["status"] == "cancelled"


def test_cancelled_startup_backfill_keeps_marker_unset(test_db):
    test_db.set_kv(art_pipeline.BACKFILL_MARKER_KEY, "")
    with patch.object(
        art_pipeline,
        "run_backfill_task",
        return_value={"scanned": 1, "generated": 0, "versioned": 0, "interrupted": 1},
    ):
        thread = art_pipeline.start_startup_backfill(test_db)
        assert thread is not None
        thread.join(5)
    assert art_pipeline.backfill_needed(test_db) is True


def test_uncancelled_startup_backfill_sets_marker(test_db):
    test_db.set_kv(art_pipeline.BACKFILL_MARKER_KEY, "")
    with patch.object(
        art_pipeline,
        "run_backfill_task",
        return_value={"scanned": 1, "generated": 0, "versioned": 0},
    ):
        thread = art_pipeline.start_startup_backfill(test_db)
        assert thread is not None
        thread.join(5)
    assert art_pipeline.backfill_needed(test_db) is False


def test_backfill_on_progress_called(test_db, album):
    _jpeg(mediacover_service.get_artist_poster_path("art-p"))
    calls: list[tuple[dict[str, int], int, str]] = []

    def on_progress(s, total, stage):
        calls.append((dict(s), total, stage))

    stats = art_pipeline.backfill(test_db, delay=0, on_progress=on_progress)
    stages = [c[2] for c in calls]
    assert "Artists" in stages
    assert "Albums" in stages
    assert calls[-1][0] == stats


def test_backfill_task_is_registered_and_dispatchable(app_and_client, test_db, test_config, seeded_users):
    _, client = app_and_client
    h = _auth_headers(seeded_users["admin"], test_db, test_config)
    tasks = client.get("/api/system/tasks", headers=h).json()
    assert "art_thumbnail_backfill" in {t["id"] for t in tasks}
    with patch.object(art_pipeline, "backfill", return_value={"scanned": 0, "generated": 0, "versioned": 0}) as bf:
        r = client.post("/api/system/tasks/art_thumbnail_backfill/run", headers=h)
        assert r.status_code == 200
        import time

        for _ in range(100):
            if bf.called:
                break
            time.sleep(0.02)
    assert bf.called


# ------------------------------------------------------------------------------------------------ pre-cache


def test_precache_downloads_artist_image_and_every_album_cover(test_db, tmp_path):
    test_db.upsert_library_artist({"id": "pa", "name": "P", "image_url": "https://img.example/a.jpg"})
    for i in range(3):
        test_db.upsert_library_album(
            {
                "id": f"pb{i}",
                "artist_id": "pa",
                "title": f"T{i}",
                "monitored": 1,
                "cover_url": f"https://img.example/{i}.jpg",
            }
        )
    test_db.upsert_library_album(
        {"id": "local", "artist_id": "pa", "title": "L", "monitored": 1, "cover_url": "/api/library/albums/local/cover"}
    )
    seen: list[str] = []

    def fake_cache(self, target, url, *a, **kw):
        seen.append(url)
        _jpeg(target)
        return True

    with patch("trackseerr.mediacover.MediaCoverService.cache_image", fake_cache):
        fut = art_pipeline.schedule_precache(test_db, "pa", delay=0)
        assert fut is not None and fut.result(timeout=10) == 4
    ours = [u for u in seen if u.startswith("https://img.example/")]  # assert only on this test's own downloads
    assert sorted(ours) == sorted(
        ["https://img.example/a.jpg", *(f"https://img.example/{i}.jpg" for i in range(3))]
    )
    assert test_db.get_library_artist("pa")["art_version"]
    assert all(test_db.get_library_album(f"pb{i}")["art_version"] for i in range(3))
    assert art_thumbs.wait_idle(5) and len(_thumb_files(tmp_path)) == 4 * len(art_thumbs.THUMB_SIZES)


def test_precache_only_owned_or_monitored_albums(test_db):
    test_db.upsert_library_artist({"id": "pa-scope", "name": "Scoped", "image_url": "https://img.example/artist.jpg"})
    test_db.upsert_library_album(
        {
            "id": "alb-mon",
            "artist_id": "pa-scope",
            "title": "Monitored",
            "monitored": 1,
            "cover_url": "https://img.example/mon.jpg",
        }
    )
    test_db.upsert_library_album(
        {
            "id": "alb-owned",
            "artist_id": "pa-scope",
            "title": "Owned",
            "monitored": 0,
            "cover_url": "https://img.example/owned.jpg",
        }
    )
    test_db.upsert_library_track(
        {"id": "trk-owned", "album_id": "alb-owned", "artist_id": "pa-scope", "title": "T1"}
    )
    with test_db._lock:
        test_db.conn.execute("UPDATE library_tracks SET has_file = 1 WHERE id = 'trk-owned'")
        test_db.conn.commit()
    test_db.upsert_library_album(
        {
            "id": "alb-skip",
            "artist_id": "pa-scope",
            "title": "Unmonitored",
            "monitored": 0,
            "cover_url": "https://img.example/skip.jpg",
        }
    )

    seen: list[str] = []

    def fake_cache(target, url, *a, **kw):
        seen.append(url)
        _jpeg(target)
        return True

    with patch.object(mediacover_service, "cache_image", side_effect=fake_cache):
        fetched = art_pipeline._precache_artist(test_db, "pa-scope", delay=0)

    assert fetched == 3
    assert sorted(seen) == sorted(
        ["https://img.example/artist.jpg", "https://img.example/mon.jpg", "https://img.example/owned.jpg"]
    )


def test_backfill_job_message_reaches_queue(test_db):
    from trackseerr.job_tracker import job_tracker

    observed: list[str | None] = []

    def fake_backfill(db, should_stop=None, handle=None, on_progress=None, paused=None):
        assert on_progress is not None
        on_progress({"scanned": 4, "generated": 2, "versioned": 1}, 10, "Albums")
        observed.append(job_tracker.running_message("art_thumbnail_backfill"))
        return {"scanned": 10, "generated": 2, "versioned": 1}

    with patch.object(art_pipeline, "backfill", side_effect=fake_backfill):
        art_pipeline.run_backfill_task(test_db, "manual")

    assert observed == ["Albums: 4 of 10 checked, 2 made"]


def test_ingest_and_refresh_schedule_precache(app_and_client, test_db, test_config, seeded_users):
    app, client = app_and_client
    discovery, enricher = MagicMock(), MagicMock()  # no real Deezer / MusicBrainz in tests
    discovery.get_artist_details.return_value = None
    discovery.get_artist_albums.return_value = []
    app.dependency_overrides[get_discovery_client] = lambda: discovery
    app.dependency_overrides[get_mbid_enricher] = lambda: enricher
    h = _auth_headers(seeded_users["admin"], test_db, test_config)
    test_db.upsert_library_artist({"id": "ra", "name": "Refreshable", "foreign_artist_id": "deezer:1", "mbid": "m-1"})
    with patch.object(art_pipeline, "schedule_precache") as sched:
        client.post("/api/library/artists/ra/refresh", headers=h)
    assert sched.called and sched.call_args.args[1] == "ra"


# ------------------------------------------------------------------------------------------------ versions in payloads


def test_payloads_carry_v_and_it_changes_when_art_changes(
    app_and_client, test_db, test_config, seeded_users, album
):
    _, client = app_and_client
    h = _auth_headers(seeded_users["admin"], test_db, test_config)
    alb, cover = album
    # Unversioned until the art has been seen: the stored URL is returned untouched.
    r = client.get("/api/library/albums", headers=h).json()
    rec = next(x for x in (r if isinstance(r, list) else r["records"]) if x["id"] == alb["id"])
    assert rec["cover_url"] == "/api/library/albums/alb-p/cover"

    shutil.copy2(cover, Path(test_db.get_library_artist("art-p")["path"]) / "artist.jpg")  # same mtime+size -> same token
    _settle(test_db, "album", alb["id"])
    _settle(test_db, "artist", "art-p")
    v1 = art_thumbs.art_version(cover)
    expected = f"/api/library/albums/alb-p/cover?v={v1}"
    page = client.get("/api/library/albums", params={"page": 1}, headers=h).json()
    recs = page if isinstance(page, list) else page["records"]
    assert next(x for x in recs if x["id"] == alb["id"])["cover_url"] == expected
    assert client.get("/api/library/albums/alb-p", headers=h).json()["cover_url"] == expected
    detail = client.get("/api/library/artists/art-p", headers=h).json()
    assert detail["albums"][0]["cover_url"] == expected
    assert detail["image_url"] == f"/api/library/artists/art-p/image?v={v1}"
    artists = client.get("/api/library/artists", headers=h).json()
    arecs = artists if isinstance(artists, list) else artists["records"]
    assert next(x for x in arecs if x["id"] == "art-p")["image_url"].endswith(f"?v={v1}")

    _jpeg(cover, w=700, h=700, color=(10, 200, 10))  # replaced art: new size and mtime
    os.utime(cover, ns=(cover.stat().st_atime_ns, cover.stat().st_mtime_ns + 5_000_000_000))
    _settle(test_db, "album", alb["id"])
    v2 = art_thumbs.art_version(cover)
    assert v2 != v1
    assert client.get("/api/library/albums/alb-p", headers=h).json()["cover_url"].endswith(f"?v={v2}")


# ------------------------------------------------------------------------------------------------ cache headers


def test_immutable_header_only_when_v_matches_the_served_file(app_and_client, test_db, test_config, seeded_users, album):
    _, client = app_and_client
    h = _auth_headers(seeded_users["admin"], test_db, test_config)
    alb, cover = album
    url = f"/api/library/albums/{alb['id']}/cover"
    good = art_thumbs.art_version(cover)
    with_v = client.get(url, params={"size": 250, "v": good}, headers=h)
    assert with_v.status_code == 200 and with_v.headers["cache-control"] == IMMUTABLE
    assert "etag" in with_v.headers
    original = client.get(url, params={"v": good}, headers=h)
    assert original.headers["cache-control"] == IMMUTABLE
    without = client.get(url, params={"size": 250}, headers=h)
    assert without.headers["cache-control"] == REVALIDATED and "etag" in without.headers
    revalidated = client.get(url, params={"size": 250, "v": good}, headers={**h, "If-None-Match": with_v.headers["etag"]})
    assert revalidated.status_code == 304 and revalidated.headers["cache-control"] == IMMUTABLE
    junk = client.get(url, params={"size": 250, "v": "bad value;<x>"}, headers=h)
    assert junk.headers["cache-control"] == REVALIDATED  # malformed token never earns "immutable"


def test_well_formed_but_mismatching_v_never_gets_immutable(app_and_client, test_db, test_config, seeded_users, album):
    _, client = app_and_client
    h = _auth_headers(seeded_users["admin"], test_db, test_config)
    alb, cover = album
    url = f"/api/library/albums/{alb['id']}/cover"
    stale = "1-1"  # well-formed, but not the version of the file on disk
    for params in ({"size": 250, "v": stale}, {"v": stale}, {"size": 500, "v": "abc123-1f"}):
        r = client.get(url, params=params, headers=h)
        assert r.status_code == 200 and r.headers["cache-control"] == REVALIDATED and "etag" in r.headers
    r304 = client.get(url, params={"size": 250, "v": stale}, headers={**h, "If-None-Match": r.headers["etag"]})
    assert r304.headers["cache-control"] == REVALIDATED
    # The file is replaced: the old token stops being immutable, the new one starts.
    old = art_thumbs.art_version(cover)
    _jpeg(cover, w=700, h=700, color=(10, 200, 10))
    os.utime(cover, ns=(cover.stat().st_atime_ns, cover.stat().st_mtime_ns + 5_000_000_000))
    assert client.get(url, params={"v": old}, headers=h).headers["cache-control"] == REVALIDATED
    assert client.get(url, params={"v": art_thumbs.art_version(cover)}, headers=h).headers["cache-control"] == IMMUTABLE


def test_artist_image_immutable_only_with_matching_v(app_and_client, test_db, test_config, seeded_users, album):
    _, client = app_and_client
    h = _auth_headers(seeded_users["admin"], test_db, test_config)
    img = Path(test_db.get_library_artist("art-p")["path"]) / "artist.jpg"
    _jpeg(img)
    v = art_thumbs.art_version(img)
    r = client.get("/api/library/artists/art-p/image", params={"size": 250, "v": v}, headers=h)
    assert r.status_code == 200 and r.headers["cache-control"] == IMMUTABLE
    r = client.get("/api/library/artists/art-p/image", params={"size": 250, "v": "x1"}, headers=h)
    assert r.headers["cache-control"] == REVALIDATED
    r = client.get("/api/library/artists/art-p/image", params={"size": 250}, headers=h)
    assert r.headers["cache-control"] == REVALIDATED


# ------------------------------------------------------------------------------------------------ lidarr tokens


def _lidarr_album(last_write: str, info_sync: str = "2024-01-01T00:00:00Z") -> dict:
    return {
        "id": 7, "title": "A", "artistId": 3, "lastInfoSync": info_sync, "monitored": True,
        "images": [{"coverType": "cover", "url": f"/MediaCover/Albums/7/cover.jpg?lastWrite={last_write}"}],
    }


def test_lidarr_records_carry_a_version_that_changes_with_the_cover():
    a = lidarr_library.album_row(_lidarr_album("638000000000000000")).record["cover_url"]
    b = lidarr_library.album_row(_lidarr_album("638000000000000001")).record["cover_url"]
    c = lidarr_library.album_row(_lidarr_album("638000000000000000", "2025-02-02T00:00:00Z")).record["cover_url"]
    again = lidarr_library.album_row(_lidarr_album("638000000000000000")).record["cover_url"]
    assert a.startswith("/api/library/albums/7/cover?v=") and a == again
    assert len({a, b, c}) == 3
    artist = lidarr_library.artist_row(
        {"id": 3, "artistName": "X", "images": [{"coverType": "poster", "url": "/MediaCover/3/poster.jpg?lastWrite=5"}]}
    ).record
    assert artist["image_url"].startswith("/api/library/artists/3/image?v=")
    bare = lidarr_library.album_row({"id": 8, "title": "N", "images": []}).record
    assert bare["cover_url"] is None


def test_frontend_contract_size_is_appended_with_ampersand():
    # artSrc.ts: base.includes('?') ? '&' : '?' -- guard the exact rule so a versioned URL keeps its token.
    src = (Path(__file__).resolve().parents[1] / "frontend/src/components/library/artSrc.ts").read_text()
    assert "base.includes('?') ? '&' : '?'" in src


# ------------------------------------------------------------------------------------------------ served-file resolver


def _settings(db: Database, prefer_local: bool) -> dict:
    db.update_media_management_settings({"prefer_local_artwork": prefer_local})
    return db.get_media_management_settings()


def test_resolver_follows_prefer_local_artwork_and_version_follows_the_served_file(
    app_and_client, test_db, test_config, seeded_users, album
):
    _, client = app_and_client
    h = _auth_headers(seeded_users["admin"], test_db, test_config)
    alb, local = album
    _jpeg(mediacover_service.get_album_cover_path(alb["id"]), w=300, h=300, color=(1, 2, 3))
    cached = mediacover_service.get_album_cover_path(alb["id"])
    assert art_thumbs.art_version(local) != art_thumbs.art_version(cached)

    _settings(test_db, True)
    assert art_pipeline.resolve_served_art("album", alb, test_db.get_media_management_settings(), test_db) == local
    assert client.get(f"/api/library/albums/{alb['id']}/cover", headers=h).status_code == 200
    assert art_thumbs.wait_idle(5)
    assert test_db.get_library_album(alb["id"])["art_version"] == art_thumbs.art_version(local)

    _settings(test_db, False)
    assert art_pipeline.resolve_served_art("album", alb, test_db.get_media_management_settings(), test_db) == cached
    assert client.get(f"/api/library/albums/{alb['id']}/cover", headers=h).status_code == 200
    assert art_thumbs.wait_idle(5)
    assert test_db.get_library_album(alb["id"])["art_version"] == art_thumbs.art_version(cached)

    _settings(test_db, True)  # and back
    client.get(f"/api/library/albums/{alb['id']}/cover", headers=h)
    assert art_thumbs.wait_idle(5)
    assert test_db.get_library_album(alb["id"])["art_version"] == art_thumbs.art_version(local)


def test_resolver_rejects_unapproved_paths(test_db, album):
    alb, _ = album
    with patch(
        "trackseerr.api.routes.library._shared.validate_media_path",
        side_effect=__import__("fastapi").HTTPException(status_code=403, detail="no"),
    ):
        assert art_pipeline.resolve_served_art("album", alb, {"prefer_local_artwork": True}, test_db) is None


@pytest.mark.parametrize("prefer_local", [True, False])
def test_scan_then_image_request_leaves_art_version_stable(
    app_and_client, test_db, test_config, seeded_users, album, prefer_local
):
    _, client = app_and_client
    h = _auth_headers(seeded_users["admin"], test_db, test_config)
    alb, _local = album
    _jpeg(mediacover_service.get_album_cover_path(alb["id"]), w=300, h=300, color=(1, 2, 3))
    settings = _settings(test_db, prefer_local)

    library_scanner._register_art(test_db, "album", test_db.get_library_album(alb["id"]), settings)
    assert art_thumbs.wait_idle(5)
    after_scan = test_db.get_library_album(alb["id"])["art_version"]
    assert after_scan
    with patch.object(test_db, "set_library_art_version", wraps=test_db.set_library_art_version) as setter:
        assert client.get(f"/api/library/albums/{alb['id']}/cover?size=250", headers=h).status_code == 200
        assert art_thumbs.wait_idle(5)
        library_scanner._register_art(test_db, "album", test_db.get_library_album(alb["id"]), settings)
        assert art_thumbs.wait_idle(5)
    assert test_db.get_library_album(alb["id"])["art_version"] == after_scan
    assert setter.call_count == 0  # neither side rewrote the stored token


def test_register_publishes_version_only_after_thumbnails_exist(test_db, album):
    alb, cover = album
    gate = threading.Event()
    real = art_thumbs.pregenerate

    def slow(src, cache_dir, stop=None):
        gate.wait(5)
        return real(src, cache_dir, stop)

    with patch.object(art_thumbs, "pregenerate", slow):
        art_pipeline.register_served_art(test_db, "album", alb, test_db.get_media_management_settings())
        assert test_db.get_library_album(alb["id"])["art_version"] is None  # queued, nothing published yet
        gate.set()
        assert art_thumbs.wait_idle(5)
    assert test_db.get_library_album(alb["id"])["art_version"] == art_thumbs.art_version(cover)


def test_pregen_backlog_drop_is_logged_and_leaves_version_unpublished(test_db, album, caplog):
    alb, _ = album
    with patch.object(art_thumbs, "_PREGEN_MAX_PENDING", 0), caplog.at_level("INFO", logger=art_thumbs.logger.name):
        art_pipeline.register_served_art(test_db, "album", alb, test_db.get_media_management_settings())
    assert any("backlog full" in r.getMessage() and r.levelname == "INFO" for r in caplog.records)
    assert test_db.get_library_album(alb["id"])["art_version"] is None
    row = _settle(test_db, "album", alb["id"])  # the next request heals it
    assert row["art_version"]


# ------------------------------------------------------------------------------------------------ request-time guard


def test_cached_art_requests_schedule_no_jobs(test_db, album):
    alb, _ = album
    _settle(test_db, "album", alb["id"])
    _jpeg(mediacover_service.get_album_cover_path(alb["id"]))
    settings = _settings(test_db, False)  # the cache file is the served one
    row = _settle(test_db, "album", alb["id"])
    with patch.object(art_thumbs, "schedule_pregenerate") as sched, patch.object(
        test_db, "set_library_art_version"
    ) as setter:
        for _ in range(100):
            assert art_pipeline.cache_remote_art(test_db, "album", row, settings) is not None
            assert art_pipeline.serve_art(test_db, "album", row, settings) is not None
    assert sched.call_count == 0 and setter.call_count == 0


# ------------------------------------------------------------------------------------------------ shutdown


def test_shutdown_returns_promptly_with_a_long_queue(test_db):
    for i in range(300):
        test_db.upsert_library_artist({"id": f"q{i}", "name": f"Q{i}"})
    release = threading.Event()

    def slow_cache(self, target, url, *a, **kw):
        release.wait(5)
        return False

    test_db.upsert_library_album({"id": "qa", "artist_id": "q0", "title": "T", "cover_url": "https://img.example/x.jpg"})
    with patch("trackseerr.mediacover.MediaCoverService.cache_image", slow_cache):
        for i in range(300):
            art_pipeline.schedule_precache(test_db, f"q{i}", delay=0.5)
        assert len(art_pipeline._precache_pending) <= art_pipeline._PRECACHE_MAX_PENDING
        for i in range(2000):
            art_thumbs.schedule_pregenerate(Path(f"/nonexistent/{i}.jpg"), Path("/nonexistent"))
        started = time.monotonic()
        art_pipeline.shutdown()
        elapsed = time.monotonic() - started
        release.set()
    assert elapsed < 1.0
    assert art_pipeline._precache_executor is None and art_thumbs._pregen_executor is None
    assert not art_pipeline._precache_pending and not art_thumbs._pregen_pending


def test_precache_dedupes_per_artist_and_caps_pending_with_a_log(test_db, caplog):
    release = threading.Event()
    with patch.object(art_pipeline, "_precache_artist", lambda *a, **kw: release.wait(5) or 0), patch.object(
        art_pipeline, "_PRECACHE_MAX_PENDING", 3
    ), caplog.at_level("INFO", logger=art_pipeline.logger.name):
        futs = [art_pipeline.schedule_precache(test_db, f"a{i}") for i in range(3)]
        assert all(f is not None for f in futs)
        assert art_pipeline.schedule_precache(test_db, "a0") is None  # deduped
        assert art_pipeline.schedule_precache(test_db, "overflow") is None  # capped
        assert any("backlog full" in r.getMessage() for r in caplog.records)
        release.set()
        for f in futs:
            f.result(timeout=5)
    assert not art_pipeline._precache_pending
    art_pipeline.shutdown()


def test_stop_event_ends_a_running_precache_between_items(test_db):
    test_db.upsert_library_artist({"id": "sa", "name": "S", "image_url": "https://img.example/a.jpg"})
    for i in range(5):
        test_db.upsert_library_album({"id": f"sb{i}", "artist_id": "sa", "title": f"T{i}", "cover_url": f"https://img.example/{i}.jpg"})
    stop = threading.Event()
    calls: list[str] = []

    def fake_cache(self, target, url, *a, **kw):
        calls.append(url)
        stop.set()
        _jpeg(target)
        return True

    with patch("trackseerr.mediacover.MediaCoverService.cache_image", fake_cache):
        assert art_pipeline._precache_artist(test_db, "sa", 0, stop) == 1
    assert len(calls) == 1


# ------------------------------------------------------------------------------------------------ mediacover callbacks


def test_second_schedule_with_callback_fires_while_first_is_queued(tmp_path):
    from trackseerr.mediacover import MediaCoverService

    svc = MediaCoverService(base_dir=tmp_path / "mc")
    gate = threading.Event()
    fired: list[str] = []

    def fake_cache(target, url, *a, **kw):
        gate.wait(5)
        _jpeg(Path(target))
        return True

    target = svc.get_album_cover_path("dup")
    with patch.object(svc, "cache_image", fake_cache), patch.object(svc, "_should_skip", return_value=False):
        assert svc.schedule_cache(target, "https://img.example/1.jpg") is True  # no callback
        assert svc.schedule_cache(target, "https://img.example/1.jpg", lambda p: fired.append("b")) is False
        assert svc.schedule_cache(target, "https://img.example/1.jpg", lambda p: fired.append("c")) is False
        gate.set()
        assert svc.wait_idle(5)
    assert fired == ["b", "c"]


# ------------------------------------------------------------------------------------------------ deezer album cover fallback


def test_album_cover_fallback_uses_deezer_on_exact_match(test_db):
    from concurrent.futures import ThreadPoolExecutor
    from trackseerr import art_fallback

    test_db.upsert_library_artist({"id": "art-fb1", "name": "The Beatles"})
    alb = test_db.upsert_library_album(
        {"id": "alb-fb1", "artist_id": "art-fb1", "title": "Abbey Road", "cover_url": "https://coverartarchive.org/release-group/rg1/front-500"}
    )
    mock_client = MagicMock()
    mock_client.search.return_value = [
        {
            "item_type": "album",
            "title": "Abbey Road (Remastered)",
            "artist": "Beatles, The",
            "cover_url": "https://e-cdns-images.dzcdn.net/images/cover/abc/500x500.jpg",
        }
    ]

    with (
        patch("trackseerr.art_fallback.get_shared_discovery_client", return_value=mock_client),
        patch("trackseerr.art_pipeline.cache_remote_art") as mock_cache,
        patch.object(ThreadPoolExecutor, "submit", lambda _self, fn, *a, **kw: fn(*a, **kw)),
    ):
        assert art_fallback.request_album_cover_fallback(test_db, alb) is True

    updated = test_db.get_library_album("alb-fb1")
    assert updated["cover_url"] == "https://e-cdns-images.dzcdn.net/images/cover/abc/500x500.jpg"
    mock_cache.assert_called_once()
    assert mock_cache.call_args[0][1] == "album"
    assert mock_cache.call_args[0][2]["cover_url"] == "https://e-cdns-images.dzcdn.net/images/cover/abc/500x500.jpg"
    assert test_db.get_kv("art_fallback:album:alb-fb1") is not None
    art_fallback.shutdown()


def test_album_cover_fallback_rejects_other_artist(test_db):
    from concurrent.futures import ThreadPoolExecutor
    from trackseerr import art_fallback

    test_db.upsert_library_artist({"id": "art-fb2", "name": "Miles Davis"})
    orig_url = "https://coverartarchive.org/release-group/rg2/front-500"
    alb = test_db.upsert_library_album(
        {"id": "alb-fb2", "artist_id": "art-fb2", "title": "Kind of Blue", "cover_url": orig_url}
    )
    mock_client = MagicMock()
    mock_client.search.return_value = [
        {
            "item_type": "album",
            "title": "Kind of Blue",
            "artist": "Another Artist",
            "cover_url": "https://e-cdns-images.dzcdn.net/images/cover/wrong/500x500.jpg",
        }
    ]

    with (
        patch("trackseerr.art_fallback.get_shared_discovery_client", return_value=mock_client),
        patch("trackseerr.art_pipeline.cache_remote_art") as mock_cache,
        patch.object(ThreadPoolExecutor, "submit", lambda _self, fn, *a, **kw: fn(*a, **kw)),
    ):
        assert art_fallback.request_album_cover_fallback(test_db, alb) is True

    assert test_db.get_library_album("alb-fb2")["cover_url"] == orig_url
    mock_cache.assert_not_called()
    assert test_db.get_kv("art_fallback:album:alb-fb2") is not None
    art_fallback.shutdown()


def test_album_cover_fallback_rate_limited(test_db):
    from datetime import datetime, timezone
    from trackseerr import art_fallback

    test_db.upsert_library_artist({"id": "art-fb3", "name": "Artist Three"})
    alb = test_db.upsert_library_album({"id": "alb-fb3", "artist_id": "art-fb3", "title": "Album Three"})
    test_db.set_kv("art_fallback:album:alb-fb3", datetime.now(timezone.utc).isoformat())

    mock_client = MagicMock()
    with patch("trackseerr.art_fallback.get_shared_discovery_client", return_value=mock_client):
        assert art_fallback.request_album_cover_fallback(test_db, alb) is False
    mock_client.search.assert_not_called()


def test_serve_art_requests_fallback_when_cover_known_bad(test_db):
    test_db.upsert_library_artist({"id": "art-fb4", "name": "Artist Four"})
    alb = test_db.upsert_library_album(
        {
            "id": "alb-fb4",
            "artist_id": "art-fb4",
            "title": "Missing Cover",
            "cover_url": "https://coverartarchive.org/release-group/rg4/front-500",
        }
    )

    with (
        patch.object(mediacover_service, "ensure_artwork", return_value=None),
        patch.object(mediacover_service, "is_known_bad", return_value=True),
        patch("trackseerr.art_fallback.request_album_cover_fallback", return_value=True) as mock_fb,
    ):
        served = art_pipeline.serve_art(test_db, "album", alb, test_db.get_media_management_settings())

    assert served is None
    mock_fb.assert_called_once_with(test_db, alb)


# ------------------------------------------------------------------------------------------------ deezer artist image fallback


@pytest.mark.real_art_pipeline
def test_artist_image_fallback_exact_name_match(test_db):
    from concurrent.futures import ThreadPoolExecutor
    from trackseerr import art_fallback

    art = test_db.upsert_library_artist({"id": "art-afb1", "name": "Al Green"})
    mock_client = MagicMock()
    mock_client.search_artist.return_value = {
        "id": "deezer:artist:1234",
        "name": "Al Green",
        "image_url": "https://e-cdns-images.dzcdn.net/images/artist/algreen/500x500.jpg",
        "banner_url": "https://e-cdns-images.dzcdn.net/images/artist/algreen/1000x1000.jpg",
    }

    with (
        patch("trackseerr.art_fallback.get_shared_discovery_client", return_value=mock_client),
        patch("trackseerr.art_pipeline.cache_remote_art") as mock_cache,
        patch.object(ThreadPoolExecutor, "submit", lambda _self, fn, *a, **kw: fn(*a, **kw)),
    ):
        assert art_fallback.request_artist_image_fallback(test_db, art) is True

    updated = test_db.get_library_artist("art-afb1")
    assert updated["image_url"] == "https://e-cdns-images.dzcdn.net/images/artist/algreen/500x500.jpg"
    assert updated["banner_url"] == "https://e-cdns-images.dzcdn.net/images/artist/algreen/1000x1000.jpg"
    mock_cache.assert_called_once()
    assert mock_cache.call_args[0][1] == "artist"
    assert mock_cache.call_args[0][2]["image_url"] == "https://e-cdns-images.dzcdn.net/images/artist/algreen/500x500.jpg"
    assert test_db.get_kv("art_fallback:artist:art-afb1") is not None
    art_fallback.shutdown()


@pytest.mark.real_art_pipeline
def test_artist_image_fallback_rejects_other_name(test_db):
    from concurrent.futures import ThreadPoolExecutor
    from trackseerr import art_fallback

    art = test_db.upsert_library_artist({"id": "art-afb2", "name": "Al Green"})
    mock_client = MagicMock()
    mock_client.search_artist.return_value = {
        "id": "deezer:artist:9999",
        "name": "Someone Else",
        "image_url": "https://e-cdns-images.dzcdn.net/images/artist/wrong/500x500.jpg",
        "banner_url": "https://e-cdns-images.dzcdn.net/images/artist/wrong/1000x1000.jpg",
    }

    with (
        patch("trackseerr.art_fallback.get_shared_discovery_client", return_value=mock_client),
        patch("trackseerr.art_pipeline.cache_remote_art") as mock_cache,
        patch.object(ThreadPoolExecutor, "submit", lambda _self, fn, *a, **kw: fn(*a, **kw)),
    ):
        assert art_fallback.request_artist_image_fallback(test_db, art) is True

    updated = test_db.get_library_artist("art-afb2")
    assert not updated.get("image_url")
    mock_cache.assert_not_called()
    assert test_db.get_kv("art_fallback:artist:art-afb2") is not None
    art_fallback.shutdown()


@pytest.mark.real_art_pipeline
def test_artist_image_fallback_rate_limited(test_db):
    from datetime import datetime, timezone
    from trackseerr import art_fallback

    art = test_db.upsert_library_artist({"id": "art-afb3", "name": "Artist Three"})
    test_db.set_kv("art_fallback:artist:art-afb3", datetime.now(timezone.utc).isoformat())

    mock_client = MagicMock()
    with patch("trackseerr.art_fallback.get_shared_discovery_client", return_value=mock_client):
        assert art_fallback.request_artist_image_fallback(test_db, art) is False
    mock_client.search_artist.assert_not_called()


def test_serve_art_requests_artist_fallback_when_nothing_served(test_db):
    art = test_db.upsert_library_artist({"id": "art-afb4", "name": "Artist Four"})

    with (
        patch.object(mediacover_service, "ensure_artwork", return_value=None),
        patch("trackseerr.art_fallback.request_artist_image_fallback", return_value=True) as mock_fb,
    ):
        served = art_pipeline.serve_art(test_db, "artist", art, test_db.get_media_management_settings())

    assert served is None
    mock_fb.assert_called_once_with(test_db, art)


def test_serve_art_records_last_served(test_db, album):
    alb, _ = album
    assert test_db.get_library_album(alb["id"])["art_last_served_at"] is None
    served = art_pipeline.serve_art(
        test_db, "album", test_db.get_library_album(alb["id"]), test_db.get_media_management_settings()
    )
    assert served is not None
    assert test_db.get_library_album(alb["id"])["art_last_served_at"] is not None


def test_serve_art_writes_at_most_daily(test_db, album):
    from datetime import datetime, timedelta, timezone

    alb, _ = album
    now = datetime.now(timezone.utc)
    assert test_db.mark_library_art_served("album", alb["id"], now.isoformat()) is True
    settings = test_db.get_media_management_settings()

    with patch.object(test_db, "mark_library_art_served", wraps=test_db.mark_library_art_served) as spy:
        art_pipeline.serve_art(test_db, "album", test_db.get_library_album(alb["id"]), settings)
    assert spy.call_count == 0

    two_days_ago = (now - timedelta(days=2)).isoformat()
    test_db.conn.execute("UPDATE library_albums SET art_last_served_at = ? WHERE id = ?", (two_days_ago, alb["id"]))
    test_db.conn.commit()

    with patch.object(test_db, "mark_library_art_served", wraps=test_db.mark_library_art_served) as spy:
        art_pipeline.serve_art(test_db, "album", test_db.get_library_album(alb["id"]), settings)
    assert spy.call_count == 1
    assert test_db.get_library_album(alb["id"])["art_last_served_at"] > two_days_ago


def test_mark_library_art_served_skips_recent(test_db, album):
    from datetime import datetime, timedelta, timezone

    alb, _ = album
    t0 = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    assert test_db.mark_library_art_served("album", alb["id"], t0.isoformat()) is True
    assert test_db.mark_library_art_served("album", alb["id"], (t0 + timedelta(hours=1)).isoformat()) is False
    assert test_db.mark_library_art_served("album", alb["id"], (t0 + timedelta(days=2)).isoformat()) is True


def test_serve_art_survives_db_error(test_db, album):
    alb, cover = album
    settings = test_db.get_media_management_settings()
    with patch.object(test_db, "mark_library_art_served", side_effect=sqlite3.OperationalError("locked")):
        served = art_pipeline.serve_art(test_db, "album", test_db.get_library_album(alb["id"]), settings)
    assert served == cover


def test_cache_miss_view_stamps_served(test_db):
    test_db.upsert_library_artist({"id": "art-miss", "name": "Miss Artist"})
    alb = test_db.upsert_library_album(
        {
            "id": "alb-miss",
            "artist_id": "art-miss",
            "title": "Miss Album",
            "cover_url": "https://img.example/miss.jpg",
        }
    )
    assert test_db.get_library_album("alb-miss")["art_last_served_at"] is None

    with patch.object(mediacover_service, "ensure_artwork", return_value=None):
        served = art_pipeline.serve_art(test_db, "album", alb, test_db.get_media_management_settings())

    assert served is None
    assert test_db.get_library_album("alb-miss")["art_last_served_at"] is not None


def test_note_served_skipped_read_only(test_db, album):
    from trackseerr import read_only

    alb, cover = album
    settings = test_db.get_media_management_settings()
    with (
        patch.object(read_only, "is_read_only", return_value=True),
        patch.object(test_db, "mark_library_art_served", wraps=test_db.mark_library_art_served) as spy,
    ):
        served = art_pipeline.serve_art(test_db, "album", test_db.get_library_album(alb["id"]), settings)

    assert served == cover
    assert spy.call_count == 0
    assert test_db.get_library_album(alb["id"])["art_last_served_at"] is None


def test_backfill_shutdown_records_interrupted_message(test_db):
    from trackseerr import settings_store

    stats = art_pipeline.run_backfill_task(test_db, "scheduled", should_stop=lambda: True)
    assert stats is not None
    assert stats.get("interrupted") == 1
    runs = test_db.list_task_runs("art_thumbnail_backfill", "", limit=1)
    assert runs and runs[0]["status"] == "cancelled"
    assert runs[0]["message"] == settings_store.INTERRUPTED_RUN_MESSAGE == "interrupted by restart"


def test_backfill_noop_in_read_only(test_db, album):
    from trackseerr import read_only

    with patch.object(read_only, "is_read_only", return_value=True):
        result = art_pipeline.run_backfill_task(test_db, "manual")

    assert result is None
    assert test_db.list_task_runs("art_thumbnail_backfill", "") == []


def test_stop_startup_backfill_joins_thread(test_db):
    started = threading.Event()
    finished = threading.Event()

    def slow_run(_db, _trigger, should_stop=None):
        started.set()
        while should_stop is None or not should_stop():
            time.sleep(0.01)
        time.sleep(0.05)
        finished.set()
        return {"scanned": 0, "generated": 0, "versioned": 0, "interrupted": 1}

    test_db.set_kv(art_pipeline.BACKFILL_MARKER_KEY, "")
    with patch.object(art_pipeline, "run_backfill_task", side_effect=slow_run):
        thread = art_pipeline.start_startup_backfill(test_db)
        assert thread is not None
        assert started.wait(5)
        art_pipeline.stop_startup_backfill()
        assert not thread.is_alive()
        assert finished.is_set()


def test_shutdown_cancel_records_interrupted_by_restart(test_db):
    from trackseerr import settings_store, task_manager

    def fake_backfill(db, should_stop=None, handle=None, on_progress=None, paused=None):
        assert should_stop is not None
        task_manager.begin_shutdown()
        task_manager.cancel_all_manual_runs()
        assert should_stop() is True
        return {"scanned": 1, "generated": 0, "versioned": 0}

    with patch.object(art_pipeline, "backfill", side_effect=fake_backfill):
        stats = art_pipeline.run_backfill_task(test_db, "scheduled")

    assert stats is not None
    assert stats.get("interrupted") == 1
    runs = test_db.list_task_runs("art_thumbnail_backfill", "", limit=1)
    assert runs and runs[0]["status"] == "cancelled"
    assert runs[0]["message"] == settings_store.INTERRUPTED_RUN_MESSAGE == "interrupted by restart"


def test_event_during_cleanup_is_drained(test_db, monkeypatch):
    monkeypatch.setattr(art_pipeline, "_event_rerun", False)
    monkeypatch.setattr(art_pipeline, "_event_last_started", time.monotonic())
    monkeypatch.setattr(art_pipeline, "_backfill_running", False)

    ran = threading.Event()
    calls: list[str] = []

    def fake_run(db, trigger, should_stop=None):
        calls.append(trigger)
        ran.set()
        return {"scanned": 0, "generated": 0, "versioned": 0}

    with patch.object(art_pipeline, "run_backfill_task", side_effect=fake_run):
        with art_pipeline.ART_MAINTENANCE_LOCK:
            assert art_pipeline.request_backfill_after_event(test_db, "scan") is None
            assert art_pipeline._event_rerun is True
            assert art_pipeline.drain_event_rerun(test_db) is None

        thread = art_pipeline.drain_event_rerun(test_db)
        assert thread is not None
        thread.join(5)
        assert ran.is_set()
        assert calls == ["event"]
        assert art_pipeline.drain_event_rerun(test_db) is None


def test_incomplete_thumbs_not_published(test_db, album):
    alb, _cover = album
    assert test_db.get_library_album(alb["id"])["art_version"] is None

    with patch.object(art_thumbs, "pregenerate", return_value=None):
        stats = art_pipeline.backfill(test_db, delay=0)

    assert stats["generated"] == 0
    assert stats["versioned"] == 0
    assert test_db.get_library_album(alb["id"])["art_version"] is None


def test_backfill_versions_batched(test_db):
    test_db.upsert_library_artist({"id": "art-bv", "name": "Batch Artist"})
    for i in range(3):
        alb_id = f"alb-bv-{i}"
        test_db.upsert_library_album({"id": alb_id, "artist_id": "art-bv", "title": f"Album {i}"})
        _jpeg(mediacover_service.get_album_cover_path(alb_id))

    seen_batches: list[int] = []
    orig_batch = test_db.set_library_art_versions

    def spy_batch(kind: str, updates: list[tuple[str, str | None]]) -> int:
        if kind == "album":
            seen_batches.append(len(updates))
        return orig_batch(kind, updates)

    with (
        patch.object(test_db, "set_library_art_versions", side_effect=spy_batch),
        patch.object(test_db, "set_library_art_version", wraps=test_db.set_library_art_version) as single_spy,
    ):
        stats = art_pipeline.backfill(test_db, delay=0, batch=2)

    assert stats["versioned"] == 3
    assert seen_batches == [2, 1]
    assert single_spy.call_count == 0
    for i in range(3):
        assert test_db.get_library_album(f"alb-bv-{i}")["art_version"] is not None


# ------------------------------------------------------------------------------------------------ backfill scope & pause


def _seed_owned_track(db: Database, artist_id: str, album_id: str, track_id: str) -> None:
    db.upsert_library_track({"id": track_id, "album_id": album_id, "artist_id": artist_id, "title": "Owned Track"})
    with db._lock:
        db.conn.execute("UPDATE library_tracks SET has_file = 1 WHERE id = ?", (track_id,))
        db.conn.commit()


def test_list_library_art_rows_wanted_flag(test_db):
    test_db.upsert_library_artist({"id": "art-w", "name": "Unmonitored Artist", "monitored": 0})
    test_db.upsert_library_album({"id": "alb-w-mon", "artist_id": "art-w", "title": "Monitored", "monitored": 1})
    test_db.upsert_library_album({"id": "alb-w-own", "artist_id": "art-w", "title": "Owned", "monitored": 0})
    _seed_owned_track(test_db, "art-w", "alb-w-own", "trk-w-own")
    test_db.upsert_library_album({"id": "alb-w-skip", "artist_id": "art-w", "title": "Neither", "monitored": 0})

    artists = {r["id"]: r["wanted"] for r in test_db.list_library_art_rows("artist")}
    albums = {r["id"]: r["wanted"] for r in test_db.list_library_art_rows("album")}

    assert artists["art-w"] == 1
    assert albums["alb-w-mon"] == 1
    assert albums["alb-w-own"] == 1
    assert albums["alb-w-skip"] == 0


def test_backfill_skips_unowned_unmonitored_albums(test_db):
    test_db.upsert_library_artist({"id": "art-scope", "name": "Scope Artist", "monitored": 0})
    test_db.upsert_library_album({"id": "alb-mon", "artist_id": "art-scope", "title": "Monitored", "monitored": 1})
    test_db.upsert_library_album({"id": "alb-own", "artist_id": "art-scope", "title": "Owned", "monitored": 0})
    _seed_owned_track(test_db, "art-scope", "alb-own", "trk-own")
    test_db.upsert_library_album({"id": "alb-skip", "artist_id": "art-scope", "title": "Unwanted", "monitored": 0})

    mon_cover = art_pipeline.cached_art_path("album", "alb-mon")
    own_cover = art_pipeline.cached_art_path("album", "alb-own")
    skip_cover = art_pipeline.cached_art_path("album", "alb-skip")
    for path in (mon_cover, own_cover, skip_cover):
        _jpeg(path)

    resized_sources: list[Path] = []
    orig_resize = art_thumbs._resize

    def spy_resize(src: Path, *args, **kwargs):
        resized_sources.append(Path(src))
        return orig_resize(src, *args, **kwargs)

    with patch.object(art_thumbs, "_resize", side_effect=spy_resize):
        stats = art_pipeline.backfill(test_db, delay=0)

    assert stats["skipped_unwanted"] == 1
    assert stats["generated"] == 2
    assert skip_cover not in resized_sources
    assert not art_thumbs.has_all_thumbs(skip_cover, art_pipeline.thumb_dir())
    assert art_thumbs.has_all_thumbs(mon_cover, art_pipeline.thumb_dir())
    assert art_thumbs.has_all_thumbs(own_cover, art_pipeline.thumb_dir())
    assert test_db.get_library_album("alb-skip")["art_version"] is None
    assert test_db.get_library_album("alb-mon")["art_version"] is not None
    assert test_db.get_library_album("alb-own")["art_version"] is not None

    msg = art_pipeline._format_backfill_message(stats, user_cancelled=False, shutdown_stopped=False)
    assert ", skipped 1 albums you don't have" in msg


def test_unwanted_album_thumbs_kept_from_prune(test_db, tmp_path):
    test_db.upsert_library_artist({"id": "art-keep", "name": "Keep Artist", "monitored": 0})
    test_db.upsert_library_album({"id": "alb-keep", "artist_id": "art-keep", "title": "On Demand", "monitored": 0})
    cover = art_pipeline.cached_art_path("album", "alb-keep")
    _jpeg(cover)
    art_thumbs.pregenerate(cover, art_pipeline.thumb_dir())

    thumbs = _thumb_files(tmp_path)
    assert len(thumbs) == len(art_thumbs.THUMB_SIZES)
    old = time.time() - 30 * 24 * 3600
    for thumb in thumbs:
        os.utime(thumb, (old, old))

    stats = art_pipeline.backfill(test_db, delay=0)

    assert stats["pruned"] == 0
    assert stats["skipped_unwanted"] == 1
    assert _thumb_files(tmp_path) == thumbs


def test_unwanted_album_version_published_only_with_all_thumbs(test_db):
    test_db.upsert_library_artist({"id": "art-ver", "name": "Ver Artist", "monitored": 0})
    test_db.upsert_library_album({"id": "alb-no-thumbs", "artist_id": "art-ver", "title": "None", "monitored": 0})
    test_db.upsert_library_album({"id": "alb-partial", "artist_id": "art-ver", "title": "Partial", "monitored": 0})
    test_db.upsert_library_album({"id": "alb-all", "artist_id": "art-ver", "title": "All", "monitored": 0})

    no_thumbs_cover = art_pipeline.cached_art_path("album", "alb-no-thumbs")
    partial_cover = art_pipeline.cached_art_path("album", "alb-partial")
    all_cover = art_pipeline.cached_art_path("album", "alb-all")
    for path in (no_thumbs_cover, partial_cover, all_cover):
        _jpeg(path)

    # Partial: generate then delete one derivative so has_all_thumbs is False.
    art_thumbs.pregenerate(partial_cover, art_pipeline.thumb_dir())
    partial_key = art_thumbs.thumb_key(partial_cover, art_thumbs.THUMB_SIZES[0])
    assert partial_key is not None
    (art_pipeline.thumb_dir() / f"{partial_key[0]}.jpg").unlink()
    # Complete: all derivatives exist on disk.
    art_thumbs.pregenerate(all_cover, art_pipeline.thumb_dir())

    stats = art_pipeline.backfill(test_db, delay=0)

    assert stats["skipped_unwanted"] == 3
    assert stats["generated"] == 0
    assert stats["versioned"] == 1
    assert test_db.get_library_album("alb-no-thumbs")["art_version"] is None
    assert test_db.get_library_album("alb-partial")["art_version"] is None
    assert test_db.get_library_album("alb-all")["art_version"] == art_thumbs.art_version(all_cover)


def test_startup_backfill_respects_pause(test_db):
    from trackseerr import task_manager

    test_db.set_kv(art_pipeline.BACKFILL_MARKER_KEY, "")
    task_manager.set_paused(test_db, "art_thumbnail_backfill", True)

    thread = art_pipeline.start_startup_backfill(test_db)

    assert thread is None
    assert art_pipeline.backfill_needed(test_db) is True


def test_pause_mid_run_stops_between_pages(test_db):
    from trackseerr import task_manager

    test_db.set_kv(art_pipeline.BACKFILL_MARKER_KEY, "")
    task_manager.set_paused(test_db, "art_thumbnail_backfill", False)
    test_db.upsert_library_artist({"id": "art-pm", "name": "Pause Artist"})
    for i in range(4):
        alb_id = f"alb-pm-{i}"
        test_db.upsert_library_album({"id": alb_id, "artist_id": "art-pm", "title": f"Album {i}", "monitored": 1})
        _jpeg(art_pipeline.cached_art_path("album", alb_id))

    orphan = art_pipeline.thumb_dir() / ("d" * 20 + "-1-2-250.jpg")
    orphan.parent.mkdir(parents=True, exist_ok=True)
    orphan.write_bytes(b"orphan-bytes")
    old = time.time() - 8 * 24 * 3600
    os.utime(orphan, (old, old))

    orig_backfill = art_pipeline.backfill
    orig_list = test_db.list_library_art_rows
    album_pages = 0

    def spy_list(kind: str, after_id: str = "", limit: int = 200):
        nonlocal album_pages
        rows = orig_list(kind, after_id, limit)
        if kind == "album" and rows:
            album_pages += 1
            if album_pages == 1:
                task_manager.set_paused(test_db, "art_thumbnail_backfill", True)
        return rows

    with (
        patch.object(test_db, "list_library_art_rows", side_effect=spy_list),
        patch.object(art_pipeline, "backfill", lambda db, **kw: orig_backfill(db, delay=0, batch=2, **kw)),
    ):
        thread = art_pipeline.start_startup_backfill(test_db)
        assert thread is not None
        thread.join(5)

    assert album_pages == 1
    assert orphan.exists()
    assert art_pipeline.backfill_needed(test_db) is True
    assert test_db.get_library_album("alb-pm-0")["art_version"] is not None
    assert test_db.get_library_album("alb-pm-1")["art_version"] is not None
    assert test_db.get_library_album("alb-pm-2")["art_version"] is None
    assert test_db.get_library_album("alb-pm-3")["art_version"] is None

    runs = test_db.list_task_runs("art_thumbnail_backfill", "", limit=1)
    assert runs and runs[0]["status"] == "cancelled"
    assert runs[0]["message"] == "paused; will resume"


def test_manual_run_ignores_pause(test_db):
    from trackseerr import task_manager

    test_db.set_kv(art_pipeline.BACKFILL_MARKER_KEY, "")
    task_manager.set_paused(test_db, "art_thumbnail_backfill", True)
    test_db.upsert_library_artist({"id": "art-man", "name": "Manual Artist"})
    test_db.upsert_library_album({"id": "alb-man", "artist_id": "art-man", "title": "Manual Album", "monitored": 1})
    _jpeg(art_pipeline.cached_art_path("album", "alb-man"))

    stats = art_pipeline.run_backfill_task(test_db, "manual")

    assert stats is not None
    assert stats.get("paused") is None
    assert stats.get("interrupted") is None
    assert stats["generated"] == 1
    assert test_db.get_library_album("alb-man")["art_version"] is not None
    assert art_pipeline.backfill_needed(test_db) is False
    runs = test_db.list_task_runs("art_thumbnail_backfill", "", limit=1)
    assert runs and runs[0]["status"] == "success"


def test_event_backfill_skipped_while_paused(test_db):
    from trackseerr import task_manager

    task_manager.set_paused(test_db, "art_thumbnail_backfill", True)
    orig_last = art_pipeline._event_last_started
    orig_rerun = art_pipeline._event_rerun
    try:
        art_pipeline._event_last_started = None
        art_pipeline._event_rerun = False
        assert art_pipeline.request_backfill_after_event(test_db, "scan") is None
        art_pipeline._event_rerun = True
        assert art_pipeline.drain_event_rerun(test_db) is None
        assert art_pipeline._event_rerun is False
        assert test_db.list_task_runs("art_thumbnail_backfill", "", limit=1) == []
    finally:
        art_pipeline._event_last_started = orig_last
        art_pipeline._event_rerun = orig_rerun


def test_full_scheduled_pass_writes_marker(test_db):
    from trackseerr import task_manager

    test_db.set_kv(art_pipeline.BACKFILL_MARKER_KEY, "")
    task_manager.set_paused(test_db, "art_thumbnail_backfill", False)
    test_db.upsert_library_artist({"id": "art-sched", "name": "Sched Artist"})
    test_db.upsert_library_album({"id": "alb-sched", "artist_id": "art-sched", "title": "Sched Album", "monitored": 1})
    _jpeg(art_pipeline.cached_art_path("album", "alb-sched"))

    stats = art_pipeline.run_backfill_task(test_db, "scheduled")

    assert stats is not None
    assert stats.get("interrupted") is None
    assert art_pipeline.backfill_needed(test_db) is False


def test_paused_pass_does_not_write_marker(test_db):
    from trackseerr import task_manager

    test_db.set_kv(art_pipeline.BACKFILL_MARKER_KEY, "")
    task_manager.set_paused(test_db, "art_thumbnail_backfill", True)

    stats = art_pipeline.run_backfill_task(test_db, "scheduled")

    assert stats is not None
    assert stats.get("paused") == 1
    assert stats.get("interrupted") == 1
    assert art_pipeline.backfill_needed(test_db) is True
    runs = test_db.list_task_runs("art_thumbnail_backfill", "", limit=1)
    assert runs and runs[0]["status"] == "cancelled"
    assert runs[0]["message"] == "paused; will resume"


def test_backfill_skipped_in_lidarr_mode(test_db):
    from trackseerr import library_manager

    test_db.set_kv(art_pipeline.BACKFILL_MARKER_KEY, "")
    with patch.object(library_manager, "get_library_mode", return_value=library_manager.MODE_LIDARR):
        assert art_pipeline.start_startup_backfill(test_db) is None
        assert art_pipeline.run_backfill_task(test_db, "manual") is None
        assert art_pipeline.run_backfill_task(test_db, "scheduled") is None
    assert test_db.list_task_runs("art_thumbnail_backfill", "", limit=1) == []
    assert art_pipeline.backfill_needed(test_db) is True

