"""Discover search that leads with MusicBrainz and blends Deezer/iTunes in only when MusicBrainz is weak.

MusicBrainz answers artist and album searches (fuzzy, so typos still land); its cards carry ``musicbrainz:`` ids,
Cover Art Archive covers and (cache-only) Wikimedia Commons artist photos. When the best MusicBrainz hit scores
under ``WEAK_SCORE`` or fewer than ``MIN_RESULTS`` come back, the caller also runs the Deezer/iTunes search and the
two lists are merged by one score. Song searches work the same way over MusicBrainz recordings (the track half of
``all`` too); Deezer/iTunes tracks blend in when MusicBrainz is weak, and they are the ones carrying previews.
"""

from __future__ import annotations

import concurrent.futures
import contextvars
import logging
import re
import sqlite3
from typing import Any, Optional

import requests

from trackseerr.album_years import normalize_release_date
from trackseerr.artist_fame import fame
from trackseerr.artist_photos import artist_photo
from trackseerr.artist_popularity import _cache_key as _popularity_key
from trackseerr.clients.mbid_enricher import interactive_mb
from trackseerr.lidarr_release import norm_title, titles_match
from trackseerr.mb_metadata_store import MbMetadataStore, get_shared_enricher
from trackseerr.models import DiscoveryItem
from trackseerr.storage_common import clean_library_name

logger = logging.getLogger(__name__)

WEAK_SCORE = 85
MIN_RESULTS = 3
SPLIT_ARTIST_SCORE = 90
MB_BUDGET_WITH_FALLBACK = 2.0  # seconds to wait for MusicBrainz when Deezer/iTunes can answer instead
MB_BUDGET_MB_ONLY = 6.0  # seconds to wait when MusicBrainz is the only source left
MAX_SPLIT_WORDS = 4
FAME_BONUS = 10.0
EXACT_BONUS = 15.0
LEGACY_TOP_SCORE = 80.0
LEGACY_STEP = 3.0
_CAA_RG = "https://coverartarchive.org/release-group"
_ARTIST_PREFIX = "musicbrainz:artist:"
_MB_TYPES = ("artist", "album", "track", "all")


def uses_musicbrainz(item_type: str) -> bool:
    """True for the search kinds MusicBrainz answers (artist, album, track and the combined ``all``)."""
    return item_type in _MB_TYPES


def dedupe_key(item: dict[str, Any]) -> tuple[str, str, str]:
    """Same artist + title (normalised) of the same kind is one card whichever source it came from."""
    title = item.get("title") or ""
    return (
        str(item.get("item_type") or ""),
        clean_library_name(str(item.get("artist") or "")),
        norm_title(title) or str(title).lower(),
    )


def _cached_fame(db: Any, mbids: list[str]) -> dict[str, float]:
    """Fame score per artist MBID from caches only (never a network call while the user waits)."""
    wanted = list(dict.fromkeys(m for m in mbids if m))
    if not wanted:
        return {}
    try:
        store = MbMetadataStore(db)
        users: dict[str, int] = {}
        for mbid in wanted:
            hit, cached = store.get(_popularity_key(mbid))
            if hit and isinstance(cached, int):
                users[mbid] = cached
        return {m: f.score for m, f in fame(db, wanted, users, allow_network=False).items()}
    except sqlite3.Error as exc:
        logger.warning("discover search: fame cache unreadable, ranking without it: %s", exc)
        return {}


def _artist_card(hit: dict[str, Any], db: Any, photos: bool = True) -> dict[str, Any]:
    ref = f"{_ARTIST_PREFIX}{hit['id']}"
    photo = artist_photo(db, hit["id"], allow_network=False) if photos else None
    return DiscoveryItem(
        id=ref, item_type="artist", title=hit["name"], artist=hit["name"], cover_url=photo, artist_discovery_id=ref
    ).to_dict()


