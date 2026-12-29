"""Admin task: replace artist genres with MusicBrainz's official genres, most-voted first.

Older artist rows hold genres polluted with free-text tags. This recomputes the genres of every owned artist that has
an MBID (owned artists without one have their stored genres filtered to real genres and, if empty, fall back to
file tags or Last.fm) with the one stored-genre rule (``artist_genres.genres_to_store``: the top five official genres, else the top
five tags that are known genres, else the current genres filtered to known ones, else leave the artist alone). An artist that rule leaves without genres gets them from the first fallback source that has some
(``genre_sources``: MusicBrainz album genres, genre tags in its files, Last.fm top tags). Cached MusicBrainz details are free; uncached ones are
looked up live, at most ``REBUILD_LOOKUP_BUDGET`` per run, and artists past the budget are left for the next run (the
lookups already made are cached, so a second run continues where the first stopped). Hand-added artist tags are a
separate field and are never touched. A dry run changes nothing and reports what would change. Safe to run twice.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Any, Callable, Optional

import requests

from trackseerr.artist_fame import FameBudget
from trackseerr.artist_genre_fill import (
    OWNED_SQL,
    artist_details_within_budget,
    compilation_artist_folder,
    is_special_purpose_artist,
)
from trackseerr.artist_genres import genres_text_to_store
from trackseerr.genre_sources import SOURCE_LABELS, fallback_genres_with_source
from trackseerr.mb_metadata_store import get_shared_enricher
from trackseerr.playlist_policy import SMART_KIND, SMART_SERVICE
from trackseerr.read_only import is_read_only, log_blocked
from trackseerr.redaction import safe_exc
from trackseerr.task_manager import (
    TRIGGER_MANUAL,
    record_task_run,
    register_manual_run,
    unregister_manual_run,
)
from trackseerr.text_fold import genre_key

logger = logging.getLogger(__name__)

TASK_ID = "artist_genre_rebuild"
EXAMPLE_LIMIT = 10
REBUILD_LOOKUP_BUDGET = 2500  # uncached MusicBrainz lookups per manual run: one run covers a typical library

_REBUILD_ERRORS = (requests.RequestException, sqlite3.Error, ValueError, KeyError, TypeError, AttributeError)


def _owned_artists(db: Any) -> list[tuple[str, str, str, str]]:
    """``(id, name, mbid, current genres)`` of owned artists that have an MBID."""
    with db._lock:
        rows = db.conn.execute(
            f"SELECT a.id, a.name, a.mbid, COALESCE(a.genres, '') FROM library_artists a WHERE {OWNED_SQL}"
        ).fetchall()
    return [(str(r[0]), str(r[1] or ""), str(r[2]).strip(), str(r[3]).strip()) for r in rows]


def _unlinked_owned_artists(db: Any) -> list[tuple[str, str, str]]:
    """``(id, name, current genres)`` of owned artists that have no MBID (with or without genres)."""
    with db._lock:
        rows = db.conn.execute(
            "SELECT a.id, a.name, COALESCE(a.genres, '') FROM library_artists a"
            " WHERE EXISTS (SELECT 1 FROM library_tracks t WHERE t.artist_id = a.id AND +t.has_file = 1)"
            " AND (a.mbid IS NULL OR TRIM(a.mbid) = '')"
        ).fetchall()
    return [(str(r[0]), str(r[1] or ""), str(r[2]).strip()) for r in rows]


def _tally(out: dict[str, Any], overrides: dict[str, str], artist_id: str, name: str, current: str,
           new_text: Optional[str], source: Optional[str] = None) -> None:
    """Count one artist's outcome and queue its new genres when they differ. ``source`` names the fallback source
    (albums, files, lastfm) the genres came from, if any."""
    if new_text is None:
        out["no_data"] += 1
    elif new_text == current:
        out["unchanged"] += 1
    else:
        out["changed"] += 1
        overrides[artist_id] = new_text
        if source:
            out[f"from_{source}"] += 1
        if len(out["examples"]) < EXAMPLE_LIMIT:
            shown = f"{new_text} (from {SOURCE_LABELS[source]})" if source else new_text
            out["examples"].append({"artist": name, "before": current, "after": shown})


def _rule_or_fallback(
    db: Any, enricher: Any, budget: FameBudget, artist: dict[str, str], details: Optional[dict[str, Any]], current: str
) -> tuple[Optional[str], Optional[str]]:
    """``(new genres text, fallback source)``: the stored-genre rule first; when it finds nothing, the first fallback
    source (album genres, file tags, Last.fm) that has genres."""
    text = genres_text_to_store(details, current)
    if text is not None:
        return text, None
    try:
        found, source = fallback_genres_with_source(db, artist, budget, enricher)
    except _REBUILD_ERRORS as exc:
        logger.warning("Artist genre rebuild: fallback failed for %s: %s", artist["name"], safe_exc(exc))
        return None, None
    return (", ".join(found), source) if found else (None, None)


def _present_genre_keys(db: Any, overrides: dict[str, str]) -> set[str]:
    """Every genre key held by an artist (with ``overrides`` replacing the stored text) or an album."""
    keys: set[str] = set()
    with db._lock:
        artist_rows = db.conn.execute("SELECT id, genres FROM library_artists").fetchall()
        album_rows = db.conn.execute("SELECT genres FROM library_albums").fetchall()
    texts = [overrides.get(str(r[0]), r[1]) for r in artist_rows] + [r[0] for r in album_rows]
    for text in texts:
        keys.update(k for k in (genre_key(g) for g in str(text or "").split(",")) if k)
    return keys


def _collections_losing_genres(db: Any, overrides: dict[str, str]) -> list[str]:
    """Names of smart collections whose genre filter names a genre that no artist or album would have."""
    with db._lock:
        rows = db.conn.execute(
            "SELECT name, source_ref FROM playlists WHERE service = ? AND source_kind = ?", (SMART_SERVICE, SMART_KIND)
        ).fetchall()
    present: Optional[set[str]] = None
    names: list[str] = []
    for name, raw in rows:
        try:
            rules = json.loads(raw or "")
        except (TypeError, ValueError):
            logger.warning("Smart collection '%s' has unreadable rules; skipped in the genre check", name)
            continue
        flt = rules.get("filter") if isinstance(rules, dict) else None
        wanted = flt.get("genres") if isinstance(flt, dict) else None
        if not isinstance(wanted, list) or not wanted:
            continue
        if present is None:
            present = _present_genre_keys(db, overrides)
        if any(genre_key(str(g)) not in present for g in wanted):
            names.append(str(name))
    return names


def _summary(out: dict[str, Any]) -> str:
    verb = "would change" if out["dry_run"] else "changed"
    text = (
        f"{'Dry run: ' if out['dry_run'] else ''}{verb} {out['changed']}, unchanged {out['unchanged']}, "
        f"no genre data {out['no_data']}"
    )
    from_parts = [
        f"{out[k]} {label}"
        for k, label in (("from_albums", "from album genres"), ("from_files", "from file tags"),
                         ("from_lastfm", "from Last.fm"))
        if out[k]
    ]
    if from_parts:
        text += f" ({', '.join(from_parts)})"
    if out["not_looked_up"]:
        text += f", {out['not_looked_up']} not looked up yet (run again to continue)"
    if out["examples"]:
        shown = "; ".join(f"{e['artist']}: {e['before'] or '(none)'} -> {e['after']}" for e in out["examples"][:3])
        text += f". Examples: {shown}"
    if out["collections"]:
        text += f". Smart collections that would lose a genre: {', '.join(out['collections'])}"
    return text


def run_rebuild(
    db: Any,
    *,
    dry_run: bool = False,
    should_stop: Optional[Callable[[], bool]] = None,
    budget: Optional[FameBudget] = None,
) -> dict[str, Any]:
    """One pass over the owned artists: those with an MBID first (MusicBrainz data), then those without one (stored
    genres filtered to real genres, with file-tag and Last.fm fallbacks when empty). ``dry_run`` reports counts,
    examples and the smart collections that would lose a genre, and writes nothing."""
    out: dict[str, Any] = {
        "changed": 0, "unchanged": 0, "no_data": 0, "not_looked_up": 0, "examined": 0,
        "from_albums": 0, "from_files": 0, "from_lastfm": 0,
        "dry_run": dry_run, "examples": [], "collections": [], "message": "",
    }
    if is_read_only():
        log_blocked("artist genre rebuild")
        out["message"] = "Skipped: read-only mode"
        return out
    budget = budget if budget is not None else FameBudget(REBUILD_LOOKUP_BUDGET)
    enricher = get_shared_enricher(db)
    comp_folder = compilation_artist_folder(db)
    overrides: dict[str, str] = {}
    for artist_id, name, mbid, current in _owned_artists(db):
        if should_stop is not None and should_stop():
            break
        out["examined"] += 1
        if is_special_purpose_artist(mbid, name, comp_folder):
            out["unchanged"] += 1
            continue
        try:
            details, looked_up = artist_details_within_budget(enricher, mbid, budget)
        except _REBUILD_ERRORS as exc:
            logger.warning("Artist genre rebuild: lookup failed for %s: %s", name, safe_exc(exc))
            out["no_data"] += 1
            continue
        if not looked_up:
            out["not_looked_up"] += 1
            continue
        artist = {"id": artist_id, "name": name, "mbid": mbid}
        text, source = _rule_or_fallback(db, enricher, budget, artist, details, current)
        _tally(out, overrides, artist_id, name, current, text, source)
    for artist_id, name, current in _unlinked_owned_artists(db):
        if should_stop is not None and should_stop():
            break
        out["examined"] += 1
        if is_special_purpose_artist("", name, comp_folder):
            out["unchanged"] += 1
            continue
        artist = {"id": artist_id, "name": name, "mbid": ""}
        text, source = _rule_or_fallback(db, enricher, budget, artist, {}, current)
        _tally(out, overrides, artist_id, name, current, text, source)
    if overrides and not dry_run:
        _write(db, overrides)
    out["collections"] = _collections_losing_genres(db, overrides if dry_run else {})
    out["message"] = _summary(out)
    logger.info("Artist genre rebuild: %s", out["message"])
    return out


def _write(db: Any, overrides: dict[str, str]) -> None:
    with db._lock:
        db.conn.executemany(
            "UPDATE library_artists SET genres = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            [(text, artist_id) for artist_id, text in overrides.items()],
        )
        db.conn.commit()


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
        "changed": int(result.get("changed") or 0),
        "unchanged": int(result.get("unchanged") or 0),
        "unresolved": int(result.get("no_data") or 0),
        "unresolved_label": "with no genre data",
        "from_albums": int(result.get("from_albums") or 0),
        "from_files": int(result.get("from_files") or 0),
        "from_lastfm": int(result.get("from_lastfm") or 0),
        "not_looked_up": int(result.get("not_looked_up") or 0),
        "examples": [
            {"name": str(e.get("artist") or ""), "before": str(e.get("before") or ""), "after": str(e.get("after") or "")}
            for e in result.get("examples") or []
        ],
        "collections": [str(c) for c in result.get("collections") or []],
        "has_collections": True,
    }


def _run_locked(db: Any, dry_run: bool, run: Any = None) -> dict[str, Any]:
    if is_read_only():
        log_blocked("artist genre rebuild")
        if run is not None:
            run.discard = True
        return {"message": "Skipped: read-only mode"}
    if not _run_lock.acquire(blocking=False):
        if run is not None:
            run.discard = True
        return {"message": "A genre rebuild is already running"}
    try:
        try:
            result = run_rebuild(db, dry_run=dry_run, should_stop=run.should_stop if run is not None else None)
        except sqlite3.Error as exc:
            logger.error("Artist genre rebuild database error: %s", safe_exc(exc))
            return {"message": f"Database error: {safe_exc(exc)}"}
        with _status_lock:
            _last_run.clear()
            _last_run.update(finished_at=datetime.now(timezone.utc).isoformat(), summary=result["message"], result=result)
        return result
    finally:
        _run_lock.release()


def _run_recorded(db: Any, trigger: str, dry_run: bool = False) -> dict[str, Any]:
    with record_task_run(db, TASK_ID, trigger) as run:
        register_manual_run(TASK_ID, run)
        try:
            result = _run_locked(db, dry_run, run)
            run.message = str(result.get("message") or "")
            if run.should_stop() and not run.discard:
                run.cancelled = True
        finally:
            unregister_manual_run(TASK_ID, run)
        return result


def start_artist_genre_rebuild_async(db: Any, dry_run: bool = False) -> bool:
    """Run one rebuild pass in a background thread. Returns False when one is already running."""
    global _running
    with _status_lock:
        if _running or _run_lock.locked():
            return False
        _running = True

    def _go() -> None:
        global _running
        try:
            _run_recorded(db, TRIGGER_MANUAL, dry_run=dry_run)
        except Exception:
            logger.exception("Artist genre rebuild failed")
        finally:
            with _status_lock:
                _running = False

    threading.Thread(target=_go, daemon=True, name="ManualArtistGenreRebuildTask").start()
    return True
