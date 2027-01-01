"""Import pipeline mixin and data structures for AcquisitionWorker."""

from __future__ import annotations

import fnmatch
import json
import logging
import os
import re
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any, Optional

import httpx

from trackseerr import activity_service, delay_gate, issue_autoclose
from trackseerr.held_song_catalog import add_wanted_song_from_musicbrainz
from trackseerr.acquisition_coordinator import (
    _text_has_extra_recording_version as _shared_text_has_extra_recording_version,
    _to_quality_profile,
)
from trackseerr.clients.acquisition import is_torrent_driver_type
from trackseerr.clients.mbid_enricher import VARIOUS_ARTISTS_MBID
from trackseerr.mb_metadata_store import get_shared_enricher
from trackseerr.clients.plex import PlexClient
from trackseerr.media_servers import as_media_server
from trackseerr.media_servers.refresh_scheduler import request_library_refresh
from trackseerr.media_servers.song_scoring import version_words
from trackseerr.download_folder_cleanup import prune_empty_parents
from trackseerr.download_roots import allowed_roots_for_client
from trackseerr.import_security import (
    clear_exec_bits,
    quarantine_files,
    verify_files,
)
from trackseerr.recycle_bin import (
    DisposeResult,
    effective_quarantine_path,
    restore_recycled,
)
from trackseerr.import_quality_check import CHECK_OFF, check_files, normalize_check_mode
from trackseerr.item_history import TRIGGER_ISSUE, TRIGGER_MANUAL, download_trigger_kwargs, emit
from trackseerr.library_health import clear_weak_match, record_weak_match
from trackseerr.library_monitoring import NATIVE_MONITOR_OPTIONS
from trackseerr.library import (
    build_tags_to_write,
    embed_album_artwork,
    inspect_audio_file,
    resolve_collision,
    write_audio_tags,
)
from trackseerr.tag_profile import id3_version_for, tag_extras
from trackseerr.tag_recipe import (
    catalog_tags_for_import,
    clear_unlinked_catalog_tags,
    import_enricher,
    keep_credited_artist_names,
)
from trackseerr.track_credits import tag_credit_style
from trackseerr.models import (
    DownloadStatus,
    IssueType,
    NotificationEvent,
    RequestStatus,
)
from trackseerr.naming import build_track_path
from trackseerr.artist_folders import resolve_artist_folder
from trackseerr.track_credits import naming_credits
from trackseerr.notifications import (
    build_import_completed_payload,
    imported_album_folder,
    notification_dispatcher,
)
from trackseerr.read_only import is_read_only, log_blocked
from trackseerr.redaction import safe_exc
from trackseerr.lidarr_release import norm_title, titles_match
from trackseerr.quality import QualityProfile, evaluate_release, parse_release_title
from trackseerr.upgrade_floor import current_upgrade_floor
from trackseerr.pack_index import clean_pool_title
from trackseerr.storage import Database, clean_library_name
from trackseerr.system_paths import is_system_dirname

from trackseerr.import_files import (
    _is_safe_cover_url,
    effective_import_mode,
    place_audio_file,
    prepare_file_for_tagging,
    translate_remote_path,
)
from trackseerr.seed_safety import (
    settle_transfer_after_import,
)
from trackseerr.track_matching import (
    MATCH_STRONG,
    _durations_conflict,
    _effective_file_title,
    _fingerprint_fallback_match_explained,
    candidate_artist_ids,
    download_artist_id,
    find_fileless_equivalent,
    find_owned_equivalent,
    find_owned_for_item,
    fingerprint_verdict,
    reconcile_audio_file_to_track_explained,
    resolve_download_expected_tracks,
    same_song_title,
    wanted_song,
)
from trackseerr.wrong_files import _is_dj_mix_album

logger = logging.getLogger(__name__)

_VA_ARTIST_NAMES = frozenset({"various artists", "various", "va"})


def _non_va_artist(*candidates: Any) -> Optional[str]:
    """Return the first non-empty artist candidate that is not a Various Artists placeholder."""
    for candidate in candidates:
        if candidate and clean_library_name(str(candidate)) not in _VA_ARTIST_NAMES:
            return str(candidate)
    return None


def _apply_catalog_album(
    metadata: dict[str, Any],
    album: dict[str, Any],
    artist: Optional[dict[str, Any]],
    media_settings: Optional[dict[str, Any]] = None,
    db: Optional[Database] = None,
) -> None:
    """Re-labels a catalog-matched file with the catalog album/artist so compilation tags can't misfile it.

    The artist's existing folder (when ``rename_artist_folders`` is off) is kept, so a new album lands beside the old ones.
    """
    metadata["album"] = album["title"]
    if artist:
        metadata["artist"] = artist["name"]
        metadata["album_artist"] = artist["name"]
        metadata["artist_folder"] = resolve_artist_folder(db, artist, media_settings or {})
    if album.get("year"):
        metadata["release_year"] = metadata["year"] = album["year"]
    else:
        for key in ("release_year", "year"):
            if key in metadata and metadata[key] in ("", None):
                del metadata[key]
    is_compilation = str(album.get("album_type") or "").lower() == "compilation"
    metadata["is_compilation"] = metadata["compilation"] = is_compilation
    # Only a catalog compilation keeps an album type: a plain type would add a " - album" folder suffix, and a stale
    # compilation type from the file's tags would still trigger the Various Artists layout.
    if is_compilation:
        metadata["album_type"] = "compilation"
    else:
        metadata.pop("album_type", None)


def _existing_folder_for_tags(
    db: Database,
    metadata: dict[str, Any],
    media_settings: dict[str, Any],
) -> Optional[str]:
    """Finds existing library artist folder for uncatalogued track tags when rename_artist_folders is off."""
    if media_settings.get("rename_artist_folders"):
        return None
    if metadata.get("is_compilation"):
        return None
    try:
        artist = None
        mbid = metadata.get("musicbrainz_albumartistid") or metadata.get("musicbrainz_artistid")
        if mbid:
            artist = db.get_library_artist_by_mbid(str(mbid))
        if not artist:
            name = metadata.get("album_artist") or metadata.get("artist")
            if name:
                name_str = str(name)
                artist = db.get_library_artist_by_name(name_str)
                if not artist and "&" in name_str:
                    artist = db.get_library_artist_by_name(name_str.replace("&", "and"))
                if not artist and re.search(r"\band\b", name_str, flags=re.IGNORECASE):
                    artist = db.get_library_artist_by_name(re.sub(r"\band\b", "&", name_str, flags=re.IGNORECASE))
        if artist:
            return resolve_artist_folder(db, artist, media_settings)
    except sqlite3.Error as e:
        logger.warning("Failed to lookup existing artist folder for tags: %s", e)
    return None



def _quality_from_codec(meta: dict[str, Any]) -> Optional[str]:
    """Quality id for a file whose title said nothing, from its mutagen codec/bitrate (None when unrecognised)."""
    codec = str(meta.get("codec", "")).upper()
    bits = meta.get("bits_per_sample") or 16
    raw_br = meta.get("bitrate") or 320
    kbps = raw_br / 1000 if raw_br > 1000 else raw_br
    if codec == "FLAC":
        return "FLAC 24bit" if bits > 16 else "FLAC 16bit"
    if codec == "ALAC":
        return "ALAC"
    if codec in ("WAV", "AIFF"):
        return "WAV/AIFF"
    if codec == "OPUS":
        return "Opus"
    if codec in ("VORBIS", "OGG"):
        return "OGG Vorbis"
    if codec == "MP3":
        return "MP3 320" if kbps >= 310 else "MP3 192"
    if codec in ("AAC", "M4A"):
        return "AAC 256" if kbps >= 240 or not meta.get("bitrate") else "AAC (other)"
    return None


def _scan_monitor_option(media_settings: dict[str, Any]) -> str:
    """Monitor option for artists created by an import: the configured scan default, never the model default ``all``."""
    option = str(media_settings.get("scan_monitor_option") or "existing")
    return option if option in NATIVE_MONITOR_OPTIONS else "existing"


def _is_issue_driven_replacement(db: Any, download_id: Optional[str], issue_driven: bool) -> bool:
    """True when the replacement was initiated manually or for an issue (not an automatic cutoff upgrade)."""
    if issue_driven or not download_id:
        return issue_driven
    try:
        if db.get_download_replacement_issue(download_id):
            return True
        if db.get_download_grab_trigger(download_id) in (TRIGGER_MANUAL, TRIGGER_ISSUE):
            return True
    except sqlite3.Error as exc:
        logger.warning("Could not check issue-driven replacement state for %s: %s", download_id, safe_exc(exc))
    return False


def record_import_events(
    db: Any,
    item: dict[str, Any],
    track_id: str,
    placed: Path,
    quality: Optional[str],
    meta: dict[str, Any],
    replaced_rows: list[dict[str, Any]],
    *,
    issue_driven: bool = False,
) -> None:
    """``imported`` for a freshly linked file, plus ``upgraded`` (old -> new quality) when it replaced other files."""
    download_id = str(item.get("id") or "") or None
    provenance = download_trigger_kwargs(db, download_id)
    codec = meta.get("codec") or placed.suffix.lstrip(".").upper()
    common: dict[str, Any] = {
        "track_id": track_id, "request_id": item.get("request_id"), "download_id": download_id, **provenance,
    }
    details: dict[str, Any] = {
        "path": str(placed),
        "quality": quality,
        "codec": codec,
        "release": item.get("title"),
    }
    skipped = item.get("skipped_files")
    if skipped:
        details["skipped_other_files"] = len(skipped)
        details["note"] = f"Skipped {len(skipped)} other files in {item.get('title')}: not the wanted song"
    emit(
        db, "imported", message=f"Imported {placed.name}",
        details=details, **common,
    )
    if replaced_rows:
        old_quality = ", ".join(dict.fromkeys(str(r.get("quality_name") or "Unknown") for r in replaced_rows))
        emit(
            db, "upgraded", message=f"{old_quality} -> {quality}",
            details={"from_quality": old_quality, "to_quality": quality, "release": item.get("title")}, **common,
        )
        issue_autoclose.resolve_after_replacement(
            db,
            track_id,
            old_quality,
            quality,
            codec,
            download_id,
            issue_driven=_is_issue_driven_replacement(db, download_id, issue_driven),
        )


_download_artist_id = download_artist_id

_DISC_DIR_RE = re.compile(r"^(cd|disc|disk)\s*\d+$", re.IGNORECASE)


@dataclass(frozen=True)
class _PollContext:
    """Settings and clients snapshot for a single acquisition poll pass."""

    media_settings: dict[str, Any]
    write_tags: bool
    embed_art: bool
    save_cover: bool
    plex_client: Optional[PlexClient]
    lidarr_mode: bool


_SOURCE_WAIT_PREFIX = "Waiting for files to appear"
_SYNC_WAIT_PREFIX = "Waiting for files to finish syncing"
_SELECTED_GAVE_UP_PREFIX = "Selected file still missing"
NOT_BETTER_DISCARD_MESSAGE = "Not better than the file you already have — discarded"
_SYNC_WAIT_TIMEOUT = timedelta(hours=6)
_SOURCE_WAIT_TIMEOUT = _SYNC_WAIT_TIMEOUT
_SYNC_SETTLE_SECONDS = 60.0
_MIN_SELECTED_AUDIO_BYTES = 64 * 1024
# In-progress sync/download file names (matched lowercased); a folder holding any of these is still arriving.
_SYNC_TEMP_PATTERNS = (
    ".syncthing.*.tmp",
    "~syncthing~*.tmp",
    "*.part",
    "*.partial",
    "*.!qb",
    "*.!sync",
    "*.crdownload",
    "*.tmp",
)


@dataclass
class _ImportJob:
    """State across import pipeline phases for a single completed download."""

    item: dict[str, Any]
    download_id: Any
    client_id: Any
    client_config: dict[str, Any]
    driver: Any
    driver_type: str
    import_mode: str
    status_dict: dict[str, Any]
    target_lookup: Any
    db: Optional[Database] = None
    source_mapped: bool = False  # a remote path mapping rewrote the client's source path
    audio_files: list[Path] = field(default_factory=list)
    probes: dict[str, Any] = field(default_factory=dict)
    req: Optional[dict[str, Any]] = None
    cover_bytes: Optional[bytes] = None
    target_album: Optional[dict[str, Any]] = None
    root_path: Optional[Path] = None
    expected_tracks: list[dict[str, Any]] = field(default_factory=list)
    remaining_expected_tracks: list[dict[str, Any]] = field(default_factory=list)
    imported_paths: list[str] = field(default_factory=list)
    held_files: list[str] = field(default_factory=list)
    held_meta: dict[str, dict[str, Any]] = field(default_factory=dict)
    wrong_song_files: dict[str, dict[str, Any]] = field(default_factory=dict)
    acoustid_ids: dict[str, str] = field(default_factory=dict)
    duplicate_files: list[str] = field(default_factory=list)
    skipped_files: list[str] = field(default_factory=list)
    held_msg: Optional[str] = None
    placed_to_track: dict[str, dict[str, Any]] = field(default_factory=dict)
    recycled_in_place: dict[str, tuple[DisposeResult, dict[str, Any]]] = field(default_factory=dict)
    last_metadata: dict[str, Any] = field(default_factory=dict)
    replaced_kept: list[str] = field(default_factory=list)
    replaced_retired: list[str] = field(default_factory=list)
    replacement_issue_id: Optional[str] = None
    target_summary: Optional[str] = None
    should_keep_seeding: bool = False
    duplicate_owned_title: Optional[str] = None
    duplicate_owned_track_id: Optional[str] = None
    selected_track_match: Optional[tuple[Path, dict[str, Any]]] = None
    blocked_destinations: list[str] = field(default_factory=list)
    blocked_owner_title: Optional[str] = None
    duplicate_is_twin: bool = False
    duplicate_not_upgrade: bool = False
    escaped_root: bool = False


def _positive_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    return num if num > 0 else None


def _is_recording_twin(owner: Optional[dict[str, Any]], matched: Optional[dict[str, Any]]) -> bool:
    """True when two distinct catalog track rows represent the same recording."""
    if not owner or not matched:
        return False
    owner_id, matched_id = str(owner.get("id") or ""), str(matched.get("id") or "")
    if not owner_id or not matched_id or owner_id == matched_id:
        return False
    owner_mbid = str(owner.get("mb_recording_id") or "").strip()
    matched_mbid = str(matched.get("mb_recording_id") or "").strip()
    if owner_mbid and owner_mbid == matched_mbid and same_song_title(owner.get("title"), matched.get("title")):
        return True
    owner_clean = str(owner.get("clean_title") or "").strip()
    matched_clean = str(matched.get("clean_title") or "").strip()
    if not owner_clean or owner_clean != matched_clean:
        return False
    if not owner.get("album_id") or str(owner.get("album_id")) != str(matched.get("album_id")):
        return False
    owner_dur = _positive_float(owner.get("duration_seconds"))
    matched_dur = _positive_float(matched.get("duration_seconds"))
    return owner_dur is not None and matched_dur is not None and abs(owner_dur - matched_dur) <= 5.0


_LEADING_TRACK_DISC_RE = re.compile(
    r"^(?:(?:\d{1,3}\s*[-._]\s*)?\d{1,3}|\d{1,4})\s*[-._\s]\s*",
    re.IGNORECASE,
)
_SINGLE_VARIANT_RE = re.compile(
    r"(?:[\(\[]\s*(?:(?:original\s+)?single\s+version|(?:radio|single)\s+edit|(?:radio|single)\s+version|single)\s*[\)\]]|\b(?:single\s+version|single\s+edit|radio\s+edit|radio\s+version)\b)",
    re.IGNORECASE,
)
_FEAT_PREFIX_RE = re.compile(
    r"^(?:feat|ft|featuring)(?:\.|\b)\s+.*?\s+[-–—]\s+",
    re.IGNORECASE,
)


def _strip_leading_track_number(stem: str) -> str:
    cleaned = _LEADING_TRACK_DISC_RE.sub("", stem).strip()
    return cleaned if cleaned else stem


def _strip_artist_prefix(title: str, artist: Optional[str]) -> str:
    if not artist:
        return title
    art_clean = artist.strip().casefold()
    t_clean = title.strip()
    if t_clean.casefold().startswith(art_clean):
        remainder = t_clean[len(art_clean):].lstrip(" -–—_.")
        if remainder:
            feat_match = _FEAT_PREFIX_RE.match(remainder)
            if feat_match:
                after_feat = remainder[feat_match.end():].strip()
                if after_feat:
                    return after_feat
            return remainder
    return title