def _album_card(hit: dict[str, Any]) -> dict[str, Any]:
    artist_ids = hit.get("artist_ids") or []
    title = str(hit.get("title") or "").strip()
    return DiscoveryItem(
        id=f"musicbrainz:release-group:{hit['id']}",
        item_type="album",
        title=title,
        artist=str(hit.get("artist_credit") or "").strip() or "Unknown Artist",
        album=title,
        cover_url=f"{_CAA_RG}/{hit['id']}/front-250",
        release_date=normalize_release_date(hit.get("first_release_date")),
        artist_discovery_id=f"{_ARTIST_PREFIX}{artist_ids[0]}" if artist_ids else None,
    ).to_dict()


def _track_card(hit: dict[str, Any]) -> dict[str, Any]:
    artist_ids = hit.get("artist_ids") or []
    groups = [g for g in hit.get("release_groups") or [] if isinstance(g, dict) and g.get("id")]
    first = groups[0] if groups else None
    ref = f"musicbrainz:release-group:{first['id']}" if first else None
    return DiscoveryItem(
        id=f"musicbrainz:recording:{hit['id']}",
        item_type="track",
        title=str(hit.get("title") or "").strip(),
        artist=str(hit.get("artist_credit") or "").strip() or "Unknown Artist",
        album=(str(first.get("title") or "").strip() or None) if first else None,
        cover_url=f"{_CAA_RG}/{first['id']}/front-250" if first else None,
        artist_discovery_id=f"{_ARTIST_PREFIX}{artist_ids[0]}" if artist_ids else None,
        album_discovery_id=ref,
    ).to_dict()


def exact_bonus(item: dict[str, Any], query: str) -> float:
    """Boost for a card whose title/artist is the query itself (or "artist title" for an album)."""
    want = clean_library_name(query)
    if not want:
        return 0.0
    if item.get("item_type") == "artist":
        return EXACT_BONUS if clean_library_name(str(item.get("title") or "")) == want else 0.0
    title = item.get("title") or ""
    artist = str(item.get("artist") or "")
    if titles_match(title, query):
        return EXACT_BONUS
    combined = clean_library_name(f"{artist} {title}")
    return EXACT_BONUS if combined and combined == want else 0.0


def _in_context(fn: Any, *args: Any) -> Any:
    return contextvars.copy_context().run(fn, *args)


def _split_candidates(enricher: Any, words: list[str]) -> list[tuple[str, str]]:
    """``(artist name, rest of query)`` pairs, longest artist prefix first, for prefixes that resolve at >= 90."""
    prefixes = [(" ".join(words[:k]), " ".join(words[k:])) for k in range(min(len(words) - 1, MAX_SPLIT_WORDS), 0, -1)]
    if not prefixes:
        return []
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(prefixes)) as pool:
        futures = [pool.submit(_in_context, enricher.search_artists, p[0], 3) for p in prefixes]
        answers = [f.result() for f in futures]
    out: list[tuple[str, str]] = []
    for (_prefix, rest), hits in zip(prefixes, answers):
        top = hits[0] if hits else None
        if top and top["score"] >= SPLIT_ARTIST_SCORE:
            out.append((top["name"], rest))
    return out[:1]


def _text_hits(enricher: Any, query: str, search: Any) -> Optional[list[dict[str, Any]]]:
    """Hits for a free-text "artist title" query via ``search(title, artist, limit, any_field)``.

    Cheap path first: split "artist title" and search that artist's items. The slower free-text query (any field,
    fuzzy) only runs when the split did not produce a hit scoring at least ``SPLIT_ARTIST_SCORE``. None when
    MusicBrainz answered neither query."""
    words = re.findall(r"\S+", query)
    hits: dict[str, dict[str, Any]] = {}
    answered = False
    for artist, title in _split_candidates(enricher, words):
        found = search(title, artist, 25, False)
        answered = answered or found is not None
        for hit in found or []:
            hits[hit["id"]] = hit
    if any(h["score"] >= SPLIT_ARTIST_SCORE for h in hits.values()):
        return list(hits.values())
    plain = search(query, None, 25, True)
    if plain is None and not answered:
        return None
    for hit in plain or []:
        # Same item from both queries: keep the stronger score.
        if hit["id"] not in hits or hit["score"] > hits[hit["id"]]["score"]:
            hits[hit["id"]] = hit
    return list(hits.values())


