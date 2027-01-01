"""Library health: diff the music folder against what the media server actually indexes, by file path.

``run_check`` walks the music root, lists the server's files (mapped to local paths), and records two findings kinds:
``server_unindexed`` (on disk, not on the server; each classified into one cause) and ``server_stale`` (on the server,
gone from disk). ``weak_match`` findings are written by the importer (``record_weak_match``). See
``docs/design/library-server-reconciliation.md`` for the design contract.
"""

import fnmatch
import logging
import os
import re
import sqlite3
import stat
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

import mutagen

from trackseerr import path_mapping
from trackseerr.import_security import check_magic
from trackseerr.job_tracker import track_job
from trackseerr.task_manager import (
    TRIGGER_MANUAL,
    TRIGGER_SCHEDULED,
    effective_interval_seconds,
    record_task_run,
    wait_for_next_cycle,
)
from trackseerr.import_files import safe_atomic_move
from trackseerr.item_history import emit
from trackseerr.library import AUDIO_EXTENSIONS, inspect_audio_file, resolve_collision
from trackseerr.media_servers.base import MediaServerError, MediaServerUnsupported
from trackseerr.media_servers.refresh_scheduler import request_library_refresh
from trackseerr.naming import MAX_NAME_BYTES, truncate_utf8_bytes
from trackseerr.recycle_bin import EXCLUDED_DIRNAMES, is_system_dirname, is_system_filename
from trackseerr.redaction import safe_exc
from trackseerr.lidarr_release import _fold
from trackseerr.storage_common import compact_library_name

logger = logging.getLogger(__name__)

KIND_UNINDEXED = "server_unindexed"
KIND_STALE = "server_stale"
KIND_WEAK = "weak_match"
KIND_ORPHAN_TORRENT = "orphan_torrent"
KIND_CLEANUP_FAILED = "cleanup_failed"
KIND_LONG_NAME = "long_name"
KIND_EDITION_MISMATCH = "edition_mismatch"

CAUSE_FOLDER = "folder_not_in_server"
CAUSE_NOT_SCANNED = "not_scanned_yet"
CAUSE_UNSUPPORTED = "unsupported_format"
CAUSE_CORRUPT = "corrupt"
CAUSE_MISSING_TAGS = "missing_tags"
CAUSE_PERMISSIONS = "unreadable_permissions"
CAUSE_IGNORED = "ignored_by_rule"
CAUSE_UNKNOWN = "unknown"
CAUSE_STALE = "stale_on_server"
CAUSE_WEAK = "weak_tag_match"
CAUSE_ORPHAN_TORRENT = "orphan_torrent"
CAUSE_CLEANUP_FAILED = "cleanup_failed"
CAUSE_LONG_NAME = "name_too_long"
CAUSE_EDITION_MISMATCH = "edition_mismatch"

# Container extensions (no dot) each server type cannot play or index. Plex skips these; Jellyfin and Subsonic servers
# index anything their ffmpeg/transcoder can read, so their sets are empty. These extensions are added to the disk walk
# so the rule can actually fire for files the importer itself never produces.
UNSUPPORTED_EXTENSIONS: dict[str, frozenset[str]] = {
    "plex": frozenset({"ape", "wv", "dsf", "dff", "tak", "mpc"}),
    "jellyfin": frozenset(),
    "subsonic": frozenset(),
}

SUGGESTIONS: dict[str, str] = {
    CAUSE_FOLDER: "This folder is not part of the server's library. Add it to the server library, or fix the path mapping.",
    CAUSE_NOT_SCANNED: "The server has not scanned these files yet. Refresh the server library.",
    CAUSE_UNSUPPORTED: "The server does not support this format. Convert the files, or ignore them.",
    CAUSE_CORRUPT: "These files look corrupt or truncated. Re-download them (search the track again from Wanted).",
    CAUSE_MISSING_TAGS: "These files have no artist, album or title tag. Retag them with Manual Import or Rename.",
    CAUSE_PERMISSIONS: "The server probably cannot read these files. Fix the file permissions.",
    CAUSE_IGNORED: "A .plexignore rule excludes these files. Remove the rule if they should be indexed.",
    CAUSE_UNKNOWN: "No known cause. Check the tags and path, then rescan the server library.",
    CAUSE_STALE: "The server lists files that no longer exist on disk. Empty the server's trash or rescan its library.",
    CAUSE_WEAK: "Imported on a weak tag match. Check it and use Re-match if it landed on the wrong track.",
    CAUSE_ORPHAN_TORRENT: "This torrent is in TrackSeerr's category but TrackSeerr never grabbed or imported it. It is never removed automatically: remove it yourself, with or without its files.",
    CAUSE_CLEANUP_FAILED: "TrackSeerr could not remove this finished torrent after 3 attempts. Check the download client, then retry.",
    CAUSE_LONG_NAME: "These names are too long for some file systems and tools, like the Unraid mover. Open Rename and apply it to shorten them.",
    CAUSE_EDITION_MISMATCH: "These files don't match the edition picked for this album (track count, track numbers or recording IDs differ). Open the album and use Change edition to pick the one you own; Self-Heal then fixes the tags on its next run.",
}

SUGGEST_SAMPLE = 500
# With no known last scan, files modified this recently are assumed not to have been scanned yet.
RECENT_GRACE = timedelta(hours=24)
_SCAN_BATCH = 500

_run_lock = threading.Lock()


class LibraryHealthBusy(RuntimeError):
    """A check is already running."""


def is_running() -> bool:
    return _run_lock.locked()


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------------------
# Inventory
# ---------------------------------------------------------------------------


