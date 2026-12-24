"""Per-user ranking and filler filtering for the Trending and New releases rows (cache-only, no network).

ListenBrainz charts skew toward European/electronic/indie listeners and fresh releases include many 0-listen
filler records. Everything here reads caches and the local library, so it is safe in request paths.

* Personal order: artists in the library or the user's favourites first, then items whose genres sit next to the
  user's top taste genres, then the rest in source order (ListenBrainz rank / listen count), never by fame.
* Per-artist cap: at most ``MAX_PER_ARTIST`` items per artist in a shaped row (the community skews to a few acts).
* New releases filter: drop coverless and obscure zero-listen filler unless it is by an owned artist or matches the
  user's genres, plus "Various Artists" and other compilations unless owned; relax to the most listened releases if fewer than ``MIN_ROWS`` survive.
* Cover fallback: Deezer album cover for items without a Cover Art Archive image, only while Deezer is on.
"""

from __future__ import annotations

import logging
import sqlite3
from typing import Any, Optional

from trackseerr.artist_fame import fame
from trackseerr.artist_genres import genres_adjacent, memo_artist_genres
from trackseerr.artist_popularity import _cache_key as _popularity_key
from trackseerr.mb_metadata_store import MbMetadataStore
from trackseerr.storage_common import clean_library_name

logger = logging.getLogger(__name__)

MIN_ROWS = 12
FAME_FLOOR = 0.25
COVER_BUDGET = 10
MAX_PER_ARTIST = 2
ROW_SIZE = 50
_TOP_GENRES = 5
_PRIVATE_PREFIX = "_lb_"
_ARTIST_REF = "musicbrainz:artist:"
_VARIOUS = {clean_library_name("Various Artists"), clean_library_name("Various")} - {""}


def _artist_mbid(item: dict[str, Any]) -> Optional[str]:
    ref = str(item.get("artist_discovery_id") or "")
    return ref[len(_ARTIST_REF):] or None if ref.startswith(_ARTIST_REF) else None


def _owned_names(db: Any, user_id: Optional[str]) -> set[str]:
    """Clean names of library artists and (when a user is given) that user's favourite artists."""
    names: set[str] = set()
    try:
        names.update(clean_library_name(n) for _id, n in db.list_library_artist_names())
        if user_id:
            names.update(clean_library_name(str(f.get("name") or "")) for f in db.list_favorite_artists(user_id))
    except sqlite3.Error as exc:
        logger.warning("chart_personal: could not read library or favourites: %s", exc)
    names.discard("")
    return names - _VARIOUS  # the compilations pseudo-artist is never an artist the user owns or follows


def _top_genres(db: Any, user_id: Optional[str]) -> list[str]:
    if not user_id:
        return []
    from trackseerr.taste_profile import build_taste_profile

    try:
        profile = build_taste_profile(db, user_id, library_genres_only=True)
    except sqlite3.Error as exc:
        logger.warning("chart_personal: could not build the taste profile: %s", exc)
        return []
    return [g for g, _w in profile.genres[:_TOP_GENRES]]


def _cached_fame(db: Any, items: list[dict[str, Any]]) -> dict[str, float]:
    """Fame score by artist MBID from caches only (listener counts and Wikidata sitelinks already stored)."""
    mbids = list(dict.fromkeys(m for m in (_artist_mbid(i) for i in items) if m))
    if not mbids:
        return {}
    try:
        store = MbMetadataStore(db)
        users: dict[str, int] = {}
        for mbid in mbids:
            hit, cached = store.get(_popularity_key(mbid))
            if hit and isinstance(cached, int):
                users[mbid] = cached
        return {m: f.score for m, f in fame(db, mbids, users, allow_network=False).items()}
    except sqlite3.Error as exc:
        logger.warning("chart_personal: fame cache unreadable, ranking without it: %s", exc)
        return {}


class _Ctx:
    def __init__(self, db: Any, user_id: Optional[str], items: list[dict[str, Any]]) -> None:
        self.db = db
        self.owned = _owned_names(db, user_id)
        self.genres = _top_genres(db, user_id)
        self.fame = _cached_fame(db, items)
        self.memo: dict[str, list[str]] = {}

    def is_owned(self, item: dict[str, Any]) -> bool:
        name = clean_library_name(str(item.get("artist") or ""))
        return name not in _VARIOUS and name in self.owned

    def fame_of(self, item: dict[str, Any]) -> float:
        mbid = _artist_mbid(item)
        return self.fame.get(mbid, 0.0) if mbid else 0.0

    def genre_match(self, item: dict[str, Any]) -> bool:
        if not self.genres:
            return False
        tags = [str(t) for t in item.get("_lb_tags") or []]
        if not tags:
            tags = memo_artist_genres(
                self.memo, self.db, str(item.get("artist") or ""), _artist_mbid(item), library_only=True
            )
        return bool(tags) and genres_adjacent(tags, self.genres)


