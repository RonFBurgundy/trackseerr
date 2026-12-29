"""Tests for catalog MusicBrainz ID tagging on import."""

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from tests.audio_fixtures import write_flac
from trackseerr.acquisition_import import _catalog_mbid_tags, _fill_text_lookup_mbids
from trackseerr.acquisition_worker import AcquisitionWorker
from trackseerr.clients.mbid_enricher import MbidEnricherClient
from trackseerr.models import (
    ActiveDownload,
    DownloadClientConfig,
    DownloadDriverType,
    DownloadStatus,
    LibraryAlbum,
    LibraryArtist,
    LibraryTrack,
)
from trackseerr.storage import Database


@pytest.fixture
def test_db():
    """Isolated in-memory database."""
    db = Database(":memory:")
    yield db
    db.close()


@pytest.fixture
def workspace_dirs(tmp_path: Path):
    """Isolated downloads staging and music library directories."""
    downloads_dir = tmp_path / "downloads"
    music_dir = tmp_path / "music"
    downloads_dir.mkdir(parents=True, exist_ok=True)
    music_dir.mkdir(parents=True, exist_ok=True)
    return downloads_dir, music_dir


def test_catalog_mbid_tags_uses_album_and_track_ids():
    """Catalog album and track rows produce all three MusicBrainz tag keys."""
    album = {
        "mb_release_id": "rel-123",
        "mb_release_group_id": "rg-456",
    }
    track = {
        "mb_recording_id": "rec-789",
    }

    assert _catalog_mbid_tags(album, track) == {
        "musicbrainz_albumid": "rel-123",
        "musicbrainz_releasegroupid": "rg-456",
        "musicbrainz_trackid": "rec-789",
    }


def test_catalog_mbid_tags_skips_empty_values():
    """Empty/missing IDs and track=None are omitted from the returned dict."""
    album = {
        "mb_release_id": "",
        "mb_release_group_id": None,
    }
    assert _catalog_mbid_tags(album, None) == {}
    assert _catalog_mbid_tags(None, {"mb_recording_id": ""}) == {}
    assert _catalog_mbid_tags({"mb_release_id": "rel-1"}, None) == {
        "musicbrainz_albumid": "rel-1",
    }


def test_import_writes_catalog_ids_over_text_lookup(test_db: Database, workspace_dirs, monkeypatch):
    """Catalog MBIDs take precedence over text lookup results, while missing keys still get filled."""
    downloads_dir, music_dir = workspace_dirs

    settings = test_db.get_media_management_settings()
    settings["root_folder_path"] = str(music_dir)
    settings["library_mode"] = "native"
    settings["staging_folder_path"] = str(downloads_dir)
    settings["enrich_mbids"] = True
    settings["write_audio_tags"] = True
    test_db.update_media_management_settings(settings)

    test_db.upsert_library_artist(
        LibraryArtist(id="art-pf", name="Pink Floyd", monitored=True)
    )
    test_db.upsert_library_album(
        LibraryAlbum(
            id="alb-dsotm",
            artist_id="art-pf",
            title="The Dark Side of the Moon",
            year=1973,
            monitored=True,
            mb_release_id="cat-rel-111",
            mb_release_group_id="cat-rg-222",
        )
    )
    test_db.upsert_library_track(
        LibraryTrack(
            id="trk-time",
            album_id="alb-dsotm",
            artist_id="art-pf",
            title="Time",
            track_number=4,
            disc_number=1,
            monitored=True,
            mb_recording_id="cat-rec-333",
        )
    )

    test_db.create_download_client(
        DownloadClientConfig(
            id="client-qbit-1",
            name="Test Qbit",
            driver_type=DownloadDriverType.QBITTORRENT,
            host_url="http://qbit:8080",
        )
    )

    download_folder = downloads_dir / "Pink_Floyd_Time"
    download_folder.mkdir(parents=True, exist_ok=True)
    audio_file = download_folder / "04_Time.flac"
    write_flac(audio_file)

    test_db.create_active_download(
        ActiveDownload(
            id="dl-pf-time",
            client_id="client-qbit-1",
            title="Pink Floyd - Time [FLAC 24bit]",
            artist="Pink Floyd",
            item_type="track",
            track_id="trk-time",
            album_id="alb-dsotm",
            status=DownloadStatus.COMPLETED.value,
            download_hash="hash-pf-time",
            size_bytes=audio_file.stat().st_size,
        )
    )

    mock_driver = MagicMock()
    mock_driver.get_status.return_value = {
        "status": DownloadStatus.COMPLETED.value,
        "progress": 100.0,
        "size_bytes": audio_file.stat().st_size,
        "source_path": str(audio_file),
    }

    mock_meta = {
        "artist": "Pink Floyd",
        "title": "Time",
        "album": "The Dark Side of the Moon",
        "year": 1973,
        "codec": "FLAC",
        "bitrate": 1411,
        "sample_rate": 96000,
        "bits_per_sample": 24,
        "duration": 425.0,
        "track_number": 4,
        "disc_number": 1,
        "total_discs": 1,
        "total_tracks": 10,
        "file_path": str(audio_file),
    }

    monkeypatch.setattr(
        MbidEnricherClient,
        "lookup_track_mbids",
        MagicMock(
            return_value={
                "musicbrainz_artistid": "lookup-art-999",
                "musicbrainz_albumid": "lookup-rel-999",
                "musicbrainz_releasegroupid": "lookup-rg-999",
                "musicbrainz_trackid": "lookup-rec-999",
            }
        ),
    )

    captured_tags: list[dict[str, Any]] = []

    def _capture_write_tags(path: Path, tags: dict[str, Any], cover_art_bytes: Any = None, **kwargs: Any) -> None:
        captured_tags.append(dict(tags))

    monkeypatch.setattr("trackseerr.acquisition_import.write_audio_tags", _capture_write_tags)

    worker = AcquisitionWorker()
    worker.staging_dir = str(downloads_dir)

    with patch("trackseerr.acquisition_worker.get_acquisition_driver", return_value=mock_driver):
        with patch("trackseerr.acquisition_import.inspect_audio_file", return_value=mock_meta), \
             patch("trackseerr.acquisition_catalog.inspect_audio_file", return_value=mock_meta):
            stats = worker.poll_once(db=test_db, staging_dir=str(downloads_dir))
            assert stats["completed"] == 1
            assert stats["imported"] == 1

    assert len(captured_tags) == 1
    written = captured_tags[0]
    assert written["musicbrainz_albumid"] == "cat-rel-111"
    assert written["musicbrainz_releasegroupid"] == "cat-rg-222"
    assert written["musicbrainz_trackid"] == "cat-rec-333"
    assert written["musicbrainz_artistid"] == "lookup-art-999"


