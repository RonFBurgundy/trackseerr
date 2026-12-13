"""Regression tests for duplicate-download settlement loop guards."""
from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from trackseerr.acquisition_coordinator import acquisition_coordinator
from trackseerr.acquisition_import import (
    NOT_BETTER_DISCARD_MESSAGE,
    _ImportJob,
    _PollContext,
)
from trackseerr.acquisition_worker import AcquisitionWorker
from trackseerr.backlog_worker import WantedBacklogWorker, _SweepCollect
from trackseerr.models import (
    ActiveDownload,
    DownloadClientConfig,
    DownloadDriverType,
    DownloadStatus,
    LibraryAlbum,
    LibraryArtist,
    LibraryFile,
    LibraryTrack,
    MusicRequest,
    QualityProfile,
    QualityProfileItem,
    RequestStatus,
)
from trackseerr.storage import Database


@pytest.fixture
def db(tmp_path: Path):
    """Isolated SQLite database per test."""
    d = Database(str(tmp_path / "dup_guards.db"))
    yield d
    d.close()


def _init_env(db: Database, tmp_path: Path) -> tuple[Path, Path]:
    music, staging = tmp_path / "music", tmp_path / "staging"
    music.mkdir(exist_ok=True)
    staging.mkdir(exist_ok=True)
    db.upsert_user("u1", "tester", "tester@example.com", is_admin=True)
    db.update_media_management_settings(
        {
            "root_folder_path": str(music),
            "staging_folder_path": str(staging),
            "library_mode": "native",
            "enrich_mbids": False,
            "write_audio_tags": False,
            "seed_complete_action": "remove",
            "standard_track_format": "{Album Title} ({Release Year})/{track:00} - {Track Title}",
        }
    )
    db.create_download_client(
        DownloadClientConfig(
            id="c1",
            name="Slskd",
            driver_type=DownloadDriverType.SLSKD,
            host_url="http://slskd:5030",
        )
    )
    db.upsert_quality_profile(
        QualityProfile(
            id="qp-lossless",
            name="Lossless",
            cutoff="FLAC 16bit",
            items=[
                QualityProfileItem(quality="FLAC 16bit", allowed=True, weight=900),
                QualityProfileItem(quality="MP3 320", allowed=True, weight=500),
            ],
            is_default=True,
        )
    )
    return music, staging


def _make_ctx(db: Database) -> _PollContext:
    return _PollContext(
        media_settings=db.get_media_management_settings(),
        write_tags=False,
        embed_art=False,
        save_cover=False,
        plex_client=None,
        lidarr_mode=False,
    )


