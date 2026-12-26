"""Fallback genre sources for owned artists that MusicBrainz gives no genres of their own.

Tried in order, stopping at the first that finds any: MusicBrainz genres on the artist's albums, genre tags in the
artist's own files, then Last.fm top tags. Each returns at most five real genres (``known_genres``). Live lookups
(MusicBrainz, Last.fm) cost one unit of the caller's ``FameBudget`` and are cached, so a later run is free.
"""

from __future__ import annotations

import logging
import os
import re
import sqlite3
from collections import Counter
from typing import Any, Callable, Optional

import mutagen
import requests

from trackseerr.artist_fame import FameBudget
from trackseerr.artist_genres import STORED_GENRES, known_genres
from trackseerr.clients.import_lists.base import ImportListError, get_json
from trackseerr.clients.mbid_enricher import ARTIST_RG_GENRES_KEY
from trackseerr.library import inspect_audio_file
from trackseerr.mb_metadata_store import get_shared_enricher

logger = logging.getLogger(__name__)

SOURCE_ALBUMS = "albums"
SOURCE_FILES = "files"
SOURCE_LASTFM = "lastfm"
SOURCE_LABELS = {SOURCE_ALBUMS: "albums", SOURCE_FILES: "file tags", SOURCE_LASTFM: "Last.fm"}

FILE_SAMPLE = 10
LASTFM_URL = "https://ws.audioscrobbler.com/2.0/"
LASTFM_TOPTAGS_KEY = "lastfm_toptags:v1:"
LASTFM_TTL_SECONDS = 30 * 86400.0

_TAG_SPLIT = re.compile(r"[;/,\x00]")
_LASTFM_ERRORS = (ImportListError, requests.RequestException, ValueError, TypeError, AttributeError)
_FILE_ERRORS = (OSError, ValueError, mutagen.MutagenError)


def _top(names: list[str]) -> list[str]:
    return known_genres(names)[:STORED_GENRES]


def album_genres(db: Any, mbid: str, budget: FameBudget, enricher: Any = None) -> list[str]:
    """Genres on the artist's MusicBrainz release groups, ranked by summed votes. A cached answer is free; an
    uncached one costs one budget unit and is skipped (``[]``) when the budget is spent."""
    if not mbid:
        return []
    enricher = enricher if enricher is not None else get_shared_enricher(db)
    store = getattr(enricher, "_store", None)
    clean = store.resolve_redirect(mbid) if store is not None else mbid
    hit, _cached = enricher._lookup(f"{ARTIST_RG_GENRES_KEY}{clean.lower()}")
    if not hit and not budget.take():
        return []
    rows = enricher.get_artist_release_group_genres(mbid) or []
    return [str(r["name"]) for r in rows[:STORED_GENRES] if isinstance(r, dict) and r.get("name")]


def _sample_files(db: Any, artist_id: str) -> list[str]:
    """Up to ``FILE_SAMPLE`` file paths of the artist, taking from different albums in turn."""
    with db._lock:
        rows = db.conn.execute(
            "SELECT t.album_id, f.file_path FROM library_files f JOIN library_tracks t ON t.id = f.track_id"
            " WHERE t.artist_id = ? AND t.has_file = 1 ORDER BY t.album_id, f.file_path",
            (artist_id,),
        ).fetchall()
    by_album: dict[str, list[str]] = {}
    for album_id, path in rows:
        by_album.setdefault(str(album_id), []).append(str(path))
    picked: list[str] = []
    queues = list(by_album.values())
    while queues and len(picked) < FILE_SAMPLE:
        for queue in list(queues):
            picked.append(queue.pop(0))
            if not queue:
                queues.remove(queue)
            if len(picked) >= FILE_SAMPLE:
                break
    return picked


def file_tag_genres(db: Any, artist_id: str) -> list[str]:
    """Real genres from the genre tag of up to ten of the artist's files, ranked by how many files carry each.
    Unreadable files are skipped. No network."""
    try:
        paths = _sample_files(db, artist_id)
    except sqlite3.Error as exc:
        logger.warning("Genre fallback: could not list files of artist %s: %s", artist_id, exc)
        return []
    counts: Counter[str] = Counter()
    first_seen: dict[str, int] = {}
    for path in paths:
        try:
            raw = inspect_audio_file(path).get("genre")
        except _FILE_ERRORS as exc:
            logger.debug("Genre fallback: cannot read tags of %s: %s", path, exc)
            continue
        names = [p.strip() for p in _TAG_SPLIT.split(str(raw or "")) if p.strip()]
        for name in set(known_genres(names)):
            counts[name] += 1
            first_seen.setdefault(name, len(first_seen))
    ranked = sorted(counts, key=lambda n: (-counts[n], first_seen[n]))
    return ranked[:STORED_GENRES]


