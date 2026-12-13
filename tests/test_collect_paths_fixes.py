"""Fixes found auditing the 'getting it myself' paths: Grab now trigger, user-facing status, filter buckets,
the per-track collecting lookup and the v126 backfill order."""

from collections.abc import Generator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from trackseerr import pending_worker
from trackseerr.api.routes.discovery import annotate_item_statuses
from trackseerr.artist_profile import shape_for_requester
from trackseerr.item_history import TRIGGER_MANUAL, TRIGGER_SYSTEM, GrabTrigger
from trackseerr.library_availability import get_item_availability
from trackseerr.library_paging import _ALBUM_STATUS_CLAUSES, _ARTIST_STATUS_CLAUSES, _TRACK_STATUS_CLAUSES
from trackseerr.storage import Database

ARTIST = "Radiohead"
ALBUM = "OK Computer"


@pytest.fixture
def db(tmp_path: Path) -> Generator[Database, None, None]:
    database = Database(str(tmp_path / "collect-fixes.db"))
    (tmp_path / "music").mkdir(exist_ok=True)
    database.update_media_management_settings({"root_folder_path": str(tmp_path / "music"), "library_mode": "native"})
    try:
        yield database
    finally:
        database.close()


def _seed(db: Database, *, album_id: str = "alb-1", collecting: bool = True, monitored: bool = True, files: bool = False) -> None:
    db.upsert_library_artist({"id": "art-1", "name": ARTIST, "monitored": True})
    db.upsert_library_album(
        {"id": album_id, "artist_id": "art-1", "title": ALBUM, "year": 1997, "monitored": monitored, "total_tracks": 2}
    )
    for n in (1, 2):
        db.upsert_library_track(
            {"id": f"{album_id}-t{n}", "album_id": album_id, "artist_id": "art-1", "title": f"Song {n}", "track_number": n}
        )
        if files:
            db.upsert_library_file(
                {"id": f"{album_id}-f{n}", "track_id": f"{album_id}-t{n}", "file_path": f"/m/{album_id}{n}.flac"}
            )
    if collecting:
        db.conn.execute("UPDATE library_albums SET collecting_since = '2025-01-01 00:00:00' WHERE id = ?", (album_id,))
        db.conn.commit()


# 1. Grab now uses the manual trigger -------------------------------------------------------------------------

def test_grab_pending_trigger_override_replaces_stored_trigger(db: Database) -> None:
    _seed(db, collecting=False)
    db.upsert_pending_release(
        {
            "item_key": "track:alb-1-t1",
            "item_type": "track",
            "artist_name": ARTIST,
            "title": "Song 1",
            "track_id": "alb-1-t1",
            "album_id": "alb-1",
            "payload": {
                "candidate": {"download_id": "dl-1", "title": "Song 1", "artist": ARTIST},
                "trigger": GrabTrigger(TRIGGER_SYSTEM).to_dict(),
            },
            "added_at": "2026-01-01T00:00:00Z",
            "release_at": "2026-01-01T00:00:00Z",
        }
    )
    row = db.list_pending_releases()[0]
    manual = GrabTrigger(TRIGGER_MANUAL, label="admin", actor_user_id="u1")
    with patch.object(pending_worker.acquisition_coordinator, "grab_candidate", return_value={"success": True}) as grab:
        pending_worker.grab_pending(db, row, trigger_override=manual)
    assert grab.call_args.kwargs["trigger"] == manual


def test_grab_pending_without_override_replays_stored_trigger(db: Database) -> None:
    _seed(db, collecting=False)
    stored = GrabTrigger(TRIGGER_SYSTEM)
    db.upsert_pending_release(
        {
            "item_key": "track:alb-1-t1",
            "item_type": "track",
            "artist_name": ARTIST,
            "title": "Song 1",
            "track_id": "alb-1-t1",
            "album_id": "alb-1",
            "payload": {"candidate": {"download_id": "dl-1", "title": "Song 1", "artist": ARTIST}, "trigger": stored.to_dict()},
            "added_at": "2026-01-01T00:00:00Z",
            "release_at": "2026-01-01T00:00:00Z",
        }
    )
    row = db.list_pending_releases()[0]
    with patch.object(pending_worker.acquisition_coordinator, "grab_candidate", return_value={"success": True}) as grab:
        pending_worker.grab_pending(db, row)
    assert grab.call_args.kwargs["trigger"] == stored


# 2. Non-admins never see "collecting" ------------------------------------------------------------------------

def _album_item() -> dict[str, Any]:
    return {"type": "album", "id": "x", "title": ALBUM, "artist": ARTIST}