def test_below_cutoff_upgrade_not_better_keeps_request_available_when_unlinked(
    db: Database, tmp_path: Path
) -> None:
    """Unlinked request with below-cutoff owned MP3 320 stays/returns AVAILABLE (cutoff_met=0) on not-better discard."""
    music, staging = _init_env(db, tmp_path)
    db.upsert_library_artist(LibraryArtist(id="art-1", name="Artist One", path=str(music / "Artist One")))
    db.upsert_library_album(
        LibraryAlbum(id="alb-1", artist_id="art-1", title="Album One", year=2020, album_type="Album")
    )
    db.upsert_library_track(
        LibraryTrack(
            id="trk-owned",
            album_id="alb-1",
            artist_id="art-1",
            title="Midnight Drive",
            track_number=1,
            disc_number=1,
            duration_seconds=210.0,
            monitored=True,
        )
    )
    owned_path = music / "Artist One" / "Album One (2020)" / "01 - Midnight Drive.mp3"
    owned_path.parent.mkdir(parents=True, exist_ok=True)
    owned_path.write_bytes(b"mp3-owned")
    db.upsert_library_file(
        LibraryFile(
            id="file-owned",
            track_id="trk-owned",
            file_path=str(owned_path),
            relative_path=str(owned_path.relative_to(music)),
            codec="MP3",
            bitrate=320,
            quality_name="MP3 320",
            size_bytes=owned_path.stat().st_size,
            cutoff_met=False,
        )
    )

    # Open request with catalog_track_id=None that regressed to processing
    db.create_request(
        MusicRequest(
            id="req-unlinked",
            user_id="u1",
            item_type="track",
            title="Midnight Drive",
            artist="Artist One",
            status=RequestStatus.PROCESSING,
            quality_profile_id="qp-lossless",
        )
    )
    db.update_request_quality("req-unlinked", current_quality="MP3 320", cutoff_met=0)

    db.create_active_download(
        ActiveDownload(
            id="dl-unlinked",
            client_id="c1",
            title="Artist One - Midnight Drive [MP3 320]",
            artist="Artist One",
            item_type="track",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="hash-unlinked",
            request_id="req-unlinked",
            track_id=None,
        )
    )
    dl_row = db.get_active_download("dl-unlinked")
    assert dl_row is not None

    staged = staging / "dl-unlinked" / "01 - Midnight Drive.mp3"
    staged.parent.mkdir(parents=True, exist_ok=True)
    staged.write_bytes(b"mp3-new")

    worker = AcquisitionWorker()
    matched = db.get_library_track("trk-owned")
    assert matched is not None
    req_row = db.get_request("req-unlinked")
    job = _ImportJob(
        download_id="dl-unlinked",
        item=dl_row,
        client_id="c1",
        client_config={},
        driver=MagicMock(),
        driver_type=DownloadDriverType.SLSKD.value,
        target_lookup="hash-unlinked",
        status_dict={"status": DownloadStatus.COMPLETED.value, "source_path": str(staged.parent)},
        import_mode="move",
        req=req_row,
    )
    meta = {
        "title": "Midnight Drive",
        "artist": "Artist One",
        "codec": "MP3",
        "bitrate": 320,
    }

    blocked = worker._existing_file_blocks_placement(db, job, staged, meta, matched)
    assert blocked is True
    assert job.duplicate_not_upgrade is True

    worker._settle_duplicate(db, _make_ctx(db), job)

    updated_req = db.get_request("req-unlinked")
    assert updated_req is not None
    assert updated_req["status"] == RequestStatus.AVAILABLE.value
    assert updated_req["cutoff_met"] == 0
    assert updated_req["current_quality"] == "MP3 320"

    dl_after = db.get_active_download("dl-unlinked")
    assert dl_after is not None
    assert dl_after["error_message"] == NOT_BETTER_DISCARD_MESSAGE

    blocklist = db.list_blocklist()
    assert len(blocklist) == 1
    assert blocklist[0]["reason"] == NOT_BETTER_DISCARD_MESSAGE
    assert not blocklist[0]["reason"].startswith("Already own this file's song as ")


def test_below_cutoff_upgrade_not_better_when_different_edition_unfiled_track(
    db: Database, tmp_path: Path
) -> None:
    """When item['track_id'] points to an unfiled edition row, _owned_upgrade_match marks not-better duplicate."""
    music, staging = _init_env(db, tmp_path)
    db.upsert_library_artist(LibraryArtist(id="art-ed", name="Edition Artist", path=str(music / "Edition Artist")))
    db.upsert_library_album(
        LibraryAlbum(id="alb-ed1", artist_id="art-ed", title="Standard", year=2020, album_type="Album")
    )
    db.upsert_library_album(
        LibraryAlbum(id="alb-ed2", artist_id="art-ed", title="Deluxe", year=2021, album_type="Album")
    )
    db.upsert_library_track(
        LibraryTrack(
            id="trk-unfiled",
            album_id="alb-ed1",
            artist_id="art-ed",
            title="Neon Lights",
            track_number=1,
            disc_number=1,
            duration_seconds=200.0,
            monitored=True,
        )
    )
    db.upsert_library_track(
        LibraryTrack(
            id="trk-owned-ed2",
            album_id="alb-ed2",
            artist_id="art-ed",
            title="Neon Lights",
            track_number=1,
            disc_number=1,
            duration_seconds=200.0,
            monitored=True,
        )
    )
    owned_path = music / "Edition Artist" / "Deluxe (2021)" / "01 - Neon Lights.mp3"
    owned_path.parent.mkdir(parents=True, exist_ok=True)
    owned_path.write_bytes(b"mp3-owned")
    db.upsert_library_file(
        LibraryFile(
            id="file-owned-ed2",
            track_id="trk-owned-ed2",
            file_path=str(owned_path),
            relative_path=str(owned_path.relative_to(music)),
            codec="MP3",
            bitrate=320,
            quality_name="MP3 320",
            size_bytes=owned_path.stat().st_size,
            cutoff_met=False,
        )
    )
    db.create_request(
        MusicRequest(
            id="req-ed",
            user_id="u1",
            item_type="track",
            title="Neon Lights",
            artist="Edition Artist",
            status=RequestStatus.PROCESSING,
            quality_profile_id="qp-lossless",
        )
    )
    db.set_request_catalog("req-ed", status="seeded", track_id="trk-unfiled", album_id="alb-ed1")
    db.update_request_quality("req-ed", current_quality="MP3 320", cutoff_met=0)
    db.create_active_download(
        ActiveDownload(
            id="dl-ed",
            client_id="c1",
            title="Edition Artist - Neon Lights [MP3 320]",
            artist="Edition Artist",
            item_type="track",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="hash-ed",
            request_id="req-ed",
            track_id="trk-unfiled",
        )
    )
    dl_row = db.get_active_download("dl-ed")
    assert dl_row is not None
    staged = staging / "dl-ed" / "01 - Neon Lights.mp3"
    staged.parent.mkdir(parents=True, exist_ok=True)
    staged.write_bytes(b"mp3-dup")

    worker = AcquisitionWorker()
    ctx = _make_ctx(db)
    job = _ImportJob(
        download_id="dl-ed",
        item=dl_row,
        client_id="c1",
        client_config={},
        driver=MagicMock(),
        driver_type=DownloadDriverType.SLSKD.value,
        target_lookup="hash-ed",
        status_dict={"status": DownloadStatus.COMPLETED.value, "source_path": str(staged.parent)},
        import_mode="move",
        req=db.get_request("req-ed"),
    )
    owned = {
        "id": "trk-owned-ed2",
        "title": "Neon Lights",
        "album_id": "alb-ed2",
        "duration_seconds": 200.0,
        "cutoff_met": False,
    }
    meta = {
        "title": "Neon Lights",
        "artist": "Edition Artist",
        "album": "Deluxe",
        "codec": "MP3",
        "bitrate": 320,
    }

    matched_trk, blocked = worker._owned_upgrade_match(
        db, ctx, job, staged, meta, owned, "Neon Lights", 200.0
    )
    assert matched_trk is None
    assert blocked is True
    assert job.duplicate_not_upgrade is True

    worker._settle_duplicate(db, ctx, job)
    req_after = db.get_request("req-ed")
    assert req_after is not None
    assert req_after["status"] == RequestStatus.AVAILABLE.value
    assert req_after["cutoff_met"] == 0


