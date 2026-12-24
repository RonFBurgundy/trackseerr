"""Artist photos from Wikidata (property P18) served by Wikimedia Commons.

An artist's MBID maps to a Wikidata QID through the MusicBrainz artist details (the same mapping the fame module
uses). Wikidata's ``P18`` claim holds a Commons file name; the thumbnail URL is built from it. Per QID the answer is
cached 30 days (``""`` means the artist has no photo), a failed request 20 minutes. Commons images keep their own
licences; the README credits Wikimedia Commons.
"""

from __future__ import annotations

import logging
import sqlite3
from typing import Any, Collection, Optional
from urllib.parse import quote

import requests

from trackseerr import __version__
from trackseerr.artist_fame import BATCH_SIZE, REQUEST_TIMEOUT_SECONDS, WIKIDATA_API, FameBudget, _qids_for
from trackseerr.mb_metadata_store import MbMetadataStore, ttl_with_jitter

logger = logging.getLogger(__name__)

CACHE_TTL_SECONDS = 30 * 86400.0
FAILURE_TTL_SECONDS = 20 * 60.0
PHOTO_WIDTH = 300
FILE_PATH_URL = "https://commons.wikimedia.org/wiki/Special:FilePath/"
PHOTO_PREFIX = "https://commons.wikimedia.org/"


def _cache_key(qid: str) -> str:
    return f"wikidata_photo:v1:{qid}"


def photo_url(file_name: str) -> str:
    """Thumbnail URL for a Commons file name (spaces and non-ASCII are percent-encoded)."""
    return f"{FILE_PATH_URL}{quote(file_name.replace(' ', '_'), safe='')}?width={PHOTO_WIDTH}"


def is_commons_photo(url: Optional[str]) -> bool:
    return bool(url) and str(url).startswith(PHOTO_PREFIX)


def _p18_file(entity: Any) -> str:
    """The first P18 Commons file name of a Wikidata entity, or ""."""
    claims = entity.get("claims") if isinstance(entity, dict) else None
    for claim in (claims or {}).get("P18") or []:
        value = ((claim.get("mainsnak") or {}).get("datavalue") or {}).get("value") if isinstance(claim, dict) else None
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _fetch_photos(qids: list[str]) -> dict[str, str]:
    """One request for up to 50 QIDs: the photo URL (or "") of each entity Wikidata returned."""
    resp = requests.get(
        WIKIDATA_API,
        params={"action": "wbgetentities", "ids": "|".join(qids), "props": "claims", "format": "json"},
        headers={"User-Agent": f"Trackseerr/{__version__} (https://github.com/RonFBurgundy/trackseerr)", "Accept": "application/json"},
        timeout=REQUEST_TIMEOUT_SECONDS,
    )
    resp.raise_for_status()
    entities = (resp.json() or {}).get("entities")
    found: dict[str, str] = {}
    if isinstance(entities, dict):
        for qid, entity in entities.items():
            if isinstance(entity, dict) and "missing" not in entity:
                name = _p18_file(entity)
                url = photo_url(name) if name else ""
                found[str(qid)] = url
                redirects = entity.get("redirects")
                if isinstance(redirects, dict) and redirects.get("from"):
                    found[str(redirects["from"])] = url
    return found


def _qid_photos(db: Any, qids: list[str], allow_network: bool = True) -> dict[str, str]:
    """Photo URL per QID ("" = none): cached, one batched request per 50 misses, failures cached 20 minutes."""
    store = MbMetadataStore(db)
    photos: dict[str, str] = {}
    missing: list[str] = []
    for qid in qids:
        hit, cached = store.get(_cache_key(qid))
        if not hit:
            missing.append(qid)
        elif isinstance(cached, str):
            photos[qid] = cached
    for start in range(0, len(missing) if allow_network else 0, BATCH_SIZE):
        batch = missing[start : start + BATCH_SIZE]
        try:
            found = _fetch_photos(batch)
        except (requests.RequestException, ValueError) as exc:
            logger.warning("artist_photos: Wikidata request failed: %s", exc)
            for qid in batch:
                store.put(_cache_key(qid), "wikidata_photo", {"failed": True}, FAILURE_TTL_SECONDS)
            continue
        for qid in batch:
            if qid in found:
                store.put(_cache_key(qid), "wikidata_photo", found[qid], ttl_with_jitter(CACHE_TTL_SECONDS))
                photos[qid] = found[qid]
    return photos


def artist_photos(
    db: Any, mbids: Collection[str], allow_network: bool = True, budget: Optional[FameBudget] = None
) -> dict[str, str]:
    """Commons photo URL per MBID; artists with no photo or no answer yet are left out."""
    wanted = list(dict.fromkeys(m for m in mbids if m))
    if not wanted:
        return {}
    try:
        qids = _qids_for(db, wanted, allow_network, budget)
        if not qids:
            return {}
        photos = _qid_photos(db, list(dict.fromkeys(qids.values())), allow_network)
    except (requests.RequestException, ValueError, OSError) as exc:
        logger.warning("artist_photos: lookup failed: %s", exc)
        return {}
    except sqlite3.Error as exc:
        logger.warning("artist_photos: metadata cache error: %s", exc)
        return {}
    return {mbid: photos[qid] for mbid, qid in qids.items() if photos.get(qid)}


def artist_photo(
    db: Any, mbid: str, *, allow_network: bool = True, budget: Optional[FameBudget] = None
) -> Optional[str]:
    """The Commons photo URL for one artist, or None. ``allow_network=False`` reads caches only."""
    return artist_photos(db, [mbid], allow_network, budget).get(mbid)
