"""One scoring model for artist recommendations: seed similarity, genre fit, consensus and a genre-lane gate."""

from __future__ import annotations

import logging
import math
import statistics
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Collection, Literal, Optional, Sequence

import requests

from trackseerr.artist_genres import artist_type, genre_family, genre_neighbours, memo_artist_genres
from trackseerr.artist_fame import USERS_REF, FameBudget, fame as fame_of
from trackseerr.artist_popularity import listener_counts
from trackseerr.discovery_feedback import FeedbackView
from trackseerr.similar_artists import SimilarArtist, _cached_mbid, similar_artists
from trackseerr.storage_common import clean_library_name
from trackseerr.text_fold import genre_key

logger = logging.getLogger(__name__)

Mode = Literal["close", "balanced", "deeper"]

_MODE_MULTIPLIERS: dict[str, tuple[float, float, float]] = {
    "close": (1.2, 0.9, 1.1),
    "balanced": (1.0, 1.0, 1.0),
    "deeper": (0.7, 1.15, 0.95),
}
# (novelty, popularity penalty) multipliers per mode, applied only when popularity scoring is on.
_POPULARITY_MULTIPLIERS: dict[str, tuple[float, float]] = {"close": (0.6, 0.7), "balanced": (1.0, 1.0), "deeper": (2.0, 1.4)}
_POPULARITY_SLOPE = 6.0
_POPULARITY_CAP = 18.0
_NOVELTY_SHARE = 0.5
_MORE_SEED_SHARE = 0.2
_CONSENSUS_STEP = 8.0
_CONSENSUS_CAP = 28.0
_FIT_PER_SEED_GENRE = 12.0
_FIT_PER_PROFILE_GENRE = 6.0
_FIT_PER_SEED_FAMILY = 6.0
_FIT_PER_PROFILE_FAMILY = 3.0
_FIT_PER_SEED_ADJACENT = 4.0
_FIT_PER_PROFILE_ADJACENT = 2.0
_FIT_CAP = 45.0
_NO_GENRE_PENALTY = 15.0
_OFF_LANE_PENALTY = 25.0
_PROFILE_GENRE_COUNT = 10
_TOP_GENRES = 5
_CF_BONUS = 15.0  # points for an artist ListenBrainz's collaborative filtering already picks for this listener
_FEEDBACK_SIMILAR = 8.0
_FEEDBACK_GENRE = 4.0
_FEEDBACK_HIDDEN_SIMILAR = -10.0
_FEEDBACK_HIDDEN_GENRE = -5.0
_FEEDBACK_GENRE_MIN_ARTISTS = 2
_FRESH_BONUS = 3.0
_FEED_CLOSE_COUNT = 10
_FEED_DEEPER_AT = 36
_FEED_PULLBACK_EVERY = 6
_FEED_PULLBACK_FROM = 12
_FEEDBACK_FETCH = 60
_SEED_ERRORS = (requests.RequestException, ValueError)
# A seed that is not a person/band is usually a show, game or film; its MusicBrainz relations list cast and crew.
_MUSICIAN_TYPES = frozenset({"person", "group", "orchestra", "choir"})
_SOUNDTRACK_GENRES = frozenset(
    genre_key(g)
    for g in ("soundtrack", "film score", "television music", "video game music", "anime", "children's music", "musical theatre")
)


@dataclass(frozen=True)
class ScoreParts:
    similarity: float
    genre_fit: float
    consensus: float
    lane_penalty: float
    total: float
    novelty: float = 0.0
    popularity_penalty: float = 0.0
    cf: float = 0.0
    feedback: float = 0.0
    fresh: float = 0.0


@dataclass(frozen=True)
class Pick:
    name: str
    mbid: Optional[str]
    picture: Optional[str]
    deezer_id: Optional[str]
    relation: Optional[str]
    seeds: tuple[str, ...]
    genres: tuple[str, ...]
    parts: ScoreParts
    listeners: Optional[int] = None
    fame: Optional[float] = None  # artist_fame score 0..1 (users + Wikipedia reach)
    wiki_langs: Optional[int] = None


