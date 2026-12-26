"""Fills owned artists' empty genres from cached MusicBrainz details and stores their fame (popularity) score."""

import logging
import sqlite3
from typing import Any, Callable, Optional

import requests

from trackseerr.artist_fame import FameBudget, fame
from trackseerr.mb_metadata_store import get_shared_enricher
from trackseerr.tag_options import clean_genres

logger = logging.getLogger(__name__)

MAX_GENRES = 5
FAME_BATCH = 50
FAME_LOOKUP_BUDGET = 200  # uncached MusicBrainz artist lookups per fame run; the cache covers the rest over later runs

_OWNED = (
    "EXISTS (SELECT 1 FROM library_tracks t WHERE t.artist_id = a.id AND +t.has_file = 1)"
    " AND a.mbid IS NOT NULL AND TRIM(a.mbid) != ''"
)


def _owned_rows(db: Any, extra: str = "") -> list[tuple[str, str]]:
    """``(artist id, mbid)`` of owned artists that have an MBID, optionally narrowed by ``extra`` SQL."""
    with db._lock:
        rows = db.conn.execute(f"SELECT a.id, a.mbid FROM library_artists a WHERE {_OWNED}{extra}").fetchall()
    return [(str(r[0]), str(r[1]).strip()) for r in rows]


def _cached_genres(enricher: Any, mbid: str) -> list[str]:
    """Official genres from the cached MusicBrainz artist details (no request); empty on a cache miss."""
    store = getattr(enricher, "_store", None)
    clean = store.resolve_redirect(mbid) if store is not None else mbid
    hit, details = enricher._lookup(f"artist_details:v4:{clean.lower()}")
    if not hit or not isinstance(details, dict):
        return []
    return clean_genres(details.get("genres"), limit=MAX_GENRES)


def fill_artist_genres(db: Any, should_stop: Optional[Callable[[], bool]] = None) -> int:
    """Writes up to five cached MusicBrainz genres onto owned artists whose genres are empty. Never overwrites;
    safe to run twice. Returns how many artists were filled."""
    try:
        candidates = _owned_rows(db, " AND TRIM(COALESCE(a.genres, '')) = ''")
        enricher = get_shared_enricher(db) if candidates else None
    except (sqlite3.Error, requests.RequestException, ValueError) as exc:
        logger.warning("Artist genre fill could not start: %s", exc)
        return 0
    filled = 0
    for artist_id, mbid in candidates:
        if should_stop is not None and should_stop():
            break
        try:
            genres = _cached_genres(enricher, mbid)
            if not genres:
                continue
            with db._lock:
                cur = db.conn.execute(
                    "UPDATE library_artists SET genres = ?, updated_at = CURRENT_TIMESTAMP "
                    "WHERE id = ? AND TRIM(COALESCE(genres, '')) = ''",
                    (", ".join(genres), artist_id),
                )
                db.conn.commit()
            filled += cur.rowcount
        except (sqlite3.Error, ValueError, KeyError, TypeError) as exc:
            logger.warning("Artist genre fill failed for artist %s: %s", artist_id, exc)
    return filled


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
