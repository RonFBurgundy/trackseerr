"""The taste map: genre islands, artist lights and similarity links for one user (Discover "Map" view).

Coordinates live in a fixed 1000x1000 world with the origin at the centre. Genres sit on a golden-angle spiral
ordered by their all-time rank, and every artist's spot inside its island comes from a hash of its name, so the
picture stays put between visits and between time windows; only brightness (weight) changes.
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import logging
import math
import sqlite3
import threading
from typing import Any, Callable, Optional

import httpx
import requests

from trackseerr.artist_genres import artist_genres, memo_artist_genres
from trackseerr.clients.import_lists.base import ImportListError
from trackseerr.discovery_feedback import FeedbackView, load_feedback
from trackseerr.mb_metadata_store import MbMetadataStore
from trackseerr.recommend import score_candidates
from trackseerr.similar_artists import SimilarArtist, similar_artists
from trackseerr.storage_common import clean_library_name
from trackseerr.taste_profile import TasteProfile, build_taste_profile
from trackseerr.text_fold import genre_key

logger = logging.getLogger(__name__)

WINDOWS: dict[str, Optional[tuple[tuple[int, float], ...]]] = {
    "30d": ((30, 1.0),),
    "365d": ((30, 2.0), (365, 1.0)),
    "all": ((36500, 1.0),),
    "time": ((90, 1.0),),
}
CACHE_TTL_SECONDS = 6 * 3600.0
DEGRADED_TTL_SECONDS = 15 * 60.0
MAX_GENRES = 24
MAX_TIME_GENRES = 32
SEASON_TOP_GENRES = 6
SEASON_TOP_ARTISTS = 8
MAX_FAMILIAR = 250
LIFETIME_ARTISTS = 1000
LIFETIME_LOOKUPS = 300
SEED_ARTISTS = 15
SIMILAR_LIMIT = 60
MAX_DISCOVER = 150
MAX_LINKS = 600
GENRES_PER_ARTIST = 3
DISCOVER_FACTOR = 0.6
_GOLDEN_ANGLE = math.radians(137.508)
_SPIRAL_STEP = 110.0
_MIN_RADIUS = 40.0
_RADIUS_RANGE = 90.0


@dataclass
class _Island:
    name: str
    weight: float
    x: float
    y: float
    radius: float


def _spiral_point(index: int) -> tuple[float, float]:
    angle = index * _GOLDEN_ANGLE
    dist = _SPIRAL_STEP * math.sqrt(index)
    return round(dist * math.cos(angle), 2), round(dist * math.sin(angle), 2)


def _layout_islands(
    window_genres: list[tuple[str, float]],
    all_genres: list[tuple[str, float]],
    limit: int = MAX_GENRES,
) -> dict[str, _Island]:
    """Islands keyed by genre key, laid out by all-time rank so the spiral never moves between windows."""
    top = window_genres[:limit]
    all_rank = {genre_key(name): i for i, (name, _w) in enumerate(all_genres)}
    ordered = sorted(
        ((name, weight, all_rank.get(genre_key(name), len(all_rank) + i)) for i, (name, weight) in enumerate(top)),
        key=lambda t: (t[2], t[0]),
    )
    max_weight = max((w for _n, w, _r in ordered), default=0.0) or 1.0
    islands: dict[str, _Island] = {}
    for name, weight, rank in ordered:
        x, y = _spiral_point(rank)
        radius = _MIN_RADIUS + _RADIUS_RANGE * math.sqrt(max(weight, 0.0) / max_weight)
        islands[genre_key(name)] = _Island(name, weight, x, y, round(radius, 2))
    return islands


def _hash_fractions(clean: str) -> tuple[float, float]:
    digest = hashlib.sha1(clean.encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big") / 2**32, int.from_bytes(digest[4:8], "big") / 2**32


def _place(island: _Island, clean: str, familiar: bool) -> tuple[float, float]:
    angle_frac, dist_frac = _hash_fractions(clean)
    if familiar:
        dist = math.sqrt(dist_frac) * 0.75 * island.radius
    else:
        dist = (0.7 + 0.3 * dist_frac) * island.radius
    angle = angle_frac * 2 * math.pi
    return round(island.x + dist * math.cos(angle), 2), round(island.y + dist * math.sin(angle), 2)


def _memo_genres(memo: Optional[dict[str, list[str]]], db: Any, name: str, mbid: Optional[str]) -> list[str]:
    """``artist_genres`` shared across one build: the same artist is looked up once however often it appears."""
    return memo_artist_genres(memo, db, name, mbid, lookup=artist_genres)


def _assign_island(
    db: Any,
    islands: dict[str, _Island],
    hidden_genres: frozenset[str],
    name: str,
    mbid: Optional[str] = None,
    memo: Optional[dict[str, list[str]]] = None,
) -> Optional[_Island]:
    """The first of the artist's top genres that is on the map; None when it has none or one is hidden."""
    genres = _memo_genres(memo, db, name, mbid)[:GENRES_PER_ARTIST]
    keys = [genre_key(g) for g in genres]
    if any(k in hidden_genres for k in keys):
        return None
    return next((islands[k] for k in keys if k in islands), None)


