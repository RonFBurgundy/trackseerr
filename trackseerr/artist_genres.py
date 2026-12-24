"""Clean (official MusicBrainz) genres for an artist: library first, then the cached MusicBrainz lookup."""

import logging
import sqlite3
from typing import Any, Callable, Optional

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


def artist_genres(db: Any, name: str, mbid: Optional[str] = None, library_only: bool = False) -> list[str]:
    """Official genre names for an artist, best first: the library row, else MusicBrainz, else ``[]``.

    ``library_only`` skips the MusicBrainz fallback, for request paths that must not make network calls.
    """
    found = _library_genres(db, name, mbid)
    if found or library_only:
        return found
    return _musicbrainz_genres(db, name, mbid)


def artist_type(db: Any, mbid: Optional[str]) -> Optional[str]:
    """Lowercase MusicBrainz artist type (person, group, character ...) from the cached lookup; None when unknown.

    Uses the same cached ``get_artist_details`` call as the genre lookup, so it adds no request for an MBID whose
    genres were (or will be) looked up too. Never called without an MBID."""
    if not mbid:
        return None
    try:
        details = get_shared_enricher(db).get_artist_details(mbid)
    except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
        logger.warning("MusicBrainz artist type lookup failed for '%s': %s", mbid, exc)
        return None
    kind = (details or {}).get("artist_type")
    return str(kind).strip().lower() if kind else None


def memo_artist_genres(
    memo: Optional[dict[str, list[str]]],
    db: Any,
    name: str,
    mbid: Optional[str] = None,
    library_only: bool = False,
    lookup: Optional[Callable[..., list[str]]] = None,
) -> list[str]:
    """``artist_genres`` (or ``lookup``) with a per-build memo (``None`` disables it), keyed by MBID or clean name."""
    fetch = lookup or artist_genres

    def _fetch() -> list[str]:
        return fetch(db, name, mbid, library_only=True) if library_only else fetch(db, name, mbid)

    if memo is None:
        return _fetch()
    key = f"{'L' if library_only else 'M'}:{mbid or clean_library_name(name)}"
    if key not in memo:
        memo[key] = _fetch()
    return memo[key]


def genres_hit(genres: list[str], wanted: set[str], top_n: int = 3) -> bool:
    """True when any of the artist's first ``top_n`` genres is in ``wanted`` (a set of ``genre_key`` names)."""
    return any(genre_key(g) in wanted for g in genres[:top_n])


_FAMILY_TERMS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("punk", ("punk", "hardcore", "emo", "screamo", "oi")),
    ("metal", ("metal", "metalcore", "deathcore", "djent", "grindcore")),
    ("hip hop", ("hip hop", "rap", "trap", "drill", "grime", "boom bap")),
    ("soul", ("r&b", "rnb", "soul", "funk", "neo soul", "motown")),
    (
        "electronic",
        (
            "house", "techno", "trance", "dubstep", "drum and bass", "drum & bass", "jungle", "breakbeat",
            "garage", "electro", "electronic", "edm", "idm", "ambient", "synthwave", "disco", "big beat", "drumstep",
        ),
    ),
    ("jazz", ("jazz", "swing", "bebop")),
    ("blues", ("blues",)),
    ("folk", ("folk", "singer songwriter")),
    ("country", ("country", "americana", "bluegrass")),
    ("reggae", ("reggae", "ska", "dub", "dancehall")),
    ("latin", ("latin", "reggaeton", "salsa", "cumbia")),
    ("classical", ("classical", "baroque", "opera", "orchestral")),
    ("rock", ("rock", "grunge", "shoegaze")),
    ("pop", ("pop",)),
    ("indie", ("indie",)),
)
_FAMILIES: tuple[tuple[str, tuple[str, ...]], ...] = tuple(
    (family, tuple(f" {genre_key(t)} " for t in terms)) for family, terms in _FAMILY_TERMS
)


def genre_family(genre: str) -> Optional[str]:
    """The broad family a genre belongs to ("pop punk" -> "punk"), or None when it matches no family term."""
    padded = f" {genre_key(genre)} "
    if not padded.strip():
        return None
    for family, terms in _FAMILIES:
        if any(term in padded for term in terms):
            return family
    return None
