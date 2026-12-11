"""Tests for the Inbox folder watcher and scan webhook."""

from __future__ import annotations

import os
import struct
import time
from collections.abc import Generator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from trackseerr import inbox as inbox_mod
from trackseerr.api.app import create_app
from trackseerr.api.dependencies import get_config, get_db
from trackseerr.auth import create_session_token, get_or_create_secret_key
from trackseerr.config import Config
from trackseerr.models import LibraryAlbum, LibraryArtist, LibraryFile, LibraryTrack
from trackseerr.storage import Database


def _flac(path: Path) -> None:
    sr = struct.pack(">BBBBBI", 0x0A, 0xC4, 0x42, 0xF0, 0x00, 44100)
    streaminfo = struct.pack(">HH3s3s", 4096, 4096, b"\x00\x00\x00", b"\x00\x00\x00") + sr + b"\x00" * 16
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"fLaC\x80\x00\x00\x22" + streaminfo)


def _age_files(folder: Path, seconds_ago: int = 600) -> None:
    ts = time.time() - seconds_ago
    for p in folder.rglob("*"):
        if p.is_file():
            os.utime(p, (ts, ts))


@pytest.fixture
def db(tmp_path: Path) -> Generator[Database, None, None]:
    d = Database(str(tmp_path / "inbox.db"))
    yield d
    d.close()


@pytest.fixture
def config(tmp_path: Path) -> Config:
    return Config(plex_url="http://127.0.0.1:32400", plex_token="t", data_dir=str(tmp_path))


def _headers(db: Database, config: Config, *, admin: bool = True) -> dict[str, str]:
    user = db.upsert_user("a-1" if admin else "u-1", "admin_user" if admin else "user", "u@example.com", is_admin=admin)
    secret = get_or_create_secret_key(data_dir=config.data_dir)
    token = create_session_token(user_id=user["id"], username=user["username"], is_admin=admin, secret_key=secret)
    db.create_session(token, user["id"], {"auth": "test"})
    return {"Authorization": f"Bearer {token}"}


def _client(db: Database, config: Config) -> TestClient:
    app = create_app(db=db, config=config)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_config] = lambda: config
    return TestClient(app)


def _seed_library(db: Database, tmp_path: Path, *, auto_import: bool = True) -> tuple[Path, Path]:
    music = tmp_path / "music"
    inbox_dir = tmp_path / "inbox"
    music.mkdir(exist_ok=True)
    inbox_dir.mkdir(exist_ok=True)
    db.update_media_management_settings(
        {
            "root_folder_path": str(music),
            "inbox_folder_path": str(inbox_dir),
            "inbox_auto_import": auto_import,
            "library_mode": "native",
            "enrich_mbids": False,
            "write_audio_tags": False,
        }
    )
    db.upsert_library_artist(LibraryArtist(id="art-1", name="Daft Punk", path=str(music / "Daft Punk")))
    db.upsert_library_album(LibraryAlbum(id="alb-1", artist_id="art-1", title="Discovery", year=2001))
    db.upsert_library_track(
        LibraryTrack(
            id="trk-1", album_id="alb-1", artist_id="art-1", title="One More Time", track_number=1, disc_number=1
        )
    )
    db.upsert_library_track(
        LibraryTrack(
            id="trk-2", album_id="alb-1", artist_id="art-1", title="Aerodynamic", track_number=2, disc_number=1
        )
    )
    db.upsert_library_album(LibraryAlbum(id="alb-2", artist_id="art-1", title="Homework", year=1997))
    db.upsert_library_track(
        LibraryTrack(
            id="trk-3", album_id="alb-2", artist_id="art-1", title="Daftendirekt", track_number=1, disc_number=1
        )
    )
    return music, inbox_dir


def _inspect_map(metas: dict[str, dict[str, Any]]):
    def _inspect(path: Path) -> dict[str, Any]:
        base = {
            "artist": "Daft Punk",
            "album": "Discovery",
            "disc_number": 1,
            "codec": "FLAC",
            "bits_per_sample": 16,
            "bitrate": 900,
            "sample_rate": 44100,
            "extension": ".flac",
        }
        return {**base, **metas[Path(path).name]}

    return _inspect


