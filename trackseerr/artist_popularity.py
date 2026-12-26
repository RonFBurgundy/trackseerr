"""ListenBrainz listener counts per artist, cached, used to tell famous artists from hidden gems."""

from __future__ import annotations

import logging
from typing import Any, Collection, Optional

import requests

from trackseerr import listenbrainz_auth
from trackseerr.clients.import_lists.base import _DEFAULT_HEADERS
from trackseerr.mb_metadata_store import MbMetadataStore, ttl_with_jitter

logger = logging.getLogger(__name__)

LB_POPULARITY_URL = "https://api.listenbrainz.org/1/popularity/artist"
CACHE_TTL_SECONDS = 7 * 86400.0
BATCH_SIZE = 100
REQUEST_TIMEOUT_SECONDS = 10


def _cache_key(mbid: str) -> str:
    return f"artist_popularity:v1:{mbid}"


def _fetch_batch(db: Any, mbids: list[str]) -> dict[str, int]:
    """One POST for up to 100 MBIDs; the listener count of each artist ListenBrainz knows."""
    resp = requests.post(
        LB_POPULARITY_URL,
        json={"artist_mbids": mbids},
        headers={**_DEFAULT_HEADERS, **listenbrainz_auth.service_headers(db)},
        timeout=REQUEST_TIMEOUT_SECONDS,
    )
    resp.raise_for_status()
    found: dict[str, int] = {}
    for row in resp.json() or []:
        if not isinstance(row, dict) or not row.get("artist_mbid"):
            continue
        users: Optional[Any] = row.get("total_user_count")
        if isinstance(users, int) and not isinstance(users, bool):
            found[str(row["artist_mbid"])] = users
    return found


def listener_counts(db: Any, mbids: Collection[str], allow_network: bool = True) -> dict[str, int]:
    """ListenBrainz listener count per MBID; artists it does not know are left out.

    Results (and misses) are cached for a week. A failed request returns what the cache already had.
    ``allow_network=False`` returns cached counts only and never makes a request.
    """
    wanted = list(dict.fromkeys(m for m in mbids if m))
    store = MbMetadataStore(db)
    counts: dict[str, int] = {}
    missing: list[str] = []
    for mbid in wanted:
        hit, cached = store.get(_cache_key(mbid))
        if not hit:
            missing.append(mbid)
        elif isinstance(cached, int):
            counts[mbid] = cached
    for start in range(0, len(missing) if allow_network else 0, BATCH_SIZE):
        if listenbrainz_auth.cooling_down():
            break
        batch = missing[start : start + BATCH_SIZE]
        try:
            found = _fetch_batch(db, batch)
        except (requests.RequestException, ValueError) as exc:
            response = getattr(exc, "response", None)
            listenbrainz_auth.note_failure(getattr(response, "status_code", None))
            logger.warning("artist_popularity: ListenBrainz popularity request failed: %s", exc)
            if response is None:
                break  # connection/parse failure: do not retry every remaining batch in this call
            continue
        for mbid in batch:
            users = found.get(mbid)
            store.put(_cache_key(mbid), "artist_popularity", users, ttl_with_jitter(CACHE_TTL_SECONDS))
            if users is not None:
                counts[mbid] = users
    return counts