def test_catalog_mbid_tags_includes_album_artist_and_track_credit_mbids():
    """Album artist MBID and credited track artist MBID are included; compilations use VA MBID."""
    from trackseerr.clients.mbid_enricher import VARIOUS_ARTISTS_MBID

    album = {"mb_release_id": "rel-1", "album_type": "Album"}
    artist = {"mbid": "art-mbid-1"}
    assert _catalog_mbid_tags(album, None, album_artist=artist) == {
        "musicbrainz_albumid": "rel-1",
        "musicbrainz_albumartistid": "art-mbid-1",
        "musicbrainz_artistid": "art-mbid-1",
    }

    # Explicit track credit MBID overrides album artist MBID for musicbrainz_artistid
    assert _catalog_mbid_tags(
        album, None, album_artist=artist, track_artist_mbid="credit-mbid-2"
    ) == {
        "musicbrainz_albumid": "rel-1",
        "musicbrainz_albumartistid": "art-mbid-1",
        "musicbrainz_artistid": "credit-mbid-2",
    }

    # Compilation album uses VARIOUS_ARTISTS_MBID for albumartistid and leaves artistid to credit/lookup
    comp = {"mb_release_id": "rel-c", "album_type": "Compilation"}
    assert _catalog_mbid_tags(comp, None, album_artist=artist) == {
        "musicbrainz_albumid": "rel-c",
        "musicbrainz_albumartistid": VARIOUS_ARTISTS_MBID,
    }
    assert _catalog_mbid_tags(
        comp, None, album_artist=artist, track_artist_mbid="perf-mbid-3"
    ) == {
        "musicbrainz_albumid": "rel-c",
        "musicbrainz_albumartistid": VARIOUS_ARTISTS_MBID,
        "musicbrainz_artistid": "perf-mbid-3",
    }