@dataclass
class _Cand:
    art: SimilarArtist
    similarity: float = 0.0
    seeds: dict[str, float] = field(default_factory=dict)  # seed display -> contribution

    @property
    def consensus(self) -> float:
        return min(_CONSENSUS_CAP, (len(self.seeds) - 1) * _CONSENSUS_STEP)

    @property
    def pre_rank(self) -> float:
        return self.similarity + self.consensus

    def seed_names(self) -> tuple[str, ...]:
        return tuple(s for s, _ in sorted(self.seeds.items(), key=lambda kv: (-kv[1], kv[0].lower())))


def _select_seeds(seeds: Sequence[tuple[str, float]], view: Optional[FeedbackView], max_seeds: int) -> list[tuple[str, float]]:
    hidden = view.hidden_artists if view else frozenset()
    more = {clean_library_name(n) for n in (view.more_artists if view else ())}
    used = [(n, w) for n, w in seeds if clean_library_name(n) and clean_library_name(n) not in hidden][:max_seeds]
    plain = [s for s in used if clean_library_name(s[0]) not in more]
    liked = [s for s in used if clean_library_name(s[0]) in more]
    if plain:
        liked = _cap_liked(plain, liked)
    keep = {id(s) for s in plain + liked}
    return [s for s in used if id(s) in keep]


def _cap_liked(plain: list[tuple[str, float]], liked: list[tuple[str, float]]) -> list[tuple[str, float]]:
    """Keep the strongest "more like this" seeds so they stay at most 20% of all seeds used."""
    cap = int(len(plain) * _MORE_SEED_SHARE / (1 - _MORE_SEED_SHARE) + 1e-9)
    return sorted(liked, key=lambda s: -s[1])[:cap]


def _seed_weights(seeds: list[tuple[str, float]]) -> list[tuple[str, float]]:
    top = max((w for _n, w in seeds), default=0.0)
    return [(n, 0.5 + (w / top if top > 0 else 0.0)) for n, w in seeds]


def _fetch_similar(
    db: Any, discovery: Any, name: str, *, per_seed: int, config: Any, cache_only: bool,
    memo: Optional[dict[str, list[SimilarArtist]]],
) -> Optional[list[SimilarArtist]]:
    key = clean_library_name(name)
    if memo is not None and key in memo:
        return memo[key]
    try:
        found = similar_artists(db, discovery, name, limit=per_seed, config=config, cache_only=cache_only)
    except _SEED_ERRORS as exc:
        logger.warning("recommend: similar artists for seed %r failed: %s", name, exc)
        return None
    if memo is not None:
        memo[key] = found
    return found


def _gather(
    weighted: list[tuple[str, float]], pools: dict[str, list[SimilarArtist]], blocked: Collection[str],
    soundtrack: Collection[str] = (),
) -> list[_Cand]:
    cands: dict[str, _Cand] = {}
    by_clean: dict[str, str] = {}
    by_mbid: dict[str, str] = {}
    for seed, weight in weighted:
        for art in pools.get(seed, []):
            clean = clean_library_name(art.name)
            if not clean or clean in blocked:
                continue
            if seed in soundtrack and art.relation and art.source == "musicbrainz":
                continue  # cast and crew of a show or game, not artists who sound like it
            key = by_mbid.get(art.mbid or "") or by_clean.get(clean) or (art.mbid or clean)
            cand = cands.setdefault(key, _Cand(art))
            gain = art.score * weight * 100
            if seed not in cand.seeds:
                cand.similarity += gain
                cand.seeds[seed] = gain
            by_clean.setdefault(clean, key)
            if art.mbid:
                by_mbid.setdefault(art.mbid, key)
    return list(cands.values())


def _top_keys(genres: Sequence[str]) -> set[str]:
    return {genre_key(g) for g in genres[:_TOP_GENRES] if genre_key(g)}


def _families(keys: Collection[str]) -> set[str]:
    return {f for k in keys if (f := genre_family(k))}


def _overlap(keys: set[str], other: set[str]) -> tuple[int, int, int]:
    """(exact shared genres, shared families not covered by an exact match, graph-adjacent genres not covered by either)."""
    exact = keys & other
    shared_fams = _families(keys) & _families(other)
    family_only = shared_fams - _families(exact)
    adjacent_only = {
        k for k in keys - exact
        if genre_family(k) not in shared_fams and genre_neighbours(k) & other
    }
    return len(exact), len(family_only), len(adjacent_only)


