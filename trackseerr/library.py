"""Audio metadata inspector and library management pipeline for TrackSeerr.

Extracts tags, stream metrics, and codecs via Mutagen with cross-platform collision detection.
"""

import base64
from dataclasses import dataclass, field
import logging
import os
import re
import stat
import tarfile
import threading
import time
import zipfile
from pathlib import Path
from typing import Any, Callable, Optional

import mutagen
from mutagen.flac import FLAC, Picture
from mutagen.id3 import APIC, ID3, TALB, TCON, TDOR, TDRC, TIT2, TPOS, TPE1, TPE2, TRCK, TSO2, TSOA, TSOP, TSRC, TXXX, UFID
from mutagen.mp3 import MP3
from mutagen.mp4 import MP4, MP4Cover
from mutagen.oggopus import OggOpus
from mutagen.oggvorbis import OggVorbis

from trackseerr.naming import format_quality
from trackseerr.text_limits import cap
from trackseerr.recycle_bin import is_system_dirname, is_system_filename

logger = logging.getLogger(__name__)

AUDIO_EXTENSIONS = {".flac", ".mp3", ".m4a", ".aac", ".ogg", ".opus", ".wav", ".aiff"}
ARCHIVE_EXTENSIONS = {".zip", ".tar", ".tar.gz", ".tgz", ".tar.bz2"}


def is_archive_file(path: Path | str) -> bool:
    """Checks if a file has a supported archive extension."""
    name = Path(path).name.lower()
    return (
        name.endswith(".zip")
        or name.endswith(".tar")
        or name.endswith(".tar.gz")
        or name.endswith(".tgz")
        or name.endswith(".tar.bz2")
    )


_FEAT_SPLIT_RE = re.compile(r"\s*[(\[]\s*(?:feat|ft|featuring)\b|\s+(?:feat\.?|ft\.?|featuring)\s+", re.IGNORECASE)
_LEADING_TRACK_RE = re.compile(r"^\s*(\d{1,3})\s*(?:[-.)_]+\s*|\s+)(?=\S)(.+)$")


_FOLDER_ART_EXTS = (".jpg", ".jpeg", ".png")
_ALBUMART_RE = re.compile(r"^albumart_\{?[0-9a-f-]+\}?_(large|small)\.(?:jpe?g|png)$", re.IGNORECASE)


def find_folder_art(directory: Path | str) -> Optional[Path]:
    """Finds album art in a folder (case-insensitive): cover/folder, then iTunes/WMP AlbumArt (Large preferred)."""
    try:
        entries = [e for e in Path(directory).iterdir() if e.is_file()]
    except OSError:
        return None

    def rank(entry: Path) -> int | None:
        name = entry.name.lower()
        stem, ext = os.path.splitext(name)
        if ext not in _FOLDER_ART_EXTS:
            return None
        if stem == "cover":
            return 0
        if stem == "folder":
            return 1
        match = _ALBUMART_RE.match(name)
        if match:
            return 2 if match.group(1).lower() == "large" else 4
        if stem == "albumartsmall":
            return 4
        if stem == "albumart":
            return 3
        return None

    ranked = sorted(
        ((r, e.name.lower(), e) for e in entries if (r := rank(e)) is not None),
        key=lambda t: (t[0], t[1]),
    )
    return ranked[0][2] if ranked else None


_SPACED_SPLIT_RE = re.compile(r"\s+/\s+|\s*;\s*")
_MBID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)


def _clean_credits(values: Any) -> list[str]:
    """Normalises a multi-valued tag (str/bytes/list) into a list of non-empty credited names."""
    if values is None:
        return []
    if isinstance(values, (str, bytes, bytearray)):
        values = [values]
    out: list[str] = []
    for raw in values:
        text = raw.decode("utf-8", errors="ignore") if isinstance(raw, (bytes, bytearray)) else str(raw)
        text = text.strip()
        if text:
            out.append(text)
    return out


def primary_artist(
    credit: str | None,
    known_artist: Callable[[str], bool] | None = None,
    single_entity: bool = False,
) -> str:
    """Primary artist of a track-artist credit.

    Always splits on spaced ' / ', ';' and feat./ft./featuring; '&' is never split ('Simon & Garfunkel' is one act).
    A bare '/' ('AC/DC', 'f/x') splits only when ``known_artist`` says the left part is already a library artist
    and the whole string is not. ``single_entity`` (one MusicBrainz artist ID) keeps a bare '/' intact.
    """
    text = (credit or "").strip()
    if not text:
        return text
    text = cap(text)  # artist credits are short; bound the split patterns
    text = _SPACED_SPLIT_RE.split(text, maxsplit=1)[0]
    text = _FEAT_SPLIT_RE.split(text, maxsplit=1)[0].strip()
    if "/" in text and known_artist is not None and not single_entity:
        left = text.split("/", 1)[0].strip()
        if left and known_artist(left) and not known_artist(text):
            return left
    return text


def resolve_album_artist(
    metadata: dict[str, Any],
    fallback: str = "",
    known_artist: Callable[[str], bool] | None = None,
) -> str:
    """Artist an album/track is filed under.

    Precedence: album artist tag, split by ``primary_artist`` like a track credit ('2Pac; Dr. Dre' -> '2Pac');
    first credit of the multi-valued ARTISTS tag; the track-artist string split by ``primary_artist``
    (a single MusicBrainz artist ID marks it as one entity, so a bare '/' is kept).
    """
    mbid_text = f"{metadata.get('musicbrainz_artistid') or ''} {metadata.get('musicbrainz_albumartistid') or ''}"
    mbids = {m.lower() for m in _MBID_RE.findall(mbid_text)}
    single_entity = len(mbids) == 1
    album_artist = str(metadata.get("album_artist") or "").strip()
    if album_artist:
        return primary_artist(album_artist, known_artist, single_entity=single_entity) or album_artist
    credits = _clean_credits(metadata.get("artists"))
    if credits:
        return credits[0]
    return primary_artist(str(metadata.get("artist") or ""), known_artist, single_entity=single_entity) or fallback


def parse_filename_track(stem: str) -> tuple[str, int | None]:
    """Splits a leading track number off a file stem: '08 Get Lucky' -> ('Get Lucky', 8)."""
    match = _LEADING_TRACK_RE.match(stem or "")
    if not match:
        return (stem or "").strip(), None
    number = int(match.group(1))
    title = match.group(2).strip()
    if number <= 0 or not title:
        return (stem or "").strip(), None
    return title, number


def _parse_int(val: Any) -> int | None:
    """Safely parses an integer or returns None."""
    if val is None:
        return None
    try:
        # If float or string with decimals
        return int(float(str(val).strip()))
    except (ValueError, TypeError):
        return None


def _parse_num_total(val: Any) -> tuple[int | None, int | None]:
    """Parses a track or disc field which can be '1/12', (1, 12), or 1."""
    if val is None:
        return None, None

    if isinstance(val, (list, tuple)):
        if len(val) >= 2:
            return _parse_int(val[0]), _parse_int(val[1])
        elif len(val) == 1:
            return _parse_num_total(val[0])
        return None, None

    s = str(val).strip()
    if "/" in s:
        parts = s.split("/", 1)
        return _parse_int(parts[0]), _parse_int(parts[1])
    return _parse_int(s), None


