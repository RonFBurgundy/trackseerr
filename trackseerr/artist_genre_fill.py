"""Fills owned artists' empty genres from MusicBrainz details (or album, file-tag and Last.fm fallbacks) and stores their fame (popularity) score."""

import logging
import sqlite3
from typing import Any, Callable, Optional

import requests

from trackseerr.artist_fame import FameBudget, fame
from trackseerr.artist_genres import genres_to_store
from trackseerr.clients.mbid_enricher import ARTIST_DETAILS_KEY, VARIOUS_ARTISTS_MBID
from trackseerr.genre_sources import SOURCE_ALBUMS, SOURCE_FILES, SOURCE_LASTFM, fallback_genres_with_source
from trackseerr.mb_metadata_store import get_shared_enricher
from trackseerr.storage_common import clean_library_name

logger = logging.getLogger(__name__)

GENRE_LOOKUP_BUDGET = 300  # uncached MusicBrainz artist lookups per genre fill or rebuild run
FAME_BATCH = 50
FAME_LOOKUP_BUDGET = 200  # uncached MusicBrainz artist lookups per fame run; the cache covers the rest over later runs

OWNED_SQL = (
    "EXISTS (SELECT 1 FROM library_tracks t WHERE t.artist_id = a.id AND +t.has_file = 1)"
    " AND a.mbid IS NOT NULL AND TRIM(a.mbid) != ''"
)


OWNED_ANY_SQL = "EXISTS (SELECT 1 FROM library_tracks t WHERE t.artist_id = a.id AND +t.has_file = 1)"

SPECIAL_PURPOSE_ARTIST_MBIDS: frozenset[str] = frozenset({
    VARIOUS_ARTISTS_MBID,                      # Various Artists
    "125ec42a-7229-4250-afc5-e057484327fe",    # [unknown]
    "f731ccc4-e22a-43af-a747-64213329e088",    # [anonymous]
    "eec63d3c-3b81-4ad4-b1e4-7c147d4d2b61",    # [no artist]
    "9be7f096-97ec-4615-8957-8d40b5dcbc41",    # [traditional]
    "33cf029c-63b0-41a0-9855-be2a3665fb3b",    # [data]
    "314e1c25-dde7-4e4d-b2f4-0a7b9f7c56dc",    # [dialogue]
})


def compilation_artist_folder(db: Any) -> str:
    """Configured compilation artist folder name, defaulting to ``Various Artists``."""
    getter = getattr(db, "get_media_management_settings", None)
    if callable(getter):
        try:
            settings = getter()
            if isinstance(settings, dict):
                return str(settings.get("compilation_artist_folder") or "").strip() or "Various Artists"
        except (sqlite3.Error, ValueError, TypeError, AttributeError):
            pass
    return "Various Artists"


def is_special_purpose_artist(mbid: str, name: str, compilation_folder: str = "Various Artists") -> bool:
    """True for MusicBrainz special-purpose artists (Various Artists, [unknown], etc.) or unlinked artists whose
    cleaned name matches ``various artists`` or the configured compilation artist folder."""
    clean_mbid = str(mbid or "").strip().lower()
    if clean_mbid:
        return clean_mbid in SPECIAL_PURPOSE_ARTIST_MBIDS
    targets = {"various artists"}
    folder_clean = clean_library_name(compilation_folder)
    if folder_clean:
        targets.add(folder_clean)
    return clean_library_name(name) in targets


def _owned_rows(db: Any, extra: str = "") -> list[tuple[str, str]]:
    """``(artist id, mbid)`` of owned artists that have an MBID, optionally narrowed by ``extra`` SQL."""
    with db._lock:
        rows = db.conn.execute(f"SELECT a.id, a.mbid FROM library_artists a WHERE {OWNED_SQL}{extra}").fetchall()
    return [(str(r[0]), str(r[1]).strip()) for r in rows]


def artist_details_within_budget(
    enricher: Any, mbid: str, budget: FameBudget
) -> tuple[Optional[dict[str, Any]], bool]:
    """``(details, looked_up)`` for an artist: the cached MusicBrainz details are free; an uncached one costs one
    unit of ``budget`` for a live lookup. ``looked_up`` is False when the budget ran out first (details are None)."""
    store = getattr(enricher, "_store", None)
    clean = store.resolve_redirect(mbid) if store is not None else mbid
    hit, details = enricher._lookup(f"{ARTIST_DETAILS_KEY}{clean.lower()}")
    if hit:
        return (details if isinstance(details, dict) else None), True
    if not budget.take():
        return None, False
    found = enricher.get_artist_details(mbid)
    return (found if isinstance(found, dict) else None), True


def _empty_owned_artists(db: Any) -> list[dict[str, str]]:
    """Owned artists (with or without an MBID) whose genres are empty, as ``{id, name, mbid}``."""
    with db._lock:
        rows = db.conn.execute(
            f"SELECT a.id, a.name, COALESCE(a.mbid, '') FROM library_artists a WHERE {OWNED_ANY_SQL}"
            " AND TRIM(COALESCE(a.genres, '')) = ''"
        ).fetchall()
    return [{"id": str(r[0]), "name": str(r[1] or ""), "mbid": str(r[2]).strip()} for r in rows]