def _library_ids(db: Any, cleans: set[str]) -> dict[str, tuple[str, Optional[str]]]:
    """Native library artist ``(id, discovery id)`` per clean name; the discovery id comes from the row's MBID."""
    names = sorted(c for c in cleans if c)
    found: dict[str, tuple[str, Optional[str]]] = {}
    try:
        with db._lock:
            for start in range(0, len(names), 500):
                chunk = names[start : start + 500]
                marks = ",".join("?" for _ in chunk)
                rows = db.conn.execute(
                    f"SELECT clean_name, id, mbid, foreign_artist_id FROM library_artists WHERE clean_name IN ({marks})",
                    chunk,
                ).fetchall()
                for r in rows:
                    mbid = str(r[2] or "").strip()
                    foreign = str(r[3] or "").strip()
                    found[str(r[0])] = (str(r[1]), f"musicbrainz:artist:{mbid}" if mbid else (foreign or None))
    except sqlite3.Error as exc:
        logger.warning("Taste map could not read library artist ids: %s", exc)
    return found


def _familiar_artists(
    db: Any,
    profile: TasteProfile,
    islands: dict[str, _Island],
    hidden_genres: frozenset[str],
    memo: Optional[dict[str, list[str]]] = None,
) -> dict[str, dict[str, Any]]:
    top = profile.artists[:MAX_FAMILIAR]
    best = max((w for _n, w in top), default=0.0) or 1.0
    out: dict[str, dict[str, Any]] = {}
    for name, weight in top:
        clean = clean_library_name(name)
        island = _assign_island(db, islands, hidden_genres, name, None, memo) if clean and clean not in out else None
        if island is None:
            continue
        x, y = _place(island, clean, True)
        out[clean] = _artist_row(clean, name, island, x, y, round(weight / best, 4))
    return out


def _artist_row(clean: str, name: str, island: _Island, x: float, y: float, weight: float) -> dict[str, Any]:
    return {
        "key": clean,
        "name": name,
        "genre": island.name,
        "x": x,
        "y": y,
        "weight": weight,
        "owned": False,
        "liked": False,
        "reason": None,
        "library_artist_id": None,
        "discovery_id": None,
    }


def _collect_similar(
    db: Any, discovery: Any, seeds: tuple[tuple[str, float], ...], config: Optional[Any] = None
) -> dict[str, list[SimilarArtist]]:
    """Each seed's full similar list keyed by seed clean name (drives the links and feeds the scorer)."""
    return {
        clean_library_name(seed): similar_artists(db, discovery, seed, limit=SIMILAR_LIMIT, config=config)
        for seed, _w in seeds
    }


def _library_clean_names(db: Any, cleans: set[str], config: Optional[Any] = None) -> set[str]:
    # Imported on use: for_me imports the API package, which imports this module.
    from trackseerr.for_me import _library_clean_names as lookup

    return lookup(db, cleans, config=config)


def _reason(seeds: tuple[str, ...]) -> str:
    return f"Like {seeds[0]} and {seeds[1]}" if len(seeds) >= 2 else f"Like {seeds[0]}" if seeds else "Similar to your taste"