def test_backlog_upgrade_grab_does_not_regress_available_to_processing(
    db: Database, tmp_path: Path
) -> None:
    """Grabbing an upgrade (min_score is not None) must not regress an AVAILABLE request to PROCESSING."""
    _init_env(db, tmp_path)
    db.create_request(
        MusicRequest(
            id="req-upg",
            user_id="u1",
            item_type="track",
            title="Midnight Drive",
            artist="Artist One",
            status=RequestStatus.AVAILABLE,
            quality_profile_id="qp-lossless",
        )
    )
    db.update_request_quality("req-upg", current_quality="MP3 320", cutoff_met=0)

    worker = WantedBacklogWorker()
    worker.pace_delay = 0
    stats = {"items_checked": 0, "items_grabbed": 0, "errors": 0}
    item = (
        "Artist One",
        "Midnight Drive",
        None,
        "track",
        "req-upg",
        None,
        "qp-lossless",
        100,
        None,
        None,
    )
    with patch.object(acquisition_coordinator, "search_and_grab", return_value={"success": True}):
        worker._search_sweep_item(db, item, stats)

    req_after = db.get_request("req-upg")
    assert req_after is not None
    assert req_after["status"] == RequestStatus.AVAILABLE.value
    assert req_after["cutoff_met"] == 0
    assert stats["items_grabbed"] == 1

    # Sanity: non-upgrade grab (min_score=None) on pending request still transitions to PROCESSING
    db.create_request(
        MusicRequest(
            id="req-new",
            user_id="u1",
            item_type="track",
            title="Fresh Song",
            artist="Artist One",
            status=RequestStatus.PENDING,
            quality_profile_id="qp-lossless",
        )
    )
    new_item = (
        "Artist One",
        "Fresh Song",
        None,
        "track",
        "req-new",
        None,
        "qp-lossless",
        None,
        None,
        None,
    )
    with patch.object(acquisition_coordinator, "search_and_grab", return_value={"success": True}):
        worker._search_sweep_item(db, new_item, stats)
    req_new_after = db.get_request("req-new")
    assert req_new_after is not None
    assert req_new_after["status"] == RequestStatus.PROCESSING.value


