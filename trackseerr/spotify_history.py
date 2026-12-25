"""Import a Spotify listening-history download (privacy page) as a user's listens.

Reads either export Spotify sends, as a bare JSON file or the ZIP around it:

* account data: ``StreamingHistory_music_*.json`` with ``endTime``, ``artistName``, ``trackName``, ``msPlayed``
* extended history: ``Streaming_History_Audio_*.json`` / ``endsong_*.json`` with ``ts``, ``ms_played`` and the
  ``master_metadata_*`` fields

Plays are stored with ``source='spotify_import'`` and ``skipped`` forward statuses, so the scrobble forwarder (which
only picks ``pending``/``failed`` rows) never sends them to Last.fm or ListenBrainz by itself. An optional,
explicit push to the user's own ListenBrainz account runs as part of the same job.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
import time
import uuid
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Optional

from trackseerr.clients.scrobbler import ListenBrainzClient, ListenBrainzError
from trackseerr.library import ARCHIVE_RATIO_MIN_COMPRESSED, MAX_ARCHIVE_RATIO, ArchiveLimitError

logger = logging.getLogger(__name__)

SOURCE = "spotify_import"
MIN_PLAY_MS = 30_000
MAX_ZIP_BYTES = 200 * 1024 * 1024
MAX_ZIP_MEMBERS = 50
MAX_ZIP_UNCOMPRESSED_BYTES = 1024 * 1024 * 1024
MAX_MEMBER_BYTES = 64 * 1024 * 1024
JOB_STALE_SECONDS = 2 * 3600
# Only one import parses at a time; the others wait in "queued" status.
_PARSE_SEMAPHORE = threading.Semaphore(1)
LB_BATCH_SIZE = 500
LB_MAX_RATE_WAITS = 5
LB_MAX_WAIT_SECONDS = 60.0
JOB_KEEP_SECONDS = 6 * 3600

_MEMBER_NAME = re.compile(
    r"^(streaminghistory[^/]*|streaming_history_audio[^/]*|endsong[^/]*)\.json$", re.IGNORECASE
)
_VIDEO_NAME = re.compile(r"video", re.IGNORECASE)
_TRACK_URI = re.compile(r"^spotify:track:([A-Za-z0-9]+)$")


class HistoryImportError(ValueError):
    """The upload is not a usable Spotify history file (message is safe to show the user)."""


@dataclass
class Play:
    artist: str
    title: str
    album: Optional[str]
    played_at: datetime
    ms_played: int
    spotify_id: Optional[str] = None


@dataclass
class ParsedHistory:
    plays: list[Play] = field(default_factory=list)
    rows_seen: int = 0
    skipped_short: int = 0
    skipped_other: int = 0


def is_history_member(name: str) -> bool:
    """True for a ZIP member holding streaming history (any folder depth; video history is not music)."""
    base = PurePosixPath(name.replace("\\", "/")).name
    return bool(_MEMBER_NAME.match(base)) and not _VIDEO_NAME.search(base)


def _parse_time(value: Any) -> Optional[datetime]:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text.replace(" ", "T", 1) if "T" not in text else text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _ms(value: Any) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _clean(value: Any) -> str:
    return str(value).strip() if isinstance(value, str) else ""


def _row_to_play(row: dict[str, Any]) -> tuple[Optional[Play], bool]:
    """(play, is_short) for one JSON row; (None, False) for rows that are not music plays."""
    if "master_metadata_track_name" in row or "ts" in row:
        title = _clean(row.get("master_metadata_track_name"))
        artist = _clean(row.get("master_metadata_album_artist_name"))
        album = _clean(row.get("master_metadata_album_album_name")) or None
        ended = _parse_time(row.get("ts"))
        ms = _ms(row.get("ms_played"))
        match = _TRACK_URI.match(_clean(row.get("spotify_track_uri")))
        spotify_id = match.group(1) if match else None
    else:
        title = _clean(row.get("trackName"))
        artist = _clean(row.get("artistName"))
        album = None
        ended = _parse_time(row.get("endTime"))
        ms = _ms(row.get("msPlayed"))
        spotify_id = None
    if not title or not artist or ended is None:
        return None, False
    if ms < MIN_PLAY_MS:
        return None, True
    # Spotify stamps the END of the play; listens are recorded by when they began.
    return Play(artist, title, album, ended - timedelta(milliseconds=ms), ms, spotify_id), False


def _parse_json_bytes(data: bytes, out: ParsedHistory) -> None:
    try:
        rows = json.loads(data)
    except (ValueError, UnicodeDecodeError, RecursionError) as exc:
        raise HistoryImportError("That file is not valid JSON.") from exc
    if not isinstance(rows, list):
        raise HistoryImportError("That does not look like a Spotify streaming history file.")
    for row in rows:
        if not isinstance(row, dict):
            out.skipped_other += 1
            continue
        out.rows_seen += 1
        play, short = _row_to_play(row)
        if play is not None:
            out.plays.append(play)
        elif short:
            out.skipped_short += 1
        else:
            out.skipped_other += 1


def _read_zip(path: Path, out: ParsedHistory) -> None:
    if path.stat().st_size > MAX_ZIP_BYTES:
        raise HistoryImportError(f"The ZIP is larger than {MAX_ZIP_BYTES // (1024 * 1024)} MB.")
    try:
        with zipfile.ZipFile(path, "r") as zf:
            infos = zf.infolist()
            if len(infos) > MAX_ZIP_MEMBERS:
                raise ArchiveLimitError(f"zip archive has {len(infos)} members (limit {MAX_ZIP_MEMBERS})")
            if sum(m.file_size for m in infos) > MAX_ZIP_UNCOMPRESSED_BYTES:
                raise ArchiveLimitError("zip archive uncompressed size is over the limit")
            wanted = [m for m in infos if not m.is_dir() and is_history_member(m.filename)]
            for member in wanted:
                if member.file_size > MAX_MEMBER_BYTES:
                    raise ArchiveLimitError(f"zip member {member.filename} is too large")
                if (
                    member.compress_size > ARCHIVE_RATIO_MIN_COMPRESSED
                    and member.file_size > member.compress_size * MAX_ARCHIVE_RATIO
                ):
                    raise ArchiveLimitError(f"zip member {member.filename} compression ratio is too high")
            if not wanted:
                raise HistoryImportError("No streaming history files were found in that ZIP.")
            for member in wanted:
                with zf.open(member) as fh:
                    data = fh.read(MAX_MEMBER_BYTES + 1)
                if len(data) > MAX_MEMBER_BYTES:
                    raise ArchiveLimitError(f"zip member {member.filename} is too large")
                _parse_json_bytes(data, out)
    except zipfile.BadZipFile as exc:
        raise HistoryImportError("That ZIP could not be read.") from exc
    except ArchiveLimitError as exc:
        raise HistoryImportError(f"That ZIP is not accepted: {exc}") from exc


def parse_history_file(path: Path | str) -> ParsedHistory:
    """Parse an uploaded file (a ZIP, detected by content, or one JSON file) into normalised plays."""
    target = Path(path)
    out = ParsedHistory()
    with target.open("rb") as fh:
        magic = fh.read(4)
    if magic == b"PK\x03\x04":
        _read_zip(target, out)
    else:
        if target.stat().st_size > MAX_MEMBER_BYTES:
            raise HistoryImportError("That file is too large.")
        _parse_json_bytes(target.read_bytes(), out)
    out.plays.sort(key=lambda p: p.played_at)
    return out


# --------------------------------------------------------------------------------------------------------------
# Storing and cache invalidation
# --------------------------------------------------------------------------------------------------------------


def store_plays(
    db: Any, user_id: str, plays: list[Play], new_plays: Optional[list[Play]] = None
) -> tuple[int, int]:
    """Insert plays as the user's listens in one transaction; returns ``(imported, duplicates)``.

    A play already stored for the same user, artist, title and start time is skipped, so a re-upload adds nothing.
    Both forward statuses are ``skipped``: nothing here is ever handed to the scrobble forwarder. Plays that were
    actually inserted are appended to ``new_plays`` when given.
    """
    imported = 0
    duplicates = 0
    uid = str(user_id)
    with db._lock:
        try:
            for play in plays:
                played = play.played_at.isoformat(timespec="seconds")
                cur = db.conn.execute(
                    """
                    INSERT INTO user_listens
                        (user_id, artist, title, album, duration_ms, played_at, source,
                         lastfm_status, listenbrainz_status)
                    SELECT ?, ?, ?, ?, ?, ?, ?, 'skipped', 'skipped'
                    WHERE NOT EXISTS (
                        SELECT 1 FROM user_listens
                        WHERE user_id = ? AND artist = ? AND title = ? AND played_at = ?
                    )
                    """,
                    (uid, play.artist, play.title, play.album, play.ms_played, played, SOURCE,
                     uid, play.artist, play.title, played),
                )
                if cur.rowcount:
                    imported += 1
                    if new_plays is not None:
                        new_plays.append(play)
                else:
                    duplicates += 1
            db.conn.commit()
        except sqlite3.Error:
            db.conn.rollback()
            raise
    return imported, duplicates


def invalidate_user_discovery(db: Any, user_id: str) -> None:
    """Drop the user's Discover snapshot and cached taste maps so both rebuild from the new listens."""
    uid = str(user_id)
    escaped = uid.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    with db._lock:
        try:
            db.conn.execute("DELETE FROM for_me_snapshots WHERE user_id = ?", (uid,))
            db.conn.execute(
                "DELETE FROM mb_metadata_cache WHERE kind = 'taste_map' AND cache_key LIKE ? ESCAPE '\\'",
                (f"taste_map:%:{escaped}:%",),
            )
            db.conn.commit()
        except sqlite3.Error:
            db.conn.rollback()
            raise