def _discover_artists(
    db: Any,
    discovery: Any,
    seeds: tuple[tuple[str, float], ...],
    lists: dict[str, list[SimilarArtist]],
    familiar: dict[str, dict[str, Any]],
    profile: TasteProfile,
    view: FeedbackView,
    islands: dict[str, _Island],
    config: Optional[Any] = None,
    memo: Optional[dict[str, list[str]]] = None,
) -> dict[str, dict[str, Any]]:
    """Discovery artists in the recommendation scorer's order, each placed on the island of its first mapped genre."""
    picks = score_candidates(
        db,
        discovery,
        seeds,
        profile_genres=profile.genres,
        view=view,
        mode="balanced",
        limit=MAX_DISCOVER * 3,
        prepool=300,
        exclude=set(familiar),
        config=config,
        genre_memo=memo,
        similar_memo=dict(lists),
        drop=lambda cleans: _library_clean_names(db, cleans, config),
    )
    best = max((p.parts.total for p in picks), default=0.0)
    out: dict[str, dict[str, Any]] = {}
    for pick in picks:
        if len(out) >= MAX_DISCOVER:
            break
        clean = clean_library_name(pick.name)
        island = _assign_island(db, islands, view.hidden_genres, pick.name, pick.mbid, memo)
        if clean in out or island is None:
            continue
        x, y = _place(island, clean, False)
        weight = round(max(pick.parts.total, 0.0) / best * DISCOVER_FACTOR, 4) if best > 0 else 0.0
        row = _artist_row(clean, pick.name, island, x, y, weight)
        row["reason"] = _reason(pick.seeds)
        row["discovery_id"] = (
            f"musicbrainz:artist:{pick.mbid}" if pick.mbid else (f"deezer:artist:{pick.deezer_id}" if pick.deezer_id else None)
        )
        out[clean] = row
    return out


def _links(lists: dict[str, list[SimilarArtist]], on_map: set[str]) -> list[dict[str, Any]]:
    best: dict[tuple[str, str], float] = {}
    for seed, sims in lists.items():
        if seed not in on_map:
            continue
        for sim in sims:
            other = clean_library_name(sim.name)
            if other == seed or other not in on_map:
                continue
            pair = (min(seed, other), max(seed, other))
            best[pair] = max(best.get(pair, 0.0), float(sim.score))
    ranked = sorted(best.items(), key=lambda kv: (-kv[1], kv[0]))[:MAX_LINKS]
    return [{"a": a, "b": b, "score": round(score, 4)} for (a, b), score in ranked]


def _feedback_stamp(db: Any, user_id: str) -> str:
    """12-hex digest of the user's feedback (kind, key) and favourite artists (name, rating); changes on any edit."""
    try:
        data = db.list_discovery_feedback(user_id)
        favorites = db.list_favorite_artists(user_id)
    except sqlite3.Error as exc:
        logger.warning("Taste map could not read feedback for user %s: %s", user_id, exc)
        return "0"
    fed = sorted((str(kind), str(r.get("key") or "")) for kind, kind_rows in data.items() for r in kind_rows)
    favs = sorted((clean_library_name(str(a.get("name") or "")), int(a.get("rating") or 0)) for a in favorites)
    return hashlib.sha1(repr((fed, favs)).encode("utf-8")).hexdigest()[:12]


def _liked_keys(db: Any, user_id: str, view: FeedbackView) -> tuple[set[str], set[str]]:
    """(liked artist clean keys, liked genre keys): more-like-this and favourite artists, liked genres."""
    artists = {clean_library_name(n) for n in view.more_artists}
    try:
        data = db.list_discovery_feedback(user_id)
        favorites = db.list_favorite_artists(user_id)
    except sqlite3.Error as exc:
        logger.warning("Taste map could not read liked artists for user %s: %s", user_id, exc)
        return set(), set()
    genres = {str(r.get("key") or "") for r in data.get("like_genre", [])}
    artists |= {clean_library_name(str(a.get("name") or "")) for a in favorites if int(a.get("rating") or 0) > 0}
    artists.discard("")
    genres.discard("")
    return artists, genres


def _decorate_artists(
    db: Any,
    user_id: str,
    view: FeedbackView,
    artists: dict[str, dict[str, Any]],
    familiar_keys: set[str],
    config: Optional[Any] = None,
) -> set[str]:
    """Marks owned, library id and liked flags on ``artists`` in-place; returns liked genre keys."""
    owned = _library_clean_names(db, familiar_keys, config)
    ids = _library_ids(db, owned)
    for clean in owned:
        artists[clean]["owned"] = True
        artists[clean]["library_artist_id"], artists[clean]["discovery_id"] = ids.get(clean, (None, None))
    liked_artists, liked_genres = _liked_keys(db, user_id, view)
    for clean, row in artists.items():
        row["liked"] = clean in liked_artists
    return liked_genres


def _map_payload(
    islands: dict[str, _Island],
    liked_genres: set[str],
    artists: dict[str, dict[str, Any]],
    links: list[dict[str, Any]],
    window: str,
    profile_source: str,
    degraded: bool,
) -> dict[str, Any]:
    return {
        "genres": [
            {
                "name": i.name,
                "weight": i.weight,
                "x": i.x,
                "y": i.y,
                "radius": i.radius,
                "liked": key in liked_genres,
            }
            for key, i in islands.items()
        ],
        "artists": sorted(artists.values(), key=lambda a: (-a["weight"], a["key"])),
        "links": links,
        "window": window,
        "built_at": datetime.now(timezone.utc).isoformat(),
        "status": "ready",
        "profile_source": profile_source,
        "_degraded": degraded,
    }


