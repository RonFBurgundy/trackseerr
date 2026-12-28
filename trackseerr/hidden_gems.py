"""Hidden gems engine: artists next to the user's own lesser-known favourites that they have never come across.

Seeds are the least-listened-to half of the user's own artists, picks are re-weighted so that overlap through small
artists counts for more than overlap through famous ones, and every pick passes a quality floor and a "never heard"
filter. Candidates come out in the dict shape ``for_me._scored_rels`` produces, so ``for_me`` renders them as cards.
"""

from __future__ import annotations

import logging
import datetime
import math
import sqlite3
import statistics
from dataclasses import dataclass
from typing import Any, Optional

import requests

from trackseerr import recommend
from trackseerr.artist_genres import genre_neighbours, genres_adjacent, memo_artist_genres
from trackseerr.artist_fame import fame as fame_of
from trackseerr.artist_popularity import listener_counts
from trackseerr.discovery_feedback import FeedbackView
from trackseerr.for_me import _RELATED_FETCH_LIMIT, _RowCtx, _library_clean_names
from trackseerr.similar_artists import _cached_mbid, similar_artists
from trackseerr.listenbrainz_neighbours import neighbour_artists
from trackseerr.storage_common import clean_library_name
from trackseerr.taste_profile import TasteProfile
from trackseerr.text_fold import genre_key

logger = logging.getLogger(__name__)

GEMS_MAX_LISTENERS = 25_000  # ListenBrainz total_user_count; Radiohead is about 461k
GEMS_RELAXED_MAX_LISTENERS = 60_000
GEMS_MIN_ITEMS = 6
GEMS_MAX_WIKI_LANGS = 15  # an artist with an article in this many Wikipedia languages is never a hidden gem
MAX_NICHE_SEEDS = 15
MIN_NICHE_SEEDS = 4
SHOWN_REST_AFTER = 3
LISTEN_HISTORY_LIMIT = 500
DISCOGRAPHY_FETCH_BUDGET = 10  # uncached discography lookups (MusicBrainz requests) one build may make
_ENGAGED_EVENTS = ("opened", "requested", "more")
_POSITIVE_EVENTS = ("opened", "requested", "more")
LEARNED_SEEDS = 20
LEARNED_SEED_WEIGHT = 1.3
DAMPEN_FACTOR = 0.6
DAMPEN_NEIGHBOURS = 20
_FLOOR_RELEASE_TYPES = frozenset({"album", "ep"})
_FALLBACK_LISTENERS = 1000
FIRST_HOP_SEEDS = 8  # top first-hop gems whose own similar artists make the second hop
SECOND_HOP_FACTOR = 0.5
NEW_YEARS = 3
NEW_SLOTS = 4
NEIGHBOUR_SLOTS = 8
NEIGHBOUR_BOOST = 1.2
NEIGHBOUR_CANDIDATES = 40  # neighbour artists that get a genre lookup
WILDCARD_MIN_SEEDS = 2
WILDCARD_POSITION = 4  # zero-based, so the fifth card
PROFILE_GENRE_TOP = 15
MAX_RUN = 2  # most consecutive picks from one source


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
        self.earliest: dict[str, str] = {}  # earliest release group date per artist key (ISO prefix)

    def _groups(self, mbid: str) -> list[dict[str, Any]]:
        try:
            cached = _cached_discography(self.db, mbid)
        except (sqlite3.Error, AttributeError) as exc:
            logger.warning("hidden_gems: cached discography for %s unreadable: %s", mbid, exc)
            cached = None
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

    def is_new(self, pick: recommend.Pick, today: datetime.date) -> bool:
        """True when the artist's earliest release group is within ``NEW_YEARS`` years of ``today``."""
        date = self.earliest.get(pick.mbid or clean_library_name(pick.name), "")
        try:
            year, month = int(date[:4]), int(date[5:7]) if len(date) >= 7 else 1
        except ValueError:
            return False
        return (year, month) >= (today.year - NEW_YEARS, today.month)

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
            dates = sorted(str(g["first_release_date"]) for g in groups if g.get("first_release_date"))
            if dates:
                self.earliest[key] = dates[0]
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


def _dampened_names(db: Any, discovery: Any, hidden: list[str], ctx: _RowCtx) -> set[str]:
    """Clean names of the cached similar artists of every artist the user hid; no network."""
    out: set[str] = set()
    for key in hidden:
        for sim in similar_artists(db, discovery, key, limit=DAMPEN_NEIGHBOURS, config=ctx.config, cache_only=True):
            out.add(clean_library_name(sim.name))
    out.discard("")
    return out


