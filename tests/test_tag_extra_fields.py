"""Tests for extra audio tag fields (originaldate, genre, sort tags) and ID3v2.3/v2.4 selection."""

import shutil
import struct
import subprocess
from pathlib import Path

import pytest
from mutagen.flac import FLAC
from mutagen.id3 import ID3
from mutagen.mp3 import MP3

from trackseerr.library import embed_album_artwork, inspect_audio_file, write_audio_tags

EXTRA_TAGS = {
    "title": "The Queen Is Dead",
    "artist": "The Smiths",
    "album": "The Queen Is Dead",
    "originaldate": "1985-06-01",
    "genre": ["Rock", "Pop"],
    "artistsort": "Smiths, The",
    "albumartistsort": "Smiths, The",
    "albumsort": "Queen Is Dead, The",
}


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


def _assert_extra_roundtrip(meta: dict) -> None:
    assert meta["originaldate"] == "1985-06-01"
    assert meta["genre"] == "Rock; Pop"
    assert meta["artistsort"] == "Smiths, The"
    assert meta["albumartistsort"] == "Smiths, The"
    assert meta["albumsort"] == "Queen Is Dead, The"


def test_extra_fields_roundtrip_flac(tmp_path: Path) -> None:
    path = tmp_path / "track.flac"
    _create_minimal_flac(path)

    assert write_audio_tags(path, EXTRA_TAGS)
    meta = inspect_audio_file(path)
    _assert_extra_roundtrip(meta)

    raw = FLAC(str(path))
    assert raw["originalyear"] == ["1985"]


def test_extra_fields_roundtrip_mp3(tmp_path: Path) -> None:
    path = tmp_path / "track.mp3"
    _create_minimal_mp3(path)

    assert write_audio_tags(path, EXTRA_TAGS)
    meta = inspect_audio_file(path)
    _assert_extra_roundtrip(meta)


def test_extra_fields_roundtrip_m4a(tmp_path: Path) -> None:
    path = tmp_path / "track.m4a"
    _create_minimal_ffmpeg_audio(path, "aac")

    assert write_audio_tags(path, EXTRA_TAGS)
    meta = inspect_audio_file(path)
    _assert_extra_roundtrip(meta)


def test_extra_fields_roundtrip_ogg(tmp_path: Path) -> None:
    path = tmp_path / "track.ogg"
    _create_minimal_ffmpeg_audio(path, "libvorbis")

    assert write_audio_tags(path, EXTRA_TAGS)
    meta = inspect_audio_file(path)
    _assert_extra_roundtrip(meta)


def test_empty_string_deletes_extra_fields_flac(tmp_path: Path) -> None:
    path = tmp_path / "track.flac"
    _create_minimal_flac(path)

    assert write_audio_tags(path, EXTRA_TAGS)
    assert write_audio_tags(
        path,
        {
            "originaldate": "",
            "genre": [],
            "artistsort": "",
            "albumartistsort": "",
            "albumsort": "",
        },
    )
    meta = inspect_audio_file(path)
    assert meta["originaldate"] is None
    assert meta["genre"] is None
    assert meta["artistsort"] is None
    assert meta["albumartistsort"] is None
    assert meta["albumsort"] is None

    raw = FLAC(str(path))
    for key in ("originaldate", "originalyear", "genre", "artistsort", "albumartistsort", "albumsort"):
        assert key not in raw

    # Writing with keys absent (None) leaves existing tags untouched
    assert write_audio_tags(path, {"title": "Updated Title"})
    meta_after = inspect_audio_file(path)
    assert meta_after["title"] == "Updated Title"
    assert meta_after["originaldate"] is None
    assert meta_after["genre"] is None


def test_empty_string_deletes_extra_fields_mp3(tmp_path: Path) -> None:
    path = tmp_path / "track.mp3"
    _create_minimal_mp3(path)

    assert write_audio_tags(path, EXTRA_TAGS)
    assert write_audio_tags(
        path,
        {
            "originaldate": "",
            "genre": [],
            "artistsort": "",
            "albumartistsort": "",
            "albumsort": "",
        },
    )
    meta = inspect_audio_file(path)
    assert meta["originaldate"] is None
    assert meta["genre"] is None
    assert meta["artistsort"] is None
    assert meta["albumartistsort"] is None
    assert meta["albumsort"] is None

    tags = MP3(str(path)).tags
    assert tags is not None
    for frame in ("TDOR", "TORY", "TCON", "TSOP", "TSO2", "TSOA"):
        assert not tags.getall(frame)

    # Writing with keys absent (None) leaves existing tags untouched
    assert write_audio_tags(path, {"title": "Updated Title"})
    meta_after = inspect_audio_file(path)
    assert meta_after["title"] == "Updated Title"
    assert meta_after["originaldate"] is None
    assert meta_after["genre"] is None


