"""Clean (official MusicBrainz) genres for an artist: library first, then the cached MusicBrainz lookup."""

import logging
import sqlite3
from typing import Any, Optional

import requests

from trackseerr.mb_metadata_store import get_shared_enricher
from trackseerr.storage_common import clean_library_name
from trackseerr.tag_options import clean_genres
from trackseerr.text_fold import genre_key

logger = logging.getLogger(__name__)


def _library_genres(db: Any, name: str, mbid: Optional[str]) -> list[str]:
    """Clean genres stored on the native library artist row (matched by clean name, then MBID)."""
    clauses: list[tuple[str, str]] = []
    clean = clean_library_name(name)
    if clean:
        clauses.append(("clean_name = ?", clean))
    if mbid:
        clauses.append(("mbid = ?", mbid))
    for where, value in clauses:
        try:
            with db._lock:
                rows = db.conn.execute(f"SELECT genres FROM library_artists WHERE {where}", (value,)).fetchall()
        except sqlite3.Error as exc:
            logger.warning("Library genre lookup failed for '%s': %s", name, exc)
            return []
        for row in rows:
            found = clean_genres(row[0])
            if found:
                return found
    return []


def _musicbrainz_genres(db: Any, name: str, mbid: Optional[str]) -> list[str]:
    """Clean genres from the cached MusicBrainz artist lookup; empty when it cannot be reached."""
    try:
        enricher = get_shared_enricher(db)
        if not mbid:
            ok, mbid = enricher.resolve_artist_mbid(name)
            if not ok or not mbid:
                return []
        details = enricher.get_artist_details(mbid)
        return clean_genres((details or {}).get("genres"))
    except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
        logger.warning("MusicBrainz genre lookup failed for '%s': %s", name, exc)
        return []


def artist_genres(db: Any, name: str, mbid: Optional[str] = None) -> list[str]:
    """Official genre names for an artist, best first: the library row, else MusicBrainz, else ``[]``."""
    return _library_genres(db, name, mbid) or _musicbrainz_genres(db, name, mbid)


def genres_hit(genres: list[str], wanted: set[str], top_n: int = 3) -> bool:
    """True when any of the artist's first ``top_n`` genres is in ``wanted`` (a set of ``genre_key`` names)."""
    return any(genre_key(g) in wanted for g in genres[:top_n])