_ANY_ARTIST_SEP_RE = re.compile(r"\s+[-–—]\s+")


def _strip_any_artist_prefix(title: str) -> str:
    match = _ANY_ARTIST_SEP_RE.search(title)
    if not match:
        return title
    remainder = title[match.end():].strip()
    if not remainder:
        return title
    return _strip_leading_track_number(remainder)


def _clean_pack_title(title: str, wanted_title: Optional[str] = None) -> str:
    """Cleans DJ pool title decorations and strips trailing BPM if not part of wanted title."""
    clean, extras = clean_pool_title(title)
    bpm = extras.get("bpm")
    if bpm is not None and not extras.get("bpm_stripped", False):
        bpm_str = str(bpm)
        ends_with_bpm = bool(re.search(rf"(?:^|[\s_\.-]){bpm_str}$", clean))
        in_range = 70 <= bpm <= 180
        wanted_has_bpm = bool(
            wanted_title and re.search(rf"(?:^|[\s_\.-]){bpm_str}$", wanted_title.strip())
        )
        if ends_with_bpm and in_range and not wanted_has_bpm:
            clean = re.sub(rf"[\s_\.-]*{bpm_str}$", "", clean).strip()
            clean = re.sub(r"\s*-\s*$", "", clean).strip()
    return clean or title.strip()


def _candidate_file_title(af: Path, meta: dict[str, Any], artist: Optional[str] = None) -> str:
    eff = _effective_file_title(meta) if meta else None
    if eff and str(eff).strip():
        tag_title = str(eff).strip()
    else:
        tag_title = str(meta.get("title") or "").strip()
    if tag_title:
        cleaned_tag = _strip_leading_track_number(tag_title)
        if artist:
            cleaned_tag = _strip_artist_prefix(cleaned_tag, artist)
        return cleaned_tag
    stem = af.stem
    cleaned = _strip_leading_track_number(stem)
    if artist:
        cleaned = _strip_artist_prefix(cleaned, artist)
    return cleaned


def _resolve_wanted_track(
    db: Database,
    item: dict[str, Any],
    req: Optional[dict[str, Any]],
) -> Optional[dict[str, Any]]:
    """Resolves a catalog track row for a wanted download item without creating any new rows."""
    if item.get("track_id"):
        trk = db.get_library_track(str(item["track_id"]))
        if trk:
            return trk
    if req and req.get("track_id"):
        trk = db.get_library_track(str(req["track_id"]))
        if trk:
            return trk
    rec_id = (req.get("mb_recording_id") if req else None) or item.get("mb_recording_id")
    if rec_id:
        trk = db.get_library_track_by_mb_recording_id(str(rec_id))
        if trk:
            return trk

    artist_name = (req.get("artist") if req else None) or item.get("artist")
    track_title = (
        (req.get("title") if req else None)
        or (item.get("title") if item.get("item_type") == "track" else None)
    )
    if artist_name and track_title:
        aids = candidate_artist_ids(db, item, artist_name)
        for aid in aids:
            if not aid:
                continue
            for t in db.list_fileless_tracks_for_artist(aid):
                if titles_match(t.get("title"), track_title):
                    return t
            for t in db.list_filed_tracks_for_artist(aid):
                if titles_match(t.get("title"), track_title):
                    return t
    return None


def _catalog_mbid_tags(
    album: Optional[dict[str, Any]],
    track: Optional[dict[str, Any]],
    *,
    album_artist: Optional[dict[str, Any]] = None,
    track_artist_mbid: Optional[str] = None,
) -> dict[str, str]:
    """Return MusicBrainz ID tags from catalog album, artist and track rows, skipping empty values."""
    tags: dict[str, str] = {}
    is_compilation = bool(
        album and str(album.get("album_type") or "").strip().lower() == "compilation"
    )
    if album:
        if album.get("mb_release_id"):
            tags["musicbrainz_albumid"] = str(album["mb_release_id"])
        if album.get("mb_release_group_id"):
            tags["musicbrainz_releasegroupid"] = str(album["mb_release_group_id"])
        if is_compilation:
            tags["musicbrainz_albumartistid"] = VARIOUS_ARTISTS_MBID
        elif album_artist and album_artist.get("mbid"):
            tags["musicbrainz_albumartistid"] = str(album_artist["mbid"])
    if track and track.get("mb_recording_id"):
        tags["musicbrainz_trackid"] = str(track["mb_recording_id"])
    if track_artist_mbid:
        tags["musicbrainz_artistid"] = str(track_artist_mbid)
    elif not is_compilation and album_artist and album_artist.get("mbid"):
        tags["musicbrainz_artistid"] = str(album_artist["mbid"])
    return tags


def _fill_text_lookup_mbids(
    tags: dict[str, Any],
    resolved: dict[str, Any],
    catalog_album: bool,
) -> None:
    """Fill missing MBIDs from a text-search lookup; never guess release or track IDs for a catalog album."""
    keys = (
        ("musicbrainz_artistid",)
        if catalog_album
        else (
            "musicbrainz_artistid",
            "musicbrainz_albumid",
            "musicbrainz_releasegroupid",
            "musicbrainz_trackid",
        )
    )
    for mb_key in keys:
        if resolved.get(mb_key) and tags.get(mb_key) is None:
            tags[mb_key] = resolved[mb_key]


def _recipe_tags_for_match(
    db: Database,
    media_settings: dict[str, Any],
    track: Optional[dict[str, Any]],
    album: Optional[dict[str, Any]],
    album_artist: Optional[dict[str, Any]],
) -> Optional[dict[str, Any]]:
    """Retag's tag dict for a file matched to a catalog track, or None when there is no full catalog match."""
    if not track or not track.get("id") or not album or not album_artist:
        return None
    return catalog_tags_for_import(
        db, album, album_artist, track, media_settings, enricher=import_enricher(db, media_settings)
    )


def _apply_legacy_catalog_tags(
    db: Database,
    ctx: "_PollContext",
    tags_to_write: dict[str, Any],
    album: Optional[dict[str, Any]],
    track: Optional[dict[str, Any]],
    album_artist_row: Optional[dict[str, Any]],
    credited_mbid: Optional[str],
) -> None:
    """Unmatched-file path: whatever catalog MBIDs and extras are available, as before the shared recipe."""
    tags_to_write.update(
        _catalog_mbid_tags(album, track, album_artist=album_artist_row, track_artist_mbid=credited_mbid)
    )
    if not album:
        return
    tags_to_write.update(
        tag_extras(
            album=album,
            album_artist_name=tags_to_write.get("albumartist"),
            track_artist_name=tags_to_write.get("artist"),
            artist=album_artist_row,
            track_artist_row=(
                db.get_library_artist(str(track["artist_id"])) if track and track.get("artist_id") else None
            ),
            settings=ctx.media_settings,
            enricher=get_shared_enricher(db) if ctx.media_settings.get("tag_date_source") == "edition" else None,
        )
    )


def _file_quality_key(
    path: Path, meta: dict[str, Any], profile: Optional[QualityProfile]
) -> tuple[int, int, int, int, str]:
    """Sort key for quality comparison: best file has the lowest key tuple."""
    quality_name = _quality_from_codec(meta) or ""
    try:
        size = path.stat().st_size
    except OSError:
        size = 0

    ext = path.suffix.lower()
    is_lossless = ext in (".flac", ".alac", ".wav", ".aiff") or "FLAC" in quality_name.upper()

    if not quality_name:
        if ext == ".flac":
            quality_name = "FLAC 16bit"
        elif ext == ".mp3":
            quality_name = "MP3 320"
        elif ext in (".m4a", ".aac"):
            quality_name = "AAC 256"

    allowed_rank = 0
    tier_rank = 0 if is_lossless else 10
    if profile and quality_name:
        res = evaluate_release(parse_release_title(quality_name), profile)
        if not res.is_acceptable:
            allowed_rank = 1
            tier_rank = 999999
        elif res.tier is not None:
            tier_rank = res.tier

    return (allowed_rank, tier_rank, 0 if is_lossless else 1, -size, str(path))


def _resolve_job_wanted_track_and_title(
    job: _ImportJob,
) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    """Resolves catalog track and returns (wanted_track, wanted_title) for the import job without mutating job."""
    db = job.db
    resolved_track = None
    if db:
        resolved_track = _resolve_wanted_track(db, job.item, job.req)

    if resolved_track and resolved_track.get("title"):
        return resolved_track, str(resolved_track["title"])
    if job.item.get("track_id") and db:
        trk = db.get_library_track(str(job.item["track_id"]))
        if trk and trk.get("title"):
            return trk, str(trk["title"])
    if job.req and job.req.get("title"):
        return resolved_track, str(job.req["title"])
    if job.item.get("title"):
        return resolved_track, str(job.item["title"])
    return resolved_track, None


def _fallback_other_artist_match(
    inspected: list[tuple[Path, dict[str, Any], str]],
    wanted_title: str,
    wanted_has_single_variant: bool,
) -> list[tuple[Path, dict[str, Any]]]:
    tier1_plain: list[tuple[Path, dict[str, Any]]] = []
    tier2_variant: list[tuple[Path, dict[str, Any]]] = []
    for af, meta, cand_title in inspected:
        cand = _strip_any_artist_prefix(cand_title)
        if cand == cand_title or not titles_match(cand, wanted_title):
            continue
        cand_has_single_variant = bool(
            _SINGLE_VARIANT_RE.search(cand) or _SINGLE_VARIANT_RE.search(af.stem)
        )
        if wanted_has_single_variant or not cand_has_single_variant:
            tier1_plain.append((af, meta))
        else:
            tier2_variant.append((af, meta))
    matches = tier1_plain if tier1_plain else tier2_variant
    return matches if len(matches) == 1 else []


def _match_files_for_track(
    audio_files: list[Path],
    wanted_title: str,
    artist: Optional[str],
) -> list[tuple[Path, dict[str, Any]]]:
    """Matches files against wanted title, preferring exact plain matches over single version variants."""
    wanted_has_single_variant = bool(_SINGLE_VARIANT_RE.search(wanted_title))
    tier1_plain: list[tuple[Path, dict[str, Any]]] = []
    tier2_variant: list[tuple[Path, dict[str, Any]]] = []
    inspected: list[tuple[Path, dict[str, Any], str]] = []

    for af in audio_files:
        try:
            meta = inspect_audio_file(af)
        except (ValueError, OSError, KeyError) as insp_err:
            logger.debug("Inspection error during file selection for %s: %s", af, insp_err)
            meta = {}
        cand_title = _candidate_file_title(af, meta, artist)
        inspected.append((af, meta, cand_title))
        matches = titles_match(cand_title, wanted_title)
        if not matches and artist:
            cand_stripped = _strip_artist_prefix(cand_title, artist)
            matches = titles_match(cand_stripped, wanted_title)

        if not matches:
            continue

        cand_has_single_variant = bool(
            _SINGLE_VARIANT_RE.search(cand_title) or _SINGLE_VARIANT_RE.search(af.stem)
        )
        if wanted_has_single_variant or not cand_has_single_variant:
            tier1_plain.append((af, meta))
        else:
            tier2_variant.append((af, meta))

    primary = tier1_plain if tier1_plain else tier2_variant
    if primary:
        return primary
    return _fallback_other_artist_match(inspected, wanted_title, wanted_has_single_variant)


def _job_quality_profile(job: _ImportJob) -> Optional[QualityProfile]:
    """Retrieves the effective QualityProfile for the job."""
    db = job.db
    if not db:
        return None
    profile_dict = None
    if job.req and job.req.get("quality_profile_id"):
        profile_dict = db.get_quality_profile(job.req["quality_profile_id"])
    profile_dict = profile_dict or db.get_default_quality_profile()
    return _to_quality_profile(profile_dict) if profile_dict else None


def _record_skipped_files(job: _ImportJob, skipped: list[Path]) -> None:
    """Logs and records event for files skipped during track selection."""
    release_title = str(job.item.get("title") or job.download_id)
    logger.info("Skipped %d other files in %s: not the wanted song", len(skipped), release_title)
    job.skipped_files = [str(f) for f in skipped]
    job.item["skipped_files"] = job.skipped_files
    if job.db:
        try:
            job.db.record_event(
                "skipped_files",
                f"Skipped {len(skipped)} other files in '{release_title}': not the wanted song",
                source="AcquisitionWorker",
                severity="info",
            )
        except sqlite3.Error as ev_err:
            logger.warning("Failed to record skipped_files event: %s", ev_err)


def _parse_job_selected_files(item: dict[str, Any]) -> Optional[list[Any]]:
    """Extracts and parses selected_files from a download item if present."""
    raw = item.get("selected_files")
    if isinstance(raw, list):
        return raw
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
            return data if isinstance(data, list) else None
        except (ValueError, TypeError):
            return None
    return None


def _select_files_for_track(job: _ImportJob) -> list[Path]:
    """Selects the single best audio file for a track-level download item."""
    if not job.audio_files:
        return []

    wanted_track, wanted_title = _resolve_job_wanted_track_and_title(job)
    if not wanted_title:
        return job.audio_files

    artist = job.item.get("artist") or (job.req.get("artist") if job.req else None)
    candidate_pool = _match_files_for_track(job.audio_files, wanted_title, artist)

    if not candidate_pool:
        if len(job.audio_files) <= 1:
            if wanted_track and job.audio_files:
                job.selected_track_match = (job.audio_files[0], wanted_track)
                if not job.item.get("track_id"):
                    job.item["track_id"] = str(wanted_track["id"])
                if not job.target_album and wanted_track.get("album_id") and job.db:
                    job.target_album = job.db.get_library_album(str(wanted_track["album_id"]))
            return job.audio_files
        job.held_files = [str(f) for f in job.audio_files]
        job.held_msg = f'No file in the download matches "{wanted_title}"'
        if job.db:
            job.db.set_download_unmatched_files(job.download_id, job.held_files)
            job.db.update_download_status(
                job.download_id,
                status=DownloadStatus.FAILED.value,
                error_message=f"{job.held_msg}; searching again",
            )
            try:
                job.db.add_to_blocklist(
                    source_title=job.item.get("title", ""),
                    artist=job.item.get("artist"),
                    release_guid=job.item.get("id"),
                    info_hash=job.item.get("download_hash"),
                    reason=job.held_msg,
                    download_id=job.download_id,
                )
            except sqlite3.Error as bl_err:
                logger.warning("Failed to add unmatched download %s to blocklist: %s", job.download_id, bl_err)
            from trackseerr.acquisition_worker import _research_after_failure

            _research_after_failure(job.db, job.item, job.held_msg)
        return []

    profile = _job_quality_profile(job)
    best_file, _ = min(
        candidate_pool,
        key=lambda pair: _file_quality_key(pair[0], pair[1], profile),
    )

    skipped = [f for f in job.audio_files if f != best_file]
    if skipped:
        _record_skipped_files(job, skipped)

    if wanted_track:
        job.selected_track_match = (best_file, wanted_track)
        if not job.item.get("track_id"):
            job.item["track_id"] = str(wanted_track["id"])
        if not job.target_album and wanted_track.get("album_id") and job.db:
            job.target_album = job.db.get_library_album(str(wanted_track["album_id"]))

    return [best_file]