@dataclass
class _Ctx:
    db: Any
    view: Optional[FeedbackView]
    mode: tuple[float, float, float]
    profile_keys: set[str]
    genre_memo: dict[str, list[str]]
    library_only: bool = False
    soundtrack_seeds: frozenset[str] = frozenset()
    cf_artists: dict[str, float] = field(default_factory=dict)
    fresh_keys: frozenset[str] = frozenset()
    similar_memo: Optional[dict[str, list[SimilarArtist]]] = None
    feedback_holder: Optional[dict[str, Any]] = None  # shared across score_candidates calls in one build
    _fb: Optional[tuple[list[tuple[set[str], set[str]]], list[tuple[set[str], set[str]]]]] = None

    def _feedback_sets(self) -> tuple[list[tuple[set[str], set[str]]], list[tuple[set[str], set[str]]]]:
        """``(liked, hidden)``: per feedback artist, ``(cached similar clean names, genre keys)``; built once, no network."""
        if self._fb is None and self.feedback_holder is not None:
            self._fb = self.feedback_holder.get("sets")
        if self._fb is None:
            more = list(self.view.more_artists) if self.view else []
            hidden = sorted(self.view.hidden_artists) if self.view else []
            self._fb = ([self._feedback_entry(n) for n in more], [self._feedback_entry(n) for n in hidden])
            if self.feedback_holder is not None:
                self.feedback_holder["sets"] = self._fb
        return self._fb

    def _feedback_entry(self, name: str) -> tuple[set[str], set[str]]:
        memo = self.similar_memo
        key = clean_library_name(name)
        found = memo.get(key) if memo is not None else None
        if found is None:
            try:
                found = similar_artists(self.db, None, name, limit=_FEEDBACK_FETCH, cache_only=True)
            except _SEED_ERRORS as exc:
                logger.warning("recommend: cached similar artists for feedback artist %r failed: %s", name, exc)
                found = []
        similar = {clean_library_name(a.name) for a in found} - {""}
        genres = memo_artist_genres(self.genre_memo, self.db, name, None, library_only=True)
        return similar, {genre_key(g) for g in genres} - {""}

    def feedback_score(self, name: str, genres: list[str]) -> float:
        """Spread of "more like this" / "not for me" artists to their cached similar artists and shared genres."""
        liked, hidden = self._feedback_sets()
        if not liked and not hidden:
            return 0.0
        clean = clean_library_name(name)
        keys = _top_keys(genres)
        total = 0.0
        for group, sim_w, genre_w in ((liked, _FEEDBACK_SIMILAR, _FEEDBACK_GENRE), (hidden, _FEEDBACK_HIDDEN_SIMILAR, _FEEDBACK_HIDDEN_GENRE)):
            if any(clean in similar for similar, _g in group):
                total += sim_w
            if sum(1 for _s, g in group if sum(_overlap(keys, g)[:2])) >= _FEEDBACK_GENRE_MIN_ARTISTS:
                total += genre_w
        return total

    def is_soundtrack_seed(self, name: str) -> bool:
        """True when the seed is a show/game/film (MusicBrainz type not person/group/orchestra/choir, or soundtrack genres).

        Reads only what the similar-artist lookup already cached; unknown type and genres count as a normal artist."""
        if self.library_only:
            return False
        mbid = _cached_mbid(self.db, name, None)
        key = f"T:{mbid}" if mbid else ""
        if mbid and key not in self.genre_memo:
            self.genre_memo[key] = [artist_type(self.db, mbid, cache_only=True) or ""]
        kind = self.genre_memo[key][0] if key else ""
        if kind and kind not in _MUSICIAN_TYPES:
            return True
        return bool(_top_keys(self.genres(name, mbid)) & _SOUNDTRACK_GENRES)

    def no_relax(self, cand: _Cand) -> bool:
        """True when every seed behind the candidate is soundtrack-like (the lane gate is not relaxed for it)."""
        return bool(cand.seeds) and all(seed in self.soundtrack_seeds for seed in cand.seeds)

    def is_character(self, cand: _Cand) -> bool:
        """True for a fictional character credit (MusicBrainz type "Character"); needs an MBID and the network cache."""
        mbid = cand.art.mbid
        if self.library_only or not mbid:
            return False
        key = f"T:{mbid}"
        if key not in self.genre_memo:
            self.genre_memo[key] = [artist_type(self.db, mbid) or ""]
        return self.genre_memo[key] == ["character"]

    def genres(self, name: str, mbid: Optional[str] = None) -> list[str]:
        if self.library_only:  # cache-only callers must not reach the network for genres either
            return memo_artist_genres(self.genre_memo, self.db, name, mbid, library_only=True)
        return memo_artist_genres(self.genre_memo, self.db, name, mbid)


