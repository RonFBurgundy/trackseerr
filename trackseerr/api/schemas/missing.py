"""Response models for ``/api/missing`` (``api/routes/missing.py``).

Skipped (file / plain-text / XML bodies): ``/csv``, ``/rss``, ``/text``. Everything here is admin only.
"""

from typing import Literal, Optional

from trackseerr.api.response_models import ApiModel


class MissingTrack(ApiModel):
    id: int
    playlist_id: str
    title: str
    artist: str
    album: str = ""
    url: str = ""
    lidarr_status: str
    monitor_state: Optional[Literal["monitored", "grabbed", "requested", "not_monitored"]] = None
    """Effective monitoring state in the active library manager (native or Lidarr)."""
    list_applied_at: Optional[str] = None
    artist_added_by_item: int = 0
    attempts: int = 0
    next_attempt_at: Optional[str] = None
    created_at: str


class MediaTrackHit(ApiModel):
    """A track search hit from Trackseerr's library or a media server."""

    id: Optional[str] = None
    track_id: Optional[str] = None
    rating_key: Optional[str] = None
    title: str
    artist: str
    album: Optional[str] = None
    duration: Optional[float] = None
    thumb: Optional[str] = None


class MatchOverride(ApiModel):
    id: int
    source_title: str
    source_artist: str
    plex_rating_key: str
    plex_title: str
    plex_artist: str
    track_id: Optional[str] = None
    kind: Optional[Literal["library", "server", "legacy"]] = None
    server_id: Optional[str] = None
    server_name: Optional[str] = None
    created_by: Optional[str] = None
    created_at: str


class MatchCreatedResponse(ApiModel):
    status: str
    override: MatchOverride


class MatchDeletedResponse(ApiModel):
    status: str
    id: int


class TrackAlias(ApiModel):
    """A source song mapped to a canonical song (``alias``) or flagged unmatchable (``ignore``); applied during sync."""

    id: int
    source_title: str
    source_artist: str
    source_key: str
    kind: Literal["alias", "ignore"]
    status: Literal["pending", "approved", "rejected"]
    target_title: Optional[str] = None
    target_artist: Optional[str] = None
    target_album: Optional[str] = None
    discovery_id: Optional[str] = None
    playlist_id: Optional[str] = None
    issue_id: Optional[str] = None
    suggested_by: Optional[str] = None
    decided_by: Optional[str] = None
    created_at: str
    decided_at: Optional[str] = None


class TrackAliasDeletedResponse(ApiModel):
    status: str
    id: int


class GrabResult(ApiModel):
    """``acquisition_coordinator.search_and_grab`` result: success carries the download, failures a message."""

    success: bool
    message: Optional[str] = None
    candidates_count: Optional[int] = None
    delayed: Optional[bool] = None
    pending_id: Optional[int] = None
    release_at: Optional[str] = None
    mode_changed: Optional[bool] = None
    retryable: Optional[bool] = None
    reason: Optional[str] = None
    download_id: Optional[str] = None
    download_hash: Optional[str] = None
    release: Optional[str] = None
    client: Optional[str] = None
    score: Optional[int] = None
