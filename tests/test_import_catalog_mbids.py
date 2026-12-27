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
    assert "musicbrainz_albumid" not in written
    assert "musicbrainz_releasegroupid" not in written
    assert written["musicbrainz_artistid"] == "lookup-art-999"
    assert written["musicbrainz_trackid"] == "lookup-rec-999"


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
