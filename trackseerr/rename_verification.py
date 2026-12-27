"""Verifies rename-preview rows by fingerprinting the audio (AcoustID) and comparing the identified MusicBrainz
recording with the recording of the library track the file is linked to.

No FastAPI imports: the (later) routes call ``start_verification`` and poll ``get_verification_status``.
"""

from __future__ import annotations

import concurrent.futures
import logging
import os
import re
import threading
import time
from typing import Any, Callable, Optional

from trackseerr.job_tracker import track_job
from trackseerr.library import FingerprintUnavailable, fingerprint_and_lookup
from trackseerr.redaction import safe_exc
from trackseerr.rename_reasons import (
    ALBUM_TITLE,
    ALBUM_YEAR,
    COLLISION,
    DISC_LAYOUT,
    FILE_TITLE,
    TRACK_NUMBER,
)
from trackseerr.lidarr_release import titles_match
from trackseerr.task_manager import TRIGGER_MANUAL, record_task_run

logger = logging.getLogger(__name__)

VERIFIED = "verified"
SAME_SONG = "same_song"
MISMATCH = "mismatch"
UNKNOWN = "unknown"

_YEAR_MIX_SUFFIX = re.compile(
    r"(?:\s*[\(\[]\s*\d{4}\s+mix\s*[\)\]]|\s*[-–—]\s*\d{4}\s+mix)\s*$",
    re.IGNORECASE,
)


def _same_song(a: str, b: str) -> bool:
    """True when two titles name the same song, ignoring edition qualifiers and trailing YYYY mix labels."""
    return titles_match(_YEAR_MIX_SUFFIX.sub("", a), _YEAR_MIX_SUFFIX.sub("", b))

RISKY_REASONS = frozenset({TRACK_NUMBER, FILE_TITLE, ALBUM_TITLE, ALBUM_YEAR, DISC_LAYOUT, COLLISION})
KEY_REJECTED_MESSAGE = "AcoustID rejected the API key"
UNAVAILABLE_MESSAGE = "Audio fingerprinting is unavailable (fpcalc / pyacoustid missing)"
VERIFY_WORKERS = 3


def is_risky(reasons: list[str]) -> bool:
    """True when any reason means the file may be linked to the wrong catalog track."""
    return any(r in RISKY_REASONS for r in reasons)


def _verdict(status: str, score: Optional[float], **extra: Any) -> dict[str, Any]:
    out: dict[str, Any] = {
        "status": status,
        "score": score,
        "actual_track_id": None,
        "actual_album_id": None,
        "actual_title": None,
        "actual_artist": None,
    }
    out.update(extra)
    return out


def _find_library_hit(db: Any, ids: list[str], album_id: Optional[str]) -> Optional[tuple[dict[str, Any], str]]:
    """The library track (and the recording id that found it) for the first matched recording, same album first."""
    scopes: list[Optional[str]] = [album_id, None] if album_id is not None else [None]
    for scope in scopes:
        for rid in ids:
            hit = db.get_library_track_by_mb_recording_id(rid, album_id=scope)
            if hit:
                return hit, rid
    return None


def _same_recording_other_album(hit: dict[str, Any], track: dict[str, Any]) -> bool:
    """True when the library hit is on another album but carries the linked track's title, ignoring featured-artist and remaster suffixes."""
    if hit.get("album_id") == track.get("album_id"):
        return False
    return titles_match(str(hit.get("title") or ""), str(track.get("title") or ""))


def _verdict_for_confirmed_song(
    db: Any,
    matches: list[dict[str, Any]],
    scores: dict[str, float],
    track: dict[str, Any],
    target: Optional[str],
    track_title: str,
) -> dict[str, Any]:
    """Resolves verdict when the top AcoustID match already names the same song as the linked track."""
    top = matches[0]
    same_ids = [m["recording_id"] for m in matches if _same_song(str(m.get("title") or ""), track_title)]
    found = _find_library_hit(db, same_ids, track.get("album_id"))
    if found is not None:
        hit, rid = found
        if hit["id"] == track["id"]:
            return _verdict(VERIFIED, scores[rid])
        if not target and _same_recording_other_album(hit, track):
            return _verdict(UNKNOWN, None)
        return _verdict(
            SAME_SONG,
            scores[rid],
            actual_track_id=hit["id"],
            actual_album_id=hit.get("album_id"),
            actual_title=hit.get("title"),
        )
    if target:
        return _verdict(SAME_SONG, top["score"], actual_title=top.get("title"), actual_artist=top.get("artist"))
    return _verdict(UNKNOWN, None)