def normalize_tag_date(val: Any) -> str | None:
    """Normalize a date tag value to YYYY, YYYY-MM, or YYYY-MM-DD when possible."""
    if val is None or val == "":
        return val
    if isinstance(val, int):
        return str(val)
    s = str(val).strip()
    m = re.match(r"^(\d{4})(?:-(\d{2})(?:-(\d{2}))?)?", s)
    return m.group(0) if m else s


def _extract_year(date_val: Any) -> int | None:
    """Extracts 4-digit year from date strings like '2023-05-12' or '2023'."""
    if not date_val:
        return None
    m = re.search(r"\b(\d{4})\b", str(date_val))
    if m:
        return int(m.group(1))
    return None


@dataclass
class _TagFields:
    title: str | None = None
    artist: str | None = None
    album: str | None = None
    album_artist: str | None = None
    year: int | None = None
    raw_date: str | None = None
    track_number: int | None = None
    total_tracks: int | None = None
    disc_number: int | None = None
    total_discs: int | None = None
    codec: str = "UNKNOWN"
    bitrate: int | None = None
    sample_rate: int | None = None
    bits_per_sample: int | None = None
    duration: float = 0.0
    musicbrainz_artistid: str | None = None
    musicbrainz_albumartistid: str | None = None
    artists: list[str] = field(default_factory=list)
    musicbrainz_albumid: str | None = None
    musicbrainz_releasegroupid: str | None = None
    musicbrainz_trackid: str | None = None
    acoustid_id: str | None = None
    isrc: str | None = None
    original_date: str | None = None
    genres: list[str] = field(default_factory=list)
    artist_sort: str | None = None
    album_artist_sort: str | None = None
    album_sort: str | None = None
    id3_version: str | None = None


def _read_flac_tags(audio: Any, tags: Any, f: _TagFields) -> None:
    f.codec = "FLAC"
    if tags:
        f.title = tags.get("title", [None])[0]
        f.artist = tags.get("artist", [None])[0]
        f.album = tags.get("album", [None])[0]
        f.album_artist = tags.get("albumartist", [None])[0] or tags.get("album_artist", [None])[0]
        f.raw_date = tags.get("date", [None])[0]
        f.year = _extract_year(f.raw_date)
        f.track_number, f.total_tracks = _parse_num_total(tags.get("tracknumber", [None])[0])
        if f.total_tracks is None:
            f.total_tracks = _parse_int(tags.get("tracktotal", [None])[0] or tags.get("totaltracks", [None])[0])
        f.disc_number, f.total_discs = _parse_num_total(tags.get("discnumber", [None])[0])
        if f.total_discs is None:
            f.total_discs = _parse_int(tags.get("disctotal", [None])[0] or tags.get("totaldiscs", [None])[0])
        f.musicbrainz_artistid = tags.get("musicbrainz_artistid", [None])[0]
        f.musicbrainz_albumartistid = tags.get("musicbrainz_albumartistid", [None])[0]
        f.artists = _clean_credits(tags.get("artists"))
        f.musicbrainz_albumid = tags.get("musicbrainz_albumid", [None])[0]
        f.musicbrainz_releasegroupid = tags.get("musicbrainz_releasegroupid", [None])[0]
        f.musicbrainz_trackid = tags.get("musicbrainz_trackid", [None])[0]
        f.acoustid_id = tags.get("acoustid_id", [None])[0]
        f.isrc = tags.get("isrc", [None])[0]
        f.original_date = tags.get("originaldate", [None])[0] or tags.get("originalyear", [None])[0]
        f.genres = _clean_credits(tags.get("genre"))
        f.artist_sort = tags.get("artistsort", [None])[0]
        f.album_artist_sort = tags.get("albumartistsort", [None])[0]
        f.album_sort = tags.get("albumsort", [None])[0]


def _read_mp3_tags(audio: Any, tags: Any, f: _TagFields) -> None:
    f.codec = "MP3"
    if f.bits_per_sample is None:
        f.bits_per_sample = 16
    if tags:
        def id3_val(key: str) -> str | None:
            frame = tags.get(key)
            if frame and hasattr(frame, "text") and frame.text:
                return str(frame.text[0])
            return None

        f.title = id3_val("TIT2")
        f.artist = id3_val("TPE1")
        f.album = id3_val("TALB")
        f.album_artist = id3_val("TPE2")
        f.raw_date = id3_val("TDRC") or id3_val("TYER")
        f.year = _extract_year(f.raw_date)
        f.track_number, f.total_tracks = _parse_num_total(id3_val("TRCK"))
        f.disc_number, f.total_discs = _parse_num_total(id3_val("TPOS"))
        f.musicbrainz_artistid = id3_val("TXXX:MusicBrainz Artist Id")
        f.musicbrainz_albumartistid = id3_val("TXXX:MusicBrainz Album Artist Id")
        artists_frame = tags.get("TXXX:ARTISTS")
        f.artists = _clean_credits(getattr(artists_frame, "text", None))
        f.musicbrainz_albumid = id3_val("TXXX:MusicBrainz Album Id")
        f.musicbrainz_releasegroupid = id3_val("TXXX:MusicBrainz Release Group Id")
        ufid = tags.get("UFID:http://musicbrainz.org")
        if ufid and hasattr(ufid, "data") and ufid.data:
            try:
                f.musicbrainz_trackid = ufid.data.decode("ascii")
            except Exception:
                f.musicbrainz_trackid = str(ufid.data)
        if not f.musicbrainz_trackid:
            f.musicbrainz_trackid = id3_val("TXXX:MusicBrainz Track Id") or id3_val("TXXX:MusicBrainz Recording Id")
        f.acoustid_id = id3_val("TXXX:Acoustid Id")
        f.isrc = id3_val("TSRC") or id3_val("TXXX:ISRC")
        f.original_date = id3_val("TDOR") or id3_val("TORY")
        tcon_frame = tags.get("TCON")
        tcon_text = list(getattr(tcon_frame, "text", None) or [])
        if getattr(tags, "version", None) and tags.version[1] == 3:
            # v2.3 joins multiple genres with "/" in one value.
            tcon_text = [g.strip() for v in tcon_text for g in str(v).split("/") if g.strip()]
        f.genres = _clean_credits(tcon_text)
        f.artist_sort = id3_val("TSOP")
        f.album_artist_sort = id3_val("TSO2")
        f.album_sort = id3_val("TSOA")
        if getattr(tags, "version", None):
            f.id3_version = f"2.{tags.version[1]}"


def _read_mp4_tags(audio: Any, tags: Any, f: _TagFields) -> None:
    info = getattr(audio, "info", None)
    f.codec = "ALAC" if getattr(info, "codec", "").lower() == "alac" else "AAC"
    if tags:
        def mp4_val(key: str) -> str | None:
            v = tags.get(key)
            if v and isinstance(v, list) and v:
                raw = v[0]
                if isinstance(raw, (bytes, bytearray)):
                    return raw.decode("utf-8", errors="ignore")
                return str(raw)
            return None

        f.title = mp4_val("\xa9nam")
        f.artist = mp4_val("\xa9ART")
        f.album = mp4_val("\xa9alb")
        f.album_artist = mp4_val("aART")
        f.raw_date = mp4_val("\xa9day")
        f.year = _extract_year(f.raw_date)

        trkn = tags.get("trkn")
        if trkn and isinstance(trkn, list) and trkn:
            f.track_number, f.total_tracks = _parse_num_total(trkn[0])

        disk = tags.get("disk")
        if disk and isinstance(disk, list) and disk:
            f.disc_number, f.total_discs = _parse_num_total(disk[0])

        f.musicbrainz_artistid = mp4_val("----:com.apple.iTunes:MusicBrainz Artist Id")
        f.musicbrainz_albumartistid = mp4_val("----:com.apple.iTunes:MusicBrainz Album Artist Id")
        f.artists = _clean_credits(tags.get("----:com.apple.iTunes:ARTISTS"))
        f.musicbrainz_albumid = mp4_val("----:com.apple.iTunes:MusicBrainz Album Id")
        f.musicbrainz_releasegroupid = mp4_val("----:com.apple.iTunes:MusicBrainz Release Group Id")
        f.musicbrainz_trackid = mp4_val("----:com.apple.iTunes:MusicBrainz Track Id")
        f.acoustid_id = mp4_val("----:com.apple.iTunes:Acoustid Id")
        f.isrc = mp4_val("----:com.apple.iTunes:ISRC")
        f.genres = _clean_credits(tags.get("\xa9gen"))
        f.artist_sort = mp4_val("soar")
        f.album_artist_sort = mp4_val("soaa")
        f.album_sort = mp4_val("soal")
        f.original_date = mp4_val("----:com.apple.iTunes:ORIGINALDATE")


