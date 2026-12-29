"""Response models for ``/api/library`` (``api/routes/library.py``).

Every route serves either the native catalog (SQLite rows) or Lidarr's live library mapped by ``lidarr_library``; the
two shapes overlap but are not equal, so the record models are the union and almost everything is optional. The routes
declare ``response_model_exclude_unset=True``, so a key a given mode never produces stays absent from the JSON exactly
as before (it is not turned into ``null``).
"""

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

from trackseerr.api.response_models import ApiModel

Number = int | float


# ----------------------------------------------------------------------------------------------- catalog records


class LibraryFileRecord(ApiModel):
    """A track's file. Native: a ``library_files`` row. Lidarr: ``{id, file_path, size_bytes, quality}``."""

    id: str
    track_id: Optional[str] = None
    file_path: Optional[str] = None
    relative_path: Optional[str] = None
    codec: Optional[str] = None
    bitrate: Optional[int] = None
    sample_rate: Optional[int] = None
    bits_per_sample: Optional[int] = None
    quality_name: Optional[str] = None
    size_bytes: Optional[int] = None
    cutoff_met: Optional[bool] = None
    date_added: Optional[str] = None
    updated_at: Optional[str] = None
    source: Optional[str] = None  # native: download, purchase, rip, manual or inbox (empty = unknown)
    source_store: Optional[str] = None  # native: the store a purchase came from
    quality: Optional[str] = None  # Lidarr mode only: the quality name of the track file


class OwnedElsewhere(ApiModel):
    """Reference to an equivalent track owned on another release."""

    track_id: str
    album_id: Optional[str] = None
    album_title: Optional[str] = None


class LibraryTrackRecord(ApiModel):
    """A library track (native row plus the list/detail enrichments, or Lidarr's mapped track)."""

    id: str
    album_id: Optional[str] = None
    artist_id: Optional[str] = None
    title: Optional[str] = None
    clean_title: Optional[str] = None
    track_number: Optional[int] = None
    disc_number: Optional[int] = None
    duration_seconds: Optional[float] = None
    monitored: Optional[bool] = None  # Lidarr tracks carry no flag: null
    foreign_track_id: Optional[str] = None
    mb_recording_id: Optional[str] = None
    isrc: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    last_searched_at: Optional[str] = None
    sort_title: Optional[str] = None
    artist_name: Optional[str] = None
    album_title: Optional[str] = None
    year: Optional[str] = None
    genre: Optional[str] = None
    album_cover_url: Optional[str] = None
    file: Optional[LibraryFileRecord] = None
    owned_elsewhere: Optional[OwnedElsewhere] = None
    has_file: Optional[bool] = None  # Lidarr mode only
    source: Optional[str] = None  # "lidarr" in Lidarr mode
    excluded: Optional[bool] = None
    exclusion_id: Optional[str] = None
    exclusion_reason: Optional[str] = None
    album_collecting: Optional[bool] = None  # native: the track's album is marked "Getting it myself"


class MbUnlinkedAlbum(ApiModel):
    """An album lacking a MusicBrainz release link."""

    id: str
    title: str
    artist_name: Optional[str] = None
    artist_id: Optional[str] = None
    year: Optional[int] = None
    release_date: Optional[str] = None
    track_count: int = 0
    file_count: int = 0
    mb_release_group_id: Optional[str] = None
    foreign_album_id: Optional[str] = None


class MbUnlinkedPage(ApiModel):
    """Paginated list of unlinked MusicBrainz albums."""

    items: list[MbUnlinkedAlbum]
    total: int
    page: int
    page_size: int


class MbReleaseSeed(ApiModel):
    """Pre-filled MusicBrainz Add-Release seeding payload."""

    action_url: str
    fields: list[list[str]]


class MbLinkRequest(ApiModel):
    """Request payload to link an album to a MusicBrainz release."""

    release_mbid: str


class MatchReleaseGroup(ApiModel):
    """A MusicBrainz release group offered as a match."""

    id: str
    title: str = ""
    primary_type: Optional[str] = None
    secondary_types: list[str] = []
    first_release_date: Optional[str] = None
    artist_credit: Optional[str] = None
    is_various: bool = False


