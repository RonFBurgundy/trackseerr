"""Hidden gems engine: artists next to the user's own lesser-known favourites that they have never come across.

Seeds are the least-listened-to half of the user's own artists, picks are re-weighted so that overlap through small
artists counts for more than overlap through famous ones, and every pick passes a quality floor and a "never heard"
filter. Candidates come out in the dict shape ``for_me._scored_rels`` produces, so ``for_me`` renders them as cards.
"""

from __future__ import annotations

import logging
import math
import statistics
from typing import Any, Optional

import requests

from trackseerr import recommend
from trackseerr.artist_popularity import listener_counts
from trackseerr.discovery_feedback import FeedbackView
from trackseerr.for_me import _RELATED_FETCH_LIMIT, _RowCtx, _library_clean_names
from trackseerr.similar_artists import _cached_mbid
from trackseerr.storage_common import clean_library_name
from trackseerr.taste_profile import TasteProfile

logger = logging.getLogger(__name__)

GEMS_MAX_LISTENERS = 25_000  # ListenBrainz total_user_count; Radiohead is about 461k
GEMS_RELAXED_MAX_LISTENERS = 60_000
GEMS_MIN_ITEMS = 6
MAX_NICHE_SEEDS = 15
MIN_NICHE_SEEDS = 4
SHOWN_REST_AFTER = 3
LISTEN_HISTORY_LIMIT = 500
DISCOGRAPHY_FETCH_BUDGET = 10  # uncached discography lookups (MusicBrainz requests) one build may make
_ENGAGED_EVENTS = ("opened", "requested", "more")
_FLOOR_RELEASE_TYPES = frozenset({"album", "ep"})
_FALLBACK_LISTENERS = 1000


def _idf(users: float) -> float:
    return 1.0 / math.log10(users + 10)


def _own_artists(db: Any, user_id: str, profile: TasteProfile) -> list[tuple[str, float]]:
    """The user's profile artists plus favourites (at the mean profile weight), first display name per clean name wins."""
    weights = [w for _n, w in profile.artists]
    default = sum(weights) / len(weights) if weights else 1.0
    out: list[tuple[str, float]] = []
    seen: set[str] = set()
    for name, weight in [*profile.artists, *((n, default) for n in db.favorite_artist_names(user_id))]:
        clean = clean_library_name(name)
        if clean and clean not in seen:
            seen.add(clean)
            out.append((name, weight))
    return out