def test_source_tag_rip_purchase_store_and_default(tmp_path: Path) -> None:
    inbox = tmp_path / "inbox"
    assert inbox_mod.source_tag(inbox, inbox / "rips" / "Daft Punk - Discovery") == "rip"
    assert inbox_mod.source_tag(inbox, inbox / "CD Rips" / "Album") == "rip"
    assert inbox_mod.source_tag(inbox, inbox / "purchase" / "bandcamp" / "Album") == "purchase:bandcamp"
    assert inbox_mod.source_tag(inbox, inbox / "Purchases" / "Qobuz" / "Album") == "purchase:qobuz"
    assert inbox_mod.source_tag(inbox, inbox / "bought" / "apple" / "Album") == "purchase:apple"
    assert inbox_mod.source_tag(inbox, inbox / "store" / "unknownshop" / "Album") == "purchase"
    assert inbox_mod.source_tag(inbox, inbox / "Daft Punk - Discovery") == "inbox"


def test_no_inbox_folder_is_a_noop(db: Database, tmp_path: Path) -> None:
    db.update_media_management_settings({"inbox_folder_path": "", "library_mode": "native"})
    res = inbox_mod.run_inbox_import(db)
    assert res.summary() == "No inbox folder set"
    assert res.imported_files == 0

    db.update_media_management_settings({"inbox_folder_path": str(tmp_path / "missing"), "library_mode": "native"})
    res_missing = inbox_mod.run_inbox_import(db)
    assert res_missing.summary() == "Inbox folder not found"


def test_unsettled_folder_waits(db: Database, tmp_path: Path) -> None:
    _, inbox_dir = _seed_library(db, tmp_path)
    folder = inbox_dir / "Daft Punk - Discovery"
    _flac(folder / "01.flac")
    res = inbox_mod.run_inbox_import(db)
    assert res.waiting_folders == [str(folder)]
    assert res.imported_folders == 0


def test_matching_folder_is_imported_and_empty_folder_removed(db: Database, tmp_path: Path) -> None:
    music, inbox_dir = _seed_library(db, tmp_path)
    folder = inbox_dir / "purchase" / "bandcamp" / "Discovery"
    f1 = folder / "01 - One More Time.flac"
    f2 = folder / "02 - Aerodynamic.flac"
    _flac(f1)
    _flac(f2)
    _age_files(folder, 600)

    inspect = _inspect_map(
        {
            f1.name: {"title": "One More Time", "track_number": 1},
            f2.name: {"title": "Aerodynamic", "track_number": 2},
        }
    )
    with patch("trackseerr.api.routes.library.manual_import.inspect_audio_file", side_effect=inspect):
        res = inbox_mod.run_inbox_import(db)

    assert res.imported_folders == 1
    assert res.imported_files == 2
    assert res.errors == []
    assert not folder.exists()
    assert not f1.exists()
    assert not f2.exists()
    assert len(list(music.rglob("*.flac"))) == 2

    events = db.list_item_events("track", "trk-1")
    assert events
    assert any(ev.get("trigger_ref") == "purchase:bandcamp" for ev in events)


def test_folder_with_leftover_log_is_kept(db: Database, tmp_path: Path) -> None:
    _, inbox_dir = _seed_library(db, tmp_path)
    folder = inbox_dir / "rips" / "Discovery"
    f1 = folder / "01 - One More Time.flac"
    log_file = folder / "rip.log"
    _flac(f1)
    log_file.write_text("EAC extraction logfile", encoding="utf-8")
    _age_files(folder, 600)

    inspect = _inspect_map({f1.name: {"title": "One More Time", "track_number": 1}})
    with patch("trackseerr.api.routes.library.manual_import.inspect_audio_file", side_effect=inspect):
        res = inbox_mod.run_inbox_import(db)

    assert res.imported_folders == 1
    assert res.imported_files == 1
    assert folder.exists()
    assert log_file.exists()