def test_import_writes_album_artist_mbid_and_catalog_total_tracks(
    test_db: Database, workspace_dirs, monkeypatch
):
    """Import writes album artist MBID and catalog total_tracks so Retag sees no diff."""
    downloads_dir, music_dir = workspace_dirs

    settings = test_db.get_media_management_settings()
    settings["root_folder_path"] = str(music_dir)
    settings["library_mode"] = "native"
    settings["staging_folder_path"] = str(downloads_dir)
    settings["enrich_mbids"] = False
    settings["write_audio_tags"] = True
    test_db.update_media_management_settings(settings)

    test_db.upsert_library_artist(
        LibraryArtist(id="art-klab", name="K+Lab", mbid="mbid-klab-111", monitored=True)
    )
    test_db.upsert_library_album(
        LibraryAlbum(
            id="alb-booty",
            artist_id="art-klab",
            title="The Booty Galactic",
            year=2018,
            total_tracks=14,
            monitored=True,
            mb_release_id="rel-booty",
            mb_release_group_id="rg-booty",
        )
    )
    test_db.upsert_library_track(
        LibraryTrack(
            id="trk-cold",
            album_id="alb-booty",
            artist_id="art-klab",
            title="Different Kinda Cold",
            track_number=12,
            disc_number=1,
            monitored=True,
            mb_recording_id="rec-cold",
        )
    )

    test_db.create_download_client(
        DownloadClientConfig(
            id="client-qbit-2",
            name="Test Qbit",
            driver_type=DownloadDriverType.QBITTORRENT,
            host_url="http://qbit:8080",
        )
    )

    download_folder = downloads_dir / "KLab_Cold"
    download_folder.mkdir(parents=True, exist_ok=True)
    audio_file = download_folder / "12_Different_Kinda_Cold.flac"
    write_flac(audio_file)

    test_db.create_active_download(
        ActiveDownload(
            id="dl-klab-cold",
            client_id="client-qbit-2",
            title="K+Lab - Different Kinda Cold [FLAC]",
            artist="K+Lab",
            item_type="track",
            track_id="trk-cold",
            album_id="alb-booty",
            status=DownloadStatus.COMPLETED.value,
            download_hash="hash-klab-cold",
            size_bytes=audio_file.stat().st_size,
        )
    )

    mock_driver = MagicMock()
    mock_driver.get_status.return_value = {
        "status": DownloadStatus.COMPLETED.value,
        "progress": 100.0,
        "size_bytes": audio_file.stat().st_size,
        "source_path": str(audio_file),
    }

    mock_meta = {
        "artist": "K+Lab",
        "title": "Different Kinda Cold",
        "album": "The Booty Galactic",
        "year": 2018,
        "codec": "FLAC",
        "bitrate": 1000,
        "sample_rate": 44100,
        "bits_per_sample": 16,
        "duration": 210.0,
        "track_number": 12,
        "disc_number": 1,
        "total_discs": 1,
        "total_tracks": 1,  # source file had wrong total_tracks
        "file_path": str(audio_file),
    }

    captured_tags: list[dict[str, Any]] = []

    def _capture_write_tags(path: Path, tags: dict[str, Any], cover_art_bytes: Any = None, **kwargs: Any) -> None:
        captured_tags.append(dict(tags))

    monkeypatch.setattr("trackseerr.acquisition_import.write_audio_tags", _capture_write_tags)

    worker = AcquisitionWorker()
    worker.staging_dir = str(downloads_dir)

    with patch("trackseerr.acquisition_worker.get_acquisition_driver", return_value=mock_driver):
        with patch("trackseerr.acquisition_import.inspect_audio_file", return_value=mock_meta), \
             patch("trackseerr.acquisition_catalog.inspect_audio_file", return_value=mock_meta):
            stats = worker.poll_once(db=test_db, staging_dir=str(downloads_dir))
            assert stats["completed"] == 1
            assert stats["imported"] == 1

    assert len(captured_tags) == 1
    written = captured_tags[0]
    assert written["musicbrainz_albumartistid"] == "mbid-klab-111"
    assert written["musicbrainz_artistid"] == "mbid-klab-111"
    assert written["totaltracks"] == 14