def verdict_for(
    db: Any,
    fp_row: Optional[dict[str, Any]],
    track: dict[str, Any],
    current_path: str,
    current_size: Optional[int] = None,
) -> Optional[dict[str, Any]]:
    """Compares a cached fingerprint row with the linked track. None when there is no usable (current) row."""
    if fp_row is None:
        return None
    if fp_row.get("file_path") != current_path:
        if current_size is None or fp_row.get("size_bytes") != current_size:
            return None
    matches = fp_row.get("matches") or []
    if fp_row.get("status") != "ok" or not matches:
        return _verdict(UNKNOWN, None)
    scores = {m["recording_id"]: m["score"] for m in matches}
    target = track.get("mb_recording_id")
    if target and target in scores:
        return _verdict(VERIFIED, scores[target])
    top = matches[0]
    track_title = str(track.get("title") or "")
    top_title = str(top.get("title") or "")
    if _same_song(top_title, track_title):
        return _verdict_for_confirmed_song(db, matches, scores, track, target, track_title)
    consensus_ids = [
        m["recording_id"]
        for m in matches
        if m["recording_id"] == top["recording_id"] or (top_title and _same_song(str(m.get("title") or ""), top_title))
    ]
    found = _find_library_hit(db, consensus_ids, track.get("album_id"))
    if found:
        hit, rid = found
        if hit["id"] == track["id"]:
            return _verdict(VERIFIED, scores[rid])
        if not target and _same_recording_other_album(hit, track):
            return _verdict(UNKNOWN, None)  # a single and its album release share a recording: not a mismatch
        status = SAME_SONG if _same_song(str(hit.get("title") or ""), track_title) else MISMATCH
        return _verdict(
            status,
            scores[rid],
            actual_track_id=hit["id"],
            actual_album_id=hit.get("album_id"),
            actual_title=hit.get("title"),
        )
    if target:
        status = SAME_SONG if _same_song(top_title, track_title) else MISMATCH
        return _verdict(status, top["score"], actual_title=top.get("title"), actual_artist=top.get("artist"))
    return _verdict(UNKNOWN, None)


def _cache_valid(row: dict[str, Any], st: os.stat_result) -> bool:
    return (
        row.get("size_bytes") == st.st_size
        and row.get("mtime_ns") == st.st_mtime_ns
        and row.get("status") in ("ok", "no_result")
    )


def verify_file(db: Any, file_row: dict[str, Any], api_key: str) -> dict[str, Any]:
    """The fingerprint row for a library file: from the cache when the file is unchanged, else freshly looked up.

    A missing file returns ``{"status": "error", "error": "file missing"}`` (not cached). Raises
    FingerprintUnavailable when fingerprinting cannot run at all. A returned row carries ``cached`` (bool).
    """
    path = file_row["file_path"]
    try:
        st = os.stat(path)
    except OSError as exc:
        logger.warning("verify_file: cannot stat %s: %s", path, exc)
        return {"status": "error", "error": "file missing", "cached": False}
    stored = db.get_file_fingerprint(file_row["id"])
    if stored and _cache_valid(stored, st):
        if stored.get("file_path") != path:
            logger.debug(
                "verify_file: refreshing cached path for %s: %s -> %s",
                file_row["id"],
                stored.get("file_path"),
                path,
            )
            stored = {**stored, "file_path": path}
            db.upsert_file_fingerprint(stored)
        return {**stored, "cached": True}
    result = fingerprint_and_lookup(path, api_key)
    row = {
        "file_id": file_row["id"],
        "file_path": path,
        "size_bytes": st.st_size,
        "mtime_ns": st.st_mtime_ns,
        **result,
    }
    db.upsert_file_fingerprint(row)
    return {**row, "cached": False}


_state_lock = threading.Lock()
_state: dict[str, Any] = {}


def _fresh_state(total: int = 0, running: bool = False) -> dict[str, Any]:
    return {
        "running": running,
        "total": total,
        "done": 0,
        "verified": 0,
        "mismatched": 0,
        "unknown": 0,
        "errors": 0,
        "cached": 0,
        "message": "",
        "started_at": time.time() if running else None,
        "finished_at": None,
    }


_state.update(_fresh_state())


def get_verification_status() -> dict[str, Any]:
    """A snapshot of the current / last verification run."""
    with _state_lock:
        return dict(_state)


def _bump(**counts: int) -> None:
    with _state_lock:
        for key, n in counts.items():
            _state[key] += n


_VERDICT_COUNTER = {VERIFIED: "verified", SAME_SONG: "verified", MISMATCH: "mismatched", UNKNOWN: "unknown"}


