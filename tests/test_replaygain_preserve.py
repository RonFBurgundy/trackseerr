"""Tests proving write_audio_tags preserves existing ReplayGain / R128 tags."""

import shutil
import struct
import subprocess
from pathlib import Path

import pytest
from mutagen.flac import FLAC
from mutagen.id3 import ID3, TXXX
from mutagen.mp3 import MP3
from mutagen.mp4 import MP4, MP4FreeForm
from mutagen.oggopus import OggOpus
from mutagen.oggvorbis import OggVorbis

from trackseerr.library import write_audio_tags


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


_RG_VORBIS = {
    "REPLAYGAIN_TRACK_GAIN": "-7.20 dB",
    "REPLAYGAIN_TRACK_PEAK": "0.988",
    "REPLAYGAIN_ALBUM_GAIN": "-6.90 dB",
    "REPLAYGAIN_ALBUM_PEAK": "0.999",
    "REPLAYGAIN_REFERENCE_LOUDNESS": "-18.00 LUFS",
}

_NEW_TAGS = {"title": "New", "artist": "A", "album": "B", "track": 1}


def test_flac_keeps_replaygain_tags(tmp_path: Path) -> None:
    path = tmp_path / "track.flac"
    _create_minimal_flac(path)

    audio = FLAC(path)
    for k, v in _RG_VORBIS.items():
        audio[k] = v
    audio.save()

    write_audio_tags(str(path), _NEW_TAGS, cover_art_bytes=None)

    reopened = FLAC(path)
    assert reopened["title"] == ["New"]
    for k, v in _RG_VORBIS.items():
        assert reopened[k] == [v]


def test_mp3_keeps_replaygain_txxx(tmp_path: Path) -> None:
    path = tmp_path / "track.mp3"
    _create_minimal_mp3(path)

    audio = MP3(path)
    if audio.tags is None:
        audio.add_tags()
    assert isinstance(audio.tags, ID3)
    txxx_values = {
        "REPLAYGAIN_TRACK_GAIN": "-7.20 dB",
        "REPLAYGAIN_TRACK_PEAK": "0.988",
        "REPLAYGAIN_ALBUM_GAIN": "-6.90 dB",
        "REPLAYGAIN_ALBUM_PEAK": "0.999",
    }
    for desc, val in txxx_values.items():
        audio.tags.add(TXXX(encoding=3, desc=desc, text=[val]))
    audio.save()

    write_audio_tags(str(path), _NEW_TAGS, cover_art_bytes=None)

    reopened = MP3(path)
    assert reopened.tags is not None
    assert reopened.tags["TIT2"].text == ["New"]
    for desc, val in txxx_values.items():
        frame = reopened.tags.get(f"TXXX:{desc}")
        assert frame is not None
        assert frame.text == [val]


def test_mp4_keeps_replaygain_freeform(tmp_path: Path) -> None:
    path = tmp_path / "track.m4a"
    _create_minimal_ffmpeg_audio(path, "aac")

    audio = MP4(path)
    audio["----:com.apple.iTunes:replaygain_track_gain"] = [MP4FreeForm(b"-7.20 dB")]
    audio["----:com.apple.iTunes:replaygain_album_gain"] = [MP4FreeForm(b"-6.90 dB")]
    audio.save()

    write_audio_tags(str(path), _NEW_TAGS, cover_art_bytes=None)

    reopened = MP4(path)
    assert reopened["\xa9nam"] == ["New"]
    assert reopened["----:com.apple.iTunes:replaygain_track_gain"] == [MP4FreeForm(b"-7.20 dB")]
    assert reopened["----:com.apple.iTunes:replaygain_album_gain"] == [MP4FreeForm(b"-6.90 dB")]


def test_ogg_vorbis_keeps_replaygain_tags(tmp_path: Path) -> None:
    path = tmp_path / "track.ogg"
    _create_minimal_ffmpeg_audio(path, "libvorbis")

    audio = OggVorbis(path)
    for k, v in _RG_VORBIS.items():
        audio[k] = v
    audio.save()

    write_audio_tags(str(path), _NEW_TAGS, cover_art_bytes=None)

    reopened = OggVorbis(path)
    assert reopened["title"] == ["New"]
    for k, v in _RG_VORBIS.items():
        assert reopened[k] == [v]


def test_opus_keeps_r128_tags(tmp_path: Path) -> None:
    path = tmp_path / "track.opus"
    _create_minimal_ffmpeg_audio(path, "libopus")

    audio = OggOpus(path)
    audio["R128_TRACK_GAIN"] = "-1234"
    audio["R128_ALBUM_GAIN"] = "-1100"
    audio.save()

    write_audio_tags(str(path), _NEW_TAGS, cover_art_bytes=None)

    reopened = OggOpus(path)
    assert reopened["title"] == ["New"]
    assert reopened["R128_TRACK_GAIN"] == ["-1234"]
    assert reopened["R128_ALBUM_GAIN"] == ["-1100"]


def test_cover_art_write_keeps_replaygain(tmp_path: Path) -> None:
    path = tmp_path / "track_art.flac"
    _create_minimal_flac(path)

    audio = FLAC(path)
    for k, v in _RG_VORBIS.items():
        audio[k] = v
    audio.save()

    write_audio_tags(str(path), _NEW_TAGS, cover_art_bytes=b"\xff\xd8\xff" + b"0" * 64)

    reopened = FLAC(path)
    assert reopened["title"] == ["New"]
    assert len(reopened.pictures) == 1
    for k, v in _RG_VORBIS.items():
        assert reopened[k] == [v]
