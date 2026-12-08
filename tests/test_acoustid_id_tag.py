"""Tests for AcoustID track ID extraction and ACOUSTID_ID tag reading/writing."""

import shutil
import struct
import subprocess
from pathlib import Path

import pytest
from mutagen.flac import FLAC
from mutagen.mp3 import MP3

from trackseerr.library import (
    VERIFY_MIN_SCORE,
    _collect_matches,
    build_tags_to_write,
    inspect_audio_file,
    write_audio_tags,
)

ACOUSTID_ID = "9b2a1c3d-4e5f-6789-abcd-0123456789ef"
REC_ID_1 = "11111111-1111-1111-1111-111111111111"
REC_ID_2 = "22222222-2222-2222-2222-222222222222"


def _create_minimal_flac(path: Path) -> None:
    """Writes a valid minimal FLAC file stream header."""
    sr_chan_bps_samples = struct.pack(">BBBBBI", 0x0A, 0xC4, 0x42, 0xF0, 0x00, 44100)
    streaminfo = (
        struct.pack(">HH3s3s", 4096, 4096, b"\x00\x00\x00", b"\x00\x00\x00")
        + sr_chan_bps_samples
        + b"\x00" * 16
    )
    path.write_bytes(b"fLaC\x80\x00\x00\x22" + streaminfo)


def _create_minimal_mp3(path: Path) -> None:
    """Writes a valid minimal MPEG-1 Layer 3 audio frame."""
    frame = b"\xff\xfb\x90\x00" + b"\x00" * 413
    path.write_bytes(frame * 2)


def _create_minimal_ffmpeg_audio(path: Path, codec: str) -> None:
    """Generates a tiny silent audio file via ffmpeg for container formats without a byte builder."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip(f"ffmpeg not available to build {path.suffix} fixture")
    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=44100:cl=mono",
            "-t",
            "0.1",
            "-c:a",
            codec,
            str(path),
        ],
        check=True,
    )


def test_collect_matches_keeps_acoustid_id() -> None:
    response = {
        "status": "ok",
        "results": [
            {
                "id": "low-score-aid",
                "score": VERIFY_MIN_SCORE - 0.1,
                "recordings": [
                    {
                        "id": REC_ID_2,
                        "title": "Ignored Track",
                        "artists": [{"name": "Nobody"}],
                    }
                ],
            },
            {
                "id": ACOUSTID_ID,
                "score": 0.94,
                "recordings": [
                    {
                        "id": REC_ID_1,
                        "title": "Daftendirekt",
                        "artists": [
                            {"name": "Daft Punk", "joinphrase": " feat. "},
                            {"name": "Guest"},
                        ],
                    }
                ],
            },
        ],
    }

    matches = _collect_matches(response)
    assert matches == [
        {
            "acoustid_id": ACOUSTID_ID,
            "recording_id": REC_ID_1,
            "title": "Daftendirekt",
            "artist": "Daft Punk feat. Guest",
            "score": 0.94,
        }
    ]


def test_collect_matches_error_status_raises() -> None:
    import acoustid
    import pytest

    response = {
        "status": "error",
        "error": {"message": "invalid API key"},
        "results": [
            {
                "id": ACOUSTID_ID,
                "score": 0.99,
                "recordings": [{"id": REC_ID_1, "title": "Track", "artists": [{"name": "Artist"}]}],
            }
        ],
    }
    with pytest.raises(acoustid.WebServiceError, match="invalid API key"):
        _collect_matches(response)


def test_lookup_error_status_records_error(monkeypatch, tmp_path: Path) -> None:
    import acoustid
    from trackseerr.library import fingerprint_and_lookup

    track = tmp_path / "track.flac"
    track.write_bytes(b"")
    monkeypatch.setattr(acoustid, "fingerprint_file", lambda *_args, **_kwargs: (180, "fp"))
    monkeypatch.setattr(
        acoustid,
        "lookup",
        lambda *_args, **_kwargs: {"status": "error", "error": {"message": "invalid API key"}},
    )

    result = fingerprint_and_lookup(track, "test-api-key")
    assert result["status"] == "error"
    assert "invalid API key" in (result["error"] or "")


def test_build_tags_to_write_includes_acoustid_id() -> None:
    tags = build_tags_to_write(
        metadata={"title": "Song", "artist": "Artist"},
        acoustid_id=ACOUSTID_ID,
    )
    assert tags["acoustid_id"] == ACOUSTID_ID

    tags_from_meta = build_tags_to_write(
        metadata={"title": "Song", "artist": "Artist", "acoustid_id": ACOUSTID_ID},
    )
    assert tags_from_meta["acoustid_id"] == ACOUSTID_ID


def test_write_and_read_acoustid_id_flac(tmp_path: Path) -> None:
    path = tmp_path / "track.flac"
    _create_minimal_flac(path)

    assert write_audio_tags(path, {"title": "Track", "artist": "Artist", "acoustid_id": ACOUSTID_ID})
    meta = inspect_audio_file(path)
    assert meta["acoustid_id"] == ACOUSTID_ID


def test_write_and_read_acoustid_id_mp3(tmp_path: Path) -> None:
    path = tmp_path / "track.mp3"
    _create_minimal_mp3(path)

    assert write_audio_tags(path, {"title": "Track", "artist": "Artist", "acoustid_id": ACOUSTID_ID})
    meta = inspect_audio_file(path)
    assert meta["acoustid_id"] == ACOUSTID_ID


def test_write_and_read_acoustid_id_m4a(tmp_path: Path) -> None:
    path = tmp_path / "track.m4a"
    _create_minimal_ffmpeg_audio(path, "aac")

    assert write_audio_tags(path, {"title": "Track", "artist": "Artist", "acoustid_id": ACOUSTID_ID})
    meta = inspect_audio_file(path)
    assert meta["acoustid_id"] == ACOUSTID_ID


def test_write_and_read_acoustid_id_ogg(tmp_path: Path) -> None:
    path = tmp_path / "track.ogg"
    _create_minimal_ffmpeg_audio(path, "libvorbis")

    assert write_audio_tags(path, {"title": "Track", "artist": "Artist", "acoustid_id": ACOUSTID_ID})
    meta = inspect_audio_file(path)
    assert meta["acoustid_id"] == ACOUSTID_ID


def test_no_acoustid_id_writes_nothing(tmp_path: Path) -> None:
    flac_path = tmp_path / "no_aid.flac"
    _create_minimal_flac(flac_path)
    assert write_audio_tags(flac_path, {"title": "Track", "artist": "Artist"})
    assert inspect_audio_file(flac_path)["acoustid_id"] is None
    assert "acoustid_id" not in (FLAC(str(flac_path)).tags or {})

    mp3_path = tmp_path / "no_aid.mp3"
    _create_minimal_mp3(mp3_path)
    assert write_audio_tags(mp3_path, {"title": "Track", "artist": "Artist"})
    assert inspect_audio_file(mp3_path)["acoustid_id"] is None
    assert "TXXX:Acoustid Id" not in (MP3(str(mp3_path)).tags or {})