def _verify_one(db: Any, file_id: str, api_key: str) -> Optional[dict[str, Any]]:
    """Verifies one file and updates the counters; returns its fingerprint row (None when it had no file/track).

    FingerprintUnavailable propagates.
    """
    file_row = db.get_library_file(file_id)
    track = db.get_library_track(file_row["track_id"]) if file_row else None
    if not file_row or not track:
        _bump(errors=1, done=1)
        return None
    fp_row = verify_file(db, file_row, api_key)
    if fp_row.get("status") == "error":
        _bump(errors=1, done=1)
        return fp_row
    verdict = verdict_for(db, fp_row, track, file_row["file_path"], current_size=file_row.get("size_bytes"))
    counter = _VERDICT_COUNTER.get(verdict["status"] if verdict else UNKNOWN, "unknown")
    _bump(**{counter: 1, "done": 1, "cached": 1 if fp_row.get("cached") else 0})
    return fp_row


def _key_rejected(fp_row: Optional[dict[str, Any]]) -> bool:
    """True when a fresh lookup failed because AcoustID rejected the API key."""
    if not fp_row or fp_row.get("cached") or fp_row.get("status") != "error":
        return False
    return "invalid api key" in str(fp_row.get("error") or "").lower()


def _verify_rest_parallel(
    db: Any,
    file_ids: list[str],
    api_key: str,
    should_stop: Optional[Callable[[], bool]],
) -> None:
    """Verifies remaining files with a bounded thread pool and lazy submission."""
    if not file_ids:
        return
    max_in_flight = VERIFY_WORKERS * 2
    pending_ids = iter(file_ids)
    in_flight: set[concurrent.futures.Future[Any]] = set()
    stop_submitting = False
    unavailable = False

    with concurrent.futures.ThreadPoolExecutor(max_workers=VERIFY_WORKERS) as executor:
        while True:
            while not stop_submitting and len(in_flight) < max_in_flight:
                if should_stop and should_stop():
                    stop_submitting = True
                    break
                next_id = next(pending_ids, None)
                if next_id is None:
                    stop_submitting = True
                    break
                in_flight.add(executor.submit(_verify_one, db, next_id, api_key))

            if not in_flight:
                break

            done, in_flight = concurrent.futures.wait(
                in_flight, return_when=concurrent.futures.FIRST_COMPLETED
            )
            for fut in done:
                try:
                    fut.result()
                except FingerprintUnavailable:
                    unavailable = True
                    stop_submitting = True

    if unavailable:
        raise FingerprintUnavailable()


def run_verification(
    db: Any,
    file_ids: list[str],
    api_key: str,
    should_stop: Optional[Callable[[], bool]] = None,
) -> dict[str, Any]:
    """Verifies the given files (first synchronously for key validation, rest in parallel) and returns final counts."""
    with _state_lock:
        _state.clear()
        _state.update(_fresh_state(total=len(file_ids), running=True))
    try:
        if file_ids and not (should_stop and should_stop()):
            fp_row = _verify_one(db, file_ids[0], api_key)
            if fp_row and not fp_row.get("cached") and fp_row.get("error") != "file missing" and _key_rejected(fp_row):
                with _state_lock:
                    _state["message"] = KEY_REJECTED_MESSAGE
            else:
                _verify_rest_parallel(db, file_ids[1:], api_key, should_stop)
    except FingerprintUnavailable:
        with _state_lock:
            _state["message"] = UNAVAILABLE_MESSAGE
    finally:
        with _state_lock:
            _state["running"] = False
            _state["finished_at"] = time.time()
    return get_verification_status()


def _summary(counts: dict[str, Any]) -> str:
    if counts.get("message"):
        return str(counts["message"])
    return f"verified={counts['verified']} mismatched={counts['mismatched']} unknown={counts['unknown']}"


def _thread_main(db: Any, file_ids: list[str], api_key: str, task_id: str, task_name: str) -> None:
    try:
        with track_job(task_id, task_name) as job, record_task_run(
            db, task_id, TRIGGER_MANUAL
        ) as run:
            counts = run_verification(db, file_ids, api_key) or get_verification_status()
            summary = _summary(counts)
            run.message = summary
            job.update_message(summary)
    except Exception as exc:  # worker thread: log the cause, never leave the state stuck on running
        logger.error("Rename verification failed: %s", safe_exc(exc))
        with _state_lock:
            _state["running"] = False
            _state["finished_at"] = time.time()
            _state["message"] = "Verification failed"


def start_verification(
    db: Any,
    file_ids: list[str],
    api_key: str,
    *,
    task_id: str = "rename_verify",
    task_name: str = "Rename Files Audio Check",
    thread_name: str = "rename-verify",
) -> bool:
    """Starts a background verification run; False when one is already running."""
    with _state_lock:
        if _state.get("running"):
            return False
        _state.clear()
        _state.update(_fresh_state(total=len(file_ids), running=True))
    threading.Thread(
        target=_thread_main,
        args=(db, file_ids, api_key, task_id, task_name),
        name=thread_name,
        daemon=True,
    ).start()
    return True
