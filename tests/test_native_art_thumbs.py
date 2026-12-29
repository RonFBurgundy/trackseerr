"""Native library art: ?size=64|250|500 cached JPEG thumbnails, private revalidated caching, strong ETag + 304."""

import io
import time
from pathlib import Path
from unittest.mock import patch

from PIL import Image
import pytest

from trackseerr import art_pipeline, art_thumbs
from trackseerr.mediacover import mediacover_service
from tests.test_library_api import (  # noqa: F401  (fixtures + helpers shared with the library API suite)
    _auth_headers,
    app_and_client,
    seeded_users,
    test_config,
    test_db,
)

IMMUTABLE = "private, max-age=86400"  # name kept for the call sites below; the policy is private + 1 day, never immutable


@pytest.fixture(autouse=True)
def _thumb_dir(tmp_path, monkeypatch, test_db):
    test_db.update_media_management_settings({"root_folder_path": str(tmp_path / "music")})
    monkeypatch.setattr(mediacover_service, "base_dir", tmp_path / "cfg")


def _big_jpeg(path: Path, w=2400, h=2400) -> None:
    Image.effect_noise((w, h), 60).convert("RGB").save(path, "JPEG", quality=95)


@pytest.fixture
def album(test_db, tmp_path):
    d = tmp_path / "music" / "Band" / "Alb"
    d.mkdir(parents=True)
    _big_jpeg(d / "cover.jpg")
    art = test_db.upsert_library_artist({"id": "art-t", "name": "Band"})
    alb = test_db.upsert_library_album({"id": "alb-t", "artist_id": art["id"], "title": "Alb", "path": str(d)})
    return alb, d / "cover.jpg"


def _get(client, hdrs, album_id, **params):
    return client.get(f"/api/library/albums/{album_id}/cover", params=params, headers=hdrs)


def test_thumbnail_generated_small_with_headers(app_and_client, test_db, test_config, seeded_users, album):
    _, client = app_and_client
    h = _auth_headers(seeded_users["admin"], test_db, test_config)
    alb, original = album
    t0 = time.perf_counter()
    r = _get(client, h, alb["id"], size=250)
    first = time.perf_counter() - t0
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/jpeg"
    img = Image.open(io.BytesIO(r.content))
    assert max(img.size) == 250
    assert len(r.content) < original.stat().st_size / 10
    assert r.headers["cache-control"] == IMMUTABLE
    etag = r.headers["etag"]
    assert etag.startswith('"') and not etag.startswith("W/")
    t0 = time.perf_counter()
    assert _get(client, h, alb["id"], size=250).status_code == 200
    print(f"first={first * 1000:.0f}ms cached={(time.perf_counter() - t0) * 1000:.0f}ms")
    r500 = _get(client, h, alb["id"], size=500)
    assert max(Image.open(io.BytesIO(r500.content)).size) == 500
    assert r500.headers["etag"] != etag


def test_cache_hit_does_not_resize_again(app_and_client, test_db, test_config, seeded_users, album):
    _, client = app_and_client
    h = _auth_headers(seeded_users["admin"], test_db, test_config)
    alb, _ = album
    with patch.object(art_thumbs, "_resize", wraps=art_thumbs._resize) as spy:
        assert _get(client, h, alb["id"], size=250).status_code == 200
        assert _get(client, h, alb["id"], size=250).status_code == 200
    assert spy.call_count == 1


def test_if_none_match_returns_304_without_resize(app_and_client, test_db, test_config, seeded_users, album):
    _, client = app_and_client
    h = _auth_headers(seeded_users["admin"], test_db, test_config)
    alb, _ = album
    etag = _get(client, h, alb["id"], size=250).headers["etag"]
    with patch.object(art_thumbs, "_resize") as spy:
        r = client.get(f"/api/library/albums/{alb['id']}/cover?size=250", headers={**h, "If-None-Match": etag})
    assert r.status_code == 304 and r.content == b""
    assert r.headers["etag"] == etag and r.headers["cache-control"] == IMMUTABLE
    spy.assert_not_called()