def _read_ogg_tags(audio: Any, tags: Any, f: _TagFields) -> None:
    f.codec = "Opus" if isinstance(audio, OggOpus) else "Vorbis"
    if tags:
        f.title = tags.get("title", [None])[0]
        f.artist = tags.get("artist", [None])[0]
        f.album = tags.get("album", [None])[0]
        f.album_artist = tags.get("albumartist", [None])[0] or tags.get("album_artist", [None])[0]
        f.raw_date = tags.get("date", [None])[0]
        f.year = _extract_year(f.raw_date)
        f.track_number, f.total_tracks = _parse_num_total(tags.get("tracknumber", [None])[0])
        f.disc_number, f.total_discs = _parse_num_total(tags.get("discnumber", [None])[0])
        f.musicbrainz_artistid = tags.get("musicbrainz_artistid", [None])[0]
        f.musicbrainz_albumartistid = tags.get("musicbrainz_albumartistid", [None])[0]
        f.artists = _clean_credits(tags.get("artists"))
        f.musicbrainz_albumid = tags.get("musicbrainz_albumid", [None])[0]
        f.musicbrainz_releasegroupid = tags.get("musicbrainz_releasegroupid", [None])[0]
        f.musicbrainz_trackid = tags.get("musicbrainz_trackid", [None])[0]
        f.acoustid_id = tags.get("acoustid_id", [None])[0]
        f.isrc = tags.get("isrc", [None])[0]
        f.original_date = tags.get("originaldate", [None])[0] or tags.get("originalyear", [None])[0]
        f.genres = _clean_credits(tags.get("genre"))
        f.artist_sort = tags.get("artistsort", [None])[0]
        f.album_artist_sort = tags.get("albumartistsort", [None])[0]
        f.album_sort = tags.get("albumsort", [None])[0]


def _read_fallback_tags(audio: Any, tags: Any, suffix: str, f: _TagFields) -> None:
    if suffix in (".flac",):
        f.codec = "FLAC"
    elif suffix in (".mp3",):
        f.codec = "MP3"
    elif suffix in (".m4a", ".aac"):
        f.codec = "AAC"
    elif suffix in (".opus",):
        f.codec = "Opus"
    elif suffix in (".ogg",):
        f.codec = "Vorbis"
    elif suffix in (".wav",):
        f.codec = "WAV"

    if tags:
        f.title = str(tags.get("title", [""])[0]) or None
        f.artist = str(tags.get("artist", [""])[0]) or None
        f.album = str(tags.get("album", [""])[0]) or None
        f.album_artist = str(tags.get("albumartist", [""])[0]) or None
        f.raw_date = str(tags.get("date", [""])[0]) or None
        f.year = _extract_year(f.raw_date)
        f.track_number, f.total_tracks = _parse_num_total(tags.get("tracknumber", [""])[0])
        f.disc_number, f.total_discs = _parse_num_total(tags.get("discnumber", [""])[0])
        f.musicbrainz_artistid = str(tags.get("musicbrainz_artistid", [""])[0]) or None
        f.musicbrainz_albumartistid = str(tags.get("musicbrainz_albumartistid", [""])[0]) or None
        f.artists = _clean_credits(tags.get("artists"))
        f.musicbrainz_albumid = str(tags.get("musicbrainz_albumid", [""])[0]) or None
        f.musicbrainz_releasegroupid = str(tags.get("musicbrainz_releasegroupid", [""])[0]) or None
        f.musicbrainz_trackid = str(tags.get("musicbrainz_trackid", [""])[0]) or None
        f.acoustid_id = str(tags.get("acoustid_id", [""])[0]) or None
        f.isrc = str(tags.get("isrc", [""])[0]) or None


def inspect_audio_file(file_path: str | Path) -> dict[str, Any]:
    """Inspects an audio file using Mutagen to extract tags and stream properties.

    Supports FLAC, MP3 (ID3), M4A/AAC (MP4), and Ogg/Opus.
    Returns:
        title, artist, album, album_artist, year, track_number, total_tracks,
        disc_number, total_discs, codec, bitrate, sample_rate, bits_per_sample,
        duration, quality_full, extension, file_path.
    """
    path = Path(file_path).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Audio file not found: {path}")

    audio = mutagen.File(str(path))
    if audio is None:
        raise ValueError(f"Unsupported audio file format or corrupted file: {path}")

    f = _TagFields()

    tags = getattr(audio, "tags", None)
    info = getattr(audio, "info", None)

    if info is not None:
        f.duration = float(getattr(info, "length", 0.0))
        f.sample_rate = _parse_int(getattr(info, "sample_rate", None))
        f.bitrate = _parse_int(getattr(info, "bitrate", None))
        f.bits_per_sample = _parse_int(getattr(info, "bits_per_sample", None))

    # 1. FLAC
    if isinstance(audio, FLAC):
        _read_flac_tags(audio, tags, f)

    # 2. MP3 (ID3)
    elif isinstance(audio, MP3):
        _read_mp3_tags(audio, tags, f)

    # 3. MP4 / M4A / AAC / ALAC
    elif isinstance(audio, MP4):
        _read_mp4_tags(audio, tags, f)

    # 4. Ogg Opus or Ogg Vorbis
    elif isinstance(audio, (OggOpus, OggVorbis)):
        _read_ogg_tags(audio, tags, f)

    # 5. Generic Mutagen File fallback
    else:
        _read_fallback_tags(audio, tags, path.suffix.lower(), f)

    metadata: dict[str, Any] = {
        "title": f.title,
        "artist": f.artist,
        "album": f.album,
        "album_artist": f.album_artist,
        "date": f.raw_date or (str(f.year) if f.year is not None else None),
        "year": f.year,
        "release_year": f.year,
        "track_number": f.track_number or None,
        "total_tracks": f.total_tracks,
        "disc_number": f.disc_number or 1,
        "total_discs": f.total_discs or 1,
        "codec": f.codec,
        "bitrate": f.bitrate,
        "sample_rate": f.sample_rate,
        "bits_per_sample": f.bits_per_sample,
        "duration": round(f.duration, 2),
        "extension": path.suffix.lower(),
        "file_path": str(path),
        "musicbrainz_artistid": f.musicbrainz_artistid,
        "musicbrainz_albumartistid": f.musicbrainz_albumartistid,
        "artists": f.artists,
        "musicbrainz_albumid": f.musicbrainz_albumid,
        "musicbrainz_releasegroupid": f.musicbrainz_releasegroupid,
        "musicbrainz_trackid": f.musicbrainz_trackid,
        "acoustid_id": f.acoustid_id,
        "isrc": f.isrc,
        "originaldate": f.original_date,
        "genre": "; ".join(f.genres) or None,
        "artistsort": f.artist_sort,
        "albumartistsort": f.album_artist_sort,
        "albumsort": f.album_sort,
        "id3_version": f.id3_version,
    }

    metadata["quality_full"] = format_quality(metadata)
    return metadata


