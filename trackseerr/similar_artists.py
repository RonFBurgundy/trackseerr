"""Similar artists and artist top tracks from keyless sources first, Deezer second, Last.fm last."""

from __future__ import annotations

import logging
from dataclasses import asdict, dataclass
from typing import Any, Optional

import requests

from trackseerr import listenbrainz_auth
from trackseerr.artist_photos import artist_photo
from trackseerr.clients.import_lists.base import ImportListError, get_json
from trackseerr.mb_metadata_store import MbMetadataStore, get_shared_enricher, ttl_with_jitter
from trackseerr.storage_common import clean_library_name

logger = logging.getLogger(__name__)

LB_SIMILAR_URL = "https://labs.api.listenbrainz.org/similar-artists/json"
LB_ALGORITHM = "session_based_days_7500_session_300_contribution_5_threshold_10_limit_100_filter_True_skip_30"
LB_TOP_RECORDINGS_URL = "https://api.listenbrainz.org/1/popularity/top-recordings-for-artist/{mbid}"
LB_SIMILAR_RECORDINGS_URL = "https://labs.api.listenbrainz.org/similar-recordings/json"
LB_RECORDINGS_ALGORITHM = "session_based_days_9000_session_300_contribution_5_threshold_15_limit_50_skip_30"
LASTFM_URL = "https://ws.audioscrobbler.com/2.0/"
CACHE_TTL_SECONDS = 7 * 86400.0

_MB_RELATION_SCORES = {"member": 0.6, "band": 0.6, "subgroup": 0.6, "collaboration": 0.4}
_DEEZER_SCORE_FACTOR = 0.9
_EXTRA_PROVIDER_BOOST = 0.1
_FETCH_DEPTH = 100
_LB_TOP_FETCH = 50

# What a provider call may raise: HTTP/JSON failures from get_json, network errors from the Deezer/enricher
# clients and malformed payloads.
_LB_FAILURE_TTL_SECONDS = 6 * 3600.0
DEGRADED_TTL = 6 * 3600.0  # a partial result built while ListenBrainz was paused
_LB_COOLDOWN_NEGATIVE_SECONDS = 20 * 60.0  # just past the ListenBrainz cool-down
_LB_TRANSIENT_FAILURE_SECONDS = 20 * 60.0  # timeouts, 5xx and connection errors are remembered briefly
_PROVIDER_ERRORS = (ImportListError, requests.RequestException, ValueError, TypeError, KeyError, AttributeError)


@dataclass(frozen=True)
class SimilarArtist:
    name: str
    mbid: Optional[str]
    score: float
    source: str
    relation: Optional[str] = None
    picture: Optional[str] = None
    deezer_id: Optional[str] = None


@dataclass(frozen=True)
class TopTrack:
    title: str
    artist: str
    album: Optional[str] = None
    recording_mbid: Optional[str] = None
    cover_url: Optional[str] = None


def _resolve_mbid(db: Any, name: str, mbid: Optional[str]) -> Optional[str]:
    clean = (mbid or "").strip()
    if clean:
        return clean
    try:
        _ok, resolved = get_shared_enricher(db).resolve_artist_mbid(name)
    except _PROVIDER_ERRORS as exc:
        logger.warning("similar_artists: MBID lookup for %r failed: %s", name, exc)
        return None
    return (resolved or "").strip() or None


def _cached_mbid(db: Any, name: str, mbid: Optional[str]) -> Optional[str]:
    """Like ``_resolve_mbid`` but only ever reads caches (no network)."""
    clean = (mbid or "").strip()
    if clean:
        return clean
    from trackseerr.clients.mbid_enricher import _sanitize_lucene_query, unpack_artist_entry

    query = _sanitize_lucene_query(name)
    if not query:
        return None
    try:
        hit, data = get_shared_enricher(db)._lookup(f"artist:v2:{query.lower()}")
    except _PROVIDER_ERRORS as exc:
        logger.warning("similar_artists: cached MBID lookup for %r failed: %s", name, exc)
        return None
    return (unpack_artist_entry(data)[0] or "").strip() or None if hit else None


