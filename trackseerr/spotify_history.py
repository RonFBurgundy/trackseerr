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
from typing import Any, Callable, Iterable, Iterator, Optional

from trackseerr.clients.scrobbler import ListenBrainzClient, ListenBrainzError
from trackseerr.library import ARCHIVE_RATIO_MIN_COMPRESSED, MAX_ARCHIVE_RATIO, ArchiveLimitError

logger = logging.getLogger(__name__)

SOURCE = "spotify_import"
YTMUSIC_SOURCE = "ytmusic_import"
NOT_HISTORY_MESSAGE = "That does not look like a Spotify or YouTube Music history file."
HTML_EXPORT_MESSAGE = (
    "That is the HTML version of your Google Takeout history. Export it again and choose JSON as the format "
    "for YouTube history."
)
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
_TAKEOUT_JSON_NAME = "watch-history.json"
_TAKEOUT_HTML_NAME = "watch-history.html"
_VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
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
    # ms_played == 0 means the length is unknown (YouTube Music history has none)
    source: str = SOURCE
    video_id: Optional[str] = None


@dataclass
class ParsedHistory:
    plays: list[Play] = field(default_factory=list)
    rows_seen: int = 0
    skipped_short: int = 0
    skipped_other: int = 0


def is_history_member(name: str) -> bool:
    """True for a ZIP member holding streaming history (any folder depth; video history is not music)."""
    base = PurePosixPath(name.replace("\\", "/")).name
    if base.lower() == _TAKEOUT_JSON_NAME:
        return True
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
        return min(MAX_MS_PLAYED, max(0, int(value)))
    except (TypeError, ValueError, OverflowError):
        return 0


def _clean(value: Any) -> str:
    return str(value).strip() if isinstance(value, str) else ""


def _row_to_play(row: dict[str, Any], latest: Optional[datetime] = None) -> tuple[Optional[Play], bool]:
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
    if (
        not title
        or not artist
        or ended is None
        or len(artist) > MAX_TEXT_LEN
        or len(title) > MAX_TEXT_LEN
        or (album is not None and len(album) > MAX_TEXT_LEN)
        or not _encodable(artist, title, album)
    ):
        return None, False
    if ms < MIN_PLAY_MS:
        return None, True
    # Spotify stamps the END of the play; listens are recorded by when they began.
    played = ended - timedelta(milliseconds=ms)
    cutoff = latest if latest is not None else datetime.now(timezone.utc) + timedelta(days=1)
    if played < MIN_PLAYED_AT or played > cutoff:
        return None, False
    return Play(artist, title, album, played, ms, spotify_id), False


