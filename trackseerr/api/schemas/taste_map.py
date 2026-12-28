"""Response models for the taste map endpoint."""

from __future__ import annotations

from typing import Literal, Optional

from trackseerr.api.response_models import ApiModel


class TasteMapGenre(ApiModel):
    name: str
    weight: float
    x: float
    y: float
    radius: float
    liked: bool = False


class TasteMapArtist(ApiModel):
    key: str
    name: str
    genre: str
    x: float
    y: float
    weight: float
    owned: bool
    liked: bool = False
    reason: Optional[str] = None
    library_artist_id: Optional[str] = None
    discovery_id: Optional[str] = None


class TasteMapLink(ApiModel):
    a: str
    b: str
    score: float


class TasteMap(ApiModel):
    genres: list[TasteMapGenre]
    artists: list[TasteMapArtist]
    links: list[TasteMapLink]
    window: str
    built_at: str
    status: Literal["ready", "building"] = "ready"
    profile_source: Literal["personal", "library"] = "personal"


class TasteMapTimeline(ApiModel):
    """Monthly snapshots of the trailing three months, keyed to the Through time map (window=time).

    ``genres`` is keyed by ``genre_key(name)`` (the layout identity, as ``TasteMapGenre`` has no key field).
    ``artists`` is keyed by ``TasteMapArtist.key`` (clean artist name) for artists on the ``time`` map.
    """

    months: list[str]
    genres: dict[str, list[float]]
    artists: dict[str, list[float]]
    built_at: str
    status: Literal["ready", "building"] = "ready"