def _numeric_deezer_id(discovery: Any, name: str) -> Optional[str]:
    try:
        hit = discovery.search_artist(name)
    except _PROVIDER_ERRORS as exc:
        logger.warning("similar_artists: Deezer artist search for %r failed: %s", name, exc)
        return None
    if not isinstance(hit, dict):
        return None
    tail = str(hit.get("id") or "").rsplit(":", 1)[-1].strip()
    return tail if tail.isdigit() else None


def _listenbrainz_get(db: Any, url: str, params: Optional[dict[str, Any]] = None) -> Any:
    """GET a ListenBrainz URL with the saved token; a 401/429 answer starts the ListenBrainz cool-down."""
    try:
        return get_json(url, params=params, headers=listenbrainz_auth.service_headers(db))
    except ImportListError as exc:
        listenbrainz_auth.note_failure(exc.status)
        raise


def _listenbrainz_similar(db: Any, mbid: str) -> list[SimilarArtist]:
    data = _listenbrainz_get(db, LB_SIMILAR_URL, {"artist_mbids": mbid, "algorithm": LB_ALGORITHM})
    rows = [r for r in (data or []) if isinstance(r, dict) and r.get("name") and r.get("artist_mbid") != mbid]
    if not rows:
        return []
    top = max(float(r.get("score") or 0.0) for r in rows)
    out: list[SimilarArtist] = []
    for r in rows:
        score = float(r.get("score") or 0.0) / top if top > 0 else 0.0
        out.append(SimilarArtist(str(r["name"]), r.get("artist_mbid") or None, min(1.0, score), "listenbrainz"))
    return out


def _musicbrainz_related(db: Any, mbid: str) -> list[SimilarArtist]:
    details = get_shared_enricher(db).get_artist_details(mbid)
    out: list[SimilarArtist] = []
    for rel in (details or {}).get("related_artists") or []:
        score = _MB_RELATION_SCORES.get(str(rel.get("relation")))
        if score is None or not rel.get("name"):
            continue
        out.append(SimilarArtist(str(rel["name"]), rel.get("mbid") or None, score, "musicbrainz", relation=rel["relation"]))
    return out


def _deezer_related(discovery: Any, name: str, limit: int) -> list[SimilarArtist]:
    num_id = _numeric_deezer_id(discovery, name)
    if not num_id:
        return []
    rows = [r for r in (discovery.get_related_artists(num_id, limit=limit) or []) if r.get("name")]
    out: list[SimilarArtist] = []
    for rank, r in enumerate(rows):
        score = (1.0 - rank / len(rows)) * _DEEZER_SCORE_FACTOR
        rid = str(r.get("id") or "").rsplit(":", 1)[-1].strip()
        out.append(
            SimilarArtist(str(r["name"]), None, score, "deezer", picture=r.get("picture") or None, deezer_id=rid or None)
        )
    return out


def _lastfm_similar(db: Any, config: Optional[Any], name: str, limit: int) -> list[SimilarArtist]:
    from trackseerr.scrobbling import get_lastfm_credentials  # heavy client stack; only needed here

    key = (get_lastfm_credentials(db, config)[0] or "").strip()
    if not key:
        return []
    data = get_json(
        LASTFM_URL,
        params={"method": "artist.getsimilar", "artist": name, "api_key": key, "format": "json", "limit": limit},
    )
    rows = ((data or {}).get("similarartists") or {}).get("artist") or []
    out: list[SimilarArtist] = []
    for r in rows:
        if isinstance(r, dict) and r.get("name"):
            out.append(
                SimilarArtist(str(r["name"]), (r.get("mbid") or "").strip() or None, float(r.get("match") or 0.0), "lastfm")
            )
    return out


def _run_provider(label: str, fn: Any, *args: Any) -> tuple[list[SimilarArtist], bool]:
    """Runs one provider; returns ``(items, failed)`` so callers can tell "no answer" from "nobody known"."""
    try:
        return fn(*args), False
    except _PROVIDER_ERRORS as exc:
        logger.warning("similar_artists: %s failed: %s", label, exc)
        return [], True