def _album_hits(enricher: Any, query: str) -> Optional[list[dict[str, Any]]]:
    """Release-group hits for a free-text album query."""

    def search(title: str, artist: Optional[str], limit: int, any_field: bool) -> Optional[list[dict[str, Any]]]:
        if any_field:
            return enricher.search_release_groups_text(title, artist, limit, True)
        return enricher.search_release_groups_text(title, artist, limit)

    return _text_hits(enricher, query, search)


def _track_hits(enricher: Any, query: str) -> Optional[list[dict[str, Any]]]:
    """Recording hits for a free-text song query ("title" or "artist title")."""

    def search(title: str, artist: Optional[str], limit: int, _any_field: bool) -> Optional[list[dict[str, Any]]]:
        return enricher.search_recordings_text(title, artist, limit)

    return _text_hits(enricher, query, search)


def _fame_bonus(db: Any, hits: list[dict[str, Any]], kind: str) -> dict[str, float]:
    mbids = [h["id"] for h in hits] if kind == "artist" else [(h.get("artist_ids") or [""])[0] for h in hits]
    return {m: f * FAME_BONUS for m, f in _cached_fame(db, mbids).items()}


def musicbrainz_results(client: Any, query: str, kind: str, limit: int) -> Optional[tuple[list[tuple[float, dict]], int]]:
    """Scored MusicBrainz cards ``[(score, card)]`` and the best raw MusicBrainz score; None when it did not answer."""
    db = client._store.db
    enricher = get_shared_enricher(db)
    try:
        with interactive_mb():
            if kind == "artist":
                hits = enricher.search_artists(query, 25)
            else:
                hits = _track_hits(enricher, query) if kind == "track" else _album_hits(enricher, query)
    except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
        logger.warning("Discover MusicBrainz search failed for %r: %s", query, exc)
        return None
    if hits is None:
        return None
    bonus = _fame_bonus(db, hits, kind)
    scored: list[tuple[float, dict[str, Any]]] = []
    for hit in hits:
        card = _artist_card(hit, db) if kind == "artist" else (_track_card(hit) if kind == "track" else _album_card(hit))
        mbid = hit["id"] if kind == "artist" else (hit.get("artist_ids") or [""])[0]
        scored.append((hit["score"] + bonus.get(mbid, 0.0) + exact_bonus(card, query), card))
    best = max((h["score"] for h in hits), default=0)
    return scored, best


def is_weak(count: int, best_score: int) -> bool:
    """True when MusicBrainz alone is not enough: a top hit under 85 or fewer than three results."""
    return best_score < WEAK_SCORE or count < MIN_RESULTS


def score_legacy(items: list[dict[str, Any]], query: str) -> list[tuple[float, dict[str, Any]]]:
    """Deezer/iTunes cards on the same scale as MusicBrainz: provider order first, then the exact-match boost."""
    return [
        (max(20.0, LEGACY_TOP_SCORE - LEGACY_STEP * i) + exact_bonus(it, query), it) for i, it in enumerate(items)
    ]


def merge(
    mb_scored: list[tuple[float, dict[str, Any]]], other: list[tuple[float, dict[str, Any]]], limit: int
) -> list[dict[str, Any]]:
    """Best score first, one card per artist+title; a MusicBrainz card always beats its Deezer/iTunes twin."""
    chosen: dict[tuple[str, str, str], tuple[float, int, dict[str, Any]]] = {}
    for order, (score, card) in enumerate([*mb_scored, *other]):
        key = dedupe_key(card)
        prior = chosen.get(key)
        if prior is None:
            chosen[key] = (score, order, card)
        elif score > prior[0]:
            chosen[key] = (score, prior[1], prior[2])
    ranked = sorted(chosen.values(), key=lambda row: (-row[0], row[1]))
    return [card for _score, _order, card in ranked[:limit]]
