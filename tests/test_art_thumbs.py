"""Tests for thumbnail key generation and orphan pruning in trackseerr.art_thumbs."""

import os
import time
from pathlib import Path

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