def _merge(batches: list[list[SimilarArtist]], seed_name: str, limit: int) -> list[SimilarArtist]:
    seed_clean = clean_library_name(seed_name)
    merged: dict[str, dict[str, Any]] = {}
    by_clean: dict[str, str] = {}
    by_mbid: dict[str, str] = {}
    for batch in batches:
        seen_here: set[str] = set()
        for art in batch:
            clean = clean_library_name(art.name)
            if not clean or clean == seed_clean:
                continue
            key = by_mbid.get(art.mbid or "") or by_clean.get(clean) or (art.mbid or clean)
            if key in seen_here:
                continue
            seen_here.add(key)
            _fold_into(merged, key, art)
            by_clean.setdefault(clean, key)
            if art.mbid:
                by_mbid.setdefault(art.mbid, key)
    ranked = [_finish(e) for e in merged.values()]
    ranked.sort(key=lambda a: (-a.score, a.name.lower()))
    return ranked[:limit]


def _fold_into(merged: dict[str, dict[str, Any]], key: str, art: SimilarArtist) -> None:
    entry = merged.get(key)
    if entry is None:
        merged[key] = {"art": art, "best": art.score, "extra": 0}
        return
    entry["best"] = max(entry["best"], art.score)
    entry["extra"] += 1
    cur: SimilarArtist = entry["art"]
    entry["art"] = SimilarArtist(
        cur.name,
        cur.mbid or art.mbid,
        cur.score,
        cur.source,
        relation=cur.relation or art.relation,
        picture=cur.picture or art.picture,
        deezer_id=cur.deezer_id or art.deezer_id,
    )


def _finish(entry: dict[str, Any]) -> SimilarArtist:
    art: SimilarArtist = entry["art"]
    score = min(1.0, entry["best"] + _EXTRA_PROVIDER_BOOST * entry["extra"])
    return SimilarArtist(art.name, art.mbid, score, art.source, art.relation, art.picture, art.deezer_id)


def similar_artists(
    db: Any,
    discovery: Any,
    name: str,
    mbid: Optional[str] = None,
    limit: int = 20,
    config: Optional[Any] = None,
    cache_only: bool = False,
) -> list[SimilarArtist]:
    """Similar artists for ``name``: ListenBrainz and MusicBrainz relations, Deezer if short, Last.fm last.

    ``cache_only=True`` never touches the network: a cache miss returns ``[]``.
    """
    mbid = _cached_mbid(db, name, mbid) if cache_only else _resolve_mbid(db, name, mbid)
    cache_key = f"similar_artists:v2:{mbid or clean_library_name(name)}"
    store = MbMetadataStore(db)
    hit, cached = store.get(cache_key)
    if hit:
        return [SimilarArtist(**row) for row in (cached or [])][:limit]
    if cache_only:
        return []

    batches: list[list[SimilarArtist]] = []
    any_failed = False

    def _add(label: str, fn: Any, *args: Any) -> None:
        nonlocal any_failed
        items, failed = _run_provider(label, fn, *args)
        batches.append(items)
        any_failed = any_failed or failed

    lb_skipped = False
    if mbid:
        if listenbrainz_auth.cooling_down():
            lb_skipped = True
            any_failed = True
        else:
            _add("ListenBrainz", _listenbrainz_similar, db, mbid)
        _add("MusicBrainz", _musicbrainz_related, db, mbid)
    if len(_merge(batches, name, limit)) < limit:
        _add("Deezer", _deezer_related, discovery, name, _FETCH_DEPTH)
    if len(_merge(batches, name, limit)) < min(limit, 5):
        _add("Last.fm", _lastfm_similar, db, config, name, _FETCH_DEPTH)

    result = _merge(batches, name, _FETCH_DEPTH)
    if result:
        ttl = DEGRADED_TTL if lb_skipped else CACHE_TTL_SECONDS
        store.put(cache_key, "similar_artists", [asdict(a) for a in result], ttl_with_jitter(ttl))
    elif any_failed:
        logger.info("similar_artists: not caching empty result for %s (a provider failed)", name)
    else:
        store.put_negative(cache_key, "similar_artists", [])
    return result[:limit]


