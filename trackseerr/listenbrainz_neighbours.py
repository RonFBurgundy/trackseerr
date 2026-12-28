"""Artists that ListenBrainz listeners with similar taste play a lot ("listeners like you").

Reads the user's most similar ListenBrainz users, then each neighbour's top artists for the year. An artist's score is
the sum over neighbours of ``similarity x share of that neighbour's listens``. Only a count of supporting neighbours is
kept, never their names. Results are cached per user for 24 hours and each neighbour's top list for 7 days.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from trackseerr import listenbrainz_auth
from trackseerr.clients.import_lists.base import ImportListError, get_json
from trackseerr.mb_metadata_store import MbMetadataStore, ttl_with_jitter
from trackseerr.storage_common import clean_library_name

logger = logging.getLogger(__name__)

LB_API = "https://api.listenbrainz.org/1"
RESULT_TTL_SECONDS = 24 * 3600.0
NEIGHBOUR_TTL_SECONDS = 7 * 24 * 3600.0
FAILURE_TTL_SECONDS = 20 * 60.0
REQUEST_SPACING_SECONDS = 0.25


@dataclass(frozen=True)
class NeighbourArtist:
    name: str
    mbid: str
    score: float
    supporters: tuple[str, ...]


def _spaced_get(
    url: str,
    headers: dict[str, str],
    params: dict[str, Any] | None,
    state: list[float],
    ok_statuses: tuple[int, ...] = (200,),
) -> Any:
    wait = REQUEST_SPACING_SECONDS - (time.monotonic() - state[0])
    if wait > 0:
        time.sleep(wait)
    try:
        return get_json(url, params=params, headers=headers, ok_statuses=ok_statuses)
    finally:
        state[0] = time.monotonic()


def _top_artists(db: Any, store: MbMetadataStore, name: str, per_neighbour: int, headers: dict[str, str], state: list[float]) -> list[dict[str, Any]]:
    key = f"lb_user_top_artists:v1:{name.lower()}"
    hit, cached = store.get(key)
    if hit:
        return list(cached or [])
    url = f"{LB_API}/stats/user/{quote(name, safe='')}/artists"
    body = _spaced_get(url, headers, {"count": per_neighbour, "range": "year"}, state, ok_statuses=(200, 204))
    if body is None:
        return []
    payload = body.get("payload") if isinstance(body, dict) else None
    raw = payload.get("artists") if isinstance(payload, dict) else None
    rows: list[dict[str, Any]] = []
    for item in raw or []:
        if not isinstance(item, dict) or not item.get("artist_name"):
            continue
        try:
            count = int(item.get("listen_count") or 0)
        except (TypeError, ValueError):
            continue
        if count > 0:
            rows.append(
                {"name": str(item["artist_name"]), "mbid": str(item.get("artist_mbid") or ""), "count": count}
            )
    store.put(key, "lb_user_top_artists", rows, ttl_with_jitter(NEIGHBOUR_TTL_SECONDS))
    return rows


def _similar_users(name: str, headers: dict[str, str], state: list[float]) -> list[tuple[str, float]]:
    body = _spaced_get(f"{LB_API}/user/{quote(name, safe='')}/similar-users", headers, None, state)
    raw = body.get("payload") if isinstance(body, dict) else None
    out: list[tuple[str, float]] = []
    for item in raw or []:
        if not isinstance(item, dict) or not item.get("user_name"):
            continue
        try:
            sim = float(item.get("similarity") or 0.0)
        except (TypeError, ValueError):
            continue
        if sim > 0:
            out.append((str(item["user_name"]), sim))
    out.sort(key=lambda p: -p[1])
    return out


def _aggregate(neighbours: list[tuple[float, list[dict[str, Any]]]], own: str) -> list[NeighbourArtist]:
    scores: dict[str, float] = {}
    supports: dict[str, int] = {}
    meta: dict[str, tuple[str, str]] = {}
    for sim, rows in neighbours:
        total = sum(r["count"] for r in rows)
        if total <= 0:
            continue
        for r in rows:
            key = r["mbid"] or f"name:{clean_library_name(r['name'])}"
            scores[key] = scores.get(key, 0.0) + sim * (r["count"] / total)
            supports[key] = supports.get(key, 0) + 1
            meta.setdefault(key, (r["name"], r["mbid"]))
    ranked = sorted(scores, key=lambda k: -scores[k])
    return [
        NeighbourArtist(meta[k][0], meta[k][1], scores[k], ("neighbour",) * supports[k]) for k in ranked
    ]


def neighbour_artists(
    db: Any, user_id: str, *, max_neighbours: int = 15, per_neighbour: int = 50
) -> list[NeighbourArtist]:
    """Artists played by this user's ListenBrainz neighbours, best first; ``[]`` when unlinked, cooling down or failing."""
    from trackseerr.listening_playlists import _lb_username

    username = _lb_username(db.get_scrobble_config(user_id) or {})
    if not username:
        return []
    store = MbMetadataStore(db)
    cache_key = f"lb_neighbour_artists:v1:{user_id}:{username.lower()}"
    hit, cached = store.get(cache_key)
    if hit:
        return [
            NeighbourArtist(r["name"], r["mbid"], float(r["score"]), tuple(r["supporters"])) for r in (cached or [])
        ]
    if listenbrainz_auth.cooling_down():
        return []
    headers = listenbrainz_auth.service_headers(db)
    state = [0.0]
    try:
        users = _similar_users(username, headers, state)[:max_neighbours]
        gathered: list[tuple[float, list[dict[str, Any]]]] = []
        for name, sim in users:
            if listenbrainz_auth.cooling_down():
                break
            try:
                gathered.append((sim, _top_artists(db, store, name, per_neighbour, headers, state)))
            except ImportListError as exc:
                if exc.status not in (204, 404):
                    raise
                logger.debug("listenbrainz_neighbours: skipping neighbour (HTTP %s)", exc.status)
    except ImportListError as exc:
        logger.warning("listenbrainz_neighbours: ListenBrainz request failed: %s", exc)
        listenbrainz_auth.note_failure(exc.status)
        store.put(cache_key, "lb_neighbour_artists", [], FAILURE_TTL_SECONDS)
        return []
    result = _aggregate(gathered, username)
    rows = [
        {"name": a.name, "mbid": a.mbid, "score": a.score, "supporters": list(a.supporters)} for a in result
    ]
    store.put(cache_key, "lb_neighbour_artists", rows, ttl_with_jitter(RESULT_TTL_SECONDS) if rows else FAILURE_TTL_SECONDS)
    return result