def test_repeated_unsatisfied_duplicate_discard_pauses_request_after_three(
    db: Database, tmp_path: Path
) -> None:
    """Three unsatisfied duplicate discards for the same owned track pause the request with duplicate_mismatch."""
    music, staging = _init_env(db, tmp_path)
    db.upsert_library_artist(LibraryArtist(id="art-kw", name="Kanye West", path=str(music / "Kanye West")))
    db.upsert_library_album(
        LibraryAlbum(id="alb-kw", artist_id="art-kw", title="Late Registration", year=2005, album_type="Album")
    )
    db.upsert_library_track(
        LibraryTrack(
            id="trk-1",
            album_id="alb-kw",
            artist_id="art-kw",
            title="Intro – Roll Call",
            track_number=1,
            disc_number=1,
            duration_seconds=90.0,
            monitored=True,
        )
    )
    owned_path = music / "Kanye West" / "Late Registration (2005)" / "01 - Intro - Roll Call.flac"
    owned_path.parent.mkdir(parents=True, exist_ok=True)
    owned_path.write_bytes(b"flac-owned")
    db.upsert_library_file(
        LibraryFile(
            id="file-kw-1",
            track_id="trk-1",
            file_path=str(owned_path),
            relative_path=str(owned_path.relative_to(music)),
            codec="FLAC",
            bits_per_sample=16,
            sample_rate=44100,
            quality_name="FLAC 16bit",
            size_bytes=owned_path.stat().st_size,
            cutoff_met=True,
        )
    )
    db.create_request(
        MusicRequest(
            id="req-1",
            user_id="u1",
            item_type="track",
            title="Intro",
            artist="Kanye West",
            status=RequestStatus.PROCESSING,
            quality_profile_id="qp-lossless",
        )
    )

    worker = AcquisitionWorker()
    ctx = _make_ctx(db)

    for attempt in range(1, 4):
        dl_id = f"dl-dup-{attempt}"
        db.create_active_download(
            ActiveDownload(
                id=dl_id,
                client_id="c1",
                title=f"Kanye West - Intro peer {attempt} [FLAC]",
                artist="Kanye West",
                item_type="track",
                status=DownloadStatus.DOWNLOADING.value,
                download_hash=f"hash-dup-{attempt}",
                request_id="req-1",
                track_id=None,
            )
        )
        dl_row = db.get_active_download(dl_id)
        assert dl_row is not None
        staged = staging / dl_id / "01 - Intro - Roll Call.flac"
        staged.parent.mkdir(parents=True, exist_ok=True)
        staged.write_bytes(b"dup-file")

        job = _ImportJob(
            download_id=dl_id,
            item=dl_row,
            client_id="c1",
            client_config={},
            driver=MagicMock(),
            driver_type=DownloadDriverType.SLSKD.value,
            target_lookup=f"hash-dup-{attempt}",
            status_dict={"status": DownloadStatus.COMPLETED.value, "source_path": str(staged.parent)},
            import_mode="move",
            req=db.get_request("req-1"),
            duplicate_files=[str(staged)],
            duplicate_owned_track_id="trk-1",
            duplicate_owned_title="Intro – Roll Call",
        )
        worker._settle_duplicate(db, ctx, job)

        req_now = db.get_request("req-1")
        assert req_now is not None
        if attempt < 3:
            assert req_now.get("status_reason") is None
        else:
            assert req_now.get("status_reason") == "duplicate_mismatch"
            assert "Intro – Roll Call" in str(req_now.get("status_message") or "")

    backlog = WantedBacklogWorker()
    backlog.pace_delay = 0
    sweep_ctx = _SweepCollect(db=db, stats={"errors": 0})
    unfulfilled = backlog._collect_unfulfilled_requests(sweep_ctx)
    assert all(r.get("id") != "req-1" for r in unfulfilled)