def detect_path_collision(
    destination_path: str | Path,
    existing_paths: set[str] | None = None,
) -> bool:
    """Checks if destination_path already exists on the filesystem or in an in-memory set."""
    p_str = str(destination_path)
    if existing_paths and p_str in existing_paths:
        return True
    try:
        return Path(p_str).exists()
    except (OSError, ValueError):
        return False


def _is_own_path(candidate: Path, own_path: str | Path | None) -> bool:
    """Checks if candidate refers to the same file as own_path."""
    if own_path is None:
        return False
    if os.path.normpath(str(candidate)) == os.path.normpath(str(own_path)):
        return True
    try:
        return candidate.samefile(own_path)
    except OSError as exc:
        logger.debug("samefile check failed for %s and %s: %s", candidate, own_path, exc)
        return False


def resolve_collision(
    destination_path: str | Path,
    existing_paths: set[str] | None = None,
    *,
    own_path: str | Path | None = None,
) -> Path:
    """Appends an incrementing counter (e.g. 'Song (1).flac') if a collision is detected."""
    dest = Path(destination_path)
    if _is_own_path(dest, own_path) or not detect_path_collision(dest, existing_paths):
        return dest

    parent = dest.parent
    stem = dest.stem
    suffix = dest.suffix

    counter = 1
    while True:
        candidate = parent / f"{stem} ({counter}){suffix}"
        if _is_own_path(candidate, own_path) or not detect_path_collision(candidate, existing_paths):
            return candidate
        counter += 1


def build_tags_to_write(
    metadata: Optional[dict[str, Any]] = None,
    req: Optional[dict[str, Any]] = None,
    audio_files_count: int = 1,
    *,
    artist: Optional[str] = None,
    album_artist: Optional[str] = None,
    album: Optional[str] = None,
    title: Optional[str] = None,
    date: Optional[str | int] = None,
    track_number: Optional[str | int] = None,
    total_tracks: Optional[str | int] = None,
    disc_number: Optional[str | int] = None,
    total_discs: Optional[str | int] = None,
    musicbrainz_artistid: Optional[str] = None,
    musicbrainz_albumartistid: Optional[str] = None,
    musicbrainz_albumid: Optional[str] = None,
    musicbrainz_releasegroupid: Optional[str] = None,
    musicbrainz_trackid: Optional[str] = None,
    acoustid_id: Optional[str] = None,
    isrc: Optional[str] = None,
) -> dict[str, Any]:
    """Constructs the canonical tag dictionary for writing audio tags.

    Shared by both the importer (acquisition_worker) and bulk library retag.
    ARTIST = track artist, ALBUMARTIST = album artist.
    """
    meta = metadata or {}
    tags: dict[str, Any] = {
        "artist": artist if artist is not None else ((req.get("artist") if req else None) or meta.get("artist")),
        "album": album if album is not None else ((req.get("album") or req.get("title") if req else None) or meta.get("album")),
        "title": title if title is not None else (meta.get("title") if audio_files_count > 1 else ((req.get("title") if req else None) or meta.get("title"))),
        "date": normalize_tag_date(date if date is not None else ((req.get("release_date") if req else None) or meta.get("year"))),
        "tracknumber": track_number if track_number is not None else meta.get("track_number"),
        "totaltracks": total_tracks if total_tracks is not None else meta.get("total_tracks"),
        "discnumber": disc_number if disc_number is not None else meta.get("disc_number"),
        "totaldiscs": total_discs if total_discs is not None else meta.get("total_discs"),
    }
    if album_artist is not None:
        tags["albumartist"] = album_artist
    elif meta.get("albumartist") or meta.get("album_artist"):
        tags["albumartist"] = meta.get("albumartist") or meta.get("album_artist")

    opt_fields = (
        ("musicbrainz_artistid", musicbrainz_artistid),
        ("musicbrainz_albumartistid", musicbrainz_albumartistid),
        ("musicbrainz_albumid", musicbrainz_albumid),
        ("musicbrainz_releasegroupid", musicbrainz_releasegroupid),
        ("musicbrainz_trackid", musicbrainz_trackid),
        ("acoustid_id", acoustid_id),
        ("isrc", isrc),
    )
    for key, val in opt_fields:
        if val is not None:
            tags[key] = val
        elif meta.get(key):
            tags[key] = meta.get(key)

    return tags


@dataclass
class _TagValues:
    title: Any = None
    artist: Any = None
    album: Any = None
    album_artist: Any = None
    date: Any = None
    track: Any = None
    total_tracks: Any = None
    disc: Any = None
    total_discs: Any = None
    mb_artist: Any = None
    mb_albumartist: Any = None
    mb_album: Any = None
    mb_releasegroup: Any = None
    mb_track: Any = None
    acoustid_id: Any = None
    isrc: Any = None
    original_date: Any = None
    genres: Any = None
    artist_sort: Any = None
    album_artist_sort: Any = None
    album_sort: Any = None


def _genre_list(val: Any) -> list[str] | None:
    """Normalize a genre value (string or sequence) into a list of stripped non-empty strings."""
    if val is None:
        return None
    if isinstance(val, str):
        return [part.strip() for part in val.split(";") if part.strip()]
    if isinstance(val, (list, tuple)):
        return [str(item).strip() for item in val if str(item).strip()]
    s = str(val).strip()
    return [s] if s else []


def _apply_vorbis_extra(audio: Any, vals: _TagValues) -> None:
    """Write or delete extra Vorbis comment fields (originaldate/year, genre, sort tags)."""
    if vals.original_date == "":
        for key in ("originaldate", "originalyear"):
            if key in audio:
                del audio[key]
    elif vals.original_date is not None:
        orig_str = str(vals.original_date)
        audio["originaldate"] = [orig_str]
        if len(orig_str) >= 4 and orig_str[:4].isdigit():
            audio["originalyear"] = [orig_str[:4]]

    if vals.genres is not None:
        if not vals.genres:
            if "genre" in audio:
                del audio["genre"]
        else:
            audio["genre"] = [str(g) for g in vals.genres]

    for key, val in (
        ("artistsort", vals.artist_sort),
        ("albumartistsort", vals.album_artist_sort),
        ("albumsort", vals.album_sort),
    ):
        if val == "":
            if key in audio:
                del audio[key]
        elif val is not None:
            audio[key] = [str(val)]


def _apply_id3_extra(tags: Any, vals: _TagValues) -> None:
    """Write or delete extra ID3 frames (TDOR, TCON, TSOP, TSO2, TSOA)."""
    if vals.original_date == "":
        tags.delall("TDOR")
        tags.delall("TORY")
    elif vals.original_date is not None:
        tags.setall("TDOR", [TDOR(encoding=3, text=[str(vals.original_date)])])

    if vals.genres is not None:
        if not vals.genres:
            tags.delall("TCON")
        else:
            tags.setall("TCON", [TCON(encoding=3, text=[str(g) for g in vals.genres])])

    for frame_id, frame_cls, val in (
        ("TSOP", TSOP, vals.artist_sort),
        ("TSO2", TSO2, vals.album_artist_sort),
        ("TSOA", TSOA, vals.album_sort),
    ):
        if val == "":
            tags.delall(frame_id)
        elif val is not None:
            tags.setall(frame_id, [frame_cls(encoding=3, text=[str(val)])])


