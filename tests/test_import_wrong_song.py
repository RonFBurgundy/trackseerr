"""Tests for AcoustID wrong-song rejection and acoustid_id tag writing during import."""
from __future__ import annotations

import logging
import struct
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from trackseerr import track_matching as tm
from trackseerr.acquisition_worker import AcquisitionWorker
from trackseerr.library import FingerprintUnavailable
from trackseerr.models import (
    ActiveDownload,
    DownloadClientConfig,
    DownloadDriverType,
    DownloadStatus,
    LibraryAlbum,
    LibraryArtist,
    LibraryTrack,
    MusicRequest,
    RequestStatus,
)
from trackseerr.storage import Database
from trackseerr.track_matching import FINGERPRINT_MIN_SCORE, fingerprint_verdict

ACOUSTID_1 = "9b2a1c3d-4e5f-6789-abcd-0123456789ef"
ACOUSTID_2 = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
REC_1 = "11111111-1111-1111-1111-111111111111"
REC_2 = "22222222-2222-2222-2222-222222222222"


def _flac(path: Path) -> None:
    sr = struct.pack(">BBBBBI", 0x0A, 0xC4, 0x42, 0xF0, 0x00, 44100)
    streaminfo = struct.pack(">HH3s3s", 4096, 4096, b"\x00\x00\x00", b"\x00\x00\x00") + sr + b"\x00" * 16
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"fLaC\x80\x00\x00\x22" + streaminfo)


@pytest.fixture(autouse=True)
def _clear_lookup_cache() -> None:
    with tm._LOOKUP_CACHE_LOCK:
        tm._LOOKUP_CACHE.clear()


@pytest.fixture
def db(tmp_path: Path):
    d = Database(str(tmp_path / "import_wrong_song.db"))
    yield d
    d.close()


def _init_env(
    db: Database,
    tmp_path: Path,
    *,
    import_fingerprint: str = "all",
    api_key: str | None = "test-acoustid-key",
    write_audio_tags: bool = False,
) -> tuple[Path, Path]:
    music, staging = tmp_path / "music", tmp_path / "staging"
    music.mkdir(exist_ok=True)
    staging.mkdir(exist_ok=True)
    db.upsert_user("u1", "user", "u@example.com", is_admin=True)
    db.update_media_management_settings(
        {
            "root_folder_path": str(music),
            "staging_folder_path": str(staging),
            "library_mode": "native",
            "enrich_mbids": False,
            "write_audio_tags": write_audio_tags,
            "import_fingerprint": import_fingerprint,
            "acoustid_api_key": api_key,
        }
    )
    db.create_download_client(
        DownloadClientConfig(
            id="c1",
            name="C",
            driver_type=DownloadDriverType.SLSKD,
            host_url="http://slskd:5030",
        )
    )
    return music, staging


def _run_worker(
    db: Database,
    dl: Path,
    staging: Path,
    metas: dict[str, dict[str, Any]],
    *,
    artist: str = "Artist",
    album: str = "Album",
    fp_side_effect: Any = None,
    fp_return_value: dict[str, Any] | None = None,
) -> tuple[dict[str, int], MagicMock]:
    driver = MagicMock()
    driver.get_status.return_value = {
        "status": DownloadStatus.COMPLETED.value,
        "progress": 100.0,
        "size_bytes": 1,
        "speed_bps": 0,
        "eta_seconds": 0,
        "source_path": str(dl),
        "error_message": None,
    }

    def inspect(path: Path) -> dict[str, Any]:
        base = {
            "artist": artist,
            "album": album,
            "disc_number": 1,
            "codec": "FLAC",
            "bits_per_sample": 16,
            "bitrate": 900,
            "sample_rate": 44100,
            "extension": ".flac",
        }
        return {**base, **metas.get(Path(path).name, {})}

    fp_kwargs: dict[str, Any] = (
        {"side_effect": fp_side_effect}
        if fp_side_effect is not None
        else {"return_value": fp_return_value or {"status": "no_result", "matches": []}}
    )
    fp_mock = MagicMock(**fp_kwargs)
    with patch("trackseerr.acquisition_worker.get_acquisition_driver", return_value=driver), \
         patch("trackseerr.activity_service.get_acquisition_driver", return_value=driver), \
         patch("trackseerr.acquisition_import.inspect_audio_file", side_effect=inspect), \
         patch("trackseerr.acquisition_catalog.inspect_audio_file", side_effect=inspect), \
         patch("trackseerr.acquisition_worker.inspect_audio_file", side_effect=inspect), \
         patch("trackseerr.acquisition_import.add_wanted_song_from_musicbrainz", return_value=False), \
         patch("trackseerr.track_matching.fingerprint_and_lookup", fp_mock):
        stats = AcquisitionWorker().poll_once(db=db, staging_dir=str(staging))
    return stats, fp_mock


class _InlineThread:
    """Runs Thread target synchronously on start() so background retry assertions are deterministic."""

    def __init__(self, target=None, daemon: bool = False, name: str | None = None) -> None:
        self._target = target
        self.daemon = daemon
        self.name = name

    def start(self) -> None:
        if self._target is not None:
            self._target()