class MatchTrackMapping(ApiModel):
    """How one album track maps onto a release track."""

    track_id: str
    title: str
    has_file: bool
    release_track_title: Optional[str] = None
    release_track_number: Optional[int] = None
    recording_id: Optional[str] = None


class MatchCandidate(MatchReleaseGroup):
    """A suggested release group with its per-track mapping and confidence."""

    target_artist: str
    mapped: int
    track_count: int
    track_map: list[MatchTrackMapping]
    confidence: int
    reasons: list[str]


class MatchAlbumSummary(ApiModel):
    """The unlinked album suggestions are for."""

    id: str
    title: str
    artist_name: str = ""
    track_count: int = 0


class MatchSuggestionsResponse(ApiModel):
    """Ranked MusicBrainz match suggestions for one unlinked album."""

    album: MatchAlbumSummary
    candidates: list[MatchCandidate]
    unavailable: bool = False


class MatchApplyRequest(ApiModel):
    """The release group the admin picked and the recording id chosen for each track."""

    release_group: MatchReleaseGroup
    track_recordings: dict[str, str] = {}


class MatchApplyResponse(ApiModel):
    """Outcome of applying a suggested match."""

    album_id: str
    merged: bool
    conflict: bool


class StoredMatchSuggestion(ApiModel):
    """The best unsure MusicBrainz match kept for one unlinked album."""

    album_id: str
    album_title: str
    artist_name: str = ""
    track_count: int = 0
    confidence: int
    files_found: int
    file_count: int
    candidate: MatchCandidate
    computed_at: str


class StoredMatchSuggestionsPage(ApiModel):
    """One page of stored match suggestions, most confident first."""

    items: list[StoredMatchSuggestion]
    total: int
    page: int
    page_size: int


class StoredMatchApplyRequest(ApiModel):
    """Albums whose stored suggestion should be applied."""

    album_ids: list[str] = Field(min_length=1, max_length=500)


class StoredMatchApplyResult(ApiModel):
    """Outcome of applying one stored suggestion."""

    album_id: str
    final_album_id: str
    status: Literal["applied", "conflict", "missing", "error"]
    message: Optional[str] = None


class StoredMatchApplyResponse(ApiModel):
    """Per-album outcomes of a bulk apply."""

    results: list[StoredMatchApplyResult]


class LibraryAlbumRecord(ApiModel):
    """A library album (native row plus enrichments, or Lidarr's mapped album)."""

    id: str
    artist_id: Optional[str] = None
    title: Optional[str] = None
    clean_title: Optional[str] = None
    foreign_album_id: Optional[str] = None
    release_date: Optional[str] = None
    year: Optional[int] = None
    album_type: Optional[str] = None
    monitored: Optional[bool] = None
    monitored_by_hand: bool = False
    collecting_since: Optional[str] = None
    physical_formats: list[str] = Field(default_factory=list)  # native: copies you own (cd, vinyl, cassette, other)
    physical_plan: Optional[str] = None  # native: rip, download or none
    file_sources: list[str] = Field(default_factory=list)  # native: where this album's files came from
    file_source_stores: list[str] = Field(default_factory=list)  # native: stores its purchased files came from
    compilation_artist: Optional[str] = None
    path: Optional[str] = None
    cover_url: Optional[str] = None
    total_tracks: Optional[int] = None
    mb_release_group_id: Optional[str] = None
    mb_release_id: Optional[str] = None
    edition_pinned: Optional[bool] = None
    genres: Optional[str] = None
    sort_title: Optional[str] = None
    secondary_types: Optional[list[str]] = None
    art_version: Optional[str] = None
    art_last_served_at: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    artist_name: Optional[str] = None
    track_count: Optional[int] = None
    track_file_count: Optional[int] = None
    cutoff_unmet_track_count: Optional[int] = None  # native only: tracks whose file is below the quality cutoff
    missing_track_count: Optional[int] = None  # native: monitored tracks on monitored albums without a file
    collecting_missing_track_count: Optional[int] = None  # native: the missing ones on "Getting it myself" albums
    in_profile: Optional[bool] = None  # artist detail: inside the artist's metadata profile (informational)
    order_index: Optional[int] = None  # collection detail only
    tracks: Optional[list[LibraryTrackRecord]] = None  # album detail only
    mbid: Optional[str] = None  # Lidarr mode
    added_at: Optional[str] = None  # Lidarr mode
    size_bytes: Optional[int] = None  # Lidarr mode
    source: Optional[str] = None  # "lidarr" in Lidarr mode
    excluded: Optional[bool] = None
    exclusion_id: Optional[str] = None
    exclusion_reason: Optional[str] = None