def _walk_audio(root: Path, extensions: frozenset[str]) -> Iterator[str]:
    """Every audio file under ``root`` (os.scandir recursion; symlinked directories are not followed)."""
    stack = [str(root)]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if not is_system_dirname(entry.name) and entry.name not in EXCLUDED_DIRNAMES:
                                stack.append(entry.path)
                        elif is_system_filename(entry.name):
                            continue
                        elif entry.is_file() and os.path.splitext(entry.name)[1].lower() in extensions:
                            yield entry.path
                    except OSError as exc:
                        logger.warning("library health: cannot stat %s: %s", entry.path, type(exc).__name__)
        except OSError as exc:
            logger.warning("library health: cannot read directory %s: %s", current, type(exc).__name__)


def disk_inventory(music_root: Path, server_kind: str) -> dict[str, str]:
    """normalize_key(path) -> path for every audio file under the music root (orphans included)."""
    exts = {e.lower() for e in AUDIO_EXTENSIONS}
    exts |= {"." + e for e in UNSUPPORTED_EXTENSIONS.get(server_kind, frozenset())}
    return {path_mapping.normalize_key(p): p for p in _walk_audio(music_root, frozenset(exts))}


def long_name_findings(music_root: Path, limit: int = MAX_NAME_BYTES) -> list[dict[str, Any]]:
    """Walk under music_root and return findings for all file and folder names exceeding limit UTF-8 bytes."""
    findings: list[dict[str, Any]] = []
    stack = [str(music_root)]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    try:
                        is_directory = entry.is_dir(follow_symlinks=False)
                        if is_directory:
                            if not is_system_dirname(entry.name) and entry.name not in EXCLUDED_DIRNAMES:
                                stack.append(entry.path)
                        elif is_system_filename(entry.name):
                            continue

                        name_bytes = len(entry.name.encode("utf-8", "surrogateescape"))
                        if name_bytes > limit:
                            findings.append(
                                {
                                    "kind": KIND_LONG_NAME,
                                    "server_kind": None,
                                    "cause": CAUSE_LONG_NAME,
                                    "group_key": current,
                                    "path": entry.path,
                                    "detail": {
                                        "name_bytes": name_bytes,
                                        "limit": limit,
                                        "is_dir": is_directory,
                                    },
                                }
                            )
                    except OSError as exc:
                        logger.warning("library health: cannot stat %s: %s", entry.path, type(exc).__name__)
        except OSError as exc:
            logger.warning("library health: cannot read directory %s: %s", current, type(exc).__name__)
    return findings


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------


@dataclass
class _Context:
    music_root: Path
    server_kind: str
    last_scan: Optional[datetime]
    indexed_dirs: set[str]
    mapped_roots: list[str]
    zero_overlap: bool
    dir_mtimes: dict[str, float] = field(default_factory=dict)