def _apply_mp4_extra(audio: Any, vals: _TagValues) -> None:
    """Write or delete extra MP4 atoms (ORIGINALDATE, genre, soar, soaa, soal)."""
    orig_key = "----:com.apple.iTunes:ORIGINALDATE"
    if vals.original_date == "":
        if orig_key in audio:
            del audio[orig_key]
    elif vals.original_date is not None:
        audio[orig_key] = [str(vals.original_date).encode("utf-8")]

    if vals.genres is not None:
        if not vals.genres:
            if "\xa9gen" in audio:
                del audio["\xa9gen"]
        else:
            audio["\xa9gen"] = [str(g) for g in vals.genres]

    for key, val in (
        ("soar", vals.artist_sort),
        ("soaa", vals.album_artist_sort),
        ("soal", vals.album_sort),
    ):
        if val == "":
            if key in audio:
                del audio[key]
        elif val is not None:
            audio[key] = [str(val)]


def _write_flac_tags(  # noqa: C901
    path: Path,
    vals: _TagValues,
    cover_art_bytes: bytes | None = None,
) -> bool:
    audio = FLAC(str(path))
    if audio.tags is None:
        audio.add_tags()

    if vals.title is not None:
        audio["title"] = [str(vals.title)]
    if vals.artist is not None:
        audio["artist"] = [str(vals.artist)]
    if vals.album is not None:
        audio["album"] = [str(vals.album)]
    if vals.album_artist is not None:
        audio["albumartist"] = [str(vals.album_artist)]
    if vals.date is not None:
        audio["date"] = [str(vals.date)]
    if vals.track is not None:
        audio["tracknumber"] = [str(vals.track)]
    if vals.total_tracks == "":
        for key in ("totaltracks", "tracktotal"):
            if key in audio:
                del audio[key]
    elif vals.total_tracks is not None:
        audio["totaltracks"] = [str(vals.total_tracks)]
        audio["tracktotal"] = [str(vals.total_tracks)]
    if vals.disc is not None:
        audio["discnumber"] = [str(vals.disc)]
    if vals.total_discs is not None:
        audio["totaldiscs"] = [str(vals.total_discs)]
        audio["disctotal"] = [str(vals.total_discs)]
    if vals.mb_artist == "":
        if "musicbrainz_artistid" in audio:
            del audio["musicbrainz_artistid"]
    elif vals.mb_artist is not None:
        audio["musicbrainz_artistid"] = [str(vals.mb_artist)]
    if vals.mb_albumartist == "":
        if "musicbrainz_albumartistid" in audio:
            del audio["musicbrainz_albumartistid"]
    elif vals.mb_albumartist is not None:
        audio["musicbrainz_albumartistid"] = [str(vals.mb_albumartist)]
    if vals.mb_album == "":
        if "musicbrainz_albumid" in audio:
            del audio["musicbrainz_albumid"]
    elif vals.mb_album is not None:
        audio["musicbrainz_albumid"] = [str(vals.mb_album)]
    if vals.mb_releasegroup == "":
        if "musicbrainz_releasegroupid" in audio:
            del audio["musicbrainz_releasegroupid"]
    elif vals.mb_releasegroup is not None:
        audio["musicbrainz_releasegroupid"] = [str(vals.mb_releasegroup)]
    if vals.mb_track == "":
        if "musicbrainz_trackid" in audio:
            del audio["musicbrainz_trackid"]
    elif vals.mb_track is not None:
        audio["musicbrainz_trackid"] = [str(vals.mb_track)]
    if vals.acoustid_id is not None:
        audio["acoustid_id"] = [str(vals.acoustid_id)]
    if vals.isrc is not None:
        audio["isrc"] = [str(vals.isrc)]

    _apply_vorbis_extra(audio, vals)

    if cover_art_bytes:
        pic = Picture()
        pic.type = 3  # Cover (front)
        pic.mime = "image/png" if cover_art_bytes.startswith(b"\x89PNG") else "image/jpeg"
        pic.data = cover_art_bytes
        audio.clear_pictures()
        audio.add_picture(pic)

    audio.save()
    return True


def _write_mp3_trck(tags: Any, vals: _TagValues) -> None:
    """Write or clear the TRCK frame (including the total-tracks part)."""
    if vals.track is not None:
        track_val = f"{vals.track}/{vals.total_tracks}" if vals.total_tracks else str(vals.track)
        tags.setall("TRCK", [TRCK(encoding=3, text=[track_val])])
    elif vals.total_tracks == "":
        existing_trck = tags.getall("TRCK")
        if existing_trck:
            raw_trck = str(existing_trck[0].text[0]) if existing_trck[0].text else ""
            track_part = raw_trck.split("/", 1)[0].strip()
            if track_part:
                tags.setall("TRCK", [TRCK(encoding=3, text=[track_part])])
            else:
                tags.delall("TRCK")


def _write_mp3_tags(
    path: Path,
    vals: _TagValues,
    cover_art_bytes: bytes | None = None,
    id3_version: int = 4,
) -> bool:
    audio = MP3(str(path))
    if audio.tags is None:
        audio.add_tags()

    for frame_id, frame_cls, val in (
        ("TIT2", TIT2, vals.title),
        ("TPE1", TPE1, vals.artist),
        ("TALB", TALB, vals.album),
        ("TPE2", TPE2, vals.album_artist),
        ("TDRC", TDRC, vals.date),
        ("TSRC", TSRC, vals.isrc),
    ):
        if val is not None:
            audio.tags.setall(frame_id, [frame_cls(encoding=3, text=[str(val)])])
    _write_mp3_trck(audio.tags, vals)
    if vals.disc is not None:
        disc_val = f"{vals.disc}/{vals.total_discs}" if vals.total_discs else str(vals.disc)
        audio.tags.setall("TPOS", [TPOS(encoding=3, text=[disc_val])])
    txxx_frames = (
        ("TXXX:MusicBrainz Artist Id", "MusicBrainz Artist Id", vals.mb_artist),
        ("TXXX:MusicBrainz Album Artist Id", "MusicBrainz Album Artist Id", vals.mb_albumartist),
        ("TXXX:MusicBrainz Album Id", "MusicBrainz Album Id", vals.mb_album),
        ("TXXX:MusicBrainz Release Group Id", "MusicBrainz Release Group Id", vals.mb_releasegroup),
        ("TXXX:Acoustid Id", "Acoustid Id", vals.acoustid_id),
    )
    for tag_id, desc, val in txxx_frames:
        if val == "":
            audio.tags.delall(tag_id)
        elif val is not None:
            audio.tags.setall(tag_id, [TXXX(encoding=3, desc=desc, text=[str(val)])])
    if vals.mb_track == "":
        audio.tags.delall("UFID:http://musicbrainz.org")
    elif vals.mb_track is not None:
        audio.tags.setall(
            "UFID:http://musicbrainz.org",
            [UFID(owner="http://musicbrainz.org", data=str(vals.mb_track).encode("ascii"))],
        )

    _apply_id3_extra(audio.tags, vals)

    if cover_art_bytes:
        mime = "image/png" if cover_art_bytes.startswith(b"\x89PNG") else "image/jpeg"
        audio.tags.setall(
            "APIC",
            [APIC(encoding=3, mime=mime, type=3, desc="Cover", data=cover_art_bytes)],
        )

    v2_ver = 3 if id3_version == 3 else 4
    if v2_ver == 3:
        # update_to_v23() drops the v2.4-only sort frames; iTunes writes them in v2.3, so keep them.
        kept_sort = [fr for fid in ("TSOP", "TSOA") for fr in audio.tags.getall(fid)]
        audio.tags.delall("TSOP")
        audio.tags.delall("TSOA")
        audio.tags.update_to_v23()
        for fr in kept_sort:
            audio.tags.add(fr)
    audio.save(v2_version=v2_ver)
    return True


