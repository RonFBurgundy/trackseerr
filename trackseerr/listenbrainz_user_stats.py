"""A user's own ListenBrainz top artists, used as a taste source when TrackSeerr has no plays recorded for them.

Reads the public stats endpoint for the username saved in the user's scrobble settings. Results are cached per user
and range for 12 hours (20 minutes when ListenBrainz failed or has not computed the stats yet). Request paths pass
``fetch=False`` and only read the cache; Discover and taste map builds pass ``fetch=True``.
"""

from __future__ import annotations

import logging
from typing import Any
from urllib.parse import quote

from trackseerr import listenbrainz_auth
from trackseerr.clients.import_lists.base import ImportListError, get_json
from trackseerr.mb_metadata_store import MbMetadataStore, ttl_with_jitter

logger = logging.getLogger(__name__)

LB_API = "https://api.listenbrainz.org/1"
RANGES = ("month", "half_yearly", "all_time")
RESULT_TTL_SECONDS = 12 * 3600.0
FAILURE_TTL_SECONDS = 20 * 60.0
ARTIST_COUNT = 50


def range_for_days(days: int) -> str:
    """The ListenBrainz range that best covers a listen window of ``days`` days."""
    if days <= 31:
        return "month"
    if days <= 183:
        return "half_yearly"
    return "all_time"


def lb_username(db: Any, user_id: str) -> str:
    cfg = db.get_scrobble_config(str(user_id)) or {}
    return str(cfg.get("listenbrainz_username") or "").strip()


def _parse(body: Any) -> list[dict[str, Any]]:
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
            rows.append({"name": str(item["artist_name"]), "mbid": str(item.get("artist_mbid") or ""), "count": count})
    return rows


def user_artist_stats(db: Any, user_id: str, range_: str, *, fetch: bool) -> list[dict[str, Any]]:
    """Top artists (``name``, ``mbid``, ``count``) for the user's ListenBrainz account; ``[]`` when none or unavailable.

    With ``fetch=False`` only a cached answer is used and no request is made.
    """
    user_id = str(user_id)
    username = lb_username(db, user_id)
    if not username or range_ not in RANGES:
        return []
    store = MbMetadataStore(db)
    key = f"lb_user_artists:v1:{user_id}:{range_}"
    hit, cached = store.get(key)
    if hit:
        return list(cached or [])
    if not fetch or listenbrainz_auth.cooling_down():
        return []
    url = f"{LB_API}/stats/user/{quote(username, safe='')}/artists"
    try:
        body = get_json(
            url,
            params={"range": range_, "count": ARTIST_COUNT},
            headers=listenbrainz_auth.service_headers(db),
            ok_statuses=(200, 204),
        )
    except ImportListError as exc:
        logger.warning("ListenBrainz stats for user %s failed: %s", user_id, exc)
        listenbrainz_auth.note_failure(exc.status)
        store.put(key, "lb_user_artists", [], FAILURE_TTL_SECONDS)
        return []
    rows = _parse(body)  # a 204 (stats not ready yet) gives None and so []
    store.put(key, "lb_user_artists", rows, ttl_with_jitter(RESULT_TTL_SECONDS) if rows else FAILURE_TTL_SECONDS)
    return rows