def test_text_lookup_release_ids_skipped_for_catalog_album_without_release(
    test_db: Database, workspace_dirs, monkeypatch
):
    """Catalog album with no mb_release_id never gets guessed release IDs from text lookup."""
    downloads_dir, music_dir = workspace_dirs

    settings = test_db.get_media_management_settings()
    settings["root_folder_path"] = str(music_dir)
    settings["library_mode"] = "native"
    settings["staging_folder_path"] = str(downloads_dir)
    settings["enrich_mbids"] = True
    settings["write_audio_tags"] = True
    test_db.update_media_management_settings(settings)

    test_db.upsert_library_artist(
        LibraryArtist(id="art-pf", name="Pink Floyd", monitored=True)
    )
    test_db.upsert_library_album(
        LibraryAlbum(
            id="alb-dsotm",
            artist_id="art-pf",
            title="The Dark Side of the Moon",
            year=1973,
            monitored=True,
            mb_release_id=None,
            mb_release_group_id=None,
        )
    )
    test_db.upsert_library_track(
        LibraryTrack(
            id="trk-time",
            album_id="alb-dsotm",
            artist_id="art-pf",
            title="Time",
            track_number=4,
            disc_number=1,
            monitored=True,
            mb_recording_id=None,
        )
    )

    test_db.create_download_client(
        DownloadClientConfig(
            id="client-qbit-1",
            name="Test Qbit",
            driver_type=DownloadDriverType.QBITTORRENT,
            host_url="http://qbit:8080",
        )
    )

    download_folder = downloads_dir / "Pink_Floyd_Time"
    download_folder.mkdir(parents=True, exist_ok=True)
    audio_file = download_folder / "04_Time.flac"
    write_flac(audio_file)

    test_db.create_active_download(
        ActiveDownload(
            id="dl-pf-time",
            client_id="client-qbit-1",
            title="Pink Floyd - Time [FLAC 24bit]",
            artist="Pink Floyd",
            item_type="track",
            track_id="trk-time",
            album_id="alb-dsotm",
            status=DownloadStatus.COMPLETED.value,
            download_hash="hash-pf-time",
            size_bytes=audio_file.stat().st_size,
        )
    )

    mock_driver = MagicMock()
    mock_driver.get_status.return_value = {
        "status": DownloadStatus.COMPLETED.value,
        "progress": 100.0,
        "size_bytes": audio_file.stat().st_size,
        "source_path": str(audio_file),
    }

    mock_meta = {
        "artist": "Pink Floyd",
        "title": "Time",
        "album": "The Dark Side of the Moon",
        "year": 1973,
        "codec": "FLAC",
        "bitrate": 1411,
        "sample_rate": 96000,
        "bits_per_sample": 24,
        "duration": 425.0,
        "track_number": 4,
        "disc_number": 1,
        "total_discs": 1,
        "total_tracks": 10,
        "file_path": str(audio_file),
    }

    monkeypatch.setattr(
        MbidEnricherClient,
        "lookup_track_mbids",
        MagicMock(
            return_value={
                "musicbrainz_artistid": "lookup-art-999",
                "musicbrainz_albumid": "lookup-rel-999",
                "musicbrainz_releasegroupid": "lookup-rg-999",
                "musicbrainz_trackid": "lookup-rec-999",
            }
        ),
    )

    captured_tags: list[dict[str, Any]] = []

    def _capture_write_tags(path: Path, tags: dict[str, Any], cover_art_bytes: Any = None, **kwargs: Any) -> None:
        captured_tags.append(dict(tags))

    monkeypatch.setattr("trackseerr.acquisition_import.write_audio_tags", _capture_write_tags)

    worker = AcquisitionWorker()
    worker.staging_dir = str(downloads_dir)

    with patch("trackseerr.acquisition_worker.get_acquisition_driver", return_value=mock_driver):
        with patch("trackseerr.acquisition_import.inspect_audio_file", return_value=mock_meta), \
             patch("trackseerr.acquisition_catalog.inspect_audio_file", return_value=mock_meta):
            stats = worker.poll_once(db=test_db, staging_dir=str(downloads_dir))
            assert stats["completed"] == 1
            assert stats["imported"] == 1

    assert len(captured_tags) == 1
    written = captured_tags[0]
    assert not written.get("musicbrainz_albumid")
    assert not written.get("musicbrainz_releasegroupid")
    assert not written.get("musicbrainz_trackid")
    assert written["musicbrainz_artistid"] == "lookup-art-999"


def test_text_lookup_release_ids_kept_without_catalog_album():
    """Without a catalog album, text lookup fills all four MBID keys."""
    tags: dict[str, Any] = {}
    resolved = {
        "musicbrainz_artistid": "art-1",
        "musicbrainz_albumid": "rel-1",
        "musicbrainz_releasegroupid": "rg-1",
        "musicbrainz_trackid": "trk-1",
    }
    _fill_text_lookup_mbids(tags, resolved, catalog_album=False)
    assert tags == resolved


def test_fill_text_lookup_never_overwrites_existing():
    """Existing MBIDs in tags are preserved and not overwritten by text lookup."""
    tags: dict[str, Any] = {"musicbrainz_albumid": "existing-rel"}
    resolved = {
        "musicbrainz_artistid": "art-1",
        "musicbrainz_albumid": "lookup-rel",
        "musicbrainz_releasegroupid": "rg-1",
        "musicbrainz_trackid": "trk-1",
    }
    _fill_text_lookup_mbids(tags, resolved, catalog_album=False)
    assert tags["musicbrainz_albumid"] == "existing-rel"
    assert tags["musicbrainz_artistid"] == "art-1"
    assert tags["musicbrainz_releasegroupid"] == "rg-1"
    assert tags["musicbrainz_trackid"] == "trk-1"