def _listenbrainz_top(db: Any, mbid: str, limit: int) -> list[TopTrack]:
    data = _listenbrainz_get(db, LB_TOP_RECORDINGS_URL.format(mbid=mbid))
    out: list[TopTrack] = []
    for r in data or []:
        if not isinstance(r, dict) or not r.get("recording_name"):
            continue
        release, caa_id = r.get("caa_release_mbid"), r.get("caa_id")
        cover = f"https://coverartarchive.org/release/{release}/{caa_id}-250.jpg" if release and caa_id else None
        out.append(
            TopTrack(
                str(r["recording_name"]),
                str(r.get("artist_name") or ""),
                r.get("release_name") or None,
                r.get("recording_mbid") or None,
                cover,
            )
        )
    return out[:limit]


def _cached_listenbrainz_top(db: Any, mbid: str, limit: int) -> list[TopTrack]:
    store = MbMetadataStore(db)
    cache_key = f"lb_top_tracks:v1:{mbid}"
    hit, cached = store.get(cache_key)
    if hit:
        return [TopTrack(**row) for row in (cached or [])][:limit]
    if listenbrainz_auth.cooling_down():
        return []
    tracks: list[TopTrack] = []
    failed = False
    rate_limited = False
    try:
        tracks = _listenbrainz_top(db, mbid, _LB_TOP_FETCH)
    except _PROVIDER_ERRORS as exc:
        invalid_json = isinstance(exc, ImportListError) and "invalid JSON" in str(exc)
        (logger.info if invalid_json else logger.warning)("similar_artists: ListenBrainz top tracks failed: %s", exc)
        failed = True
        # An HTML error page instead of JSON is transient; back off like a 401/429 but without the global cool-down.
        rate_limited = invalid_json or (isinstance(exc, ImportListError) and exc.status in (401, 429))
    if tracks:
        store.put(cache_key, "lb_top_tracks", [asdict(t) for t in tracks], ttl_with_jitter(CACHE_TTL_SECONDS))
    elif failed:
        # Only a 401/429 gets a short negative entry (just past the cool-down); timeouts, connection errors and
        # 5xx are transient and are retried on the next view.
        if rate_limited:
            store.put(cache_key, "lb_top_tracks", [], _LB_COOLDOWN_NEGATIVE_SECONDS)
    else:
        store.put_negative(cache_key, "lb_top_tracks", [])
    return tracks[:limit]


def _run_top(label: str, fn: Any, *args: Any) -> tuple[list[TopTrack], bool]:
    """``(tracks, failed)``; ``failed`` is True when the provider raised, so callers skip negative caching."""
    try:
        return fn(*args), False
    except _PROVIDER_ERRORS as exc:
        logger.warning("similar_artists: %s failed: %s", label, exc)
        return [], True


def _deezer_top(discovery: Any, name: str, limit: int) -> list[TopTrack]:
    num_id = _numeric_deezer_id(discovery, name)
    if not num_id:
        return []
    rows = discovery.get_artist_top_tracks(num_id, limit=limit) or []
    return [
        TopTrack(str(r["title"]), str(r.get("artist") or name), r.get("album") or None)
        for r in rows
        if isinstance(r, dict) and r.get("title")
    ][:limit]


def artist_top_tracks(db: Any, discovery: Any, name: str, mbid: Optional[str] = None, limit: int = 5) -> list[TopTrack]:
    """An artist's top tracks: ListenBrainz popularity first, Deezer when that gives nothing."""
    mbid = _resolve_mbid(db, name, mbid)
    tracks = _cached_listenbrainz_top(db, mbid, limit) if mbid else []
    if tracks:
        return tracks
    return _run_top("Deezer top tracks", _deezer_top, discovery, name, limit)[0]


def cached_artist_picture(db: Any, mbid: str) -> tuple[bool, Optional[str]]:
    """``(hit, cover)`` from the cached ListenBrainz top-tracks entry only (no request); ``hit`` False when not cached."""
    hit, cached = MbMetadataStore(db).get(f"lb_top_tracks:v1:{mbid}")
    if not hit:
        return False, None
    for row in cached or []:
        cover = row.get("cover_url") if isinstance(row, dict) else None
        if cover:
            return True, str(cover)
    return True, None