@pytest.mark.parametrize("params", [{}, {"size": 999}, {"size": 0}, {"size": -5}])
def test_invalid_or_missing_size_serves_original(app_and_client, test_db, test_config, seeded_users, album, params):
    _, client = app_and_client
    h = _auth_headers(seeded_users["admin"], test_db, test_config)
    alb, original = album
    with patch.object(art_thumbs, "_resize") as spy:
        r = _get(client, h, alb["id"], **params)
    assert r.status_code == 200 and r.content == original.read_bytes()
    assert r.headers["cache-control"] == IMMUTABLE
    assert "immutable" not in r.headers["cache-control"] and "public" not in r.headers["cache-control"]
    assert r.headers["etag"] == art_thumbs.original_etag(original)
    spy.assert_not_called()


def test_changed_original_regenerates_and_prunes(app_and_client, test_db, test_config, seeded_users, album):
    _, client = app_and_client
    h = _auth_headers(seeded_users["admin"], test_db, test_config)
    alb, original = album
    thumbs_dir = mediacover_service.base_dir / "mediacover" / "thumbs"
    e1 = _get(client, h, alb["id"], size=250).headers["etag"]
    _big_jpeg(original, 1800, 1200)
    r = _get(client, h, alb["id"], size=250)
    assert r.headers["etag"] != e1
    assert max(Image.open(io.BytesIO(r.content)).size) == 250
    # Request path leaves stale derivatives in place; stale derivatives are removed by the post-backfill orphan prune.
    assert len(list(thumbs_dir.glob("*-250.jpg"))) == 2
    _big_jpeg(original, 1600, 1000)
    art_thumbs.pregenerate(original, thumbs_dir)
    assert len(list(thumbs_dir.glob("*-250.jpg"))) == 3
    art_thumbs.prune_orphans(thumbs_dir, {art_thumbs.thumb_source_key(original)}, 0)
    remaining = list(thumbs_dir.glob("*-250.jpg"))
    assert len(remaining) == 1
    assert remaining[0].name == f"{art_thumbs.thumb_key(original, 250)[0]}.jpg"


def test_corrupt_original_falls_back_to_original(app_and_client, test_db, test_config, seeded_users, tmp_path):
    _, client = app_and_client
    h = _auth_headers(seeded_users["admin"], test_db, test_config)
    d = tmp_path / "music" / "Bad" / "Alb"
    d.mkdir(parents=True)
    (d / "cover.jpg").write_bytes(b"\xff\xd8\xff\xe0not really a jpeg")
    art = test_db.upsert_library_artist({"id": "art-bad", "name": "Bad"})
    alb = test_db.upsert_library_album({"id": "alb-bad", "artist_id": art["id"], "title": "Alb", "path": str(d)})
    r = _get(client, h, alb["id"], size=250)
    assert r.status_code == 200 and r.content.startswith(b"\xff\xd8\xff\xe0not")


def test_artist_image_thumbnail(app_and_client, test_db, test_config, seeded_users, tmp_path):
    _, client = app_and_client
    h = _auth_headers(seeded_users["admin"], test_db, test_config)
    d = tmp_path / "music" / "Solo"
    d.mkdir(parents=True)
    _big_jpeg(d / "artist.jpg")
    art = test_db.upsert_library_artist({"id": "art-solo", "name": "Solo", "path": str(d)})
    r = client.get(f"/api/library/artists/{art['id']}/image?size=500", headers=h)
    assert r.status_code == 200 and max(Image.open(io.BytesIO(r.content)).size) == 500
    assert r.headers["cache-control"] == IMMUTABLE
    r2 = client.get(f"/api/library/artists/{art['id']}/image?size=500", headers={**h, "If-None-Match": r.headers["etag"]})
    assert r2.status_code == 304


def test_original_gets_strong_etag_and_304_without_reading_or_resizing(
    app_and_client, test_db, test_config, seeded_users, album
):
    _, client = app_and_client
    h = _auth_headers(seeded_users["admin"], test_db, test_config)
    alb, original = album
    r = _get(client, h, alb["id"])
    etag = r.headers["etag"]
    assert r.status_code == 200 and not etag.startswith("W/")
    with patch.object(art_thumbs, "_resize") as spy:
        r2 = _get(client, {**h, "If-None-Match": etag}, alb["id"])
    assert r2.status_code == 304 and r2.content == b"" and r2.headers["etag"] == etag
    assert r2.headers["cache-control"] == IMMUTABLE
    spy.assert_not_called()