class LibraryArtistFields(ApiModel):
    """Every artist key either mode produces (``name`` is required on ``LibraryArtistRecord``)."""

    id: str
    name: Optional[str] = None
    clean_name: Optional[str] = None
    foreign_artist_id: Optional[str] = None
    path: Optional[str] = None
    monitored: Optional[bool] = None
    monitor_option: Optional[str] = None  # None: Lidarr reported no native-equivalent preset
    quality_profile_id: Optional[str] = None
    metadata_profile_id: Optional[int] = None
    metadata_json: Optional[str] = None
    mbid: Optional[str] = None
    image_url: Optional[str] = None
    banner_url: Optional[str] = None
    bio: Optional[str] = None
    genres: Optional[str | list[str]] = None  # native: stored text; Lidarr: a list
    country: Optional[str] = None
    artist_type: Optional[str] = None
    member_count: Optional[int] = None
    begin_year: Optional[int] = None
    end_year: Optional[int] = None
    popularity: Optional[int] = None
    fame: Optional[int] = None  # 0-100 popularity score; None when unknown
    excluded: Optional[bool] = None
    exclusion_id: Optional[str] = None
    exclusion_reason: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    sort_name: Optional[str] = None
    pending_profile_recompute: Optional[int] = None
    art_version: Optional[str] = None
    art_last_served_at: Optional[str] = None
    tags: Optional[list[int]] = None
    album_count: Optional[int] = None
    owned_album_count: Optional[int] = None
    track_count: Optional[int] = None
    discovery_id: Optional[str] = None
    albums: Optional[list[LibraryAlbumRecord]] = None  # artist detail only
    added_at: Optional[str] = None  # Lidarr mode
    total_track_count: Optional[int] = None  # Lidarr mode
    track_file_count: Optional[int] = None  # Lidarr mode
    cutoff_unmet_track_count: Optional[int] = None  # native only: tracks whose file is below the quality cutoff
    missing_track_count: Optional[int] = None  # native: monitored tracks on monitored albums without a file
    collecting_missing_track_count: Optional[int] = None  # native: the missing ones on "Getting it myself" albums
    size_bytes: Optional[int] = None  # Lidarr mode
    status: Optional[str] = None  # Lidarr mode: continuing / ended
    source: Optional[str] = None  # "lidarr" in Lidarr mode


class LibraryArtistRecord(LibraryArtistFields):
    name: str


class IngestArtistResponse(LibraryArtistFields):
    """The artist (native row, or the Lidarr stub ``{id, artist_name, mode}``) plus what the ingest did."""

    artist_name: Optional[str] = None  # Lidarr mode
    mode: Optional[str] = None  # Lidarr mode
    albums_ingested: int
    tracks_ingested: int
    already_existed: Optional[bool] = None


# ---------------------------------------------------------------------------------------- paged lists and indexes


class IndexGroup(ApiModel):
    label: str
    offset: int
    count: int


class LibraryIndexResponse(ApiModel):
    """Scrubber groups for a list. ``mode`` is only present in Lidarr mode."""

    mode: Optional[str] = None
    sort_key: str
    sort_dir: str
    total: int
    groups: list[IndexGroup]


class LibraryLiteResponse(ApiModel):
    """Compact ``[id, title, subtitle]`` rows for every item in a filtered/sorted native library list."""

    total: int
    capped: bool
    rows: list[list[str]]


class FacetCount(ApiModel):
    value: str
    count: int


