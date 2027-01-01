"""Pydantic schemas for the multi-server media-servers admin API."""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field

from trackseerr.api.response_models import ApiModel


class MediaServerItem(ApiModel):
    id: str
    kind: Literal["plex", "subsonic", "jellyfin"]
    source: str
    name: str
    url: str
    username: str
    password: str
    api_key: str
    music_section: str
    verify_ssl: bool
    link_url: str = ""
    enabled: bool
    use_refresh: bool
    use_playlists: bool
    use_users: bool
    use_scrobbles: bool
    use_ratings: bool
    use_rating_issues: bool
    rating_issue_max_stars: int
    rating_issue_existing: bool
    rating_issue_clear_on_fix: bool
    rating_issue_albums: bool
    is_login: bool
    sort_order: int
    locked: bool
    capabilities: dict[str, bool]


class MediaServerPayload(BaseModel):
    id: Optional[str] = None
    kind: Literal["plex", "subsonic", "jellyfin"]
    name: str = ""
    url: str = ""
    username: str = ""
    password: str = ""
    api_key: str = ""
    music_section: str = ""
    verify_ssl: bool = True
    link_url: str = ""
    enabled: bool = True
    use_refresh: bool = True
    use_playlists: bool = True
    use_users: bool = True
    use_scrobbles: bool = True
    use_ratings: bool = False
    use_rating_issues: bool = False
    rating_issue_max_stars: int = Field(1, ge=1, le=5)
    rating_issue_existing: bool = True
    rating_issue_clear_on_fix: bool = True
    rating_issue_albums: bool = Field(False, description="Also turn low album ratings into album issues")
    sort_order: int = 0


class MediaServerLoginPayload(BaseModel):
    server_id: Optional[str] = None


class MediaServerTestResult(ApiModel):
    ok: bool
    message: str = ""


class MediaServerDeletedResponse(ApiModel):
    status: str
    id: str


class MediaServerLoginResponse(ApiModel):
    status: str
    server_id: Optional[str] = None


class ServerLinkedUser(ApiModel):
    user_id: str
    server_username: str
    synthetic: bool = False


class MediaServerLinksGroup(ApiModel):
    server_id: str
    server_name: str
    kind: Literal["plex", "subsonic", "jellyfin"]
    users: list[ServerLinkedUser]


class ServerUserLinkPayload(BaseModel):
    server_username: str


class ServerUserLinkResponse(ApiModel):
    user_id: str
    server_id: str
    server_username: str
    source: str


class ServerUserLinkDeletedResponse(ApiModel):
    status: str
    server_id: str
    user_id: str
