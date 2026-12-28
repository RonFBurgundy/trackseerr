"""Admin task: relink stored Deezer and iTunes ids to MusicBrainz ids, only where the match is certain.

Older requests, issues and alias suggestions remember the Deezer/iTunes id they were made from. This task rewrites
such an id to ``musicbrainz:artist|release-group|recording:<mbid>`` when either (a) the library already holds that
artist, album or track with a MusicBrainz id, or (b) MusicBrainz has exactly one confident match by name. Anything
ambiguous is left alone and counted. It never runs on a schedule, is safe to run twice (rows that already hold a
MusicBrainz id are skipped), looks at a bounded number of rows per run, and picks up where the last run stopped.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Optional

import requests

from trackseerr.artist_links import NativeLibraryIndex, extract_mbid
from trackseerr.clients.mbid_enricher import artist_name_key
from trackseerr.lidarr_release import titles_match
from trackseerr.mb_metadata_store import get_shared_enricher
from trackseerr.read_only import is_read_only, log_blocked
from trackseerr.redaction import safe_exc
from trackseerr.storage_common import clean_library_name
from trackseerr.task_manager import (
    TRIGGER_MANUAL,
    record_task_run,
    register_manual_run,
    unregister_manual_run,
)

logger = logging.getLogger(__name__)

MAX_ROWS_PER_RUN = 2000
CURSOR_KEY = "discovery_relink_cursor"
SAMPLE_LIMIT = 20
_DISCOVERY_PREFIXES = ("deezer:", "itunes:")

_RELINK_ERRORS = (requests.RequestException, sqlite3.Error, ValueError, KeyError, TypeError, AttributeError)


@dataclass(frozen=True)
class ColumnSpec:
    """One column that stores a discovery id, with the columns that name the thing it points at."""

    table: str
    pk: str
    id_col: str
    artist_col: str
    title_col: str
    album_col: Optional[str] = None


# Inventory of columns holding deezer:/itunes: discovery ids (everything else is deliberately not rewritten):
#   music_requests.foreign_id        rewritten  (artist/title/album columns name the item)
#   media_issues.discovery_id        rewritten  (artist/media_title name the item)
#   track_aliases.discovery_id       rewritten  (target_artist/target_title/target_album name the item)
#   artist_links.discovery_id        left       (lookup cache keyed on the Deezer id; rows expire on their own)
#   user_favorite_artists.deezer_id  left       (a column that is by definition the Deezer id)
#   library_*.foreign_*_id           left       (library ids are already MusicBrainz or Lidarr ids)
#   user_discovery_feedback/exclusions  left    (keyed by artist name or MBID, never a Deezer/iTunes id)
SPECS: tuple[ColumnSpec, ...] = (
    ColumnSpec("music_requests", "id", "foreign_id", "artist", "title", "album"),
    ColumnSpec("media_issues", "id", "discovery_id", "artist", "media_title"),
    ColumnSpec("track_aliases", "id", "discovery_id", "target_artist", "target_title", "target_album"),
)


@dataclass
class RelinkResult:
    relinked: int = 0
    left: int = 0
    skipped: int = 0
    examined: int = 0
    dry_run: bool = False
    message: str = ""
    samples: list[dict[str, str]] | None = None

    def summary(self) -> str:
        if self.message:
            return self.message
        prefix = "Dry run: would relink" if self.dry_run else "Relinked"
        return f"{prefix} {self.relinked}, left {self.left} unresolved, skipped {self.skipped} already on MusicBrainz"

    def as_dict(self) -> dict[str, Any]:
        return {
            "relinked": self.relinked,
            "left": self.left,
            "skipped": self.skipped,
            "examined": self.examined,
            "dry_run": self.dry_run,
            "samples": list(self.samples or []),
            "message": self.summary(),
        }


def _kind_of(discovery_id: str) -> Optional[str]:
    parts = discovery_id.split(":")
    if len(parts) != 3 or parts[0] not in ("deezer", "itunes"):
        return None
    return {"artist": "artist", "album": "release-group", "track": "recording"}.get(parts[1])


class _Resolver:
    """Finds the one certain MusicBrainz id for a stored discovery id, or None."""

    def __init__(self, db: Any, enricher: Any) -> None:
        self._db = db
        self._enricher = enricher
        self._library = NativeLibraryIndex(db)
        self._memo: dict[tuple[str, str, str], Optional[str]] = {}

    def resolve(self, kind: str, discovery_id: str, artist: str, title: str) -> Optional[str]:
        key = (kind, discovery_id, f"{artist}\x00{title}")
        if key not in self._memo:
            self._memo[key] = self._resolve(kind, discovery_id, artist, title)
        return self._memo[key]

    def _resolve(self, kind: str, discovery_id: str, artist: str, title: str) -> Optional[str]:
        if kind == "artist":
            return self._artist(discovery_id, artist)
        if not artist or not title:
            return None
        if kind == "release-group":
            return self._library_album(artist, title) or self._search_album(artist, title)
        return self._library_track(artist, title) or self._search_track(artist, title)

    # (a) library knowledge ------------------------------------------------------------------------------------
    def _library_artist(self, artist: str) -> Optional[dict[str, Any]]:
        return self._library.find_by_clean_name(clean_library_name(artist))

    def _artist(self, discovery_id: str, artist: str) -> Optional[str]:
        with self._db._lock:
            link = self._db.conn.execute(
                "SELECT library_artist_id, mbid, confidence FROM artist_links WHERE discovery_id = ?",
                (discovery_id,),
            ).fetchone()
        if link is not None:
            if link["confidence"] == "mbid" and extract_mbid(link["mbid"]):
                return extract_mbid(link["mbid"])
            linked = self._library.get(link["library_artist_id"]) if link["library_artist_id"] else None
            found = extract_mbid(linked.get("foreign_artist_id"), linked.get("mbid")) if linked else None
            if found:
                return found
        if not artist:
            return None
        record = self._library_artist(artist)
        found = extract_mbid(record.get("foreign_artist_id"), record.get("mbid")) if record else None
        if found:
            return found
        answered, mbid = self._enricher.resolve_artist_mbid(artist)
        if answered and mbid and self._enricher.artist_exact_hit_count(artist) == 1:
            return str(mbid)
        return None

    def _only(self, found: set[str]) -> Optional[str]:
        return next(iter(found)) if len(found) == 1 else None

    def _library_album(self, artist: str, title: str) -> Optional[str]:
        record = self._library_artist(artist)
        if not record:
            return None
        with self._db._lock:
            rows = self._db.conn.execute(
                "SELECT title, mb_release_group_id, foreign_album_id FROM library_albums WHERE artist_id = ?",
                (record["id"],),
            ).fetchall()
        found = {
            mbid
            for row in rows
            if titles_match(row["title"], title)
            for mbid in [extract_mbid(row["mb_release_group_id"], row["foreign_album_id"])]
            if mbid
        }
        return self._only(found)

    def _library_track(self, artist: str, title: str) -> Optional[str]:
        record = self._library_artist(artist)
        if not record:
            return None
        with self._db._lock:
            rows = self._db.conn.execute(
                "SELECT title, mb_recording_id, foreign_track_id FROM library_tracks WHERE artist_id = ?",
                (record["id"],),
            ).fetchall()
        found = {
            mbid
            for row in rows
            if titles_match(row["title"], title)
            for mbid in [extract_mbid(row["mb_recording_id"], row["foreign_track_id"])]
            if mbid
        }
        return self._only(found)

    # (b) confident unique MusicBrainz match -------------------------------------------------------------------
    def _search_album(self, artist: str, title: str) -> Optional[str]:
        hits = self._enricher.search_release_groups(artist, title) or []
        wanted = artist_name_key(artist)
        found = {
            str(h["id"])
            for h in hits
            if not h.get("is_various")
            and titles_match(h.get("title"), title)
            and artist_name_key(h.get("artist_credit") or "") == wanted
        }
        return self._only(found)

    def _search_track(self, artist: str, title: str) -> Optional[str]:
        hits = self._enricher.search_recordings(artist, title) or []
        wanted = artist_name_key(artist)
        found = {
            str(h["id"])
            for h in hits
            if titles_match(h.get("title"), title) and artist_name_key(h.get("artist_credit") or "") == wanted
        }
        return self._only(found)


def _load_cursor(db: Any) -> dict[str, Any]:
    try:
        data = json.loads(db.get_kv(CURSOR_KEY) or "{}")
    except (ValueError, sqlite3.Error) as exc:
        logger.warning("Discovery relink: ignoring unreadable cursor: %s", safe_exc(exc))
        return {}
    return data if isinstance(data, dict) else {}


def _save_cursor(db: Any, cursor: dict[str, Any]) -> None:
    try:
        db.set_kv(CURSOR_KEY, json.dumps(cursor))
    except sqlite3.Error as exc:
        logger.warning("Discovery relink: could not save cursor: %s", safe_exc(exc))


def _count_skipped(db: Any, spec: ColumnSpec) -> int:
    with db._lock:
        row = db.conn.execute(
            f"SELECT COUNT(*) AS n FROM {spec.table} WHERE {spec.id_col} LIKE 'musicbrainz:%'"  # noqa: S608
        ).fetchone()
    return int(row["n"]) if row else 0


def _fetch_rows(db: Any, spec: ColumnSpec, after: Any, limit: int) -> list[Any]:
    album = f", {spec.album_col} AS album" if spec.album_col else ", NULL AS album"
    sql = (
        f"SELECT {spec.pk} AS pk, {spec.id_col} AS discovery_id, {spec.artist_col} AS artist, "  # noqa: S608
        f"{spec.title_col} AS title{album} FROM {spec.table} "
        f"WHERE ({spec.id_col} LIKE 'deezer:%' OR {spec.id_col} LIKE 'itunes:%')"
    )
    params: list[Any] = []
    if after is not None:
        sql += f" AND {spec.pk} > ?"
        params.append(after)
    sql += f" ORDER BY {spec.pk} LIMIT ?"
    params.append(limit)
    with db._lock:
        return db.conn.execute(sql, params).fetchall()


def _write(db: Any, spec: ColumnSpec, pk: Any, old: str, new: str) -> bool:
    with db._lock:
        cur = db.conn.execute(
            f"UPDATE {spec.table} SET {spec.id_col} = ? WHERE {spec.pk} = ? AND {spec.id_col} = ?",  # noqa: S608
            (new, pk, old),
        )
        db.conn.commit()
        return cur.rowcount > 0


def _relink_row(
    db: Any, spec: ColumnSpec, row: Any, resolver: _Resolver, result: RelinkResult
) -> None:
    discovery_id = str(row["discovery_id"] or "")
    kind = _kind_of(discovery_id)
    if kind is None:
        result.left += 1
        return
    artist = str(row["artist"] or "").strip()
    title = str((row["album"] if kind == "release-group" and row["album"] else row["title"]) or "").strip()
    try:
        mbid = resolver.resolve(kind, discovery_id, artist, title)
    except _RELINK_ERRORS as exc:
        logger.warning("Discovery relink: %s %s lookup failed: %s", spec.table, row["pk"], safe_exc(exc))
        result.left += 1
        return
    if not mbid:
        result.left += 1
        return
    new_id = f"musicbrainz:{kind}:{mbid}"
    if not result.dry_run and not _write(db, spec, row["pk"], discovery_id, new_id):
        result.left += 1
        return
    result.relinked += 1
    if result.samples is not None and len(result.samples) < SAMPLE_LIMIT:
        result.samples.append({"table": spec.table, "id": str(row["pk"]), "from": discovery_id, "to": new_id})


def _scan_table(
    db: Any,
    spec: ColumnSpec,
    cursor: dict[str, Any],
    budget: int,
    resolver: _Resolver,
    result: RelinkResult,
    should_stop: Optional[Callable[[], bool]],
) -> int:
    """Examines up to ``budget`` rows after the saved cursor; returns the budget left."""
    rows = _fetch_rows(db, spec, cursor.get(spec.table), budget)
    stopped = False
    for row in rows:
        if should_stop is not None and should_stop():
            stopped = True
            break
        result.examined += 1
        budget -= 1
        _relink_row(db, spec, row, resolver, result)
        cursor[spec.table] = row["pk"]
    if not stopped and budget > 0:
        cursor.pop(spec.table, None)  # fewer rows than the budget: this table is done, start over next time
    return budget


def run_relink(
    db: Any,
    config: Any = None,
    *,
    dry_run: bool = False,
    max_rows: int = MAX_ROWS_PER_RUN,
    should_stop: Optional[Callable[[], bool]] = None,
) -> dict[str, Any]:
    """One bounded pass over every discovery-id column. ``dry_run`` reports counts and samples and writes nothing."""
    result = RelinkResult(dry_run=dry_run, samples=[])
    if is_read_only():
        log_blocked("discovery id relink")
        result.message = "Skipped: read-only mode"
        return result.as_dict()
    resolver = _Resolver(db, get_shared_enricher(db))
    cursor = _load_cursor(db)
    budget = max(1, int(max_rows))
    for spec in SPECS:
        result.skipped += _count_skipped(db, spec)
        if budget <= 0 or (should_stop is not None and should_stop()):
            continue
        budget = _scan_table(db, spec, cursor, budget, resolver, result, should_stop)
    if not dry_run:
        _save_cursor(db, cursor)
    logger.info("Discovery relink: %s", result.summary())
    return result.as_dict()


# ------------------------------------------------------------------------------------------------ manual task

_run_lock = threading.Lock()
_status_lock = threading.Lock()
_running = False
_last_run: dict[str, Any] = {}


def get_status() -> dict[str, Any]:
    with _status_lock:
        return {"running": _running or _run_lock.locked(), "last_run": dict(_last_run) or None}


def last_result() -> Optional[dict[str, Any]]:
    """The last run (dry or real) in the shape the Tasks page shows, or None before the first run."""
    with _status_lock:
        run = dict(_last_run)
    result = run.get("result")
    if not isinstance(result, dict):
        return None
    return {
        "dry_run": bool(result.get("dry_run")),
        "finished_at": run.get("finished_at"),
        "message": str(result.get("message") or ""),
        "changed": int(result.get("relinked") or 0),
        "unchanged": int(result.get("skipped") or 0),
        "unresolved": int(result.get("left") or 0),
        "unresolved_label": "left unresolved",
        "not_looked_up": 0,
        "examples": [
            {"name": f"{s.get('table', '')} {s.get('id', '')}".strip(), "before": str(s.get("from") or ""), "after": str(s.get("to") or "")}
            for s in result.get("samples") or []
        ],
        "collections": [],
        "has_collections": False,
    }


def _run_locked(db: Any, config: Any, run: Any = None, dry_run: bool = False) -> dict[str, Any]:
    if is_read_only():
        log_blocked("discovery id relink")
        if run is not None:
            run.discard = True
        return {"message": "Skipped: read-only mode"}
    if not _run_lock.acquire(blocking=False):
        if run is not None:
            run.discard = True
        return {"message": "A relink is already running"}
    try:
        try:
            counts = run_relink(db, config, dry_run=dry_run, should_stop=run.should_stop if run is not None else None)
        except sqlite3.Error as exc:
            logger.error("Discovery relink database error: %s", safe_exc(exc))
            return {"message": f"Database error: {safe_exc(exc)}"}
        with _status_lock:
            _last_run.clear()
            _last_run.update(finished_at=datetime.now(timezone.utc).isoformat(), summary=counts["message"], result=counts)
        return counts
    finally:
        _run_lock.release()


def _run_recorded(db: Any, trigger: str, config: Any = None, dry_run: bool = False) -> dict[str, Any]:
    with record_task_run(db, "discovery_relink", trigger) as run:
        register_manual_run("discovery_relink", run)
        try:
            result = _run_locked(db, config, run, dry_run)
            run.message = str(result.get("message") or "")
            if run.should_stop() and not run.discard:
                run.cancelled = True
        finally:
            unregister_manual_run("discovery_relink", run)
        return result


def start_discovery_relink_async(db: Any, config: Any = None, dry_run: bool = False) -> bool:
    """Run one relink pass in a background thread. Returns False when one is already running."""
    global _running
    with _status_lock:
        if _running or _run_lock.locked():
            return False
        _running = True

    def _go() -> None:
        global _running
        try:
            _run_recorded(db, TRIGGER_MANUAL, config=config, dry_run=dry_run)
        except Exception:
            logger.exception("Discovery relink failed")
        finally:
            with _status_lock:
                _running = False

    threading.Thread(target=_go, daemon=True, name="ManualDiscoveryRelinkTask").start()
    return True