# --------------------------------------------------------------------------------------------------------------
# Optional push to the user's own ListenBrainz
# --------------------------------------------------------------------------------------------------------------


def _lb_payload(plays: list[Play]) -> list[dict[str, Any]]:
    payload: list[dict[str, Any]] = []
    for play in plays:
        info: dict[str, Any] = {"submission_client": "TrackSeerr", "music_service": "spotify.com"}
        if play.spotify_id:
            info["spotify_id"] = f"https://open.spotify.com/track/{play.spotify_id}"
        meta: dict[str, Any] = {"artist_name": play.artist, "track_name": play.title, "additional_info": info}
        if play.album:
            meta["release_name"] = play.album
        payload.append({"listened_at": int(play.played_at.timestamp()), "track_metadata": meta})
    return payload


def push_to_listenbrainz(
    client: ListenBrainzClient,
    token: str,
    plays: list[Play],
    on_progress: Callable[[int], None],
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """Submit plays as ``listen_type: import`` in batches of 500 with the user's token; returns how many were sent.

    Waits out ``X-RateLimit-Reset`` when the allowance is spent and backs off on 429. A batch is only counted once
    ListenBrainz accepted it, so a retry resumes at the first unsent batch. Raises ``ListenBrainzError`` when the
    service keeps refusing; plays sent before that stay sent.
    """
    sent = 0
    for start in range(0, len(plays), LB_BATCH_SIZE):
        batch = plays[start : start + LB_BATCH_SIZE]
        waits = 0
        while True:
            try:
                remaining, reset = client.submit_import(token, _lb_payload(batch))
            except ListenBrainzError as exc:
                if exc.status != 429 or waits >= LB_MAX_RATE_WAITS:
                    raise
                waits += 1
                delay = min(LB_MAX_WAIT_SECONDS, 5.0 * (2**waits))
                logger.warning("ListenBrainz import rate limited; waiting %.0fs (wait %d)", delay, waits)
                sleep(delay)
                continue
            break
        sent += len(batch)
        on_progress(sent)
        if remaining is not None and remaining <= 0 and sent < len(plays):
            sleep(min(LB_MAX_WAIT_SECONDS, float(reset or 1)))
    return sent


# --------------------------------------------------------------------------------------------------------------
# Background jobs (in memory; a restart forgets them, the stored listens stay)
# --------------------------------------------------------------------------------------------------------------

_JOBS: dict[str, dict[str, Any]] = {}
_JOBS_LOCK = threading.Lock()


def _new_progress() -> dict[str, Any]:
    return {
        "parsed": 0,
        "imported": 0,
        "duplicates": 0,
        "skipped_short": 0,
        "sent_to_listenbrainz": 0,
        "total_plays": 0,
        "status": "running",
        "message": None,
    }


def start_job(
    user_id: str, *, batch: bool = False, send_to_listenbrainz: bool = False, total_plays: int = 0
) -> Optional[str]:
    """Register a new job for the user; None when they already have one running.

    ``batch`` jobs take plays parsed on the user's device (see ``add_batch``/``finish_batch``) instead of a raw upload.
    """
    now = time.time()
    with _JOBS_LOCK:
        for jid in [j for j, v in _JOBS.items() if v["finished"] and now - v["finished"] > JOB_KEEP_SECONDS]:
            del _JOBS[jid]
        for v in _JOBS.values():
            if not v["finished"] and now - v.get("started", now) > JOB_STALE_SECONDS:
                v["progress"].update(status="failed", message="Import timed out")
                v["finished"] = now
        if any(v["user_id"] == str(user_id) and not v["finished"] for v in _JOBS.values()):
            return None
        job_id = uuid.uuid4().hex
        progress = _new_progress()
        progress["total_plays"] = max(0, int(total_plays))
        _JOBS[job_id] = {
            "user_id": str(user_id),
            "finished": 0.0,
            "started": now,
            "progress": progress,
            "batch": batch,
            "send_to_listenbrainz": bool(send_to_listenbrainz),
            "lb_plays": [],
        }
        return job_id


def abandon_job(job_id: str) -> None:
    """Forget a job whose upload never made it to the importer."""
    with _JOBS_LOCK:
        _JOBS.pop(job_id, None)


def get_job(job_id: str, user_id: str) -> Optional[dict[str, Any]]:
    """A copy of the job's progress, or None when the id is unknown or belongs to someone else."""
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        if job is None or job["user_id"] != str(user_id):
            return None
        return dict(job["progress"])


def _update(job_id: str, **fields: Any) -> None:
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        if job is not None:
            job["progress"].update(fields)


def _finish(job_id: str, status: str, message: Optional[str] = None) -> None:
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        if job is not None:
            job["progress"].update(status=status, message=message)
            job["finished"] = time.time()


def run_import(
    db: Any,
    job_id: str,
    user_id: str,
    path: Path,
    send_to_listenbrainz: bool,
    client: Optional[ListenBrainzClient] = None,
) -> None:
    """Job body: parse the upload, store the plays, refresh discovery, optionally push to ListenBrainz."""
    try:
        try:
            _update(job_id, status="queued")
            with _PARSE_SEMAPHORE:
                _update(job_id, status="running")
                parsed = parse_history_file(path)
        finally:
            try:
                path.unlink()
            except OSError as exc:
                logger.warning("Could not remove Spotify history upload %s: %s", path, exc)
        _update(job_id, parsed=len(parsed.plays), skipped_short=parsed.skipped_short)
        imported, duplicates = store_plays(db, user_id, parsed.plays)
        _update(job_id, imported=imported, duplicates=duplicates)
        try:
            invalidate_user_discovery(db, user_id)
        except sqlite3.Error as exc:
            logger.warning("Could not refresh discovery caches for %s after a Spotify import: %s", user_id, exc)
        message: Optional[str] = None
        token = str((db.get_scrobble_config(user_id) or {}).get("listenbrainz_token") or "").strip()
        if send_to_listenbrainz and parsed.plays:
            if not token:
                message = "Imported here. Nothing was sent to ListenBrainz because no ListenBrainz token is saved."
            else:
                try:
                    push_to_listenbrainz(
                        client or ListenBrainzClient(timeout=30),
                        token,
                        parsed.plays,
                        lambda n: _update(job_id, sent_to_listenbrainz=n),
                    )
                except ListenBrainzError as exc:
                    logger.warning("Spotify history push to ListenBrainz stopped for %s: %s", user_id, exc)
                    message = f"Imported here, but sending to ListenBrainz stopped early ({exc.message})."
        _finish(job_id, "completed", message)
    except HistoryImportError as exc:
        _finish(job_id, "failed", str(exc))
    except sqlite3.Error as exc:
        logger.error("Spotify history import failed for %s: %s", user_id, exc)
        _finish(job_id, "failed", "The import could not be saved. Try again.")
    except OSError as exc:
        logger.error("Spotify history import could not read the upload for %s: %s", user_id, exc)
        _finish(job_id, "failed", "The upload could not be read. Try again.")
    except Exception:  # noqa: BLE001 - last resort so the job never stays unfinished and blocks the user
        logger.exception("Spotify history import crashed for %s", user_id)
        _finish(job_id, "failed", "Import failed")


# --------------------------------------------------------------------------------------------------------------
# Plays parsed on the user's device, sent in small batches
# --------------------------------------------------------------------------------------------------------------

MAX_BATCH_PLAYS = 5000
MAX_MS_PLAYED = 86_400_000
MAX_TEXT_LEN = 500
MIN_PLAYED_AT = datetime(2006, 1, 1, tzinfo=timezone.utc)


class BatchJobError(Exception):
    """A batch call that cannot proceed; ``status`` is the HTTP status to answer with."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def _batch_row_to_play(row: dict[str, Any], latest: datetime) -> Optional[Play]:
    artist = _clean(row.get("a"))
    title = _clean(row.get("t"))
    album_raw = row.get("l")
    album = _clean(album_raw) or None
    ms = row.get("ms")
    if not artist or not title or len(artist) > MAX_TEXT_LEN or len(title) > MAX_TEXT_LEN:
        return None
    if album is not None and len(album) > MAX_TEXT_LEN:
        return None
    if not isinstance(ms, int) or isinstance(ms, bool) or ms < MIN_PLAY_MS or ms > MAX_MS_PLAYED:
        return None
    played = _parse_time(row.get("p"))
    if played is None or played < MIN_PLAYED_AT or played > latest:
        return None
    return Play(artist, title, album, played, ms)


def _owned_open_batch_job(job_id: str, user_id: str) -> dict[str, Any]:
    """The job dict (caller must hold ``_JOBS_LOCK``) when it is this user's running batch job."""
    job = _JOBS.get(job_id)
    if job is None or job["user_id"] != str(user_id):
        raise BatchJobError(404, "Import not found")
    if not job["batch"]:
        raise BatchJobError(409, "This import does not take plays in batches.")
    if job["finished"]:
        raise BatchJobError(409, "This import is already finished.")
    return job


def add_batch(db: Any, job_id: str, user_id: str, rows: list[dict[str, Any]]) -> dict[str, int]:
    """Validate and store one batch of device-parsed plays; returns ``{accepted, duplicates, rejected}``."""
    if len(rows) > MAX_BATCH_PLAYS:
        raise BatchJobError(413, f"Send at most {MAX_BATCH_PLAYS:,} plays at a time.")
    with _JOBS_LOCK:
        _owned_open_batch_job(job_id, user_id)
    latest = datetime.now(timezone.utc) + timedelta(days=1)
    plays: list[Play] = []
    for row in rows:
        play = _batch_row_to_play(row, latest) if isinstance(row, dict) else None
        if play is not None:
            plays.append(play)
    rejected = len(rows) - len(plays)
    new_plays: list[Play] = []
    accepted, duplicates = store_plays(db, user_id, plays, new_plays)
    with _JOBS_LOCK:
        job = _owned_open_batch_job(job_id, user_id)
        progress = job["progress"]
        progress["parsed"] += len(plays)
        progress["imported"] += accepted
        progress["duplicates"] += duplicates
        job["started"] = time.time()  # activity keeps a long upload from being timed out as stale
        if job["send_to_listenbrainz"]:
            job["lb_plays"].extend(new_plays)
    return {"accepted": accepted, "duplicates": duplicates, "rejected": rejected}


def finish_batch(
    db: Any, job_id: str, user_id: str, client: Optional[ListenBrainzClient] = None
) -> dict[str, Any]:
    """Close a batch job: refresh discovery, then complete it (after the optional ListenBrainz push)."""
    with _JOBS_LOCK:
        job = _owned_open_batch_job(job_id, user_id)
        lb_plays: list[Play] = list(job["lb_plays"])
        job["lb_plays"] = []
        want_push = bool(job["send_to_listenbrainz"])
    try:
        invalidate_user_discovery(db, user_id)
    except sqlite3.Error as exc:
        logger.warning("Could not refresh discovery caches for %s after a Spotify import: %s", user_id, exc)
    token = str((db.get_scrobble_config(user_id) or {}).get("listenbrainz_token") or "").strip()
    if want_push and lb_plays and token:
        threading.Thread(
            target=_push_job,
            args=(job_id, user_id, token, lb_plays, client),
            name=f"spotify-history-lb-{job_id[:8]}",
            daemon=True,
        ).start()
    else:
        message: Optional[str] = None
        if want_push and lb_plays and not token:
            message = "Imported here. Nothing was sent to ListenBrainz because no ListenBrainz token is saved."
        _finish(job_id, "completed", message)
    return get_job(job_id, user_id) or {}


def _push_job(
    job_id: str, user_id: str, token: str, plays: list[Play], client: Optional[ListenBrainzClient]
) -> None:
    message: Optional[str] = None
    try:
        push_to_listenbrainz(
            client or ListenBrainzClient(timeout=30),
            token,
            plays,
            lambda n: _update(job_id, sent_to_listenbrainz=n),
        )
    except ListenBrainzError as exc:
        logger.warning("Spotify history push to ListenBrainz stopped for %s: %s", user_id, exc)
        message = f"Imported here, but sending to ListenBrainz stopped early ({exc.message})."
    except Exception:  # noqa: BLE001 - last resort so the job never stays unfinished and blocks the user
        logger.exception("Spotify history push crashed for %s", user_id)
        message = "Imported here, but sending to ListenBrainz failed."
    _finish(job_id, "completed", message)