def _gem_scores(
    picks: list[recommend.Pick], seed_users: dict[str, int], dampened: frozenset[str] | set[str] = frozenset()
) -> list[tuple[float, recommend.Pick]]:
    """Rare-overlap re-score: pick total weighted by how small the artist and the seeds linking to it are."""
    known = [p.listeners for p in picks if p.listeners is not None] + list(seed_users.values())
    median = statistics.median(known) if known else _FALLBACK_LISTENERS
    scored: list[tuple[float, recommend.Pick]] = []
    for pick in picks:
        cand_idf = _idf(pick.listeners if pick.listeners is not None else median)
        seed_idfs = [_idf(seed_users.get(clean_library_name(s), median)) for s in pick.seeds] or [_idf(median)]
        score = pick.parts.total * cand_idf * (sum(seed_idfs) / len(seed_idfs))
        if clean_library_name(pick.name) in dampened:
            score *= DAMPEN_FACTOR
        scored.append((score, pick))
    scored.sort(key=lambda t: (-t[0], t[1].name.lower()))
    return scored


@dataclass
class _Gem:
    pick: recommend.Pick
    score: float
    source: str  # "first" | "second" | "neighbour" | "wildcard"
    reason: str = ""
    new: bool = False


def _reason(pick: recommend.Pick, via: str = "") -> str:
    seed = pick.seeds[0] if pick.seeds else ""
    genre = pick.genres[0] if pick.genres else ""
    if via:
        return " · ".join(p for p in ("Via " + via, genre) if p)
    return " · ".join(p for p in ("Hidden gem", genre, f"like {seed}" if seed else "") if p)


def _select(
    scored: list[tuple[float, recommend.Pick]], floor: _QualityFloor, caps: tuple[int, ...], limit: int, lane: Any = None
) -> tuple[list[tuple[float, recommend.Pick]], int]:
    """Picks that are small enough, in lane, and pass the quality floor; relaxes through ``caps`` until enough are found."""
    chosen: list[tuple[float, recommend.Pick]] = []
    cap = caps[-1]
    for cap in caps:
        chosen = []
        for score, pick in scored:
            if pick.listeners is None or pick.listeners > cap or pick.parts.genre_fit <= 0:
                continue
            if pick.wiki_langs is not None and pick.wiki_langs >= GEMS_MAX_WIKI_LANGS:
                continue
            if lane is not None and not lane(pick):
                continue
            if floor.passes(pick):
                chosen.append((score, pick))
                if len(chosen) >= limit:
                    break
        if len(chosen) >= GEMS_MIN_ITEMS:
            break
    return chosen, cap


def _seed_genres(db: Any, seeds: list[tuple[str, float]], ctx: _RowCtx) -> list[str]:
    """Genres of the niche seeds, falling back to the profile's genres when none could be read."""
    found: list[str] = []
    for name, _w in seeds:
        found.extend(memo_artist_genres(ctx.genre_memo, db, name, _cached_mbid(db, name, None), library_only=ctx.cache_only))
    return list(dict.fromkeys(found)) or [g for g, _w in ctx.profile_genres[:PROFILE_GENRE_TOP]]


def _second_hop(
    db: Any, discovery: Any, first: list[_Gem], seeds: list[tuple[str, float]], seed_users: dict[str, int],
    ctx: _RowCtx, excluded: set[str], rested: set[str], floor: _QualityFloor, cap: int,
) -> list[_Gem]:
    """Gems that the top first-hop gems point to, kept in the original seeds' genre lane."""
    top = sorted(first, key=lambda g: -g.score)[:FIRST_HOP_SEEDS]
    if not top:
        return []
    seed_genres = _seed_genres(db, seeds, ctx)
    picks = recommend.score_candidates(
        db, discovery, [(g.pick.name, 1.0) for g in top],
        profile_genres=ctx.profile_genres, view=ctx.view, mode="deeper", limit=40,
        exclude=excluded, config=ctx.config, cache_only=ctx.cache_only,
        genre_memo=ctx.genre_memo, similar_memo=ctx.similar_memo, per_seed=_RELATED_FETCH_LIMIT,
        drop=lambda cleans: _library_clean_names(db, cleans, config=ctx.config),
        popularity=True, fame_budget=ctx.fame_budget, prepool=150,
    )
    users = {**seed_users, **{clean_library_name(g.pick.name): g.pick.listeners for g in top if g.pick.listeners is not None}}
    scored = [
        (s * SECOND_HOP_FACTOR, p) for s, p in _gem_scores(picks, users)
        if clean_library_name(p.name) not in rested and clean_library_name(p.name) not in excluded
    ]
    chosen, _cap = _select(scored, floor, (cap,), 40, lane=lambda p: genres_adjacent(p.genres, seed_genres))
    return [_Gem(p, s, "second", _reason(p, p.seeds[0] if p.seeds else "")) for s, p in chosen]