def _parse_json_bytes(data: bytes, out: ParsedHistory) -> None:
    if data.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"<"):
        raise HistoryImportError(HTML_EXPORT_MESSAGE)
    try:
        rows = json.loads(data)
    except (ValueError, UnicodeDecodeError, RecursionError) as exc:
        raise HistoryImportError("That file is not valid JSON.") from exc
    if not isinstance(rows, list):
        raise HistoryImportError(NOT_HISTORY_MESSAGE)
    from trackseerr import ytmusic_history  # lazy: that module imports this one

    if ytmusic_history.is_takeout_history(rows):
        ytmusic_history.parse_watch_history(rows, out)
        return
    latest = datetime.now(timezone.utc) + timedelta(days=1)
    for row in rows:
        if len(out.plays) >= MAX_JOB_PLAYS:
            break
        if not isinstance(row, dict):
            out.skipped_other += 1
            continue
        out.rows_seen += 1
        play, short = _row_to_play(row, latest)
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
                if any(
                    not m.is_dir()
                    and PurePosixPath(m.filename.replace("\\", "/")).name.lower() == _TAKEOUT_HTML_NAME
                    for m in infos
                ):
                    raise HistoryImportError(HTML_EXPORT_MESSAGE)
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
                lo = (play.played_at - timedelta(minutes=11)).isoformat(timespec="seconds")
                hi = (play.played_at + timedelta(minutes=11)).isoformat(timespec="seconds")
                lo_sp = lo.replace("T", " ")
                hi_sp = hi.replace("T", " ")
                cur = db.conn.execute(
                    """
                    INSERT INTO user_listens
                        (user_id, artist, title, album, duration_ms, played_at, source,
                         lastfm_status, listenbrainz_status)
                    SELECT ?, ?, ?, ?, ?, ?, ?, 'skipped', 'skipped'
                    WHERE NOT EXISTS (
                        SELECT 1 FROM user_listens
                        WHERE user_id = ?
                          AND (played_at BETWEEN ? AND ? OR played_at BETWEEN ? AND ?)
                          AND lower(artist) = lower(?) AND lower(title) = lower(?)
                          AND ABS(julianday(played_at) - julianday(?)) * 1440.0 <= 10.0
                    )
                    """,
                    (uid, play.artist, play.title, play.album, play.ms_played or None, played, play.source,
                     uid, lo, hi, lo_sp, hi_sp, play.artist, play.title, played),
                )
                if cur.rowcount:
                    imported += 1
                    if new_plays is not None:
                        new_plays.append(play)
                else:
                    duplicates += 1
            db.conn.commit()
        except Exception:
            logger.exception("Storing imported plays for %s failed; rolling back", uid)
            db.conn.rollback()
            raise
    return imported, duplicates