# ------------------------------------------------------------------ fingerprint_verdict unit tests


def test_fingerprint_wrong_song_none_when_recording_matches(tmp_path: Path) -> None:
    audio = tmp_path / "song.flac"
    _flac(audio)
    track = {"id": "t1", "title": "Expected Title", "mb_recording_id": REC_1}
    settings = {"import_fingerprint": "all", "acoustid_api_key": "k"}
    fp_result = {
        "status": "ok",
        "matches": [
            {
                "acoustid_id": ACOUSTID_1,
                "recording_id": REC_1,
                "title": "Totally Different Name",
                "artist": "Artist",
                "score": 0.96,
            }
        ],
    }
    with patch("trackseerr.track_matching.fingerprint_and_lookup", return_value=fp_result):
        verdict = fingerprint_verdict(audio, settings, track)
    assert verdict == {"wrong_song": None, "acoustid_id": ACOUSTID_1}


def test_fingerprint_wrong_song_none_for_other_version_same_title(tmp_path: Path) -> None:
    audio = tmp_path / "song.flac"
    _flac(audio)
    track = {"id": "t1", "title": "Song", "mb_recording_id": REC_1}
    settings = {"import_fingerprint": "all", "acoustid_api_key": "k"}
    fp_result = {
        "status": "ok",
        "matches": [
            {
                "acoustid_id": ACOUSTID_2,
                "recording_id": REC_2,
                "title": "Song (Remastered)",
                "artist": "Artist",
                "score": 0.93,
            }
        ],
    }
    with patch("trackseerr.track_matching.fingerprint_and_lookup", return_value=fp_result):
        verdict = fingerprint_verdict(audio, settings, track)
    assert verdict == {"wrong_song": None, "acoustid_id": ACOUSTID_2}