class DecadeCount(ApiModel):
    value: int
    count: int


class LibraryFacetsResponse(ApiModel):
    genres: list[FacetCount]
    countries: list[FacetCount]
    decades: list[DecadeCount]
    album_types: list[FacetCount]
    artist_types: list[FacetCount]
    physical_formats: list[FacetCount] = Field(default_factory=list)
    sources: list[FacetCount] = Field(default_factory=list)
    year_min: Optional[int] = None
    year_max: Optional[int] = None
    formed_min: Optional[int] = None
    formed_max: Optional[int] = None
    members_max: Optional[int] = None
    popularity_max: Optional[int] = None


class _PageBase(ApiModel):
    mode: str
    page: int
    page_size: int
    total: int
    sort_key: str
    sort_dir: str


class ArtistsPage(_PageBase):
    records: list[LibraryArtistRecord]


class AlbumsPage(_PageBase):
    records: list[LibraryAlbumRecord]


class TracksPage(_PageBase):
    records: list[LibraryTrackRecord]


class LibraryInProgress(ApiModel):
    """IDs of library items with an in-flight download, polled by the UI."""

    track_ids: list[str]
    album_ids: list[str]
    album_download_ids: list[str]  # albums with a whole-album download; their tracks are all in progress
    artist_ids: list[str]


class LibrarySearchArtist(ApiModel):
    id: str
    name: str
    album_count: int


class LibrarySearchAlbum(ApiModel):
    id: str
    title: str
    artist_id: str
    artist_name: str
    year: Optional[int] = None


class LibrarySearchTrack(ApiModel):
    id: str
    title: str
    artist_id: str
    artist_name: str
    album_id: str
    album_title: str


class LibrarySearchResponse(ApiModel):
    query: str
    artists: list[LibrarySearchArtist]
    albums: list[LibrarySearchAlbum]
    tracks: list[LibrarySearchTrack]
    suggestion: Optional[str] = None


# ------------------------------------------------------------------------------------------------------- stats


class LibraryStats(ApiModel):
    source: str
    artist_count: int
    monitored_artist_count: Optional[int] = None
    unmonitored_artist_count: Optional[int] = None
    continuing_artist_count: Optional[int] = None  # native artists carry no status: null
    ended_artist_count: Optional[int] = None
    album_count: int
    track_count: int
    total_track_count: Optional[int] = None
    track_file_count: Optional[int] = None
    file_count: Optional[int] = None
    missing_track_count: Optional[int] = None
    total_size_bytes: Optional[int] = None
    monitored_track_count: Optional[int] = None  # native only
    cutoff_unmet_track_count: Optional[int] = None  # native only
    complete_album_count: Optional[int] = None  # native only
    partial_album_count: Optional[int] = None  # native only
    cutoff_unmet_album_count: Optional[int] = None  # native only


# ------------------------------------------------------------------------------------------------ small results


class ServerLink(ApiModel):
    """One "Open in ..." link: where a library item lives on a connected media server."""

    server_id: str
    server_name: str
    kind: Literal["plex", "subsonic", "jellyfin"]
    url: str


class SuccessResponse(ApiModel):
    success: bool


class CommandResponse(ApiModel):
    success: bool
    message: Optional[str] = None


class ArtistRefreshResponse(ApiModel):
    success: bool
    message: Optional[str] = None
    artist_id: Optional[str] = None
    refreshed_at: Optional[str] = None
    network_requests: Optional[int] = None
    cache_hits: Optional[int] = None
    deezer_requests: Optional[int] = None
    deezer_cache_hits: Optional[int] = None
    source_unavailable: Optional[bool] = None


class BulkArtistsResult(ApiModel):
    artists_updated: int
    albums_monitored: int
    albums_unmonitored: int
    tags_added: Optional[int] = None
    tags_removed: Optional[int] = None


class AlbumsUpdatedResponse(ApiModel):
    albums_updated: int
    skipped_excluded: Optional[int] = None


class AlbumsExcludedResponse(ApiModel):
    excluded: int
    skipped: int


class CollectionAlbumsBulkResponse(ApiModel):
    added: int
    skipped: int


