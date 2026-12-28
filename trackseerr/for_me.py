"""Per-user "For Me" recommendation rows, built from listening history and the local library."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
import json
import logging
import random
import sqlite3
import threading
from typing import Any, Optional

import httpx
import requests

from trackseerr import lidarr_library, recommend
from trackseerr.api.routes.calendar import _collect_calendar_items
from trackseerr.api.routes.discovery import _gateway_core_client
from trackseerr.clients.discovery import DiscoveryUpstreamError
from trackseerr.clients.import_lists.base import ImportListItem
from trackseerr.clients.lidarr import LidarrApiError
from trackseerr.artist_fame import FameBudget, fame as fame_of
from trackseerr.artist_popularity import listener_counts
from trackseerr.artist_genres import artist_genres, genres_adjacent, genres_hit, memo_artist_genres
from trackseerr.clients.import_lists.base import ImportListError
from trackseerr.discovery_feedback import FeedbackView, filter_rows, item_mbid, load_feedback
from trackseerr.exclusions import find_exclusion
from trackseerr.library_availability import get_item_availability
from trackseerr.library_manager import MODE_LIDARR, build_lidarr_client, get_library_mode
from trackseerr.library_monitoring import album_in_metadata_profile, normalize_secondary_types
from trackseerr.lidarr_release import titles_match
from trackseerr.listening_playlists import lastfm_top_tracks, listenbrainz_picks, listenbrainz_recommendations
from trackseerr.artist_photos import artist_photo
from trackseerr.similar_artists import (
    _cached_mbid,
    artist_picture,
    cached_artist_picture,
    resolve_discovery_artist,
    similar_artists,
)
from trackseerr.storage_common import clean_library_name
from trackseerr.taste_profile import TasteProfile, build_taste_profile
from trackseerr.text_fold import genre_key

logger = logging.getLogger(__name__)

ROW_LIMIT = 50
_PICTURE_LOOKUPS_PER_ROW = ROW_LIMIT // 2
_NOW_ROW_LIMIT = 12
STALE_AFTER = timedelta(hours=12)
# Bump whenever Discover row building changes meaningfully, so every saved page is rebuilt after an update.
SNAPSHOT_VERSION = 3

_BECAUSE_LIMIT = 3
_LISTEN_WINDOW_DAYS = 30
_NOW_WINDOW = timedelta(minutes=30)
_NEW_PAST_DAYS = 14
_SOON_FUTURE_DAYS = 90
_RELATED_FETCH_LIMIT = 60
_SIMILAR_SEED_LIMIT = 15
SPOTLIGHT_ROWS = 2
_SPOTLIGHT_HISTORY = 10
_SPOTLIGHT_PLAY_DAYS = 90
_SPOTLIGHT_DOWNLOAD_DAYS = 30
_SPOTLIGHT_MAX_ATTEMPTS = 4

_USER_LOCKS_GUARD = threading.Lock()
_USER_LOCKS: dict[str, threading.Lock] = {}


def _user_lock(user_id: str) -> threading.Lock:
    with _USER_LOCKS_GUARD:
        lock = _USER_LOCKS.get(user_id)
        if lock is None:
            lock = threading.Lock()
            _USER_LOCKS[user_id] = lock
        return lock


def _parse_iso_dt(value: Any) -> Optional[datetime]:
    if not value:
        return None
    raw = str(value).strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def artist_discovery_id(
    discovery: Any,
    artist_name: str,
    cache: Optional[dict[str, Optional[str]]] = None,
) -> Optional[str]:
    key = clean_library_name(artist_name)
    if cache is not None and key in cache:
        return cache[key]
    try:
        found = discovery.search_artist(artist_name)
    except (requests.RequestException, ValueError) as exc:
        logger.warning("For Me artist Deezer search failed for '%s': %s", artist_name, exc)
        found = None
    result: Optional[str] = None
    if isinstance(found, dict):
        raw = str(found.get("id") or "")
        num = raw.rsplit(":", 1)[-1]
        if num.isdigit():
            result = f"deezer:artist:{num}"
    if cache is not None:
        cache[key] = result
    return result


def _similar_rels(
    db: Any, discovery: Any, seed: str, config: Optional[Any], cache_only: bool = False
) -> list[dict[str, Any]]:
    """Similar artists for ``seed`` from the shared provider chain, as plain candidate dicts."""
    extra = {"cache_only": True} if cache_only else {}
    found = similar_artists(db, discovery, seed, limit=_RELATED_FETCH_LIMIT, config=config, **extra)
    return [
        {
            "name": a.name,
            "mbid": a.mbid or "",
            "deezer_id": a.deezer_id or "",
            "picture": a.picture,
            "relation": a.relation,
            "seed": seed,
        }
        for a in found
    ]


@dataclass
class _RowCtx:
    """Shared state for one build of the artist rows: taste, feedback and the lookup memos."""

    profile_genres: list[tuple[str, float]]
    view: FeedbackView
    config: Any
    genre_memo: dict[str, list[str]] = field(default_factory=dict)
    similar_memo: dict[str, list[Any]] = field(default_factory=dict)
    cache_only: bool = False
    fame_budget: FameBudget = field(default_factory=FameBudget)  # live fame lookups left for this whole build
    pictures: dict[str, Optional[str]] = field(default_factory=dict)  # artist_picture results, shared by every row
    cf_artists: dict[str, float] = field(default_factory=dict)  # clean artist -> 0..1 from the listener's ListenBrainz picks
    rested: frozenset[str] = frozenset()  # clean names resting after being shown without interest (see discover_event_store)
    fresh: frozenset[str] = frozenset()  # clean names first shown in the last 24 hours (small scorer bonus)
    feedback_sets: dict[str, Any] = field(default_factory=dict)  # lazily filled once per build by recommend's scorer
    first_hop: list[recommend.Pick] = field(default_factory=list)  # every pick scored for the because/genre/similar rows (feeds "Further out")


def _scored_rels(
    db: Any,
    discovery: Any,
    seeds: list[tuple[str, float]],
    ctx: _RowCtx,
    *,
    mode: recommend.Mode,
    exclude: set[str],
    limit: int,
    min_picks: Optional[int] = None,
    popularity: bool = False,
    prepool: Optional[int] = None,
    feed: bool = False,
) -> list[dict[str, Any]]:
    """Recommendation-scorer picks for ``seeds`` as the plain candidate dicts the row filters expect.

    Artists resting after repeated unclicked views are left out. ``feed=True`` orders the picks close first,
    drifting further as the list goes on (``recommend.feed_order``).
    """
    picks = recommend.score_candidates(
        db,
        discovery,
        seeds,
        profile_genres=ctx.profile_genres,
        view=ctx.view,
        mode=mode,
        limit=limit,
        exclude=exclude | ctx.rested,
        config=ctx.config,
        cache_only=ctx.cache_only,
        genre_memo=ctx.genre_memo,
        similar_memo=ctx.similar_memo,
        per_seed=_RELATED_FETCH_LIMIT,
        drop=lambda cleans: _library_clean_names(db, cleans, config=ctx.config),
        min_picks=min_picks,
        popularity=popularity,
        prepool=prepool,
        cf_artists=ctx.cf_artists,
        fresh_keys=ctx.fresh,
        feedback_sets=ctx.feedback_sets,
        fame_budget=ctx.fame_budget,
    )
    ctx.first_hop.extend(picks)
    if feed:
        by_key = {recommend.pick_key(p): p for p in picks}
        ordered = recommend.feed_order(
            [recommend.reweight(p, mode, "close") for p in picks], [recommend.reweight(p, mode, "deeper") for p in picks]
        )
        picks = [by_key[recommend.pick_key(p)] for p in ordered]
    return [
        {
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
        }
        for pick in picks
    ]


_RELATION_REASONS = {
    "member": "Member of {seed}",
    "band": "{seed}'s band",
    "subgroup": "Related to {seed}",
    "collaboration": "Worked with {seed}",
}


def _reason_for(rel: dict[str, Any]) -> Optional[str]:
    """Why a candidate is shown: which seed artist(s) it came from and how they are related."""
    seeds = [str(s) for s in rel.get("seeds") or [] if s]
    if len(seeds) >= 2:
        return f"Like {seeds[0]} and {seeds[1]}"
    seed = str(rel.get("seed") or "").strip() or (seeds[0] if seeds else "")
    if not seed:
        return None
    return _RELATION_REASONS.get(str(rel.get("relation") or ""), "Like {seed}").format(seed=seed)


def _artist_card(card_id: str, name: str, picture: Optional[str], reason: Optional[str] = None) -> dict[str, Any]:
    card: dict[str, Any] = {
        "id": card_id,
        "item_type": "artist",
        "title": name,
        "artist": name,
        "cover_url": picture,
        "artist_discovery_id": card_id,
    }
    if reason:
        card["reason"] = reason
    return card


def _in_native_library(db: Any, rel: dict[str, Any]) -> bool:
    mbid = str(rel.get("mbid") or "").strip()
    deezer_id = str(rel.get("deezer_id") or "").strip()
    if mbid and db.get_library_artist_by_foreign_id(f"musicbrainz:artist:{mbid}") is not None:
        return True
    return bool(deezer_id and db.get_library_artist_by_foreign_id(f"deezer:artist:{deezer_id}") is not None)


def _cached_discography_cover(db: Any, mbid: str) -> Optional[str]:
    """Front cover (Cover Art Archive) of the first cached album release group, or None. Never calls the network."""
    from trackseerr.mb_metadata_store import get_shared_enricher

    enricher = get_shared_enricher(db)
    store = getattr(enricher, "_store", None)
    clean = store.resolve_redirect(mbid) if store is not None else mbid
    hit, groups = enricher._lookup(f"discography:{clean.lower()}")
    if not hit or not isinstance(groups, list):
        return None
    usable = [g for g in groups if isinstance(g, dict) and g.get("id")]
    albums = [g for g in usable if str(g.get("album_type") or "album") not in ("single", "ep", "compilation")]
    first = (albums or usable or [None])[0]
    return f"https://coverartarchive.org/release-group/{first['id']}/front-250" if first else None


def _card_picture(
    db: Any,
    discovery: Any,
    rel: dict[str, Any],
    name: str,
    mbid: str,
    lookup: bool,
    pictures: dict[str, Optional[str]],
    spent: Optional[list[int]] = None,
) -> Optional[str]:
    """Picture for an MBID card: the candidate's own, the cached Commons photo, the cached discography cover, the
    cached top-track cover, then (``lookup`` only) a network ``artist_picture`` call. Only that last, uncached call
    counts toward ``spent``."""
    picture = rel.get("picture") or artist_photo(db, mbid, allow_network=False) or _cached_discography_cover(db, mbid)
    if picture:
        return picture
    if mbid not in pictures:
        hit, cover = cached_artist_picture(db, mbid)
        if hit:
            pictures[mbid] = cover
        elif lookup:
            if spent is not None:
                spent[0] += 1
            pictures[mbid] = artist_picture(db, discovery, name, mbid)
        else:
            return None
    return pictures[mbid]


def _candidate_card(
    db: Any, discovery: Any, rel: dict[str, Any], name: str, resolve: bool = True,
    pictures: Optional[dict[str, Optional[str]]] = None, lookup_picture: bool = True, spent: Optional[list[int]] = None,
) -> Optional[dict[str, Any]]:
    """Build the artist card for a kept candidate, resolving a discovery id when it has no Deezer id.

    ``resolve=False`` uses only data already on the candidate (no network or cache-miss work).
    ``pictures`` memoises ``artist_picture`` across cards; ``lookup_picture=False`` never calls it (cards keep no picture).
    """
    deezer_id = str(rel.get("deezer_id") or "").strip()
    if deezer_id:
        return _artist_card(f"deezer:artist:{deezer_id}", name, rel.get("picture"), _reason_for(rel))
    mbid = str(rel.get("mbid") or "").strip()
    if mbid:
        if resolve:
            picture = _card_picture(
                db, discovery, rel, name, mbid, lookup_picture, {} if pictures is None else pictures, spent
            )
        else:
            picture = rel.get("picture")
        return _artist_card(f"musicbrainz:artist:{mbid}", name, picture, _reason_for(rel))
    if not resolve:
        return None
    resolved = resolve_discovery_artist(discovery, name)
    if not resolved or not resolved.get("id"):
        return None
    return _artist_card(str(resolved["id"]), name, resolved.get("picture") or rel.get("picture"), _reason_for(rel))


def _lidarr_snapshot_rows(db: Any, kind: str, config: Optional[Any] = None) -> list[Any]:
    """Return cached Lidarr snapshot rows for ``kind`` ('artists' or 'albums'), or ``[]`` on error."""
    client = build_lidarr_client(db, config)
    if client is None:
        return []
    try:
        return lidarr_library.snapshot(kind, client)
    except (LidarrApiError, requests.RequestException, httpx.HTTPError) as exc:
        logger.warning("Lidarr %s snapshot failed for For Me: %s", kind, exc)
        return []


def _library_clean_names(db: Any, clean_names: set[str], config: Optional[Any] = None) -> set[str]:
    """Batched lookup of clean artist names present in the active library (native or Lidarr)."""
    names = sorted(n for n in clean_names if n)
    if not names:
        return set()
    if get_library_mode(db) == MODE_LIDARR:
        wanted = set(names)
        found: set[str] = set()
        for row in _lidarr_snapshot_rows(db, "artists", config=config):
            rec = row.record
            clean = str(rec.get("clean_name") or clean_library_name(str(rec.get("name") or "")))
            if clean and clean in wanted:
                found.add(clean)
        return found
    found = set()
    try:
        with db._lock:
            for start in range(0, len(names), 500):
                chunk = names[start : start + 500]
                marks = ",".join("?" for _ in chunk)
                rows = db.conn.execute(
                    f"SELECT clean_name FROM library_artists WHERE clean_name IN ({marks})",
                    chunk,
                ).fetchall()
                for row in rows:
                    found.add(str(row[0]))
    except sqlite3.Error as exc:
        logger.warning("Could not look up library artists for For Me filter: %s", exc)
    return found


def _filter_artist_candidates(
    db: Any,
    discovery: Any,
    candidates: list[dict[str, Any]],
    seed_clean: set[str],
    seen_clean: Optional[set[str]],
    config: Optional[Any] = None,
    resolve: bool = True,
    limit: int = ROW_LIMIT,
    pictures: Optional[dict[str, Optional[str]]] = None,
) -> list[dict[str, Any]]:
    """Cards for the candidates that survive the library, seen and exclusion filters.

    At most ``ROW_LIMIT // 2`` uncached ``artist_picture`` network lookups are made per row; cached covers are free; ``pictures`` is the build-wide memo of those lookups.
    """
    clean_by_idx: list[str] = []
    candidate_cleans: set[str] = set()
    for rel in candidates:
        clean = clean_library_name(str(rel.get("name") or ""))
        clean_by_idx.append(clean)
        if clean:
            candidate_cleans.add(clean)
    is_lidarr = get_library_mode(db) == MODE_LIDARR
    lib_cleans = _library_clean_names(db, candidate_cleans, config=config)

    kept: list[dict[str, Any]] = []
    local_seen: set[str] = set()
    spent = [0]  # uncached picture lookups made so far in this row
    for rel, clean in zip(candidates, clean_by_idx):
        name = str(rel.get("name") or "").strip()
        if not name or not clean:
            continue
        if clean in seed_clean or clean in lib_cleans or clean in local_seen:
            continue
        if seen_clean is not None and clean in seen_clean:
            continue
        if not is_lidarr and _in_native_library(db, rel):
            continue
        if find_exclusion(db, artist=name) is not None:
            continue
        card = _candidate_card(
            db, discovery, rel, name, resolve=resolve, pictures=pictures,
            lookup_picture=spent[0] < _PICTURE_LOOKUPS_PER_ROW, spent=spent,
        )
        if card is None:
            continue
        local_seen.add(clean)
        if seen_clean is not None:
            seen_clean.add(clean)
        kept.append(card)
        if len(kept) >= limit:
            break
    return kept


def derive_release_status(
    release_date: Any,
    status: Optional[str],
    today: Optional[date] = None,
) -> Optional[str]:
    """Compute ``release_status`` (downloaded/partial/upcoming/missing) from release date and item status."""
    norm_status = str(status or "").strip().lower()
    if norm_status in ("downloaded", "in_library", "available", "cutoff_unmet"):
        return "downloaded"
    if norm_status == "partial":
        return "partial"
    raw_date = str(release_date or "").strip()
    try:
        rel_date = date.fromisoformat(raw_date[:10])
    except ValueError:
        return None
    ref_today = today if today is not None else datetime.now(timezone.utc).date()
    return "upcoming" if rel_date > ref_today else "missing"


def _map_release_entry(item: Any, today: date) -> Optional[tuple[date, dict[str, Any]]]:
    title = str(item.title or "").strip()
    if not title or title.lower() == "[unknown]":
        return None
    raw_date = str(item.release_date or "")
    try:
        rel_date = date.fromisoformat(raw_date[:10])
    except ValueError:
        return None
    if abs((rel_date - today).days) > 365:
        return None
    return (
        rel_date,
        {
            "id": f"library:album:{item.id}",
            "item_type": "album",
            "title": item.title,
            "artist": item.artist_name,
            "cover_url": item.cover_url,
            "release_date": item.release_date,
            "release_status": derive_release_status(item.release_date, item.status, today=today),
            "library_artist_id": item.artist_id,
        },
    )


def _decode_secondary_types(raw: Any) -> Optional[list[str]]:
    if raw is None:
        return None
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    return normalize_secondary_types(raw)


def _albums_in_profile(db: Any, album_ids: list[str]) -> set[str]:
    if not album_ids:
        return set()
    rows: list[Any] = []
    try:
        with db._lock:
            conn = db.conn
            for i in range(0, len(album_ids), 500):
                chunk = album_ids[i : i + 500]
                placeholders = ",".join("?" for _ in chunk)
                rows.extend(
                    conn.execute(
                        f"SELECT al.id, al.album_type, al.secondary_types, ar.metadata_profile_id "
                        f"FROM library_albums al JOIN library_artists ar ON ar.id = al.artist_id "
                        f"WHERE al.id IN ({placeholders})",
                        chunk,
                    ).fetchall()
                )
    except sqlite3.Error as exc:
        logger.warning("For Me profile filter query failed: %s", exc)
        return set(album_ids)

    profiles: dict[Optional[str], Any] = {None: None}
    allowed: set[str] = set()
    for row in rows:
        pid = row["metadata_profile_id"]
        if pid not in profiles:
            profiles[pid] = db.get_metadata_profile(pid)
        secondary = _decode_secondary_types(row["secondary_types"])
        if album_in_metadata_profile(profiles[pid], row["album_type"], secondary):
            allowed.add(str(row["id"]))
    return allowed


def resolve_album_discovery(discovery: Any, artist: str, title: str) -> Optional[dict[str, Any]]:
    target_artist = clean_library_name(artist)
    try:
        results = discovery.search(f"{artist} {title}", "album", limit=3) or []
    except (requests.RequestException, ValueError) as exc:
        logger.warning("For Me album Deezer search failed for '%s - %s': %s", artist, title, exc)
        return None
    for res in results:
        if not isinstance(res, dict):
            continue
        res_id = str(res.get("id") or "")
        if not (
            res_id.startswith("deezer:album:")
            or res_id.startswith("itunes:album:")
            or res_id.startswith("musicbrainz:release-group:")
        ):
            continue
        if clean_library_name(str(res.get("artist") or "")) == target_artist and titles_match(
            res.get("title"), title
        ):
            return res
    return None


def resolve_album_discovery_id(discovery: Any, artist: str, title: str) -> Optional[str]:
    matched = resolve_album_discovery(discovery, artist, title)
    return str(matched["id"]) if matched is not None else None


_CAA_RELEASE_GROUP_COVER = "https://coverartarchive.org/release-group/{}/front-250"


def _catalog_release_groups(db: Any, entries: list[dict[str, Any]]) -> dict[str, tuple[str, Optional[str]]]:
    """``{library album id: (release group MBID, artist MBID)}`` for calendar entries the native catalog already links.

    Lidarr-mode ids are not catalog ids, so this is empty there.
    """
    if get_library_mode(db) == MODE_LIDARR:
        return {}
    prefix = "library:album:"
    ids = sorted({str(e["id"])[len(prefix):] for e in entries if str(e.get("id") or "").startswith(prefix)})
    found: dict[str, tuple[str, Optional[str]]] = {}
    try:
        with db._lock:
            for start in range(0, len(ids), 500):
                chunk = ids[start : start + 500]
                marks = ",".join("?" for _ in chunk)
                rows = db.conn.execute(
                    "SELECT al.id, al.mb_release_group_id, ar.mbid FROM library_albums al "
                    f"LEFT JOIN library_artists ar ON ar.id = al.artist_id WHERE al.id IN ({marks})",
                    chunk,
                ).fetchall()
                for row in rows:
                    rg = str(row[1] or "").strip()
                    if rg:
                        found[str(row[0])] = (rg, str(row[2] or "").strip() or None)
    except sqlite3.Error as exc:
        logger.warning("Could not read catalog release groups for For Me release rows: %s", exc)
    return found


def _mb_search_release_group(db: Any, artist: str, title: str) -> Optional[dict[str, Any]]:
    """The MusicBrainz release group that confidently matches ``artist`` and ``title`` (same folded artist name and
    matching title), or None. The enricher caches both hits and misses."""
    from trackseerr.mb_metadata_store import get_shared_enricher

    if not artist.strip() or not title.strip():
        return None
    try:
        results = get_shared_enricher(db).search_release_groups(artist, title, limit=5)
    except (requests.RequestException, ValueError) as exc:
        logger.warning("For Me MusicBrainz release group search failed for '%s - %s': %s", artist, title, exc)
        return None
    target = clean_library_name(artist)
    for res in results or []:
        if not isinstance(res, dict) or not res.get("id"):
            continue
        if clean_library_name(str(res.get("artist_credit") or "")) == target and titles_match(res.get("title"), title):
            return res
    return None


def _attach_musicbrainz_album(entry: dict[str, Any], rg_id: str, artist_mbid: Optional[str]) -> None:
    ref = f"musicbrainz:release-group:{rg_id}"
    entry["id"] = ref
    entry["album_discovery_id"] = ref
    if not entry.get("cover_url"):
        entry["cover_url"] = _CAA_RELEASE_GROUP_COVER.format(rg_id)
    if artist_mbid:
        entry["artist_discovery_id"] = f"musicbrainz:artist:{artist_mbid}"
    entry.pop("library_artist_id", None)


def _attach_album_discovery_ids(
    entries: list[dict[str, Any]],
    discovery: Any,
    artist_cache: Optional[dict[str, Optional[str]]] = None,
    db: Any = None,
) -> list[dict[str, Any]]:
    """Give each calendar entry an album discovery id: the catalog's stored MusicBrainz release group, else a
    confident MusicBrainz search hit, and only then a Deezer/iTunes album search (``db`` None skips MusicBrainz)."""
    catalog = _catalog_release_groups(db, entries) if db is not None else {}
    for entry in entries:
        artist = str(entry.get("artist") or "")
        title = str(entry.get("title") or "")
        if db is not None:
            linked = catalog.get(str(entry.get("id") or "")[len("library:album:"):])
            if linked is not None:
                _attach_musicbrainz_album(entry, linked[0], linked[1])
                continue
            hit = _mb_search_release_group(db, artist, title)
            if hit is not None:
                artist_ids = hit.get("artist_ids") or []
                _attach_musicbrainz_album(
                    entry,
                    str(hit["id"]),
                    str(artist_ids[0]) if artist_ids and not hit.get("is_various") else None,
                )
                continue
        matched = resolve_album_discovery(discovery, artist, title)
        if matched is not None:
            matched_id = str(matched["id"])
            entry["id"] = matched_id
            entry["album_discovery_id"] = matched_id
            if matched.get("artist_discovery_id"):
                entry["artist_discovery_id"] = matched["artist_discovery_id"]
            entry.pop("library_artist_id", None)
        else:
            artist_disc_id = artist_discovery_id(discovery, artist, artist_cache)
            if artist_disc_id:
                entry["artist_discovery_id"] = artist_disc_id
    return entries


def _build_release_rows(db: Any, config: Any, discovery: Any) -> list[dict[str, Any]]:
    today = datetime.now(timezone.utc).date()
    start_d = today - timedelta(days=_NEW_PAST_DAYS)
    end_d = today + timedelta(days=_SOON_FUTURE_DAYS)
    try:
        cal_items = _collect_calendar_items(db, build_lidarr_client(db, config), start_d, end_d, unmonitored=True)
    except (LidarrApiError, httpx.HTTPError) as exc:
        logger.warning("For Me release rows failed: %s", exc)
        return []

    if cal_items and get_library_mode(db) != MODE_LIDARR:
        allowed_ids = _albums_in_profile(db, [str(item.id) for item in cal_items if item.id is not None])
        cal_items = [item for item in cal_items if item.id is not None and str(item.id) in allowed_ids]

    soon_entries: list[tuple[date, dict[str, Any]]] = []
    new_entries: list[tuple[date, dict[str, Any]]] = []
    for item in cal_items:
        mapped = _map_release_entry(item, today)
        if mapped is None:
            continue
        rel_date, entry = mapped
        if rel_date > today:
            soon_entries.append((rel_date, entry))
        elif item.status != "downloaded":
            new_entries.append((rel_date, entry))

    soon_entries.sort(
        key=lambda pair: (
            pair[0].toordinal(),
            str(pair[1].get("artist") or "").lower(),
            str(pair[1].get("title") or "").lower(),
        )
    )
    new_entries.sort(
        key=lambda pair: (
            -pair[0].toordinal(),
            str(pair[1].get("artist") or "").lower(),
            str(pair[1].get("title") or "").lower(),
        )
    )

    rows: list[dict[str, Any]] = []
    artist_cache: dict[str, Optional[str]] = {}
    if soon_entries:
        rows.append(
            {
                "key": "soon",
                "title": "Out soon from your artists",
                "kind": "albums",
                "items": _attach_album_discovery_ids(
                    [entry for _, entry in soon_entries[:ROW_LIMIT]], discovery, artist_cache, db
                ),
            }
        )
    if new_entries:
        rows.append(
            {
                "key": "new",
                "title": "New from your artists",
                "kind": "albums",
                "items": _attach_album_discovery_ids(
                    [entry for _, entry in new_entries[:ROW_LIMIT]], discovery, artist_cache, db
                ),
            }
        )
    return rows


def _non_empty_cover(item: Optional[dict[str, Any]]) -> Optional[str]:
    if not isinstance(item, dict):
        return None
    cover = item.get("cover_url")
    return cover.strip() if isinstance(cover, str) and cover.strip() else None


def _fill_resolved_track_cover(
    discovery: Any,
    res: dict[str, Any],
    artist: str,
    album: Optional[str],
) -> dict[str, Any]:
    if _non_empty_cover(res):
        return res
    copy = dict(res)
    album_id = copy.get("album_discovery_id")
    if isinstance(album_id, str) and album_id.strip():
        try:
            details = discovery.get_album_details(album_id.strip())
        except (requests.RequestException, ValueError, DiscoveryUpstreamError) as exc:
            logger.debug("Album cover lookup failed for '%s': %s", album_id, exc)
            details = None
        cover = _non_empty_cover(details)
        if cover:
            copy["cover_url"] = cover
            return copy
    album_title = str(copy.get("album") or album or "").strip()
    if album_title:
        cover = _non_empty_cover(resolve_album_discovery(discovery, artist, album_title))
        if cover:
            copy["cover_url"] = cover
    return copy


def _fallback_track_cover_from_results(
    results: list[Any],
    target_artist: str,
    title: str,
) -> Optional[dict[str, Any]]:
    for res in results:
        if not isinstance(res, dict) or not _non_empty_cover(res):
            continue
        res_artist = clean_library_name(str(res.get("artist") or ""))
        same_artist = bool(
            res_artist and target_artist and (res_artist in target_artist or target_artist in res_artist)
        )
        if same_artist and titles_match(res.get("title"), title):
            return res
    return None


def _attach_unresolved_track_art(
    item: dict[str, Any],
    discovery: Any,
    results: list[Any],
    target_artist: str,
    artist: str,
    title: str,
    album: Optional[str],
    artist_cache: Optional[dict[str, Optional[str]]],
) -> None:
    artist_disc_id = artist_discovery_id(discovery, artist, artist_cache)
    if artist_disc_id:
        item["artist_discovery_id"] = artist_disc_id
    if album:
        matched_album = resolve_album_discovery(discovery, artist, album)
        if matched_album is not None:
            item["album_discovery_id"] = str(matched_album["id"])
            cover = _non_empty_cover(matched_album)
            if cover:
                item["cover_url"] = cover
            if not item.get("artist_discovery_id") and matched_album.get("artist_discovery_id"):
                item["artist_discovery_id"] = matched_album["artist_discovery_id"]
            if cover:
                return
    fallback = _fallback_track_cover_from_results(results, target_artist, title)
    if fallback is not None:
        cover = _non_empty_cover(fallback)
        if cover:
            item["cover_url"] = cover
        if not item.get("album_discovery_id") and fallback.get("album_discovery_id"):
            item["album_discovery_id"] = fallback["album_discovery_id"]
        if not item.get("artist_discovery_id") and fallback.get("artist_discovery_id"):
            item["artist_discovery_id"] = fallback["artist_discovery_id"]


def resolve_track_item(
    discovery: Any,
    artist: str,
    title: str,
    album: Optional[str],
    source_prefix: str,
    row_key: str,
    artist_cache: Optional[dict[str, Optional[str]]] = None,
) -> dict[str, Any]:
    target_artist = clean_library_name(artist)
    try:
        results = discovery.search(f"{artist} {title}", "track", limit=3) or []
    except (requests.RequestException, ValueError) as exc:
        logger.warning("For Me row '%s' Deezer search failed for '%s - %s': %s", row_key, artist, title, exc)
        results = []
    for res in results:
        if not isinstance(res, dict):
            continue
        if clean_library_name(str(res.get("artist") or "")) == target_artist and titles_match(
            res.get("title"), title
        ):
            return _fill_resolved_track_cover(discovery, res, artist, album)
    item: dict[str, Any] = {
        "id": f"{source_prefix}:{clean_library_name(artist)}:{clean_library_name(title)}",
        "item_type": "track",
        "title": title,
        "artist": artist,
        "album": album,
    }
    _attach_unresolved_track_art(item, discovery, results, target_artist, artist, title, album, artist_cache)
    return item


def _lidarr_owned_album_keys(db: Any, config: Optional[Any] = None) -> set[tuple[str, str]]:
    """Return ``(clean_artist, clean_album)`` pairs for albums with downloaded tracks in Lidarr."""
    owned: set[tuple[str, str]] = set()
    for row in _lidarr_snapshot_rows(db, "albums", config=config):
        rec = row.record
        file_count = int(rec.get("track_file_count") or 0)
        track_count = int(rec.get("track_count") or rec.get("total_tracks") or 0)
        if file_count <= 0 or (track_count > 0 and file_count < track_count):
            continue
        clean_artist = clean_library_name(str(rec.get("artist_name") or ""))
        clean_album = str(rec.get("clean_title") or clean_library_name(str(rec.get("title") or "")))
        if clean_artist and clean_album:
            owned.add((clean_artist, clean_album))
    return owned


def _build_track_row(
    db: Any,
    discovery: Any,
    raw_items: list[ImportListItem],
    key: str,
    title: str,
    source_prefix: str,
    config: Optional[Any] = None,
) -> Optional[dict[str, Any]]:
    is_lidarr = get_library_mode(db) == MODE_LIDARR
    owned_albums = _lidarr_owned_album_keys(db, config=config) if is_lidarr else set()
    survivors: list[ImportListItem] = []
    for item in raw_items:
        if not item.artist_name or not item.track_title:
            continue
        if is_lidarr:
            if item.album_title and (
                clean_library_name(item.artist_name),
                clean_library_name(item.album_title),
            ) in owned_albums:
                continue
        else:
            avail = get_item_availability(db, artist_name=item.artist_name, track_title=item.track_title)
            if avail.get("in_library"):
                continue
        if find_exclusion(db, artist=item.artist_name, title=item.track_title) is not None:
            continue
        survivors.append(item)
        if len(survivors) >= ROW_LIMIT:
            break

    artist_cache: dict[str, Optional[str]] = {}
    items = [
        resolve_track_item(
            discovery,
            item.artist_name,
            item.track_title,
            item.album_title or None,
            source_prefix,
            key,
            artist_cache,
        )
        for item in survivors
    ]
    if not items:
        return None
    return {"key": key, "title": title, "kind": "tracks", "items": items}


def _drop_hidden_cf(
    db: Any, view: FeedbackView, items: list[ImportListItem], genre_memo: dict[str, list[str]]
) -> list[ImportListItem]:
    """Drop recommended songs by hidden artists or by artists in a hidden genre."""
    if not view.hidden_artists and not view.hidden_genres:
        return items
    kept: list[ImportListItem] = []
    for item in items:
        if clean_library_name(item.artist_name) in view.hidden_artists:
            continue
        if view.hidden_genres:
            memoised = f"M:{item.artist_mbid or clean_library_name(item.artist_name)}" in genre_memo
            genres = memo_artist_genres(
                genre_memo, db, item.artist_name, item.artist_mbid, library_only=not memoised, lookup=artist_genres
            )
            if genres_hit(genres, view.hidden_genres):
                continue
        kept.append(item)
    return kept


def _because_seeds(db: Any, config: Any, user_id: str, view: Optional[FeedbackView] = None) -> list[str]:
    """Seeds for the "Because you like" rows: "more like this" picks first, then listens, favorites, Last.fm."""
    if view is None or not view:
        return _base_because_seeds(db, config, user_id)
    hidden = view.hidden_artists
    seeds: list[str] = []
    seen: set[str] = set()
    for name in [*view.more_artists, *_base_because_seeds(db, config, user_id)]:
        clean = clean_library_name(name)
        if clean and clean not in seen and clean not in hidden:
            seen.add(clean)
            seeds.append(name)
    return seeds[:_BECAUSE_LIMIT]


def _base_because_seeds(db: Any, config: Any, user_id: str) -> list[str]:
    since_iso = (datetime.now(timezone.utc) - timedelta(days=_LISTEN_WINDOW_DAYS)).isoformat(timespec="seconds")
    seeds = [str(r["artist"]) for r in db.top_artists(user_id, since_iso, limit=_BECAUSE_LIMIT) if r.get("artist")]
    seen = {clean_library_name(s) for s in seeds}
    for name in db.favorite_artist_names(user_id):
        if len(seeds) >= _BECAUSE_LIMIT:
            break
        clean = clean_library_name(name)
        if clean and clean not in seen:
            seen.add(clean)
            seeds.append(name)
    if seeds:
        return seeds

    fallback: list[str] = []
    for item in lastfm_top_tracks(db, config, user_id):
        name = str(item.artist_name or "").strip()
        clean = clean_library_name(name)
        if not clean or clean in seen:
            continue
        seen.add(clean)
        fallback.append(name)
        if len(fallback) >= _BECAUSE_LIMIT:
            break
    return fallback


def _related_artist_items(
    db: Any,
    discovery: Any,
    seed: str,
    seed_clean: set[str],
    seen_clean: Optional[set[str]],
    ctx: _RowCtx,
    mode: recommend.Mode = "close",
    limit: int = ROW_LIMIT,
) -> list[dict[str, Any]]:
    """Score and filter related artist cards for a seed artist."""
    related = _scored_rels(
        db, discovery, [(seed, 1.0)], ctx, mode=mode, exclude=seed_clean | (seen_clean or set()), limit=ROW_LIMIT * 2,
        min_picks=ROW_LIMIT // 2, feed=True,
    )
    return _filter_artist_candidates(db, discovery, related, seed_clean, seen_clean, config=ctx.config, limit=limit,
        pictures=ctx.pictures,
    )


def _build_because_rows(
    db: Any,
    config: Any,
    discovery: Any,
    user_id: str,
    seen_clean: set[str],
    seeds: Optional[list[str]] = None,
    ctx: Optional[_RowCtx] = None,
) -> list[dict[str, Any]]:
    resolved_seeds = _because_seeds(db, config, user_id) if seeds is None else seeds
    ctx = ctx or _RowCtx([], load_feedback(db, user_id), config)
    seed_clean = {clean_library_name(s) for s in resolved_seeds if clean_library_name(s)}
    rows: list[dict[str, Any]] = []
    for idx, seed in enumerate(resolved_seeds[:_BECAUSE_LIMIT]):
        row_key = f"because:{idx}"
        items = _related_artist_items(db, discovery, seed, seed_clean, seen_clean, ctx)
        if items:
            rows.append({"key": row_key, "title": f"Because you listen to {seed}", "kind": "artists", "items": items})
    return rows


def _recent_download_artists(
    db: Any,
    since_iso: str,
    limit: int = 50,
    config: Optional[Any] = None,
) -> list[str]:
    """Return distinct library artist names with files added since ``since_iso``, newest first."""
    if get_library_mode(db) == MODE_LIDARR:
        since_dt = _parse_iso_dt(since_iso)
        recent: list[tuple[datetime, str]] = []
        for row in _lidarr_snapshot_rows(db, "albums", config=config):
            rec = row.record
            if int(rec.get("track_file_count") or 0) <= 0:
                continue
            added_dt = _parse_iso_dt(rec.get("added_at"))
            artist_name = str(rec.get("artist_name") or "").strip()
            if added_dt is not None and since_dt is not None and added_dt >= since_dt and artist_name:
                recent.append((added_dt, artist_name))
        recent.sort(key=lambda pair: (-pair[0].timestamp(), pair[1].lower()))
        seen: set[str] = set()
        out: list[str] = []
        for _, name in recent:
            clean = clean_library_name(name)
            if clean and clean not in seen:
                seen.add(clean)
                out.append(name)
                if len(out) >= limit:
                    break
        return out
    try:
        with db._lock:
            rows = db.conn.execute(
                """
                SELECT ar.name
                FROM library_files lf
                JOIN library_tracks lt ON lt.id = lf.track_id
                LEFT JOIN library_albums al ON al.id = lt.album_id
                JOIN library_artists ar ON ar.id = COALESCE(NULLIF(lt.artist_id, ''), al.artist_id)
                WHERE julianday(lf.date_added) >= julianday(?)
                GROUP BY ar.id, ar.name
                ORDER BY MAX(julianday(lf.date_added)) DESC, ar.name COLLATE NOCASE ASC
                LIMIT ?
                """,
                (since_iso, int(limit)),
            ).fetchall()
    except sqlite3.Error as exc:
        logger.warning("Spotlight download candidates query failed: %s", exc)
        return []
    return [str(r[0]) for r in rows if r[0]]


def _spotlight_candidates(
    db: Any,
    user: dict[str, Any],
    exclude_clean: set[str],
    config: Optional[Any] = None,
) -> list[tuple[str, int]]:
    """Build weighted ``(artist_name, weight)`` spotlight candidates excluding ``exclude_clean``."""
    now = datetime.now(timezone.utc)
    play_since = (now - timedelta(days=_SPOTLIGHT_PLAY_DAYS)).isoformat(timespec="seconds")
    user_id = str(user["id"])

    play_names: dict[str, str] = {}
    for row in db.top_artists(user_id, play_since, limit=50):
        name = str(row.get("artist") or "").strip()
        clean = clean_library_name(name)
        if clean and clean not in exclude_clean:
            play_names.setdefault(clean, name)

    download_names: dict[str, str] = {}
    if user.get("is_admin"):
        dl_since = (now - timedelta(days=_SPOTLIGHT_DOWNLOAD_DAYS)).isoformat(timespec="seconds")
        for name in _recent_download_artists(db, dl_since, limit=50, config=config):
            clean = clean_library_name(name)
            if clean and clean not in exclude_clean:
                download_names.setdefault(clean, name)

    weights: dict[str, int] = {}
    names: dict[str, str] = {}
    for clean, name in play_names.items():
        weights[clean] = 1
        names[clean] = name
    for clean, name in download_names.items():
        weights[clean] = weights.get(clean, 0) + 2
        names.setdefault(clean, name)

    return [(names[clean], weights[clean]) for clean in names]


def _pick_spotlight_seeds(
    candidates: list[tuple[str, int]],
    k: int,
    rng: random.Random,
) -> list[str]:
    """Weighted sample without replacement of up to ``k`` artist names."""
    if k <= 0 or not candidates:
        return []
    pool = [(name, weight) for name, weight in candidates if name and weight > 0]
    picked: list[str] = []
    for _ in range(min(k, len(pool))):
        total = sum(weight for _, weight in pool)
        if total <= 0:
            break
        target = rng.uniform(0, total)
        upto = 0.0
        chosen_idx = len(pool) - 1
        for idx, (_, weight) in enumerate(pool):
            upto += weight
            if upto >= target:
                chosen_idx = idx
                break
        name, _ = pool.pop(chosen_idx)
        picked.append(name)
    return picked


def _build_spotlight_rows(
    db: Any,
    discovery: Any,
    user: dict[str, Any],
    exclude_clean: set[str],
    seen_clean: set[str],
    rng: random.Random,
    config: Optional[Any] = None,
    ctx: Optional[_RowCtx] = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Build up to ``SPOTLIGHT_ROWS`` rotating spotlight rows and return ``(rows, used_clean_seeds)``."""
    ctx = ctx or _RowCtx([], load_feedback(db, str(user["id"])), config)
    remaining = _spotlight_candidates(db, user, exclude_clean, config=config)
    rows: list[dict[str, Any]] = []
    used_seeds_clean: list[str] = []

    for _ in range(SPOTLIGHT_ROWS):
        attempts = 0
        while remaining and attempts < _SPOTLIGHT_MAX_ATTEMPTS:
            attempts += 1
            picked = _pick_spotlight_seeds(remaining, 1, rng)
            if not picked:
                break
            seed = picked[0]
            seed_clean_val = clean_library_name(seed)
            remaining = [(name, weight) for name, weight in remaining if clean_library_name(name) != seed_clean_val]
            row_key = f"spotlight:{len(rows)}"
            items = _related_artist_items(db, discovery, seed, {seed_clean_val}, seen_clean, ctx)
            if items:
                rows.append(
                    {
                        "key": row_key,
                        "title": f"You like {seed} — check these out",
                        "kind": "artists",
                        "items": items,
                    }
                )
                used_seeds_clean.append(seed_clean_val)
                break

    return rows, used_seeds_clean