def test_annotate_shows_collecting_to_admin_only(db: Database) -> None:
    _seed(db)
    admin = {"id": "a1", "role": "admin", "is_admin": True}
    user = {"id": "u2", "role": "user", "is_admin": False}
    assert annotate_item_statuses([_album_item()], db, user=admin)[0]["status"] == "collecting"
    assert annotate_item_statuses([_album_item()], db, user=user)[0]["status"] == "monitored"


def test_requester_profile_maps_collecting_to_monitored() -> None:
    profile = {
        "artist": {"name": ARTIST},
        "top_tracks": [{"title": "a", "status": "collecting"}],
        "discography": {"albums": [{"title": ALBUM, "status": "collecting"}], "library_only": []},
    }
    shaped = shape_for_requester(profile)
    assert shaped["discography"]["albums"][0]["status"] == "monitored"
    assert shaped["top_tracks"][0]["status"] == "monitored"


# 3. Filter buckets match the light ---------------------------------------------------------------------------

def _ids(db: Database, sql: str) -> set[str]:
    return {str(r[0]) for r in db.conn.execute(sql).fetchall()}


def test_collecting_buckets_need_monitored_album_with_missing_track(db: Database) -> None:
    _seed(db, album_id="alb-1")  # collecting, monitored, missing tracks
    _seed(db, album_id="alb-2", files=True)  # collecting but fully owned
    _seed(db, album_id="alb-3", monitored=False)  # collecting flag on an unmonitored album
    albums = _ids(db, f"SELECT al.id FROM library_albums al WHERE {_ALBUM_STATUS_CLAUSES['collecting']}")
    assert albums == {"alb-1"}
    tracks = _ids(db, f"SELECT t.id FROM library_tracks t WHERE {_TRACK_STATUS_CLAUSES['collecting']}")
    assert tracks == {"alb-1-t1", "alb-1-t2"}
    artists = _ids(db, f"SELECT a.id FROM library_artists a WHERE {_ARTIST_STATUS_CLAUSES['collecting']}")
    assert artists == {"art-1"}


def test_artist_collecting_bucket_empty_when_collecting_album_complete(db: Database) -> None:
    _seed(db, album_id="alb-2", files=True)
    artists = _ids(db, f"SELECT a.id FROM library_artists a WHERE {_ARTIST_STATUS_CLAUSES['collecting']}")
    assert artists == set()


# 4. No per-track collecting lookup ---------------------------------------------------------------------------

def test_foreign_track_availability_does_not_look_up_album_per_track(db: Database) -> None:
    _seed(db, album_id="alb-1")
    _seed(db, album_id="alb-2", collecting=False)
    db.conn.execute("UPDATE library_tracks SET foreign_track_id = 'ft-1'")
    db.conn.commit()
    with patch.object(Database, "album_collecting_since", side_effect=AssertionError("per-track lookup")):
        avail = get_item_availability(db, artist_name=ARTIST, track_title="Song 1", foreign_id="ft-1")
    assert avail is not None
    assert avail["collecting"] in (True, False)


def test_foreign_track_availability_still_reports_collecting(db: Database) -> None:
    _seed(db, album_id="alb-1")
    db.conn.execute("UPDATE library_tracks SET foreign_track_id = 'ft-1'")
    db.conn.commit()
    assert get_item_availability(db, artist_name=ARTIST, track_title="Song 1", foreign_id="ft-1")["collecting"] is True


# 6. v126 backfill takes the latest manual import -------------------------------------------------------------

def test_backfill_uses_latest_manual_import_per_track(db: Database) -> None:
    _seed(db, collecting=False, files=True)
    for ref in ("rip:old", "purchase:qobuz"):
        db.conn.execute(
            "INSERT INTO item_events (event, track_id, \"trigger\", trigger_ref) "
            "VALUES ('imported', 'alb-1-t1', 'manual_import', ?)",
            (ref,),
        )
    db.conn.commit()
    cur = db.conn.cursor()
    db._migration_v126(cur)
    db._migration_v126(cur)
    db.conn.commit()
    row = db.conn.execute(
        "SELECT source, source_store FROM library_files WHERE track_id = 'alb-1-t1'"
    ).fetchone()
    assert tuple(row) == ("purchase", "qobuz")


# 7. Inconsistency #6: collecting_since cleared after manual import, download import, and library scan ----------


def _write_test_flac(path: Path) -> None:
    import struct

    sr = struct.pack(">BBBBBI", 0x0A, 0xC4, 0x42, 0xF0, 0x00, 44100)
    streaminfo = struct.pack(">HH3s3s", 4096, 4096, b"\x00\x00\x00", b"\x00\x00\x00") + sr + b"\x00" * 16
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"fLaC\x80\x00\x00\x22" + streaminfo)


