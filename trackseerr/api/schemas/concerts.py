"""Response models for the concerts API."""

from __future__ import annotations

from typing import Optional

from pydantic import Field

from trackseerr.api.response_models import ApiModel


class ConcertArtist(ApiModel):
    """A library artist linked to a concert show (artist_id is admin only)."""

    artist_name: str
    role: str
    artist_id: Optional[str] = None


class ConcertShow(ApiModel):
    """One upcoming show."""

    id: str
    name: str
    local_date: str
    starts_at: Optional[str] = None
    venue_name: Optional[str] = None
    city: Optional[str] = None
    region: Optional[str] = None
    country_code: Optional[str] = None
    distance_km: Optional[float] = None
    ticket_url: Optional[str] = None
    image_url: Optional[str] = None
    provider: str
    artists: list[ConcertArtist]
    saved: bool = False
    reason: Optional[str] = None
    support_acts: list[str] = Field(default_factory=list)


class ConcertShowList(ApiModel):
    """A list of shows plus whether the caller has a saved location."""

    items: list[ConcertShow]
    location_set: bool = True
    location_label: Optional[str] = None
    radius_km: Optional[int] = None
    last_checked_at: Optional[str] = None


class SavedShowResponse(ApiModel):
    """Result of saving or unsaving a show."""

    event_id: str
    saved: bool