def _all_profile(db: Any, user_id: str, view: FeedbackView) -> TasteProfile:
    """True listen-only all-time profile when the user has local plays; mixed fallback otherwise."""
    if _listens_summary(db, user_id)[0] > 0:
        return build_taste_profile(db, user_id, view, windows=WINDOWS["all"], fetch_remote=True, listens_only=True)
    return build_taste_profile(db, user_id, view, windows=None, fetch_remote=True)


def _season_profiles(
    db: Any,
    user_id: str,
    view: FeedbackView,
    month_ends: list[tuple[str, datetime]],
    genre_memo: dict[str, list[str]],
) -> list[TasteProfile]:
    """One trailing-season listen-only taste profile per ``(label, end_of_month)``."""
    return [
        build_taste_profile(
            db,
            user_id,
            view,
            now=end_of_month,
            windows=WINDOWS["time"],
            fetch_remote=False,
            listens_only=True,
            genre_memo=genre_memo,
        )
        for _label, end_of_month in month_ends
    ]


def _era_union(
    lists: list[list[tuple[str, float]]],
    top: int,
    key_fn: Callable[[str], str],
) -> list[tuple[str, float]]:
    """Union of each snapshot's top entries (normalised per snapshot), summed per key, best first."""
    totals: dict[str, float] = {}
    names: dict[str, str] = {}
    for entries in lists:
        head = entries[:top]
        best = max((w for _name, w in head), default=0.0)
        if best <= 0.0:
            continue
        for name, weight in head:
            if weight <= 0.0:
                continue
            key = key_fn(name)
            if not key:
                continue
            names.setdefault(key, name)
            totals[key] = totals.get(key, 0.0) + weight / best
    ranked = sorted(totals.items(), key=lambda kv: (-kv[1], kv[0]))
    return [(names[k], round(w, 4)) for k, w in ranked]


def _time_map_from_profiles(
    db: Any,
    user_id: str,
    view: FeedbackView,
    profiles: list[TasteProfile],
    memo: dict[str, list[str]],
    config: Optional[Any] = None,
) -> dict[str, Any]:
    """Build the through-time map from precomputed season profiles."""
    genres_raw = _era_union([list(p.genres) for p in profiles], SEASON_TOP_GENRES, genre_key)
    genres = [(name, w) for name, w in genres_raw if genre_key(name) not in view.hidden_genres][:MAX_TIME_GENRES]
    islands = _layout_islands(genres, genres, limit=MAX_TIME_GENRES)
    artists_union = _era_union([list(p.artists) for p in profiles], SEASON_TOP_ARTISTS, clean_library_name)
    synthetic = TasteProfile(artists=tuple(artists_union), genres=tuple(genres))
    artists = _familiar_artists(db, synthetic, islands, view.hidden_genres, memo)
    liked_genres = _decorate_artists(db, user_id, view, artists, set(artists), config)
    return _map_payload(islands, liked_genres, artists, [], "time", "personal", False)