def _rate(cand: _Cand, genres: list[str], seed_keys: set[str], ctx: _Ctx, relax: bool) -> Optional[Pick]:
    hidden = ctx.view.hidden_genres if ctx.view else frozenset()
    if any(genre_key(g) in hidden for g in genres):
        return None
    keys = _top_keys(genres)
    seed_exact, seed_fam, seed_adj = _overlap(keys, seed_keys)
    prof_exact, prof_fam, prof_adj = _overlap(keys, ctx.profile_keys)
    in_seed, in_profile = seed_exact + seed_fam + seed_adj, prof_exact + prof_fam + prof_adj
    penalty = 0.0
    if not keys:
        penalty = _NO_GENRE_PENALTY
    elif not in_seed and not in_profile:
        if not relax:
            return None
        penalty = _OFF_LANE_PENALTY
    fit = min(
        _FIT_CAP,
        _FIT_PER_SEED_GENRE * seed_exact + _FIT_PER_SEED_FAMILY * seed_fam
        + _FIT_PER_PROFILE_GENRE * prof_exact + _FIT_PER_PROFILE_FAMILY * prof_fam
        + _FIT_PER_SEED_ADJACENT * seed_adj + _FIT_PER_PROFILE_ADJACENT * prof_adj,
    )
    ms, mf, mc = ctx.mode
    feedback = ctx.feedback_score(cand.art.name, genres)
    fresh = _FRESH_BONUS if clean_library_name(cand.art.name) in ctx.fresh_keys else 0.0
    cf = _CF_BONUS * max(0.0, min(1.0, ctx.cf_artists.get(clean_library_name(cand.art.name), 0.0)))
    parts = ScoreParts(
        similarity=cand.similarity * ms, genre_fit=fit * mf, consensus=cand.consensus * mc, lane_penalty=penalty,
        total=cand.similarity * ms + fit * mf + cand.consensus * mc - penalty + cf + feedback + fresh,
        cf=cf, feedback=feedback, fresh=fresh,
    )
    art = cand.art
    return Pick(art.name, art.mbid, art.picture, art.deezer_id, art.relation, cand.seed_names(), tuple(genres[:_TOP_GENRES]), parts)


def _sorted(picks: list[Pick], limit: int) -> list[Pick]:
    return sorted(picks, key=lambda p: (-p.parts.total, p.name.lower()))[:limit]


