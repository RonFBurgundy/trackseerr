"""API route for where-to-buy store links."""

from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from trackseerr.api.dependencies import get_mbid_enricher, require_core_tier, require_user
from trackseerr.api.response_models import ApiModel
from trackseerr.artist_links import extract_mbid
from trackseerr.clients.mbid_enricher import MbidEnricherClient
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


@router.get("", response_model=StoreLinksResponse)
def get_store_links(
    release_group_mbid: Optional[str] = Query(default=None),
    artist_mbid: Optional[str] = Query(default=None),
    artist: Optional[str] = Query(default=None, max_length=300),
    album: Optional[str] = Query(default=None, max_length=300),
    enricher: MbidEnricherClient = Depends(get_mbid_enricher),
) -> StoreLinksResponse:
    """Where to buy this album or artist: store links from MusicBrainz, plus a Bandcamp search."""
    clean_rg = _validate_mbid(release_group_mbid)
    clean_artist = _validate_mbid(artist_mbid)

    if clean_rg is not None:
        urls = enricher.get_release_group_store_urls(clean_rg)
    elif clean_artist is not None:
        urls = enricher.get_artist_store_urls(clean_artist)
    else:
        urls = []

    links = build_store_links(urls, artist=artist, album=album)
    return StoreLinksResponse(links=[StoreLinkRecord(**link.to_dict()) for link in links])