def _strip(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{k: v for k, v in it.items() if not k.startswith(_PRIVATE_PREFIX)} for it in items]


def _rank(items: list[dict[str, Any]], ctx: _Ctx, *, release_type_first: bool) -> list[dict[str, Any]]:
    def key(pair: tuple[int, dict[str, Any]]) -> tuple[Any, ...]:
        idx, it = pair
        if ctx.is_owned(it):
            tier = 0
        elif ctx.genre_match(it):
            tier = 1
        else:
            tier = 2
        kind = 0 if (not release_type_first or it.get("_lb_type") in ("Album", "EP")) else 1
        # Every tier keeps the source order; fame is only used as the new-release filter floor.
        return (tier, kind, idx)

    return [it for _i, it in sorted(enumerate(items), key=key)]


def _is_compilation(item: dict[str, Any]) -> bool:
    if clean_library_name(str(item.get("artist") or "")) in _VARIOUS:
        return True
    secondary = item.get("_lb_secondary") or []
    return any(str(t).casefold() == "compilation" for t in secondary)


def _keep_release(item: dict[str, Any], ctx: _Ctx) -> bool:
    if "_lb_listens" not in item:
        return True  # not a ListenBrainz card (Deezer/iTunes fallback): nothing to judge it by
    if ctx.is_owned(item):
        return True
    if _is_compilation(item):
        return False
    if item.get("_lb_nocover"):
        return False
    if int(item.get("_lb_listens") or 0) == 0 and ctx.fame_of(item) < FAME_FLOOR:
        return ctx.genre_match(item)
    return True


def _filter_releases(items: list[dict[str, Any]], ctx: _Ctx) -> list[dict[str, Any]]:
    kept = [it for it in items if _keep_release(it, ctx)]
    if len(kept) >= MIN_ROWS:
        return kept
    kept_ids = {id(it) for it in kept}
    dropped = [it for it in items if id(it) not in kept_ids and not _is_compilation(it)]
    dropped.sort(key=lambda it: -int(it.get("_lb_listens") or 0))
    return kept + dropped[: MIN_ROWS - len(kept)]


def _cap_per_artist(items: list[dict[str, Any]], cap: int = MAX_PER_ARTIST) -> list[dict[str, Any]]:
    """Keep at most ``cap`` items per clean artist name, preserving order."""
    seen: dict[str, int] = {}
    out: list[dict[str, Any]] = []
    for it in items:
        name = clean_library_name(str(it.get("artist") or ""))
        if name:
            if seen.get(name, 0) >= cap:
                continue
            seen[name] = seen.get(name, 0) + 1
        out.append(it)
    return out


def shape_chart(
    db: Any,
    discovery: Any,
    key: str,
    items: list[dict[str, Any]],
    user_id: Optional[str] = None,
    *,
    personal: bool = True,
    limit: int = ROW_SIZE,
) -> list[dict[str, Any]]:
    """Filter (new releases), re-rank (when ``personal``) and cover-fill a chart; private hints are removed."""
    if not items:
        return items
    ctx = _Ctx(db, user_id if personal else None, items)
    shaped = list(items)
    if key == "new_releases":
        shaped = _filter_releases(shaped, ctx)
    if personal and user_id:
        shaped = _rank(shaped, ctx, release_type_first=key == "new_releases")
    shaped = _cap_per_artist(shaped)[:limit]
    return _strip(fill_covers(discovery, shaped))


def fill_covers(discovery: Any, items: list[dict[str, Any]], budget: int = COVER_BUDGET) -> list[dict[str, Any]]:
    """Fill in cached Deezer covers (Deezer on only); uncached ones are queued for a background warmer.

    Request-path safe: reads the persistent cache only and never calls Deezer itself, so a miss shows
    its placeholder this time and the cover on the next feed load.
    """
    reader = getattr(discovery, "cached_deezer_cover", None)
    if reader is None:
        return items
    out: list[dict[str, Any]] = []
    misses: list[tuple[str, str]] = []
    for it in items:
        if (not it.get("cover_url") or it.get("_lb_nocover")) and it.get("artist"):
            artist, title = str(it["artist"]), str(it.get("album") or it.get("title") or "")
            res = reader(artist, title)
            known, cover = res if isinstance(res, tuple) and len(res) == 2 else (True, None)
            if isinstance(cover, str) and cover:
                it = {**it, "cover_url": cover}
            elif not known and len(misses) < budget:
                misses.append((artist, title))
        out.append(it)
    warm = getattr(discovery, "warm_deezer_covers", None)
    if misses and warm is not None:
        warm(misses, budget)
    return out