def score_candidates(
    db: Any,
    discovery: Any,
    seeds: Sequence[tuple[str, float]],
    *,
    profile_genres: Sequence[tuple[str, float]] = (),
    view: Optional[FeedbackView] = None,
    mode: Mode = "balanced",
    limit: int = 20,
    exclude: Collection[str] = (),
    config: Any = None,
    cache_only: bool = False,
    genre_memo: Optional[dict[str, list[str]]] = None,
    similar_memo: Optional[dict[str, list[SimilarArtist]]] = None,
    max_seeds: int = 20,
    per_seed: int = 60,
    drop: Optional[Callable[[set[str]], set[str]]] = None,
    min_picks: Optional[int] = None,
    popularity: bool = False,
    prepool: Optional[int] = None,
    cf_artists: Optional[dict[str, float]] = None,
    fresh_keys: Collection[str] = (),
    feedback_sets: Optional[dict[str, Any]] = None,
    fame_budget: Optional[FameBudget] = None,
) -> list[Pick]:
    """Rank artists similar to the seeds, gated to the listener's genre lanes.

    ``drop`` maps the candidates' clean names to the ones to discard (e.g. already owned) before the
    cut-off and genre lookups; ``min_picks`` is the lane-gate relax threshold (default ``limit // 2``).
    ``prepool`` caps the candidates sent to per-artist genre lookups (default 300).
    ``fresh_keys`` are clean names that get a small freshness bonus.
    ``feedback_sets`` is an optional shared dict that caches the feedback-artist sets across calls in one build.
    ``popularity`` adds ListenBrainz listener counts: famous artists lose points, little-known ones gain a novelty bonus.
    ``cf_artists`` maps clean artist names to a 0..1 strength from the listener's ListenBrainz recommendations; each earns up to 15 points.
    """
    used = _seed_weights(_select_seeds(seeds, view, max_seeds))
    hidden = set(view.hidden_artists) if view else set()
    blocked = {clean_library_name(n) for n, _w in used} | set(exclude) | hidden
    pools: dict[str, list[SimilarArtist]] = {}
    for name, _w in used:
        found = _fetch_similar(db, discovery, name, per_seed=per_seed, config=config, cache_only=cache_only, memo=similar_memo)
        if found is not None:
            pools[name] = found
    ctx = _Ctx(
        db, view, _MODE_MULTIPLIERS.get(mode, _MODE_MULTIPLIERS["balanced"]),
        {genre_key(g) for g, _w in profile_genres[:_PROFILE_GENRE_COUNT] if genre_key(g)},
        genre_memo if genre_memo is not None else {},
        library_only=cache_only,
        fresh_keys=frozenset(fresh_keys),
        similar_memo=similar_memo,
        feedback_holder=feedback_sets,
    )
    ctx.cf_artists = dict(cf_artists or {})
    ctx.soundtrack_seeds = frozenset(name for name in pools if ctx.is_soundtrack_seed(name))
    cands = sorted(_gather(used, pools, blocked, ctx.soundtrack_seeds), key=lambda c: (-c.pre_rank, c.art.name.lower()))
    if drop is not None and cands:
        gone = drop({clean_library_name(c.art.name) for c in cands})
        cands = [c for c in cands if clean_library_name(c.art.name) not in gone]
    cands = cands[: min(max(limit * 3, 40), prepool or 300)]
    picks = _rank(cands, ctx, limit * 3 if popularity else limit, limit // 2 if min_picks is None else min_picks)
    return _sorted(_apply_popularity(db, picks, mode, allow_network=not cache_only, budget=fame_budget), limit) if popularity else picks


def cf_artist_strengths(artist_names: Sequence[str]) -> dict[str, float]:
    """Clean artist name -> strength 0..1 from a recommendation list: each artist's share, scaled so the most frequent is 1."""
    counts: dict[str, int] = {}
    for name in artist_names:
        clean = clean_library_name(name)
        if clean:
            counts[clean] = counts.get(clean, 0) + 1
    top = max(counts.values(), default=0)
    return {clean: n / top for clean, n in counts.items()} if top else {}


def _rank(cands: list[_Cand], ctx: _Ctx, limit: int, min_picks: Optional[int] = None) -> list[Pick]:
    cands = [c for c in cands if not ctx.is_character(c)]
    looked = [(c, ctx.genres(c.art.name, c.art.mbid), _supporting_keys(c, ctx)) for c in cands]
    # Cast and crew of a show or game have no genres of their own; musicians who sound like it do.
    looked = [t for t in looked if t[1] or not ctx.no_relax(t[0])]
    picks = [p for c, g, sk in looked if (p := _rate(c, g, sk, ctx, False))]
    wanted = limit // 2 if min_picks is None else min_picks
    if len(picks) < wanted:
        logger.info("recommend: lane gate left %d of %d wanted picks; relaxing it", len(picks), wanted)
        picks = [p for c, g, sk in looked if (p := _rate(c, g, sk, ctx, not ctx.no_relax(c)))]
    return _sorted(picks, limit)


def _supporting_keys(cand: _Cand, ctx: _Ctx) -> set[str]:
    keys: set[str] = set()
    for seed in cand.seeds:
        keys |= _top_keys(ctx.genres(seed))
    return keys


_FAME_LOG_SCALE = math.log10(USERS_REF + 1)  # a fame score of 1.0 sits where USERS_REF listeners would


def _popularity_terms(log_users: Optional[float], median_log: float, mode: str) -> tuple[float, float]:
    """``(novelty, popularity_penalty)`` for a log10-listener-scale fame; unknown sits at the median (no penalty)."""
    novelty_mult, penalty_mult = _POPULARITY_MULTIPLIERS.get(mode, _POPULARITY_MULTIPLIERS["balanced"])
    log_users = log_users if log_users is not None else median_log
    raw = min(_POPULARITY_CAP, max(0.0, _POPULARITY_SLOPE * (log_users - median_log)))
    novelty = min(_POPULARITY_CAP, max(0.0, _POPULARITY_CAP - raw)) * _NOVELTY_SHARE
    return novelty * novelty_mult, raw * penalty_mult


def _apply_popularity(
    db: Any, picks: list[Pick], mode: str, *, allow_network: bool = True, budget: Optional[FameBudget] = None
) -> list[Pick]:
    """Re-score ``picks`` by fame (ListenBrainz listeners and Wikipedia reach; one batched lookup of each)."""
    mbids = [p.mbid for p in picks if p.mbid]
    counts = listener_counts(db, mbids) if picks else {}
    fames = fame_of(db, mbids, users=counts, allow_network=allow_network, budget=budget) if mbids else {}
    logs = [fames[m].score * _FAME_LOG_SCALE for m in mbids if m in fames]
    median_log = statistics.median(logs) if logs else 0.0
    out: list[Pick] = []
    for pick in picks:
        users = counts.get(pick.mbid) if pick.mbid else None
        info = fames.get(pick.mbid) if pick.mbid else None
        novelty, penalty = _popularity_terms(info.score * _FAME_LOG_SCALE if info else None, median_log, mode)
        old = pick.parts
        parts = replace(
            old,
            total=old.similarity + old.genre_fit + old.consensus - old.lane_penalty + novelty - penalty + old.cf + old.feedback + old.fresh,
            novelty=novelty, popularity_penalty=penalty,
        )
        out.append(replace(
            pick, parts=parts, listeners=users,
            fame=info.score if info else None, wiki_langs=info.wiki_langs if info else None,
        ))
    return out


def reweight(pick: Pick, source: str, target: str) -> Pick:
    """``pick`` re-scored for mode ``target`` from the parts it was scored with under ``source`` (no lookups)."""
    old = pick.parts
    src = _MODE_MULTIPLIERS.get(source, _MODE_MULTIPLIERS["balanced"])
    dst = _MODE_MULTIPLIERS.get(target, _MODE_MULTIPLIERS["balanced"])
    psrc = _POPULARITY_MULTIPLIERS.get(source, _POPULARITY_MULTIPLIERS["balanced"])
    pdst = _POPULARITY_MULTIPLIERS.get(target, _POPULARITY_MULTIPLIERS["balanced"])
    similarity, fit, consensus = (v * d / s for v, s, d in zip((old.similarity, old.genre_fit, old.consensus), src, dst))
    novelty = old.novelty * pdst[0] / psrc[0]
    penalty = old.popularity_penalty * pdst[1] / psrc[1]
    parts = replace(
        old, similarity=similarity, genre_fit=fit, consensus=consensus, novelty=novelty, popularity_penalty=penalty,
        total=similarity + fit + consensus - old.lane_penalty + novelty - penalty + old.cf + old.feedback + old.fresh,
    )
    return replace(pick, parts=parts)


def pick_key(pick: Pick) -> str:
    return pick.mbid or clean_library_name(pick.name)


def feed_order(picks_close: Sequence[Pick], picks_deeper: Sequence[Pick]) -> list[Pick]:
    """Order a feed so it starts close and explores further: the same picks scored in close mode and in deeper mode.

    Positions 1-10 follow the close total, 11-36 blend linearly toward the deeper total, later ones follow deeper;
    every 6th position from 12 on is pulled back to the best remaining close pick. Output uses the close-mode picks.
    """
    deeper = {pick_key(p): p.parts.total for p in picks_deeper}
    remaining = list(picks_close)
    out: list[Pick] = []
    while remaining:
        pos = len(out) + 1
        if pos >= _FEED_PULLBACK_FROM and (pos - _FEED_PULLBACK_FROM) % _FEED_PULLBACK_EVERY == 0:
            weight = 0.0
        else:
            weight = min(1.0, max(0.0, (pos - _FEED_CLOSE_COUNT) / (_FEED_DEEPER_AT - _FEED_CLOSE_COUNT)))

        def blended(p: Pick) -> tuple[float, str]:
            close = p.parts.total
            return (-((1 - weight) * close + weight * deeper.get(pick_key(p), close)), p.name.lower())

        best = min(remaining, key=blended)
        remaining.remove(best)
        out.append(best)
    return out