class KeptFile(ApiModel):
    path: str
    reason: str


class AlbumDeleteFilesResponse(ApiModel):
    deleted: int
    kept: list[KeptFile]
    skipped: int = 0
    unmonitored: int = 0


class TracksUpdatedResponse(ApiModel):
    tracks_updated: int
    skipped_excluded: Optional[int] = None


# -------------------------------------------------------------------------------------------- metadata profiles


class MetadataProfile(ApiModel):
    id: int
    name: str
    primary_types: list[str]
    secondary_types: list[str]
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    artist_count: int = 0


class MetadataProfilesResponse(ApiModel):
    profiles: list[MetadataProfile]
    default_profile_id: Optional[int] = None
    primary_types: list[str]
    secondary_types: list[str]


class MetadataProfileDeleteResponse(ApiModel):
    deleted: int
    artists_cleared: int


class MetadataProfileChange(ApiModel):
    albums_to_monitor: int
    albums_to_unmonitor: int
    tracks_to_monitor: int
    tracks_to_unmonitor: int


class MetadataProfilePreview(ApiModel):
    matching: int
    total: int
    would_change: MetadataProfileChange


# ----------------------------------------------------------------------------------------------- item history


class ItemHistoryEvent(ApiModel):
    id: int
    event: str
    created_at: Optional[str] = None
    track_id: Optional[str] = None
    album_id: Optional[str] = None
    artist_id: Optional[str] = None
    track_title: str = ""
    album_title: str = ""
    artist_name: str = ""
    trigger: Optional[str] = None
    trigger_label: Optional[str] = None
    actor_display: str
    message: str = ""
    # Free-form per event type; already redacted by HistoryPresenter for non-admin viewers.
    details: dict[str, Any] = {}


class ItemHistoryOrigin(ApiModel):
    trigger: Optional[str] = None
    trigger_label: Optional[str] = None
    actor_display: str
    created_at: Optional[str] = None


class ItemHistoryResponse(ApiModel):
    entity: Literal["artist", "album", "track"]
    entity_id: str
    origin: Optional[ItemHistoryOrigin] = None
    events: list[ItemHistoryEvent]
    next_before: Optional[int] = None


# ------------------------------------------------------------------------------------------------ availability


class AvailabilityResponse(ApiModel):
    in_library: bool
    monitored: bool
    status: Literal["available", "partial", "cutoff_unmet", "missing", "none"]
    quality: Optional[str] = None
    file_count: int
    track_count: int


class AvailabilityAnnotateItem(BaseModel):
    """DiscoveryItem-like input payload for batch availability and request annotation."""

    id: Optional[str] = None
    item_type: Optional[str] = None
    type: Optional[str] = None
    title: Optional[str] = None
    artist: Optional[str] = None
    album: Optional[str] = None


class AvailabilityAnnotateRequest(BaseModel):
    """Batch request for annotating discovery items on Core."""

    items: list[AvailabilityAnnotateItem] = Field(max_length=200)


class AnnotatedItemStatus(ApiModel):
    """Per-item availability and request status returned by Core batch annotation."""

    id: Optional[str] = None
    status: str
    request_id: Optional[str] = None
    request_status: Optional[str] = None
    quality: Optional[str] = None


class AvailabilityAnnotateResponse(ApiModel):
    """Batch annotation response containing per-item statuses in input order."""

    items: list[AnnotatedItemStatus]


# ------------------------------------------------------------------------------------- scanner / migration jobs


class ScanStatus(ApiModel):
    is_scanning: bool
    total_files_found: int = 0
    processed_files: int = 0
    artists_created: int = 0
    albums_created: int = 0
    tracks_created: int = 0
    files_indexed: int = 0
    files_pruned: int = 0
    current_file: Optional[str] = None
    status: str  # idle | scanning | completed | cancelled | failed | skipped
    error: Optional[str] = None
    started_at: Optional[str] = None
    completed_at: Optional[str] = None


class ScanTriggerResponse(ApiModel):
    success: bool
    status: ScanStatus