def _compute_time_map(
    db: Any,
    user_id: str,
    config: Optional[Any] = None,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """Through-time map whose islands and familiar artists are the union of every season's peaks."""
    count, first_iso, _newest = _listens_summary(db, user_id)
    first_dt = _parse_utc(first_iso) if count > 0 and first_iso else None
    if first_dt is None:
        return _empty_map("time", status="ready")
    month_ends = _month_ends(first_dt, now or datetime.now(timezone.utc))
    if not month_ends:
        return _empty_map("time", status="ready")
    view = load_feedback(db, user_id)
    memo: dict[str, list[str]] = {}
    profiles = _season_profiles(db, user_id, view, month_ends, memo)
    return _time_map_from_profiles(db, user_id, view, profiles, memo, config)


def _lifetime_genre_totals(
    db: Any,
    rows: list[dict[str, Any]],
    view: FeedbackView,
) -> tuple[list[tuple[str, float]], list[tuple[str, str, str, float]]]:
    """Aggregate play counts by primary genre and collect eligible lifetime artist rows."""
    aggregated: dict[str, float] = {}
    display_names: dict[str, str] = {}
    for row in rows:
        name = str(row.get("artist") or "")
        plays = float(row.get("plays") or 0)
        clean = clean_library_name(name)
        if not clean or plays <= 0 or clean in view.hidden_artists:
            continue
        display_names.setdefault(clean, name)
        aggregated[clean] = aggregated.get(clean, 0.0) + plays
    ranked_artists = sorted(aggregated.items(), key=lambda kv: (-kv[1], kv[0]))
    memo: dict[str, list[str]] = {}
    genre_plays: dict[str, float] = {}
    genre_names: dict[str, str] = {}
    candidates: list[tuple[str, str, str, float]] = []
    for i, (clean, plays) in enumerate(ranked_artists):
        name = display_names[clean]
        genres = memo_artist_genres(
            memo, db, name, library_only=i >= LIFETIME_LOOKUPS, lookup=artist_genres
        )[:GENRES_PER_ARTIST]
        keys = [genre_key(g) for g in genres]
        if not genres or not keys[0] or any(k in view.hidden_genres for k in keys):
            continue
        pkey = keys[0]
        genre_plays[pkey] = genre_plays.get(pkey, 0.0) + plays
        genre_names.setdefault(pkey, genres[0])
        candidates.append((clean, name, pkey, plays))
    ranked = sorted(genre_plays.items(), key=lambda kv: (-kv[1], kv[0]))[:MAX_GENRES]
    return [(genre_names[k], plays) for k, plays in ranked], candidates


def _lifetime_artists(
    candidates: list[tuple[str, str, str, float]],
    islands: dict[str, _Island],
) -> dict[str, dict[str, Any]]:
    """Place the top lifetime artists whose primary genre is on the map on a sqrt play-count curve."""
    selected = [c for c in candidates if c[2] in islands][:MAX_FAMILIAR]
    max_plays = max((plays for _clean, _name, _pkey, plays in selected), default=0.0) or 1.0
    out: dict[str, dict[str, Any]] = {}
    for clean, name, pkey, plays in selected:
        island = islands[pkey]
        x, y = _place(island, clean, True)
        out[clean] = _artist_row(clean, name, island, x, y, round(math.sqrt(plays / max_plays), 4))
    return out


def _compute_lifetime(
    db: Any,
    user_id: str,
    view: FeedbackView,
    config: Optional[Any] = None,
) -> dict[str, Any]:
    """Play-count heat map of the user's whole listen history (no discover artists or links)."""
    rows = db.top_artists(user_id, "1970-01-01T00:00:00+00:00", limit=LIFETIME_ARTISTS)
    genres, candidates = _lifetime_genre_totals(db, rows, view)
    islands = _layout_islands(genres, genres)
    artists = _lifetime_artists(candidates, islands)
    liked_genres = _decorate_artists(db, user_id, view, artists, set(artists), config)
    return _map_payload(islands, liked_genres, artists, [], "all", "personal", False)


def _compute(db: Any, discovery: Any, user_id: str, window: str, config: Optional[Any] = None) -> dict[str, Any]:
    if window == "time":
        return _compute_time_map(db, user_id, config)
    view = load_feedback(db, user_id)
    if window == "all" and _listens_summary(db, user_id)[0] > 0:
        return _compute_lifetime(db, user_id, view, config)
    all_profile = _all_profile(db, user_id, view)
    profile = (
        all_profile
        if window == "all"
        else build_taste_profile(db, user_id, view, windows=WINDOWS[window], fetch_remote=True)
    )
    islands = _layout_islands(list(profile.genres), list(all_profile.genres))
    genre_memo: dict[str, list[str]] = {}
    familiar = _familiar_artists(db, profile, islands, view.hidden_genres, genre_memo)
    seeds = tuple(profile.artists[:SEED_ARTISTS])
    lists = _collect_similar(db, discovery, seeds, config)
    discover = _discover_artists(db, discovery, seeds, lists, familiar, profile, view, islands, config, genre_memo)
    artists = {**discover, **familiar}
    liked_genres = _decorate_artists(db, user_id, view, artists, set(familiar), config)
    return _map_payload(
        islands,
        liked_genres,
        artists,
        _links(lists, set(artists)),
        window,
        profile.source,
        any(not sims for sims in lists.values()),
    )


def _cache_key(db: Any, user_id: str, window: str) -> str:
    key = f"taste_map:v6:{user_id}:{window}:{_feedback_stamp(db, user_id)}"
    return f"{key}:{_listens_stamp(db, user_id)}" if window in ("all", "time") else key


def _build_and_store(
    db: Any, discovery: Any, user_id: str, window: str, cache_key: str, config: Optional[Any] = None
) -> dict[str, Any]:
    result = _compute(db, discovery, user_id, window, config)
    degraded = bool(result.pop("_degraded", False))
    ttl = DEGRADED_TTL_SECONDS if degraded else CACHE_TTL_SECONDS
    MbMetadataStore(db).put(cache_key, "taste_map", result, ttl)
    return result


def build_taste_map(
    db: Any, discovery: Any, user_id: str, window: str, config: Optional[Any] = None
) -> dict[str, Any]:
    """The user's taste map for ``window`` (30d, 365d, all or time); cached per user."""
    if window not in WINDOWS:
        raise ValueError(f"unknown taste map window: {window}")
    user_id = str(user_id)
    cache_key = _cache_key(db, user_id, window)
    hit, cached = MbMetadataStore(db).get(cache_key)
    if hit and isinstance(cached, dict):
        return cached
    return _build_and_store(db, discovery, user_id, window, cache_key, config)


_BUILDING: set[tuple[str, str]] = set()
_BUILDING_LOCK = threading.Lock()


def _empty_map(window: str, status: str = "building") -> dict[str, Any]:
    return {
        "genres": [],
        "artists": [],
        "links": [],
        "window": window,
        "built_at": datetime.now(timezone.utc).isoformat(),
        "status": status,
        "profile_source": "personal",
    }


_BUILD_ERRORS = (
    requests.RequestException,
    httpx.HTTPError,
    ImportListError,
    OSError,
    sqlite3.Error,
    ValueError,
    KeyError,
    TypeError,
)


def start_taste_map_build(
    db: Any, discovery: Any, user_id: str, window: str, config: Optional[Any] = None
) -> bool:
    """Starts one single-flight background build; False when one is already running or the map is cached."""
    if window not in WINDOWS:
        raise ValueError(f"unknown taste map window: {window}")
    user_id = str(user_id)
    cache_key = _cache_key(db, user_id, window)
    hit, cached = MbMetadataStore(db).get(cache_key)
    if hit and isinstance(cached, dict):
        return False
    flight = (user_id, window)
    with _BUILDING_LOCK:
        if flight in _BUILDING:
            return False
        _BUILDING.add(flight)

    def _run() -> None:
        try:
            _build_and_store(db, discovery, user_id, window, cache_key, config)
        except _BUILD_ERRORS as exc:
            logger.warning("Taste map build failed for user %s (%s): %s", user_id, window, exc)
        finally:
            with _BUILDING_LOCK:
                _BUILDING.discard(flight)

    threading.Thread(target=_run, name=f"taste-map-{user_id}-{window}", daemon=True).start()
    return True


def warm_taste_map(
    db: Any, discovery: Any, user_id: str, window: str = "365d", config: Optional[Any] = None
) -> bool:
    """Builds the map now (blocking) when it is not cached and no build is running; True if it built."""
    if window not in WINDOWS:
        raise ValueError(f"unknown taste map window: {window}")
    user_id = str(user_id)
    cache_key = _cache_key(db, user_id, window)
    hit, cached = MbMetadataStore(db).get(cache_key)
    if hit and isinstance(cached, dict):
        return False
    flight = (user_id, window)
    with _BUILDING_LOCK:
        if flight in _BUILDING:
            return False
        _BUILDING.add(flight)
    try:
        _build_and_store(db, discovery, user_id, window, cache_key, config)
    finally:
        with _BUILDING_LOCK:
            _BUILDING.discard(flight)
    return True


def share_taste_map(db: Any, source_user_id: str, target_user_id: str, window: str) -> bool:
    """Copies one user's cached map to another (library-fallback users share one build); True if it copied.

    Does nothing when the target already has a cached map or is building one, or the source has none.
    """
    if window not in WINDOWS:
        raise ValueError(f"unknown taste map window: {window}")
    store = MbMetadataStore(db)
    target_key = _cache_key(db, str(target_user_id), window)
    hit, cached = store.get(target_key)
    if hit and isinstance(cached, dict):
        return False
    hit, source = store.get(_cache_key(db, str(source_user_id), window))
    if not hit or not isinstance(source, dict):
        return False
    with _BUILDING_LOCK:
        if (str(target_user_id), window) in _BUILDING:
            return False
        store.put(target_key, "taste_map", source, CACHE_TTL_SECONDS)
    return True


def get_taste_map(
    db: Any, discovery: Any, user_id: str, window: str, config: Optional[Any] = None
) -> dict[str, Any]:
    """Cached map when there is one; otherwise starts one single-flight background build and says ``building``."""
    if window not in WINDOWS:
        raise ValueError(f"unknown taste map window: {window}")
    user_id = str(user_id)
    cache_key = _cache_key(db, user_id, window)
    hit, cached = MbMetadataStore(db).get(cache_key)
    if hit and isinstance(cached, dict):
        return {**cached, "status": "ready"}
    start_taste_map_build(db, discovery, user_id, window, config)
    return _empty_map(window)


# --------------------------------------------------------------------------------------------------------------
# Monthly taste-map timeline (trailing 3-month season snapshots, keyed to the time map's islands & artists)
# --------------------------------------------------------------------------------------------------------------

TIMELINE_WINDOWS: tuple[tuple[int, float], ...] = ((90, 1.0),)
_TIMELINE_BUILDING: set[str] = set()


def _listens_summary(db: Any, user_id: str) -> tuple[int, Optional[str], Optional[str]]:
    """``(count, first_played_at, newest_played_at)`` for the user's recorded listens."""
    uid = str(user_id)
    try:
        with db._lock:
            row = db.conn.execute(
                """
                SELECT
                    COUNT(*),
                    (SELECT played_at FROM user_listens WHERE user_id = ? ORDER BY julianday(played_at) ASC LIMIT 1),
                    (SELECT played_at FROM user_listens WHERE user_id = ? ORDER BY julianday(played_at) DESC LIMIT 1)
                FROM user_listens WHERE user_id = ?
                """,
                (uid, uid, uid),
            ).fetchone()
    except sqlite3.Error as exc:
        logger.warning("Taste map timeline could not read listens summary for user %s: %s", user_id, exc)
        return 0, None, None
    if not row:
        return 0, None, None
    return int(row[0] or 0), (str(row[1]) if row[1] else None), (str(row[2]) if row[2] else None)


def _listens_stamp(db: Any, user_id: str) -> str:
    """12-hex digest of the user's listen count and newest listen time; changes on any import or new play."""
    count, _first, newest = _listens_summary(db, user_id)
    return hashlib.sha1(f"{count}:{newest or ''}".encode("utf-8")).hexdigest()[:12]


def _timeline_cache_key(db: Any, user_id: str) -> str:
    return f"taste_map_timeline:v2:{user_id}:{_feedback_stamp(db, user_id)}:{_listens_stamp(db, user_id)}"


def _empty_timeline(status: str = "building") -> dict[str, Any]:
    return {
        "months": [],
        "genres": {},
        "artists": {},
        "built_at": datetime.now(timezone.utc).isoformat(),
        "status": status,
    }


def _parse_utc(value: str) -> Optional[datetime]:
    text = value.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _month_ends(start: datetime, end: datetime) -> list[tuple[str, datetime]]:
    """Every ``("YYYY-MM", end_of_month_utc)`` from ``start``'s month through ``end``'s month inclusive."""
    y, m = start.year, start.month
    end_ym = (end.year, end.month)
    out: list[tuple[str, datetime]] = []
    while (y, m) <= end_ym:
        last_day = calendar.monthrange(y, m)[1]
        out.append((f"{y:04d}-{m:02d}", datetime(y, m, last_day, 23, 59, 59, tzinfo=timezone.utc)))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def _append_normalised(series: dict[str, list[float]], raw: dict[str, float], keys: list[str]) -> None:
    """Append one snapshot's weights normalised to [0, 1] against the largest present weight, rounded to 3 decimals."""
    vals = {k: max(raw.get(k, 0.0), 0.0) for k in keys}
    best = max(vals.values(), default=0.0)
    for key in keys:
        weight = vals[key]
        series[key].append(round(weight / best, 3) if best > 0.0 and weight > 0.0 else 0.0)


def _all_time_keys(all_map: dict[str, Any]) -> tuple[list[str], list[str]]:
    """``(genre_keys, familiar_artist_keys)`` from an all-time map payload (discover-only artists excluded).

    ``TasteMapGenre`` carries ``name`` with no separate key field, so genres are keyed by ``genre_key(name)`` —
    the exact identity ``_layout_islands`` uses.
    """
    genre_keys: list[str] = []
    seen_genres: set[str] = set()
    for genre in all_map.get("genres") or []:
        key = genre_key(genre.get("name"))
        if key and key not in seen_genres:
            seen_genres.add(key)
            genre_keys.append(key)
    artist_keys: list[str] = []
    seen_artists: set[str] = set()
    for artist in all_map.get("artists") or []:
        if artist.get("reason") is not None:
            continue
        key = str(artist.get("key") or "")
        if key and key not in seen_artists:
            seen_artists.add(key)
            artist_keys.append(key)
    return genre_keys, artist_keys


def _compute_timeline(
    db: Any,
    discovery: Any,
    user_id: str,
    config: Optional[Any] = None,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """Monthly trailing 3-month season taste weights for every island and artist on the user's time map."""
    count, first_iso, _newest = _listens_summary(db, user_id)
    first_dt = _parse_utc(first_iso) if count > 0 and first_iso else None
    if first_dt is None:
        return _empty_timeline("ready")
    month_ends = _month_ends(first_dt, now or datetime.now(timezone.utc))
    if not month_ends:
        return _empty_timeline("ready")
    view = load_feedback(db, user_id)
    genre_memo: dict[str, list[str]] = {}
    profiles = _season_profiles(db, user_id, view, month_ends, genre_memo)
    time_cache_key = _cache_key(db, str(user_id), "time")
    hit, cached = MbMetadataStore(db).get(time_cache_key)
    if hit and isinstance(cached, dict):
        time_map = cached
    else:
        time_map = _time_map_from_profiles(db, str(user_id), view, profiles, genre_memo, config)
        store_payload = dict(time_map)
        store_payload.pop("_degraded", None)
        MbMetadataStore(db).put(time_cache_key, "taste_map", store_payload, CACHE_TTL_SECONDS)
    genre_keys, artist_keys = _all_time_keys(time_map)
    genre_series: dict[str, list[float]] = {k: [] for k in genre_keys}
    artist_series: dict[str, list[float]] = {k: [] for k in artist_keys}
    for profile in profiles:
        genre_raw = {genre_key(name): weight for name, weight in profile.genres}
        artist_raw = {clean_library_name(name): weight for name, weight in profile.artists}
        _append_normalised(genre_series, genre_raw, genre_keys)
        _append_normalised(artist_series, artist_raw, artist_keys)
    return {
        "months": [label for label, _dt in month_ends],
        "genres": genre_series,
        "artists": artist_series,
        "built_at": datetime.now(timezone.utc).isoformat(),
        "status": "ready",
    }


def _build_and_store_timeline(
    db: Any,
    discovery: Any,
    user_id: str,
    cache_key: str,
    config: Optional[Any] = None,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    result = _compute_timeline(db, discovery, user_id, config, now=now)
    MbMetadataStore(db).put(cache_key, "taste_map_timeline", result, CACHE_TTL_SECONDS)
    return result


def build_taste_map_timeline(
    db: Any,
    discovery: Any,
    user_id: str,
    config: Optional[Any] = None,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """The user's monthly taste-map timeline; cached until their feedback or listens change."""
    user_id = str(user_id)
    cache_key = _timeline_cache_key(db, user_id)
    hit, cached = MbMetadataStore(db).get(cache_key)
    if hit and isinstance(cached, dict):
        return cached
    return _build_and_store_timeline(db, discovery, user_id, cache_key, config, now=now)


def start_taste_map_timeline_build(
    db: Any, discovery: Any, user_id: str, config: Optional[Any] = None
) -> bool:
    """Starts one single-flight background timeline build; False when already running or cached."""
    user_id = str(user_id)
    cache_key = _timeline_cache_key(db, user_id)
    hit, cached = MbMetadataStore(db).get(cache_key)
    if hit and isinstance(cached, dict):
        return False
    with _BUILDING_LOCK:
        if user_id in _TIMELINE_BUILDING:
            return False
        _TIMELINE_BUILDING.add(user_id)

    def _run() -> None:
        try:
            _build_and_store_timeline(db, discovery, user_id, cache_key, config)
        except _BUILD_ERRORS as exc:
            logger.warning("Taste map timeline build failed for user %s: %s", user_id, exc)
        finally:
            with _BUILDING_LOCK:
                _TIMELINE_BUILDING.discard(user_id)

    threading.Thread(target=_run, name=f"taste-map-timeline-{user_id}", daemon=True).start()
    return True


def get_taste_map_timeline(
    db: Any, discovery: Any, user_id: str, config: Optional[Any] = None
) -> dict[str, Any]:
    """Cached timeline when ready; otherwise starts one single-flight background build and says ``building``."""
    user_id = str(user_id)
    cache_key = _timeline_cache_key(db, user_id)
    hit, cached = MbMetadataStore(db).get(cache_key)
    if hit and isinstance(cached, dict):
        return {**cached, "status": "ready"}
    start_taste_map_timeline_build(db, discovery, user_id, config)
    return _empty_timeline("building")
