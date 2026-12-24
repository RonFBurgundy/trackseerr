"""Apple Music's public most-played charts for a country, mapped to MusicBrainz for the Discover "What's hot" rows.

The feed is Apple's keyless marketing-tools RSS JSON. It is its own source: it is not the iTunes search fallback and has
no switch. Charts are cached per country and kind; the slow MusicBrainz mapping only ever runs in a background thread.
"""

from __future__ import annotations

import logging
import re
import threading
from typing import Any, Literal, Optional

import requests

from trackseerr import __version__
from trackseerr.lidarr_release import titles_match
from trackseerr.mb_metadata_store import MbMetadataStore, get_shared_enricher
from trackseerr.storage_common import clean_library_name

logger = logging.getLogger(__name__)

Kind = Literal["albums", "songs"]

FEED_URL = "https://rss.marketingtools.apple.com/api/v2/{country}/music/most-played/{limit}/{kind}.json"
DEFAULT_COUNTRY = "us"
CACHE_TTL_SECONDS = 6 * 3600
NEGATIVE_TTL_SECONDS = 20 * 60
REQUEST_TIMEOUT = 10.0
MB_LOOKUP_BUDGET = 40
FEED_LIMIT_MAX = 100
_COUNTRY_RE = re.compile(r"^[a-z]{2}$")
_CAA_RG_COVER = "https://coverartarchive.org/release-group/{}/front-250"
_CACHE_KIND = "apple_chart"

ROWS: tuple[tuple[str, str, str, Kind], ...] = (
    ("hot", "What's hot", "albums", "albums"),
    ("hot_songs", "Hot songs", "tracks", "songs"),
)

_building: set[tuple[str, str]] = set()
_building_lock = threading.Lock()


def normalize_country(value: Any) -> str:
    """Lowercase ISO-3166 alpha-2 code, or the default (``us``) when ``value`` isn't one."""
    code = str(value or "").strip().lower()
    return code if _COUNTRY_RE.match(code) else DEFAULT_COUNTRY


def country_for_user(db: Any, user_id: str) -> str:
    """The country of the user's saved concert city, else the United States."""
    loc = db.get_concert_location(str(user_id))
    return normalize_country(loc.get("country_code") if isinstance(loc, dict) else None)


def _cache_key(country: str, kind: str) -> str:
    return f"apple_chart:v1:{country}:{kind}"


def _fetch_feed(country: str, kind: str, limit: int) -> Optional[list[dict[str, Any]]]:
    """Apple's chart entries, or None when the feed is unreachable or malformed."""
    url = FEED_URL.format(country=country, kind=kind, limit=max(1, min(int(limit), FEED_LIMIT_MAX)))
    headers = {
        "User-Agent": f"Trackseerr/{__version__} (https://github.com/RonFBurgundy/trackseerr)",
        "Accept": "application/json",
    }
    try:
        resp = requests.get(url, headers=headers, timeout=REQUEST_TIMEOUT)
        resp.raise_for_status()
        results = resp.json()["feed"]["results"]
    except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
        logger.warning("Apple chart %s/%s fetch failed: %s", country, kind, exc)
        return None
    if not isinstance(results, list):
        return None
    return [r for r in results if isinstance(r, dict) and r.get("name") and r.get("artistName")]


def _artwork(entry: dict[str, Any]) -> Optional[str]:
    url = str(entry.get("artworkUrl100") or "").strip()
    return url.replace("100x100bb", "300x300bb") if url else None


def _artist_matches(credit: Any, artist: str) -> bool:
    target = clean_library_name(artist)
    return bool(target) and clean_library_name(str(credit or "")) == target


def _search(enricher: Any, kind: str, artist: str, title: str) -> list[dict[str, Any]]:
    try:
        if kind == "albums":
            found = enricher.search_release_groups(artist, title, limit=5)
        else:
            found = enricher.search_recordings(artist, title, limit=5)
    except (requests.RequestException, ValueError) as exc:
        logger.warning("Apple chart MusicBrainz lookup failed for '%s - %s': %s", artist, title, exc)
        return []
    return [r for r in (found or []) if isinstance(r, dict) and r.get("id")]


def _confident_hit(hits: list[dict[str, Any]], artist: str, title: str) -> Optional[dict[str, Any]]:
    for hit in hits:
        if _artist_matches(hit.get("artist_credit"), artist) and titles_match(hit.get("title"), title):
            return hit
    return None