class MigrationStatus(ApiModel):
    is_migrating: bool
    artists_migrated: int = 0
    albums_migrated: int = 0
    tracks_migrated: int = 0
    files_migrated: int = 0
    artists_total: int = 0
    artists_processed: int = 0
    status: str  # idle | running | completed | cancelled | failed
    error: Optional[str] = None
    started_at: Optional[str] = None
    completed_at: Optional[str] = None
    report_name: Optional[str] = None


class MigrationTriggerResponse(ApiModel):
    success: bool
    status: MigrationStatus


# --------------------------------------------------------------------------------------------- manual import


class ManualImportTags(ApiModel):
    """``inspect_audio_file`` output (or the minimal filename fallback when the file cannot be read)."""

    title: Optional[str] = None
    artist: Optional[str] = None
    album: Optional[str] = None
    album_artist: Optional[str] = None
    date: Optional[str] = None
    year: Optional[int] = None
    release_year: Optional[int] = None
    track_number: Optional[int] = None
    total_tracks: Optional[int] = None
    disc_number: Optional[int] = None
    total_discs: Optional[int] = None
    codec: Optional[str] = None
    bitrate: Optional[Number] = None
    sample_rate: Optional[Number] = None
    bits_per_sample: Optional[Number] = None
    duration: Optional[Number] = None
    extension: Optional[str] = None
    file_path: Optional[str] = None
    musicbrainz_artistid: Optional[str] = None
    musicbrainz_albumartistid: Optional[str] = None
    artists: Optional[list[str]] = None
    musicbrainz_albumid: Optional[str] = None
    musicbrainz_releasegroupid: Optional[str] = None
    musicbrainz_trackid: Optional[str] = None
    acoustid_id: Optional[str] = None
    isrc: Optional[str] = None
    quality_full: Optional[str] = None
    originaldate: Optional[str] = None
    genre: Optional[str] = None
    artistsort: Optional[str] = None
    albumartistsort: Optional[str] = None
    albumsort: Optional[str] = None
    id3_version: Optional[str] = None


class ManualImportCandidateTrack(ApiModel):
    id: str
    title: Optional[str] = None
    track_number: Optional[int] = None
    disc_number: Optional[int] = None
    album_id: Optional[str] = None
    album_title: Optional[str] = None
    artist_id: Optional[str] = None
    artist_name: Optional[str] = None
    has_file: bool
    in_library: bool = True
    mb_recording_id: Optional[str] = None
    release_id: Optional[str] = None


class ManualImportSearchHit(ApiModel):
    kind: Literal["library_album", "mb_album", "mb_song"]
    album_id: Optional[str] = None
    title: Optional[str] = None
    artist_name: Optional[str] = None
    artist_mbid: Optional[str] = None
    year: Optional[int] = None
    release_group_id: Optional[str] = None
    recording_id: Optional[str] = None
    length_seconds: Optional[float] = None
    album_title: Optional[str] = None
    primary_type: Optional[str] = None
    secondary_types: Optional[list[str]] = None
    first_release_date: Optional[str] = None
    is_various: Optional[bool] = None


class ManualImportSearchResponse(ApiModel):
    hits: list[ManualImportSearchHit]
    musicbrainz_unavailable: bool


class ManualImportEdition(ApiModel):
    release_id: str
    title: Optional[str] = None
    date: Optional[str] = None
    country: Optional[str] = None
    status: Optional[str] = None
    track_count: Optional[int] = None
    formats: list[str] = Field(default_factory=list)


class ManualImportEditionsResponse(ApiModel):
    current_release_id: Optional[str] = None
    editions: list[ManualImportEdition]


class ManualImportReleaseGroupRef(ApiModel):
    id: str
    title: str
    primary_type: Optional[str] = None
    secondary_types: list[str] = Field(default_factory=list)
    first_release_date: Optional[str] = None
    is_various: Optional[bool] = None


class ManualImportEnsureTrackRequest(ApiModel):
    release_group: ManualImportReleaseGroupRef
    release_id: str
    recording_id: str
    artist_mbid: Optional[str] = None
    artist_name: str


class ManualImportEnsureTrackResponse(ApiModel):
    album_id: str
    track: ManualImportCandidateTrack