def niche_seeds(
    db: Any, own: list[tuple[str, float]], profile: TasteProfile
) -> tuple[list[tuple[str, float]], dict[str, int]]:
    """``(seeds, listeners by clean name)``: the least-listened-to half of ``own`` (max 15), else the whole profile."""
    mbids = {name: _cached_mbid(db, name, None) for name, _w in own}
    counts = listener_counts(db, [m for m in mbids.values() if m])
    users = {
        clean_library_name(name): counts[mbid]
        for name, mbid in mbids.items()
        if mbid and mbid in counts and clean_library_name(name)
    }
    known = sorted((t for t in own if clean_library_name(t[0]) in users), key=lambda t: (users[clean_library_name(t[0])], t[0].lower()))
    niche = known[: (len(known) + 1) // 2][:MAX_NICHE_SEEDS]
    if len(niche) < MIN_NICHE_SEEDS:
        return list(profile.artists[:MAX_NICHE_SEEDS]), users
    return niche, users


def _cached_discography(db: Any, mbid: str) -> Optional[list[dict[str, Any]]]:
    """Cached release groups for ``mbid`` (no network), or None when the cache has none."""
    from trackseerr.mb_metadata_store import get_shared_enricher

    enricher = get_shared_enricher(db)
    store = getattr(enricher, "_store", None)
    clean = store.resolve_redirect(mbid) if store is not None else mbid
    hit, groups = enricher._lookup(f"discography:{clean.lower()}")
    return groups if hit and isinstance(groups, list) else None


class _QualityFloor:
    """Checks that an artist has a real catalogue: an album or EP, a genre and a dated release group (cover-art proxy).

    Uses the cached discography; at most ``DISCOGRAPHY_FETCH_BUDGET`` uncached ones are fetched per build."""

    def __init__(self, db: Any, allow_fetch: bool) -> None:
        self.db = db
        self.allow_fetch = allow_fetch
        self.budget = DISCOGRAPHY_FETCH_BUDGET
        self.memo: dict[str, bool] = {}

    def _groups(self, mbid: str) -> list[dict[str, Any]]:
        cached = _cached_discography(self.db, mbid)
        if cached is not None:
            return cached
        if not self.allow_fetch or self.budget <= 0:
            return []
        self.budget -= 1
        from trackseerr.mb_metadata_store import get_shared_enricher

        try:
            return get_shared_enricher(self.db).get_artist_discography(mbid)
        except (requests.RequestException, ValueError) as exc:
            logger.warning("hidden_gems: discography for %s failed: %s", mbid, exc)
            return []

    def passes(self, pick: recommend.Pick) -> bool:
        key = pick.mbid or clean_library_name(pick.name)
        if key in self.memo:
            return self.memo[key]
        ok = False
        if pick.mbid and pick.genres:
            groups = [g for g in self._groups(pick.mbid) if isinstance(g, dict)]
            has_release = any(str(g.get("album_type") or "") in _FLOOR_RELEASE_TYPES for g in groups)
            has_dated = any(g.get("first_release_date") for g in groups)
            ok = has_release and has_dated
        self.memo[key] = ok
        return ok


def _heard_of(db: Any, user_id: str, view: FeedbackView, seen_clean: set[str]) -> set[str]:
    """Clean names the user already knows: listens, favourites, hidden artists and artists in earlier rows."""
    known = set(view.hidden_artists) | set(seen_clean)
    for row in db.top_artists(user_id, "1970-01-01", limit=LISTEN_HISTORY_LIMIT):
        known.add(clean_library_name(str(row.get("artist") or "")))
    known.update(clean_library_name(n) for n in db.favorite_artist_names(user_id))
    known.discard("")
    return known


def _rested(events: dict[str, int]) -> bool:
    """True for an artist shown three or more times that the user never opened, requested or asked for more of."""
    return events.get("shown", 0) >= SHOWN_REST_AFTER and not any(events.get(e, 0) for e in _ENGAGED_EVENTS)


def _gem_scores(
    picks: list[recommend.Pick], seed_users: dict[str, int]
) -> list[tuple[float, recommend.Pick]]:
    """Rare-overlap re-score: pick total weighted by how small the artist and the seeds linking to it are."""
    known = [p.listeners for p in picks if p.listeners is not None] + list(seed_users.values())
    median = statistics.median(known) if known else _FALLBACK_LISTENERS
    scored: list[tuple[float, recommend.Pick]] = []
    for pick in picks:
        cand_idf = _idf(pick.listeners if pick.listeners is not None else median)
        seed_idfs = [_idf(seed_users.get(clean_library_name(s), median)) for s in pick.seeds] or [_idf(median)]
        scored.append((pick.parts.total * cand_idf * (sum(seed_idfs) / len(seed_idfs)), pick))
    scored.sort(key=lambda t: (-t[0], t[1].name.lower()))
    return scored


def _as_rel(pick: recommend.Pick) -> dict[str, Any]:
    seed = pick.seeds[0] if pick.seeds else ""
    genre = pick.genres[0] if pick.genres else ""
    return {
        "name": pick.name,
        "mbid": pick.mbid or "",
        "deezer_id": pick.deezer_id or "",
        "picture": pick.picture,
        "relation": pick.relation,
        "seed": seed,
        "seeds": list(pick.seeds[:2]),
        "listeners": pick.listeners,
        "genre_fit": pick.parts.genre_fit,
        "top_genre": genre,
        "reason": " · ".join(p for p in ("Hidden gem", genre, f"like {seed}" if seed else "") if p),
    }


def build_gems(
    db: Any,
    discovery: Any,
    user_id: str,
    profile: TasteProfile,
    view: FeedbackView,
    ctx: _RowCtx,
    *,
    seen_clean: set[str],
    limit: int = 30,
) -> list[dict[str, Any]]:
    """Up to ``limit`` hidden-gem candidates, best first; records a ``shown`` event for each when there are enough to show."""
    if not profile.artists:
        return []
    own = _own_artists(db, user_id, profile)
    seeds, seed_users = niche_seeds(db, own, profile)
    seed_clean = {clean_library_name(s) for s, _w in seeds if clean_library_name(s)}
    heard = _heard_of(db, user_id, view, seen_clean)
    picks = recommend.score_candidates(
        db, discovery, seeds,
        profile_genres=ctx.profile_genres, view=view, mode="deeper", limit=limit * 4,
        exclude=seed_clean | heard, config=ctx.config, cache_only=ctx.cache_only,
        genre_memo=ctx.genre_memo, similar_memo=ctx.similar_memo, per_seed=_RELATED_FETCH_LIMIT,
        drop=lambda cleans: _library_clean_names(db, cleans, config=ctx.config),
        popularity=True, prepool=300,
    )
    rested = {k for k, ev in db.gem_event_counts(user_id).items() if _rested(ev) or ev.get("hidden")} | heard
    scored = [(s, p) for s, p in _gem_scores(picks, seed_users) if clean_library_name(p.name) not in rested]
    floor = _QualityFloor(db, allow_fetch=not ctx.cache_only)
    gems: list[recommend.Pick] = []
    for cap in (GEMS_MAX_LISTENERS, GEMS_RELAXED_MAX_LISTENERS):
        gems = []
        for _score, pick in scored:
            if pick.listeners is None or pick.listeners > cap or pick.parts.genre_fit <= 0:
                continue
            if floor.passes(pick):
                gems.append(pick)
                if len(gems) >= limit:
                    break
        if len(gems) >= GEMS_MIN_ITEMS:
            break
    if len(gems) >= GEMS_MIN_ITEMS:
        for pick in gems:
            db.add_gem_event(user_id, clean_library_name(pick.name), "shown")
    return [_as_rel(p) for p in gems]