def test_fingerprint_same_artist_prefix_title_accepted(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    audio = tmp_path / "steamroller.flac"
    _flac(audio)
    track = {"id": "t1", "title": "Steamroller Blues - 2019 Remaster", "duration_seconds": 288.0}
    settings = {"import_fingerprint": "all", "acoustid_api_key": "k"}
    fp_result = {
        "status": "ok",
        "matches": [
            {
                "acoustid_id": ACOUSTID_1,
                "recording_id": REC_1,
                "title": "Steamroller",
                "artist": "James Taylor",
                "score": 0.95,
            }
        ],
    }
    with caplog.at_level(logging.INFO, logger="trackseerr.track_matching"), \
         patch("trackseerr.track_matching.fingerprint_and_lookup", return_value=fp_result):
        verdict = fingerprint_verdict(audio, settings, track, artist_name="James Taylor", file_duration=286.0)
    assert verdict == {"wrong_song": None, "acoustid_id": ACOUSTID_1}
    assert "Fingerprint title differs but same artist and related title; accepting" in caplog.text


def test_fingerprint_same_artist_parenthetical_title_accepted(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    audio = tmp_path / "rockstar.flac"
    _flac(audio)
    track = {"id": "t1", "title": "Rock Star (Olympia)", "duration_seconds": 162.0}
    settings = {"import_fingerprint": "all", "acoustid_api_key": "k"}
    fp_result = {
        "status": "ok",
        "matches": [
            {
                "acoustid_id": ACOUSTID_1,
                "recording_id": REC_1,
                "title": "Rock Star",
                "artist": "Hole",
                "score": 0.95,
            }
        ],
    }
    with caplog.at_level(logging.INFO, logger="trackseerr.track_matching"), \
         patch("trackseerr.track_matching.fingerprint_and_lookup", return_value=fp_result):
        verdict = fingerprint_verdict(audio, settings, track, artist_name="Hole", file_duration=162.0)
    assert verdict == {"wrong_song": None, "acoustid_id": ACOUSTID_1}
    assert "Fingerprint title differs but same artist and related title; accepting" in caplog.text


def test_fingerprint_same_artist_unrelated_title_rejected(tmp_path: Path) -> None:
    audio = tmp_path / "celebrity.flac"
    _flac(audio)
    track = {"id": "t1", "title": "Rock Star"}
    settings = {"import_fingerprint": "all", "acoustid_api_key": "k"}
    fp_result = {
        "status": "ok",
        "matches": [
            {
                "acoustid_id": ACOUSTID_2,
                "recording_id": REC_2,
                "title": "Celebrity Skin",
                "artist": "Hole",
                "score": 0.94,
            }
        ],
    }
    with patch("trackseerr.track_matching.fingerprint_and_lookup", return_value=fp_result):
        verdict = fingerprint_verdict(audio, settings, track, artist_name="Hole")
    assert verdict == {
        "wrong_song": {
            "title": "Celebrity Skin",
            "artist": "Hole",
            "score": 0.94,
            "recording_id": REC_2,
        },
        "acoustid_id": None,
    }


def test_fingerprint_other_artist_prefix_title_rejected(tmp_path: Path) -> None:
    audio = tmp_path / "other.flac"
    _flac(audio)
    track = {"id": "t1", "title": "Steamroller Blues - 2019 Remaster"}
    settings = {"import_fingerprint": "all", "acoustid_api_key": "k"}
    fp_result = {
        "status": "ok",
        "matches": [
            {
                "acoustid_id": ACOUSTID_2,
                "recording_id": REC_2,
                "title": "Steamroller",
                "artist": "Other Artist",
                "score": 0.95,
            }
        ],
    }
    with patch("trackseerr.track_matching.fingerprint_and_lookup", return_value=fp_result):
        verdict = fingerprint_verdict(audio, settings, track, artist_name="James Taylor")
    assert verdict == {
        "wrong_song": {
            "title": "Steamroller",
            "artist": "Other Artist",
            "score": 0.95,
            "recording_id": REC_2,
        },
        "acoustid_id": None,
    }


def test_fingerprint_wrong_song_flags_different_song(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    audio = tmp_path / "wrong.flac"
    _flac(audio)
    track = {"id": "t1", "title": "Wanted Song", "mb_recording_id": REC_1}
    settings = {"import_fingerprint": "all", "acoustid_api_key": "k"}
    fp_result = {
        "status": "ok",
        "matches": [
            {
                "acoustid_id": ACOUSTID_2,
                "recording_id": REC_2,
                "title": "Completely Other Song",
                "artist": "Other Artist",
                "score": 0.94,
            }
        ],
    }
    with caplog.at_level(logging.INFO, logger="trackseerr.track_matching"), \
         patch("trackseerr.track_matching.fingerprint_and_lookup", return_value=fp_result):
        verdict = fingerprint_verdict(audio, settings, track)
    assert verdict == {
        "wrong_song": {
            "title": "Completely Other Song",
            "artist": "Other Artist",
            "score": 0.94,
            "recording_id": REC_2,
        },
        "acoustid_id": None,
    }
    assert "Import match for wrong.flac rejected by fingerprint: audio is Completely Other Song" in caplog.text


def test_fingerprint_wrong_song_none_below_min_score(tmp_path: Path) -> None:
    audio = tmp_path / "low.flac"
    _flac(audio)
    track = {"id": "t1", "title": "Wanted Song", "mb_recording_id": REC_1}
    settings = {"import_fingerprint": "all", "acoustid_api_key": "k"}
    fp_result = {
        "status": "ok",
        "matches": [
            {
                "acoustid_id": ACOUSTID_2,
                "recording_id": REC_2,
                "title": "Completely Other Song",
                "artist": "Other Artist",
                "score": FINGERPRINT_MIN_SCORE - 0.01,
            }
        ],
    }
    with patch("trackseerr.track_matching.fingerprint_and_lookup", return_value=fp_result):
        assert fingerprint_verdict(audio, settings, track) is None


def test_fingerprint_wrong_song_none_without_api_key(tmp_path: Path) -> None:
    audio = tmp_path / "nokey.flac"
    _flac(audio)
    track = {"id": "t1", "title": "Wanted Song", "mb_recording_id": REC_1}
    with patch("trackseerr.track_matching.fingerprint_and_lookup") as fp_mock:
        assert fingerprint_verdict(audio, {"import_fingerprint": "all", "acoustid_api_key": ""}, track) is None
        assert fingerprint_verdict(audio, {"import_fingerprint": "all", "acoustid_api_key": None}, track) is None
    fp_mock.assert_not_called()


def test_fingerprint_wrong_song_none_when_mode_unsure(tmp_path: Path) -> None:
    audio = tmp_path / "unsure.flac"
    _flac(audio)
    track = {"id": "t1", "title": "Wanted Song", "mb_recording_id": REC_1}
    with patch("trackseerr.track_matching.fingerprint_and_lookup") as fp_mock:
        assert fingerprint_verdict(audio, {"import_fingerprint": "unsure", "acoustid_api_key": "k"}, track) is None
    fp_mock.assert_not_called()


def test_fingerprint_wrong_song_none_when_unavailable_or_no_track(tmp_path: Path) -> None:
    audio = tmp_path / "unavail.flac"
    _flac(audio)
    settings = {"import_fingerprint": "all", "acoustid_api_key": "k"}
    with patch("trackseerr.track_matching.fingerprint_and_lookup") as fp_mock:
        assert fingerprint_verdict(audio, settings, None) is None
    fp_mock.assert_not_called()

    track = {"id": "t1", "title": "Wanted Song", "mb_recording_id": REC_1}
    with patch("trackseerr.track_matching.fingerprint_and_lookup", side_effect=FingerprintUnavailable("missing")):
        assert fingerprint_verdict(audio, settings, track) is None


# ------------------------------------------------------------------ worker integration tests


def test_track_request_wrong_song_is_blocklisted_and_retried(db: Database, tmp_path: Path) -> None:
    music, staging = _init_env(db, tmp_path)
    db.upsert_library_artist(LibraryArtist(id="art-1", name="Artist", path=str(music / "Artist")))
    db.upsert_library_album(LibraryAlbum(id="alb-1", artist_id="art-1", title="Album", year=2020))
    db.upsert_library_track(
        LibraryTrack(
            id="trk-1",
            album_id="alb-1",
            artist_id="art-1",
            title="Wanted Song",
            duration_seconds=200.0,
            track_number=1,
            disc_number=1,
            mb_recording_id=REC_1,
            monitored=True,
        )
    )
    db.create_request(
        MusicRequest(
            id="req-1",
            user_id="u1",
            item_type="track",
            title="Wanted Song",
            artist="Artist",
            album="Album",
            status=RequestStatus.APPROVED,
        )
    )
    db.set_request_catalog("req-1", status="seeded", album_id="alb-1", track_id="trk-1")
    db.create_active_download(
        ActiveDownload(
            id="dl-1",
            client_id="c1",
            request_id="req-1",
            title="Artist - Wanted Song [FLAC]",
            artist="Artist",
            item_type="track",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="h1",
            album_id="alb-1",
            track_id="trk-1",
        )
    )

    dl = staging / "Artist - Wanted Song [FLAC]"
    _flac(dl / "01 - Wanted Song.flac")

    mock_retry = MagicMock()
    fp_result = {
        "status": "ok",
        "matches": [
            {
                "acoustid_id": ACOUSTID_2,
                "recording_id": REC_2,
                "title": "Actually Another Song",
                "artist": "Someone Else",
                "score": 0.95,
            }
        ],
    }

    with patch("trackseerr.acquisition_import.threading.Thread", _InlineThread), \
         patch("trackseerr.acquisition_import.activity_service.native_retry_queue_item", mock_retry):
        stats, _ = _run_worker(
            db,
            dl,
            staging,
            {"01 - Wanted Song.flac": {"title": "Wanted Song", "track_number": 1, "duration": 200.0}},
            fp_return_value=fp_result,
        )

    assert stats["imported"] == 0
    assert db.get_library_file_for_track("trk-1") is None
    assert not any(music.rglob("*.flac"))

    row = db.get_active_download("dl-1")
    assert row is not None
    assert row["status"] == DownloadStatus.WARNING.value
    assert (row.get("error_message") or "").startswith("Wrong song")

    events, _ = db.list_download_history(page=1, page_size=50, sort_dir="desc", event="auto_blocklisted")
    assert len(events) == 1
    assert (events[0]["message"] or "").startswith("Wrong song")

    mock_retry.assert_called_once()
    assert mock_retry.call_args.kwargs.get("blocklist") is True


def test_album_download_holds_only_the_wrong_file(db: Database, tmp_path: Path) -> None:
    music, staging = _init_env(db, tmp_path)
    db.upsert_library_artist(LibraryArtist(id="art-1", name="Artist", path=str(music / "Artist")))
    db.upsert_library_album(LibraryAlbum(id="alb-1", artist_id="art-1", title="Album", year=2020))
    db.upsert_library_track(
        LibraryTrack(
            id="trk-1",
            album_id="alb-1",
            artist_id="art-1",
            title="Track One",
            duration_seconds=200.0,
            track_number=1,
            disc_number=1,
            mb_recording_id=REC_1,
            monitored=True,
        )
    )
    db.upsert_library_track(
        LibraryTrack(
            id="trk-2",
            album_id="alb-1",
            artist_id="art-1",
            title="Track Two",
            duration_seconds=210.0,
            track_number=2,
            disc_number=1,
            mb_recording_id=REC_2,
            monitored=True,
        )
    )
    db.create_request(
        MusicRequest(
            id="req-1",
            user_id="u1",
            item_type="album",
            title="Album",
            artist="Artist",
            album="Album",
            status=RequestStatus.APPROVED,
        )
    )
    db.set_request_catalog("req-1", status="seeded", album_id="alb-1")
    db.create_active_download(
        ActiveDownload(
            id="dl-1",
            client_id="c1",
            request_id="req-1",
            title="Artist.Album.FLAC",
            artist="Artist",
            item_type="album",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="h1",
            album_id="alb-1",
        )
    )

    dl = staging / "Artist.Album.FLAC"
    _flac(dl / "01 - Track One.flac")
    _flac(dl / "02 - Track Two.flac")

    def fp_by_file(path: Path, _api_key: str) -> dict[str, Any]:
        if Path(path).name == "01 - Track One.flac":
            return {
                "status": "ok",
                "matches": [
                    {
                        "acoustid_id": ACOUSTID_1,
                        "recording_id": REC_1,
                        "title": "Track One",
                        "artist": "Artist",
                        "score": 0.96,
                    }
                ],
            }
        return {
            "status": "ok",
            "matches": [
                {
                    "acoustid_id": ACOUSTID_2,
                    "recording_id": "99999999-9999-9999-9999-999999999999",
                    "title": "Impending Impostor",
                    "artist": "Fake Artist",
                    "score": 0.94,
                }
            ],
        }

    mock_retry = MagicMock()
    with patch("trackseerr.acquisition_import.activity_service.native_retry_queue_item", mock_retry):
        stats, _ = _run_worker(
            db,
            dl,
            staging,
            {
                "01 - Track One.flac": {"title": "Track One", "track_number": 1, "duration": 200.0},
                "02 - Track Two.flac": {"title": "Track Two", "track_number": 2, "duration": 210.0},
            },
            fp_side_effect=fp_by_file,
        )

    assert stats["imported"] == 1
    assert db.get_library_file_for_track("trk-1") is not None
    assert db.get_library_file_for_track("trk-2") is None

    row = db.get_active_download("dl-1")
    assert row is not None
    assert row["status"] == DownloadStatus.WARNING.value
    assert "Wrong song:" in (row.get("error_message") or "")
    assert "Impending Impostor" in (row.get("error_message") or "")
    assert not db.is_blocklisted(release_title="Artist.Album.FLAC")
    mock_retry.assert_not_called()


def test_dj_mix_album_skips_wrong_song_check(db: Database, tmp_path: Path) -> None:
    music, staging = _init_env(db, tmp_path)
    db.upsert_library_artist(LibraryArtist(id="art-1", name="DJ Mix Artist", path=str(music / "DJ Mix Artist")))
    db.upsert_library_album(
        LibraryAlbum(
            id="alb-1",
            artist_id="art-1",
            title="Fabriclive Mix",
            year=2020,
            album_type="compilation",
            secondary_types=["dj-mix"],
        )
    )
    db.upsert_library_track(
        LibraryTrack(
            id="trk-1",
            album_id="alb-1",
            artist_id="art-1",
            title="Continuous Track 1",
            duration_seconds=200.0,
            track_number=1,
            disc_number=1,
            mb_recording_id=REC_1,
            monitored=True,
        )
    )
    db.create_active_download(
        ActiveDownload(
            id="dl-1",
            client_id="c1",
            title="Fabriclive.Mix.FLAC",
            artist="DJ Mix Artist",
            item_type="album",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="h1",
            album_id="alb-1",
        )
    )

    dl = staging / "Fabriclive.Mix.FLAC"
    _flac(dl / "01 - Continuous Track 1.flac")

    stats, fp_mock = _run_worker(
        db,
        dl,
        staging,
        {"01 - Continuous Track 1.flac": {"title": "Continuous Track 1", "track_number": 1, "duration": 200.0}},
        artist="DJ Mix Artist",
        album="Fabriclive Mix",
        fp_return_value={
            "status": "ok",
            "matches": [
                {
                    "acoustid_id": ACOUSTID_2,
                    "recording_id": REC_2,
                    "title": "Different Song In Mix",
                    "artist": "Someone",
                    "score": 0.99,
                }
            ],
        },
    )

    assert stats["imported"] == 1
    assert db.get_library_file_for_track("trk-1") is not None
    fp_mock.assert_not_called()


def test_fingerprint_runs_once_per_file(db: Database, tmp_path: Path) -> None:
    music, staging = _init_env(db, tmp_path)
    db.upsert_library_artist(LibraryArtist(id="art-1", name="Artist", path=str(music / "Artist")))
    db.upsert_library_album(LibraryAlbum(id="alb-1", artist_id="art-1", title="Album", year=2020))
    db.upsert_library_track(
        LibraryTrack(
            id="trk-1",
            album_id="alb-1",
            artist_id="art-1",
            title="Target Song",
            duration_seconds=200.0,
            track_number=1,
            disc_number=1,
            mb_recording_id=REC_1,
            monitored=True,
        )
    )
    db.create_active_download(
        ActiveDownload(
            id="dl-1",
            client_id="c1",
            title="Artist.Album.FLAC",
            artist="Artist",
            item_type="album",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="h1",
            album_id="alb-1",
        )
    )

    dl = staging / "Artist.Album.FLAC"
    _flac(dl / "mystery.flac")

    # Weak/missing tag match triggers _fingerprint_fallback_match, then _reject_wrong_song checks the same file.
    stats, fp_mock = _run_worker(
        db,
        dl,
        staging,
        {"mystery.flac": {"title": "Garbled Title", "track_number": None, "duration": 200.0}},
        fp_return_value={
            "status": "ok",
            "matches": [
                {
                    "acoustid_id": ACOUSTID_1,
                    "recording_id": REC_1,
                    "title": "Target Song",
                    "artist": "Artist",
                    "score": 0.95,
                }
            ],
        },
    )

    assert stats["imported"] == 1
    assert fp_mock.call_count == 1
    assert db.get_library_file_for_track("trk-1") is not None


def test_confirmed_import_writes_acoustid_id(db: Database, tmp_path: Path) -> None:
    music, staging = _init_env(db, tmp_path, import_fingerprint="all", write_audio_tags=True)
    db.upsert_library_artist(LibraryArtist(id="art-1", name="Artist", path=str(music / "Artist")))
    db.upsert_library_album(LibraryAlbum(id="alb-1", artist_id="art-1", title="Album", year=2020))
    db.upsert_library_track(
        LibraryTrack(
            id="trk-1",
            album_id="alb-1",
            artist_id="art-1",
            title="Confirmed Song",
            duration_seconds=200.0,
            track_number=1,
            disc_number=1,
            mb_recording_id=REC_1,
            monitored=True,
        )
    )
    db.create_active_download(
        ActiveDownload(
            id="dl-1",
            client_id="c1",
            title="Artist.Album.FLAC",
            artist="Artist",
            item_type="album",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="h1",
            album_id="alb-1",
        )
    )

    dl = staging / "Artist.Album.FLAC"
    _flac(dl / "01 - Confirmed Song.flac")

    captured_tags: list[dict[str, Any]] = []

    def capture_write(_path: Path, tags: dict[str, Any], cover_art_bytes: bytes | None = None, **kwargs: Any) -> None:
        captured_tags.append(dict(tags))

    with patch("trackseerr.acquisition_import.write_audio_tags", side_effect=capture_write):
        stats, _ = _run_worker(
            db,
            dl,
            staging,
            {"01 - Confirmed Song.flac": {"title": "Confirmed Song", "track_number": 1, "duration": 200.0}},
            fp_return_value={
                "status": "ok",
                "matches": [
                    {
                        "acoustid_id": ACOUSTID_1,
                        "recording_id": REC_1,
                        "title": "Confirmed Song",
                        "artist": "Artist",
                        "score": 0.97,
                    }
                ],
            },
        )

    assert stats["imported"] == 1
    assert len(captured_tags) == 1
    assert captured_tags[0].get("acoustid_id") == ACOUSTID_1


def test_no_acoustid_id_when_mode_unsure(db: Database, tmp_path: Path) -> None:
    music, staging = _init_env(db, tmp_path, import_fingerprint="unsure", write_audio_tags=True)
    db.upsert_library_artist(LibraryArtist(id="art-1", name="Artist", path=str(music / "Artist")))
    db.upsert_library_album(LibraryAlbum(id="alb-1", artist_id="art-1", title="Album", year=2020))
    db.upsert_library_track(
        LibraryTrack(
            id="trk-1",
            album_id="alb-1",
            artist_id="art-1",
            title="Confirmed Song",
            duration_seconds=200.0,
            track_number=1,
            disc_number=1,
            mb_recording_id=REC_1,
            monitored=True,
        )
    )
    db.create_active_download(
        ActiveDownload(
            id="dl-1",
            client_id="c1",
            title="Artist.Album.FLAC",
            artist="Artist",
            item_type="album",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="h1",
            album_id="alb-1",
        )
    )

    dl = staging / "Artist.Album.FLAC"
    _flac(dl / "01 - Confirmed Song.flac")

    captured_tags: list[dict[str, Any]] = []

    def capture_write(_path: Path, tags: dict[str, Any], cover_art_bytes: bytes | None = None, **kwargs: Any) -> None:
        captured_tags.append(dict(tags))

    with patch("trackseerr.acquisition_import.write_audio_tags", side_effect=capture_write):
        stats, fp_mock = _run_worker(
            db,
            dl,
            staging,
            {"01 - Confirmed Song.flac": {"title": "Confirmed Song", "track_number": 1, "duration": 200.0}},
            fp_return_value={
                "status": "ok",
                "matches": [
                    {
                        "acoustid_id": ACOUSTID_1,
                        "recording_id": REC_1,
                        "title": "Confirmed Song",
                        "artist": "Artist",
                        "score": 0.97,
                    }
                ],
            },
        )

    assert stats["imported"] == 1
    fp_mock.assert_not_called()
    assert len(captured_tags) == 1
    assert "acoustid_id" not in captured_tags[0]


def test_fingerprint_related_title_needs_duration(tmp_path: Path) -> None:
    settings = {"import_fingerprint": "all", "acoustid_api_key": "k"}
    fp_result = {
        "status": "ok",
        "matches": [
            {
                "acoustid_id": ACOUSTID_2,
                "recording_id": REC_2,
                "title": "Rock Star",
                "artist": "Hole",
                "score": 0.95,
            }
        ],
    }

    # Missing file_duration or track duration_seconds rejects
    audio_missing = tmp_path / "missing_dur.flac"
    _flac(audio_missing)
    with patch("trackseerr.track_matching.fingerprint_and_lookup", return_value=fp_result):
        v_no_file_dur = fingerprint_verdict(
            audio_missing, settings, {"id": "t1", "title": "Rock", "duration_seconds": 180.0}, artist_name="Hole"
        )
        v_no_track_dur = fingerprint_verdict(
            audio_missing, settings, {"id": "t1", "title": "Rock"}, artist_name="Hole", file_duration=180.0
        )
    assert v_no_file_dur is not None and v_no_file_dur["wrong_song"] is not None
    assert v_no_track_dur is not None and v_no_track_dur["wrong_song"] is not None

    # Durations differing by > 10s reject (e.g. different songs "Rock" vs "Rock Star")
    audio_diff = tmp_path / "diff_dur.flac"
    _flac(audio_diff)
    with patch("trackseerr.track_matching.fingerprint_and_lookup", return_value=fp_result):
        v_far = fingerprint_verdict(
            audio_diff,
            settings,
            {"id": "t1", "title": "Rock", "duration_seconds": 180.0},
            artist_name="Hole",
            file_duration=210.0,
        )
    assert v_far is not None and v_far["wrong_song"] is not None

    # Durations within 10s accept
    audio_close = tmp_path / "close_dur.flac"
    _flac(audio_close)
    with patch("trackseerr.track_matching.fingerprint_and_lookup", return_value=fp_result):
        v_close = fingerprint_verdict(
            audio_close,
            settings,
            {"id": "t1", "title": "Rock", "duration_seconds": 180.0},
            artist_name="Hole",
            file_duration=189.0,
        )
    assert v_close == {"wrong_song": None, "acoustid_id": ACOUSTID_2}


@pytest.mark.parametrize(
    ("track_title", "fp_title"),
    [
        ("The Unforgiven", "The Unforgiven II"),
        ("Another Brick in the Wall", "Another Brick in the Wall, Part 2"),
        ("Intro", "Intro Reprise"),
        ("Suite", "Suite Vol. 3"),
    ],
)
def test_fingerprint_related_title_rejects_sequel(tmp_path: Path, track_title: str, fp_title: str) -> None:
    audio = tmp_path / f"{abs(hash((track_title, fp_title)))}.flac"
    _flac(audio)
    track = {"id": "t1", "title": track_title, "duration_seconds": 240.0}
    settings = {"import_fingerprint": "all", "acoustid_api_key": "k"}
    fp_result = {
        "status": "ok",
        "matches": [
            {
                "acoustid_id": ACOUSTID_2,
                "recording_id": REC_2,
                "title": fp_title,
                "artist": "Metallica",
                "score": 0.95,
            }
        ],
    }
    with patch("trackseerr.track_matching.fingerprint_and_lookup", return_value=fp_result):
        verdict = fingerprint_verdict(audio, settings, track, artist_name="Metallica", file_duration=240.0)
    assert verdict is not None
    assert verdict["wrong_song"] is not None
    assert verdict["wrong_song"]["title"] == fp_title


def test_fingerprint_related_title_featured_match_artist(tmp_path: Path) -> None:
    settings = {"import_fingerprint": "all", "acoustid_api_key": "k"}

    audio_feat = tmp_path / "feat.flac"
    _flac(audio_feat)
    fp_feat = {
        "status": "ok",
        "matches": [
            {
                "acoustid_id": ACOUSTID_1,
                "recording_id": REC_1,
                "title": "Get Lucky",
                "artist": "Daft Punk feat. Pharrell Williams",
                "score": 0.95,
            }
        ],
    }
    with patch("trackseerr.track_matching.fingerprint_and_lookup", return_value=fp_feat):
        v_feat = fingerprint_verdict(
            audio_feat,
            settings,
            {"id": "t1", "title": "Get Lucky (Radio Edit)", "duration_seconds": 248.0},
            artist_name="Daft Punk",
            file_duration=248.0,
        )
    assert v_feat == {"wrong_song": None, "acoustid_id": ACOUSTID_1}

    audio_the = tmp_path / "the.flac"
    _flac(audio_the)
    fp_the = {
        "status": "ok",
        "matches": [
            {
                "acoustid_id": ACOUSTID_2,
                "recording_id": REC_2,
                "title": "Hey Jude",
                "artist": "The Beatles",
                "score": 0.95,
            }
        ],
    }
    with patch("trackseerr.track_matching.fingerprint_and_lookup", return_value=fp_the):
        v_the = fingerprint_verdict(
            audio_the,
            settings,
            {"id": "t2", "title": "Hey Jude - 2015 Mix", "duration_seconds": 431.0},
            artist_name="Beatles",
            file_duration=431.0,
        )
    assert v_the == {"wrong_song": None, "acoustid_id": ACOUSTID_2}


def test_reject_wrong_song_va_album_uses_item_artist(db: Database, tmp_path: Path) -> None:
    _init_env(db, tmp_path)
    db.upsert_library_artist(LibraryArtist(id="art-va", name="Various Artists"))
    db.upsert_library_album(LibraryAlbum(id="alb-va", artist_id="art-va", title="Hits Collection", year=2020))
    db.upsert_library_track(
        LibraryTrack(
            id="trk-va",
            album_id="alb-va",
            artist_id="art-va",
            title="Steamroller Blues - 2019 Remaster",
            duration_seconds=288.0,
            track_number=1,
            disc_number=1,
            monitored=True,
        )
    )
    db.create_active_download(
        ActiveDownload(
            id="dl-va",
            client_id="c1",
            title="James Taylor - Steamroller Blues",
            artist="James Taylor",
            item_type="track",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="h-va",
            album_id="alb-va",
            track_id="trk-va",
        )
    )

    dl = tmp_path / "staging" / "James.Taylor.FLAC"
    _flac(dl / "01 - Steamroller Blues - 2019 Remaster.flac")

    stats, _ = _run_worker(
        db,
        dl,
        tmp_path / "staging",
        {
            "01 - Steamroller Blues - 2019 Remaster.flac": {
                "title": "Steamroller Blues - 2019 Remaster",
                "artist": "James Taylor",
                "album": "Hits Collection",
                "track_number": 1,
                "duration": 286.0,
            }
        },
        artist="James Taylor",
        album="Hits Collection",
        fp_return_value={
            "status": "ok",
            "matches": [
                {
                    "acoustid_id": ACOUSTID_1,
                    "recording_id": REC_1,
                    "title": "Steamroller",
                    "artist": "James Taylor",
                    "score": 0.95,
                }
            ],
        },
    )
    assert stats["imported"] == 1
    assert db.get_library_file_for_track("trk-va") is not None


def _cross_script_verdict(tmp_path: Path, title: str, file_duration: Any) -> Any:
    audio = tmp_path / "x.flac"
    _flac(audio)
    track = {"id": "t1", "title": "The Flower Garden", "duration_seconds": 180, "mb_recording_id": REC_1}
    settings = {"import_fingerprint": "all", "acoustid_api_key": "k"}
    fp_result = {
        "status": "ok",
        "matches": [
            {"acoustid_id": ACOUSTID_2, "recording_id": REC_2, "title": title, "artist": "久石譲", "score": 0.95}
        ],
    }
    with patch("trackseerr.track_matching.fingerprint_and_lookup", return_value=fp_result):
        return fingerprint_verdict(audio, settings, track, file_duration=file_duration)


def test_fingerprint_cross_script_same_length_not_wrong(tmp_path: Path) -> None:
    assert _cross_script_verdict(tmp_path, "花園", 181) == {"wrong_song": None, "acoustid_id": None}


def test_fingerprint_cross_script_length_mismatch_still_wrong(tmp_path: Path) -> None:
    assert _cross_script_verdict(tmp_path, "花園", 240)["wrong_song"] is not None


def test_fingerprint_cross_script_no_duration_still_wrong(tmp_path: Path) -> None:
    assert _cross_script_verdict(tmp_path, "花園", None)["wrong_song"] is not None


def test_fingerprint_same_script_different_title_still_wrong(tmp_path: Path) -> None:
    assert _cross_script_verdict(tmp_path, "Other Song", 181)["wrong_song"] is not None


def test_live_recording_held_as_different_version_and_retried(db: Database, tmp_path: Path) -> None:
    music, staging = _init_env(db, tmp_path)
    db.upsert_library_artist(LibraryArtist(id="art-cw", name="The Crane Wives"))
    db.upsert_library_album(
        LibraryAlbum(id="alb-cw", artist_id="art-cw", title="Foxlore", year=2016)
    )
    db.upsert_library_track(
        LibraryTrack(
            id="trk-cw",
            album_id="alb-cw",
            artist_id="art-cw",
            title="Tongues & Teeth",
            duration_seconds=221.0,
            track_number=1,
            disc_number=1,
            monitored=True,
            mb_recording_id=REC_1,
        )
    )
    db.create_request(
        MusicRequest(
            id="req-cw",
            user_id="u1",
            item_type="track",
            title="Tongues & Teeth",
            artist="The Crane Wives",
            album="Foxlore",
            status=RequestStatus.APPROVED,
        )
    )
    db.set_request_catalog("req-cw", status="seeded", album_id="alb-cw", track_id="trk-cw")
    db.create_active_download(
        ActiveDownload(
            id="dl-cw",
            client_id="c1",
            request_id="req-cw",
            title="The Crane Wives - Tongues & Teeth [FLAC]",
            artist="The Crane Wives",
            item_type="track",
            status=DownloadStatus.DOWNLOADING.value,
            download_hash="h-cw",
            album_id="alb-cw",
            track_id="trk-cw",
        )
    )

    dl = staging / "The Crane Wives - Tongues & Teeth [FLAC]"
    _flac(dl / "01 - Tongues & Teeth.flac")

    mock_retry = MagicMock()
    fp_result = {
        "status": "ok",
        "matches": [
            {
                "acoustid_id": ACOUSTID_2,
                "recording_id": REC_2,
                "title": "Tongues & Teeth",
                "artist": "The Crane Wives",
                "score": 1.0,
            }
        ],
    }

    with patch("trackseerr.acquisition_import.threading.Thread", _InlineThread), \
         patch("trackseerr.acquisition_import.activity_service.native_retry_queue_item", mock_retry):
        stats, _ = _run_worker(
            db,
            dl,
            staging,
            {
                "01 - Tongues & Teeth.flac": {
                    "title": "Tongues & Teeth",
                    "album": "Foxlore",
                    "track_number": 1,
                    "duration": 236.0,
                }
            },
            artist="The Crane Wives",
            album="Foxlore",
            fp_return_value=fp_result,
        )

    assert stats["imported"] == 0
    assert db.get_library_file_for_track("trk-cw") is None
    assert not any(music.rglob("*.flac"))

    row = db.get_active_download("dl-cw")
    assert row is not None
    assert row["status"] == DownloadStatus.WARNING.value
    assert (row.get("error_message") or "").startswith("Different version")
    mock_retry.assert_called_once()
    assert mock_retry.call_args.kwargs.get("blocklist") is True
