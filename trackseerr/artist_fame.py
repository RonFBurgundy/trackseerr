"""How famous an artist is, from two independent signals so one blind spot cannot hide a star.

* ``users``: ListenBrainz listener count (skews toward European and electronic listeners, so famous
  hip-hop and pop acts look small).
* ``wiki_langs``: the number of Wikipedia language editions with an article about the artist (Wikidata
  sitelinks ending in ``wiki``). Reach across languages tracks fame across genres.

Score formula (0.0 obscure .. 1.0 world-famous)::

    users_norm = clamp(log10(users + 1) / log10(USERS_REF + 1))      # USERS_REF = 500,000 listeners
    wiki_norm  = clamp(ln(wiki_langs) / ln(WIKI_REF))                # WIKI_REF  = 100 language editions
    score      = max(USERS_WEIGHT * users_norm, wiki_norm)           # USERS_WEIGHT = 0.6

ListenBrainz users are discounted to 0.6 because its community skews niche (electronic, European), so a big user
count alone cannot rank an artist above one with broad Wikipedia reach. With no Wikipedia data the score is
``0.6 * users_norm``; with no users data it is ``wiki_norm``.

An artist unknown to both signals is left out of the result (callers treat that as "no idea").
"""

from __future__ import annotations

import logging
import math
import re
import sqlite3
from dataclasses import dataclass
from typing import Any, Collection, Optional

import requests

from trackseerr import __version__
from trackseerr.artist_popularity import listener_counts
from trackseerr.clients.mbid_enricher import ARTIST_DETAILS_KEY
from trackseerr.mb_metadata_store import MbMetadataStore, get_shared_enricher, ttl_with_jitter

logger = logging.getLogger(__name__)

WIKIDATA_API = "https://www.wikidata.org/w/api.php"
BATCH_SIZE = 50
REQUEST_TIMEOUT_SECONDS = 10
CACHE_TTL_SECONDS = 30 * 86400.0
FAILURE_TTL_SECONDS = 20 * 60.0
MB_LOOKUP_BUDGET = 40  # uncached MusicBrainz artist lookups per call; the cache covers the rest over builds
USERS_REF = 500_000
WIKI_REF = 100
USERS_WEIGHT = 0.6
# Wikidata sitelink sites that end in "wiki" but are not a Wikipedia language edition.
_NOT_LANGUAGE_EDITIONS = frozenset(
    {"commonswiki", "specieswiki", "metawiki", "wikidatawiki", "mediawikiwiki", "foundationwiki", "incubatorwiki",
     "outreachwiki", "sourceswiki", "donatewiki", "wikimaniawiki", "labswiki", "testwiki", "test2wiki"}
)
_QID = re.compile(r"/(Q\d+)(?:[/?#]|$)")


@dataclass
class FameBudget:
    """Live MusicBrainz artist lookups still allowed; one is shared by every fame call of a Discover build."""

    remaining: int = MB_LOOKUP_BUDGET

    def take(self) -> bool:
        if self.remaining <= 0:
            return False
        self.remaining -= 1
        return True


@dataclass(frozen=True)
class Fame:
    users: Optional[int]
    wiki_langs: Optional[int]
    score: float


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, value))


def score_of(users: Optional[int], wiki_langs: Optional[int]) -> Optional[float]:
    """The fame score for the two signals, or None when both are unknown."""
    parts: list[float] = []
    if users is not None:
        parts.append(USERS_WEIGHT * _clamp(math.log10(users + 1) / math.log10(USERS_REF + 1)))
    if wiki_langs is not None:
        parts.append(_clamp(math.log(wiki_langs) / math.log(WIKI_REF)) if wiki_langs > 0 else 0.0)
    return max(parts) if parts else None


def count_wikipedias(sitelinks: Any) -> int:
    """Wikipedia language editions among Wikidata ``sitelinks`` (only ``*wiki`` sites, not Commons and friends)."""
    if not isinstance(sitelinks, dict):
        return 0
    return sum(1 for site in sitelinks if isinstance(site, str) and site.endswith("wiki") and site not in _NOT_LANGUAGE_EDITIONS)


def _cache_key(qid: str) -> str:
    return f"wikidata_sitelinks:v1:{qid}"


def _fetch_sitelinks(qids: list[str]) -> dict[str, int]:
    """One request for up to 50 QIDs: the Wikipedia language count of each entity Wikidata returned."""
    resp = requests.get(
        WIKIDATA_API,
        params={"action": "wbgetentities", "ids": "|".join(qids), "props": "sitelinks", "format": "json"},
        headers={"User-Agent": f"Trackseerr/{__version__} (https://github.com/RonFBurgundy/trackseerr)", "Accept": "application/json"},
        timeout=REQUEST_TIMEOUT_SECONDS,
    )
    resp.raise_for_status()
    entities = (resp.json() or {}).get("entities")
    found: dict[str, int] = {}
    if isinstance(entities, dict):
        for qid, entity in entities.items():
            if isinstance(entity, dict) and "missing" not in entity:
                count = count_wikipedias(entity.get("sitelinks"))
                found[str(qid)] = count
                redirects = entity.get("redirects")
                if isinstance(redirects, dict) and redirects.get("from"):
                    found[str(redirects["from"])] = count  # a merged item answers under its target id
    return found