class ManualImportScanItem(ApiModel):
    file_path: str
    filename: str
    size_bytes: int
    tags: ManualImportTags
    matched_artist_id: Optional[str] = None
    matched_artist_name: Optional[str] = None
    matched_album_id: Optional[str] = None
    matched_album_title: Optional[str] = None
    matched_track_id: Optional[str] = None
    matched_track_title: Optional[str] = None
    confidence: float
    match_strength: str  # strong | weak | none
    suggested_track_id: Optional[str] = None
    candidate_tracks: list[ManualImportCandidateTrack]


class ManualImportResult(ApiModel):
    source_path: Optional[str] = None  # absent when the item had no source path
    status: str  # imported | failed
    error: Optional[str] = None
    destination_path: Optional[str] = None
    artist_id: Optional[str] = None
    album_id: Optional[str] = None
    track_id: Optional[str] = None
    file_id: Optional[str] = None
    mode: Optional[str] = None
    rematch: Optional[bool] = None


class ManualImportCommitResponse(ApiModel):
    imported_count: int
    failed_count: int
    results: list[ManualImportResult]
    download_cleared: bool


class FingerprintMatch(ApiModel):
    score: float
    recording_id: str
    title: Optional[str] = None
    artist: Optional[str] = None


class FingerprintLibraryTrack(ApiModel):
    id: str
    title: Optional[str] = None
    album_id: Optional[str] = None
    artist: Optional[str] = None


class FingerprintResponse(ApiModel):
    success: bool
    message: Optional[str] = None
    fingerprint: Optional[FingerprintMatch] = None
    library_track: Optional[FingerprintLibraryTrack] = None


# ------------------------------------------------------------------------------------------------------ rename


class RenameVerification(ApiModel):
    status: str
    score: Optional[float] = None
    actual_track_id: Optional[str] = None
    actual_album_id: Optional[str] = None
    actual_title: Optional[str] = None
    actual_artist: Optional[str] = None


class RenamePreviewItem(ApiModel):
    file_id: str
    track_id: str
    current_path: str
    proposed_path: str
    needs_rename: bool
    reasons: list[str]
    default_selected: bool
    verification: Optional[RenameVerification] = None


class RenamePreviewResponse(ApiModel):
    items: list[RenamePreviewItem]
    total: int
    truncated: bool


class RenameSafetyResponse(ApiModel):
    warnings: list[str] = Field(default_factory=list)


class RenameApplyResponse(ApiModel):
    renamed_count: int
    errors: list[str]
    blocked_count: int = 0


class RenameVerifyStatus(ApiModel):
    running: bool
    total: int
    done: int
    verified: int
    mismatched: int
    unknown: int
    errors: int
    cached: int
    message: Optional[str] = None
    started_at: Optional[float] = None
    finished_at: Optional[float] = None
    api_key_set: bool


class AcoustidContributionsResponse(ApiModel):
    """Summary of AcoustID fingerprint contribution submissions and user-key configuration."""

    counts: dict[str, int] = Field(default_factory=dict)
    has_user_key: bool


class RenameRelinkFile(ApiModel):
    id: str
    file_path: str
    codec: Optional[str] = None
    bitrate: Optional[int] = None
    sample_rate: Optional[int] = None
    bits_per_sample: Optional[int] = None
    quality_name: Optional[str] = None
    size_bytes: Optional[int] = None


class RenameRelinkResponse(ApiModel):
    action: str
    kept_file_id: Optional[str] = None
    recycled_file_id: Optional[str] = None
    old_track_id: str
    target_track_id: str


class RenameRelinkConflictResponse(ApiModel):
    detail: str
    existing: RenameRelinkFile
    incoming: RenameRelinkFile


class RenameRelinkBatchResult(ApiModel):
    file_id: str
    status: str
    message: Optional[str] = None
    kept_file_id: Optional[str] = None
    recycled_file_id: Optional[str] = None
    old_track_id: Optional[str] = None
    target_track_id: Optional[str] = None


