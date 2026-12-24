"""Tagging a hardlink-imported library file must never touch the torrent's seeding inode."""
import os
from pathlib import Path
from unittest.mock import patch

import pytest

from trackseerr import acquisition_worker as aw
from trackseerr.import_files import ensure_private_copy

from tests.test_manual_import_hold import (  # noqa: F401  (fixtures + helpers)
    MATCHED, _as_torrent, _commit, _flac, _held_download, _run_worker, _seed, client, config, db, headers,
)


def _fake_write_tags(path, *args, **kwargs):
    """Stands in for mutagen: mutates the file in place, like a real tag write."""
    with open(path, "ab") as fh:
        fh.write(b"TAGGED")


def test_ensure_private_copy_breaks_link(tmp_path):
    a = tmp_path / "a.flac"
    a.write_bytes(b"original")
    b = tmp_path / "b.flac"
    os.link(a, b)
    ino = a.stat().st_ino
    assert ensure_private_copy(b) is True
    assert b.stat().st_nlink == 1 and a.stat().st_nlink == 1
    assert a.stat().st_ino == ino and b.stat().st_ino != ino
    assert b.read_bytes() == b"original"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.flac", "b.flac"]


def test_ensure_private_copy_noop_when_unshared(tmp_path):
    a = tmp_path / "a.flac"
    a.write_bytes(b"x")
    ino = a.stat().st_ino
    assert ensure_private_copy(a) is True
    assert a.stat().st_ino == ino


def test_ensure_private_copy_failure_returns_false_and_cleans_up(tmp_path):
    a = tmp_path / "a.flac"
    a.write_bytes(b"original")
    b = tmp_path / "b.flac"
    os.link(a, b)
    with patch("trackseerr.import_files.shutil.copy2", side_effect=OSError("disk full")):
        assert ensure_private_copy(b) is False
    assert a.read_bytes() == b"original" and b.stat().st_nlink == 2
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.flac", "b.flac"]


def _worker_import(tmp_path, db, *, write_tags: bool):
    music, staging, *_ = _seed(db, tmp_path)
    _as_torrent(db)
    db.update_media_management_settings({"import_mode": "hardlink", "write_audio_tags": write_tags,
                                         "embed_artwork": False})
    dl = staging / "Daft.Punk.Discovery.FLAC"
    _flac(dl / "good.flac")
    return music, dl / "good.flac"


def test_worker_hardlink_with_tags_leaves_torrent_file_untouched(tmp_path, db):
    music, src = _worker_import(tmp_path, db, write_tags=True)
    before, ino = src.read_bytes(), src.stat().st_ino
    with patch("trackseerr.acquisition_import.write_audio_tags", side_effect=_fake_write_tags):
        _run_worker(db, src.parent, tmp_path / "staging", {"good.flac": MATCHED})
    placed = list(music.rglob("*.flac"))
    assert len(placed) == 1
    assert src.read_bytes() == before and src.stat().st_ino == ino
    assert placed[0].read_bytes().endswith(b"TAGGED")
    assert placed[0].stat().st_nlink == 1 and placed[0].stat().st_ino != ino


def test_worker_copy_failure_skips_tags(tmp_path, db):
    music, src = _worker_import(tmp_path, db, write_tags=True)
    before = src.read_bytes()
    calls = []
    with patch("trackseerr.acquisition_import.write_audio_tags", side_effect=lambda *a, **k: calls.append(a)), \
         patch("trackseerr.import_files.ensure_private_copy", return_value=False):
        _run_worker(db, src.parent, tmp_path / "staging", {"good.flac": MATCHED})
    assert calls == []
    assert src.read_bytes() == before
    assert len(list(music.rglob("*.flac"))) == 1


def test_worker_without_write_tags_keeps_link(tmp_path, db):
    music, src = _worker_import(tmp_path, db, write_tags=False)
    _run_worker(db, src.parent, tmp_path / "staging", {"good.flac": MATCHED})
    placed = list(music.rglob("*.flac"))
    assert len(placed) == 1
    assert placed[0].stat().st_nlink == 2 and placed[0].stat().st_ino == src.stat().st_ino


def _commit_hardlink(tmp_path, db, client, headers, *, write_tags: bool):
    music, files = _held_download(db, tmp_path, ["a.flac"])
    _as_torrent(db)
    item = {"source_path": str(files[0]), "artist_id": "art-1", "album_id": "alb-1", "track_id": "trk-1",
            "track_title": "One More Time", "track_number": 1, "mode": "hardlink", "write_tags": write_tags}
    return music, files[0], item