def _neighbour_gems(
    db: Any, user_id: str, ctx: _RowCtx, blocked: set[str], floor: _QualityFloor, cap: int, score_range: tuple[float, float],
) -> list[_Gem]:
    """Artists that ListenBrainz listeners like the user play: small, in lane, never heard, quality-checked."""
    if ctx.cache_only:
        return []
    found = [a for a in neighbour_artists(db, user_id) if a.mbid and clean_library_name(a.name) not in blocked]
    found = found[:NEIGHBOUR_CANDIDATES]
    if not found:
        return []
    counts = listener_counts(db, [a.mbid for a in found])
    fames = fame_of(db, [a.mbid for a in found], users=counts, allow_network=not ctx.cache_only, budget=ctx.fame_budget)
    profile_genres = [g for g, _w in ctx.profile_genres[:PROFILE_GENRE_TOP]]
    top = max(a.score for a in found) or 1.0
    low, high = score_range
    out: list[_Gem] = []
    for art in found:
        listeners = counts.get(art.mbid)
        if listeners is None or listeners > cap:
            continue
        info = fames.get(art.mbid)
        if info is not None and info.wiki_langs is not None and info.wiki_langs >= GEMS_MAX_WIKI_LANGS:
            continue
        genres = memo_artist_genres(ctx.genre_memo, db, art.name, art.mbid, library_only=ctx.cache_only)
        if not genres or not genres_adjacent(genres, profile_genres):
            continue
        parts = recommend.ScoreParts(similarity=0.0, genre_fit=1.0, consensus=0.0, lane_penalty=0.0, total=art.score)
        pick = recommend.Pick(art.name, art.mbid, None, None, None, (), tuple(genres), parts, listeners)
        if not floor.passes(pick):
            continue
        score = (low + (high - low) * (art.score / top)) * NEIGHBOUR_BOOST
        out.append(_Gem(pick, score, "neighbour", f"Loved by {len(art.supporters)} listeners like you"))
    out.sort(key=lambda g: (-g.score, g.pick.name.lower()))
    return out[:NEIGHBOUR_SLOTS]


def _wildcard(pool: list[_Gem], profile_genres: list[str]) -> Optional[_Gem]:
    """Best gem whose top genre is next to, but not in, the profile's top genres, backed by at least two niche seeds."""
    keys = {genre_key(g): g for g in profile_genres[:PROFILE_GENRE_TOP] if genre_key(g)}
    for gem in sorted(pool, key=lambda g: -g.score):
        if gem.source == "neighbour" or len(gem.pick.seeds) < WILDCARD_MIN_SEEDS or not gem.pick.genres:
            continue
        top = genre_key(gem.pick.genres[0])
        if not top or top in keys:
            continue
        near = genre_neighbours(top)
        for key, name in keys.items():
            if key in near or top in genre_neighbours(key):
                return _Gem(gem.pick, gem.score, "wildcard", f"Wildcard · near {name}", gem.new)
    return None


def _interleave(gems: list[_Gem]) -> list[_Gem]:
    """Score order, but never more than ``MAX_RUN`` consecutive picks from one source."""
    left = sorted(gems, key=lambda g: (-g.score, g.pick.name.lower()))
    out: list[_Gem] = []
    while left:
        run = [g.source for g in out[-MAX_RUN:]]
        blocked = len(run) == MAX_RUN and len(set(run)) == 1
        idx = next((i for i, g in enumerate(left) if not (blocked and g.source == run[0])), 0)
        out.append(left.pop(idx))
    return out