def test_clear_parked_download_sets_cutoff_met_when_satisfied(
    db: Database, tmp_path: Path
) -> None:
    """_clear_parked_download updates current_quality and cutoff_met=1 and emits an imported event."""
    music, staging = _init_env(db, tmp_path)
    db.upsert_library_artist(LibraryArtist(id="art-p", name="Parked Artist", path=str(music / "Parked Artist")))
    db.upsert_library_album(
        LibraryAlbum(id="alb-p", artist_id="art-p", title="Parked Album", year=2022, album_type="Album")
    )
    db.upsert_library_track(
        LibraryTrack(
            id="trk-p",
            album_id="alb-p",
            artist_id="art-p",
            title="Crystal Clear",
            track_number=1,
            disc_number=1,
            duration_seconds=240.0,
            monitored=True,
        )
    )
    owned_path = music / "Parked Artist" / "Parked Album (2022)" / "01 - Crystal Clear.flac"
    owned_path.parent.mkdir(parents=True, exist_ok=True)
    owned_path.write_bytes(b"flac-cutoff-met")
    db.upsert_library_file(
        LibraryFile(
            id="file-p",
            track_id="trk-p",
            file_path=str(owned_path),
            relative_path=str(owned_path.relative_to(music)),
            codec="FLAC",
            bits_per_sample=16,
            sample_rate=44100,
            quality_name="FLAC 16bit",
            size_bytes=owned_path.stat().st_size,
            cutoff_met=True,
        )
    )
    db.create_request(
        MusicRequest(
            id="req-parked",
            user_id="u1",
            item_type="track",
            title="Crystal Clear",
            artist="Parked Artist",
            status=RequestStatus.PROCESSING,
            quality_profile_id="qp-lossless",
        )
    )
    db.update_request_quality("req-parked", current_quality="MP3 320", cutoff_met=0)

    db.create_active_download(
        ActiveDownload(
            id="dl-parked",
            client_id="c1",
            title="Parked Artist - Crystal Clear [FLAC]",
            artist="Parked Artist",
            item_type="track",
            status=DownloadStatus.WARNING.value,
            download_hash="hash-parked",
            request_id="req-parked",
            track_id=None,
        )
    )
    dl_row = db.get_active_download("dl-parked")
    assert dl_row is not None

    staged = staging / "dl-parked" / "01 - Crystal Clear.flac"
    staged.parent.mkdir(parents=True, exist_ok=True)
    staged.write_bytes(b"parked-dup")

    worker = AcquisitionWorker()
    with patch("trackseerr.acquisition_worker.get_acquisition_driver", return_value=MagicMock()):
        worker._clear_parked_download(
            db,
            dl_row,
            [str(staged)],
            driver_type=DownloadDriverType.SLSKD.value,
            import_mode="move",
            satisfied=True,
        )

    req_after = db.get_request("req-parked")
    assert req_after is not None
    assert req_after["status"] == RequestStatus.AVAILABLE.value
    assert req_after["cutoff_met"] == 1
    assert req_after["current_quality"] == "FLAC 16bit"
    assert all(r.get("id") != "req-parked" for r in db.get_cutoff_unmet_requests())

    rows = db.conn.execute(
        "SELECT event, message FROM item_events WHERE request_id = ?",
        ("req-parked",),
    ).fetchall()
    assert any(r["event"] == "imported" for r in rows)


def test_is_download_satisfied_checks_approved_track_alias(
    db: Database, tmp_path: Path
) -> None:
    """_is_download_satisfied resolves approved track_aliases to a cutoff-met owned track."""
    music, _ = _init_env(db, tmp_path)
    db.upsert_library_artist(LibraryArtist(id="art-al", name="Kanye West", path=str(music / "Kanye West")))
    db.upsert_library_album(
        LibraryAlbum(id="alb-al", artist_id="art-al", title="Late Registration", year=2005, album_type="Album")
    )
    db.upsert_library_track(
        LibraryTrack(
            id="trk-al",
            album_id="alb-al",
            artist_id="art-al",
            title="Intro – Roll Call",
            track_number=1,
            disc_number=1,
            duration_seconds=90.0,
            monitored=True,
        )
    )
    owned_path = music / "Kanye West" / "Late Registration (2005)" / "01 - Intro - Roll Call.flac"
    owned_path.parent.mkdir(parents=True, exist_ok=True)
    owned_path.write_bytes(b"flac-owned")
    db.upsert_library_file(
        LibraryFile(
            id="file-al",
            track_id="trk-al",
            file_path=str(owned_path),
            relative_path=str(owned_path.relative_to(music)),
            codec="FLAC",
            bits_per_sample=16,
            sample_rate=44100,
            quality_name="FLAC 16bit",
            size_bytes=owned_path.stat().st_size,
            cutoff_met=True,
        )
    )
    db.upsert_track_alias(
        source_title="Intro",
        source_artist="Kanye West",
        kind="alias",
        status="approved",
        target_title="Intro – Roll Call",
        target_artist="Kanye West",
    )
    db.create_request(
        MusicRequest(
            id="req-al",
            user_id="u1",
            item_type="track",
            title="Intro",
            artist="Kanye West",
            status=RequestStatus.PROCESSING,
            quality_profile_id="qp-lossless",
        )
    )
    db.create_active_download(
        ActiveDownload(
            id="dl-al",
            client_id="c1",
            title="Kanye West - Intro [FLAC]",
            artist="Kanye West",
            item_type="track",
            status=DownloadStatus.WARNING.value,
            download_hash="hash-al",
            request_id="req-al",
            track_id=None,
        )
    )
    dl_row = db.get_active_download("dl-al")
    assert dl_row is not None

    worker = AcquisitionWorker()
    assert worker._is_download_satisfied(db, dl_row) is True