def test_text_lookup_does_not_guess_trackid_for_catalog_album():
    """With catalog_album=True, text lookup fills only musicbrainz_artistid."""
    tags: dict[str, Any] = {}
    resolved = {
        "musicbrainz_artistid": "art-1",
        "musicbrainz_albumid": "rel-1",
        "musicbrainz_releasegroupid": "rg-1",
        "musicbrainz_trackid": "trk-1",
    }
    _fill_text_lookup_mbids(tags, resolved, catalog_album=True)
    assert tags == {"musicbrainz_artistid": "art-1"}


def test_fill_text_lookup_does_not_refill_cleared_keys():
    """Cleared keys (empty string) stay empty and are not refilled by text lookup."""
    tags: dict[str, Any] = {
        "musicbrainz_albumid": "",
        "musicbrainz_releasegroupid": "",
        "musicbrainz_trackid": "",
    }
    resolved = {
        "musicbrainz_artistid": "art-1",
        "musicbrainz_albumid": "rel-1",
        "musicbrainz_releasegroupid": "rg-1",
        "musicbrainz_trackid": "trk-1",
    }
    _fill_text_lookup_mbids(tags, resolved, catalog_album=False)
    assert tags["musicbrainz_artistid"] == "art-1"
    assert tags["musicbrainz_albumid"] == ""
    assert tags["musicbrainz_releasegroupid"] == ""
    assert tags["musicbrainz_trackid"] == ""


def test_catalog_import_clears_source_release_ids_when_catalog_has_none(
    test_db: Database, workspace_dirs, monkeypatch
):
    """Source FLAC release IDs, recording ID, and totaltracks=11 are cleared when catalog album has none."""
    from trackseerr.library import inspect_audio_file, write_audio_tags

    downloads_dir, music_dir = workspace_dirs
    test_db.update_media_management_settings(
        {
            "root_folder_path": str(music_dir),
            "library_mode": "native",
            "staging_folder_path": str(downloads_dir),
            "enrich_mbids": True,
            "write_audio_tags": True,
            "embed_artwork": False,
        }
    )

    test_db.upsert_library_artist(
        LibraryArtist(id="art-ss", name="Stealing Sheep", mbid="cat-art-ss", monitored=True)
    )
    test_db.upsert_library_album(
        LibraryAlbum(
            id="alb-shut-eye",
            artist_id="art-ss",
            title="Shut Eye",
            album_type="single",
            monitored=True,
            mb_release_id=None,
            mb_release_group_id=None,
            total_tracks=None,
        )
    )
    test_db.upsert_library_track(
        LibraryTrack(
            id="trk-shut-eye",
            album_id="alb-shut-eye",
            artist_id="art-ss",
            title="Shut Eye",
            track_number=1,
            disc_number=1,
            monitored=True,
            mb_recording_id=None,
        )
    )
    test_db.create_download_client(
        DownloadClientConfig(
            id="client-qbit-clear",
            name="Test Qbit",
            driver_type=DownloadDriverType.QBITTORRENT,
            host_url="http://qbit:8080",
        )
    )

    download_folder = downloads_dir / "Stealing_Sheep_Shut_Eye"
    download_folder.mkdir(parents=True, exist_ok=True)
    audio_file = download_folder / "01_Shut_Eye.flac"
    write_flac(audio_file)
    assert write_audio_tags(
        audio_file,
        {
            "title": "Shut Eye",
            "artist": "Stealing Sheep",
            "album": "Not Real",
            "tracknumber": 1,
            "totaltracks": 11,
            "musicbrainz_albumid": "src-rel-lp",
            "musicbrainz_releasegroupid": "src-rg-lp",
            "musicbrainz_trackid": "src-rec-lp",
        },
    )

    test_db.create_active_download(
        ActiveDownload(
            id="dl-ss-clear",
            client_id="client-qbit-clear",
            title="Stealing Sheep - Shut Eye",
            artist="Stealing Sheep",
            item_type="track",
            track_id="trk-shut-eye",
            album_id="alb-shut-eye",
            status=DownloadStatus.COMPLETED.value,
            download_hash="hash-ss-clear",
            size_bytes=audio_file.stat().st_size,
        )
    )

    mock_driver = MagicMock()
    mock_driver.get_status.return_value = {
        "status": DownloadStatus.COMPLETED.value,
        "progress": 100.0,
        "size_bytes": audio_file.stat().st_size,
        "source_path": str(audio_file),
    }

    monkeypatch.setattr(
        MbidEnricherClient,
        "lookup_track_mbids",
        MagicMock(
            return_value={
                "musicbrainz_artistid": "lookup-art-1",
                "musicbrainz_albumid": "lookup-rel-1",
                "musicbrainz_releasegroupid": "lookup-rg-1",
                "musicbrainz_trackid": "lookup-rec-1",
            }
        ),
    )

    worker = AcquisitionWorker()
    worker.staging_dir = str(downloads_dir)

    with patch("trackseerr.acquisition_worker.get_acquisition_driver", return_value=mock_driver):
        stats = worker.poll_once(db=test_db, staging_dir=str(downloads_dir))
        assert stats["completed"] == 1
        assert stats["imported"] == 1

    placed = list(music_dir.rglob("*.flac"))
    assert len(placed) == 1
    written_meta = inspect_audio_file(placed[0])
    assert written_meta["musicbrainz_albumid"] is None
    assert written_meta["musicbrainz_releasegroupid"] is None
    assert written_meta["musicbrainz_trackid"] is None
    assert written_meta["total_tracks"] is None