def _merge_spotlight_history(used_clean: list[str], previous: Optional[list[str]]) -> list[str]:
    """Prepend newly used spotlight seeds to ``previous`` history, deduplicated and capped."""
    merged: list[str] = []
    seen: set[str] = set()
    for raw in [*used_clean, *(previous or [])]:
        clean = clean_library_name(str(raw or ""))
        if not clean or clean in seen:
            continue
        seen.add(clean)
        merged.append(clean)
        if len(merged) >= _SPOTLIGHT_HISTORY:
            break
    return merged


def _similar_library_seeds(db: Any, limit: int = _SIMILAR_SEED_LIMIT) -> list[str]:
    with db._lock:
        rows = db.conn.execute(
            """
            SELECT ar.name
            FROM library_files lf
            JOIN library_tracks lt ON lt.id = lf.track_id
            JOIN library_artists ar ON ar.id = lt.artist_id
            GROUP BY ar.id, ar.name
            ORDER BY COUNT(*) DESC, ar.name COLLATE NOCASE ASC
            LIMIT ?
            """,
            (int(limit),),
        ).fetchall()
    return [str(r[0]) for r in rows if r[0]]


def _build_similar_row(
    db: Any, discovery: Any, seen_clean: set[str], ctx: Optional[_RowCtx] = None
) -> Optional[dict[str, Any]]:
    if get_library_mode(db) == MODE_LIDARR:
        return None
    seeds = _similar_library_seeds(db)
    if not seeds:
        return None
    ctx = ctx or _RowCtx([], FeedbackView(), None)
    seed_clean = {clean_library_name(s) for s in seeds if clean_library_name(s)}
    ranked = _scored_rels(
        db, discovery, [(s, 1.0) for s in seeds], ctx, mode="balanced", exclude=seed_clean | seen_clean,
        limit=ROW_LIMIT * 2, min_picks=ROW_LIMIT // 2,
        popularity=True, feed=True,
    )
    items = _filter_artist_candidates(db, discovery, ranked, seed_clean, seen_clean, pictures=ctx.pictures)
    if not items:
        return None
    return {"key": "similar", "title": "Similar to your library", "kind": "artists", "items": items}