def _under(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def _topmost_unindexed_dir(directory: str, ctx: _Context) -> tuple[Optional[str], str]:
    """(topmost directory whose whole subtree is unindexed, its parent), or (None, root) for root-level files."""
    root = str(ctx.music_root)
    top: Optional[str] = None
    cur = directory
    while cur != root and _under(cur, root):
        if cur in ctx.indexed_dirs:
            break
        top = cur
        cur = os.path.dirname(cur)
    return top, cur


def _folder_rule(directory: str, ctx: _Context) -> Optional[str]:
    """Group key (the topmost unindexed directory) when the folder rule fires, else None."""
    top, _ = _topmost_unindexed_dir(directory, ctx)
    anchor = top or directory
    if ctx.zero_overlap:
        return anchor
    if ctx.mapped_roots:
        nk = path_mapping.normalize_key(directory)
        if not any(_under(nk, path_mapping.normalize_key(r)) for r in ctx.mapped_roots):
            return anchor
    # ``top`` exists only when the walk stopped at an indexed ancestor or at the root, i.e. a wholly unindexed
    # subtree sits beside indexed content (the zero-overlap case returned above).
    return top


def _plexignored(path: str, music_root: Path) -> bool:
    root = str(music_root)
    directory = os.path.dirname(path)
    while _under(directory, root):
        ignore = os.path.join(directory, ".plexignore")
        if os.path.isfile(ignore):
            rel = os.path.relpath(path, directory)
            try:
                lines = Path(ignore).read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError as exc:
                logger.warning("library health: cannot read %s: %s", ignore, type(exc).__name__)
                lines = []
            for line in lines:
                pat = line.strip()
                if not pat or pat.startswith("#"):
                    continue
                pat = pat.rstrip("/")
                if fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch(os.path.basename(path), pat) or any(
                    fnmatch.fnmatch(part, pat) for part in rel.split(os.sep)[:-1]
                ):
                    return True
        if directory == root:
            break
        directory = os.path.dirname(directory)
    return False


def _newest_mtime(directory: str, own: float, ctx: _Context) -> float:
    """Newest mtime of ``own`` and the direct files of its directory (cached per directory).

    An album imported by copy/hardlink can keep an old mtime on some tracks while its siblings are new.
    """
    cached = ctx.dir_mtimes.get(directory)
    if cached is None:
        cached = 0.0
        try:
            with os.scandir(directory) as it:
                for entry in it:
                    try:
                        if entry.is_file(follow_symlinks=False):
                            cached = max(cached, entry.stat(follow_symlinks=False).st_mtime)
                    except OSError:
                        continue
        except OSError:
            pass
        ctx.dir_mtimes[directory] = cached
    return max(cached, own)


def _recently_changed(directory: str, st: os.stat_result, ctx: _Context) -> bool:
    newest = _newest_mtime(directory, st.st_mtime, ctx)
    if ctx.last_scan is not None:
        return newest > ctx.last_scan.timestamp()
    return newest > (_now() - RECENT_GRACE).timestamp()


def classify_unindexed(path: str, ctx: _Context) -> tuple[str, str, dict[str, Any]]:
    """(cause, group_key, detail) for one unindexed file. First matching rule wins, in the documented order.

    "Not scanned yet" is evaluated first: a freshly imported album folder is unindexed *because* the server has not
    scanned it, and would otherwise read as a folder outside the server's library.
    """
    directory = os.path.dirname(path)
    detail: dict[str, Any] = {}

    try:
        st = os.stat(path)
    except OSError as exc:
        detail["error"] = type(exc).__name__
        return CAUSE_UNKNOWN, directory, detail

    if _recently_changed(directory, st, ctx):
        return CAUSE_NOT_SCANNED, directory, detail

    group = _folder_rule(directory, ctx)
    if group is not None:
        return CAUSE_FOLDER, group, detail

    ext = os.path.splitext(path)[1].lower().lstrip(".")
    if ext in UNSUPPORTED_EXTENSIONS.get(ctx.server_kind, frozenset()):
        detail["extension"] = ext
        return CAUSE_UNSUPPORTED, directory, detail

    problem = check_magic(path)
    tags: dict[str, Any] = {}
    if problem is None:
        try:
            tags = inspect_audio_file(path)
        except (ValueError, OSError, mutagen.MutagenError) as exc:
            problem = f"unparseable: {type(exc).__name__}"
    if problem is not None:
        detail["problem"] = problem
        return CAUSE_CORRUPT, directory, detail

    detail.update({k: tags.get(k) for k in ("artist", "album", "title")})
    if not (tags.get("artist") and tags.get("album") and tags.get("title")):
        return CAUSE_MISSING_TAGS, directory, detail

    if not (st.st_mode & (stat.S_IROTH | stat.S_IRGRP)):
        detail["mode"] = oct(stat.S_IMODE(st.st_mode))
        return CAUSE_PERMISSIONS, directory, detail

    if ctx.server_kind == "plex" and _plexignored(path, ctx.music_root):
        return CAUSE_IGNORED, directory, detail

    return CAUSE_UNKNOWN, directory, detail


# ---------------------------------------------------------------------------
# Dismissals
# ---------------------------------------------------------------------------


class _Dismissed:
    def __init__(self, dismissals: list[dict[str, Any]]) -> None:
        self.files = {path_mapping.normalize_key(d["path"]) for d in dismissals if d["scope"] == "file"}
        self.folders = [path_mapping.normalize_key(d["path"]) for d in dismissals if d["scope"] == "folder"]

    def covers(self, path: str) -> bool:
        key = path_mapping.normalize_key(path)
        return key in self.files or any(_under(key, f) for f in self.folders)


def _record_long_names(db: Any, music_root: Path, seen_at: str) -> int:
    """Find long file/folder names, filter dismissed, upsert, and prune un-seen. Returns count."""
    rows = long_name_findings(music_root)
    dismissed = _Dismissed(db.list_library_health_dismissals())
    filtered = [r for r in rows if not dismissed.covers(r["path"])]
    for i in range(0, len(filtered), _SCAN_BATCH):
        db.upsert_library_health_findings(filtered[i : i + _SCAN_BATCH], seen_at)
    db.delete_library_health_findings_not_seen([KIND_LONG_NAME], seen_at)
    return len(filtered)


def record_edition_mismatch_findings(db: Any, findings: list[dict[str, Any]], seen_at: str) -> int:
    """Upsert one ``edition_mismatch`` finding per album, drop dismissed ones, and prune albums no longer flagged."""
    dismissed = _Dismissed(db.list_library_health_dismissals())
    rows: list[dict[str, Any]] = []
    for f in findings:
        path = str(f.get("album_path") or "")
        if not path or dismissed.covers(path):
            continue
        rows.append(
            {
                "kind": KIND_EDITION_MISMATCH,
                "server_kind": None,
                "cause": CAUSE_EDITION_MISMATCH,
                "group_key": f"album:{f['album_id']}",
                "path": path,
                "detail": {
                    "album_id": f["album_id"],
                    "album_title": f.get("album_title"),
                    "artist_name": f.get("artist_name"),
                    "file_count": f.get("file_count"),
                    "fields": list(f.get("fields") or []),
                    "sample": list(f.get("sample") or []),
                },
            }
        )
    for i in range(0, len(rows), _SCAN_BATCH):
        db.upsert_library_health_findings(rows[i : i + _SCAN_BATCH], seen_at)
    db.delete_library_health_findings_not_seen([KIND_EDITION_MISMATCH], seen_at)
    return len(rows)


def _shorten_folder(
    db: Any,
    resolved_path: Path,
    raw_path_str: str,
    music_root: Path,
) -> Path:
    folder_name = resolved_path.name
    truncated_name = truncate_utf8_bytes(folder_name, MAX_NAME_BYTES).rstrip(" .")
    if not truncated_name:
        truncated_name = "Folder"

    parent = resolved_path.parent
    target_path = parent / truncated_name

    if target_path.exists() and target_path.resolve() != resolved_path.resolve():
        counter = 1
        while True:
            suffix_str = f" ({counter})"
            max_stem = max(0, MAX_NAME_BYTES - len(suffix_str.encode("utf-8")))
            candidate_name = f"{truncate_utf8_bytes(folder_name, max_stem).rstrip(' .')}{suffix_str}"
            candidate_path = parent / candidate_name
            if not candidate_path.exists():
                target_path = candidate_path
                break
            counter += 1

    os.rename(resolved_path, target_path)
    db.repoint_library_files_under(str(resolved_path), str(target_path), str(music_root))
    if raw_path_str != str(resolved_path):
        db.repoint_library_files_under(raw_path_str, str(target_path), str(music_root))
    return target_path


def _shorten_file(
    db: Any,
    resolved_path: Path,
    raw_path_str: str,
    resolved_root: Path,
) -> tuple[Path, str]:
    file_row = db.get_library_file_by_path(str(resolved_path))
    if not file_row and raw_path_str != str(resolved_path):
        file_row = db.get_library_file_by_path(raw_path_str)

    track = None
    if file_row and file_row.get("track_id"):
        track = db.get_library_track(file_row["track_id"])

    candidate_path = None
    if file_row and track:
        from trackseerr.api.routes.library.tagging import rename_library_file

        media_settings = db.get_media_management_settings()
        try:
            candidate_path = rename_library_file(db, file_row, track, media_settings, resolved_root)
        except ValueError:
            candidate_path = None

        if candidate_path is not None and len(candidate_path.name.encode("utf-8")) <= MAX_NAME_BYTES:
            return candidate_path, "rename"

    current_file = candidate_path if (candidate_path is not None and candidate_path.exists()) else resolved_path
    stem = current_file.stem
    suffix = current_file.suffix
    max_stem_bytes = max(0, MAX_NAME_BYTES - len(suffix.encode("utf-8")))
    truncated_stem = truncate_utf8_bytes(stem, max_stem_bytes).rstrip(" .")
    if not truncated_stem:
        truncated_stem = "Track"

    proposed_name = f"{truncated_stem}{suffix}"
    proposed_path = current_file.parent / proposed_name
    target_path = resolve_collision(proposed_path, own_path=current_file)
    if target_path.resolve() == current_file.resolve():
        return current_file, "rename"
    new_path = safe_atomic_move(current_file, target_path)

    if not file_row:
        file_row = db.get_library_file_by_path(str(current_file))
    if file_row:
        try:
            rel_path = str(new_path.relative_to(resolved_root))
        except ValueError:
            rel_path = new_path.name

        db.upsert_library_file({
            "id": file_row["id"],
            "track_id": file_row.get("track_id"),
            "file_path": str(new_path),
            "relative_path": rel_path,
            "codec": file_row.get("codec"),
            "bitrate": file_row.get("bitrate"),
            "sample_rate": file_row.get("sample_rate"),
            "bits_per_sample": file_row.get("bits_per_sample"),
            "quality_name": file_row.get("quality_name"),
            "size_bytes": new_path.stat().st_size if new_path.exists() else file_row.get("size_bytes", 0),
            "cutoff_met": file_row.get("cutoff_met", True),
        })

    if track:
        emit(
            db,
            "renamed" if new_path.parent == resolved_path.parent else "moved",
            track_id=str(file_row["track_id"]),
            message=f"{resolved_path.name} -> {new_path.name}",
            details={"from": str(resolved_path), "to": str(new_path)},
        )

    return new_path, "shorten"


def shorten_long_name(
    db: Any,
    finding: dict[str, Any],
    music_root: Path,
    server: Any = None,
) -> dict[str, Any]:
    """Shortens a file or folder whose name exceeds MAX_NAME_BYTES.

    Returns {"old_path": str, "new_path": str, "method": "rename" | "shorten" | "shorten_folder"}.
    """
    if finding.get("kind") != KIND_LONG_NAME:
        raise ValueError(f"Finding kind must be '{KIND_LONG_NAME}', got '{finding.get('kind')}'")

    raw_path_str = finding.get("path")
    if not raw_path_str:
        raise ValueError("Finding path is missing")

    raw_path = Path(raw_path_str)
    resolved_root = music_root.resolve()
    try:
        resolved_path = raw_path.resolve()
        if not resolved_path.is_relative_to(resolved_root):
            raise ValueError(f"Path '{raw_path}' is outside music root '{music_root}'")
    except (ValueError, RuntimeError) as exc:
        if isinstance(exc, ValueError) and "outside music root" in str(exc):
            raise
        raise ValueError(f"Invalid path '{raw_path}': {exc}") from exc

    if not resolved_path.exists():
        db.delete_library_health_finding_by_path(raw_path_str, kind=KIND_LONG_NAME)
        if str(resolved_path) != raw_path_str:
            db.delete_library_health_finding_by_path(str(resolved_path), kind=KIND_LONG_NAME)
        raise FileNotFoundError(f"Path '{raw_path_str}' does not exist on disk")

    detail = finding.get("detail") or {}
    is_dir = (isinstance(detail, dict) and detail.get("is_dir")) or resolved_path.is_dir()

    if is_dir:
        new_path = _shorten_folder(db, resolved_path, raw_path_str, music_root)
        method = "shorten_folder"
    else:
        new_path, method = _shorten_file(db, resolved_path, raw_path_str, resolved_root)

    db.delete_library_health_finding_by_path(raw_path_str, kind=KIND_LONG_NAME)
    if str(resolved_path) != raw_path_str:
        db.delete_library_health_finding_by_path(str(resolved_path), kind=KIND_LONG_NAME)
    if is_dir:
        db.delete_library_health_findings_under(raw_path_str)
        if str(resolved_path) != raw_path_str:
            db.delete_library_health_findings_under(str(resolved_path))

    request_library_refresh(
        server,
        reason="rename",
        paths=[str(resolved_path.parent), str(new_path)],
        db=db,
    )

    logger.info("library health: shortened %s -> %s", raw_path_str, new_path)

    return {
        "old_path": str(resolved_path),
        "new_path": str(new_path),
        "method": method,
    }


# ---------------------------------------------------------------------------
# The check
# ---------------------------------------------------------------------------


def _finish(db: Any, run: dict[str, Any], error: Optional[str] = None) -> dict[str, Any]:
    run["error"] = error
    run["finished_at"] = _now().isoformat()
    return db.record_library_health_run(run)


class _ScanError(Exception):
    """Per-server scan failure carrying a user-facing message."""


class _FakePathsError(_ScanError):
    """Subsonic/Navidrome returned tag-derived fake paths instead of real filesystem paths."""


SUBSONIC_REAL_PATH_HINT = (
    "Navidrome is reporting made-up file paths built from tags, so no file could be matched. "
    "In Navidrome, open Settings, then Players, pick the TrackSeerr player and turn on Report Real Path. "
    "Then run the check again."
)

_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:/")


def _paths_look_absolute(refs: list[Any]) -> bool:
    """True when the non-empty majority (>50%) of sample paths start with '/' or a Windows drive."""
    non_empty = [p for p in (str(getattr(r, "path", "") or "").replace("\\", "/") for r in refs) if p]
    if not non_empty:
        return False
    abs_count = sum(1 for p in non_empty if p.startswith("/") or bool(_WIN_DRIVE_RE.match(p)))
    return abs_count * 2 > len(non_empty)


def _saved_row_mapping(db: Any, rec: Any) -> Optional[dict[str, Any]]:
    row = db.get_media_server_row(rec.id)
    if row is not None:
        return row.get("path_mapping")
    return getattr(rec, "path_mapping", None)


def _mapping_pair(saved: Optional[dict[str, Any]]) -> Optional[tuple[tuple[str, str], bool]]:
    if saved and (saved.get("server_prefix") or saved.get("local_prefix")):
        return (saved["server_prefix"], saved["local_prefix"]), bool(saved.get("auto"))
    return None


def _legacy_mapping(db: Any, server_kind: str) -> Optional[dict[str, Any]]:
    saved = db.get_media_server_path_mapping()
    if saved and saved.get("server_kind") in ("", server_kind) and (saved["server_prefix"] or saved["local_prefix"]):
        return saved
    return None


def _resolve_mapping(
    db: Any,
    rec: Optional[Any],
    server: Any,
    server_kind: str,
    disk_paths: list[str],
    first_refs: list[Any],
    *,
    relative: bool = False,
    allow_legacy: bool = True,
) -> tuple[Optional[tuple[str, str]], bool]:
    """(mapping or None, auto). Uses the saved mapping; otherwise suggests one from a sample and persists it."""
    if rec is not None:
        row_pair = _mapping_pair(_saved_row_mapping(db, rec))
        if row_pair is not None:
            return row_pair
        if allow_legacy:
            legacy_pair = _mapping_pair(_legacy_mapping(db, server_kind))
            if legacy_pair is not None:
                return legacy_pair
    else:
        legacy_pair = _mapping_pair(_legacy_mapping(db, server_kind))
        if legacy_pair is not None:
            return legacy_pair

    if relative or not first_refs:
        return None, False
    suggestion = path_mapping.suggest_mapping([r.path for r in first_refs[:SUGGEST_SAMPLE]], disk_paths)
    if suggestion is None:
        return None, False
    payload = {"server_prefix": suggestion[0], "local_prefix": suggestion[1], "auto": True, "server_kind": server_kind}
    if rec is not None:
        db.set_media_server_row_path_mapping(rec.id, payload)
    else:
        db.set_media_server_path_mapping(payload)
    return (suggestion[0], suggestion[1]), True


def _raise_if_fake_paths(
    relative: bool,
    zero_overlap: bool,
    disk: dict[str, str],
    server_map: dict[str, Any],
    server_kind: str,
) -> None:
    if not (relative and zero_overlap and disk and server_map):
        return
    sample = next(iter(server_map.values())).path
    logger.warning(
        "library health: %s reported %d files (disk=%d) with zero path overlap (sample=%r); Report Real Path likely off",
        server_kind or "server",
        len(server_map),
        len(disk),
        sample,
    )
    raise _FakePathsError(SUBSONIC_REAL_PATH_HINT)


def _scan_server(
    db: Any,
    rec: Optional[Any],
    server: Any,
    music_root: Path,
    started: str,
    *,
    allow_legacy: bool = True,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    server_kind = str(getattr(server, "kind", "") or "")
    if not server.capabilities.file_paths:
        raise _ScanError(f"{server_kind or 'This media server'} does not expose library file paths.")

    try:
        disk = disk_inventory(music_root, server_kind)
        refs = iter(server.iter_library_files())
        head: list[Any] = []
        for ref in refs:  # buffer a sample to suggest a mapping from
            head.append(ref)
            if len(head) >= SUGGEST_SAMPLE:
                break
        relative = bool(server.paths_relative) and not _paths_look_absolute(head)
        mapping, auto = _resolve_mapping(
            db, rec, server, server_kind, list(disk.values()), head, relative=relative, allow_legacy=allow_legacy
        )

        def local_path(server_path: str) -> str:
            return path_mapping.apply_mapping(server_path, mapping, relative=relative, music_root=str(music_root))

        server_map: dict[str, Any] = {}
        for ref in _chain(head, refs):
            server_map[path_mapping.normalize_key(local_path(ref.path))] = ref
        last_scan = server.last_scan_at()
        roots = [local_path(r) for r in server.library_roots()] if not relative else []
    except MediaServerUnsupported as exc:
        raise _ScanError(f"Library file paths are not available: {safe_exc(exc)}") from exc
    except MediaServerError as exc:
        logger.warning("library health: media server error: %s", safe_exc(exc))
        raise _ScanError(f"Could not read the media server library: {safe_exc(exc)}") from exc
    except (OSError, ValueError, KeyError) as exc:
        logger.error("library health: check failed: %s", safe_exc(exc))
        logger.debug("library health traceback", exc_info=True)
        raise _ScanError(f"Check failed: {safe_exc(exc)}") from exc

    indexed_keys = set(disk) & set(server_map)
    unindexed = [disk[k] for k in sorted(set(disk) - indexed_keys)]
    zero_overlap = not indexed_keys
    _raise_if_fake_paths(relative, zero_overlap, disk, server_map, server_kind)
    stale_keys = [] if zero_overlap and disk else sorted(set(server_map) - indexed_keys)

    root = str(music_root)
    indexed_dirs: set[str] = set()
    for key in indexed_keys:
        cur = os.path.dirname(disk[key])
        while cur != root and _under(cur, root) and cur not in indexed_dirs:
            indexed_dirs.add(cur)
            cur = os.path.dirname(cur)

    ctx = _Context(music_root, server_kind, last_scan, indexed_dirs, roots, zero_overlap)
    dismissed = _Dismissed(db.list_library_health_dismissals())

    rows: list[dict[str, Any]] = []
    for path in unindexed:
        if dismissed.covers(path):
            continue
        cause, group_key, detail = classify_unindexed(path, ctx)
        rows.append(
            {"kind": KIND_UNINDEXED, "server_kind": server_kind, "cause": cause, "group_key": group_key, "path": path, "detail": detail}
        )
    for key in stale_keys:
        ref = server_map[key]
        shown = local_path(ref.path)
        if dismissed.covers(shown):
            continue
        rows.append(
            {
                "kind": KIND_STALE,
                "server_kind": server_kind,
                "cause": CAUSE_STALE,
                "group_key": os.path.dirname(shown),
                "path": shown,
                "detail": {"server_path": ref.path, "title": ref.title, "artist": ref.artist, "album": ref.album},
            }
        )

    counts = {
        "disk_files": len(disk),
        "server_files": len(server_map),
        "mapping_auto": auto,
        "started": started,
    }
    return rows, counts


def _merge_server_rows(results: list[tuple[str, str, list[dict[str, Any]], dict[str, Any]]]) -> list[dict[str, Any]]:
    merged: dict[tuple[str, str], dict[str, Any]] = {}
    for server_id, label, srv_rows, _ in results:
        for r in srv_rows:
            key = (r["kind"], r["path"])
            entry = {"id": server_id, "name": label, "cause": r["cause"]}
            existing = merged.get(key)
            if existing is None:
                detail = dict(r.get("detail") or {})
                detail["servers"] = [entry]
                merged[key] = {**r, "detail": detail}
            else:
                existing["detail"]["servers"].append(entry)
    return list(merged.values())


def _resolve_targets(server: Optional[Any]) -> tuple[list[tuple[Optional[Any], Any]], Optional[str]]:
    from trackseerr.media_servers import registry

    if registry.is_installed():
        refresh_pairs = registry.media_servers(registry.ROLE_REFRESH)
        targets: list[tuple[Optional[Any], Any]] = [(rec, srv) for rec, srv in refresh_pairs if srv.capabilities.file_paths]
        if targets:
            return targets, None
        if refresh_pairs:
            kind = str(getattr(refresh_pairs[0][1], "kind", "") or "")
            return [], f"{kind or 'This media server'} does not expose library file paths."
        return [], "No media server is configured."
    if server is None:
        return [], "No media server is configured."
    return [(None, server)], None


def _execute(db: Any, server: Optional[Any], music_root: Path, now: datetime) -> dict[str, Any]:
    started = now.isoformat()
    run: dict[str, Any] = {
        "started_at": started,
        "server_kind": getattr(server, "kind", None),
        "disk_files": 0,
        "server_files": 0,
        "unindexed": 0,
        "stale": 0,
    }
    if not music_root.is_dir():
        return _finish(db, run, f"The music folder {music_root} does not exist.")

    try:
        count = _record_long_names(db, music_root, started)
        logger.info("library health: recorded %d long_name findings", count)
    except OSError as exc:
        logger.warning("library health: failed checking long names: %s", type(exc).__name__)

    targets, target_err = _resolve_targets(server)
    if target_err is not None:
        return _finish(db, run, target_err)

    results: list[tuple[str, str, list[dict[str, Any]], dict[str, Any]]] = []
    errors: list[str] = []
    raw_errors: list[str] = []
    failed_ids: set[str] = set()
    fake_paths_seen = False
    for idx, (rec, srv) in enumerate(targets):
        label = rec.name if rec is not None else (str(getattr(srv, "kind", "") or "") or "server")
        server_id = rec.id if rec is not None else label
        try:
            srv_rows, counts = _scan_server(db, rec, srv, music_root, started, allow_legacy=(idx == 0))
            results.append((server_id, label, srv_rows, counts))
        except _FakePathsError as exc:
            errors.append(f"{label}: {exc}")
            raw_errors.append(str(exc))
            fake_paths_seen = True
        except _ScanError as exc:
            errors.append(f"{label}: {exc}")
            raw_errors.append(str(exc))
            failed_ids.add(server_id)

    if errors:
        run["errors"] = errors
    if not results:
        if fake_paths_seen:
            db.delete_library_health_findings_not_seen(
                [KIND_UNINDEXED, KIND_STALE], started, keep_server_ids=failed_ids or None
            )
        err_msg = raw_errors[0] if len(targets) == 1 and targets[0][0] is None else "; ".join(errors)
        return _finish(db, run, err_msg)

    rows = _merge_server_rows(results)
    seen_at = started
    for i in range(0, len(rows), _SCAN_BATCH):
        db.upsert_library_health_findings(rows[i : i + _SCAN_BATCH], seen_at)
    db.delete_library_health_findings_not_seen(
        [KIND_UNINDEXED, KIND_STALE], seen_at, keep_server_ids=failed_ids or None
    )
    run["server_kind"] = ", ".join(label for _, label, _, _ in results)
    run["disk_files"] = max((c["disk_files"] for _, _, _, c in results), default=0)
    run["server_files"] = max((c["server_files"] for _, _, _, c in results), default=0)
    run["server_counts"] = [{"server": label, "files": c["server_files"]} for _, label, _, c in results]
    run["unindexed"] = sum(1 for r in rows if r["kind"] == KIND_UNINDEXED)
    run["stale"] = sum(1 for r in rows if r["kind"] == KIND_STALE)
    run["mapping_auto"] = any(c["mapping_auto"] for _, _, _, c in results)
    return _finish(db, run, "; ".join(errors) if errors else None)


def _chain(head: list[Any], rest: Iterator[Any]) -> Iterator[Any]:
    yield from head
    yield from rest


def run_check(
    db: Any,
    server: Optional[Any],
    *,
    music_root: Path | str,
    now: Optional[datetime] = None,
    trigger: str = TRIGGER_MANUAL,
) -> dict[str, Any]:
    """One full check, recorded in the job tracker. Raises LibraryHealthBusy when another check is running."""
    if not _run_lock.acquire(blocking=False):
        raise LibraryHealthBusy("A library health check is already running")
    try:
        run = _run_tracked(db, server, Path(music_root), now or _now(), trigger)
        resolve_confident_weak_findings(db)
        return run
    finally:
        _run_lock.release()


def _run_tracked(
    db: Any, server: Optional[Any], music_root: Path, now: datetime, trigger: str = TRIGGER_MANUAL
) -> dict[str, Any]:
    with record_task_run(db, "library_health", trigger) as recorded, track_job("library_health", "Library health check") as handle:
        run = _execute(db, server, music_root, now)
        if run.get("error"):
            handle.failed = recorded.failed = str(run["error"])[:200]
        else:
            handle.message = recorded.message = f"unindexed={run['unindexed']}, stale={run['stale']}"
        return run


def start_check_async(db: Any, server: Optional[Any], *, music_root: Path | str) -> bool:
    """Starts a check on a background thread. False (nothing started) when one is already running."""
    if not _run_lock.acquire(blocking=False):
        return False

    def _target() -> None:
        try:
            _run_tracked(db, server, Path(music_root), _now(), TRIGGER_MANUAL)
        except Exception as exc:  # noqa: BLE001 - a thread must not die silently; the cause is logged
            logger.error("library health check crashed: %s", safe_exc(exc))
            logger.debug("library health traceback", exc_info=True)
        finally:
            _run_lock.release()

    threading.Thread(target=_target, daemon=True, name="LibraryHealthCheck").start()
    return True


# ---------------------------------------------------------------------------
# Weak import matches
# ---------------------------------------------------------------------------


def _opt_int(val: Any) -> Optional[int]:
    if val is None or isinstance(val, bool):
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def _opt_float(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def record_weak_match(
    db: Any,
    path: str,
    *,
    track_id: str,
    title: str,
    source_name: str,
    strength: str,
    reason: Optional[str] = None,
    file_title: Optional[str] = None,
    file_track_number: Optional[int] = None,
    file_disc_number: Optional[int] = None,
    file_duration: Optional[float] = None,
    track_number: Optional[int] = None,
    disc_number: Optional[int] = None,
    track_duration: Optional[float] = None,
) -> bool:
    """Records a weak-match finding for an imported file. Never raises: a failure is logged and False returned."""
    try:
        db.upsert_library_health_findings(
            [
                {
                    "kind": KIND_WEAK,
                    "server_kind": None,
                    "cause": CAUSE_WEAK,
                    "group_key": os.path.dirname(path),
                    "path": path,
                    "detail": {
                        "track_id": track_id,
                        "title": title,
                        "source_name": source_name,
                        "strength": strength,
                        "reason": reason,
                        "file_title": file_title,
                        "file_track_number": _opt_int(file_track_number),
                        "file_disc_number": _opt_int(file_disc_number),
                        "file_duration": _opt_float(file_duration),
                        "track_number": _opt_int(track_number),
                        "disc_number": _opt_int(disc_number),
                        "track_duration": _opt_float(track_duration),
                    },
                }
            ],
            _now().isoformat(),
        )
        return True
    except Exception as exc:  # noqa: BLE001 - recording is advisory; the import must never fail because of it
        logger.warning("Could not record weak-match finding for %s: %s", path, safe_exc(exc))
        return False


def _is_confident_weak_finding(detail: Any) -> bool:
    """True when an open weak-match finding would now be considered confident under current rules."""
    if not isinstance(detail, dict):
        return False
    reason = detail.get("reason")
    if not isinstance(reason, str):
        return False
    file_dur = _opt_float(detail.get("file_duration"))
    track_dur = _opt_float(detail.get("track_duration"))
    both_dur_positive = file_dur is not None and track_dur is not None and file_dur > 0 and track_dur > 0
    if reason == "title_close" or reason.startswith("title_close_tie_"):
        file_title = detail.get("file_title")
        title = detail.get("title")
        if not isinstance(file_title, str) or not isinstance(title, str):
            return False
        compact_file = compact_library_name(_fold(file_title))
        if not compact_file or compact_file != compact_library_name(_fold(title)):
            return False
        return not (both_dur_positive and abs(file_dur - track_dur) > 3.0)
    if reason == "title_tie_duration":
        return both_dur_positive and abs(file_dur - track_dur) <= 3.0
    return False


def clear_weak_match(db: Any, path: str) -> bool:
    """Clears any open weak-match finding for ``path`` after a strong import. Never raises."""
    delete_fn = getattr(db, "delete_library_health_finding_by_path", None)
    if not callable(delete_fn):
        return False
    try:
        return int(delete_fn(path, kind=KIND_WEAK)) > 0
    except sqlite3.Error as exc:
        logger.warning("Could not clear weak-match finding for %s: %s", path, safe_exc(exc))
        return False


def resolve_confident_weak_findings(db: Any) -> int:
    """Deletes open weak-match findings that now qualify as confident; dismissed rows are never touched."""
    try:
        findings = db.list_library_health_findings()
        removed = 0
        for finding in findings:
            if finding.get("kind") != KIND_WEAK:
                continue
            if _is_confident_weak_finding(finding.get("detail")):
                removed += db.delete_library_health_finding_by_path(finding["path"], kind=KIND_WEAK)
        if removed > 0:
            logger.info("Resolved %d confident weak-match finding(s)", removed)
        return removed
    except sqlite3.Error as exc:
        logger.warning("Could not resolve confident weak-match findings: %s", safe_exc(exc))
        return 0


# ---------------------------------------------------------------------------
# Presentation
# ---------------------------------------------------------------------------


def group_findings(findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str, str], dict[str, Any]] = {}
    for f in findings:
        key = (f["kind"], f["cause"], f["group_key"])
        g = groups.get(key)
        if g is None:
            groups[key] = g = {
                "group_key": f["group_key"],
                "kind": f["kind"],
                "cause": f["cause"],
                "count": 0,
                "sample_path": f["path"],
                "suggestion": SUGGESTIONS.get(f["cause"], ""),
            }
        g["count"] += 1
    return sorted(groups.values(), key=lambda g: (-g["count"], g["group_key"]))


def weekly_due(db: Any, now: Optional[datetime] = None, interval_seconds: float = 7 * 86400) -> bool:
    """True when the schedule is on and the last run finished at least ``interval_seconds`` ago (default a week), or
    never ran."""
    if not db.get_library_health_weekly():
        return False
    last = db.get_last_library_health_run()
    if not last or not last.get("finished_at"):
        return True
    try:
        finished = datetime.fromisoformat(str(last["finished_at"]))
    except ValueError:
        return True
    if finished.tzinfo is None:
        finished = finished.replace(tzinfo=timezone.utc)
    return ((now or _now()) - finished).total_seconds() >= interval_seconds


def mapping_view(db: Any) -> Optional[dict[str, Any]]:
    m = db.get_media_server_path_mapping()
    if not m:
        return None
    return {"server_prefix": m["server_prefix"], "local_prefix": m["local_prefix"], "auto": m["auto"]}


def mappings_view(db: Any) -> list[dict[str, Any]]:
    """Return one path-mapping entry per installed enabled server with ``file_paths`` capability."""
    from trackseerr.media_servers import registry

    if not registry.is_installed():
        return []
    out: list[dict[str, Any]] = []
    idx = 0
    for rec in registry.records():
        if not rec.enabled:
            continue
        adapter = registry.build_adapter(rec)
        if adapter is None or not adapter.capabilities.file_paths:
            continue
        saved = _saved_row_mapping(db, rec)
        if not (saved and (saved.get("server_prefix") or saved.get("local_prefix"))) and idx == 0:
            saved = _legacy_mapping(db, rec.kind)
        out.append(
            {
                "server_id": rec.id,
                "name": rec.name,
                "server_prefix": (saved or {}).get("server_prefix", ""),
                "local_prefix": (saved or {}).get("local_prefix", ""),
                "auto": bool((saved or {}).get("auto", False)),
            }
        )
        idx += 1
    return out


def run_view(row: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    return dict(row) if row else None


def finding_view(f: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": f["id"],
        "kind": f["kind"],
        "cause": f["cause"],
        "group_key": f["group_key"],
        "path": f["path"],
        "detail": f.get("detail"),
        "first_seen": f["first_seen"],
        "last_seen": f["last_seen"],
    }


# ---------------------------------------------------------------------------
# Weekly schedule
# ---------------------------------------------------------------------------

WORKER_WAKE_SECONDS = 3600  # due check is one row read; hourly keeps a schedule edit from waiting long
WORKER_INITIAL_DELAY_SECONDS = 300.0


class LibraryHealthWorker:
    """Daemon thread that starts a check when the weekly schedule is due and a media server is configured."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._is_running = False

    def is_running(self) -> bool:
        with self._lock:
            return self._is_running

    def start(
        self,
        db: Any,
        config: Any,
        interval_seconds: float = WORKER_WAKE_SECONDS,
        initial_delay: float = WORKER_INITIAL_DELAY_SECONDS,
    ) -> bool:
        """``interval_seconds`` is how often the loop wakes to check whether a run is due; the run interval itself
        is the task manager's effective ``library_health`` interval."""
        with self._lock:
            if self._is_running:
                return False
            self._stop_event.clear()
            self._is_running = True

        def _loop() -> None:
            if not self._stop_event.wait(initial_delay):
                while not self._stop_event.is_set():
                    resolve_confident_weak_findings(db)
                    self.run_if_due(db, config)
                    if wait_for_next_cycle(self._stop_event, lambda: float(interval_seconds)):
                        break
            with self._lock:
                self._is_running = False

        self._thread = threading.Thread(target=_loop, daemon=True, name="LibraryHealthWorkerThread")
        self._thread.start()
        return True

    def run_if_due(self, db: Any, config: Any) -> bool:
        """Runs one check when due. Returns True when a check was started and finished."""
        try:
            interval = effective_interval_seconds(db, config, "library_health") or 7 * 86400
            if not weekly_due(db, interval_seconds=interval):
                return False
            from trackseerr.media_servers import get_media_server, registry

            if registry.is_installed():
                targets = [srv for _, srv in registry.media_servers(registry.ROLE_REFRESH, config) if srv.capabilities.file_paths]
                if not targets:
                    return False
                server = targets[0]
            else:
                server = get_media_server(config)
                if server is None or not server.capabilities.file_paths:
                    return False
            music_root = Path(db.get_media_management_settings().get("root_folder_path") or "/music")
            run_check(db, server, music_root=music_root, trigger=TRIGGER_SCHEDULED)
            return True
        except LibraryHealthBusy:
            return False
        except Exception as exc:  # noqa: BLE001 - the schedule loop must survive any one failure; the cause is logged
            logger.error("LibraryHealthWorker: scheduled check failed: %s", safe_exc(exc))
            logger.debug("LibraryHealthWorker traceback", exc_info=True)
            return False

    def stop(self) -> None:
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread() and thread.is_alive():
            thread.join(timeout=5.0)
        with self._lock:
            self._is_running = False


library_health_worker = LibraryHealthWorker()

__all__ = [
    "LibraryHealthBusy",
    "LibraryHealthWorker",
    "library_health_worker",
    "KIND_CLEANUP_FAILED",
    "KIND_LONG_NAME",
    "KIND_ORPHAN_TORRENT",
    "SUGGESTIONS",
    "UNSUPPORTED_EXTENSIONS",
    "classify_unindexed",
    "group_findings",
    "is_running",
    "clear_weak_match",
    "record_weak_match",
    "run_check",
    "shorten_long_name",
    "start_check_async",
    "weekly_due",
]