class RenameRelinkBatchResponse(ApiModel):
    results: list[RenameRelinkBatchResult]
    relinked: int
    conflicts_skipped: int
    errors: int
    ambiguous: int = 0


# -------------------------------------------------------------------------------------------------------- retag


class RetagFieldDiff(ApiModel):
    field: str
    current: Optional[str] = None
    proposed: Optional[str] = None


class RetagPreviewItem(ApiModel):
    file_id: str
    track_id: Optional[str] = None
    path: str
    changes: list[RetagFieldDiff] = Field(default_factory=list)
    diffs: list[RetagFieldDiff] = Field(default_factory=list)
    skipped_reason: Optional[str] = None


class RetagFileResult(ApiModel):
    file_id: str
    status: Literal["ok", "skipped", "error"]
    message: Optional[str] = None
    reason: Optional[str] = None


class RetagApplyResponse(ApiModel):
    results: list[RetagFileResult] = Field(default_factory=list)
    retagged_count: int = 0
    applied_count: int = 0
    skipped_count: int = 0
    error_count: int = 0
    errors: list[str] = Field(default_factory=list)


# ------------------------------------------------------------------------------------------------ collections


class LibraryCollectionRecord(ApiModel):
    id: str
    name: str
    clean_name: Optional[str] = None
    summary: Optional[str] = None
    poster_url: Optional[str] = None
    monitored: Optional[bool] = None
    foreign_id: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    album_count: int = 0
    preview_covers: list[str] = []
    albums: Optional[list[LibraryAlbumRecord]] = None  # collection detail only


class CollectionDeleteResponse(ApiModel):
    success: bool
    id: str


class CollectionAlbumResponse(ApiModel):
    success: bool
    collection_id: str
    album_id: str


class RejectCurrentResponse(ApiModel):
    """Result of rejecting the release behind an album's or track's current files."""

    blocklisted: bool
    release: Optional[str] = None
    releases: list[str] = Field(default_factory=list)
    queued: int = 0
    message: str


class AlbumEdition(ApiModel):
    """A MusicBrainz release (or grouped tracklist edition) for an album."""

    release_id: str
    title: Optional[str] = None
    date: Optional[str] = None
    country: Optional[str] = None
    status: Optional[str] = None
    track_count: Optional[int] = None
    disc_track_counts: list[int] = Field(default_factory=list)
    formats: list[str] = Field(default_factory=list)
    release_ids: list[str] = Field(default_factory=list)
    countries: list[str] = Field(default_factory=list)
    earliest_date: Optional[str] = None
    release_count: int = 1
    is_current: bool = False
    files_matched: int = 0
    files_total: int = 0


class AlbumEditionsResponse(ApiModel):
    """Grouped MusicBrainz editions for a library album."""

    album_id: str
    release_group_id: Optional[str] = None
    current_release_id: Optional[str] = None
    pinned: bool = False
    musicbrainz_unavailable: bool = False
    editions: list[AlbumEdition] = Field(default_factory=list)


class AlbumEditionPreviewRow(ApiModel):
    """One track-level change in an edition switch preview."""

    action: Literal["same", "update", "add", "keep", "remove"]
    track_id: Optional[str] = None
    has_file: bool = False
    current_title: Optional[str] = None
    current_disc: Optional[int] = None
    current_number: Optional[int] = None
    new_title: Optional[str] = None
    new_disc: Optional[int] = None
    new_number: Optional[int] = None
    recording_id: Optional[str] = None
    reason: Optional[str] = None
    conflict: bool = False


class AlbumEditionPreview(ApiModel):
    """Preview of tracklist changes when switching to a chosen MusicBrainz edition."""

    edition: AlbumEdition
    rows: list[AlbumEditionPreviewRow] = Field(default_factory=list)
    summary: dict[str, int] = Field(default_factory=dict)


class AlbumEditionApplyRequest(ApiModel):
    """Request body for applying a MusicBrainz edition to an album."""

    release_id: str


class AlbumEditionApplyResponse(ApiModel):
    """Outcome of applying a MusicBrainz edition to an album."""

    album_id: str
    release_id: str
    summary: dict[str, int] = Field(default_factory=dict)
