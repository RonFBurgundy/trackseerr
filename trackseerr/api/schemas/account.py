"""Response models for ``/api/account`` (``api/routes/account.py``).

``MfaSetupResponse.secret`` and ``RecoveryCodesResponse.recovery_codes`` are deliberate one-time reveals to the owning user
after password re-authentication (the pending TOTP secret and freshly generated recovery codes). Nothing stored (password
hash, confirmed TOTP secret, hashed recovery codes) is ever declared here.
"""

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

from trackseerr.api.response_models import ApiModel
from trackseerr.api.schemas.users import QuotaSnapshot


class AutoApprove(ApiModel):
    tracks: bool
    albums: bool
    discographies: bool


class AccountResponse(ApiModel):
    id: str
    username: str
    auth_type: str
    mfa_enabled: bool
    mfa_required: bool
    recovery_codes_remaining: int
    quotas: QuotaSnapshot
    auto_approve: AutoApprove
    plays_recorded: bool = True
    media_account_linked: bool = True
    listenbrainz_connected: bool = False


class ChangePasswordResponse(ApiModel):
    status: str
    # Only on a gateway-forwarded call: the gateway re-issues the browser session from these markers.
    reissue_session: Optional[bool] = None
    session_floor_us: Optional[int] = None


class MfaSetupResponse(ApiModel):
    secret: str  # one-time reveal of the pending TOTP secret to its owner
    otpauth_uri: str


class RecoveryCodesResponse(ApiModel):
    recovery_codes: list[str]  # one-time reveal


class StatusResponse(ApiModel):
    status: str


class ConcertLocation(ApiModel):
    label: str
    latitude: float
    longitude: float
    country_code: Optional[str]
    radius_km: int
    updated_at: Optional[str] = None


class ConcertLocationResponse(ApiModel):
    location: Optional[ConcertLocation]


class CalendarFeedStatus(ApiModel):
    enabled: bool


class CalendarFeedCreated(ApiModel):
    enabled: bool
    path: str  # contains the raw token; returned only by the create/rotate call


class ConcertLocationUpdate(BaseModel):
    label: str = Field(..., min_length=1, max_length=200)
    latitude: float = Field(..., ge=-90, le=90)
    longitude: float = Field(..., ge=-180, le=180)
    country_code: Optional[str] = Field(None, max_length=2)
    radius_km: int = Field(80, ge=5, le=500)


class PlaceResult(ApiModel):
    label: str
    name: str
    admin1: Optional[str] = None
    country: Optional[str] = None
    country_code: Optional[str] = None
    latitude: float
    longitude: float


class PlaceSearchResponse(ApiModel):
    results: list[PlaceResult]


class FavoriteArtistIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    deezer_id: str = Field(default="", max_length=64)
    image_url: str = Field(default="", max_length=1000)
    rating: int = Field(default=5, ge=1, le=5)


class FavoriteArtistsUpdate(BaseModel):
    artists: list[FavoriteArtistIn] = Field(min_length=1, max_length=50)
    share_ratings: Optional[bool] = None


class FavoriteArtist(ApiModel):
    name: str
    deezer_id: str
    image_url: str
    rating: int


class RatingServer(ApiModel):
    server_id: str
    name: str
    kind: str
    stars: bool


class FavoriteRatingStatus(ApiModel):
    artist_name: str
    server_id: str
    status: str
    detail: str
    rating: int
    updated_at: str


class FavoriteArtistsResponse(ApiModel):
    artists: list[FavoriteArtist]
    onboarding_done: bool
    share_ratings: bool = False
    rating_servers: list[RatingServer] = []


class ArtistSuggestion(ApiModel):
    name: str
    deezer_id: str
    image_url: str


class TasteArtist(ApiModel):
    key: str
    name: str


class TasteSettings(ApiModel):
    liked_genres: list[str]
    hidden_genres: list[str]
    more_artists: list[TasteArtist]
    hidden_artists: list[TasteArtist]
    suggested_genres: list[str]


class TasteFeedbackEffect(ApiModel):
    lifted: int
    hidden: int
    favourite_added: bool
    favourites_full: bool = False
    rating_sent_to: list[str]


class TasteFeedbackResponse(TasteSettings):
    effect: TasteFeedbackEffect


class TasteGenresUpdate(BaseModel):
    liked: list[str] = Field(default_factory=list, max_length=50)
    hidden: list[str] = Field(default_factory=list, max_length=50)


class GemEventCreate(BaseModel):
    artist: str = Field(min_length=1, max_length=200)
    event: Literal["shown", "opened", "requested", "more", "hidden", "played"]


class GemEventResponse(ApiModel):
    ok: bool


class DiscoverEventCreate(BaseModel):
    row: str = Field(min_length=1, max_length=64)
    artist: str = Field(min_length=1, max_length=200)
    event: Literal["shown", "opened", "requested", "more", "hidden"]


class DiscoverEventResponse(ApiModel):
    ok: bool


class TasteFeedbackCreate(BaseModel):
    kind: Literal["like_genre", "hide_genre", "more_artist", "hide_artist"]
    name: str = Field(min_length=1, max_length=200)


class SpotifyHistoryJob(ApiModel):
    job_id: str


class SpotifyHistoryJobCreate(BaseModel):
    send_to_listenbrainz: bool = False
    total_plays: int = Field(0, ge=0, le=50_000_000)
    service: Literal["spotify", "ytmusic"] = Field(
        "spotify",
        description="Which history the plays come from. YouTube Music plays have no length and are filed as such.",
    )


class SpotifyPlaysBatch(BaseModel):
    """Rows are checked one by one on the server (a bad row is counted as rejected, not a failed request).

    Each row: ``a`` artist, ``t`` title, ``l`` album, ``p`` start time (ISO, UTC), ``ms`` milliseconds played.
    For a YouTube Music job ``ms`` is optional (the history has no play length) and ``v`` may carry the video id.
    ``batch_no`` numbers the batch so a retried call is not stored twice.
    """

    plays: list[Any] = Field(max_length=5000)
    batch_no: Optional[int] = Field(None, ge=0, le=100_000)


class SpotifyPlaysResult(ApiModel):
    accepted: int
    duplicates: int
    rejected: int


class SpotifyHistoryProgress(ApiModel):
    parsed: int
    imported: int
    duplicates: int
    skipped_short: int
    sent_to_listenbrainz: int
    total_plays: int = 0
    status: Literal["queued", "running", "completed", "failed"]
    message: Optional[str] = None