def _write_mp4_tags(  # noqa: C901
    path: Path,
    vals: _TagValues,
    cover_art_bytes: bytes | None = None,
) -> bool:
    audio = MP4(str(path))
    if audio.tags is None:
        audio.add_tags()

    if vals.title is not None:
        audio["\xa9nam"] = [str(vals.title)]
    if vals.artist is not None:
        audio["\xa9ART"] = [str(vals.artist)]
    if vals.album is not None:
        audio["\xa9alb"] = [str(vals.album)]
    if vals.album_artist is not None:
        audio["aART"] = [str(vals.album_artist)]
    if vals.date is not None:
        audio["\xa9day"] = [str(vals.date)]

    if vals.track is not None:
        try:
            trkn_num = int(vals.track)
            trkn_total = int(vals.total_tracks) if vals.total_tracks else 0
            audio["trkn"] = [(trkn_num, trkn_total)]
        except (ValueError, TypeError):
            pass
    elif vals.total_tracks == "" and "trkn" in audio and audio["trkn"]:
        audio["trkn"] = [(audio["trkn"][0][0], 0)]

    if vals.disc is not None:
        try:
            disc_num = int(vals.disc)
            disc_total = int(vals.total_discs) if vals.total_discs else 0
            audio["disk"] = [(disc_num, disc_total)]
        except (ValueError, TypeError):
            pass

    if vals.mb_artist == "":
        if "----:com.apple.iTunes:MusicBrainz Artist Id" in audio:
            del audio["----:com.apple.iTunes:MusicBrainz Artist Id"]
    elif vals.mb_artist is not None:
        audio["----:com.apple.iTunes:MusicBrainz Artist Id"] = [str(vals.mb_artist).encode("utf-8")]
    if vals.mb_albumartist == "":
        if "----:com.apple.iTunes:MusicBrainz Album Artist Id" in audio:
            del audio["----:com.apple.iTunes:MusicBrainz Album Artist Id"]
    elif vals.mb_albumartist is not None:
        audio["----:com.apple.iTunes:MusicBrainz Album Artist Id"] = [str(vals.mb_albumartist).encode("utf-8")]
    for mp4_key, val in (
        ("----:com.apple.iTunes:MusicBrainz Album Id", vals.mb_album),
        ("----:com.apple.iTunes:MusicBrainz Release Group Id", vals.mb_releasegroup),
        ("----:com.apple.iTunes:MusicBrainz Track Id", vals.mb_track),
    ):
        if val == "":
            if mp4_key in audio:
                del audio[mp4_key]
        elif val is not None:
            audio[mp4_key] = [str(val).encode("utf-8")]
    if vals.acoustid_id is not None:
        audio["----:com.apple.iTunes:Acoustid Id"] = [str(vals.acoustid_id).encode("utf-8")]
    if vals.isrc is not None:
        audio["----:com.apple.iTunes:ISRC"] = [str(vals.isrc).encode("utf-8")]

    _apply_mp4_extra(audio, vals)

    if cover_art_bytes:
        img_fmt = (
            MP4Cover.FORMAT_PNG
            if cover_art_bytes.startswith(b"\x89PNG")
            else MP4Cover.FORMAT_JPEG
        )
        audio["covr"] = [MP4Cover(cover_art_bytes, imageformat=img_fmt)]

    audio.save()
    return True


def _write_ogg_tags(  # noqa: C901
    path: Path,
    vals: _TagValues,
    cover_art_bytes: bytes | None = None,
) -> bool:
    suffix = path.suffix.lower()
    if suffix == ".opus":
        audio = OggOpus(str(path))
    else:
        audio = OggVorbis(str(path))

    if audio.tags is None:
        audio.add_tags()

    if vals.title is not None:
        audio["title"] = [str(vals.title)]
    if vals.artist is not None:
        audio["artist"] = [str(vals.artist)]
    if vals.album is not None:
        audio["album"] = [str(vals.album)]
    if vals.album_artist is not None:
        audio["albumartist"] = [str(vals.album_artist)]
    if vals.date is not None:
        audio["date"] = [str(vals.date)]
    if vals.track is not None:
        audio["tracknumber"] = [str(vals.track)]
    if vals.total_tracks == "":
        for key in ("totaltracks", "tracktotal"):
            if key in audio:
                del audio[key]
    elif vals.total_tracks is not None:
        audio["totaltracks"] = [str(vals.total_tracks)]
        audio["tracktotal"] = [str(vals.total_tracks)]
    if vals.disc is not None:
        audio["discnumber"] = [str(vals.disc)]
    if vals.total_discs is not None:
        audio["totaldiscs"] = [str(vals.total_discs)]
        audio["disctotal"] = [str(vals.total_discs)]
    if vals.mb_artist == "":
        if "musicbrainz_artistid" in audio:
            del audio["musicbrainz_artistid"]
    elif vals.mb_artist is not None:
        audio["musicbrainz_artistid"] = [str(vals.mb_artist)]
    if vals.mb_albumartist == "":
        if "musicbrainz_albumartistid" in audio:
            del audio["musicbrainz_albumartistid"]
    elif vals.mb_albumartist is not None:
        audio["musicbrainz_albumartistid"] = [str(vals.mb_albumartist)]
    if vals.mb_album == "":
        if "musicbrainz_albumid" in audio:
            del audio["musicbrainz_albumid"]
    elif vals.mb_album is not None:
        audio["musicbrainz_albumid"] = [str(vals.mb_album)]
    if vals.mb_releasegroup == "":
        if "musicbrainz_releasegroupid" in audio:
            del audio["musicbrainz_releasegroupid"]
    elif vals.mb_releasegroup is not None:
        audio["musicbrainz_releasegroupid"] = [str(vals.mb_releasegroup)]
    if vals.mb_track == "":
        if "musicbrainz_trackid" in audio:
            del audio["musicbrainz_trackid"]
    elif vals.mb_track is not None:
        audio["musicbrainz_trackid"] = [str(vals.mb_track)]
    if vals.acoustid_id is not None:
        audio["acoustid_id"] = [str(vals.acoustid_id)]
    if vals.isrc is not None:
        audio["isrc"] = [str(vals.isrc)]

    _apply_vorbis_extra(audio, vals)

    if cover_art_bytes:
        pic = Picture()
        pic.type = 3
        pic.mime = "image/png" if cover_art_bytes.startswith(b"\x89PNG") else "image/jpeg"
        pic.data = cover_art_bytes
        audio["metadata_block_picture"] = [base64.b64encode(pic.write()).decode("ascii")]

    audio.save()
    return True