_GENRE_ROW_COUNT = 2
_GENRE_SEED_COUNT = 20
_GENRE_POOL_LIMIT = 150


_GENRE_ROW_MIN = 6
_GENRE_TOPUP_LIMIT = 100
_GENRE_TOPUP_PREPOOL = 200


def _genre_matches(
    pool: list[dict[str, Any]],
    genre: str,
    skip: set[str],
    db: Any,
    genre_memo: Optional[dict[str, list[str]]],
    taken: set[str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split ``pool`` into (exact top-3 matches, adjacent-genre matches) for ``genre``, skipping ``skip``/``taken``."""
    wanted = {genre_key(genre)}
    exact: list[dict[str, Any]] = []
    adjacent: list[dict[str, Any]] = []
    for rel in pool:
        clean = clean_library_name(str(rel.get("name") or ""))
        if clean in skip or clean in taken:
            continue
        mbid = str(rel.get("mbid") or "") or None
        found = memo_artist_genres(genre_memo, db, str(rel.get("name") or ""), mbid, lookup=artist_genres)
        if genres_hit(found, wanted):
            exact.append(rel)
            taken.add(clean)
            if len(exact) >= ROW_LIMIT:
                break
        elif genres_adjacent([genre], found[:3]):
            adjacent.append({**rel, "near": str(found[0]) if found else ""})
            taken.add(clean)
    return exact, adjacent


def _genre_topup_seeds(
    db: Any, genre: str, profile_artists: list[tuple[str, float]], genre_memo: Optional[dict[str, list[str]]],
) -> list[tuple[str, float]]:
    """Profile artists whose own top genres hit ``genre``."""
    wanted = {genre_key(genre)}
    return [
        (name, w) for name, w in profile_artists
        if genres_hit(memo_artist_genres(genre_memo, db, name, None, lookup=artist_genres), wanted)
    ]


def _build_genre_row(
    db: Any,
    discovery: Any,
    index: int,
    genre: str,
    pool: list[dict[str, Any]],
    seed_clean: set[str],
    seen_clean: set[str],
    config: Any,
    genre_memo: Optional[dict[str, list[str]]] = None,
    ctx: Optional[_RowCtx] = None,
    profile_artists: Optional[list[tuple[str, float]]] = None,
    pictures: Optional[dict[str, Optional[str]]] = None,
) -> Optional[dict[str, Any]]:
    # Drop seeds, already-seen and library artists before any genre lookup.
    cleans = {clean_library_name(str(rel.get("name") or "")) for rel in pool} - {""}
    skip = seed_clean | seen_clean | _library_clean_names(db, cleans - seed_clean - seen_clean, config=config)
    taken: set[str] = set()
    exact, adjacent = _genre_matches(pool, genre, skip, db, genre_memo, taken)
    if len(exact) + len(adjacent) < ROW_LIMIT and ctx is not None and profile_artists:
        topup_seeds = _genre_topup_seeds(db, genre, profile_artists, genre_memo)
        if topup_seeds:
            extra = _scored_rels(
                db, discovery, topup_seeds, ctx, mode="balanced", exclude=seed_clean | seen_clean,
                limit=_GENRE_TOPUP_LIMIT, prepool=_GENRE_TOPUP_PREPOOL,
            )
            more_exact, more_adjacent = _genre_matches(extra, genre, skip, db, genre_memo, taken)
            exact += more_exact
            adjacent += more_adjacent
    matching = (exact + adjacent)[:ROW_LIMIT]
    items = _filter_artist_candidates(db, discovery, matching, seed_clean, seen_clean, config=config, pictures=pictures)
    if len(items) < _GENRE_ROW_MIN:
        return None
    by_clean = {clean_library_name(str(r.get("name") or "")): r for r in matching}
    for item in items:
        rel = by_clean.get(clean_library_name(str(item.get("artist") or ""))) or {}
        seed = str(rel.get("seed") or "")
        near = str(rel.get("near") or "")
        label = f"{near} · near {genre}" if near else genre
        item["reason"] = f"{label} · like {seed}" if seed else label
    title = f"Because you listen to {genre}" if index == 0 else f"More {genre} for you"
    return {"key": f"genre:{index}", "title": title, "kind": "artists", "items": items}


def _build_genre_rows(
    db: Any,
    discovery: Any,
    profile: TasteProfile,
    view: FeedbackView,
    seen_clean: set[str],
    config: Any,
    ctx: Optional[_RowCtx] = None,
) -> list[dict[str, Any]]:
    """Rows for the user's top two genres: scored artists similar to their favourites that share the genre."""
    genres = [g for g, _w in profile.genres if genre_key(g) not in view.hidden_genres][:_GENRE_ROW_COUNT]
    if not genres or not profile.artists:
        return []
    ctx = ctx or _RowCtx(list(profile.genres), view, config)
    seeds = list(profile.artists[:_GENRE_SEED_COUNT])
    seed_clean = {clean_library_name(s) for s, _w in seeds if clean_library_name(s)}
    pool = _scored_rels(db, discovery, seeds, ctx, mode="balanced", exclude=seed_clean, limit=_GENRE_POOL_LIMIT,
                        min_picks=ROW_LIMIT, feed=True)
    rows: list[dict[str, Any]] = []
    for index, genre in enumerate(genres):
        row = _build_genre_row(
            db, discovery, index, genre, pool, seed_clean, seen_clean, config, ctx.genre_memo,
            ctx=ctx, profile_artists=profile.artists, pictures=ctx.pictures,
        )
        if row is not None:
            rows.append(row)
    return rows


_FURTHER_SEEDS = 12
_FURTHER_MIN_ITEMS = 6
_FURTHER_LANE_ARTISTS = 15
_FURTHER_LANE_GENRES = 5
_FURTHER_TASTE_ARTISTS = 30
_FURTHER_CEILING_MIN = 5_000
_FURTHER_CEILING_MAX = 80_000
_FURTHER_ALWAYS_DROP_WIKI_LANGS = 25  # this many Wikipedia languages: never "further out"


def _first_hop_seeds(ctx: _RowCtx) -> list[recommend.Pick]:
    """The best distinct first-hop picks scored so far this build, highest total first."""
    best: dict[str, recommend.Pick] = {}
    for pick in ctx.first_hop:
        key = recommend.pick_key(pick)
        if key not in best or pick.parts.total > best[key].parts.total:
            best[key] = pick
    ranked = sorted(best.values(), key=lambda p: (-p.parts.total, p.name.lower()))
    return ranked[:_FURTHER_SEEDS]


def _lane_genres(db: Any, profile: TasteProfile, ctx: _RowCtx) -> list[str]:
    """Union of the top genres of the listener's own top artists; the profile's genres when none can be read."""
    found: list[str] = []
    for name, _w in profile.artists[:_FURTHER_LANE_ARTISTS]:
        genres = memo_artist_genres(ctx.genre_memo, db, name, _cached_mbid(db, name, None), library_only=ctx.cache_only)
        found.extend(genres[:_FURTHER_LANE_GENRES])
    return list(dict.fromkeys(found)) or [g for g, _w in profile.genres[:_FURTHER_LANE_GENRES]]


def _further_ceiling(db: Any, profile: TasteProfile) -> int:
    """Listener ceiling for "Further out": the 60th percentile of the user's own artists, clamped."""
    mbids = [m for m in (_cached_mbid(db, n, None) for n, _w in profile.artists[:_FURTHER_TASTE_ARTISTS]) if m]
    found = listener_counts(db, mbids) if mbids else {}
    counts = sorted(found.values())
    if not counts:
        return _FURTHER_CEILING_MAX
    pct = counts[int(0.6 * (len(counts) - 1))]
    return max(_FURTHER_CEILING_MIN, min(_FURTHER_CEILING_MAX, pct))


def _further_fame_ceiling(db: Any, profile: TasteProfile, ctx: Optional[_RowCtx] = None) -> Optional[float]:
    """Fame ceiling for "Further out": the 60th percentile fame score of the user's own artists; None when unknown."""
    mbids = [m for m in (_cached_mbid(db, n, None) for n, _w in profile.artists[:_FURTHER_TASTE_ARTISTS]) if m]
    scores = sorted(
        f.score for f in fame_of(
            db, mbids, allow_network=not (ctx and ctx.cache_only), budget=ctx.fame_budget if ctx else None
        ).values()
    ) if mbids else []
    return scores[int(0.6 * (len(scores) - 1))] if scores else None


def _build_further_row(
    db: Any,
    discovery: Any,
    profile: TasteProfile,
    view: FeedbackView,
    seen_clean: set[str],
    config: Any,
    ctx: _RowCtx,
) -> Optional[dict[str, Any]]:
    """The "Further out" row: artists similar to the artists already recommended, kept in the listener's genre lanes."""
    first = _first_hop_seeds(ctx)
    if not first or not profile.artists:
        return None
    heard = {clean_library_name(n) for n, _w in profile.artists if clean_library_name(n)}
    exclude = heard | set(seen_clean) | set(ctx.rested)
    picks = recommend.score_candidates(
        db,
        discovery,
        [(p.name, 1.0) for p in first],
        profile_genres=ctx.profile_genres,
        view=view,
        mode="deeper",
        limit=ROW_LIMIT * 2,
        exclude=exclude,
        config=config,
        cache_only=ctx.cache_only,
        genre_memo=ctx.genre_memo,
        similar_memo=ctx.similar_memo,
        per_seed=_RELATED_FETCH_LIMIT,
        drop=lambda cleans: _library_clean_names(db, cleans, config=config),
        popularity=True,
        fame_budget=ctx.fame_budget,
        prepool=200,
        cf_artists=ctx.cf_artists,
        fresh_keys=ctx.fresh,
    )
    lane = _lane_genres(db, profile, ctx)
    picks = [
        p for p in picks
        if clean_library_name(p.name) not in exclude and genres_adjacent(list(p.genres), lane)
    ]
    ceiling = _further_ceiling(db, profile)
    picks = [p for p in picks if p.listeners is not None and p.listeners <= ceiling]
    fame_ceiling = _further_fame_ceiling(db, profile, ctx)
    picks = [
        p for p in picks
        if not (p.wiki_langs is not None and p.wiki_langs >= _FURTHER_ALWAYS_DROP_WIKI_LANGS)
        and not (fame_ceiling is not None and p.fame is not None and p.fame > fame_ceiling)
    ]
    picks.sort(key=lambda p: (-p.parts.total, p.name.lower()))
    if len(picks) < _FURTHER_MIN_ITEMS:
        return None
    rels = [
        {
            "name": p.name, "mbid": p.mbid or "", "deezer_id": p.deezer_id or "", "picture": p.picture,
            "relation": p.relation, "seed": p.seeds[0] if p.seeds else "", "seeds": list(p.seeds[:2]),
            "listeners": p.listeners, "genre_fit": p.parts.genre_fit, "top_genre": p.genres[0] if p.genres else "",
            "reason": " · ".join(x for x in (f"Via {p.seeds[0]}" if p.seeds else "", p.genres[0] if p.genres else "") if x) or None,
        }
        for p in picks
    ]
    seed_clean = {clean_library_name(p.name) for p in first if clean_library_name(p.name)}
    trial_seen = set(seen_clean)
    items = _filter_artist_candidates(db, discovery, rels, seed_clean, trial_seen, config=config, pictures=ctx.pictures)
    if len(items) < _FURTHER_MIN_ITEMS:
        return None
    seen_clean.update(trial_seen)
    by_clean = {clean_library_name(str(r["name"])): r for r in rels}
    for item in items:
        reason = by_clean.get(clean_library_name(str(item.get("artist") or "")), {}).get("reason")
        if reason:
            item["reason"] = reason
    return {"key": "further", "title": "Further out", "kind": "artists", "items": items}


def _build_gems_row(
    db: Any,
    discovery: Any,
    profile: TasteProfile,
    seen_clean: set[str],
    config: Any,
    ctx: _RowCtx,
    user_id: str,
) -> Optional[dict[str, Any]]:
    """The "Hidden gems" row: never-heard, quality-checked artists next to the user's lesser-known favourites."""
    from trackseerr import hidden_gems

    if not profile.artists:
        return None
    gems = hidden_gems.build_gems(db, discovery, user_id, profile, ctx.view, ctx, seen_clean=seen_clean)
    if len(gems) < hidden_gems.GEMS_MIN_ITEMS:
        return None
    seed_clean = {clean_library_name(s) for s, _w in profile.artists[:_GENRE_SEED_COUNT] if clean_library_name(s)}
    trial_seen = set(seen_clean)  # the filter records kept names; a failed attempt must not hide them
    items = _filter_artist_candidates(db, discovery, gems, seed_clean, trial_seen, config=config, pictures=ctx.pictures)
    if len(items) < hidden_gems.GEMS_MIN_ITEMS:
        return None
    seen_clean.update(trial_seen)
    by_clean = {clean_library_name(str(r.get("name") or "")): r for r in gems}
    for item in items:
        reason = by_clean.get(clean_library_name(str(item.get("artist") or "")), {}).get("reason")
        if reason:
            item["reason"] = reason
    return {"key": "gems", "title": "Hidden gems", "kind": "artists", "items": items}


def _attach_artist_genres(
    db: Any,
    rows: list[dict[str, Any]],
    genre_memo: Optional[dict[str, list[str]]] = None,
    library_only: bool = False,
) -> None:
    """Put each artist card's top three genres on it; one lookup per distinct artist."""
    cache: dict[str, list[str]] = {}
    for row in rows:
        for item in row.get("items") or []:
            if item.get("item_type") != "artist":
                continue
            name = str(item.get("artist") or "")
            clean = clean_library_name(name)
            if clean not in cache:
                cache[clean] = memo_artist_genres(
                    genre_memo, db, name, item_mbid(item), library_only=library_only, lookup=artist_genres
                )[:3]
            item["genres"] = list(cache[clean])


def _load_rest_state(db: Any, user_id: str) -> tuple[frozenset[str], frozenset[str]]:
    """``(rested, fresh)`` clean artist names from the Discover event log (one query); empty when it cannot be read."""
    try:
        rested, fresh = db.discover_rest_state(user_id)
    except sqlite3.Error as exc:
        logger.warning("Could not load Discover events for user %s: %s", user_id, exc)
        return frozenset(), frozenset()
    return frozenset(rested), frozenset(fresh)


def build_rows_with_meta(
    db: Any,
    config: Any,
    discovery: Any,
    user: dict[str, Any],
    spotlight_history: Optional[list[str]] = None,
    rng: Optional[random.Random] = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Build For Me recommendation rows for ``user`` and return ``(rows, meta)``."""
    user_id = str(user["id"])
    is_gateway = _gateway_core_client(config) is not None
    rows: list[dict[str, Any]] = []
    view = load_feedback(db, user_id)

    if not is_gateway:
        rows.extend(_build_release_rows(db, config, discovery))

    played_row = _build_track_row(
        db,
        discovery,
        lastfm_top_tracks(db, config, user_id),
        key="played",
        title="Songs you play but don't own",
        source_prefix="lastfm",
        config=config,
    )
    if played_row is not None:
        rows.append(played_row)

    picks_row = _build_track_row(
        db,
        discovery,
        listenbrainz_picks(db, user_id),
        key="picks",
        title="ListenBrainz picks for you",
        source_prefix="listenbrainz",
        config=config,
    )
    if picks_row is not None:
        rows.append(picks_row)

    picks_seen = {
        (clean_library_name(str(it.get("artist") or "")), clean_library_name(str(it.get("title") or "")))
        for it in (picks_row["items"] if picks_row is not None else [])
    }
    cf_items = listenbrainz_recommendations(db, user_id)
    genre_memo: dict[str, list[str]] = {}
    rec_items = [
        item
        for item in cf_items
        if (clean_library_name(item.artist_name), clean_library_name(item.track_title)) not in picks_seen
    ]
    rec_items = _drop_hidden_cf(db, view, rec_items, genre_memo)
    recommended_row = _build_track_row(
        db,
        discovery,
        rec_items,
        key="recommended",
        title="Picked by listeners like you",
        source_prefix="listenbrainz",
        config=config,
    )
    if recommended_row is not None:
        rows.append(recommended_row)

    seen_artists: set[str] = set()
    because_seeds = _because_seeds(db, config, user_id, view)
    profile = build_taste_profile(db, user_id, view, fetch_remote=True)
    ctx = _RowCtx(
        list(profile.genres), view, config, genre_memo=genre_memo,
        cf_artists=recommend.cf_artist_strengths([i.artist_name for i in cf_items]),
    )
    ctx.rested, ctx.fresh = _load_rest_state(db, user_id)
    rows.extend(_build_because_rows(db, config, discovery, user_id, seen_artists, seeds=because_seeds, ctx=ctx))
    rows.extend(_build_genre_rows(db, discovery, profile, view, seen_artists, config, ctx=ctx))
    try:  # gems first so their artists land in seen_artists and Further out skips them; display order is further, gems
        gems_row = _build_gems_row(db, discovery, profile, seen_artists, config, ctx, user_id)
    except (sqlite3.Error, requests.RequestException, ImportListError, ValueError, KeyError, TypeError, AttributeError) as exc:
        logger.warning("For Me Hidden gems row failed for %s: %s", user_id, exc)
        gems_row = None
    try:
        further_row = _build_further_row(db, discovery, profile, view, seen_artists, config, ctx)
    except (sqlite3.Error, requests.RequestException, ImportListError, ValueError, KeyError, TypeError, AttributeError) as exc:
        logger.warning("For Me Further out row failed for %s: %s", user_id, exc)
        further_row = None
    if further_row is not None:
        rows.append(further_row)
    if gems_row is not None:
        rows.append(gems_row)

    exclude_clean = {clean_library_name(s) for s in because_seeds if clean_library_name(s)}
    exclude_clean.update(clean_library_name(str(h)) for h in (spotlight_history or []) if clean_library_name(str(h)))
    spotlight_rows, used_spotlight_clean = _build_spotlight_rows(
        db,
        discovery,
        user,
        exclude_clean,
        seen_artists,
        rng or random.Random(),
        config=config,
        ctx=ctx,
    )
    rows.extend(spotlight_rows)

    if not is_gateway:
        similar_row = _build_similar_row(db, discovery, seen_artists, ctx)
        if similar_row is not None:
            rows.append(similar_row)

    meta = {"spotlight_history": _merge_spotlight_history(used_spotlight_clean, spotlight_history)}
    rows = filter_rows(db, view, rows, genre_memo=genre_memo)
    _attach_artist_genres(db, rows, genre_memo)
    return rows, meta


def build_rows(
    db: Any,
    config: Any,
    discovery: Any,
    user: dict[str, Any],
    spotlight_history: Optional[list[str]] = None,
    rng: Optional[random.Random] = None,
) -> list[dict[str, Any]]:
    """Builds the ordered list of non-empty For Me recommendation rows for ``user``."""
    rows, _ = build_rows_with_meta(db, config, discovery, user, spotlight_history=spotlight_history, rng=rng)
    return rows


def build_now_row(
    db: Any,
    discovery: Any,
    user: dict[str, Any],
    *,
    now: Optional[datetime] = None,
    config: Optional[Any] = None,
) -> Optional[dict[str, Any]]:
    """Builds the live 'Because you're playing ...' row when the user listened within 30 minutes."""
    user_id = str(user["id"])
    listens = db.list_listens(user_id, limit=1)
    if not listens:
        return None
    latest = listens[0]
    artist = str(latest.get("artist") or "").strip()
    played_at = _parse_iso_dt(latest.get("played_at"))
    if not artist or played_at is None:
        return None
    view = load_feedback(db, user_id)
    if clean_library_name(artist) in view.hidden_artists:
        return None
    ref = now or datetime.now(timezone.utc)
    if ref - played_at > _NOW_WINDOW:
        return None

    ctx = _RowCtx([], view, config, cache_only=True)
    seed_clean = {clean_library_name(artist)}
    related = _scored_rels(
        db, discovery, [(artist, 1.0)], ctx, mode="close", exclude=seed_clean, limit=ROW_LIMIT * 2,
        min_picks=ROW_LIMIT // 2,
    )
    items = _filter_artist_candidates(
        db,
        discovery,
        related,
        seed_clean,
        seen_clean=None,
        config=config,
        resolve=False,
        limit=_NOW_ROW_LIMIT,
    )
    if not items:
        return None
    rows = filter_rows(
        db,
        view,
        [{"key": "now", "title": f"Because you're playing {artist}", "kind": "artists", "items": items}],
        library_only=True,
    )
    _attach_artist_genres(db, rows, library_only=True)
    return rows[0] if rows else None


def load_snapshot(db: Any, user_id: str) -> Optional[dict[str, Any]]:
    """Loads a cached For Me snapshot for ``user_id``, or None if absent."""
    try:
        with db._lock:
            row = db.conn.execute(
                "SELECT payload, built_at FROM for_me_snapshots WHERE user_id = ?",
                (str(user_id),),
            ).fetchone()
    except sqlite3.Error as exc:
        logger.warning("Failed to load For Me snapshot for user %s: %s", user_id, exc)
        return None
    if row is None:
        return None
    try:
        decoded = json.loads(row[0])
    except json.JSONDecodeError as exc:
        logger.warning("Corrupt For Me snapshot JSON for user %s: %s", user_id, exc)
        return None
    if isinstance(decoded, list):
        return {"rows": decoded, "built_at": str(row[1]), "meta": {}}
    if isinstance(decoded, dict):
        rows = decoded.get("rows")
        meta = decoded.get("meta")
        return {
            "rows": rows if isinstance(rows, list) else [],
            "built_at": str(row[1]),
            "meta": meta if isinstance(meta, dict) else {},
        }
    return None


def save_snapshot(
    db: Any,
    user_id: str,
    rows: list[dict[str, Any]],
    *,
    now: Optional[datetime] = None,
    meta: Optional[dict[str, Any]] = None,
) -> str:
    """Persists a For Me snapshot for ``user_id`` and returns its ISO ``built_at`` timestamp."""
    built_at = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
    payload = json.dumps({"rows": rows, "meta": {**(meta or {}), "version": SNAPSHOT_VERSION}})
    with db._lock:
        db.conn.execute(
            """
            INSERT INTO for_me_snapshots (user_id, payload, built_at)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                payload = excluded.payload,
                built_at = excluded.built_at
            """,
            (str(user_id), payload, built_at),
        )
        db.conn.commit()
    return built_at


def is_stale(snapshot: Optional[dict[str, Any]], now: Optional[datetime] = None) -> bool:
    """True when ``snapshot`` is missing, older than ``STALE_AFTER``, or built by an older row builder."""
    if not snapshot:
        return True
    if (snapshot.get("meta") or {}).get("version") != SNAPSHOT_VERSION:
        return True
    built_at = _parse_iso_dt(snapshot.get("built_at"))
    if built_at is None:
        return True
    ref = now or datetime.now(timezone.utc)
    return (ref - built_at) >= STALE_AFTER


_BUILDING: set[str] = set()
_BUILDING_LOCK = threading.Lock()


def _start_background_build(
    db: Any, config: Any, discovery: Any, user: dict[str, Any], *, force: bool = False
) -> bool:
    """Starts a single-flight background snapshot build for the user; False when one is already running."""
    user_id = str(user["id"])
    with _BUILDING_LOCK:
        if user_id in _BUILDING:
            return False
        _BUILDING.add(user_id)

    def _run() -> None:
        try:
            get_or_build(db, config, discovery, user, force=force)
        except (
            requests.RequestException,
            httpx.HTTPError,
            ImportListError,
            OSError,
            sqlite3.Error,
            ValueError,
            KeyError,
            TypeError,
        ) as exc:
            logger.warning("Background For Me build failed for user %s: %s", user_id, exc)
        finally:
            with _BUILDING_LOCK:
                _BUILDING.discard(user_id)

    threading.Thread(target=_run, name=f"for-me-build-{user_id}", daemon=True).start()
    return True


def get_or_build(
    db: Any,
    config: Any,
    discovery: Any,
    user: dict[str, Any],
    *,
    force: bool = False,
    blocking: bool = True,
) -> dict[str, Any]:
    """Returns the user's cached snapshot (with ``stale`` flag) or builds and saves a fresh one.

    With ``blocking=False`` and no snapshot yet, the build starts in a background thread (one per user) and
    an empty stale snapshot comes back at once.
    """
    user_id = str(user["id"])
    if not force:
        snap = load_snapshot(db, user_id)
        if snap is not None:
            return {"rows": snap["rows"], "built_at": snap["built_at"], "stale": is_stale(snap)}
        if not blocking:
            _start_background_build(db, config, discovery, user)
            return {"rows": [], "built_at": None, "stale": True}

    with _user_lock(user_id):
        prev_snap = load_snapshot(db, user_id)
        if not force and prev_snap is not None:
            return {"rows": prev_snap["rows"], "built_at": prev_snap["built_at"], "stale": is_stale(prev_snap)}
        prev_history = (prev_snap or {}).get("meta", {}).get("spotlight_history")
        history = list(prev_history) if isinstance(prev_history, list) else []
        rows, meta = build_rows_with_meta(db, config, discovery, user, spotlight_history=history)
        built_at = save_snapshot(db, user_id, rows, meta=meta)
        return {"rows": rows, "built_at": built_at, "stale": False}
