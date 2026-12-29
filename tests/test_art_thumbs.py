"""Tests for thumbnail key generation and orphan pruning in trackseerr.art_thumbs."""

import os
import time
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from trackseerr import art_thumbs


def _jpeg(path: Path, w: int = 900, h: int = 900, color: tuple[int, int, int] = (200, 30, 30)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (w, h), color).save(path, "JPEG")


def test_thumb_key_matches_source_key(tmp_path: Path) -> None:
    src = tmp_path / "cover.jpg"
    _jpeg(src)
    key = art_thumbs.thumb_key(src, 250)
    source_key = art_thumbs.thumb_source_key(src)
    assert key is not None and source_key is not None
    assert key[0] == f"{source_key}-250"


def test_prune_orphans_removes_old_unknown_files(tmp_path: Path) -> None:
    cache_dir = tmp_path / "thumbs"
    cache_dir.mkdir()
    orphan = cache_dir / ("a" * 20 + "-1-2-250.jpg")
    orphan.write_bytes(b"x" * 123)
    now = time.time()
    old = now - 8 * 24 * 3600
    os.utime(orphan, (old, old))

    removed, freed = art_thumbs.prune_orphans(cache_dir, set(), 7 * 24 * 3600, now=now)
    assert removed == 1
    assert freed == 123
    assert not orphan.exists()


def test_prune_orphans_keeps_listed_and_recent(tmp_path: Path) -> None:
    cache_dir = tmp_path / "thumbs"
    cache_dir.mkdir()
    now = time.time()
    old = now - 8 * 24 * 3600
    recent = now - 3600

    listed_key = "b" * 20 + "-10-20"
    listed_old = cache_dir / f"{listed_key}-250.jpg"
    listed_old.write_bytes(b"keep-me")
    os.utime(listed_old, (old, old))

    unlisted_recent = cache_dir / ("c" * 20 + "-10-20-500.jpg")
    unlisted_recent.write_bytes(b"recent")
    os.utime(unlisted_recent, (recent, recent))

    removed, freed = art_thumbs.prune_orphans(cache_dir, {listed_key}, 7 * 24 * 3600, now=now)
    assert (removed, freed) == (0, 0)
    assert listed_old.exists()
    assert unlisted_recent.exists()


def test_prune_orphans_ignores_foreign_names(tmp_path: Path) -> None:
    cache_dir = tmp_path / "thumbs"
    cache_dir.mkdir()
    now = time.time()
    old = now - 30 * 24 * 3600

    notes = cache_dir / "notes.txt"
    abc = cache_dir / "abc.jpg"
    tmp_file = cache_dir / ".thumb-123.tmp"
    subdir = cache_dir / ("d" * 20 + "-1-2-250.jpg")
    for f in (notes, abc, tmp_file):
        f.write_bytes(b"foreign")
        os.utime(f, (old, old))
    subdir.mkdir()
    os.utime(subdir, (old, old))

    removed, freed = art_thumbs.prune_orphans(cache_dir, set(), 7 * 24 * 3600, now=now)
    assert (removed, freed) == (0, 0)
    assert notes.exists() and abc.exists() and tmp_file.exists() and subdir.is_dir()


def test_prune_orphans_missing_dir(tmp_path: Path) -> None:
    assert art_thumbs.prune_orphans(tmp_path / "nonexistent", set(), 7 * 24 * 3600) == (0, 0)


def test_ensure_thumb_does_not_list_cache_dir_by_default(tmp_path: Path) -> None:
    src = tmp_path / "cover.jpg"
    _jpeg(src)
    cache_dir = tmp_path / "thumbs"

    with patch.object(type(cache_dir), "glob", autospec=True) as glob_spy:
        res = art_thumbs.ensure_thumb(src, 250, cache_dir)

    assert res is not None and res[0].is_file()
    assert glob_spy.call_count == 0


def test_ensure_thumb_prune_true_still_prunes(tmp_path: Path) -> None:
    src = tmp_path / "cover.jpg"
    _jpeg(src)
    cache_dir = tmp_path / "thumbs"
    cache_dir.mkdir()
    key = art_thumbs.thumb_key(src, 250)
    assert key is not None
    path_hash = key[0].split("-", 1)[0]
    stale = cache_dir / f"{path_hash}-1-1-250.jpg"
    stale.write_bytes(b"old")

    res = art_thumbs.ensure_thumb(src, 250, cache_dir, prune=True)
    assert res is not None and res[0].is_file()
    assert not stale.exists()