def _store_empty_genres(db: Any, artist_id: str, genres: list[str]) -> int:
    with db._lock:
        cur = db.conn.execute(
            "UPDATE library_artists SET genres = ?, updated_at = CURRENT_TIMESTAMP "
            "WHERE id = ? AND TRIM(COALESCE(genres, '')) = ''",
            (", ".join(genres), artist_id),
        )
        db.conn.commit()
    return cur.rowcount


def _fill_one(db: Any, enricher: Any, artist: dict[str, str], budget: FameBudget) -> tuple[int, Optional[str]]:
    """Fills one empty artist: MusicBrainz genres first, then the fallback sources. ``(rows written, source)`` where
    source is None for the MusicBrainz rule."""
    source: Optional[str] = None
    genres: list[str] = []
    if artist["mbid"]:
        details, looked_up = artist_details_within_budget(enricher, artist["mbid"], budget)
        if not looked_up:
            return 0, None
        genres = genres_to_store(details)
    if not genres:
        genres, source = fallback_genres_with_source(db, artist, budget, enricher)
    if not genres:
        return 0, None
    return _store_empty_genres(db, artist["id"], genres), source


def fill_artist_genres_detailed(db: Any, should_stop: Optional[Callable[[], bool]] = None) -> dict[str, int]:
    """Writes up to five genres onto owned artists whose genres are empty: MusicBrainz's own first (cached details
    free, then live lookups), else the artist's album genres, its file tags, or Last.fm. At most
    ``GENRE_LOOKUP_BUDGET`` live lookups a run. Never overwrites; safe to run twice. Returns ``filled`` plus how many
    of those came from ``from_albums``, ``from_files`` and ``from_lastfm``."""
    counts = {"filled": 0, "from_albums": 0, "from_files": 0, "from_lastfm": 0}
    try:
        candidates = _empty_owned_artists(db)
        enricher = get_shared_enricher(db) if candidates else None
    except (sqlite3.Error, requests.RequestException, ValueError) as exc:
        logger.warning("Artist genre fill could not start: %s", exc)
        return counts
    budget = FameBudget(GENRE_LOOKUP_BUDGET)
    comp_folder = compilation_artist_folder(db)
    by_source = {SOURCE_ALBUMS: "from_albums", SOURCE_FILES: "from_files", SOURCE_LASTFM: "from_lastfm"}
    for artist in candidates:
        if should_stop is not None and should_stop():
            break
        if is_special_purpose_artist(artist["mbid"], artist["name"], comp_folder):
            continue
        try:
            written, source = _fill_one(db, enricher, artist, budget)
        except (sqlite3.Error, requests.RequestException, ValueError, KeyError, TypeError) as exc:
            logger.warning("Artist genre fill failed for artist %s: %s", artist["id"], exc)
            continue
        counts["filled"] += written
        if written and source:
            counts[by_source[source]] += 1
    return counts


def fill_artist_genres(db: Any, should_stop: Optional[Callable[[], bool]] = None) -> int:
    """``fill_artist_genres_detailed`` reduced to how many artists were filled."""
    return fill_artist_genres_detailed(db, should_stop)["filled"]


def fame_percent(score: float) -> int:
    """A 0.0-1.0 fame score as a whole 0-100 number."""
    return max(0, min(100, round(score * 100)))


def store_fame(db: Any, scores: dict[str, int], rows: list[tuple[str, str]]) -> int:
    """Writes ``scores`` (MBID -> 0-100) onto the artist ids in ``rows``; returns how many rows were written."""
    written = 0
    with db._lock:
        for artist_id, mbid in rows:
            value = scores.get(mbid)
            if value is None:
                continue
            db.conn.execute("UPDATE library_artists SET fame = ? WHERE id = ?", (value, artist_id))
            written += 1
        db.conn.commit()
    return written


def fill_artist_fame(db: Any, should_stop: Optional[Callable[[], bool]] = None) -> int:
    """Stores the 0-100 fame score of every owned artist with an MBID, in batches that share one live-lookup budget.
    Artists unknown to both signals keep NULL. Returns how many artists got a score."""
    try:
        rows = _owned_rows(db)
    except sqlite3.Error as exc:
        logger.warning("Artist fame fill could not start: %s", exc)
        return 0
    budget = FameBudget(FAME_LOOKUP_BUDGET)
    stored = 0
    for start in range(0, len(rows), FAME_BATCH):
        if should_stop is not None and should_stop():
            break
        batch = rows[start : start + FAME_BATCH]
        try:
            found = fame(db, [mbid for _id, mbid in batch], allow_network=budget.remaining > 0, budget=budget)
            stored += store_fame(db, {m: fame_percent(f.score) for m, f in found.items()}, batch)
        except (sqlite3.Error, requests.RequestException, ValueError) as exc:
            logger.warning("Artist fame fill failed for a batch of %d artists: %s", len(batch), exc)
    return stored