def test_replaced_original_changes_etag(app_and_client, test_db, test_config, seeded_users, album):
    _, client = app_and_client
    h = _auth_headers(seeded_users["admin"], test_db, test_config)
    alb, original = album
    old = _get(client, h, alb["id"]).headers["etag"]
    _big_jpeg(original, 1200, 1200)
    r = _get(client, {**h, "If-None-Match": old}, alb["id"])
    assert r.status_code == 200 and r.headers["etag"] != old


def test_artist_banner_is_private_with_etag_and_304(app_and_client, test_db, test_config, seeded_users, tmp_path):
    _, client = app_and_client
    h = _auth_headers(seeded_users["admin"], test_db, test_config)
    d = tmp_path / "music" / "Banner"
    d.mkdir(parents=True)
    _big_jpeg(d / "banner.jpg", 600, 200)
    art = test_db.upsert_library_artist({"id": "art-ban", "name": "Banner", "path": str(d)})
    r = client.get(f"/api/library/artists/{art['id']}/banner", headers=h)
    assert r.status_code == 200 and r.headers["cache-control"] == IMMUTABLE
    r2 = client.get(f"/api/library/artists/{art['id']}/banner", headers={**h, "If-None-Match": r.headers["etag"]})
    assert r2.status_code == 304


def test_64_is_pregenerated(album):
    _, original = album
    thumbs_dir = mediacover_service.base_dir / "mediacover" / "thumbs"

    assert art_thumbs.ensure_thumb(original, 250, thumbs_dir) is not None
    assert art_thumbs.ensure_thumb(original, 500, thumbs_dir) is not None
    assert not art_thumbs.has_all_thumbs(original, thumbs_dir)

    assert art_thumbs.pregenerate(original, thumbs_dir) == len(art_thumbs.THUMB_SIZES)
    assert art_thumbs.has_all_thumbs(original, thumbs_dir)
    assert len(list(thumbs_dir.glob("*-64.jpg"))) == 1
    assert len(list(thumbs_dir.glob("*-250.jpg"))) == 1
    assert len(list(thumbs_dir.glob("*-500.jpg"))) == 1


def test_cold_64_request_serves_250_without_generating(
    app_and_client, test_db, test_config, seeded_users, album, monkeypatch, art_scheduler_calls
):
    _, client = app_and_client
    h = _auth_headers(seeded_users["admin"], test_db, test_config)
    alb, original = album
    thumbs_dir = mediacover_service.base_dir / "mediacover" / "thumbs"

    thumb_250_path, etag_250 = art_thumbs.ensure_thumb(original, 250, thumbs_dir)
    version = art_thumbs.art_version(original)

    def _fail_resize(*_args, **_kwargs):
        raise AssertionError("_resize must not be called synchronously for a cold 64px request")

    monkeypatch.setattr(art_thumbs, "_resize", _fail_resize)

    r = _get(client, h, alb["id"], size=64, v=version)
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/jpeg"
    assert r.content == thumb_250_path.read_bytes()
    assert r.headers["etag"] == etag_250
    assert "immutable" not in r.headers["cache-control"]
    assert r.headers["cache-control"] == IMMUTABLE
    assert not list(thumbs_dir.glob("*-64.jpg"))
    assert len(art_scheduler_calls.pregenerate) >= 1
    assert art_scheduler_calls.pregenerate[-1][0] == (original, thumbs_dir)


def test_request_path_does_not_prune(album):
    _, original = album
    thumbs_dir = mediacover_service.base_dir / "mediacover" / "thumbs"

    first = art_thumbs.ensure_thumb(original, 250, thumbs_dir, prune=False)
    assert first is not None
    _big_jpeg(original, 1800, 1200)
    second = art_thumbs.ensure_thumb(original, 250, thumbs_dir, prune=False)
    assert second is not None
    assert first[0] != second[0]
    assert first[0].is_file()
    assert second[0].is_file()


def test_pipeline_version_bump_triggers_backfill(test_db):
    test_db.set_kv(art_pipeline.BACKFILL_MARKER_KEY, "1")
    assert art_pipeline.backfill_needed(test_db) is True