def test_pregenerate_reads_source_once(tmp_path: Path) -> None:
    src = tmp_path / "cover.jpg"
    _jpeg(src, w=1200, h=800)
    cache_dir = tmp_path / "thumbs"

    with patch.object(art_thumbs, "_resize", wraps=art_thumbs._resize) as resize_spy:
        count = art_thumbs.pregenerate(src, cache_dir)

    assert count == len(art_thumbs.THUMB_SIZES)
    assert resize_spy.call_count == 3
    key_500 = art_thumbs.thumb_key(src, 500)
    assert key_500 is not None
    path_500 = cache_dir / f"{key_500[0]}.jpg"

    first_args = [call.args[0] for call in resize_spy.call_args_list]
    assert first_args == [src, path_500, path_500]
    for size in art_thumbs.THUMB_SIZES:
        k = art_thumbs.thumb_key(src, size)
        assert k is not None and (cache_dir / f"{k[0]}.jpg").is_file()


def test_pregenerate_falls_back_to_source_when_no_larger_thumb(tmp_path: Path) -> None:
    src = tmp_path / "cover.jpg"
    _jpeg(src, w=1200, h=800)
    cache_dir = tmp_path / "thumbs"
    assert art_thumbs.pregenerate(src, cache_dir) == 3

    key_500 = art_thumbs.thumb_key(src, 500)
    key_64 = art_thumbs.thumb_key(src, 64)
    assert key_500 is not None and key_64 is not None
    path_500 = cache_dir / f"{key_500[0]}.jpg"
    path_64 = cache_dir / f"{key_64[0]}.jpg"
    path_500.unlink()
    path_64.unlink()

    with patch.object(art_thumbs, "_resize", wraps=art_thumbs._resize) as resize_spy:
        count = art_thumbs.pregenerate(src, cache_dir)

    assert count == 3
    first_args = [call.args[0] for call in resize_spy.call_args_list]
    assert first_args == [src, path_500]
    assert path_500.is_file() and path_64.is_file()


def test_downscaled_thumbs_have_right_size(tmp_path: Path) -> None:
    src = tmp_path / "cover.jpg"
    _jpeg(src, w=1200, h=800)
    cache_dir = tmp_path / "thumbs"
    assert art_thumbs.pregenerate(src, cache_dir) == 3

    for size in art_thumbs.THUMB_SIZES:
        key = art_thumbs.thumb_key(src, size)
        assert key is not None
        with Image.open(cache_dir / f"{key[0]}.jpg") as img:
            assert max(img.size) == size


def test_prune_orphans_honours_should_stop(tmp_path: Path) -> None:
    cache_dir = tmp_path / "thumbs"
    cache_dir.mkdir()
    now = time.time()
    old = now - 8 * 24 * 3600
    for i in range(300):
        orphan = cache_dir / f"{i:020x}-1-2-250.jpg"
        orphan.write_bytes(b"x")
        os.utime(orphan, (old, old))

    calls = 0

    def stop_on_second() -> bool:
        nonlocal calls
        calls += 1
        return calls >= 2

    removed, _ = art_thumbs.prune_orphans(cache_dir, set(), 7 * 24 * 3600, now=now, should_stop=stop_on_second)
    assert removed == 256
    assert len(list(cache_dir.glob("*.jpg"))) == 44


def test_pregenerate_retries_from_source_when_derivative_corrupt(tmp_path: Path) -> None:
    src = tmp_path / "cover.jpg"
    _jpeg(src, w=1200, h=800)
    cache_dir = tmp_path / "thumbs"
    assert art_thumbs.pregenerate(src, cache_dir) == 3

    key_500 = art_thumbs.thumb_key(src, 500)
    key_250 = art_thumbs.thumb_key(src, 250)
    assert key_500 is not None and key_250 is not None
    path_500 = cache_dir / f"{key_500[0]}.jpg"
    path_250 = cache_dir / f"{key_250[0]}.jpg"

    path_500.write_bytes(b"not-a-valid-jpeg-at-all")
    path_250.unlink()

    count = art_thumbs.pregenerate(src, cache_dir)
    assert count == 3
    assert path_250.is_file()
    with Image.open(path_250) as img:
        assert max(img.size) == 250