def _qid_langs(db: Any, qids: list[str], allow_network: bool = True) -> dict[str, int]:
    """Wikipedia language count per QID: cached 30 days, one batched request per 50 misses, failures cached 20 minutes."""
    store = MbMetadataStore(db)
    langs: dict[str, int] = {}
    missing: list[str] = []
    for qid in qids:
        hit, cached = store.get(_cache_key(qid))
        if not hit:
            missing.append(qid)
        elif isinstance(cached, dict) and isinstance(cached.get("langs"), int):
            langs[qid] = cached["langs"]
    for start in range(0, len(missing) if allow_network else 0, BATCH_SIZE):
        batch = missing[start : start + BATCH_SIZE]
        try:
            found = _fetch_sitelinks(batch)
        except (requests.RequestException, ValueError) as exc:
            logger.warning("artist_fame: Wikidata request failed: %s", exc)
            for qid in batch:
                store.put(_cache_key(qid), "wikidata_sitelinks", {"failed": True}, FAILURE_TTL_SECONDS)
            continue
        for qid in batch:
            if qid not in found:  # absent from the answer: not zero, just unknown
                continue
            store.put(_cache_key(qid), "wikidata_sitelinks", {"langs": found[qid]}, ttl_with_jitter(CACHE_TTL_SECONDS))
            langs[qid] = found[qid]
    return langs


def _qid_of(details: Any) -> Optional[str]:
    urls = details.get("urls") if isinstance(details, dict) else None
    resource = urls.get("wikidata") if isinstance(urls, dict) else None
    match = _QID.search(str(resource or ""))
    return match.group(1) if match else None


def _qids_for(
    db: Any, mbids: list[str], allow_network: bool = True, budget: Optional[FameBudget] = None
) -> dict[str, str]:
    """Wikidata QID per MBID from the enricher's artist details (cache first; at most ``MB_LOOKUP_BUDGET`` live lookups)."""
    enricher = get_shared_enricher(db)
    store = getattr(enricher, "_store", None)
    budget = budget if budget is not None else FameBudget()
    out: dict[str, str] = {}
    for mbid in mbids:
        clean = store.resolve_redirect(mbid) if store is not None else mbid
        hit, details = enricher._lookup(f"{ARTIST_DETAILS_KEY}{clean.lower()}")
        if not hit:
            if not allow_network or not budget.take():
                continue
            details = enricher.get_artist_details(mbid)
        qid = _qid_of(details)
        if qid:
            out[mbid] = qid
    return out


def _wiki_langs(
    db: Any, mbids: list[str], allow_network: bool = True, budget: Optional[FameBudget] = None
) -> dict[str, int]:
    """Wikipedia language count per MBID; artists with no Wikidata link or no answer yet are left out."""
    try:
        qids = _qids_for(db, mbids, allow_network, budget)
        if not qids:
            return {}
        langs = _qid_langs(db, list(dict.fromkeys(qids.values())), allow_network)
    except (requests.RequestException, ValueError, OSError) as exc:
        logger.warning("artist_fame: MusicBrainz artist lookup failed: %s", exc)
        return {}
    except sqlite3.Error as exc:
        logger.warning("artist_fame: metadata cache error, fame left out of this row: %s", exc)
        return {}
    return {mbid: langs[qid] for mbid, qid in qids.items() if qid in langs}


def fame(
    db: Any,
    mbids: Collection[str],
    users: Optional[dict[str, int]] = None,
    *,
    allow_network: bool = True,
    budget: Optional[FameBudget] = None,
) -> dict[str, Fame]:
    """``Fame`` per MBID; artists unknown to both signals are left out.

    ``users`` is an already fetched ``listener_counts`` result (skips a second lookup). ``allow_network=False`` reads
    the cache only; ``budget`` caps live MusicBrainz lookups across several calls.
    """
    wanted = list(dict.fromkeys(m for m in mbids if m))
    if not wanted:
        return {}
    counts = users if users is not None else listener_counts(db, wanted, allow_network=allow_network)
    langs = _wiki_langs(db, wanted, allow_network, budget)
    out: dict[str, Fame] = {}
    for mbid in wanted:
        score = score_of(counts.get(mbid), langs.get(mbid))
        if score is not None:
            out[mbid] = Fame(counts.get(mbid), langs.get(mbid), score)
    return out