def test_catalog_import_writes_catalog_ids_over_source(
    test_db: Database, workspace_dirs, monkeypatch
):
    """Catalog release IDs, recording ID, and total_tracks overwrite source file tags."""
    from trackseerr.library import inspect_audio_file, write_audio_tags

    downloads_dir, music_dir = workspace_dirs
    test_db.update_media_management_settings(
        {
            "root_folder_path": str(music_dir),
            "library_mode": "native",
            "staging_folder_path": str(downloads_dir),
            "enrich_mbids": False,
            "write_audio_tags": True,
            "embed_artwork": False,
        }
    )

    test_db.upsert_library_artist(
        LibraryArtist(id="art-ss2", name="Stealing Sheep", mbid="cat-art-ss2", monitored=True)
    )
    test_db.upsert_library_album(
        LibraryAlbum(
            id="alb-shut-eye2",
            artist_id="art-ss2",
            title="Shut Eye",
            album_type="single",
            monitored=True,
            mb_release_id="cat-rel-single",
            mb_release_group_id="cat-rg-single",
            total_tracks=2,
        )
    )
    test_db.upsert_library_track(
        LibraryTrack(
            id="trk-shut-eye2",
            album_id="alb-shut-eye2",
            artist_id="art-ss2",
            title="Shut Eye",
            track_number=1,
            disc_number=1,
            monitored=True,
            mb_recording_id="cat-rec-single",
        )
    )
    test_db.create_download_client(
        DownloadClientConfig(
            id="client-qbit-cat",
            name="Test Qbit",
            driver_type=DownloadDriverType.QBITTORRENT,
            host_url="http://qbit:8080",
        )
    )

    download_folder = downloads_dir / "Stealing_Sheep_Shut_Eye_Cat"
    download_folder.mkdir(parents=True, exist_ok=True)
    audio_file = download_folder / "01_Shut_Eye.flac"
    write_flac(audio_file)
    assert write_audio_tags(
        audio_file,
        {
            "title": "Shut Eye",
            "artist": "Stealing Sheep",
            "album": "Shut Eye",
            "tracknumber": 1,
            "totaltracks": 11,
            "musicbrainz_albumid": "src-rel-lp",
            "musicbrainz_releasegroupid": "src-rg-lp",
            "musicbrainz_trackid": "src-rec-lp",
        },
    )

    test_db.create_active_download(
        ActiveDownload(
            id="dl-ss-cat",
            client_id="client-qbit-cat",
            title="Stealing Sheep - Shut Eye",
            artist="Stealing Sheep",
            item_type="track",
            track_id="trk-shut-eye2",
            album_id="alb-shut-eye2",
            status=DownloadStatus.COMPLETED.value,
            download_hash="hash-ss-cat",
            size_bytes=audio_file.stat().st_size,
        )
    )

    mock_driver = MagicMock()
    mock_driver.get_status.return_value = {
        "status": DownloadStatus.COMPLETED.value,
        "progress": 100.0,
        "size_bytes": audio_file.stat().st_size,
        "source_path": str(audio_file),
    }

    worker = AcquisitionWorker()
    worker.staging_dir = str(downloads_dir)

    with patch("trackseerr.acquisition_worker.get_acquisition_driver", return_value=mock_driver):
        stats = worker.poll_once(db=test_db, staging_dir=str(downloads_dir))
        assert stats["completed"] == 1
        assert stats["imported"] == 1

    placed = list(music_dir.rglob("*.flac"))
    assert len(placed) == 1
    written_meta = inspect_audio_file(placed[0])
    assert written_meta["musicbrainz_albumid"] == "cat-rel-single"
    assert written_meta["musicbrainz_releasegroupid"] == "cat-rg-single"
    assert written_meta["musicbrainz_trackid"] == "cat-rec-single"
    assert written_meta["total_tracks"] == 2