def artist_picture(
    db: Any, discovery: Any, name: str, mbid: Optional[str] = None, *, allow_network: bool = True
) -> Optional[str]:
    """Keyless artist image: a Wikimedia Commons photo first (cache only when ``allow_network`` is False), then the
    cover of the release behind their most popular recording, or None."""
    resolved = _resolve_mbid(db, name, mbid)
    if resolved:
        photo = artist_photo(db, resolved, allow_network=allow_network)
        if photo:
            return photo
    tracks = artist_top_tracks(db, discovery, name, mbid, limit=1)
    for t in tracks:
        if t.cover_url:
            return t.cover_url
    return None


def _itunes_artist(discovery: Any, name: str) -> Optional[dict[str, Optional[str]]]:
    # _search_itunes has no artist entity; album results carry the artist name and artist_discovery_id.
    want = clean_library_name(name)
    for item in discovery._search_itunes(name, "album", limit=5) or []:
        artist_id = item.get("artist_discovery_id")
        if artist_id and clean_library_name(item.get("artist") or "") == want:
            return {"id": str(artist_id), "picture": None}
    return None


def resolve_discovery_artist(discovery: Any, name: str) -> Optional[dict[str, Optional[str]]]:
    """Resolve ``name`` to a ``deezer:artist:<n>`` or ``itunes:artist:<n>`` discovery id (plus picture), or None."""
    try:
        hit = discovery.search_artist(name)
    except _PROVIDER_ERRORS as exc:
        logger.warning("similar_artists: Deezer artist search for %r failed: %s", name, exc)
        hit = None
    if isinstance(hit, dict) and hit.get("id"):
        return {"id": str(hit["id"]), "picture": hit.get("image_url") or None}
    try:
        return _itunes_artist(discovery, name)
    except _PROVIDER_ERRORS as exc:
        logger.warning("similar_artists: iTunes artist search for %r failed: %s", name, exc)
        return None


def _listenbrainz_similar_recordings(db: Any, mbid: str) -> list[TopTrack]:
    data = _listenbrainz_get(
        db, LB_SIMILAR_RECORDINGS_URL, {"recording_mbids": mbid, "algorithm": LB_RECORDINGS_ALGORITHM}
    )
    out: list[TopTrack] = []
    for r in data or []:
        if not isinstance(r, dict) or not r.get("recording_name") or not r.get("artist_credit_name"):
            continue
        if r.get("recording_mbid") == mbid:
            continue
        release, caa_id = r.get("caa_release_mbid"), r.get("caa_id")
        cover = f"https://coverartarchive.org/release/{release}/{caa_id}-250.jpg" if release and caa_id else None
        out.append(
            TopTrack(
                str(r["recording_name"]), str(r["artist_credit_name"]), r.get("release_name") or None,
                r.get("recording_mbid") or None, cover,
            )
        )
    return out


def similar_recordings(db: Any, mbid: str, limit: int = 20) -> list[TopTrack]:
    """Recordings listeners play in the same sessions as ``mbid`` (ListenBrainz), cached 7 days; [] when unavailable."""
    store = MbMetadataStore(db)
    cache_key = f"lb_similar_recordings:v1:{mbid}"
    hit, cached = store.get(cache_key)
    if hit:
        return [TopTrack(**row) for row in (cached or [])][:limit]
    if listenbrainz_auth.cooling_down():
        return []
    try:
        tracks = _listenbrainz_similar_recordings(db, mbid)
    except _PROVIDER_ERRORS as exc:
        logger.warning("similar_artists: ListenBrainz similar recordings failed: %s", exc)
        if isinstance(exc, ImportListError) and exc.status in (401, 429):
            store.put(cache_key, "lb_similar_recordings", [], _LB_COOLDOWN_NEGATIVE_SECONDS)
        else:
            store.put(cache_key, "lb_similar_recordings", [], _LB_TRANSIENT_FAILURE_SECONDS)
        return []
    if tracks:
        store.put(cache_key, "lb_similar_recordings", [asdict(t) for t in tracks], ttl_with_jitter(CACHE_TTL_SECONDS))
    else:
        store.put_negative(cache_key, "lb_similar_recordings", [])
    return tracks[:limit]