def _card(kind: Kind, entry: dict[str, Any], hit: Optional[dict[str, Any]]) -> dict[str, Any]:
    artist = str(entry["artistName"]).strip()
    title = str(entry["name"]).strip()
    art = _artwork(entry)
    if kind == "albums":
        card: dict[str, Any] = {"item_type": "album", "title": title, "artist": artist}
        if hit is not None:
            ref = f"musicbrainz:release-group:{hit['id']}"
            card.update(id=ref, album_discovery_id=ref, cover_url=_CAA_RG_COVER.format(hit["id"]))
            ids = hit.get("artist_ids") or []
            if ids and not hit.get("is_various"):
                card["artist_discovery_id"] = f"musicbrainz:artist:{ids[0]}"
        else:
            card["id"] = f"apple:album:{clean_library_name(artist)}:{clean_library_name(title)}"
    else:
        card = {"item_type": "track", "title": title, "artist": artist}
        if hit is not None:
            card["id"] = f"musicbrainz:recording:{hit['id']}"
            groups = [g for g in hit.get("release_groups") or [] if isinstance(g, dict) and g.get("id")]
            if groups:
                ref = f"musicbrainz:release-group:{groups[0]['id']}"
                card.update(album=groups[0].get("title"), album_discovery_id=ref,
                            cover_url=_CAA_RG_COVER.format(groups[0]["id"]))
        else:
            card["id"] = f"apple:song:{clean_library_name(artist)}:{clean_library_name(title)}"
    if art and (hit is None or not card.get("cover_url")):
        card["cover_url"] = art
    if entry.get("releaseDate"):
        card["release_date"] = str(entry["releaseDate"])
    return card


def _build_cards(db: Any, kind: Kind, entries: list[dict[str, Any]], enricher: Any) -> list[dict[str, Any]]:
    cards: list[dict[str, Any]] = []
    seen: set[str] = set()
    lookups = 0
    for entry in entries:
        artist, title = str(entry["artistName"]).strip(), str(entry["name"]).strip()
        hit: Optional[dict[str, Any]] = None
        if lookups < MB_LOOKUP_BUDGET:
            lookups += 1
            hit = _confident_hit(_search(enricher, kind, artist, title), artist, title)
        card = _card(kind, entry, hit)
        if card["id"] in seen:
            continue
        seen.add(card["id"])
        cards.append(card)
    return cards


def cached_chart(db: Any, country: str, kind: Kind) -> Optional[list[dict[str, Any]]]:
    """The cached chart cards (possibly an empty negative entry), or None when nothing is cached."""
    hit, payload = MbMetadataStore(db).get(_cache_key(normalize_country(country), kind))
    return payload if hit and isinstance(payload, list) else None


def chart(
    db: Any, country: str, kind: Kind, limit: int = 50, *, enricher: Any = None
) -> list[dict[str, Any]]:
    """Cards for Apple's most-played ``kind`` chart in ``country``, cached 6 h (20 min after a failure).

    Slow: may make up to ``MB_LOOKUP_BUDGET`` MusicBrainz searches. Request paths use :func:`cached_chart` instead.
    """
    code = normalize_country(country)
    cached = cached_chart(db, code, kind)
    if cached is not None:
        return cached
    store = MbMetadataStore(db)
    key = _cache_key(code, kind)
    entries = _fetch_feed(code, kind, limit)
    if not entries:
        store.put(key, _CACHE_KIND, [], NEGATIVE_TTL_SECONDS)
        return []
    cards = _build_cards(db, kind, entries[:limit], enricher or get_shared_enricher(db))
    store.put(key, _CACHE_KIND, cards, CACHE_TTL_SECONDS)
    return cards


def _run_build(db: Any, country: str, kind: Kind) -> None:
    try:
        chart(db, country, kind)
    except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
        logger.warning("Apple chart %s/%s build failed: %s", country, kind, exc)
    finally:
        with _building_lock:
            _building.discard((country, kind))


def _warm(db: Any, country: str, kind: Kind) -> None:
    with _building_lock:
        if (country, kind) in _building:
            return
        _building.add((country, kind))
    thread = threading.Thread(target=_run_build, args=(db, country, kind), name="apple-charts", daemon=True)
    try:
        thread.start()
    except RuntimeError as exc:
        logger.warning("Failed to start Apple charts thread: %s", exc)
        with _building_lock:
            _building.discard((country, kind))


def rows_for_user(db: Any, user_id: str) -> list[dict[str, Any]]:
    """The What's hot rows for the user's country from cache; uncached charts are built in the background."""
    country = country_for_user(db, user_id)
    rows: list[dict[str, Any]] = []
    for key, title, row_kind, kind in ROWS:
        items = cached_chart(db, country, kind)
        if items is None:
            _warm(db, country, kind)
        elif items:
            rows.append({"key": key, "title": title, "kind": row_kind, "items": [dict(i) for i in items]})
    return rows
