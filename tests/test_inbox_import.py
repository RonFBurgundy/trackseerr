"""Tests for the Inbox folder watcher and scan webhook."""

from __future__ import annotations

import os
import struct
import threading
import time
from collections.abc import Generator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from trackseerr import inbox as inbox_mod
from trackseerr.api.app import create_app
from trackseerr.api.dependencies import get_config, get_db
from trackseerr.auth import create_session_token, get_or_create_secret_key
from trackseerr.config import Config
from trackseerr.models import LibraryAlbum, LibraryArtist, LibraryFile, LibraryTrack, MusicRequest, RequestStatus
from trackseerr.storage import Database


def _flac(path: Path) -> None:
    sr = struct.pack(">BBBBBI", 0x0A, 0xC4, 0x42, 0xF0, 0x00, 44100)
    streaminfo = struct.pack(">HH3s3s", 4096, 4096, b"\x00\x00\x00", b"\x00\x00\x00") + sr + b"\x00" * 16
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"fLaC\x80\x00\x00\x22" + streaminfo)


_clock_skew = [0.0]


def _age_files(folder: Path, seconds_ago: int = 600) -> None:
    """Back-date mtimes and move the inbox clock forward (ctime cannot be back-dated)."""
    _clock_skew[0] = float(seconds_ago)
    ts = time.time() - seconds_ago
    for p in folder.rglob("*"):
        if p.is_file():
            os.utime(p, (ts, ts))


@pytest.fixture(autouse=True)
def _reset_inbox_state(monkeypatch: pytest.MonkeyPatch) -> Generator[None, None, None]:
    _clock_skew[0] = 0.0
    monkeypatch.setattr(inbox_mod, "time", SimpleNamespace(time=lambda: time.time() + _clock_skew[0]))
    yield


def _run_settled(db: Database) -> inbox_mod.InboxResult:
    """Run an inbox scan once files are aged past ``SETTLE_SECONDS``."""
    return inbox_mod.run_inbox_import(db)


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
        res = _run_settled(db)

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
        res = _run_settled(db)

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
        res = _run_settled(db)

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
        res = _run_settled(db)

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
        res = _run_settled(db)

    assert res.imported_folders == 0
    assert res.review_folders == [str(folder)]
    assert f1.exists()


def test_auto_import_off_sends_everything_to_review(db: Database, tmp_path: Path) -> None:
    _, inbox_dir = _seed_library(db, tmp_path, auto_import=False)
    folder = inbox_dir / "Discovery"
    f1 = folder / "01 - One More Time.flac"
    _flac(f1)
    _age_files(folder, 600)

    res = _run_settled(db)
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


def _import_one_folder(db: Database, inbox_dir: Path, rel: str = "Discovery") -> tuple[Path, Path]:
    folder = inbox_dir / rel
    f1 = folder / "01 - One More Time.flac"
    _flac(f1)
    _age_files(folder, 600)
    return folder, f1


_ONE_TRACK = {"01 - One More Time.flac": {"title": "One More Time", "track_number": 1}}