def lastfm_key(db: Any) -> str:
    """The Last.fm API key: the ``LASTFM_API_KEY`` + secret environment pair first, else the one saved in
    Settings (the same lookup the listening playlists use). Empty when none is set."""
    from trackseerr.config import Config
    from trackseerr.scrobbling import get_lastfm_credentials

    try:
        config = Config.from_env()
    except (ValueError, OSError) as exc:
        logger.debug("Genre fallback: environment config unreadable (%s); using saved Last.fm key", exc)
        config = None
    try:
        return (get_lastfm_credentials(db, config)[0] or "").strip() or os.getenv("LASTFM_API_KEY", "").strip()
    except (sqlite3.Error, KeyError, TypeError) as exc:
        logger.warning("Genre fallback: Last.fm key lookup failed: %s", exc)
        return ""


def _lastfm_tags(key: str, mbid: str, name: str) -> list[dict[str, Any]]:
    params: dict[str, Any] = {"method": "artist.gettoptags", "api_key": key, "format": "json", "autocorrect": 1}
    params["mbid" if mbid else "artist"] = mbid or name
    data = get_json(LASTFM_URL, params=params)
    rows = ((data or {}).get("toptags") or {}).get("tag") or []
    return [{"name": str(r["name"]), "count": int(r.get("count") or 0)} for r in rows if isinstance(r, dict) and r.get("name")]


def lastfm_genres(db: Any, mbid: str, name: str, budget: FameBudget, enricher: Any = None) -> list[str]:
    """Real genres among the artist's Last.fm top tags, most-tagged first. Skipped silently with no API key; cached
    for 30 days; a live call costs one budget unit."""
    ident = (mbid or name or "").strip()
    key = lastfm_key(db) if ident else ""
    if not key:
        return []
    enricher = enricher if enricher is not None else get_shared_enricher(db)
    cache_key = f"{LASTFM_TOPTAGS_KEY}{ident.lower()}"
    hit, tags = enricher._lookup(cache_key)
    if not hit:
        if not budget.take():
            return []
        try:
            tags = _lastfm_tags(key, mbid, name)
        except _LASTFM_ERRORS as exc:
            logger.warning("Genre fallback: Last.fm tags failed for %s: %s", name or mbid, type(exc).__name__)
            return []
        enricher._remember(cache_key, "lastfm_toptags", tags, ttl=LASTFM_TTL_SECONDS)
    ranked = sorted((t for t in tags or [] if isinstance(t, dict)), key=lambda t: -int(t.get("count") or 0))
    return _top([str(t.get("name") or "") for t in ranked])


def fallback_genres_with_source(
    db: Any, artist: dict[str, Any], budget: FameBudget, enricher: Any = None
) -> tuple[list[str], Optional[str]]:
    """``(genres, source)`` from the first fallback source that finds any, else ``([], None)``.
    ``artist`` carries ``id``, ``name`` and ``mbid`` (empty when unlinked)."""
    mbid, name = str(artist.get("mbid") or "").strip(), str(artist.get("name") or "").strip()
    steps: list[tuple[str, Callable[[], list[str]]]] = [
        (SOURCE_ALBUMS, lambda: album_genres(db, mbid, budget, enricher)),
        (SOURCE_FILES, lambda: file_tag_genres(db, str(artist["id"]))),
        (SOURCE_LASTFM, lambda: lastfm_genres(db, mbid, name, budget, enricher)),
    ]
    for source, run in steps:
        try:
            found = run()
        except (requests.RequestException, sqlite3.Error, ValueError, KeyError, TypeError, AttributeError) as exc:
            logger.warning("Genre fallback (%s) failed for %s: %s", source, name or artist.get("id"), exc)
            continue
        if found:
            return found, source
    return [], None


def fallback_genres(db: Any, artist: dict[str, Any], budget: FameBudget, enricher: Any = None) -> list[str]:
    """The genres from the first fallback source that finds any (albums, then file tags, then Last.fm)."""
    return fallback_genres_with_source(db, artist, budget, enricher)[0]