def write_audio_tags(
    file_path: str | Path,
    tags: dict[str, Any],
    cover_art_bytes: bytes | None = None,
    *,
    id3_version: int = 4,
) -> bool:
    """Writes normalized audio metadata tags and optional cover artwork to an audio file.

    Supports FLAC, MP3 (ID3v2.4 or v2.3), M4A/AAC/MP4, and Ogg/Opus containers.
    Returns True on success, or False if the file is invalid or tagging encounters an error.
    """
    try:
        path = Path(file_path).resolve()
        if not path.is_file():
            logger.warning("Tag writing target is not a regular file: %s", file_path)
            return False

        suffix = path.suffix.lower()

        # Extract normalized tag values with sensible aliases
        t_title = tags.get("title")
        t_artist = tags.get("artist")
        t_album = tags.get("album")
        t_album_artist = tags.get("albumartist") or tags.get("album_artist") or tags.get("artist")
        t_date = tags.get("date") or tags.get("release_date") or tags.get("year")
        t_track = tags.get("tracknumber") or tags.get("track_number")
        t_total_tracks = tags.get("totaltracks")
        if t_total_tracks is None:
            t_total_tracks = tags.get("total_tracks")
        t_disc = tags.get("discnumber") or tags.get("disc_number")
        t_total_discs = tags.get("totaldiscs") or tags.get("total_discs")
        mb_artist = tags.get("musicbrainz_artistid")
        mb_albumartist = tags.get("musicbrainz_albumartistid")
        mb_album = tags.get("musicbrainz_albumid")
        mb_releasegroup = tags.get("musicbrainz_releasegroupid")
        mb_track = tags.get("musicbrainz_trackid")
        tag_acoustid_id = tags.get("acoustid_id")
        tag_isrc = tags.get("isrc")
        t_original_date = tags.get("originaldate")
        if t_original_date is None:
            t_original_date = tags.get("original_date")
        t_genres_raw = tags.get("genre")
        if t_genres_raw is None:
            t_genres_raw = tags.get("genres")
        t_genres = _genre_list(t_genres_raw)
        t_artist_sort = tags.get("artistsort")
        t_album_artist_sort = tags.get("albumartistsort")
        t_album_sort = tags.get("albumsort")

        vals = _TagValues(
            title=t_title,
            artist=t_artist,
            album=t_album,
            album_artist=t_album_artist,
            date=t_date,
            track=t_track,
            total_tracks=t_total_tracks,
            disc=t_disc,
            total_discs=t_total_discs,
            mb_artist=mb_artist,
            mb_albumartist=mb_albumartist,
            mb_album=mb_album,
            mb_releasegroup=mb_releasegroup,
            mb_track=mb_track,
            acoustid_id=tag_acoustid_id,
            isrc=tag_isrc,
            original_date=t_original_date,
            genres=t_genres,
            artist_sort=t_artist_sort,
            album_artist_sort=t_album_artist_sort,
            album_sort=t_album_sort,
        )

        # 1. FLAC
        if suffix == ".flac":
            return _write_flac_tags(path, vals, cover_art_bytes)

        # 2. MP3
        elif suffix == ".mp3":
            return _write_mp3_tags(path, vals, cover_art_bytes, id3_version=id3_version)

        # 3. MP4 / M4A / AAC
        elif suffix in (".m4a", ".aac", ".mp4"):
            return _write_mp4_tags(path, vals, cover_art_bytes)

        # 4. Ogg Vorbis or Ogg Opus
        elif suffix in (".ogg", ".opus"):
            return _write_ogg_tags(path, vals, cover_art_bytes)

        else:
            logger.warning("Unsupported audio container for tag writing: %s", suffix)
            return False

    except (mutagen.MutagenError, OSError) as e:
        logger.warning("Error writing audio tags to %s: %s", file_path, e)
        return False
    except Exception as e:
        logger.warning("Unexpected error writing audio tags to %s: %s", file_path, e)
        return False


def embed_album_artwork(file_path: str | Path, image_data: bytes, *, id3_version: int = 4) -> bool:
    """Embeds cover artwork directly into an audio file without changing existing tags.

    Supports FLAC, MP3, M4A/AAC/MP4, and Ogg/Opus containers.
    Returns True on success, or False if embedding encounters an error.
    """
    if not image_data:
        logger.warning("Cannot embed empty image data into %s", file_path)
        return False
    return write_audio_tags(file_path=file_path, tags={}, cover_art_bytes=image_data, id3_version=id3_version)


MAX_ARCHIVE_UNCOMPRESSED_BYTES = 10 * 1024**3
MAX_ARCHIVE_MEMBERS = 5000
MAX_ARCHIVE_RATIO = 200
ARCHIVE_RATIO_MIN_COMPRESSED = 1024 * 1024


class ArchiveLimitError(ValueError):
    """An archive exceeds the bomb limits or contains a forbidden member type (symlink/hardlink)."""


def _check_archive_limits(count: int, total: int, kind: str) -> None:
    if count > MAX_ARCHIVE_MEMBERS:
        raise ArchiveLimitError(f"{kind} archive has {count} members (limit {MAX_ARCHIVE_MEMBERS})")
    if total > MAX_ARCHIVE_UNCOMPRESSED_BYTES:
        raise ArchiveLimitError(
            f"{kind} archive uncompressed size {total} bytes exceeds limit {MAX_ARCHIVE_UNCOMPRESSED_BYTES}"
        )


def extract_archive(archive_path: Path | str, target_dir: Path | str) -> list[Path]:  # noqa: C901
    """Extracts an archive (.zip, .tar, .tar.gz, .tgz, .tar.bz2) safely into target_dir.

    Validates that target_dir exists and protects against path traversal attacks.
    Returns a sorted list of discovered audio files matching AUDIO_EXTENSIONS.
    """
    archive = Path(archive_path).resolve()
    if not archive.is_file():
        raise FileNotFoundError(f"Archive file not found: {archive}")

    target = Path(target_dir).resolve()
    if not target.exists():
        raise FileNotFoundError(f"Target directory does not exist: {target}")
    if not target.is_dir():
        raise NotADirectoryError(f"Target path is not a directory: {target}")

    name = archive.name.lower()
    if name.endswith(".zip"):
        with zipfile.ZipFile(archive, "r") as zf:
            infos = zf.infolist()
            _check_archive_limits(len(infos), sum(m.file_size for m in infos), "zip")
            for member in infos:
                if member.compress_size > ARCHIVE_RATIO_MIN_COMPRESSED and member.file_size > member.compress_size * MAX_ARCHIVE_RATIO:
                    raise ArchiveLimitError(
                        f"zip member {member.filename} compression ratio exceeds {MAX_ARCHIVE_RATIO}:1"
                    )
                if stat.S_ISLNK((member.external_attr >> 16) & 0xFFFF):
                    raise ArchiveLimitError(f"zip archive contains a symlink member: {member.filename}")
                norm_name = member.filename.replace("\\", "/")
                member_target = (target / norm_name).resolve()
                if not member_target.is_relative_to(target):
                    raise ValueError(f"Path traversal detected in zip archive: {member.filename}")
            zf.extractall(target)
    elif (
        name.endswith(".tar.gz")
        or name.endswith(".tgz")
        or name.endswith(".tar.bz2")
        or name.endswith(".tar")
    ):
        with tarfile.open(archive, "r:*") as tf:
            members = tf.getmembers()
            _check_archive_limits(len(members), sum(m.size for m in members if m.isreg()), "tar")
            for member in members:
                norm_name = member.name.replace("\\", "/")
                member_target = (target / norm_name).resolve()
                if not member_target.is_relative_to(target):
                    raise ValueError(f"Path traversal detected in tar archive: {member.name}")
            try:
                tf.extractall(target, filter="data")
            except (tarfile.FilterError, tarfile.TarError) as e:
                raise ValueError(f"Unsafe tar archive extraction failed: {e}") from e
    else:
        raise ValueError(f"Unsupported archive format: {archive.name}")

    extracted_audio: list[Path] = []
    for root, dirs, files in os.walk(str(target)):
        dirs[:] = [d for d in dirs if not is_system_dirname(d)]
        for f in files:
            if is_system_filename(f):
                continue
            f_path = Path(root) / f
            if f_path.suffix.lower() in AUDIO_EXTENSIONS:
                extracted_audio.append(f_path)

    return sorted(extracted_audio)