def test_uncached_album_payload_uses_cover_route(app_and_client, test_db, test_config, seeded_users):
    _, client = app_and_client
    h = _auth_headers(seeded_users["admin"], test_db, test_config)
    art = test_db.upsert_library_artist({"id": "art-uncached", "name": "Uncached Band"})
    test_db.upsert_library_album(
        {
            "id": "alb-uncached",
            "artist_id": art["id"],
            "title": "Uncached Album",
            "cover_url": "https://cdn.example.invalid/cover.jpg",
        }
    )

    listed = client.get("/api/library/albums", headers=h)
    assert listed.status_code == 200
    item = next(a for a in listed.json() if a["id"] == "alb-uncached")
    assert item["cover_url"] == "/api/library/albums/alb-uncached/cover"

    detail = client.get("/api/library/albums/alb-uncached", headers=h)
    assert detail.status_code == 200
    assert detail.json()["cover_url"] == "/api/library/albums/alb-uncached/cover"


def test_album_without_any_cover_has_none_cover_url(app_and_client, test_db, test_config, seeded_users):
    _, client = app_and_client
    h = _auth_headers(seeded_users["admin"], test_db, test_config)
    art = test_db.upsert_library_artist({"id": "art-no-cover", "name": "No Cover Band"})
    test_db.upsert_library_album(
        {
            "id": "alb-no-cover",
            "artist_id": art["id"],
            "title": "No Cover Album",
        }
    )

    listed = client.get("/api/library/albums", headers=h)
    assert listed.status_code == 200
    item = next(a for a in listed.json() if a["id"] == "alb-no-cover")
    assert item["cover_url"] is None

    detail = client.get("/api/library/albums/alb-no-cover", headers=h)
    assert detail.status_code == 200
    assert detail.json()["cover_url"] is None


def test_cover_route_redirects_and_queues_on_miss(app_and_client, test_db, test_config, seeded_users):
    _, client = app_and_client
    h = _auth_headers(seeded_users["admin"], test_db, test_config)
    art = test_db.upsert_library_artist({"id": "art-miss", "name": "Miss Band"})
    remote = "https://cdn.example.invalid/miss-cover.jpg"
    test_db.upsert_library_album(
        {
            "id": "alb-miss",
            "artist_id": art["id"],
            "title": "Miss Album",
            "cover_url": remote,
        }
    )

    with patch.object(mediacover_service, "schedule_cache") as mock_schedule:
        r = client.get("/api/library/albums/alb-miss/cover", headers=h, follow_redirects=False)

    assert r.status_code == 307
    assert r.headers["location"] == remote
    mock_schedule.assert_called_once()
    updated = test_db.get_library_album("alb-miss")
    assert updated is not None and updated.get("art_last_served_at") is not None


def test_cached_album_payload_keeps_versioned_url(app_and_client, test_db, test_config, seeded_users):
    _, client = app_and_client
    h = _auth_headers(seeded_users["admin"], test_db, test_config)
    art = test_db.upsert_library_artist({"id": "art-cached", "name": "Cached Band"})
    test_db.upsert_library_album(
        {
            "id": "alb-cached",
            "artist_id": art["id"],
            "title": "Cached Album",
            "cover_url": "https://cdn.example.invalid/cached.jpg",
        }
    )
    with test_db._lock:
        test_db.conn.execute("UPDATE library_albums SET art_version = 'abc123' WHERE id = 'alb-cached'")
        test_db.conn.commit()

    detail = client.get("/api/library/albums/alb-cached", headers=h)
    assert detail.status_code == 200
    assert detail.json()["cover_url"] == "/api/library/albums/alb-cached/cover?v=abc123"


def test_mediacover_confine_honours_changed_albums_dir(tmp_path, monkeypatch):
    dir_a = tmp_path / "cache_a" / "albums"
    dir_b = tmp_path / "cache_b" / "albums"
    dir_a.mkdir(parents=True)
    dir_b.mkdir(parents=True)

    monkeypatch.setattr(mediacover_service, "artists_dir", tmp_path / "cache_a" / "artists")
    monkeypatch.setattr(mediacover_service, "albums_dir", dir_a)
    assert mediacover_service.get_album_cover_path("alb1") == (dir_a / "alb1_cover.jpg").resolve()

    monkeypatch.setattr(mediacover_service, "albums_dir", dir_b)
    assert mediacover_service.get_album_cover_path("alb1") == (dir_b / "alb1_cover.jpg").resolve()
    with pytest.raises(ValueError):
        mediacover_service._confine(tmp_path.parent / "outside" / "alb1_cover.jpg")