@pytest.mark.parametrize("fmt", ["flac", "mp3", "m4a"])
def test_write_audio_tags_deletes_release_ids_and_totaltracks_on_empty_string(
    tmp_path: Path, fmt: str
):
    """FLAC, MP3 (ID3), and M4A each delete albumid, releasegroupid, trackid, and totaltracks on ''."""
    import shutil
    import subprocess
    from trackseerr.library import inspect_audio_file, write_audio_tags

    path = tmp_path / f"sample.{fmt}"
    if fmt == "flac":
        write_flac(path)
    elif fmt == "mp3":
        path.write_bytes((b"\xff\xfb\x90\x00" + b"\x00" * 413) * 2)
    else:
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            pytest.skip("ffmpeg not available to build m4a fixture")
        subprocess.run(
            [ffmpeg, "-y", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono", "-t", "0.1", "-c:a", "aac", str(path)],
            check=True,
        )

    assert write_audio_tags(
        path,
        {
            "title": "Shut Eye",
            "artist": "Stealing Sheep",
            "album": "Shut Eye",
            "tracknumber": 1,
            "totaltracks": 11,
            "musicbrainz_albumid": "src-rel",
            "musicbrainz_releasegroupid": "src-rg",
            "musicbrainz_trackid": "src-rec",
        },
    )
    seeded = inspect_audio_file(path)
    assert seeded["musicbrainz_albumid"] == "src-rel"
    assert seeded["musicbrainz_releasegroupid"] == "src-rg"
    assert seeded["musicbrainz_trackid"] == "src-rec"
    assert seeded["total_tracks"] == 11

    assert write_audio_tags(
        path,
        {
            "totaltracks": "",
            "musicbrainz_albumid": "",
            "musicbrainz_releasegroupid": "",
            "musicbrainz_trackid": "",
        },
    )
    cleared = inspect_audio_file(path)
    assert cleared["musicbrainz_albumid"] is None
    assert cleared["musicbrainz_releasegroupid"] is None
    assert cleared["musicbrainz_trackid"] is None
    assert cleared["total_tracks"] is None
    assert cleared["track_number"] == 1


@pytest.mark.parametrize("fmt", ["flac", "m4a", "ogg"])
def test_empty_artist_id_deletes_tag_flac_m4a_ogg(tmp_path: Path, fmt: str) -> None:
    import shutil
    import subprocess
    from trackseerr.library import inspect_audio_file, write_audio_tags

    path = tmp_path / f"artist_clear.{fmt}"
    if fmt == "flac":
        write_flac(path)
    else:
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            pytest.skip(f"ffmpeg not available to build {fmt} fixture")
        codec = "aac" if fmt == "m4a" else "libvorbis"
        subprocess.run(
            [ffmpeg, "-y", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono", "-t", "0.1", "-c:a", codec, str(path)],
            check=True,
        )

    assert write_audio_tags(
        path,
        {
            "title": "Shut Eye",
            "artist": "Stealing Sheep",
            "album": "Shut Eye",
            "musicbrainz_artistid": "art-mbid-1",
            "musicbrainz_albumartistid": "aart-mbid-1",
        },
    )
    seeded = inspect_audio_file(path)
    assert seeded["musicbrainz_artistid"] == "art-mbid-1"
    assert seeded["musicbrainz_albumartistid"] == "aart-mbid-1"

    assert write_audio_tags(
        path,
        {
            "musicbrainz_artistid": "",
            "musicbrainz_albumartistid": "",
        },
    )
    cleared = inspect_audio_file(path)
    assert cleared["musicbrainz_artistid"] is None
    assert cleared["musicbrainz_albumartistid"] is None


def _seed_unlinked_shut_eye_import(
    test_db: Database,
    downloads_dir: Path,
    music_dir: Path,
    *,
    source_album: str,
    suffix: str,
) -> Path:
    from trackseerr.library import write_audio_tags

    test_db.update_media_management_settings(
        {
            "root_folder_path": str(music_dir),
            "library_mode": "native",
            "staging_folder_path": str(downloads_dir),
            "enrich_mbids": False,
            "write_audio_tags": True,
            "embed_artwork": False,
        }
    )
    test_db.upsert_library_artist(
        LibraryArtist(id=f"art-ss-{suffix}", name="Stealing Sheep", mbid="cat-art-ss", monitored=True)
    )
    test_db.upsert_library_album(
        LibraryAlbum(
            id=f"alb-se-{suffix}",
            artist_id=f"art-ss-{suffix}",
            title="Shut Eye",
            album_type="single",
            monitored=True,
            mb_release_id=None,
            mb_release_group_id=None,
            total_tracks=None,
        )
    )
    test_db.upsert_library_track(
        LibraryTrack(
            id=f"trk-se-{suffix}",
            album_id=f"alb-se-{suffix}",
            artist_id=f"art-ss-{suffix}",
            title="Shut Eye",
            track_number=1,
            disc_number=1,
            monitored=True,
            mb_recording_id=None,
        )
    )
    test_db.create_download_client(
        DownloadClientConfig(
            id=f"client-qbit-{suffix}",
            name="Test Qbit",
            driver_type=DownloadDriverType.QBITTORRENT,
            host_url="http://qbit:8080",
        )
    )

    download_folder = downloads_dir / f"Stealing_Sheep_{suffix}"
    download_folder.mkdir(parents=True, exist_ok=True)
    audio_file = download_folder / "01_Shut_Eye.flac"
    write_flac(audio_file)
    assert write_audio_tags(
        audio_file,
        {
            "title": "Shut Eye",
            "artist": "Stealing Sheep",
            "album": source_album,
            "tracknumber": 1,
            "totaltracks": 11,
            "musicbrainz_albumid": "src-rel-id",
            "musicbrainz_releasegroupid": "src-rg-id",
            "musicbrainz_trackid": "src-rec-id",
        },
    )
    test_db.create_active_download(
        ActiveDownload(
            id=f"dl-ss-{suffix}",
            client_id=f"client-qbit-{suffix}",
            title="Stealing Sheep - Shut Eye",
            artist="Stealing Sheep",
            item_type="track",
            track_id=f"trk-se-{suffix}",
            album_id=f"alb-se-{suffix}",
            status=DownloadStatus.COMPLETED.value,
            download_hash=f"hash-ss-{suffix}",
            size_bytes=audio_file.stat().st_size,
        )
    )
    return audio_file


def test_same_album_import_keeps_source_totaltracks_and_ids(test_db: Database, workspace_dirs):
    """A same-album import keeps source totaltracks and MBIDs when the catalog album has none."""
    from trackseerr.library import inspect_audio_file

    downloads_dir, music_dir = workspace_dirs
    audio_file = _seed_unlinked_shut_eye_import(
        test_db, downloads_dir, music_dir, source_album="Shut Eye", suffix="same"
    )
    mock_driver = MagicMock()
    mock_driver.get_status.return_value = {
        "status": DownloadStatus.COMPLETED.value,
        "progress": 100.0,
        "size_bytes": audio_file.stat().st_size,
        "source_path": str(audio_file),
    }

    worker = AcquisitionWorker()
    worker.staging_dir = str(downloads_dir)
    with patch("trackseerr.acquisition_worker.get_acquisition_driver", return_value=mock_driver):
        stats = worker.poll_once(db=test_db, staging_dir=str(downloads_dir))
        assert stats["imported"] == 1

    placed = list(music_dir.rglob("*.flac"))
    assert len(placed) == 1
    written_meta = inspect_audio_file(placed[0])
    assert written_meta["total_tracks"] == 11
    assert written_meta["musicbrainz_albumid"] == "src-rel-id"
    assert written_meta["musicbrainz_releasegroupid"] == "src-rg-id"
    assert written_meta["musicbrainz_trackid"] == "src-rec-id"


def test_different_album_import_clears_source_ids(test_db: Database, workspace_dirs):
    """A different-album import clears source totaltracks and MBIDs when the catalog album has none."""
    from trackseerr.library import inspect_audio_file

    downloads_dir, music_dir = workspace_dirs
    audio_file = _seed_unlinked_shut_eye_import(
        test_db, downloads_dir, music_dir, source_album="Not Real", suffix="diff"
    )
    mock_driver = MagicMock()
    mock_driver.get_status.return_value = {
        "status": DownloadStatus.COMPLETED.value,
        "progress": 100.0,
        "size_bytes": audio_file.stat().st_size,
        "source_path": str(audio_file),
    }

    worker = AcquisitionWorker()
    worker.staging_dir = str(downloads_dir)
    with patch("trackseerr.acquisition_worker.get_acquisition_driver", return_value=mock_driver):
        stats = worker.poll_once(db=test_db, staging_dir=str(downloads_dir))
        assert stats["imported"] == 1

    placed = list(music_dir.rglob("*.flac"))
    assert len(placed) == 1
    written_meta = inspect_audio_file(placed[0])
    assert written_meta["total_tracks"] is None
    assert written_meta["musicbrainz_albumid"] is None
    assert written_meta["musicbrainz_releasegroupid"] is None
    assert written_meta["musicbrainz_trackid"] is None