def _select_files_for_album(job: _ImportJob) -> list[Path]:
    """For an album grab with dual formats per track, keeps only the best format per track."""
    if len(job.audio_files) <= 1:
        return job.audio_files

    artist = job.item.get("artist") or (job.req.get("artist") if job.req else None)
    file_records: list[tuple[Path, dict[str, Any], Any]] = []

    for af in job.audio_files:
        try:
            meta = inspect_audio_file(af)
        except (ValueError, OSError, KeyError) as insp_err:
            logger.debug("Album inspection error for %s: %s", af, insp_err)
            meta = {}
        cand_title = _candidate_file_title(af, meta, artist)
        disc_num = meta.get("disc_number") or 1
        track_num = meta.get("track_number")
        if track_num is None:
            m = re.match(r"^\s*(\d{1,3})", af.stem)
            if m:
                track_num = int(m.group(1))

        if track_num is not None:
            key = (int(disc_num), int(track_num), norm_title(cand_title))
        else:
            key = (int(disc_num), 0, norm_title(cand_title))

        file_records.append((af, meta, key))

    groups: dict[Any, list[tuple[Path, dict[str, Any]]]] = {}
    for af, meta, key in file_records:
        groups.setdefault(key, []).append((af, meta))

    if all(len(g) == 1 for g in groups.values()):
        return job.audio_files

    profile = _job_quality_profile(job)

    selected: list[Path] = []
    skipped_count = 0
    for key, members in groups.items():
        formats = {pair[0].suffix.lower() for pair in members}
        if len(members) == 1 or len(formats) == 1:
            selected.extend(pair[0] for pair in members)
        else:
            best_af, _ = min(
                members,
                key=lambda pair: _file_quality_key(pair[0], pair[1], profile),
            )
            selected.append(best_af)
            skipped_count += len(members) - 1

    if skipped_count:
        logger.info(
            "Album grab %s has dual formats: kept best format for %d tracks (%d files skipped)",
            job.download_id,
            len(groups),
            skipped_count,
        )

    selected_set = set(selected)
    return [f for f in job.audio_files if f in selected_set]



from trackseerr.acquisition_catalog import ImportCatalogMixin, _imported_album_ids


def _find_importing_twin(db: Database, job: _ImportJob) -> Optional[str]:
    """Return the ID of another active_downloads row that already imported the same client_id + source_path or download_hash."""
    client_id = job.item.get("client_id")
    source_path = job.item.get("source_path")
    download_hash = job.item.get("download_hash")
    if not client_id or (not source_path and not download_hash):
        return None
    try:
        rows = db.list_active_downloads()
    except sqlite3.Error as err:
        logger.warning("Could not query active_downloads for twin check on %s: %s", job.download_id, err)
        return None
    for row in rows:
        if row.get("id") == job.download_id or row.get("client_id") != client_id:
            continue
        same_source = bool(source_path and row.get("source_path") == source_path)
        same_hash = bool(download_hash and row.get("download_hash") == download_hash)
        if not (same_source or same_hash):
            continue
        if row.get("status") == DownloadStatus.IMPORTED.value or row.get("placed_files"):
            return str(row["id"])
    return None