def test_partial_match_goes_to_review(db: Database, tmp_path: Path) -> None:
    _, inbox_dir = _seed_library(db, tmp_path)
    folder = inbox_dir / "Discovery"
    f1 = folder / "01 - One More Time.flac"
    f2 = folder / "02 - Unknown Track.flac"
    _flac(f1)
    _flac(f2)
    _age_files(folder, 600)

    inspect = _inspect_map(
        {
            f1.name: {"title": "One More Time", "track_number": 1},
            f2.name: {"title": "Nonexistent Track", "track_number": 99},
        }
    )
    with patch("trackseerr.api.routes.library.manual_import.inspect_audio_file", side_effect=inspect):
        res = inbox_mod.run_inbox_import(db)

    assert res.imported_folders == 0
    assert res.review_folders == [str(folder)]
    assert f1.exists() and f2.exists()


def test_files_for_different_albums_go_to_review(db: Database, tmp_path: Path) -> None:
    _, inbox_dir = _seed_library(db, tmp_path)
    folder = inbox_dir / "Mixed"
    f1 = folder / "01 - One More Time.flac"
    f2 = folder / "02 - Daftendirekt.flac"
    _flac(f1)
    _flac(f2)
    _age_files(folder, 600)

    inspect = _inspect_map(
        {
            f1.name: {"album": "Discovery", "title": "One More Time", "track_number": 1},
            f2.name: {"album": "Homework", "title": "Daftendirekt", "track_number": 1},
        }
    )
    with patch("trackseerr.api.routes.library.manual_import.inspect_audio_file", side_effect=inspect):
        res = inbox_mod.run_inbox_import(db)

    assert res.imported_folders == 0
    assert res.review_folders == [str(folder)]


def test_tracks_that_already_have_files_go_to_review(db: Database, tmp_path: Path) -> None:
    music, inbox_dir = _seed_library(db, tmp_path)
    existing = music / "Daft Punk" / "Discovery" / "01 - One More Time.flac"
    _flac(existing)
    db.upsert_library_file(
        LibraryFile(
            id="file-1",
            track_id="trk-1",
            file_path=str(existing),
            relative_path="Daft Punk/Discovery/01 - One More Time.flac",
            codec="FLAC",
        )
    )

    folder = inbox_dir / "Discovery"
    f1 = folder / "01 - One More Time.flac"
    _flac(f1)
    _age_files(folder, 600)

    inspect = _inspect_map({f1.name: {"title": "One More Time", "track_number": 1}})
    with patch("trackseerr.api.routes.library.manual_import.inspect_audio_file", side_effect=inspect):
        res = inbox_mod.run_inbox_import(db)

    assert res.imported_folders == 0
    assert res.review_folders == [str(folder)]
    assert f1.exists()


def test_auto_import_off_sends_everything_to_review(db: Database, tmp_path: Path) -> None:
    _, inbox_dir = _seed_library(db, tmp_path, auto_import=False)
    folder = inbox_dir / "Discovery"
    f1 = folder / "01 - One More Time.flac"
    _flac(f1)
    _age_files(folder, 600)

    res = inbox_mod.run_inbox_import(db)
    assert res.imported_folders == 0
    assert res.review_folders == [str(folder)]


def test_lidarr_mode_skips(db: Database, tmp_path: Path) -> None:
    _seed_library(db, tmp_path)
    db.update_media_management_settings({"library_mode": "lidarr"})
    res = inbox_mod.run_inbox_import(db)
    assert res.summary() == "Skipped: Lidarr manages the library"
    assert res.imported_folders == 0


def test_scan_webhook_starts_run(db: Database, config: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _seed_library(db, tmp_path)
    client = _client(db, config)
    headers = _headers(db, config, admin=True)

    called = {"count": 0}

    def _fake_start(_db: Any, _cfg: Any = None) -> bool:
        called["count"] += 1
        return True

    monkeypatch.setattr("trackseerr.api.routes.inbox.start_inbox_import_async", _fake_start)
    res = client.post("/api/inbox/scan", headers=headers)
    assert res.status_code == 202
    assert res.json() == {"started": True, "message": "Inbox scan started"}
    assert called["count"] == 1


def test_scan_webhook_requires_admin(db: Database, config: Config, tmp_path: Path) -> None:
    _seed_library(db, tmp_path)
    client = _client(db, config)
    headers = _headers(db, config, admin=False)

    res = client.post("/api/inbox/scan", headers=headers)
    assert res.status_code == 403