_fingerprint_warned = False

# AcoustID allows ~3 requests/second; keep calls at least this far apart (tests monkeypatch to 0).
ACOUSTID_MIN_INTERVAL_SECONDS = 0.34
_acoustid_rate_lock = threading.Lock()
_acoustid_last_call = 0.0


def _acoustid_rate_limit() -> None:
    """Blocks until at least ACOUSTID_MIN_INTERVAL_SECONDS has passed since the previous AcoustID call."""
    global _acoustid_last_call
    with _acoustid_rate_lock:
        wait = ACOUSTID_MIN_INTERVAL_SECONDS - (time.monotonic() - _acoustid_last_call)
        if wait > 0:
            time.sleep(wait)
        _acoustid_last_call = time.monotonic()


def _warn_fingerprint_unavailable(reason: str) -> None:
    """Logs once per process why audio fingerprinting cannot run, instead of failing silently on every call."""
    global _fingerprint_warned
    if _fingerprint_warned:
        return
    _fingerprint_warned = True
    logger.warning("Audio fingerprinting is unavailable: %s. AcoustID lookups will return no match.", reason)


def fingerprint_audio_file(
    file_path: str | Path,
    api_key: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """Calculates Chromaprint fingerprint and looks up match via AcoustID API on demand.

    Safely handles missing acoustid package or fpcalc binary without raising.
    """
    path = Path(file_path).resolve()
    if not path.is_file():
        logger.warning("fingerprint_audio_file: File not found: %s", path)
        return None

    try:
        import acoustid
    except ImportError as exc:
        _warn_fingerprint_unavailable("the pyacoustid package is not installed (%s)" % exc)
        return None

    if not api_key:
        logger.debug("fingerprint_audio_file: No acoustid_api_key configured.")
        return None

    try:
        # force_fpcalc: pyacoustid otherwise prefers its audioread decoder when the chromaprint library is present,
        # and audioread has no backend in the slim image (no ffmpeg/gstreamer), so every fingerprint would fail.
        _acoustid_rate_limit()
        results = acoustid.match(api_key, str(path), force_fpcalc=True)
        for score, recording_id, title, artist in results:
            return {
                "score": float(score),
                "recording_id": str(recording_id),
                "title": str(title) if title else None,
                "artist": str(artist) if artist else None,
            }
        return None
    except Exception as exc:
        if type(exc).__name__ == "NoBackendError":
            # pyacoustid raises this when neither the chromaprint library nor the fpcalc binary is available.
            _warn_fingerprint_unavailable("the chromaprint 'fpcalc' binary / library was not found (install chromaprint)")
            return None
        logger.warning("fingerprint_audio_file: AcoustID match failed for %s: %s", path, exc)
        return None


VERIFY_MIN_SCORE = 0.80  # mirrors track_matching.FINGERPRINT_MIN_SCORE (not imported: avoids an import cycle)


class FingerprintUnavailable(RuntimeError):
    """pyacoustid is not installed or no fpcalc backend exists, so nothing can be fingerprinted."""


def _lookup_result(status: str, duration: Any, fp: Any, matches: list[dict[str, Any]], error: Optional[str]) -> dict[str, Any]:
    return {"status": status, "duration": duration, "fingerprint": fp, "matches": matches, "error": error}


def _join_artists(artists: Any) -> str | None:
    if not artists:
        return None
    parts: list[str] = []
    for artist in artists:
        name = artist.get("name")
        if name:
            parts.append(str(name))
        joinphrase = artist.get("joinphrase")
        if joinphrase:
            parts.append(str(joinphrase))
    return "".join(parts) or None


def _collect_matches(response: Any) -> list[dict[str, Any]]:
    """Matches at or above VERIFY_MIN_SCORE, one per recording id (best score), sorted best first."""
    if not isinstance(response, dict) or response.get("status") != "ok":
        import acoustid

        error_info = response.get("error") if isinstance(response, dict) else None
        message = error_info.get("message") if isinstance(error_info, dict) else None
        if not message:
            status = response.get("status") if isinstance(response, dict) else type(response).__name__
            message = f"status: {status}"
        raise acoustid.WebServiceError(message)
    best: dict[str, dict[str, Any]] = {}
    for result in response.get("results") or []:
        aid_raw = result.get("id")
        acoustid_id = str(aid_raw) if aid_raw else None
        raw_score = result.get("score")
        if raw_score is None:
            continue
        score = float(raw_score)
        if score < VERIFY_MIN_SCORE:
            continue
        for recording in result.get("recordings") or []:
            rid_raw = recording.get("id")
            if not rid_raw:
                continue
            rid = str(rid_raw)
            if rid in best and best[rid]["score"] >= score:
                continue
            title = recording.get("title")
            best[rid] = {
                "acoustid_id": acoustid_id,
                "recording_id": rid,
                "title": str(title) if title else None,
                "artist": _join_artists(recording.get("artists")),
                "score": score,
            }
    return sorted(best.values(), key=lambda m: m["score"], reverse=True)


def fingerprint_and_lookup(file_path: str | Path, api_key: str) -> dict[str, Any]:
    """Fingerprints a file with fpcalc and looks the fingerprint up on AcoustID.

    Returns ``{status, duration, fingerprint, matches, error}`` where status is ``ok`` (>=1 match),
    ``no_result`` or ``error``. Raises FingerprintUnavailable when pyacoustid / fpcalc cannot run at all.
    """
    path = Path(file_path)
    try:
        import acoustid
    except ImportError as exc:
        _warn_fingerprint_unavailable("the pyacoustid package is not installed (%s)" % exc)
        raise FingerprintUnavailable("pyacoustid is not installed") from exc

    try:
        duration, fp = acoustid.fingerprint_file(str(path), force_fpcalc=True)
    except acoustid.NoBackendError as exc:
        _warn_fingerprint_unavailable("the chromaprint 'fpcalc' binary / library was not found (install chromaprint)")
        raise FingerprintUnavailable("fpcalc backend not found") from exc
    except acoustid.FingerprintGenerationError as exc:
        logger.warning("fingerprint_and_lookup: could not fingerprint %s: %s", path, exc)
        return _lookup_result("error", None, None, [], str(exc)[:200] or "fingerprint generation failed")
    if isinstance(fp, bytes):
        fp = fp.decode("ascii")

    _acoustid_rate_limit()
    try:
        response = acoustid.lookup(api_key, fp, duration)
        matches = _collect_matches(response)
    except acoustid.WebServiceError as exc:
        logger.warning("fingerprint_and_lookup: AcoustID lookup failed for %s: %s", path, exc)
        return _lookup_result("error", duration, fp, [], str(exc)[:200] or "AcoustID lookup failed")
    return _lookup_result("ok" if matches else "no_result", duration, fp, matches, None)