def _assemble(pool: list[_Gem], wildcard: Optional[_Gem], limit: int) -> list[_Gem]:
    """Pick the final row: wildcard and new-and-small slots guaranteed, the rest by score; interleaved, wildcard fifth."""
    taken = {clean_library_name(wildcard.pick.name)} if wildcard else set()
    rest = [g for g in sorted(pool, key=lambda g: (-g.score, g.pick.name.lower())) if clean_library_name(g.pick.name) not in taken]
    chosen: list[_Gem] = [g for g in rest if g.new][:NEW_SLOTS]
    chosen_ids = {id(g) for g in chosen}
    room = limit - len(chosen) - (1 if wildcard else 0)
    chosen += [g for g in rest if id(g) not in chosen_ids][: max(room, 0)]
    for gem in chosen:
        if gem.new and gem.source in ("first", "second"):
            genre = gem.pick.genres[0] if gem.pick.genres else ""
            like = gem.pick.seeds[0] if gem.pick.seeds else ""
            gem.reason = " · ".join(p for p in ("New", genre, f"like {like}" if like else "") if p)
    row = _interleave(chosen)
    if wildcard:
        row.insert(min(WILDCARD_POSITION, len(row)), wildcard)
    return row[:limit]


def _dedupe(gems: list[_Gem]) -> list[_Gem]:
    best: dict[str, _Gem] = {}
    for gem in gems:
        key = clean_library_name(gem.pick.name)
        if key not in best or gem.score > best[key].score:
            best[key] = gem
    return list(best.values())


def _as_rel(gem: _Gem) -> dict[str, Any]:
    pick = gem.pick
    return {
        "name": pick.name,
        "mbid": pick.mbid or "",
        "deezer_id": pick.deezer_id or "",
        "picture": pick.picture,
        "relation": pick.relation,
        "seed": pick.seeds[0] if pick.seeds else "",
        "seeds": list(pick.seeds[:2]),
        "listeners": pick.listeners,
        "genre_fit": pick.parts.genre_fit,
        "top_genre": pick.genres[0] if pick.genres else "",
        "reason": gem.reason,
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
    """Up to ``limit`` hidden-gem candidates (first hop, gem-of-gem, new-and-small, wildcard, listeners like you).

    Learns from the user's gem events: artists they opened, requested, asked for more of or played become extra seeds,
    neighbours of artists they hid are scored down, and gems they requested leave the row. Views are reported by the
    frontend, not recorded here."""
    if not profile.artists:
        return []
    own = _own_artists(db, user_id, profile)
    seeds, seed_users = niche_seeds(db, own, profile)
    seed_clean = {clean_library_name(s) for s, _w in seeds if clean_library_name(s)}
    heard = _heard_of(db, user_id, view, seen_clean)
    counts = db.gem_event_counts(user_id)
    learned = [(k, LEARNED_SEED_WEIGHT) for k in db.recent_gem_artists(user_id, _POSITIVE_EVENTS, LEARNED_SEEDS)]
    dampened = _dampened_names(db, discovery, [k for k, ev in counts.items() if ev.get("hidden")], ctx)
    picks = recommend.score_candidates(
        db, discovery, [*seeds, *learned],
        profile_genres=ctx.profile_genres, view=view, mode="deeper", limit=limit * 4,
        exclude=seed_clean | heard, config=ctx.config, cache_only=ctx.cache_only,
        genre_memo=ctx.genre_memo, similar_memo=ctx.similar_memo, per_seed=_RELATED_FETCH_LIMIT,
        drop=lambda cleans: _library_clean_names(db, cleans, config=ctx.config),
        popularity=True, fame_budget=ctx.fame_budget, prepool=300,
    )
    rested = {k for k, ev in counts.items() if _rested(ev) or ev.get("hidden") or ev.get("requested")} | heard
    scored = [(s, p) for s, p in _gem_scores(picks, seed_users, dampened) if clean_library_name(p.name) not in rested]
    floor = _QualityFloor(db, allow_fetch=not ctx.cache_only)
    chosen, cap = _select(scored, floor, (GEMS_MAX_LISTENERS, GEMS_RELAXED_MAX_LISTENERS), limit * 2)
    first = [_Gem(p, s, "first", _reason(p)) for s, p in chosen]
    pool = list(first)
    if len(first) >= GEMS_MIN_ITEMS:
        excluded = seed_clean | heard | {clean_library_name(g.pick.name) for g in first}
        pool += _second_hop(db, discovery, first, seeds, seed_users, ctx, excluded, rested, floor, cap)
        scores = [g.score for g in first]
        blocked = seed_clean | rested | {clean_library_name(g.pick.name) for g in pool}
        pool += _neighbour_gems(db, user_id, ctx, blocked, floor, cap, (min(scores), max(scores)))
    pool = _dedupe(pool)
    today = datetime.datetime.now(datetime.timezone.utc).date()
    for gem in pool:
        gem.new = floor.is_new(gem.pick, today)
    row = _assemble(pool, _wildcard(pool, [g for g, _w in ctx.profile_genres]), limit)
    return [_as_rel(g) for g in row]