def test_inconsistency6_manual_import_clears_collecting_immediately(db: Database, tmp_path: Path) -> None:
    from trackseerr.api.routes.library.manual_import import commit_manual_import
    from trackseerr.api.routes.library.models import ManualImportCommitRequest, ManualImportItem

    _seed(db, collecting=True)
    staging = tmp_path / "staging"
    staging.mkdir(exist_ok=True)
    db.update_media_management_settings(
        {"staging_folder_path": str(staging), "enrich_mbids": False, "write_audio_tags": False}
    )
    f1, f2 = staging / "1.flac", staging / "2.flac"
    _write_test_flac(f1)
    _write_test_flac(f2)

    body = ManualImportCommitRequest(
        items=[
            ManualImportItem(source_path=str(f1), artist_id="art-1", album_id="alb-1", track_id="alb-1-t1", mode="move", write_tags=False),
            ManualImportItem(source_path=str(f2), artist_id="art-1", album_id="alb-1", track_id="alb-1-t2", mode="move", write_tags=False),
        ]
    )
    with patch(
        "trackseerr.api.routes.library.manual_import.inspect_audio_file",
        return_value={"title": "Song", "codec": "FLAC", "file_path": "x"},
    ):
        commit_manual_import(body, db, None, {"id": "admin-1", "username": "admin"})
    assert db.album_collecting_since("alb-1") is None


def test_inconsistency6_download_import_clears_collecting_immediately(db: Database, tmp_path: Path) -> None:
    from unittest.mock import MagicMock
    from trackseerr.acquisition_worker import AcquisitionWorker
    from trackseerr.models import ActiveDownload, DownloadClientConfig, DownloadDriverType, DownloadStatus

    _seed(db, collecting=True)
    staging = tmp_path / "staging"
    dl_dir = staging / "Radiohead.OK.Computer"
    _write_test_flac(dl_dir / "01.flac")
    _write_test_flac(dl_dir / "02.flac")
    db.update_media_management_settings(
        {"staging_folder_path": str(staging), "enrich_mbids": False, "write_audio_tags": False}
    )
    db.create_download_client(
        DownloadClientConfig(id="c1", name="C", driver_type=DownloadDriverType.SLSKD, host_url="http://slskd:5030")
    )
    db.create_active_download(
        ActiveDownload(
            id="dl-1",
            client_id="c1",
            title="Radiohead - OK Computer FLAC",
            artist=ARTIST,
            item_type="album",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="h1",
            album_id="alb-1",
        )
    )
    driver = MagicMock()
    driver.get_status.return_value = {
        "status": DownloadStatus.COMPLETED.value,
        "progress": 100.0,
        "size_bytes": 1,
        "speed_bps": 0,
        "eta_seconds": 0,
        "source_path": str(dl_dir),
        "error_message": None,
    }

    def inspect(path: Path) -> dict[str, Any]:
        num = 1 if Path(path).name == "01.flac" else 2
        return {
            "artist": ARTIST,
            "album": ALBUM,
            "title": f"Song {num}",
            "track_number": num,
            "disc_number": 1,
            "codec": "FLAC",
            "bits_per_sample": 16,
            "bitrate": 900,
            "sample_rate": 44100,
            "extension": ".flac",
            "file_path": str(path),
        }

    with (
        patch("trackseerr.acquisition_worker.get_acquisition_driver", return_value=driver),
        patch("trackseerr.acquisition_import.inspect_audio_file", side_effect=inspect),
        patch("trackseerr.acquisition_catalog.inspect_audio_file", side_effect=inspect),
        patch("trackseerr.track_matching.fingerprint_and_lookup", return_value={"status": "no_result", "matches": []}),
    ):
        stats = AcquisitionWorker().poll_once(db=db, staging_dir=str(staging))
    assert stats["imported"] == 1
    assert db.album_collecting_since("alb-1") is None


def test_inconsistency6_library_scanner_clears_collecting_immediately(db: Database, tmp_path: Path) -> None:
    from trackseerr.library_scanner import LibraryScanner

    _seed(db, collecting=True)
    music = tmp_path / "music"
    album_dir = music / ARTIST / ALBUM
    f1 = album_dir / "01 - Song 1.flac"
    f2 = album_dir / "02 - Song 2.flac"
    _write_test_flac(f1)
    _write_test_flac(f2)

    def inspect(path: Path) -> dict[str, Any]:
        num = 1 if Path(path).name.startswith("01") else 2
        return {
            "artist": ARTIST,
            "album": ALBUM,
            "title": f"Song {num}",
            "track_number": num,
            "disc_number": 1,
            "codec": "FLAC",
            "bits_per_sample": 16,
            "bitrate": 900,
            "sample_rate": 44100,
            "extension": ".flac",
            "file_path": str(path),
        }

    with patch("trackseerr.library_scanner.inspect_audio_file", side_effect=inspect):
        res = LibraryScanner().scan(db, root_folder=str(music))
    assert res["status"] == "completed"
    assert db.album_collecting_since("alb-1") is None