class ImportPipelineMixin(ImportCatalogMixin):
    """Import pipeline mixin for AcquisitionWorker."""

    _select_files_for_track = staticmethod(_select_files_for_track)
    _select_files_for_album = staticmethod(_select_files_for_album)

    def _filter_download_files(
        self,
        db: Database,
        ctx: _PollContext,
        job: _ImportJob,
        stats: dict[str, int],
    ) -> bool:
        """Filter files for track-level or album-level downloads before security and placement."""
        if job.item.get("request_id") and not job.req:
            job.req = db.get_request(job.item["request_id"])

        effective_type = (job.req.get("item_type") if job.req else None) or job.item.get("item_type") or "track"

        if effective_type == "track":
            selected = self._select_files_for_track(job)
            if not selected:
                return False
            job.audio_files = selected
        elif effective_type == "album":
            selected = self._select_files_for_album(job)
            job.audio_files = selected

        return True

    def _finalize_lidarr_item(
        self,
        db: Database,
        ctx: _PollContext,
        item: dict[str, Any],
        stats: dict[str, int],
    ) -> None:
        """Finalize and record availability for a Lidarr-managed download."""
        download_id = item["id"]
        plex_client = ctx.plex_client
        db.update_download_status(download_id, status=DownloadStatus.IMPORTED.value)
        req_row = None
        if item.get("request_id"):
            db.update_request_status(item["request_id"], RequestStatus.AVAILABLE.value)
            req_row = db.get_request(item["request_id"])
        stats["imported"] += 1
        try:
            db.record_event(
                "item_available",
                f"Imported '{item.get('title', '')}' to library",
                source="AcquisitionWorker",
                severity="info",
            )
        except Exception as ev_err:
            logger.warning("Failed to record Lidarr item_available event: %s", ev_err)

        try:
            notification_dispatcher.dispatch(
                NotificationEvent.ITEM_AVAILABLE,
                data={
                    "artist": item.get("artist"),
                    "title": item.get("title"),
                    "album": item.get("title") if item.get("item_type") == "album" else None,
                    "request_id": item.get("request_id"),
                    "download_id": download_id,
                    "cover_url": req_row.get("cover_url") if req_row else None,
                    "username": req_row.get("username") if req_row else None,
                    "user_id": req_row.get("user_id") if req_row else None,
                },
                db=db,
            )
        except Exception as ex:
            logger.warning("Failed to dispatch ITEM_AVAILABLE notification for Lidarr import: %s", ex)

        request_library_refresh(as_media_server(plex_client), reason="Lidarr import")

    def _import_ready_item(
        self,
        db: Database,
        ctx: _PollContext,
        item: dict[str, Any],
        client_config: dict[str, Any],
        driver: Any,
        status_dict: dict[str, Any],
        stats: dict[str, int],
    ) -> None:
        """Import audio files for a completed download into the music library."""
        download_id = item["id"]
        client_id = item.get("client_id")
        target_lookup = item.get("download_hash") or download_id
        media_settings = ctx.media_settings

        stats["completed"] += 1
        db.update_download_status(download_id, status=DownloadStatus.IMPORTING.value)

        # Special case: Lidarr performs native file organization
        driver_type = str(client_config.get("driver_type", "")).lower()
        import_mode = effective_import_mode(driver_type, media_settings)
        if driver_type == "lidarr":
            self._finalize_lidarr_item(db, ctx, item, stats)
            return

        job = _ImportJob(
            item=item,
            download_id=download_id,
            client_id=client_id,
            client_config=client_config,
            driver=driver,
            driver_type=driver_type,
            import_mode=import_mode,
            status_dict=status_dict,
            target_lookup=target_lookup,
            db=db,
        )

        if not self._locate_audio_files(db, ctx, job, stats):
            return
        if not self._security_gate(db, ctx, job, stats):
            return
        if not self._filter_download_files(db, ctx, job, stats):
            return
        if not self._bitrate_gate(db, ctx, job, stats):
            return
        self._prepare_placement(db, ctx, job)
        self._place_audio_files(db, ctx, job)
        if not self._check_placement(db, ctx, job, stats):
            return
        self._record_imported_files(db, ctx, job)
        self._upsert_native_catalog(db, ctx, job)
        self._complete_request(db, ctx, job)
        if ctx.media_settings.get("library_mode") != "lidarr":
            try:
                scoped_albums = _imported_album_ids(db, job.imported_paths)
                scoped_tracks = [
                    str(f["track_id"])
                    for f in (db.get_library_file_by_path(p) for p in job.imported_paths)
                    if f and f.get("track_id")
                ]
                if scoped_albums or scoped_tracks:
                    db.close_fulfilled_catalog_requests(album_ids=scoped_albums, track_ids=scoped_tracks)
                else:
                    db.close_fulfilled_catalog_requests()
                db.clear_collected_albums()
            except sqlite3.Error as exc:
                logger.warning("Failed to clear completed 'getting it myself' albums: %s", safe_exc(exc))
        self._settle_download(db, ctx, job, stats)

    def _ensure_sync_state(self) -> None:
        if not hasattr(self, "_sync_wait_started"):
            self._sync_wait_started: dict[str, float] = {}
        if not hasattr(self, "_sync_snapshots"):
            self._sync_snapshots: dict[str, tuple[tuple[int, int, float], float]] = {}

    def _handle_missing_selected_file(
        self,
        db: Database,
        job: _ImportJob,
        base_dir: Path,
        filename: str,
    ) -> None:
        """Keep a missing selected file in COMPLETED while waiting for sync; warn after _SYNC_WAIT_TIMEOUT."""
        self._ensure_sync_state()
        key = str(job.download_id)
        now = time.time()
        started = self._sync_wait_started.setdefault(key, now)
        if now - started >= _SYNC_WAIT_TIMEOUT.total_seconds():
            self._sync_wait_started.pop(key, None)
            self._sync_snapshots.pop(key, None)
            self._set_request_wait_message(db, job, None)
            logger.warning("Download %s selected file not found: %s", job.download_id, filename)
            db.update_download_status(
                job.download_id,
                status=DownloadStatus.WARNING.value,
                error_message=f"Selected file still missing after 6 hours: {filename}",
            )
            return
        msg = f"{_SYNC_WAIT_PREFIX} at {base_dir} (check the remote path mapping or your sync)"
        logger.info("Download %s selected file %s not on disk yet at %s; will retry", job.download_id, filename, base_dir)
        db.update_download_status(job.download_id, status=DownloadStatus.COMPLETED.value, error_message=msg)
        self._set_request_wait_message(db, job, msg)

    def _locate_selected_files(
        self,
        db: Database,
        job: _ImportJob,
        candidate_src: Optional[str],
        selected_files: list[Any],
    ) -> bool:
        """Locates only the files explicitly selected for a partial pack download."""
        if not candidate_src:
            logger.warning("Download %s has selected_files but candidate_src is missing", job.download_id)
            db.update_download_status(
                job.download_id,
                status=DownloadStatus.WARNING.value,
                error_message="Selected file not found: missing source path",
            )
            return False

        base_dir = Path(candidate_src)
        found: list[Path] = []
        for item in selected_files:
            rel = item.get("path") if isinstance(item, dict) else str(item)
            rel_clean = str(rel).replace("\\", "/").lstrip("/")
            rel_path = Path(rel_clean)
            filename = rel_path.name

            candidate_paths = [
                base_dir / rel_clean,
                base_dir.parent / rel_clean,
                base_dir / filename,
            ]
            parts = rel_clean.split("/")
            if len(parts) > 1 and base_dir.name == parts[0]:
                candidate_paths.append(base_dir / "/".join(parts[1:]))

            matched = next((cp.resolve() for cp in candidate_paths if cp.is_file()), None)
            if not matched:
                self._handle_missing_selected_file(db, job, base_dir, filename)
                return False
            found.append(matched)

        files = sorted(dict.fromkeys(found))
        if self._selected_not_ready(db, job, files):
            return False
        job.audio_files = files
        return True

    def _resolve_candidate_source(
        self,
        db: Database,
        ctx: _PollContext,
        job: _ImportJob,
    ) -> Optional[str]:
        """Resolves and validates download source path against allowed roots."""
        mappings: list[dict[str, str]] = []
        extra_json = job.client_config.get("extra_settings_json")
        if extra_json:
            try:
                extra_data = json.loads(extra_json) if isinstance(extra_json, str) else extra_json
                if isinstance(extra_data, dict):
                    mappings = extra_data.get("remote_path_mappings", [])
            except (json.JSONDecodeError, TypeError):
                mappings = []

        raw_src = job.status_dict.get("source_path") or job.item.get("source_path")
        candidate_src = translate_remote_path(raw_src, mappings) if raw_src else None
        job.source_mapped = bool(raw_src and candidate_src and str(candidate_src) != str(raw_src))
        client_label = str(job.client_config.get("name") or job.client_id or "download client")
        self.allowed_roots = allowed_roots_for_client(db, ctx.media_settings, job.client_config, driver=job.driver)
        if not self.allowed_roots.roots:
            reason = "; ".join(self.allowed_roots.errors) or f"Could not read download folder from {client_label}"
            err_msg = f"{reason}; check client connection"
            logger.warning("Download %s cannot be imported yet: %s", job.download_id, err_msg)
            db.update_download_status(job.download_id, status=DownloadStatus.COMPLETED.value, error_message=err_msg)
            self.allowed_roots = None
            return None
        if candidate_src:
            ok, reject_reason = self.allowed_roots.check(candidate_src)
            if not ok:
                logger.warning("Rejecting source path %s from %s: %s", candidate_src, client_label, reject_reason)
                candidate_src = None
        return candidate_src

    def _source_not_arrived(self, db: Database, job: _ImportJob, candidate_src: str) -> bool:
        """Return True and keep the download COMPLETED while its mapped source is not on disk yet.

        Remote clients report a download complete before a sync delivers the files, so a missing
        source folder is retried on the next poll instead of failing and blocklisting the release.
        """
        self._ensure_sync_state()
        key = str(job.download_id)
        try:
            arrived = Path(candidate_src).exists()
        except OSError as err:
            logger.warning("Could not check source path %s for download %s: %s", candidate_src, job.download_id, err)
            arrived = False
        if arrived:
            # Clear our own stale wait message so a retried download does not keep it after it arrives.
            if str(job.item.get("error_message") or "").startswith(_SOURCE_WAIT_PREFIX):
                self._sync_wait_started.pop(key, None)
                db.update_download_status(job.download_id, status=DownloadStatus.COMPLETED.value, error_message="")
            return False
        twin_id = _find_importing_twin(db, job)
        if twin_id is not None:
            logger.info("Download %s: file already imported by twin download %s", job.download_id, twin_id)
            db.update_download_status(
                job.download_id,
                status=DownloadStatus.IMPORTED.value,
                error_message=f"Already imported by download {twin_id}",
                credit_slskd=False,
            )
            self._set_request_wait_message(db, job, None)
            self._sync_wait_started.pop(key, None)
            return True
        now = time.time()
        started = self._sync_wait_started.setdefault(key, now)
        if now - started >= _SOURCE_WAIT_TIMEOUT.total_seconds():
            self._sync_wait_started.pop(key, None)
            self._set_request_wait_message(db, job, None)
            logger.warning("Download %s files never appeared at %s after 6 hours", job.download_id, candidate_src)
            db.update_download_status(
                job.download_id,
                status=DownloadStatus.WARNING.value,
                error_message=f"Files never appeared at {candidate_src} after 6 hours (check the remote path mapping or your sync)",
            )
            return True
        msg = f"{_SOURCE_WAIT_PREFIX} at {candidate_src} (check the remote path mapping or your sync)"
        logger.info("Download %s is complete but %s is not on disk yet; will retry", job.download_id, candidate_src)
        db.update_download_status(job.download_id, status=DownloadStatus.COMPLETED.value, error_message=msg)
        self._set_request_wait_message(db, job, msg)
        return True

    def _set_request_wait_message(self, db: Database, job: _ImportJob, message: Optional[str]) -> None:
        """Show (or clear) the sync-wait reason on the request linked to this download."""
        request_id = job.item.get("request_id")
        if not request_id:
            return
        try:
            if message:
                db.set_request_outcome(request_id, "awaiting_sync", message, schedule=False)
                return
            req = db.get_request(request_id)
            if req and req.get("status_reason") == "awaiting_sync":
                db.set_request_outcome(request_id, None, None, schedule=False)
        except sqlite3.Error as err:
            logger.warning("Could not update the sync-wait message on request %s: %s", request_id, err)

    def _scan_source_tree(self, candidate_src: str) -> tuple[bool, int, int, float]:
        """Return (has_temp_files, file_count, total_bytes, newest_mtime) for a file or folder."""
        has_temp = False
        count = 0
        total = 0
        newest = 0.0
        try:
            if os.path.isfile(candidate_src):
                walker: Any = [(os.path.dirname(candidate_src), [], [os.path.basename(candidate_src)])]
            else:
                walker = os.walk(candidate_src)
            for dirpath, dirnames, filenames in walker:
                dirnames[:] = [d for d in dirnames if not is_system_dirname(d)]
                for name in filenames:
                    if any(fnmatch.fnmatch(name.lower(), pat) for pat in _SYNC_TEMP_PATTERNS):
                        has_temp = True
                        continue
                    try:
                        st = os.stat(os.path.join(dirpath, name))
                    except OSError as err:
                        logger.debug("Could not stat %s while scanning %s: %s", name, candidate_src, err)
                        continue
                    count += 1
                    total += st.st_size
                    newest = max(newest, st.st_mtime)
        except OSError as err:
            logger.warning("Could not scan %s for sync progress: %s", candidate_src, err)
            return (True, 0, 0, 0.0)
        return (has_temp, count, total, newest)

    def _settled(
        self,
        job: _ImportJob,
        snapshot: tuple[int, int, float],
        now: float,
        *,
        check_expected: bool = True,
    ) -> bool:
        """True once a mapped source has looked identical for _SYNC_SETTLE_SECONDS and matches the client's size."""
        self._ensure_sync_state()
        key = str(job.download_id)
        prev = self._sync_snapshots.get(key)
        if prev is None or prev[0] != snapshot:
            self._sync_snapshots[key] = (snapshot, now)
            return False
        if now - prev[1] < _SYNC_SETTLE_SECONDS:
            return False
        if not check_expected:
            return True
        expected = int(job.item.get("size_bytes") or 0)
        return not (expected > 0 and snapshot[1] < 0.98 * expected)

    def _finish_sync_wait(
        self,
        db: Database,
        job: _ImportJob,
        location: str,
        waiting: bool,
        started: float,
        now: float,
    ) -> bool:
        """Apply timeout, set wait message when waiting, or clear wait state when ready."""
        key = str(job.download_id)
        if waiting and now - started >= _SYNC_WAIT_TIMEOUT.total_seconds():
            logger.warning(
                "Download %s still not fully synced at %s after %s; importing what is there",
                job.download_id, location, _SYNC_WAIT_TIMEOUT,
            )
            waiting = False
        if waiting:
            msg = f"{_SYNC_WAIT_PREFIX} at {location} (check your sync if this does not clear)"
            logger.info("Download %s is waiting for files to finish syncing at %s", job.download_id, location)
            db.update_download_status(job.download_id, status=DownloadStatus.COMPLETED.value, error_message=msg)
            self._set_request_wait_message(db, job, msg)
            return True
        self._sync_wait_started.pop(key, None)
        self._sync_snapshots.pop(key, None)
        err = str(job.item.get("error_message") or "")
        if err.startswith((_SYNC_WAIT_PREFIX, _SOURCE_WAIT_PREFIX)):
            db.update_download_status(job.download_id, status=DownloadStatus.COMPLETED.value, error_message="")
            self._set_request_wait_message(db, job, None)
        return False

    def _payload_not_ready(self, db: Database, job: _ImportJob, candidate_src: str) -> bool:
        """Return True and keep the download COMPLETED while a synced payload is still arriving."""
        self._ensure_sync_state()
        now = time.time()
        started = self._sync_wait_started.setdefault(str(job.download_id), now)
        has_temp, count, total, newest = self._scan_source_tree(candidate_src)
        waiting = has_temp or count == 0
        if not waiting and job.source_mapped:
            waiting = not self._settled(job, (count, total, newest), now)
        return self._finish_sync_wait(db, job, candidate_src, waiting, started, now)

    def _selected_not_ready(self, db: Database, job: _ImportJob, files: list[Path]) -> bool:
        """Return True and keep the download COMPLETED while selected files are still arriving or tiny stubs."""
        self._ensure_sync_state()
        now = time.time()
        started = self._sync_wait_started.setdefault(str(job.download_id), now)
        total = 0
        newest = 0.0
        waiting = False
        for path in files:
            try:
                st = path.stat()
            except OSError:
                waiting = True
                break
            if st.st_size < _MIN_SELECTED_AUDIO_BYTES:
                waiting = True
                break
            total += st.st_size
            newest = max(newest, st.st_mtime)
        if not waiting and job.source_mapped:
            waiting = not self._settled(job, (len(files), total, newest), now, check_expected=False)
        location = str(files[0].parent) if files else str(job.item.get("source_path") or "")
        return self._finish_sync_wait(db, job, location, waiting, started, now)

    def _locate_audio_files(
        self,
        db: Database,
        ctx: _PollContext,
        job: _ImportJob,
        stats: dict[str, int],
    ) -> bool:
        """Locate downloaded audio files with remote path translation."""
        candidate_src = self._resolve_candidate_source(db, ctx, job)
        if candidate_src is None and not self.allowed_roots:
            return False

        selected_files = _parse_job_selected_files(job.item)
        if selected_files:
            if candidate_src and self._source_not_arrived(db, job, candidate_src):
                return False
            return self._locate_selected_files(db, job, candidate_src, selected_files)

        err_msg_orig = str(job.item.get("error_message") or "")
        held_unmatched = job.item.get("unmatched_files") or []
        if err_msg_orig.startswith("Retried import") and held_unmatched:
            existing = [Path(p).resolve() for p in held_unmatched if Path(p).is_file()]
            if not existing:
                db.update_download_status(
                    job.download_id,
                    status=DownloadStatus.WARNING.value,
                    error_message="Retried import: file no longer on disk",
                )
                return False
            job.audio_files = sorted(dict.fromkeys(existing))
        else:
            if candidate_src and self._source_not_arrived(db, job, candidate_src):
                return False
            if candidate_src and self._payload_not_ready(db, job, candidate_src):
                return False
            search_term = job.item.get("title") or job.item.get("artist") or ""
            self._archive_errors = []
            job.audio_files = self._find_audio_files(candidate_src, search_term)

        if self._archive_errors and not job.audio_files:
            err_msg = "Archive rejected: " + "; ".join(self._archive_errors)
            try:
                db.record_event(
                    "import_security",
                    f"Archive limits exceeded for '{job.item.get('title', '')}': {err_msg}",
                    source="AcquisitionWorker",
                    severity="error",
                    details={"download_id": job.download_id, "archives": list(self._archive_errors)},
                )
            except sqlite3.Error as ev_err:
                logger.warning("Failed to record import_security event: %s", ev_err)
            db.update_download_status(job.download_id, status=DownloadStatus.FAILED.value, error_message=err_msg)
            self._notify_download_failed(db, job.item, err_msg)
            try:
                db.add_to_blocklist(
                    source_title=job.item.get("title", ""),
                    artist=job.item.get("artist"),
                    release_guid=job.item.get("id"),
                    info_hash=job.item.get("download_hash"),
                    reason=err_msg,
                    download_id=job.download_id,
                )
            except Exception as bl_err:
                logger.warning("Failed to add archive-rejected download to blocklist: %s", bl_err)
            stats["failed"] += 1
            return False

        if not job.audio_files:
            logger.warning(
                "Download %s marked completed but no audio files found at %s or download roots %s",
                job.download_id,
                candidate_src,
                ", ".join(str(r) for r in self._effective_roots().roots),
            )
            err_msg = "No audio files found for import in download staging"
            db.update_download_status(
                job.download_id,
                status=DownloadStatus.FAILED.value,
                error_message=err_msg,
            )
            self._notify_download_failed(db, job.item, err_msg)
            self._blocklist_local_failure(db, job, err_msg, "missing-audio")
            stats["failed"] += 1
            return False
        return True

    def _security_gate(
        self,
        db: Database,
        ctx: _PollContext,
        job: _ImportJob,
        stats: dict[str, int],
    ) -> bool:
        """Verify audio files against security checks, quarantining any offenders."""
        # Security gate (always on, any import_bitrate_check mode): magic bytes + header parse. One bad file
        # rejects the whole release; offenders are quarantined, never imported.
        job.probes = {}
        security = verify_files(job.audio_files, job.probes)
        if security.failed:
            err_msg = f"Security check failed: {security.reason()}"
            # Torrent sources keep seeding from their download folder, so they are copied, never moved. Usenet,
            # Soulseek and staging sources have nothing seeding and are moved out of the download folder.
            q_root = effective_quarantine_path(ctx.media_settings)
            keep_sources = is_torrent_driver_type(job.driver_type)
            if q_root is None:
                # No quarantine or library root is configured: never fall back to the process cwd.
                logger.warning(
                    "No quarantine folder or library root configured; leaving rejected files of download "
                    "%s in place (release is still refused).", job.download_id,
                )
                moved = []
            else:
                moved = quarantine_files(
                    [p for p, _ in security.failures], q_root, str(job.download_id), copy=keep_sources
                )
            try:
                db.record_event(
                    "import_security",
                    f"Security check failed for '{job.item.get('title', '')}': {security.reason()}",
                    source="AcquisitionWorker",
                    severity="error",
                    details={
                        "download_id": job.download_id,
                        "files": [{"file": p, "reason": r} for p, r in security.failures],
                        "quarantined_to": [str(m) for m in moved],
                        "sources_kept_for_seeding": keep_sources,
                    },
                )
            except sqlite3.Error as ev_err:
                logger.warning("Failed to record import_security event: %s", ev_err)
            db.record_download_item_event(
                "quarantined", str(job.download_id), message=f"Import security: {security.reason()}",
                details={
                    "release": job.item.get("title"),
                    "files": [{"file": p, "reason": r} for p, r in security.failures],
                    "quarantined_to": [str(m) for m in moved], "copied": keep_sources,
                },
            )
            logger.error("Import security failure for download %s: %s", job.download_id, err_msg)
            db.update_download_status(job.download_id, status=DownloadStatus.FAILED.value, error_message=err_msg)
            self._notify_download_failed(db, job.item, err_msg)
            try:
                db.add_to_blocklist(
                    source_title=job.item.get("title", ""),
                    artist=job.item.get("artist"),
                    release_guid=job.item.get("id"),
                    info_hash=job.item.get("download_hash"),
                    reason=err_msg,
                    download_id=job.download_id,
                )
            except Exception as bl_err:
                logger.warning("Failed to add security-rejected download to blocklist: %s", bl_err)
            stats["failed"] += 1
            return False
        return True

    def _bitrate_gate(
        self,
        db: Database,
        ctx: _PollContext,
        job: _ImportJob,
        stats: dict[str, int],
    ) -> bool:
        """Validate audio file bitrates according to configured check mode."""
        # Per-track bitrate check (media management: import_bitrate_check = off | warn | reject).
        check_mode = normalize_check_mode(ctx.media_settings.get("import_bitrate_check"))
        if check_mode != CHECK_OFF:
            try:
                definitions = {str(d["quality"]): d for d in db.list_quality_definitions()}
                check = check_files(job.audio_files, check_mode, definitions, probes=job.probes)
            except Exception as chk_err:  # noqa: BLE001 - the check is advisory; it must never crash the worker loop
                logger.warning(
                    "Import bitrate check failed for download %s: %s: %s",
                    job.download_id,
                    type(chk_err).__name__,
                    chk_err,
                )
                check = None
            if check is not None and (check.out_of_range or check.skipped):
                summary = check.reason()
                try:
                    db.record_event(
                        "import_bitrate_check",
                        f"Bitrate check ({check_mode}) for '{job.item.get('title', '')}': {summary}",
                        source="AcquisitionWorker",
                        severity="error" if check.failed else "warning",
                        details={
                            "download_id": job.download_id,
                            "mode": check_mode,
                            "checked": check.checked,
                            "out_of_range": [
                                {
                                    "file": f.path,
                                    "quality": f.quality,
                                    "kbps": round(f.kbps, 1),
                                    "min_kbps": f.min_kbps,
                                    "max_kbps": f.max_kbps,
                                    "severity": f.severity,
                                    "detail": f.detail,
                                }
                                for f in check.out_of_range
                            ],
                            "skipped": [{"file": p, "reason": r} for p, r in check.skipped],
                        },
                    )
                except sqlite3.Error as ev_err:
                    logger.warning("Failed to record import_bitrate_check event: %s", ev_err)
                logger.warning("Import bitrate check (%s) for download %s: %s", check_mode, job.download_id, summary)
            if check is not None and check.failed:
                err_msg = f"Bitrate check failed: {check.reason()}"
                db.update_download_status(
                    job.download_id,
                    status=DownloadStatus.FAILED.value,
                    error_message=err_msg,
                )
                self._notify_download_failed(db, job.item, err_msg)
                try:
                    db.add_to_blocklist(
                        source_title=job.item.get("title", ""),
                        artist=job.item.get("artist"),
                        release_guid=job.item.get("id"),
                        info_hash=job.item.get("download_hash"),
                        reason=err_msg,
                        download_id=job.download_id,
                    )
                except Exception as bl_err:
                    logger.warning("Failed to add bitrate-rejected download to blocklist: %s", bl_err)
                stats["failed"] += 1
                return False
        return True

    def _prepare_placement(
        self,
        db: Database,
        ctx: _PollContext,
        job: _ImportJob,
    ) -> None:
        """Prepare target directory, metadata lookup, and cover art before placement."""
        # Organize and move each audio file
        job.imported_paths = []
        root_folder = ctx.media_settings.get("root_folder_path") or "/music"
        job.root_path = Path(root_folder).resolve()

        # Fetch associated request and album cover art if available
        job.req = db.get_request(job.item["request_id"]) if job.item.get("request_id") else None
        job.cover_bytes = None
        if job.req and (ctx.embed_art or ctx.save_cover):
            cover_url = job.req.get("cover_url")
            if cover_url and _is_safe_cover_url(cover_url):
                try:
                    resp = httpx.get(cover_url, timeout=10.0, follow_redirects=True)
                    if resp.status_code == 200 and resp.content:
                        job.cover_bytes = resp.content
                except httpx.HTTPError as e:
                    logger.warning("HTTP error fetching cover art from %s: %s", cover_url, e)
                except Exception as e:
                    logger.warning("Error fetching cover art from %s: %s", cover_url, e)
            elif cover_url:
                logger.warning("Cover art URL rejected by SSRF protection: %s", cover_url)

        job.last_metadata = {}

        # Check if item has album_id or matches an existing album in catalog
        job.target_album, job.expected_tracks = resolve_download_expected_tracks(db, job.item, job.req)

        job.remaining_expected_tracks = list(job.expected_tracks)
        job.placed_to_track = {}
        # placed path -> (recycle result, old file row) for old files recycled right before an in-place replace
        job.recycled_in_place = {}
        # Files with no catalog match when the release has expected tracks: left on disk for manual import.
        job.held_files = []
        job.held_meta = {}
        job.duplicate_files = []
        job.blocked_destinations = []
        job.blocked_owner_title = None
        job.duplicate_is_twin = False
        job.duplicate_not_upgrade = False
        job.escaped_root = False

    def _apply_matched_track(
        self,
        db: Database,
        ctx: _PollContext,
        job: _ImportJob,
        metadata: dict[str, Any],
        matched: dict[str, Any],
    ) -> None:
        """Applies catalog track/album metadata onto a matched file before path construction."""
        if matched in job.remaining_expected_tracks:
            job.remaining_expected_tracks.remove(matched)
        metadata["title"] = matched["title"]
        metadata["track_number"] = int(matched.get("track_number") or 1)
        metadata["disc_number"] = int(matched.get("disc_number") or 1)
        matched_album = (
            db.get_library_album(str(matched["album_id"]))
            if matched.get("album_id")
            and (not job.target_album or str(matched["album_id"]) != str(job.target_album.get("id")))
            else job.target_album
        )
        if matched_album:
            _apply_catalog_album(
                metadata,
                matched_album,
                db.get_library_artist(matched_album["artist_id"]) if matched_album.get("artist_id") else None,
                ctx.media_settings,
                db=db,
            )

    def _request_target(
        self,
        db: Optional[Database],
        job: _ImportJob,
    ) -> tuple[Optional[str], str, Optional[float]]:
        """Returns (wanted_title, request_album, wanted_duration) for version checks."""
        req_id = job.item.get("request_id")
        req = db.get_request(str(req_id)) if db is not None and req_id is not None else job.req
        req_title = str(req["title"]) if req and req.get("title") else None
        wanted_title = req_title or (wanted_song(db, job.item)[0] if db is not None else None)
        req_album = str((req.get("album") if req else None) or "")
        if db is None or not wanted_title:
            return wanted_title, req_album, None

        track_id = job.item.get("track_id")
        track = db.get_library_track(str(track_id)) if track_id is not None else None
        cat_id = (
            db.get_request_catalog_link(str(req["id"]))[0]
            if req and req.get("id") is not None
            else None
        )
        if track is None and cat_id is not None:
            track = db.get_library_track(str(cat_id))

        if not req_album and track and track.get("album_id") is not None:
            alb = db.get_library_album(str(track["album_id"]))
            if alb and alb.get("title"):
                req_album = str(alb["title"])

        wanted_duration: Optional[float] = None
        if track and track.get("title"):
            track_title = str(track["title"])
            if same_song_title(track_title, wanted_title) and version_words(track_title) == version_words(wanted_title):
                dur = track.get("duration_seconds")
                try:
                    wanted_duration = float(dur) if dur is not None else None
                except (ValueError, TypeError):
                    wanted_duration = None
        return wanted_title, req_album, wanted_duration

    @staticmethod
    def _request_or_catalog_artist(job: _ImportJob) -> str:
        """Resolve the request or catalog artist name for version-word checks."""
        artist = str((job.req.get("artist") if job.req else None) or job.item.get("artist") or "")
        if not artist and job.target_album and job.target_album.get("artist_id") and job.db is not None:
            art_row = job.db.get_library_artist(str(job.target_album["artist_id"]))
            if art_row and art_row.get("name"):
                artist = str(art_row["name"])
        return artist

    @staticmethod
    def _text_has_extra_recording_version(
        text: str,
        allowed: set[str],
        *,
        strict_live: bool = False,
    ) -> bool:
        """True when text contains a recording version word not present in allowed."""
        return _shared_text_has_extra_recording_version(text, allowed, strict_live=strict_live)

    def _has_extra_recording_version(
        self,
        job: _ImportJob,
        file_album: str,
        wanted_title: str,
        req_album: str,
        af: Optional[Path],
        *,
        file_title: str = "",
    ) -> bool:
        """True when file tags or source folder add a live/acoustic/etc. qualifier not in the target."""
        artist = self._request_or_catalog_artist(job)
        allowed = set(version_words(f"{wanted_title} {req_album} {artist}"))
        if "unplugged" in allowed:
            allowed.add("live")
        if file_title and self._text_has_extra_recording_version(file_title, allowed, strict_live=True):
            return True
        if self._text_has_extra_recording_version(file_album, allowed):
            return True
        if af is not None:
            folder = Path(af).parent
            if _DISC_DIR_RE.match(folder.name) and folder.parent != folder:
                folder = folder.parent
            folder_name = folder.name
            if not (artist and folder_name.casefold() == artist.strip().casefold()):
                if self._text_has_extra_recording_version(folder_name, allowed):
                    return True
        return False

    def _is_different_version(
        self,
        job: _ImportJob,
        metadata: dict[str, Any],
        wanted_title: str,
        af: Optional[Path] = None,
    ) -> bool:
        """True when version qualifiers or duration indicate a different recording from the request."""
        _, req_album, wanted_duration = self._request_target(job.db, job)
        file_title = str(metadata.get("title") or "")
        file_album = str(metadata.get("album") or "")
        if req_album:
            if version_words(f"{file_title} {file_album}") != version_words(f"{wanted_title} {req_album}"):
                return True
        elif version_words(file_title) != version_words(wanted_title):
            return True
        if self._has_extra_recording_version(job, file_album, wanted_title, req_album, af):
            return True
        file_duration = metadata.get("duration") or metadata.get("duration_seconds")
        if wanted_duration is not None and _durations_conflict(file_duration, wanted_duration):
            return True
        return False

    def _owned_upgrade_match(
        self,
        db: Database,
        ctx: _PollContext,
        job: _ImportJob,
        af: Path,
        metadata: dict[str, Any],
        owned: Optional[dict[str, Any]],
        title: str,
        duration: Any,
    ) -> tuple[Optional[dict[str, Any]], bool]:
        """Matches a below-cutoff owned equivalent for strict upgrade; returns (track, blocked_as_duplicate)."""
        if not owned or owned.get("cutoff_met"):
            return None, False
        owned_title = str(owned.get("title") or "")
        if not same_song_title(owned_title, title):
            return None, False
        if _durations_conflict(duration, owned.get("duration_seconds")):
            return None, False
        if self._is_different_version(job, metadata, owned_title, af=af):
            return None, False
        trk = db.get_library_track(str(owned["id"]))
        if not trk:
            return None, False
        album_id = trk.get("album_id") or owned.get("album_id")
        owned_album = db.get_library_album(str(album_id)) if album_id is not None else None
        owned_album_title = str((owned_album.get("title") if owned_album else None) or "")
        file_title = str(metadata.get("title") or "")
        file_album = str(metadata.get("album") or "")
        if version_words(f"{file_title} {file_album}") != version_words(f"{owned_title} {owned_album_title}"):
            return None, False
        if self._existing_file_blocks_placement(db, job, af, metadata, trk, from_owned_upgrade=True):
            return None, True
        self._apply_matched_track(db, ctx, job, metadata, trk)
        return trk, False

    def _reject_wrong_song(
        self,
        job: _ImportJob,
        af: Path,
        metadata: dict[str, Any],
        track: Optional[dict[str, Any]],
        ctx: _PollContext,
    ) -> bool:
        """Hold files whose AcoustID fingerprint identifies a different song; record confirmed acoustid_id."""
        if track is None:
            return False
        album_id = track.get("album_id")
        if album_id is not None and job.db is not None:
            if _is_dj_mix_album(job.db.get_library_album(str(album_id))):
                return False
        elif _is_dj_mix_album(job.target_album):
            return False

        artist_row = (
            job.db.get_library_artist(str(track["artist_id"]))
            if job.db is not None and track.get("artist_id") is not None
            else None
        )
        artist_name = _non_va_artist(
            artist_row.get("name") if artist_row else None,
            job.item.get("artist"),
            metadata.get("artist"),
        )
        file_duration = metadata.get("duration") or metadata.get("duration_seconds")
        result = fingerprint_verdict(
            af,
            ctx.media_settings,
            track,
            artist_name=artist_name,
            file_duration=file_duration,
        )
        if not result:
            return False
        verdict = result.get("wrong_song")
        if verdict is None:
            if result.get("acoustid_id"):
                job.acoustid_ids[str(af)] = str(result["acoustid_id"])
            return False

        job.held_files.append(str(af))
        job.held_meta[str(af)] = metadata
        job.wrong_song_files[str(af)] = verdict
        if not job.held_msg:
            title = verdict.get("title") or "unknown"
            if verdict.get("different_version"):
                if file_duration is not None:
                    try:
                        dur_str = f"{round(float(file_duration))}s"
                    except (TypeError, ValueError):
                        dur_str = "?s"
                else:
                    dur_str = "?s"
                job.held_msg = f'Different version: the audio is "{title}" ({dur_str}), not the requested one'
            else:
                artist = verdict.get("artist") or "unknown"
                wanted = track.get("title") or ""
                job.held_msg = f'Wrong song: the audio is "{title}" by {artist}, not "{wanted}"'
        return True

    def _hold_if_different_version(
        self,
        job: _ImportJob,
        af: Path,
        metadata: dict[str, Any],
        track: Optional[dict[str, Any]],
    ) -> bool:
        """Hold a single-track file whose tags or source folder indicate a different recording version."""
        if track is None or job.item.get("item_type") != "track":
            return False
        req_title, req_album, _wanted_duration = self._request_target(job.db, job)
        wanted_title = req_title or str(track.get("title") or "")
        file_title = str(metadata.get("title") or "")
        file_album = str(metadata.get("album") or "")
        if not self._has_extra_recording_version(
            job, file_album, wanted_title, req_album, af, file_title=file_title
        ):
            return False
        job.held_files.append(str(af))
        job.held_meta[str(af)] = metadata
        if not job.held_msg:
            display_title = file_title or af.stem
            job.held_msg = f"Different version ({display_title} / {file_album})"
        return True

    def _is_wrong_version_hold(self, db: Database, job: _ImportJob) -> bool:
        """True when an automated single-track download held only files for a different song or version."""
        if job.item.get("item_type") != "track":
            return False
        if not job.item.get("request_id") and not job.item.get("track_id"):
            return False
        if job.imported_paths or not job.held_files or job.blocked_destinations:
            return False
        if download_trigger_kwargs(db, job.download_id).get("trigger") == TRIGGER_MANUAL:
            return False
        if all(path in job.wrong_song_files for path in job.held_files):
            return True
        wanted_title, _, _ = self._request_target(db, job)
        if not wanted_title:
            return False
        for path in job.held_files:
            if path in job.wrong_song_files:
                continue
            metadata = job.held_meta.get(path)
            if not metadata:
                return False
            file_title = str(metadata.get("title") or "")
            if same_song_title(file_title, wanted_title) and not self._is_different_version(
                job, metadata, wanted_title, af=Path(path)
            ):
                return False
        return True

    @staticmethod
    def _mark_wrong_version_warning(db: Database, job: _ImportJob, msg: str) -> None:
        """Mark download WARNING and pin finished torrent progress to 100% to protect seeding data."""
        db.update_download_status(
            job.download_id, status=DownloadStatus.WARNING.value, error_message=msg
        )
        if is_torrent_driver_type(job.driver_type):
            db.update_download_progress(job.download_id, 100.0)

    @staticmethod
    def _library_root_for_job(job: _ImportJob) -> Optional[Path]:
        """Resolve the library root for containment guards, from job.root_path or media settings."""
        if job.root_path is not None:
            return Path(job.root_path).resolve()
        if job.db is not None:
            raw_root = str(job.db.get_media_management_settings().get("root_folder_path") or "").strip()
            if raw_root:
                return Path(raw_root).resolve()
        return None

    @staticmethod
    def _is_safe_held_cleanup_path(
        p: Path,
        roots: Any,
        lib_root: Optional[Path],
    ) -> bool:
        """True only when p resolves inside allowed_roots and outside the library root."""
        try:
            resolved = p.resolve()
        except (OSError, RuntimeError, ValueError) as exc:
            logger.warning("Could not resolve held wrong-version file %s: %s", p, exc)
            return False
        if not roots.is_allowed(resolved):
            logger.warning("Refusing to delete held wrong-version file %s outside allowed download roots", p)
            return False
        if lib_root is not None and resolved.is_relative_to(lib_root):
            logger.warning("Refusing to delete held wrong-version file %s under library root %s", p, lib_root)
            return False
        return True

    def _cleanup_held_wrong_version_sources(self, job: _ImportJob) -> None:
        """Delete non-hardlinked Soulseek/move held files and prune empty parent dirs on retry."""
        if is_read_only():
            log_blocked("wrong-version source cleanup")
            return
        if is_torrent_driver_type(job.driver_type):
            return
        if job.driver_type != "slskd" and job.import_mode != "move":
            return
        roots = getattr(self, "allowed_roots", None)
        if roots is None:
            logger.warning("Skipping held wrong-version cleanup for download %s: no allowed_roots", job.download_id)
            return
        lib_root = self._library_root_for_job(job)
        deleted: list[str] = []
        for raw in job.held_files:
            p = Path(raw)
            if not self._is_safe_held_cleanup_path(p, roots, lib_root):
                continue
            try:
                st = p.stat()
            except FileNotFoundError:
                continue
            except OSError as exc:
                logger.warning("Failed to stat held wrong-version file %s: %s", raw, exc)
                continue
            if st.st_nlink != 1:
                logger.info("Keeping hardlinked held file %s (st_nlink=%d)", raw, st.st_nlink)
                continue
            try:
                p.unlink(missing_ok=True)
                deleted.append(raw)
            except OSError as exc:
                logger.warning("Failed to delete held wrong-version file %s: %s", raw, exc)
        if deleted:
            self._prune_source_dirs(job, deleted, allow_held=True)

    def _handle_wrong_version_hold(self, db: Database, job: _ImportJob) -> bool:
        """Auto-blocklists and retries wrong-version track holds up to 3 times per request or track."""
        if not self._is_wrong_version_hold(db, job):
            return False
        req_id = job.item.get("request_id")
        if req_id:
            kv_key = f"auto_reject:{req_id}"
        else:
            kv_key = f"auto_reject:track:{job.item['track_id']}"
        raw_count = db.get_kv(kv_key)
        try:
            reject_count = int(raw_count) if raw_count is not None else 0
        except (TypeError, ValueError):
            reject_count = 0

        if reject_count >= 3:
            held_msg = str(job.held_msg or "").removeprefix("Retried import: ")
            msg = f"Wrong version three times — check this one by hand: {held_msg}"
            if str(job.item.get("error_message") or "").startswith("Retried import") and not msg.startswith(
                "Retried import: "
            ):
                msg = f"Retried import: {msg}"
            self._mark_wrong_version_warning(db, job, msg)
            return True

        db.set_kv(kv_key, str(reject_count + 1))
        first_path = job.held_files[0]
        first_meta = job.held_meta.get(first_path, {})
        file_title = str(first_meta.get("title") or Path(first_path).stem)
        file_album = str(first_meta.get("album") or "")
        wrong_verdict = job.wrong_song_files.get(first_path)
        if wrong_verdict and not wrong_verdict.get("different_version"):
            fp_title = wrong_verdict.get("title") or file_title
            fp_artist = wrong_verdict.get("artist") or "unknown"
            msg = f"Wrong song ({fp_title} / {fp_artist}); blocklisted and searching again"
        else:
            msg = f"Different version ({file_title} / {file_album}); blocklisted and searching again"
        if str(job.item.get("error_message") or "").startswith("Retried import") and not msg.startswith(
            "Retried import: "
        ):
            msg = f"Retried import: {msg}"
        self._mark_wrong_version_warning(db, job, msg)
        db.record_download_event(
            "auto_blocklisted",
            download_id=str(job.download_id),
            message=msg,
        )
        logger.info("Download %s: %s", job.download_id, msg)
        self._cleanup_held_wrong_version_sources(job)

        download_id = str(job.download_id)

        def _target() -> None:
            try:
                activity_service.native_retry_queue_item(
                    db, download_id, actor_user_id=None, blocklist=True, reason=msg
                )
            except Exception as exc:  # noqa: BLE001 - background thread must log rather than die silently
                logger.warning(
                    "Auto-reject retry failed for download %s: %s",
                    download_id,
                    safe_exc(exc),
                )

        threading.Thread(
            target=_target,
            daemon=True,
            name=f"auto-reject-{download_id}",
        ).start()
        return True

    def _cross_album_match(
        self,
        db: Database,
        ctx: _PollContext,
        job: _ImportJob,
        metadata: dict[str, Any],
        duration: Optional[float],
    ) -> Optional[dict[str, Any]]:
        """Matches an unplaced file to an empty track on another album of candidate artists."""
        title = metadata.get("title") or ""
        alt = find_fileless_equivalent(
            db,
            candidate_artist_ids(db, job.item, metadata.get("artist")),
            title,
            duration,
            isrc=metadata.get("isrc"),
        )
        if not alt:
            return None
        logger.info(
            "Download %s: %s matches %s on another album; importing there",
            job.download_id,
            title,
            alt.get("title"),
        )
        metadata["title"] = alt["title"]
        metadata["track_number"] = int(alt.get("track_number") or 1)
        metadata["disc_number"] = int(alt.get("disc_number") or 1)
        alt_album = db.get_library_album(str(alt["album_id"]))
        alt_artist = db.get_library_artist(str(alt["artist_id"])) if alt.get("artist_id") else None
        if alt_album:
            _apply_catalog_album(
                metadata,
                alt_album,
                alt_artist,
                ctx.media_settings,
                db=db,
            )
        return alt

    @staticmethod
    def _prefer_wanted_track(
        job: _ImportJob,
        metadata: dict[str, Any],
        matched: Optional[dict[str, Any]],
        strength: str,
    ) -> tuple[Optional[dict[str, Any]], str]:
        """A single-track grab whose file is titled like the wanted track lands on the wanted track, not a neighbour.

        An unmatched file stays unmatched: it goes through the owned-elsewhere / hold rules, never onto the wanted row.
        """
        wanted_id = str(job.item.get("track_id") or "")
        if not wanted_id or matched is None or str(matched.get("id") or "") == wanted_id:
            return matched, strength
        file_title = _effective_file_title(metadata)
        for t in job.remaining_expected_tracks:
            if str(t.get("id") or "") == wanted_id and titles_match(t.get("title") or "", file_title):
                return t, MATCH_STRONG
        return matched, strength

    @staticmethod
    def _upgrade_profile(
        db: Database, job: _ImportJob, existing: dict[str, Any]
    ) -> Optional[QualityProfile]:
        """Resolve the QualityProfile governing an upgrade check, returning None when none is configured."""
        profile_dict = None
        if job.req:
            if job.req.get("quality_profile_id"):
                profile_dict = db.get_quality_profile(job.req["quality_profile_id"])
        elif existing.get("track_id"):
            trk = db.get_library_track(str(existing["track_id"]))
            if trk and trk.get("artist_id"):
                art = db.get_library_artist(str(trk["artist_id"]))
                if art and art.get("quality_profile_id"):
                    profile_dict = db.get_quality_profile(art["quality_profile_id"])
        profile_dict = profile_dict or db.get_default_quality_profile()
        return _to_quality_profile(profile_dict) if profile_dict else None

    @staticmethod
    def _score_same_quality_upgrade(
        db: Database,
        job: _ImportJob,
        existing: dict[str, Any],
        metadata: dict[str, Any],
        profile: QualityProfile,
        parsed_title: Any,
        old_quality: str,
    ) -> bool:
        """Compare a release whose title matches the file's codec against ``current_upgrade_floor``."""
        req_artist = job.req.get("artist") if job.req else None
        artist_name = req_artist or job.item.get("artist") or metadata.get("artist")
        tags = delay_gate.artist_tags(db, artist_name)
        new_res = evaluate_release(
            parsed_title,
            profile,
            protocol=job.item.get("protocol") or None,
            indexer_id=job.item.get("indexer_id") or None,
            indexer_name=job.item.get("indexer") or None,
            artist_tags=tags,
        )
        if not new_res.is_acceptable:
            return False
        if not old_quality:
            return True
        existing_track_id = str(existing["track_id"]) if existing.get("track_id") else None
        trk = db.get_library_track(existing_track_id) if existing_track_id else None
        album_id = str(trk["album_id"]) if trk and trk.get("album_id") else None
        req_id = str(job.item["request_id"]) if job.item.get("request_id") else None
        floor = current_upgrade_floor(
            db,
            profile,
            old_quality,
            request_id=req_id,
            track_id=existing_track_id,
            album_id=album_id,
            artist_tags=tags,
        )
        return new_res.score > floor

    @staticmethod
    def _is_audio_quality_issue(db: Database, issue_id: Optional[str]) -> bool:
        """True when ``issue_id`` refers to an audio_quality issue (which requires a strictly better replacement)."""
        if not issue_id:
            return False
        issue = db.get_issue(issue_id)
        return bool(issue and issue.get("issue_type") == IssueType.AUDIO_QUALITY.value)

    @classmethod
    def _is_strict_upgrade(
        cls, db: Database, job: _ImportJob, existing: dict[str, Any], metadata: dict[str, Any]
    ) -> bool:
        """True when the new file may replace the one on disk for the download's own track.

        An explicit non-audio-quality issue replacement always may, and so does a grab picked by hand (an interactive
        search or a rejected-release replacement, trigger ``manual`` or non-audio-quality ``issue``): the admin chose it,
        so a same-quality file replaces the old one. Automatic grabs and ``audio_quality`` issue replacements keep the
        rules below. When the new file's quality or the quality profile cannot be evaluated there is nothing to compare,
        so the grab replaces as it always did. When the download's release title parses to the same quality as the file's
        codec, score it against ``current_upgrade_floor`` just like the backlog search so same-tier higher-format-score
        upgrades are accepted; otherwise compare tiers.
        """
        issue_id: Optional[str] = None
        try:
            issue_id = db.get_download_replacement_issue(str(job.download_id))
            if issue_id and not cls._is_audio_quality_issue(db, issue_id):
                return True
        except sqlite3.Error as exc:
            logger.warning("Could not look up replacement issue for %s: %s", job.download_id, safe_exc(exc))
        try:
            grab_trigger = db.get_download_grab_trigger(str(job.download_id))
            if grab_trigger == TRIGGER_MANUAL:
                logger.info("Replacing %s: chosen by hand", job.download_id)
                return True
            if grab_trigger == TRIGGER_ISSUE:
                ref_issue_id = issue_id or (download_trigger_kwargs(db, job.download_id) or {}).get("trigger_ref")
                if not cls._is_audio_quality_issue(db, ref_issue_id):
                    logger.info("Replacing %s: chosen by hand", job.download_id)
                    return True
        except sqlite3.Error as exc:
            logger.warning("Could not look up grab trigger for %s: %s", job.download_id, safe_exc(exc))
        new_quality = _quality_from_codec(metadata)
        old_quality = str(existing.get("quality_name") or "")
        if not new_quality:
            return True
        profile = cls._upgrade_profile(db, job, existing)
        if not profile:
            return True
        title = str(job.item.get("title") or "").strip()
        parsed_title = parse_release_title(title) if title else None
        if parsed_title is not None and parsed_title.quality == new_quality:
            return cls._score_same_quality_upgrade(
                db, job, existing, metadata, profile, parsed_title, old_quality
            )
        new_res = evaluate_release(parse_release_title(new_quality), profile)
        if new_res.tier is None or not new_res.is_acceptable:
            return False
        old_res = evaluate_release(parse_release_title(old_quality), profile)
        return old_res.tier is None or new_res.tier < old_res.tier

    @staticmethod
    def _book_duplicate(
        job: _ImportJob,
        track: dict[str, Any],
        af: Optional[Path],
    ) -> None:
        if af is not None:
            job.duplicate_files.append(str(af))
        if not job.duplicate_owned_title and track.get("title"):
            job.duplicate_owned_title = str(track["title"])
        if not job.duplicate_owned_track_id and track.get("id"):
            job.duplicate_owned_track_id = str(track["id"])

    @staticmethod
    def _is_wanted_song_match(
        db: Database,
        job: _ImportJob,
        matched_track: dict[str, Any],
        *,
        from_owned_upgrade: bool = False,
        existing_file: Optional[dict[str, Any]] = None,
    ) -> bool:
        """True when ``matched_track`` is the song this download wanted (by ID or title for unlinked/upgrade matches)."""
        track_id = str(matched_track.get("id") or "")
        wanted_id = str(job.item.get("track_id") or "")
        if wanted_id and track_id and track_id == wanted_id:
            return True
        if str(job.item.get("item_type") or "track").lower() == "album" and not wanted_id:
            return False
        if existing_file is None or existing_file.get("cutoff_met"):
            return False
        if not wanted_id or from_owned_upgrade or db.get_library_file_for_track(wanted_id) is None:
            wanted_title, wanted_dur = wanted_song(db, job.item)
            if not wanted_title or not same_song_title(matched_track.get("title"), wanted_title):
                return False
            matched_dur = matched_track.get("duration_seconds")
            if wanted_dur and matched_dur and float(wanted_dur) > 0 and float(matched_dur) > 0:
                if abs(float(wanted_dur) - float(matched_dur)) > 5.0:
                    return False
            return True
        return False

    def _existing_file_blocks_placement(
        self,
        db: Database,
        job: _ImportJob,
        af: Path,
        metadata: dict[str, Any],
        matched: dict[str, Any],
        *,
        from_owned_upgrade: bool = False,
    ) -> bool:
        """True (and the file is booked as a duplicate) when ``matched`` already has a file this one must not replace."""
        track_id = str(matched.get("id") or "")
        existing = db.get_library_file_for_track(track_id) if track_id else None
        if existing is None:
            return False
        wanted_id = str(job.item.get("track_id") or "")
        own_track = not wanted_id or track_id == wanted_id or from_owned_upgrade
        if own_track and self._is_strict_upgrade(db, job, existing, metadata):
            return False
        logger.info(
            "Download %s: %s would replace the file already on '%s'; discarding as duplicate",
            job.download_id,
            af.name,
            matched.get("title"),
        )
        self._book_duplicate(job, matched, af)
        if self._is_wanted_song_match(
            db, job, matched, from_owned_upgrade=from_owned_upgrade, existing_file=existing
        ):
            job.duplicate_not_upgrade = True
        return True

    @classmethod
    def _book_twin_duplicate(
        cls,
        job: _ImportJob,
        desired_path: Path,
        owner: dict[str, Any],
        af: Optional[Path],
    ) -> None:
        file_name = af.name if af is not None else desired_path.name
        logger.info(
            "Download %s: %s is the same song as '%s' already at %s; discarding as duplicate",
            job.download_id,
            file_name,
            owner.get("title") or desired_path.name,
            desired_path,
        )
        cls._book_duplicate(job, owner, af)
        job.duplicate_is_twin = True

    @staticmethod
    def _book_destination_hold(
        job: _ImportJob,
        desired_path: Path,
        metadata: dict[str, Any],
        owner: Optional[dict[str, Any]],
        af: Optional[Path],
    ) -> None:
        owner_label = str(owner["title"]) if owner and owner.get("title") else desired_path.name
        file_label = af.name if af is not None else desired_path.name
        logger.warning("Holding %s: destination %s already holds '%s'", file_label, desired_path, owner_label)
        if af is not None:
            job.held_files.append(str(af))
            job.held_meta[str(af)] = metadata
        job.blocked_destinations.append(str(desired_path))
        job.blocked_owner_title = owner_label
        if not job.held_msg:
            job.held_msg = (
                f"The file's place in the library already holds '{owner_label}' — check whether it's a different version"
            )

    def _destination_blocks_placement(
        self,
        db: Database,
        job: _ImportJob,
        desired_path: Path,
        metadata: dict[str, Any],
        matched_expected_track: Optional[dict[str, Any]],
        af: Optional[Path] = None,
    ) -> str:
        """Classify whether ``desired_path`` can be written, retargeted, treated as duplicate, held, or blocked."""
        if str(desired_path) in job.imported_paths:
            logger.warning("Two files map to %s; kept the first", desired_path)
            if af is not None:
                job.duplicate_files.append(str(af))
            return "block"
        if not desired_path.exists():
            return "place"
        existing = db.get_library_file_by_path(str(desired_path))
        owner = (
            db.get_library_track(str(existing["track_id"]))
            if existing and existing.get("track_id")
            else None
        )
        if owner is not None and matched_expected_track is not None:
            if str(owner.get("id") or "") == str(matched_expected_track.get("id") or ""):
                if existing is not None and self._is_strict_upgrade(db, job, existing, metadata):
                    return "place"
                file_name = af.name if af is not None else desired_path.name
                logger.info(
                    "Download %s: %s would replace the file already on '%s'; discarding as duplicate",
                    job.download_id,
                    file_name,
                    matched_expected_track.get("title") or desired_path.name,
                )
                self._book_duplicate(job, matched_expected_track, af)
                if self._is_wanted_song_match(db, job, matched_expected_track, existing_file=existing):
                    job.duplicate_not_upgrade = True
                return "duplicate"
            if _is_recording_twin(owner, matched_expected_track):
                if existing is not None and self._is_strict_upgrade(db, job, existing, metadata):
                    return "retarget"
                self._book_twin_duplicate(job, desired_path, owner, af)
                return "duplicate"
        self._book_destination_hold(job, desired_path, metadata, owner, af)
        return "hold"

    def _apply_destination_verdict(
        self,
        db: Database,
        job: _ImportJob,
        target_path: Path,
        metadata: dict[str, Any],
        matched_expected_track: Optional[dict[str, Any]],
        af: Path,
        *,
        pre_recycled: Optional[tuple[DisposeResult, dict[str, Any]]] = None,
        allow_retarget: bool = True,
        require_unoccupied: bool = False,
    ) -> tuple[bool, Optional[dict[str, Any]]]:
        """Classify ``target_path`` and apply retarget/restore side effects; returns (proceed, matched_track)."""
        verdict = self._destination_blocks_placement(
            db, job, target_path, metadata, matched_expected_track, af=af
        )
        if verdict == "place":
            if require_unoccupied and target_path.exists():
                logger.warning("Two files map to %s; kept the first", target_path)
                if pre_recycled is not None:
                    restore_recycled(pre_recycled[0])
                return False, matched_expected_track
            return True, matched_expected_track
        if verdict == "retarget" and allow_retarget and not require_unoccupied:
            existing = db.get_library_file_by_path(str(target_path))
            owner = (
                db.get_library_track(str(existing["track_id"]))
                if existing and existing.get("track_id")
                else None
            )
            if owner is not None:
                return True, owner
        if verdict == "retarget" and require_unoccupied:
            logger.warning("Two files map to %s; kept the first", target_path)
        if pre_recycled is not None:
            restore_recycled(pre_recycled[0])
        return False, matched_expected_track

    def _place_one_file(  # noqa: C901, PLR0915
        self,
        db: Database,
        ctx: _PollContext,
        job: _ImportJob,
        af: Path,
    ) -> None:
        """Place, tag, and enrich a single audio file."""
        assert job.root_path is not None
        is_pack_grab = bool(_parse_job_selected_files(job.item))
        pack_wanted_title: Optional[str] = None
        if is_pack_grab:
            _, candidate_wanted = _resolve_job_wanted_track_and_title(job)
            if candidate_wanted and candidate_wanted != job.item.get("title"):
                pack_wanted_title = candidate_wanted

        source_album: Optional[str] = None
        try:
            metadata = inspect_audio_file(af)
            source_album = str(metadata.get("album") or "").strip() or None
        except Exception as e:
            logger.warning("Mutagen inspection failed for %s: %s; using item defaults", af, e)
            cand_title = _candidate_file_title(af, {}, job.item.get("artist"))
            if is_pack_grab and cand_title:
                cand_title = _clean_pack_title(cand_title, pack_wanted_title)
            metadata = {
                "artist": job.item.get("artist", "Unknown Artist"),
                "title": cand_title,
                "album": (job.req or {}).get("album") or job.item.get("album") or (job.item.get("title") if job.item.get("item_type") == "album" else "Unknown Album"),
                "file_path": str(af),
                "extension": af.suffix.lower(),
                "track_number": None,
                "disc_number": 1,
                "total_discs": 1,
            }

        # Fallbacks for empty tags
        if not metadata.get("artist"):
            metadata["artist"] = job.item.get("artist") or "Unknown Artist"
        if not metadata.get("title"):
            cand_title = _candidate_file_title(af, metadata, job.item.get("artist"))
            if is_pack_grab and cand_title:
                cand_title = _clean_pack_title(cand_title, pack_wanted_title)
            metadata["title"] = cand_title
        if not metadata.get("album"):
            metadata["album"] = (job.req or {}).get("album") or job.item.get("album") or "Unknown Album"

        orig_meta = dict(metadata)
        tag_artist = metadata.get("artist")
        tag_mbid = metadata.get("musicbrainz_artistid")

        # Reconcile against expected catalog tracks if present
        matched_expected_track = None
        file_weak_strength: Optional[str] = None
        weak_match_detail: Optional[dict[str, Any]] = None
        if job.remaining_expected_tracks:
            reconciled_track, match_strength, match_reason = reconcile_audio_file_to_track_explained(
                metadata, job.remaining_expected_tracks
            )
            matched_expected_track, match_strength = self._prefer_wanted_track(
                job, metadata, reconciled_track, match_strength
            )
            if matched_expected_track is not reconciled_track:
                match_reason = "wanted_preferred"
            matched_expected_track, fp_confirmed = _fingerprint_fallback_match_explained(
                af,
                ctx.media_settings,
                job.remaining_expected_tracks,
                matched_expected_track,
                match_strength,
                file_title=metadata.get("title"),
            )
            if fp_confirmed:
                match_strength = MATCH_STRONG
                match_reason = None
            if matched_expected_track is not None and match_strength != MATCH_STRONG:
                file_weak_strength = match_strength
                weak_match_detail = {
                    "reason": match_reason,
                    "file_title": metadata.get("title"),
                    "file_track_number": metadata.get("track_number"),
                    "file_disc_number": metadata.get("disc_number"),
                    "file_duration": metadata.get("duration") or metadata.get("duration_seconds"),
                }
            if self._reject_wrong_song(job, af, metadata, matched_expected_track, ctx):
                return
            if self._hold_if_different_version(job, af, orig_meta, matched_expected_track):
                return
            if matched_expected_track and self._existing_file_blocks_placement(
                db, job, af, metadata, matched_expected_track
            ):
                return
            if matched_expected_track:
                job.remaining_expected_tracks.remove(matched_expected_track)
                metadata["title"] = matched_expected_track["title"]
                metadata["track_number"] = int(matched_expected_track.get("track_number") or 1)
                metadata["disc_number"] = int(matched_expected_track.get("disc_number") or 1)
                matched_album = (
                    db.get_library_album(str(matched_expected_track["album_id"]))
                    if matched_expected_track.get("album_id")
                    and (not job.target_album or str(matched_expected_track["album_id"]) != str(job.target_album.get("id")))
                    else job.target_album
                )
                if matched_album:
                    _apply_catalog_album(
                        metadata,
                        matched_album,
                        db.get_library_artist(matched_album["artist_id"]) if matched_album.get("artist_id") else None,
                        ctx.media_settings,
                        db=db,
                    )

        if job.expected_tracks and matched_expected_track is None:
            cand_target = Path(build_track_path(metadata, ctx.media_settings)).resolve()
            if str(cand_target) in job.imported_paths:
                logger.warning("Two files map to %s; kept the first", cand_target)
                job.duplicate_files.append(str(af))
                return
            artist_id = _download_artist_id(db, job.item, job.target_album)
            title = metadata.get("title") or ""
            duration = metadata.get("duration") or metadata.get("duration_seconds")
            owned = find_owned_for_item(
                db,
                job.item,
                title,
                duration,
                tag_artist=metadata.get("artist"),
                artist_id=artist_id,
            )
            if owned and owned.get("cutoff_met"):
                logger.info(
                    "Download %s: %s is already in the library as %s; discarding duplicate",
                    job.download_id,
                    title,
                    owned.get("title"),
                )
                job.duplicate_files.append(str(af))
                if not job.duplicate_owned_title and owned.get("title"):
                    job.duplicate_owned_title = str(owned["title"])
                if not job.duplicate_owned_track_id and owned.get("id"):
                    job.duplicate_owned_track_id = str(owned["id"])
                return

            if job.selected_track_match:
                sel_path, sel_track = job.selected_track_match
                if af.resolve() == sel_path.resolve():
                    if self._reject_wrong_song(job, af, metadata, sel_track, ctx):
                        return
                    if self._hold_if_different_version(job, af, orig_meta, sel_track):
                        return
                    matched_expected_track = sel_track
                    if self._existing_file_blocks_placement(
                        db, job, af, metadata, matched_expected_track
                    ):
                        return
                    self._apply_matched_track(db, ctx, job, metadata, matched_expected_track)

            if matched_expected_track is None:
                matched_expected_track = self._cross_album_match(db, ctx, job, metadata, duration)
                if matched_expected_track is None and add_wanted_song_from_musicbrainz(
                    db, job.item, metadata, duration
                ):
                    matched_expected_track = self._cross_album_match(db, ctx, job, metadata, duration)
                if matched_expected_track is None:
                    matched_expected_track, blocked = self._owned_upgrade_match(
                        db, ctx, job, af, metadata, owned, title, duration
                    )
                    if blocked:
                        return
                if matched_expected_track is None:
                    logger.warning(
                        "Holding unmatched file %s for download %s (manual import required)", af, job.download_id
                    )
                    job.held_files.append(str(af))
                    job.held_meta[str(af)] = metadata
                    return
                if self._reject_wrong_song(job, af, metadata, matched_expected_track, ctx):
                    return
                if self._hold_if_different_version(job, af, orig_meta, matched_expected_track):
                    return

        # Disc 1 of a multi-disc release must use the multi-disc format only when owned files span multiple discs.
        known_discs: list[int] = [1]
        try:
            known_discs.append(int(metadata.get("disc_number") or 1))
        except (TypeError, ValueError):
            pass
        for t in job.placed_to_track.values():
            try:
                known_discs.append(int(t.get("disc_number") or 1))
            except (TypeError, ValueError):
                pass
        target_album_for_file = (
            db.get_library_album(str(matched_expected_track["album_id"]))
            if matched_expected_track and matched_expected_track.get("album_id")
            else job.target_album
        )
        if target_album_for_file and target_album_for_file.get("id"):
            known_discs.append(db.max_owned_disc(str(target_album_for_file["id"])))
        metadata["total_discs"] = max(known_discs)


        if not metadata.get("artist_folder"):
            existing_f = _existing_folder_for_tags(db, metadata, ctx.media_settings)
            if existing_f:
                metadata["artist_folder"] = existing_f

        metadata["track_credits"] = naming_credits(
            db,
            matched_expected_track.get("id") if matched_expected_track else None,
            str(metadata.get("title") or ""),
            tag_artist,
            tag_mbid,
        )
        job.last_metadata = metadata

        target_str = build_track_path(metadata, ctx.media_settings)
        desired_path = Path(target_str).resolve()
        proceed, matched_expected_track = self._apply_destination_verdict(
            db, job, desired_path, metadata, matched_expected_track, af
        )
        if not proceed:
            return

        pre_recycled = self._recycle_in_place_target(
            db, ctx.media_settings, job.root_path, desired_path, matched_expected_track
        )
        final_target = desired_path if pre_recycled is not None else resolve_collision(target_str)
        target_path = Path(final_target).resolve()
        if not target_path.is_relative_to(job.root_path):
            job.escaped_root = True
            logger.error("Destination %s escapes music root %s", target_path, job.root_path)
            if pre_recycled is not None:
                restore_recycled(pre_recycled[0])
            return

        if str(target_path) != str(desired_path):
            proceed, matched_expected_track = self._apply_destination_verdict(
                db,
                job,
                target_path,
                metadata,
                matched_expected_track,
                af,
                pre_recycled=pre_recycled,
                allow_retarget=False,
            )
            if not proceed:
                return

        if target_path.exists() and pre_recycled is None:
            proceed, matched_expected_track = self._apply_destination_verdict(
                db,
                job,
                target_path,
                metadata,
                matched_expected_track,
                af,
                allow_retarget=False,
                require_unoccupied=True,
            )
            if not proceed:
                return

        try:
            placed_path = place_audio_file(af, target_path, mode=job.import_mode)
        except Exception:
            if pre_recycled is not None:
                restore_recycled(pre_recycled[0])  # the replacement never landed: put the old bytes back
            raise
        if pre_recycled is not None:
            # The old file's bytes now live in the recycle bin; its row would point at the new file.
            job.recycled_in_place[str(placed_path)] = pre_recycled
        job.imported_paths.append(str(placed_path))
        if matched_expected_track:
            job.placed_to_track[str(placed_path)] = matched_expected_track
            if file_weak_strength is not None:
                record_weak_match(
                    db,
                    str(placed_path),
                    track_id=str(matched_expected_track.get("id") or ""),
                    title=str(matched_expected_track.get("title") or ""),
                    source_name=str(job.item.get("title") or ""),
                    strength=file_weak_strength,
                    **(weak_match_detail or {}),
                    track_number=matched_expected_track.get("track_number"),
                    disc_number=matched_expected_track.get("disc_number"),
                    track_duration=matched_expected_track.get("duration_seconds"),
                )
            else:
                clear_weak_match(db, str(placed_path))
        logger.info("Successfully imported '%s' -> '%s'", af.name, placed_path)
        try:
            db.record_event(
                "item_available",
                f"Imported '{af.name}' to library",
                source="AcquisitionWorker",
                severity="info",
            )
        except Exception as ev_err:
            logger.warning("Failed to record item_available event: %s", ev_err)

        # Tag writing and artwork embedding
        track_artist: Optional[str] = None
        track_tag_title: Optional[str] = None
        credited_mbid: Optional[str] = None
        track_credits = metadata.get("track_credits")
        if isinstance(track_credits, list) and track_credits:
            track_title = str(metadata.get("title") or (job.req.get("title") if job.req else "") or "")
            credited_artist, styled_title, credited_mbid = tag_credit_style(
                track_credits,
                track_title,
                ctx.media_settings,
            )
            if credited_artist is not None:
                track_artist = credited_artist
            if styled_title:
                track_tag_title = styled_title

        album_artist_row: Optional[dict[str, Any]] = None
        if target_album_for_file and target_album_for_file.get("artist_id"):
            album_artist_row = db.get_library_artist(str(target_album_for_file["artist_id"]))

        catalog_total_tracks = (
            target_album_for_file.get("total_tracks")
            if target_album_for_file and target_album_for_file.get("total_tracks")
            else None
        )

        tags_to_write: dict[str, Any] = build_tags_to_write(
            metadata,
            req=job.req,
            audio_files_count=len(job.audio_files),
            artist=track_artist,
            album_artist=metadata.get("album_artist") or None,
            total_tracks=catalog_total_tracks,
            acoustid_id=job.acoustid_ids.get(str(af)),
        )
        if track_tag_title is not None:
            tags_to_write["title"] = track_tag_title

        recipe_tags = _recipe_tags_for_match(
            db, ctx.media_settings, matched_expected_track, target_album_for_file, album_artist_row
        )
        if recipe_tags is not None:
            # Matched to a catalog track: the same dict Retag proposes; acoustid_id (import-only) is kept.
            recipe_tags = keep_credited_artist_names(db, orig_meta, recipe_tags)
            tags_to_write.update({k: v for k, v in recipe_tags.items() if v is not None})
            clear_unlinked_catalog_tags(
                tags_to_write,
                recipe_tags,
                source_album=source_album,
                catalog_album_title=str((target_album_for_file or {}).get("title") or ""),
            )
            if ctx.media_settings.get("tag_sort_names"):
                for key in ("artistsort", "albumartistsort", "albumsort"):
                    tags_to_write.setdefault(key, "")
        else:
            _apply_legacy_catalog_tags(
                db, ctx, tags_to_write, target_album_for_file, matched_expected_track, album_artist_row, credited_mbid
            )

        # Asynchronously enrich with MBIDs if enabled
        if ctx.media_settings.get("enrich_mbids", True):
            try:
                enricher = get_shared_enricher(db)
                artist_query = str(tags_to_write.get("artist") or "")
                album_query = str(tags_to_write.get("album") or "")
                title_query = str(tags_to_write.get("title") or "")
                track_isrc = metadata.get("isrc")
                resolved_mbids = enricher.lookup_track_mbids(
                    artist_query, album_query, title_query, isrc=track_isrc
                )
                if resolved_mbids:
                    _fill_text_lookup_mbids(
                        tags_to_write,
                        resolved_mbids,
                        catalog_album=bool(target_album_for_file),
                    )

                if not job.cover_bytes and (ctx.embed_art or ctx.save_cover):
                    rg_id = (
                        (target_album_for_file.get("mb_release_group_id") if target_album_for_file else None)
                        or (resolved_mbids.get("musicbrainz_releasegroupid") if resolved_mbids else None)
                    )
                    rel_id = (
                        (target_album_for_file.get("mb_release_id") if target_album_for_file else None)
                        or (resolved_mbids.get("musicbrainz_albumid") if resolved_mbids else None)
                    )
                    resolved_cover_url = enricher.get_cover_art_url(release_group_id=rg_id, release_id=rel_id)
                    if resolved_cover_url and _is_safe_cover_url(resolved_cover_url):
                        try:
                            resp = httpx.get(resolved_cover_url, timeout=5.0, follow_redirects=True)
                            if resp.status_code == 200 and resp.content:
                                job.cover_bytes = resp.content
                        except Exception as exc:
                            logger.debug("Failed fetching cover art from Cover Art Archive %s: %s", resolved_cover_url, exc)
            except Exception as e:
                logger.warning("AcquisitionWorker: MBID enrichment error: %s", e)

        file_write_tags, file_embed_art = ctx.write_tags, ctx.embed_art
        if (file_write_tags or (file_embed_art and job.cover_bytes)) and not prepare_file_for_tagging(placed_path, ctx.media_settings):
            file_write_tags = file_embed_art = False
        if file_write_tags:
            art_to_embed = job.cover_bytes if file_embed_art else None
            try:
                write_audio_tags(
                    placed_path,
                    tags=tags_to_write,
                    cover_art_bytes=art_to_embed,
                    id3_version=id3_version_for(ctx.media_settings),
                )
            except Exception as e:
                logger.warning("Error writing audio tags to %s: %s", placed_path, e)
        elif file_embed_art and job.cover_bytes:
            try:
                embed_album_artwork(placed_path, job.cover_bytes, id3_version=id3_version_for(ctx.media_settings))
            except Exception as e:
                logger.warning("Error embedding artwork into %s: %s", placed_path, e)

        if ctx.save_cover and job.cover_bytes:
            cover_file = placed_path.parent / "cover.jpg"
            if not cover_file.exists():
                try:
                    cover_file.write_bytes(job.cover_bytes)
                    clear_exec_bits(cover_file)
                    logger.info("Saved album cover to %s", cover_file)
                except OSError as e:
                    logger.warning("Failed to save cover.jpg at %s: %s", cover_file, e)

    def _place_audio_files(
        self,
        db: Database,
        ctx: _PollContext,
        job: _ImportJob,
    ) -> None:
        """Place each audio file into the destination library folder."""
        for af in job.audio_files:
            self._place_one_file(db, ctx, job, af)

    def _check_placement(
        self,
        db: Database,
        ctx: _PollContext,
        job: _ImportJob,
        stats: dict[str, int],
    ) -> bool:
        """Check placed files against held/error conditions after placement pass."""
        if job.held_files:
            db.set_download_unmatched_files(job.download_id, job.held_files)
            if not job.held_msg:
                job.held_msg = f"{len(job.held_files)} file(s) couldn't be matched — manual import required"
            if str(job.item.get("error_message") or "").startswith("Retried import"):
                job.held_msg = f"Retried import: {job.held_msg}"
            if not job.imported_paths:
                if self._handle_wrong_version_hold(db, job):
                    return False
                # Nothing placed: park the download for manual import (not a failure, no blocklisting).
                db.update_download_status(
                    job.download_id, status=DownloadStatus.WARNING.value, error_message=job.held_msg
                )
                return False

        if not job.imported_paths and not job.held_files and job.duplicate_files:
            self._settle_duplicate(db, ctx, job)
            return False

        if not job.imported_paths:
            if job.blocked_destinations:
                db.set_download_unmatched_files(job.download_id, job.held_files)
                owner_label = job.blocked_owner_title or Path(job.blocked_destinations[0]).name
                msg = job.held_msg or (
                    f"The file's place in the library already holds '{owner_label}' — check whether it's a different version"
                )
                db.update_download_status(
                    job.download_id, status=DownloadStatus.WARNING.value, error_message=msg
                )
                return False
            logger.error("No audio files were successfully imported for download %s", job.download_id)
            err_msg = (
                "Destination escaped music root"
                if job.escaped_root
                else "No file could be placed in the library"
            )
            db.update_download_status(
                job.download_id,
                status=DownloadStatus.FAILED.value,
                error_message=err_msg,
            )
            self._notify_download_failed(db, job.item, err_msg)
            self._blocklist_local_failure(db, job, err_msg, "unplaced")
            stats["failed"] += 1
            return False
        return True

    @staticmethod
    def _blocklist_local_failure(
        db: Database,
        job: _ImportJob,
        reason: str,
        label: str,
    ) -> None:
        """Blocklist a local import failure using peer scope for Soulseek and release scope otherwise."""
        is_slskd = job.driver_type == "slskd"
        try:
            db.add_to_blocklist(
                source_title=job.item.get("title", ""),
                artist=job.item.get("artist"),
                release_guid=(
                    (job.item.get("download_hash") or job.download_id)
                    if is_slskd
                    else job.item.get("id")
                ),
                info_hash=job.item.get("download_hash"),
                reason=reason,
                download_id=job.download_id,
                scope="peer" if is_slskd else "release",
            )
        except Exception as bl_err:
            logger.warning("Failed to add %s download to blocklist: %s", label, bl_err)

    def _cleanup_duplicate_sources(self, job: _ImportJob) -> None:
        """Unlink staged duplicate source files and prune empty parents for slskd or move imports."""
        if not job.duplicate_files:
            return
        if job.driver_type == "slskd" or job.import_mode == "move":
            for dup in job.duplicate_files:
                try:
                    Path(dup).unlink(missing_ok=True)
                except OSError as e:
                    logger.warning("Failed to delete duplicate file %s: %s", dup, e)
            self._prune_source_dirs(job, job.duplicate_files)

    @staticmethod
    def _cutoff_met_owner_file(
        db: Database, *track_ids: Optional[str]
    ) -> Optional[dict[str, Any]]:
        """Return the first cutoff-met LibraryFile row among candidate owner track IDs."""
        seen: set[str] = set()
        for raw_id in track_ids:
            if not raw_id:
                continue
            tid = str(raw_id)
            if tid in seen:
                continue
            seen.add(tid)
            try:
                files = db.list_library_files_for_track(tid)
            except sqlite3.Error as exc:
                logger.warning("Failed to lookup files for track %s: %s", tid, exc)
                continue
            for f in files:
                if f.get("cutoff_met"):
                    return f
        return None

    def _mark_duplicate_request_satisfied(
        self,
        db: Database,
        job: _ImportJob,
        owned: Optional[dict[str, Any]],
        track_id: Optional[str],
    ) -> None:
        """Mark request AVAILABLE and, when an owned/twin file meets cutoff, mark request cutoff_met."""
        request_id = job.item.get("request_id")
        if not request_id:
            return
        db.update_request_status(request_id, RequestStatus.AVAILABLE.value)
        owner_file = self._cutoff_met_owner_file(
            db,
            job.duplicate_owned_track_id,
            str(owned["id"]) if owned and owned.get("id") else None,
            str(track_id) if track_id else None,
        )
        if owner_file is not None:
            try:
                db.update_request_quality(
                    request_id,
                    current_quality=owner_file.get("quality_name"),
                    cutoff_met=1,
                )
            except sqlite3.Error as exc:
                logger.warning("Failed to update request %s quality at cutoff: %s", request_id, exc)

    def _owned_alias_for_wanted(
        self,
        db: Database,
        job: _ImportJob,
        title: str,
        dur: Optional[float],
    ) -> Optional[dict[str, Any]]:
        """Finds an owned duplicate track alias for a wanted song when titles match and durations don't conflict."""
        track_id = job.duplicate_owned_track_id
        if not track_id:
            return None
        try:
            trk = db.get_library_track(track_id)
            f = db.get_library_file_for_track(track_id)
        except sqlite3.Error as exc:
            logger.warning("Failed to lookup duplicate owned track %s: %s", track_id, exc)
            return None
        if not trk or not f:
            return None
        if not same_song_title(trk.get("title"), title):
            return None
        trk_dur = trk.get("duration_seconds")
        try:
            trk_dur_val = float(trk_dur) if trk_dur is not None else None
        except (ValueError, TypeError):
            trk_dur_val = None
        try:
            dur_val = float(dur) if dur is not None else None
        except (ValueError, TypeError):
            dur_val = None
        if (
            dur_val is not None
            and dur_val > 0
            and trk_dur_val is not None
            and trk_dur_val > 0
            and abs(dur_val - trk_dur_val) > 5.0
        ):
            return None
        logger.info(
            "Download %s: wanted '%s' is owned as '%s'",
            job.download_id,
            title,
            trk.get("title"),
        )
        return {**trk, "cutoff_met": bool(f.get("cutoff_met"))}

    @staticmethod
    def _blocklist_duplicate(db: Database, job: _ImportJob, reason: str) -> None:
        """Blocklist a discarded duplicate release at release scope so sweeps do not re-grab it."""
        try:
            db.add_to_blocklist(
                source_title=job.item["title"],
                artist=job.item.get("artist"),
                release_guid=(job.item.get("download_hash") or job.download_id),
                info_hash=job.item.get("download_hash"),
                reason=reason,
                download_id=job.download_id,
                track_id=job.item.get("track_id"),
                scope="release",
            )
        except sqlite3.Error as exc:
            logger.warning("Failed to blocklist duplicate download %s: %s", job.download_id, exc)

    @staticmethod
    def _emit_duplicate_event(
        db: Database, job: _ImportJob, track_id: Optional[str], status_msg: str
    ) -> None:
        """Record the per-item audit event for a discarded duplicate download."""
        download_id = str(job.download_id or "") or None
        provenance = download_trigger_kwargs(db, download_id)
        emit(
            db,
            "imported",
            message=status_msg,
            details={
                "duplicate_files": job.duplicate_files,
                "release": job.item.get("title"),
            },
            track_id=str(track_id) if track_id else None,
            request_id=job.item.get("request_id"),
            download_id=download_id,
            **provenance,
        )

    @staticmethod
    def _any_owner_file(db: Database, *track_ids: Optional[str]) -> Optional[dict[str, Any]]:
        """Return the first LibraryFile row among candidate owner track IDs regardless of cutoff status."""
        seen: set[str] = set()
        for raw_id in track_ids:
            if not raw_id:
                continue
            tid = str(raw_id)
            if tid in seen:
                continue
            seen.add(tid)
            try:
                f = db.get_library_file_for_track(tid)
            except sqlite3.Error as exc:
                logger.warning("Failed to lookup file for track %s: %s", tid, exc)
                continue
            if f is not None:
                return f
        return None

    def _restore_below_cutoff_request(
        self, db: Database, job: _ImportJob, track_id: Optional[str]
    ) -> None:
        """Restore a regressed processing/pending request to AVAILABLE (cutoff_met=0) when an owned file exists."""
        req_id = job.item.get("request_id")
        if not req_id:
            return
        owner_file = self._any_owner_file(
            db,
            job.duplicate_owned_track_id,
            str(track_id) if track_id else None,
        )
        if owner_file is None:
            return
        try:
            req = db.get_request(str(req_id))
            if req and req.get("status") in (
                RequestStatus.PROCESSING.value,
                RequestStatus.PENDING.value,
            ):
                db.update_request_status(str(req_id), RequestStatus.AVAILABLE.value)
                quality = owner_file.get("quality_name") or req.get("current_quality")
                db.update_request_quality(str(req_id), current_quality=quality, cutoff_met=0)
        except sqlite3.Error as exc:
            logger.warning("Failed to restore below-cutoff request %s to available: %s", req_id, exc)

    @staticmethod
    def _record_unsatisfied_duplicate_strike(
        db: Database,
        job: _ImportJob,
        owned_title: str,
    ) -> None:
        """Pause a request after 3 unsatisfied duplicate discards for the same owned track."""
        req_id = job.item.get("request_id")
        if not req_id:
            return
        owned_key = str(getattr(job, "duplicate_owned_track_id", None) or owned_title or "unknown")
        kv_key = f"dup_discard:{req_id}:{owned_key}"
        try:
            raw_count = db.get_kv(kv_key)
            try:
                prev = int(raw_count) if raw_count is not None else 0
            except (TypeError, ValueError):
                prev = 0
            count = prev + 1
            db.set_kv(kv_key, str(count))
            if count >= 3:
                db.set_request_outcome(
                    str(req_id),
                    reason="duplicate_mismatch",
                    message=(
                        f"Downloaded a file already owned as '{owned_title}' three times — check this request by hand"
                    ),
                    schedule=False,
                )
        except sqlite3.Error as exc:
            logger.warning("Failed to record duplicate discard strike for request %s: %s", req_id, exc)

    def _settle_not_better_duplicate(self, db: Database, job: _ImportJob) -> None:
        """Settle an own-track not-better discard without poisoning upgrade history or crediting Soulseek."""
        track_id = job.item.get("track_id")
        status_msg = NOT_BETTER_DISCARD_MESSAGE
        db.update_download_status(
            job.download_id,
            status=DownloadStatus.IMPORTED.value,
            error_message=status_msg,
            credit_slskd=False,
        )
        if (
            self._cutoff_met_owner_file(
                db,
                job.duplicate_owned_track_id,
                str(track_id) if track_id else None,
            )
            is not None
        ):
            self._mark_duplicate_request_satisfied(db, job, None, track_id)
        else:
            self._restore_below_cutoff_request(db, job, track_id)
        self._blocklist_duplicate(db, job, status_msg)
        self._emit_duplicate_event(db, job, track_id, status_msg)

    def _settle_duplicate(
        self,
        db: Database,
        ctx: _PollContext,
        job: _ImportJob,
    ) -> None:
        """Clears a completed download whose files are already owned in the library."""
        self._cleanup_duplicate_sources(job)

        active_dl = db.get_active_download(job.download_id) or job.item
        settle_transfer_after_import(
            job.driver,
            job.target_lookup,
            ctx.media_settings,
            job.import_mode,
            job.status_dict,
            active_dl,
            db,
        )

        if job.duplicate_not_upgrade and not job.imported_paths:
            self._settle_not_better_duplicate(db, job)
            return

        artist_id = _download_artist_id(db, job.item, job.target_album)
        title, dur = wanted_song(db, job.item)
        track_id = job.item.get("track_id")
        has_file = bool(track_id and db.get_library_file_for_track(str(track_id)) is not None)
        owned = (
            find_owned_for_item(
                db,
                job.item,
                title,
                dur,
                exclude_track_id=track_id,
                artist_id=artist_id,
            )
            if title
            else None
        )
        if title and not has_file and not (owned and owned.get("cutoff_met")):
            alias_owned = self._owned_alias_for_wanted(db, job, title, dur)
            if alias_owned:
                owned = alias_owned
        satisfied = job.duplicate_is_twin or has_file or bool(owned and owned.get("cutoff_met"))

        status_msg = (
            "Already in library — duplicate discarded"
            if satisfied
            else "Discarded a file that is a different song you already own"
        )
        db.update_download_status(
            job.download_id,
            status=DownloadStatus.IMPORTED.value,
            error_message=status_msg,
            credit_slskd=satisfied,
        )

        if satisfied:
            self._mark_duplicate_request_satisfied(db, job, owned, track_id)

        owned_elsewhere = bool(track_id and not has_file and owned and owned.get("cutoff_met"))
        if not job.duplicate_is_twin and (not satisfied or owned_elsewhere):
            owned_title = getattr(job, "duplicate_owned_title", None)
            if not owned_title and owned and owned.get("title"):
                owned_title = owned["title"]
            if not owned_title:
                owned_title = "another track"
            reason = (
                f"Already own this song as {owned_title}"
                if satisfied
                else f"Already own this file's song as {owned_title}"
            )
            self._blocklist_duplicate(db, job, reason)
            if not satisfied:
                self._record_unsatisfied_duplicate_strike(db, job, owned_title)

        self._emit_duplicate_event(db, job, track_id, status_msg)

        if satisfied and track_id and db.get_library_file_for_track(str(track_id)) is None:
            try:
                db.set_track_monitored(str(track_id), False)
                owned_title = owned.get("title") if owned else "equivalent track"
                logger.info("Unmonitored %s: already owned as %s", track_id, owned_title)
            except sqlite3.Error as exc:
                logger.warning("Failed to unmonitor duplicate track %s: %s", track_id, exc)

    def _complete_request(
        self,
        db: Database,
        ctx: _PollContext,
        job: _ImportJob,
    ) -> None:
        """Update request status and evaluate quality cutoff for completed request."""
        if job.item.get("request_id"):
            db.update_request_status(job.item["request_id"], RequestStatus.AVAILABLE.value)
            try:
                parsed = parse_release_title(job.item.get("title") or "")
                if parsed.quality == "Unknown" and job.last_metadata:
                    parsed.quality = _quality_from_codec(job.last_metadata) or parsed.quality

                profile_dict = None
                if job.req and job.req.get("quality_profile_id"):
                    profile_dict = db.get_quality_profile(job.req["quality_profile_id"])
                if not profile_dict:
                    profile_dict = db.get_default_quality_profile()

                if profile_dict:
                    profile = _to_quality_profile(profile_dict)
                    eval_res = evaluate_release(
                        release=parsed,
                        profile=profile,
                        size_bytes=job.item.get("size_bytes"),
                        artist_tags=delay_gate.artist_tags(
                            db, (job.req.get("artist") if job.req else None) or job.item.get("artist")
                        ),
                    )
                    current_q = eval_res.parsed_quality
                    cutoff_met_val = 1 if eval_res.meets_cutoff else 0
                    db.update_request_quality(
                        job.item["request_id"],
                        current_quality=current_q,
                        cutoff_met=cutoff_met_val,
                    )
            except Exception as ex:
                logger.warning("Error evaluating release quality for request %s: %s", job.item.get("request_id"), ex)

    def _prune_source_dirs(
        self,
        job: _ImportJob,
        files: Optional[list[str]] = None,
        *,
        allow_held: bool = False,
    ) -> int:
        """Removes empty folders left in the client's download root after files were moved or deleted."""
        roots = getattr(self, "allowed_roots", None)
        if (job.held_files and not allow_held) or roots is None:
            return 0
        grouped: dict[Path, list[str]] = {}
        for raw in files if files is not None else job.audio_files:
            try:
                root = roots.matching_root(Path(raw).resolve())
            except (OSError, RuntimeError, ValueError) as exc:
                logger.debug("Could not resolve %s for source pruning: %s", raw, exc)
                continue
            if root is not None:
                grouped.setdefault(root, []).append(str(raw))
        return sum(prune_empty_parents(paths, root) for root, paths in grouped.items())

    @staticmethod
    def _clear_auto_reject_counters(db: Database, job: _ImportJob) -> None:
        """Clear wrong-version auto-reject strike counters once a download imports cleanly."""
        req_id = job.item.get("request_id")
        if req_id:
            db.delete_kv(f"auto_reject:{req_id}")
        track_id = job.item.get("track_id")
        if track_id:
            db.delete_kv(f"auto_reject:track:{track_id}")

    def _settle_download(
        self,
        db: Database,
        ctx: _PollContext,
        job: _ImportJob,
        stats: dict[str, int],
    ) -> None:
        """Decide download settling, seeding retention, issue comments, notifications, and Plex refresh."""
        job.should_keep_seeding = False
        self._cleanup_duplicate_sources(job)
        # Held files still live in the client's download folder: never remove the transfer while they wait.
        if job.held_files:
            logger.info(
                "Download %s keeps %d unmatched file(s); skipping download-client cleanup",
                job.download_id,
                len(job.held_files),
            )
        else:
            try:
                db.set_download_placed_files(job.download_id, job.imported_paths, job.import_mode)
            except sqlite3.Error as placed_err:
                logger.warning("Could not record placed files for %s: %s", job.download_id, safe_exc(placed_err))
            job.should_keep_seeding = (
                settle_transfer_after_import(
                    job.driver,
                    job.target_lookup,
                    ctx.media_settings,
                    job.import_mode,
                    job.status_dict,
                    db.get_active_download(job.download_id) or job.item,
                    db,
                )
                == DownloadStatus.COMPLETED.value
            )
            if job.import_mode == "move":
                self._prune_source_dirs(job)

        if job.held_files:
            db.update_download_status(
                job.download_id,
                status=DownloadStatus.WARNING.value,
                error_message=job.held_msg,
                target_path=job.target_summary,
            )
        elif job.should_keep_seeding:
            db.update_download_status(
                job.download_id,
                status=DownloadStatus.COMPLETED.value,
                target_path=job.target_summary,
            )
        else:
            db.update_download_status(
                job.download_id,
                status=DownloadStatus.IMPORTED.value,
                target_path=job.target_summary,
            )

        if not job.held_files:
            self._clear_auto_reject_counters(db, job)

        stats["imported"] += 1

        try:  # a grab made by an issue's "Search again" tells that issue; the admin decides the status
            issue_id = job.replacement_issue_id
            if issue_id and db.get_issue(issue_id):
                body = "Replacement imported"
                for line in job.replaced_retired:
                    body += f"\nRetired old file: {line}"
                for line in job.replaced_kept:
                    body += f"\nOld file kept at {line}"
                db.add_issue_comment(issue_id, None, body, is_admin=True, is_system=True, staff=True)
        except sqlite3.Error as issue_err:
            logger.warning("Could not comment on the issue for download %s: %s", job.download_id, safe_exc(issue_err))

        try:
            notification_dispatcher.dispatch(
                NotificationEvent.ITEM_AVAILABLE,
                data={
                    "artist": job.item.get("artist"),
                    "title": job.item.get("title"),
                    "album": job.item.get("title") if job.item.get("item_type") == "album" else None,
                    "request_id": job.item.get("request_id"),
                    "download_id": job.download_id,
                    "target_path": job.target_summary,
                    "album_folder": imported_album_folder(job.imported_paths),
                    "imported_paths": list(job.imported_paths),
                    "cover_url": job.req.get("cover_url") if job.req else None,
                    "username": job.req.get("username") if job.req else None,
                    "user_id": job.req.get("user_id") if job.req else None,
                },
                db=db,
            )
        except Exception as ex:
            logger.warning("Failed to dispatch ITEM_AVAILABLE notification for native import: %s", ex)

        if job.imported_paths:
            try:
                album_title = (
                    job.item.get("title")
                    if job.item.get("item_type") == "album"
                    else (
                        job.item.get("album")
                        or (job.target_album.get("title") if job.target_album else None)
                    )
                )
                release_group_mbid = (
                    job.target_album.get("mb_release_group_id") if job.target_album else None
                )
                notification_dispatcher.dispatch(
                    NotificationEvent.IMPORT_COMPLETED,
                    data=build_import_completed_payload(
                        source="download",
                        artist=job.item.get("artist"),
                        album=album_title,
                        imported_paths=job.imported_paths,
                        replaced_paths=job.replaced_retired,
                        download_id=job.download_id,
                        request_id=job.item.get("request_id"),
                        artist_mbid=None,
                        release_group_mbid=release_group_mbid,
                    ),
                    db=db,
                )
            except Exception as ex:
                logger.warning("Failed to dispatch IMPORT_COMPLETED notification for native import: %s", ex)

        # Trigger library refresh ping
        request_library_refresh(
            as_media_server(ctx.plex_client),
            reason="import",
            paths=job.imported_paths,
            db=db,
        )