def test_genre_string_with_semicolons_splits(tmp_path: Path) -> None:
    flac_path = tmp_path / "split.flac"
    _create_minimal_flac(flac_path)
    assert write_audio_tags(flac_path, {"title": "Track", "genre": "Rock; Pop"})
    assert FLAC(str(flac_path))["genre"] == ["Rock", "Pop"]
    assert inspect_audio_file(flac_path)["genre"] == "Rock; Pop"

    mp3_path = tmp_path / "split.mp3"
    _create_minimal_mp3(mp3_path)
    assert write_audio_tags(mp3_path, {"title": "Track", "genre": "Rock; Pop"})
    tcon = MP3(str(mp3_path)).tags.get("TCON")
    assert tcon is not None
    assert list(tcon.text) == ["Rock", "Pop"]


def test_mp3_id3_v23_save(tmp_path: Path) -> None:
    path = tmp_path / "v23.mp3"
    _create_minimal_mp3(path)

    assert write_audio_tags(
        path,
        {
            "title": "Song",
            "artist": "Artist",
            "date": "2001-02-03",
            "originaldate": "1990",
            "genre": ["Indie"],
        },
        id3_version=3,
    )
    id3 = ID3(str(path), translate=False)
    assert id3.version == (2, 3, 0)
    assert str(id3["TYER"].text[0]) == "2001"
    assert str(id3["TORY"].text[0]) == "1990"

    meta = inspect_audio_file(path)
    assert meta["id3_version"] == "2.3"
    assert meta["year"] == 2001
    assert (meta["originaldate"] or "").startswith("1990")


def test_mp3_default_stays_v24(tmp_path: Path) -> None:
    path = tmp_path / "v24.mp3"
    _create_minimal_mp3(path)

    assert write_audio_tags(path, {"title": "Song", "artist": "Artist"})
    assert ID3(str(path)).version == (2, 4, 0)
    assert inspect_audio_file(path)["id3_version"] == "2.4"


def test_unknown_id3_version_falls_back_to_v24(tmp_path: Path) -> None:
    path = tmp_path / "v_unknown.mp3"
    _create_minimal_mp3(path)

    assert write_audio_tags(path, {"title": "Song", "artist": "Artist"}, id3_version=7)
    assert ID3(str(path)).version == (2, 4, 0)
    assert inspect_audio_file(path)["id3_version"] == "2.4"


def test_mp3_id3_v23_keeps_sort_tags(tmp_path: Path) -> None:
    path = tmp_path / "v23sort.mp3"
    _create_minimal_mp3(path)

    assert write_audio_tags(
        path,
        {
            "title": "Song",
            "artist": "The Smiths",
            "artistsort": "Smiths, The",
            "albumartistsort": "Smiths, The",
            "albumsort": "Queen Is Dead, The",
        },
        id3_version=3,
    )
    id3 = ID3(str(path), translate=False)
    assert id3.version == (2, 3, 0)
    assert "TSOP" in id3 and "TSOA" in id3 and "TSO2" in id3

    meta = inspect_audio_file(path)
    assert meta["artistsort"] == "Smiths, The"
    assert meta["albumartistsort"] == "Smiths, The"
    assert meta["albumsort"] == "Queen Is Dead, The"


def test_mp3_id3_v23_genres_read_back_as_list(tmp_path: Path) -> None:
    path = tmp_path / "v23genre.mp3"
    _create_minimal_mp3(path)

    assert write_audio_tags(path, {"title": "Song", "genre": ["Alternative Rock", "Indie Pop"]}, id3_version=3)
    assert inspect_audio_file(path)["genre"] == "Alternative Rock; Indie Pop"


def test_embed_album_artwork_keeps_v23(tmp_path: Path) -> None:
    path = tmp_path / "art23.mp3"
    _create_minimal_mp3(path)
    assert write_audio_tags(path, {"title": "Song"}, id3_version=3)
    assert ID3(str(path), translate=False).version == (2, 3, 0)

    jpeg = b"\xff\xd8\xff\xe0" + b"\x00" * 32 + b"\xff\xd9"
    assert embed_album_artwork(path, jpeg, id3_version=3)
    id3 = ID3(str(path), translate=False)
    assert id3.version == (2, 3, 0)
    assert id3.getall("APIC")
