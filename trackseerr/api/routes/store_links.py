"""API route for Listen & buy store links."""

from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from trackseerr.api.dependencies import get_mbid_enricher, require_core_tier, require_user
from trackseerr.api.response_models import ApiModel
from trackseerr.artist_links import extract_mbid
from trackseerr.clients.mbid_enricher import MbidEnricherClient
from trackseerr.lidarr_release import titles_match
from trackseerr.storage_common import clean_library_name
from trackseerr.store_links import build_store_links

router = APIRouter(dependencies=[Depends(require_user), Depends(require_core_tier)])


class StoreLinkRecord(ApiModel):
    """A single store purchase or search link."""

    store: str
    label: str
    url: str
    kind: Literal["direct", "search"]
    listen: bool = False


class StoreLinksResponse(ApiModel):
    """Response payload for store links lookup."""

    links: list[StoreLinkRecord]


def _validate_mbid(raw: Optional[str]) -> Optional[str]:
    if raw is None or not raw.strip():
        return None
    clean = extract_mbid(raw)
    if clean is None:
        raise HTTPException(status_code=422, detail="Invalid MBID")
    return clean


def _resolve_release_group(
    enricher: MbidEnricherClient, artist: str, album: str
) -> tuple[Optional[str], Optional[str]]:
    """Finds ``(release_group_mbid, artist_mbid)`` for names, only on a confident match (same title and artist)."""
    hits = enricher.search_release_groups(artist, album) or []
    wanted_artist = clean_library_name(artist)
    for hit in hits:
        if not titles_match(hit.get("title"), album):
            continue
        if clean_library_name(str(hit.get("artist_credit") or "")) != wanted_artist:
            continue
        artist_ids = hit.get("artist_ids") or []
        return str(hit["id"]), (str(artist_ids[0]) if len(artist_ids) == 1 else None)
    return None, None


@router.get("", response_model=StoreLinksResponse)
def get_store_links(
    release_group_mbid: Optional[str] = Query(default=None),
    artist_mbid: Optional[str] = Query(default=None),
    artist: Optional[str] = Query(default=None, max_length=300),
    album: Optional[str] = Query(default=None, max_length=300),
    enricher: MbidEnricherClient = Depends(get_mbid_enricher),
) -> StoreLinksResponse:
    """Listen & buy for an album or artist: MusicBrainz store links, then searches at the main stores."""
    clean_rg = _validate_mbid(release_group_mbid)
    clean_artist = _validate_mbid(artist_mbid)

    artist_name = (artist or "").strip()
    album_name = (album or "").strip()
    if clean_rg is None and artist_name and album_name:
        clean_rg, resolved_artist = _resolve_release_group(enricher, artist_name, album_name)
        clean_artist = clean_artist or resolved_artist

    urls: list[str] = []
    if clean_rg is not None:
        urls = enricher.get_release_group_store_urls(clean_rg)
    if not urls and clean_artist is not None:
        urls = enricher.get_artist_store_urls(clean_artist)

    links = build_store_links(urls, artist=artist, album=album)
    return StoreLinksResponse(links=[StoreLinkRecord(**link.to_dict()) for link in links])
