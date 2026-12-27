"""Clean (official MusicBrainz) genres for an artist: library first, then the cached MusicBrainz lookup."""

import json
import logging
import sqlite3
import threading
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

import requests

from trackseerr.clients.mbid_enricher import ARTIST_DETAILS_KEY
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


def artist_type(db: Any, mbid: Optional[str], cache_only: bool = False) -> Optional[str]:
    """Lowercase MusicBrainz artist type (person, group, character ...) from the cached lookup; None when unknown.

    Uses the same cached ``get_artist_details`` call as the genre lookup, so it adds no request for an MBID whose
    genres were (or will be) looked up too. Never called without an MBID. ``cache_only`` reads only the cached details (no request) and returns None on a miss."""
    if not mbid:
        return None
    try:
        enricher = get_shared_enricher(db)
        if cache_only:
            clean = str(mbid).strip()
            store = getattr(enricher, "_store", None)
            if store is not None:
                clean = store.resolve_redirect(clean)
            hit, details = enricher._lookup(f"{ARTIST_DETAILS_KEY}{clean.lower()}")
            if not hit:
                return None
        else:
            details = enricher.get_artist_details(mbid)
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


_GRAPH_PATH = Path(__file__).parent / "data" / "genre_graph.json"
_BROAD_ROOT_CHILDREN = 40  # a genre with more children than this is a root ("rock"), not a sibling connector
_graph_lock = threading.Lock()
_parents: Optional[dict[str, frozenset[str]]] = None
_children: dict[str, frozenset[str]] = {}
_neighbour_cache: dict[str, frozenset[str]] = {}


def _load_graph() -> dict[str, frozenset[str]]:
    """The parent map from ``data/genre_graph.json`` (genre_key -> parent genre_keys), read once."""
    global _parents
    with _graph_lock:
        if _parents is None:
            try:
                raw = json.loads(_GRAPH_PATH.read_text(encoding="utf-8")).get("parents", {})
                _set_graph({genre_key(k): [genre_key(p) for p in v] for k, v in raw.items()})
            except (OSError, ValueError, AttributeError) as exc:
                logger.warning("genre graph unavailable (%s): %s", _GRAPH_PATH, exc)
                _set_graph({})
        return _parents or {}


def _set_graph(parents: dict[str, list[str]]) -> None:
    """Install a parent map and derive the child index (callers hold the lock or are tests)."""
    global _parents, _children
    kids: dict[str, set[str]] = {}
    for child, ps in parents.items():
        for parent in ps:
            kids.setdefault(parent, set()).add(child)
    _parents = {k: frozenset(v) for k, v in parents.items()}
    _children = {k: frozenset(v) for k, v in kids.items()}
    _neighbour_cache.clear()


def _ancestors(key: str, parents: dict[str, frozenset[str]]) -> set[str]:
    seen: set[str] = set()
    stack = list(parents.get(key, ()))
    while stack:
        cur = stack.pop()
        if cur not in seen:
            seen.add(cur)
            stack.extend(parents.get(cur, ()))
    return seen


def genre_neighbours(genre: str) -> frozenset[str]:
    """Genre keys adjacent to ``genre``: parents, grandparents, children and siblings (same parent).

    Very broad roots (more than 40 children, e.g. "rock") still count as a parent but are never a
    sibling connector, so "everything under rock" is not adjacent. The genre itself is excluded.
    """
    key = genre_key(genre)
    if not key:
        return frozenset()
    parents = _load_graph()
    cached = _neighbour_cache.get(key)
    if cached is not None:
        return cached
    direct = parents.get(key, frozenset())
    found: set[str] = set(_ancestors(key, parents))
    found |= _children.get(key, frozenset())
    for parent in direct:
        kids = _children.get(parent, frozenset())
        if len(kids) <= _BROAD_ROOT_CHILDREN:
            found |= kids
    found.discard(key)
    result = frozenset(found)
    _neighbour_cache[key] = result
    return result


def known_genres(names: Sequence[str]) -> list[str]:
    """The genres from ``names`` that exist in the genre graph (as a genre or a parent), lower-cased and trimmed
    with inner whitespace collapsed and hyphens/accents kept, deduplicated by ``genre_key`` (first spelling seen),
    in input order."""
    _load_graph()
    parents, kids = _parents or {}, _children
    out: list[str] = []
    seen: set[str] = set()
    for name in names:
        key = genre_key(name)
        if key and (key in parents or key in kids) and key not in seen:
            seen.add(key)
            out.append(" ".join(name.strip().lower().split()))
    return out


STORED_GENRES = 5


def genres_to_store(details: Optional[dict[str, Any]], current: Optional[str] = None) -> list[str]:
    """The genres to write onto an artist from its MusicBrainz details: the top five official genres by votes, else
    the top five known-genre tags, else the artist's ``current`` comma-separated genres filtered to known genres (top
    five, order kept), else ``[]`` (callers then leave the stored field as it is)."""
    if isinstance(details, dict):
        official = clean_genres(details.get("official_genres"), limit=STORED_GENRES)
        if official:
            return official
        tagged = known_genres(details.get("tag_genres") or [])[:STORED_GENRES]
        if tagged:
            return tagged
    if current:
        names = [part.strip() for part in str(current).split(",") if part.strip()]
        return known_genres(names)[:STORED_GENRES]
    return []


def genres_text_to_store(details: Optional[dict[str, Any]], current: Optional[str] = None) -> Optional[str]:
    """``genres_to_store`` as the comma-joined text kept in ``library_artists.genres``; None when there is nothing."""
    found = genres_to_store(details, current)
    return ", ".join(found) if found else None


def genres_adjacent(a_genres: Sequence[str], b_genres: Sequence[str]) -> bool:
    """True when the two genre lists share an exact genre, a family, or a graph neighbour."""
    a_keys = {genre_key(g) for g in a_genres} - {""}
    b_keys = {genre_key(g) for g in b_genres} - {""}
    if a_keys & b_keys:
        return True
    a_fams = {f for k in a_keys if (f := genre_family(k))}
    if a_fams & {f for k in b_keys if (f := genre_family(k))}:
        return True
    return any(genre_neighbours(k) & b_keys for k in a_keys)