def invalidate_user_discovery(db: Any, user_id: str) -> None:
    """Drop the user's Discover snapshot, cached taste maps and map timeline so they rebuild from new listens."""
    uid = str(user_id)
    escaped = uid.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    with db._lock:
        try:
            db.conn.execute("DELETE FROM for_me_snapshots WHERE user_id = ?", (uid,))
            db.conn.execute(
                "DELETE FROM mb_metadata_cache WHERE kind = 'taste_map' AND cache_key LIKE ? ESCAPE '\\'",
                (f"taste_map:%:{escaped}:%",),
            )
            db.conn.execute(
                "DELETE FROM mb_metadata_cache WHERE kind = 'taste_map_timeline' AND cache_key LIKE ? ESCAPE '\\'",
                (f"taste_map_timeline:%:{escaped}:%",),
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
        if play.source == YTMUSIC_SOURCE:
            info["music_service"] = "music.youtube.com"
            if play.video_id:
                info["origin_url"] = f"https://music.youtube.com/watch?v={play.video_id}"
        elif play.spotify_id:
            info["spotify_id"] = f"https://open.spotify.com/track/{play.spotify_id}"
        meta: dict[str, Any] = {"artist_name": play.artist, "track_name": play.title, "additional_info": info}
        if play.album:
            meta["release_name"] = play.album
        payload.append({"listened_at": int(play.played_at.timestamp()), "track_metadata": meta})
    return payload


def _submit_with_backoff(
    client: ListenBrainzClient, token: str, batch: list[Play], sleep: Callable[[float], None]
) -> tuple[Optional[int], Optional[float]]:
    """Submit one batch, backing off on 429; raises ``ListenBrainzError`` when the service keeps refusing."""
    waits = 0
    while True:
        try:
            return client.submit_import(token, _lb_payload(batch))
        except ListenBrainzError as exc:
            if exc.status != 429 or waits >= LB_MAX_RATE_WAITS:
                raise
            waits += 1
            delay = min(LB_MAX_WAIT_SECONDS, 5.0 * (2**waits))
            logger.warning("ListenBrainz import rate limited; waiting %.0fs (wait %d)", delay, waits)
            sleep(delay)


def push_pages(
    client: ListenBrainzClient,
    token: str,
    pages: Iterable[list[Play]],
    on_progress: Callable[[int], None],
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """Submit pages of plays (each at most 500) as ``listen_type: import``; returns how many were sent.

    Waits out ``X-RateLimit-Reset`` when the allowance is spent and backs off on 429. A page is only counted once
    ListenBrainz accepted it. Raises ``ListenBrainzError`` when the service keeps refusing; plays sent before that
    stay sent.
    """
    sent = 0
    wait: Optional[float] = None
    for batch in pages:
        if wait is not None:
            sleep(wait)
            wait = None
        remaining, reset = _submit_with_backoff(client, token, batch, sleep)
        sent += len(batch)
        on_progress(sent)
        if remaining is not None and remaining <= 0:
            wait = min(LB_MAX_WAIT_SECONDS, float(reset or 1))
    return sent


def push_to_listenbrainz(
    client: ListenBrainzClient,
    token: str,
    plays: list[Play],
    on_progress: Callable[[int], None],
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """Submit plays in batches of 500 with the user's token; see ``push_pages``."""
    pages = (plays[start : start + LB_BATCH_SIZE] for start in range(0, len(plays), LB_BATCH_SIZE))
    return push_pages(client, token, pages, on_progress, sleep)


# --------------------------------------------------------------------------------------------------------------
# Background jobs (in memory; a restart forgets them, the stored listens stay)
# --------------------------------------------------------------------------------------------------------------

_JOBS: dict[str, dict[str, Any]] = {}
_JOBS_LOCK = threading.Lock()
_JOBS_COND = threading.Condition(_JOBS_LOCK)
# When each user last started a batch job (jobs are forgotten after a few hours; the daily limit is not).
_BATCH_STARTS: dict[str, list[float]] = {}

MAX_JOB_PLAYS = 1_000_000
MAX_JOB_CALLS = 300
MAX_JOBS_PER_DAY = 3
DAY_SECONDS = 24 * 3600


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


def _check_daily_limit(user_id: str, now: float) -> list[float]:
    """The user's batch-job start times in the last day; raises a 429 ``BatchJobError`` at the limit."""
    starts = [t for t in _BATCH_STARTS.get(user_id, []) if now - t < DAY_SECONDS]
    _BATCH_STARTS[user_id] = starts
    if len(starts) >= MAX_JOBS_PER_DAY:
        raise BatchJobError(429, "You have started too many imports today. Try again tomorrow.")
    return starts


def start_job(
    user_id: str,
    *,
    batch: bool = False,
    send_to_listenbrainz: bool = False,
    total_plays: int = 0,
    service: str = "spotify",
) -> Optional[str]:
    """Register a new job for the user; None when they already have one running.

    ``batch`` jobs take plays parsed on the user's device (see ``add_batch``/``finish_batch``) instead of a raw upload.
    A new batch job replaces the user's own open batch job (a failed or abandoned upload must not lock them out for
    hours), but never one that is finishing or pushing, and never a raw-upload job.
    """
    sources = {"spotify": SOURCE, "ytmusic": YTMUSIC_SOURCE}
    if service not in sources:
        raise BatchJobError(422, "Unknown history service")
    now = time.time()
    uid = str(user_id)
    with _JOBS_LOCK:
        for jid in [j for j, v in _JOBS.items() if v["finished"] and now - v["finished"] > JOB_KEEP_SECONDS]:
            del _JOBS[jid]
        for v in _JOBS.values():
            if not v["finished"] and now - v.get("started", now) > JOB_STALE_SECONDS:
                v["progress"].update(status="failed", message="Import timed out")
                v["finished"] = now
        starts = _check_daily_limit(uid, now) if batch else []
        for v in _JOBS.values():
            if v["user_id"] != uid or v["finished"]:
                continue
            if not (batch and v["batch"] and not v["closing"]):
                return None
            v["progress"].update(status="failed", message="Replaced by a new import")
            v["finished"] = now
        if batch:
            starts.append(now)
        job_id = uuid.uuid4().hex
        progress = _new_progress()
        progress["total_plays"] = max(0, int(total_plays))
        _JOBS[job_id] = {
            "user_id": uid,
            "finished": 0.0,
            "started": now,
            "progress": progress,
            "batch": batch,
            "source": sources[service],
            "send_to_listenbrainz": bool(send_to_listenbrainz),
            "closing": False,
            "inflight": 0,
            "calls": 0,
            "accepted_total": 0,
            "batch_results": {},
            "reserved": set(),
            "min_id": None,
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
                logger.warning("Could not remove history upload %s: %s", path, exc)
        _update(job_id, parsed=len(parsed.plays), skipped_short=parsed.skipped_short)
        new_plays: list[Play] = []
        imported, duplicates = store_plays(db, user_id, parsed.plays, new_plays=new_plays)
        _update(job_id, imported=imported, duplicates=duplicates)
        try:
            invalidate_user_discovery(db, user_id)
        except sqlite3.Error as exc:
            logger.warning("Could not refresh discovery caches for %s after a history import: %s", user_id, exc)
        message: Optional[str] = None
        token = str((db.get_scrobble_config(user_id) or {}).get("listenbrainz_token") or "").strip()
        if send_to_listenbrainz and new_plays:
            if not token:
                message = "Imported here. Nothing was sent to ListenBrainz because no ListenBrainz token is saved."
            else:
                try:
                    push_to_listenbrainz(
                        client or ListenBrainzClient(timeout=30),
                        token,
                        new_plays,
                        lambda n: _update(job_id, sent_to_listenbrainz=n),
                    )
                except ListenBrainzError as exc:
                    logger.warning("History push to ListenBrainz stopped for %s: %s", user_id, exc)
                    message = f"Imported here, but sending to ListenBrainz stopped early ({exc.message})."
        _finish(job_id, "completed", message)
    except HistoryImportError as exc:
        _finish(job_id, "failed", str(exc))
    except sqlite3.Error as exc:
        logger.error("Listening history import failed for %s: %s", user_id, exc)
        _finish(job_id, "failed", "The import could not be saved. Try again.")
    except OSError as exc:
        logger.error("Listening history import could not read the upload for %s: %s", user_id, exc)
        _finish(job_id, "failed", "The upload could not be read. Try again.")
    except Exception:  # noqa: BLE001 - last resort so the job never stays unfinished and blocks the user
        logger.exception("Listening history import crashed for %s", user_id)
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


def _encodable(*values: Optional[str]) -> bool:
    """False when any string holds a lone surrogate (it cannot be stored as UTF-8)."""
    try:
        for value in values:
            if value is not None:
                value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _batch_ms(row: dict[str, Any], source: str) -> Optional[int]:
    """The row's play length, or None when it is not acceptable for this service."""
    ms = row.get("ms")
    if source == YTMUSIC_SOURCE:
        if ms is None:
            return 0
        if not isinstance(ms, int) or isinstance(ms, bool) or ms < 0 or ms > MAX_MS_PLAYED:
            return None
        return ms
    if not isinstance(ms, int) or isinstance(ms, bool) or ms < MIN_PLAY_MS or ms > MAX_MS_PLAYED:
        return None
    return ms


def _batch_row_to_play(row: Any, latest: datetime, source: str = SOURCE) -> Optional[Play]:
    """One wire row to a play, or None when anything about it is wrong (wrong types included)."""
    if not isinstance(row, dict):
        return None
    artist = _clean(row.get("a"))
    title = _clean(row.get("t"))
    album = _clean(row.get("l")) or None
    if not artist or not title or len(artist) > MAX_TEXT_LEN or len(title) > MAX_TEXT_LEN:
        return None
    if album is not None and len(album) > MAX_TEXT_LEN:
        return None
    if not _encodable(artist, title, album):
        return None
    ms = _batch_ms(row, source)
    if ms is None:
        return None
    played = _parse_time(row.get("p"))
    if played is None or played < MIN_PLAYED_AT or played > latest:
        return None
    video = row.get("v")
    video_id = video if source == YTMUSIC_SOURCE and isinstance(video, str) and _VIDEO_ID.match(video) else None
    return Play(artist, title, album, played, ms, source=source, video_id=video_id)


def _owned_open_batch_job(job_id: str, user_id: str) -> dict[str, Any]:
    """The job dict (caller must hold ``_JOBS_LOCK``) when it is this user's running batch job."""
    job = _JOBS.get(job_id)
    if job is None or job["user_id"] != str(user_id):
        raise BatchJobError(404, "Import not found")
    if not job["batch"]:
        raise BatchJobError(409, "This import does not take plays in batches.")
    if job["finished"]:
        raise BatchJobError(409, "This import is already finished.")
    if job["closing"]:
        raise BatchJobError(409, "This import is already finishing.")
    return job


def _reserve_batch(
    job_id: str, user_id: str, batch_no: Optional[int]
) -> tuple[dict[str, Any], Optional[dict[str, int]]]:
    """Claim a batch call; returns the job and, for a repeated ``batch_no``, the original result to answer with."""
    with _JOBS_LOCK:
        job = _owned_open_batch_job(job_id, user_id)
        if batch_no is not None:
            if batch_no in job["batch_results"]:
                return job, dict(job["batch_results"][batch_no])
            if batch_no in job["reserved"]:
                raise BatchJobError(429, "That batch is still being saved. Try again in a moment.")
        if job["calls"] >= MAX_JOB_CALLS:
            raise BatchJobError(413, "This import is larger than TrackSeerr accepts")
        job["calls"] += 1
        job["inflight"] += 1
        if batch_no is not None:
            job["reserved"].add(batch_no)
        return job, None


def _job_start_id(db: Any, job: dict[str, Any]) -> None:
    """Remember the newest listen id before the job's first insert, so its rows can be found again by id."""
    if not job["send_to_listenbrainz"] or job["min_id"] is not None:
        return
    with db._lock:
        row = db.conn.execute("SELECT COALESCE(MAX(id), 0) FROM user_listens").fetchone()
    job["min_id"] = int(row[0])


def _store_batch(db: Any, job: dict[str, Any], user_id: str, rows: list[Any]) -> dict[str, int]:
    latest = datetime.now(timezone.utc) + timedelta(days=1)
    plays = [p for p in (_batch_row_to_play(row, latest, job["source"]) for row in rows) if p is not None]
    with _JOBS_LOCK:
        if job["accepted_total"] + len(plays) > MAX_JOB_PLAYS:
            raise BatchJobError(413, "This import is larger than TrackSeerr accepts")
        _job_start_id(db, job)
    accepted, duplicates = store_plays(db, user_id, plays)
    with _JOBS_LOCK:
        progress = job["progress"]
        progress["parsed"] += len(plays)
        progress["imported"] += accepted
        progress["duplicates"] += duplicates
        job["accepted_total"] += len(plays)
        job["started"] = time.time()  # activity keeps a long upload from being timed out as stale
    return {"accepted": accepted, "duplicates": duplicates, "rejected": len(rows) - len(plays)}


def add_batch(
    db: Any, job_id: str, user_id: str, rows: list[Any], batch_no: Optional[int] = None
) -> dict[str, int]:
    """Validate and store one batch of device-parsed plays; returns ``{accepted, duplicates, rejected}``.

    A repeated ``batch_no`` (a client retry) answers with the first result without storing anything again.
    """
    if len(rows) > MAX_BATCH_PLAYS:
        raise BatchJobError(413, f"Send at most {MAX_BATCH_PLAYS:,} plays at a time.")
    job, cached = _reserve_batch(job_id, user_id, batch_no)
    if cached is not None:
        return cached
    try:
        result = _store_batch(db, job, user_id, rows)
        if batch_no is not None:
            with _JOBS_LOCK:
                job["batch_results"][batch_no] = dict(result)
        return result
    finally:
        with _JOBS_COND:
            job["inflight"] -= 1
            if batch_no is not None:
                job["reserved"].discard(batch_no)
            _JOBS_COND.notify_all()


def abort_job(job_id: str, user_id: str) -> dict[str, Any]:
    """Cancel the user's open batch job (the plays already stored stay); a closing or finished job is left alone."""
    with _JOBS_COND:
        job = _JOBS.get(job_id)
        if job is None or job["user_id"] != str(user_id):
            raise BatchJobError(404, "Import not found")
        if not job["batch"]:
            raise BatchJobError(409, "This import cannot be cancelled.")
        if not job["finished"] and not job["closing"]:
            job["progress"].update(status="failed", message="Import cancelled")
            job["finished"] = time.time()
            _JOBS_COND.notify_all()
        return dict(job["progress"])


def finish_batch(
    db: Any, job_id: str, user_id: str, client: Optional[ListenBrainzClient] = None
) -> dict[str, Any]:
    """Close a batch job: refresh discovery, then complete it (after the optional ListenBrainz push)."""
    with _JOBS_COND:
        job = _owned_open_batch_job(job_id, user_id)
        job["closing"] = True
        # let a batch that is still being stored land before Discover is refreshed
        if not _JOBS_COND.wait_for(lambda: job["inflight"] == 0, timeout=60):
            job["closing"] = False
            raise BatchJobError(409, "A batch is still being saved; try finishing again in a moment.")
        want_push = bool(job["send_to_listenbrainz"]) and job["min_id"] is not None
        min_id = int(job["min_id"] or 0)
        source = str(job["source"])
    try:
        invalidate_user_discovery(db, user_id)
    except sqlite3.Error as exc:
        logger.warning("Could not refresh discovery caches for %s after a history import: %s", user_id, exc)
    token = str((db.get_scrobble_config(user_id) or {}).get("listenbrainz_token") or "").strip()
    if want_push and token:
        threading.Thread(
            target=_push_job,
            args=(db, job_id, user_id, token, min_id, source, client),
            name=f"history-lb-{job_id[:8]}",
            daemon=True,
        ).start()
    else:
        message: Optional[str] = None
        if want_push:
            message = "Imported here. Nothing was sent to ListenBrainz because no ListenBrainz token is saved."
        _finish(job_id, "completed", message)
    return get_job(job_id, user_id) or {}


def _job_play_pages(db: Any, user_id: str, min_id: int, source: str = SOURCE) -> Iterator[list[Play]]:
    """The listens this import stored (newer than ``min_id``), read from the database a page at a time."""
    last = min_id
    while True:
        with db._lock:
            rows = db.conn.execute(
                "SELECT id, artist, title, album, duration_ms, played_at FROM user_listens "
                "WHERE user_id = ? AND source = ? AND id > ? ORDER BY id LIMIT ?",
                (str(user_id), source, last, LB_BATCH_SIZE),
            ).fetchall()
        if not rows:
            return
        page: list[Play] = []
        for row in rows:
            played = _parse_time(row[5])
            if played is not None:
                page.append(Play(row[1], row[2], row[3], played, int(row[4] or 0), source=source))
        last = int(rows[-1][0])
        if page:
            yield page


def _push_job(
    db: Any,
    job_id: str,
    user_id: str,
    token: str,
    min_id: int,
    source: str,
    client: Optional[ListenBrainzClient],
) -> None:
    message: Optional[str] = None
    try:
        push_pages(
            client or ListenBrainzClient(timeout=30),
            token,
            _job_play_pages(db, user_id, min_id, source),
            lambda n: _update(job_id, sent_to_listenbrainz=n),
        )
    except ListenBrainzError as exc:
        logger.warning("History push to ListenBrainz stopped for %s: %s", user_id, exc)
        message = f"Imported here, but sending to ListenBrainz stopped early ({exc.message})."
    except Exception:  # noqa: BLE001 - last resort so the job never stays unfinished and blocks the user
        logger.exception("History push crashed for %s", user_id)
        message = "Imported here, but sending to ListenBrainz failed."
    _finish(job_id, "completed", message)