def test_manual_commit_hardlink_with_tags_leaves_torrent_file_untouched(tmp_path, db, client, headers):
    music, src, item = _commit_hardlink(tmp_path, db, client, headers, write_tags=True)
    before, ino = src.read_bytes(), src.stat().st_ino
    with patch("trackseerr.api.routes.library.manual_import.write_audio_tags", side_effect=_fake_write_tags):
        _commit(client, headers, [item])
    placed = list(music.rglob("*.flac"))
    assert len(placed) == 1
    assert src.read_bytes() == before and src.stat().st_ino == ino
    assert placed[0].read_bytes().endswith(b"TAGGED") and placed[0].stat().st_nlink == 1


def test_manual_commit_copy_failure_skips_tags(tmp_path, db, client, headers):
    music, src, item = _commit_hardlink(tmp_path, db, client, headers, write_tags=True)
    before = src.read_bytes()
    calls = []
    with patch("trackseerr.api.routes.library.manual_import.write_audio_tags", side_effect=lambda *a, **k: calls.append(a)), \
         patch("trackseerr.import_files.ensure_private_copy", return_value=False):
        _commit(client, headers, [item])
    assert calls == [] and src.read_bytes() == before


def test_manual_commit_without_tags_keeps_link(tmp_path, db, client, headers):
    music, src, item = _commit_hardlink(tmp_path, db, client, headers, write_tags=False)
    _commit(client, headers, [item])
    placed = list(music.rglob("*.flac"))
    assert placed[0].stat().st_nlink == 2


# ---- recipe + downloader coverage: the shared tag recipe never changes placement or link handling

def _set_driver(db, driver_type: str) -> None:
    db.conn.execute("UPDATE download_clients SET driver_type = ? WHERE id = 'c1'", (driver_type,))
    db.conn.commit()


def _recipe_import(tmp_path, db, driver_type: str, *, mode: str = "hardlink", hardlink_tags: str = "copy_and_tag"):
    music, staging, *_ = _seed(db, tmp_path)
    _set_driver(db, driver_type)
    db.update_media_management_settings({"import_mode": mode, "write_audio_tags": True, "embed_artwork": False,
                                         "torrent_hardlink_tags": hardlink_tags})
    dl = staging / "Daft.Punk.Discovery.FLAC"
    _flac(dl / "good.flac")
    src = dl / "good.flac"
    before, ino = src.read_bytes(), src.stat().st_ino
    calls = []

    def _write(path, tags=None, *a, **k):
        calls.append((Path(path), dict(tags or k.get("tags") or {})))
        _fake_write_tags(path)
        return True

    with patch("trackseerr.acquisition_import.write_audio_tags", side_effect=_write):
        _run_worker(db, dl, staging, {"good.flac": MATCHED})
    return music, src, before, ino, calls


def test_torrent_hardlink_copy_and_tag_splits_inode_before_write(tmp_path, db):
    for i, driver in enumerate(("qbittorrent", "transmission", "deluge", "rtorrent")):
        sub = tmp_path / f"d{i}"
        sub.mkdir()
        db2 = type(db)(str(sub / "x.db"))
        try:
            music, src, before, ino, calls = _recipe_import(sub, db2, driver)
            assert len(calls) == 1 and calls[0][1]["title"] == "Aerodynamic"
            placed = list(music.rglob("*.flac"))
            assert len(placed) == 1
            assert placed[0].stat().st_nlink == 1 and placed[0].stat().st_ino != ino
            assert src.read_bytes() == before and src.stat().st_ino == ino and src.stat().st_nlink == 1
        finally:
            db2.close()


def test_torrent_keep_hardlink_skips_tags(tmp_path, db):
    music, src, before, ino, calls = _recipe_import(tmp_path, db, "qbittorrent", hardlink_tags="keep_hardlink")
    assert calls == []
    placed = list(music.rglob("*.flac"))
    assert len(placed) == 1
    assert placed[0].stat().st_ino == ino and placed[0].stat().st_nlink == 2
    assert src.read_bytes() == before


def test_usenet_and_slskd_move_then_tag(tmp_path, db):
    for i, driver in enumerate(("sabnzbd", "nzbget", "slskd")):
        sub = tmp_path / f"u{i}"
        sub.mkdir()
        db2 = type(db)(str(sub / "x.db"))
        try:
            # A configured hardlink mode must be ignored: usenet and Soulseek always move.
            music, src, before, ino, calls = _recipe_import(sub, db2, driver)
            placed = list(music.rglob("*.flac"))
            assert len(placed) == 1 and not src.exists()
            assert placed[0].stat().st_ino == ino and placed[0].stat().st_nlink == 1
            assert len(calls) == 1 and calls[0][1]["title"] == "Aerodynamic"
            assert calls[0][0] == placed[0]
        finally:
            db2.close()