def test_read_only_skips(db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, inbox_dir = _seed_library(db, tmp_path)
    folder, f1 = _import_one_folder(db, inbox_dir)
    monkeypatch.setenv("READ_ONLY", "1")
    res = inbox_mod.run_inbox_import(db)
    assert res.skip_reason == "Skipped: read-only mode"
    assert f1.exists()


def test_concurrent_run_is_skipped(db: Database, tmp_path: Path) -> None:
    _seed_library(db, tmp_path)
    assert inbox_mod._run_lock.acquire(blocking=False)
    try:
        assert inbox_mod.get_status()["running"] is True
        res = inbox_mod.run_inbox_import(db)
        assert res.skip_reason == "An inbox scan is already running"
        assert inbox_mod.start_inbox_import_async(db) is False
    finally:
        inbox_mod._run_lock.release()
    assert inbox_mod.get_status()["running"] is False


def test_symlinked_audio_goes_to_review(db: Database, tmp_path: Path) -> None:
    _, inbox_dir = _seed_library(db, tmp_path)
    outside = tmp_path / "elsewhere" / "01 - One More Time.flac"
    _flac(outside)
    folder = inbox_dir / "Discovery"
    folder.mkdir()
    (folder / "01 - One More Time.flac").symlink_to(outside)
    res = inbox_mod.run_inbox_import(db)
    assert res.review_folders == [str(folder)]
    assert res.imported_folders == 0
    assert outside.exists()


@pytest.mark.parametrize("which", ["inside_library", "contains_library"])
def test_overlap_with_library_is_skipped(db: Database, tmp_path: Path, which: str) -> None:
    music, inbox_dir = _seed_library(db, tmp_path)
    if which == "inside_library":
        inside = music / "inbox"
        inside.mkdir()
        db.update_media_management_settings({"inbox_folder_path": str(inside)})
    else:
        db.update_media_management_settings({"inbox_folder_path": str(tmp_path)})
    res = inbox_mod.run_inbox_import(db)
    assert res.skip_reason == "Inbox folder overlaps the library or a download folder; fix it in Settings"


def test_overlap_with_staging_is_skipped(db: Database, tmp_path: Path) -> None:
    _, inbox_dir = _seed_library(db, tmp_path)
    db.update_media_management_settings({"staging_folder_path": str(inbox_dir / "staging")})
    res = inbox_mod.run_inbox_import(db)
    assert res.skip_reason is not None and res.skip_reason.startswith("Inbox folder overlaps")


def test_bug1_settled_folder_imports_on_first_scan(db: Database, tmp_path: Path) -> None:
    _, inbox_dir = _seed_library(db, tmp_path)
    folder, f1 = _import_one_folder(db, inbox_dir)
    inspect = _inspect_map(_ONE_TRACK)
    with patch("trackseerr.api.routes.library.manual_import.inspect_audio_file", side_effect=inspect):
        first = inbox_mod.run_inbox_import(db)
    assert first.waiting_folders == []
    assert first.imported_folders == 1
    assert not f1.exists()
    assert not folder.exists()


def test_bug1_fresh_addition_waits_until_settle_elapsed(db: Database, tmp_path: Path) -> None:
    _, inbox_dir = _seed_library(db, tmp_path)
    folder, _f1 = _import_one_folder(db, inbox_dir)
    _clock_skew[0] = 0.0  # return clock to present before a fresh file lands
    _flac(folder / "02 - Aerodynamic.flac")
    res = inbox_mod.run_inbox_import(db)
    assert res.waiting_folders == [str(folder)]


def test_bug1_settle_seconds_matches_docs_two_minutes(db: Database, tmp_path: Path) -> None:
    assert inbox_mod.SETTLE_SECONDS == 120
    _, inbox_dir = _seed_library(db, tmp_path)
    folder = inbox_dir / "Discovery"
    f1 = folder / "01 - One More Time.flac"
    _flac(f1)
    _age_files(folder, 119)
    waiting = inbox_mod.run_inbox_import(db)
    assert waiting.waiting_folders == [str(folder)]

    _age_files(folder, 121)
    inspect = _inspect_map(_ONE_TRACK)
    with patch("trackseerr.api.routes.library.manual_import.inspect_audio_file", side_effect=inspect):
        imported = inbox_mod.run_inbox_import(db)
    assert imported.imported_folders == 1


def test_bug1_webhook_scan_imports_fresh_rip_immediately(
    db: Database, config: Config, tmp_path: Path
) -> None:
    music, inbox_dir = _seed_library(db, tmp_path)
    folder = inbox_dir / "rips" / "Discovery"
    f1 = folder / "01 - One More Time.flac"
    _flac(f1)  # brand new rip, age = 0s
    inspect = _inspect_map(_ONE_TRACK)
    client = _client(db, config)
    headers = _headers(db, config, admin=True)

    with patch("trackseerr.api.routes.library.manual_import.inspect_audio_file", side_effect=inspect):
        resp = client.post("/api/inbox/scan", headers=headers)
        assert resp.status_code == 202
        assert resp.json()["started"] is True
        deadline = time.monotonic() + 5.0
        while inbox_mod.get_status()["running"] and time.monotonic() < deadline:
            time.sleep(0.02)

    assert not inbox_mod.get_status()["running"]
    assert not f1.exists()
    assert len(list(music.rglob("*.flac"))) == 1


def test_bug2_inbox_import_closes_collecting_album_request_and_clears_collecting(
    db: Database, tmp_path: Path
) -> None:
    _, inbox_dir = _seed_library(db, tmp_path)
    db.upsert_user("admin-1", "admin_user", "admin@example.com", is_admin=True)
    db.create_request(
        MusicRequest(
            id="req-alb",
            user_id="admin-1",
            item_type="album",
            title="Discovery",
            artist="Daft Punk",
            status=RequestStatus.PROCESSING,
            cutoff_met=0,
        )
    )
    db.set_request_catalog("req-alb", status="seeded", track_id=None, album_id="alb-1")
    db.set_request_outcome("req-alb", "collecting", "Getting it myself", schedule=False)
    db.set_album_collecting("alb-1", True)

    # Partial import (only track 1 of 2 monitored tracks): stays processing & collecting
    folder_partial = inbox_dir / "rips" / "Discovery-part1"
    f1 = folder_partial / "01 - One More Time.flac"
    _flac(f1)
    _age_files(folder_partial, 200)
    with patch(
        "trackseerr.api.routes.library.manual_import.inspect_audio_file",
        side_effect=_inspect_map({f1.name: {"title": "One More Time", "track_number": 1}}),
    ):
        res1 = inbox_mod.run_inbox_import(db)
    assert res1.imported_files == 1
    assert db.get_request("req-alb")["status"] == "processing"
    assert db.album_collecting_since("alb-1") is not None

    # Remaining monitored track arrives: closes request to available and clears collecting_since
    folder_rest = inbox_dir / "rips" / "Discovery-part2"
    f2 = folder_rest / "02 - Aerodynamic.flac"
    _flac(f2)
    _age_files(folder_rest, 200)
    with patch(
        "trackseerr.api.routes.library.manual_import.inspect_audio_file",
        side_effect=_inspect_map({f2.name: {"title": "Aerodynamic", "track_number": 2}}),
    ):
        res2 = inbox_mod.run_inbox_import(db)
    assert res2.imported_files == 1
    req = db.get_request("req-alb")
    assert req["status"] == "available"
    assert req["status_reason"] is None
    assert req["current_quality"] == db.get_library_file_for_track("trk-1")["quality_name"]
    assert req["cutoff_met"] == 1
    assert db.album_collecting_since("alb-1") is None


def test_bug2_inbox_import_closes_open_track_request(db: Database, tmp_path: Path) -> None:
    _, inbox_dir = _seed_library(db, tmp_path)
    db.upsert_user("u-1", "user", "u@example.com", is_admin=False)
    db.create_request(
        MusicRequest(
            id="req-trk",
            user_id="u-1",
            item_type="track",
            title="One More Time",
            artist="Daft Punk",
            album="Discovery",
            status=RequestStatus.PROCESSING,
            cutoff_met=0,
        )
    )
    db.set_request_catalog("req-trk", status="seeded", track_id="trk-1", album_id="alb-1")

    folder, _f1 = _import_one_folder(db, inbox_dir)
    with patch("trackseerr.api.routes.library.manual_import.inspect_audio_file", side_effect=_inspect_map(_ONE_TRACK)):
        res = inbox_mod.run_inbox_import(db)
    assert res.imported_files == 1
    req = db.get_request("req-trk")
    assert req["status"] == "available"
    assert req["current_quality"] == db.get_library_file_for_track("trk-1")["quality_name"]
    assert req["cutoff_met"] == 1


def test_two_editions_go_to_review(db: Database, tmp_path: Path) -> None:
    _, inbox_dir = _seed_library(db, tmp_path)
    db.upsert_library_album(LibraryAlbum(id="alb-1b", artist_id="art-1", title="Discovery (Deluxe Edition)", year=2011))
    db.upsert_library_album(LibraryAlbum(id="alb-1c", artist_id="art-1", title="Discovery", year=2011))
    folder, _f1 = _import_one_folder(db, inbox_dir)
    inspect = _inspect_map(_ONE_TRACK)
    with patch("trackseerr.api.routes.library.manual_import.inspect_audio_file", side_effect=inspect):
        res = _run_settled(db)
    assert res.imported_folders == 0
    assert res.review_folders == [str(folder)]


def test_empty_parents_removed_but_not_source_folders(db: Database, tmp_path: Path) -> None:
    _, inbox_dir = _seed_library(db, tmp_path)
    folder, _f1 = _import_one_folder(db, inbox_dir, "rips/Daft Punk/Discovery")
    inspect = _inspect_map(_ONE_TRACK)
    with patch("trackseerr.api.routes.library.manual_import.inspect_audio_file", side_effect=inspect):
        res = _run_settled(db)
    assert res.imported_folders == 1
    assert not folder.exists()
    assert not (inbox_dir / "rips" / "Daft Punk").exists()
    assert (inbox_dir / "rips").is_dir()
    assert inbox_dir.is_dir()


def test_worker_survives_unexpected_error(db: Database) -> None:
    worker = inbox_mod.InboxWorker()
    with patch.object(inbox_mod, "_run_recorded", side_effect=KeyError("boom")):
        assert worker.run_once(db) is False

    calls = threading.Event()

    def _boom(*_a: Any, **_k: Any) -> inbox_mod.InboxResult:
        calls.set()
        raise KeyError("boom")

    with patch.object(inbox_mod, "_run_recorded", side_effect=_boom):
        assert worker.start(db, interval_seconds=0.05, initial_delay=0.0)
        assert calls.wait(5)
        assert worker.is_running()
        worker.stop()
    assert not worker.is_running()


def test_collecting_flag_cleared_after_import(db: Database, tmp_path: Path) -> None:
    _, inbox_dir = _seed_library(db, tmp_path)
    _import_one_folder(db, inbox_dir)
    inspect = _inspect_map(_ONE_TRACK)
    with (
        patch("trackseerr.api.routes.library.manual_import.inspect_audio_file", side_effect=inspect),
        patch.object(db, "clear_collected_albums", return_value=0) as cleared,
    ):
        res = _run_settled(db)
    assert res.imported_folders == 1
    cleared.assert_called_once()


def test_scan_webhook_409_without_inbox(db: Database, config: Config) -> None:
    db.update_media_management_settings({"inbox_folder_path": "", "library_mode": "native"})
    res = _client(db, config).post("/api/inbox/scan", headers=_headers(db, config, admin=True))
    assert res.status_code == 409
    assert res.json()["detail"] == "No inbox folder set. Set one in Settings > Media Management."


def test_overlap_equal_to_download_client_root_is_skipped(db: Database, tmp_path: Path) -> None:
    """Regression (#3): inbox equal to a download client root is skipped at runtime and never moves files."""
    _, inbox_dir = _seed_library(db, tmp_path)
    _folder, audio_file = _import_one_folder(db, inbox_dir)
    fake_client = {
        "id": "dl-1",
        "name": "qBit",
        "driver_type": "qbittorrent",
        "enabled": True,
        "extra_settings": {"remote_path_mappings": [{"remote_path": "/downloads", "local_path": str(inbox_dir)}]},
    }
    with patch.object(db, "list_download_clients", return_value=[fake_client]):
        res = _run_settled(db)
    assert res.skip_reason == "Inbox folder overlaps the library or a download folder; fix it in Settings"
    assert res.imported_folders == 0
    assert audio_file.exists()
