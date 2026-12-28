import type { Schema } from '@/types/apiSchema';
import type {
  ServerLink,
  AlbumEditionApplyResponse,
  AlbumEditionPreview,
  AlbumEditionsResponse,
  DuplicateChoicesResponse,
  DuplicateResolveChoice,
  DuplicateResolveResponse,
  MatchApplyRequest,
  MatchApplyResponse,
  MatchSuggestionsResponse,
  PhysicalFormat,
  PhysicalPlan,
  StoredMatchApplyResponse,
  StoredMatchSuggestionsPage,
  WrongFilesResponse,
} from '@/types/models';
import { apiRequest } from './apiClient';
import type { RenameVerifyStatus } from './renameService';
import { buildIndexUrl, buildListUrl, buildLiteUrl } from './listUrl';
import type { GroupIndexResponse, IndexQuery, ListQuery, LiteQuery, PagedResponse } from '@/types/activity';
import type {
  ArtistItem,
  AlbumItem,
  TrackItem,
  CollectionItem,
  LibraryStats,
  LibraryInProgress,
  ScanStatus,
  LidarrStatus,
  MbReleaseSeed,
  MbUnlinkedKind,
  MbUnlinkedPage,
  LibrarySearchResponse,
} from '@/types/models';
import type {
  BulkAlbumEditRequest,
  BulkAlbumEditResult,
  BulkArtistEditPreview,
  BulkArtistEditRequest,
  BulkArtistEditResult,
  BulkTrackEditRequest,
  BulkTrackEditResult,
  MonitorOption,
} from '@/types/monitoring';

export async function getLibraryStats(): Promise<LibraryStats> {
  return apiRequest<LibraryStats>('/api/library/stats');
}

export async function getLibraryInProgress(): Promise<LibraryInProgress> {
  return apiRequest<LibraryInProgress>('/api/library/in-progress');
}

export async function getArtists(query?: string, monitoredOnly: boolean = false): Promise<ArtistItem[]> {
  const params = new URLSearchParams();
  if (query) params.set('query', query);
  if (monitoredOnly) params.set('monitored_only', 'true');
  params.set('limit', '500');
  const res = await apiRequest<ArtistItem[]>(`/api/library/artists?${params.toString()}`);
  return res || [];
}

export async function getArtistDetail(artistId: number | string): Promise<ArtistItem> {
  return apiRequest<ArtistItem>(`/api/library/artists/${artistId}`);
}

export async function getAlbums(artistId?: number | string, query?: string, monitoredOnly: boolean = false): Promise<AlbumItem[]> {
  const params = new URLSearchParams();
  if (artistId !== undefined) params.set('artist_id', String(artistId));
  if (query) params.set('query', query);
  if (monitoredOnly) params.set('monitored_only', 'true');
  params.set('limit', '500');
  const res = await apiRequest<AlbumItem[]>(`/api/library/albums?${params.toString()}`);
  return res || [];
}

export async function getAlbumDetail(albumId: number | string): Promise<AlbumItem> {
  return apiRequest<AlbumItem>(`/api/library/albums/${albumId}`);
}

export async function getTracks(albumId?: number | string, artistId?: number | string, query?: string): Promise<TrackItem[]> {
  const params = new URLSearchParams();
  if (albumId !== undefined) params.set('album_id', String(albumId));
  if (artistId !== undefined) params.set('artist_id', String(artistId));
  if (query) params.set('query', query);
  params.set('limit', '500');
  const res = await apiRequest<TrackItem[]>(`/api/library/tracks?${params.toString()}`);
  return res || [];
}

export async function toggleArtistMonitored(artistId: number | string, monitored: boolean): Promise<void> {
  await apiRequest<void>(`/api/library/artists/${artistId}/monitored`, {
    method: 'PUT',
    body: { monitored },
  });
}

export async function toggleAlbumMonitored(albumId: number | string, monitored: boolean): Promise<void> {
  await apiRequest<void>(`/api/library/albums/${albumId}/monitored`, {
    method: 'PUT',
    body: { monitored },
  });
}

export async function setAlbumCollecting(albumId: number | string, collecting: boolean): Promise<AlbumItem> {
  return apiRequest<AlbumItem>(`/api/library/albums/${albumId}/collecting`, {
    method: 'PUT',
    body: { collecting },
  });
}

export async function setAlbumPhysical(
  albumId: number | string,
  formats: ReadonlyArray<PhysicalFormat>,
  plan: PhysicalPlan | null
): Promise<AlbumItem> {
  return apiRequest<AlbumItem>(`/api/library/albums/${albumId}/physical`, {
    method: 'PUT',
    body: { formats: [...formats], plan },
  });
}

export async function toggleTrackMonitored(trackId: number | string, monitored: boolean): Promise<void> {
  await apiRequest<void>(`/api/library/tracks/${trackId}/monitored`, {
    method: 'PUT',
    body: { monitored },
  });
}

export async function refreshArtist(
  artistId: number | string
): Promise<Schema<'ArtistRefreshResponse'>> {
  return apiRequest<Schema<'ArtistRefreshResponse'>>(
    `/api/library/artists/${artistId}/refresh`,
    {
      method: 'POST',
    }
  );
}

export type LidarrSearchResult = Schema<'CommandResponse'>;

/** Lidarr mode only (the route is 409 while TrackSeerr manages the library): queue a search for the artist. */
export async function searchArtist(artistId: number | string): Promise<LidarrSearchResult> {
  return apiRequest<LidarrSearchResult>(`/api/library/artists/${artistId}/search`, { method: 'POST' });
}

/** Lidarr mode only: queue a search for the album. */
export async function searchAlbum(albumId: number | string): Promise<LidarrSearchResult> {
  return apiRequest<LidarrSearchResult>(`/api/library/albums/${albumId}/search`, { method: 'POST' });
}

/** Native mode, admin: search for the wanted songs of every selected album. */
export async function searchAlbums(albumIds: ReadonlyArray<string | number>): Promise<Schema<'CommandResponse'>> {
  return apiRequest<Schema<'CommandResponse'>>('/api/library/albums/search', {
    method: 'POST',
    body: { album_ids: albumIds.map(String) },
  });
}

/** Native mode, admin: exclude every selected album. */
export async function bulkExcludeAlbums(
  albumIds: ReadonlyArray<string | number>,
  reason?: string
): Promise<Schema<'AlbumsExcludedResponse'>> {
  return apiRequest<Schema<'AlbumsExcludedResponse'>>('/api/library/albums/bulk-exclude', {
    method: 'POST',
    body: { album_ids: albumIds.map(String), ...(reason ? { reason } : {}) },
  });
}

/** Adds every selected album to a collection; albums already in it are skipped. */
export async function addAlbumsToCollection(
  collectionId: string,
  albumIds: ReadonlyArray<string | number>
): Promise<Schema<'CollectionAlbumsBulkResponse'>> {
  return apiRequest<Schema<'CollectionAlbumsBulkResponse'>>(`/api/library/collections/${collectionId}/albums/bulk`, {
    method: 'POST',
    body: { album_ids: albumIds.map(String) },
  });
}

/** Native mode, admin: blocklist the release behind an album's/track's files and queue a replacement search. */
export async function rejectCurrentRelease(
  entity: 'album' | 'track',
  id: string
): Promise<Schema<'RejectCurrentResponse'>> {
  return apiRequest<Schema<'RejectCurrentResponse'>>(`/api/library/${entity}/${encodeURIComponent(id)}/reject-current`, {
    method: 'POST',
  });
}

export async function setArtistMonitoringPreset(
  artistId: number | string,
  option: MonitorOption
): Promise<void> {
  await apiRequest<void>(`/api/library/artists/${artistId}/monitored`, {
    method: 'PUT',
    body: {
      monitored: option !== 'none',
      cascade_children: true,
      monitor_option: option,
    },
  });
}

export async function triggerScan(pruneMissing: boolean = false): Promise<void> {
  await apiRequest<void>('/api/library/scan', {
    method: 'POST',
    body: { prune_missing: pruneMissing },
  });
}

export async function getScanStatus(): Promise<ScanStatus> {
  return apiRequest<ScanStatus>('/api/library/scan/status');
}

export async function cancelScan(): Promise<void> {
  await apiRequest<void>('/api/library/scan/cancel', {
    method: 'POST',
  });
}

export async function getLidarrStatus(): Promise<LidarrStatus> {
  return apiRequest<LidarrStatus>('/api/library/migrate-lidarr/status');
}

export function getLidarrImportReportUrl(): string {
  return '/api/library/migrate-lidarr/report';
}

export async function startLidarrMigration(
  autoSwitch: boolean = true
): Promise<Schema<'MigrationTriggerResponse'>> {
  return apiRequest<Schema<'MigrationTriggerResponse'>>('/api/library/migrate-lidarr', {
    method: 'POST',
    body: { auto_switch_mode: autoSwitch },
  });
}

export async function cancelLidarrMigration(): Promise<LidarrStatus> {
  return apiRequest<LidarrStatus>('/api/library/migrate-lidarr/cancel', {
    method: 'POST',
  });
}

export async function getCollections(query?: string): Promise<CollectionItem[]> {
  const params = new URLSearchParams();
  if (query) params.set('query', query);
  params.set('limit', '500');
  const res = await apiRequest<CollectionItem[]>(`/api/library/collections?${params.toString()}`);
  return res || [];
}

export async function getCollectionDetail(id: string): Promise<CollectionItem> {
  return apiRequest<CollectionItem>(`/api/library/collections/${id}`);
}

export async function createCollection(data: {
  name: string;
  summary?: string;
  poster_url?: string;
  monitored?: boolean;
}): Promise<CollectionItem> {
  return apiRequest<CollectionItem>('/api/library/collections', {
    method: 'POST',
    body: data,
  });
}

export async function deleteCollection(id: string): Promise<boolean> {
  const res = await apiRequest<Schema<'CollectionDeleteResponse'>>(`/api/library/collections/${id}`, {
    method: 'DELETE',
  });
  return Boolean(res?.success);
}

export async function addAlbumToCollection(
  collectionId: string,
  albumId: string | number,
  orderIndex: number = 0
): Promise<boolean> {
  const res = await apiRequest<Schema<'CollectionAlbumResponse'>>(
    `/api/library/collections/${collectionId}/albums`,
    {
      method: 'POST',
      body: { album_id: String(albumId), order_index: orderIndex },
    }
  );
  return Boolean(res?.success);
}

export async function removeAlbumFromCollection(
  collectionId: string,
  albumId: string | number
): Promise<boolean> {
  const res = await apiRequest<Schema<'CollectionAlbumResponse'>>(
    `/api/library/collections/${collectionId}/albums/${albumId}`,
    {
      method: 'DELETE',
    }
  );
  return Boolean(res?.success);
}


/**
 * Phase 4 paged library endpoints. `q.filters` carries the server-side filters: `q` (search), `monitored_only`
 * (`'true'`), and for albums/tracks `artist_id` / `album_id`. Empty values are omitted.
 * Sort keys: artists `name|added_at|album_count`; albums `title|artist|release_date|added_at`;
 * tracks `title|artist|album|added_at|size_bytes`.
 */
export function getArtistsPaged(q: ListQuery, signal?: AbortSignal): Promise<PagedResponse<ArtistItem>> {
  return apiRequest<PagedResponse<ArtistItem>>(buildListUrl('/api/library/artists/paged', q), { signal });
}

export function getAlbumsPaged(q: ListQuery, signal?: AbortSignal): Promise<PagedResponse<AlbumItem>> {
  return apiRequest<PagedResponse<AlbumItem>>(buildListUrl('/api/library/albums/paged', q), { signal });
}

export function getTracksPaged(q: ListQuery, signal?: AbortSignal): Promise<PagedResponse<TrackItem>> {
  return apiRequest<PagedResponse<TrackItem>>(buildListUrl('/api/library/tracks/paged', q), { signal });
}

export type LibraryLiteResponse = Schema<'LibraryLiteResponse'>;

export function getArtistsLite(q: LiteQuery, signal?: AbortSignal): Promise<LibraryLiteResponse> {
  return apiRequest<LibraryLiteResponse>(buildLiteUrl('/api/library/artists/lite', q), { signal });
}

export function getAlbumsLite(q: LiteQuery, signal?: AbortSignal): Promise<LibraryLiteResponse> {
  return apiRequest<LibraryLiteResponse>(buildLiteUrl('/api/library/albums/lite', q), { signal });
}

export function getTracksLite(q: LiteQuery, signal?: AbortSignal): Promise<LibraryLiteResponse> {
  return apiRequest<LibraryLiteResponse>(buildLiteUrl('/api/library/tracks/lite', q), { signal });
}

export function getArtistsIndex(q: IndexQuery, signal?: AbortSignal): Promise<GroupIndexResponse> {
  return apiRequest<GroupIndexResponse>(buildIndexUrl('/api/library/artists', q), { signal });
}

export function getAlbumsIndex(q: IndexQuery, signal?: AbortSignal): Promise<GroupIndexResponse> {
  return apiRequest<GroupIndexResponse>(buildIndexUrl('/api/library/albums', q), { signal });
}

export function getTracksIndex(q: IndexQuery, signal?: AbortSignal): Promise<GroupIndexResponse> {
  return apiRequest<GroupIndexResponse>(buildIndexUrl('/api/library/tracks', q), { signal });
}

const ALBUM_TRACK_PAGE_SIZE = 200;

const ARTIST_TRACK_FILTER_CAP = 1000;

/** Tracks of one artist whose search text matches (`q` + `artist_id`), up to a safety cap. */
export async function searchArtistTracks(artistId: number | string, text: string, signal?: AbortSignal): Promise<TrackItem[]> {
  const tracks: TrackItem[] = [];
  for (let page = 1; tracks.length < ARTIST_TRACK_FILTER_CAP; page += 1) {
    const res = await getTracksPaged(
      { page, pageSize: ALBUM_TRACK_PAGE_SIZE, sortKey: 'title', sortDir: 'asc', filters: { artist_id: String(artistId), q: text } },
      signal
    );
    tracks.push(...res.records);
    if (res.records.length === 0 || tracks.length >= res.total) break;
  }
  return tracks;
}

/** Every track of one album via the paged endpoint (`album_id` filter), in disc and track order. */
export async function getAlbumTracksPaged(albumId: number | string, signal?: AbortSignal): Promise<TrackItem[]> {
  const tracks: TrackItem[] = [];
  for (let page = 1; ; page += 1) {
    const res = await getTracksPaged(
      {
        page,
        pageSize: ALBUM_TRACK_PAGE_SIZE,
        sortKey: 'title',
        sortDir: 'asc',
        filters: { album_id: String(albumId) },
      },
      signal
    );
    tracks.push(...res.records);
    if (res.records.length === 0 || tracks.length >= res.total) break;
  }
  return tracks.sort(
    (a, b) => (a.disc_number ?? 1) - (b.disc_number ?? 1) || (a.track_number ?? 0) - (b.track_number ?? 0)
  );
}

export async function bulkEditArtists(body: BulkArtistEditRequest): Promise<BulkArtistEditResult> {
  return apiRequest<BulkArtistEditResult>('/api/library/artists/bulk-edit', { method: 'POST', body });
}

export async function previewBulkEditArtists(body: BulkArtistEditRequest): Promise<BulkArtistEditPreview> {
  return apiRequest<BulkArtistEditPreview>('/api/library/artists/bulk-edit/preview', { method: 'POST', body });
}

export async function bulkEditAlbums(body: BulkAlbumEditRequest): Promise<BulkAlbumEditResult> {
  return apiRequest<BulkAlbumEditResult>('/api/library/albums/bulk-edit', { method: 'POST', body });
}

/** Native mode only: Lidarr cannot monitor tracks independently, so the route answers 409 there. */
export async function bulkEditTracks(body: BulkTrackEditRequest): Promise<BulkTrackEditResult> {
  return apiRequest<BulkTrackEditResult>('/api/library/tracks/bulk-edit', { method: 'POST', body });
}

export interface IngestArtistInput {
  foreign_artist_id: string;
  artist_name: string;
  monitor_option?: MonitorOption;
  monitored?: boolean;
  quality_profile_id?: string | null;
  root_folder?: string | null;
  /** Omitted: the saved default for added artists; an explicit null means no profile. */
  metadata_profile_id?: number | null;
}

export type IngestArtistResponse = Schema<'IngestArtistResponse'>;

/** Ingest an artist discography from discovery metadata into the native catalog. */
export async function ingestArtist(input: IngestArtistInput): Promise<Schema<'IngestArtistResponse'>> {
  return apiRequest<Schema<'IngestArtistResponse'>>('/api/library/artists/ingest', { method: 'POST', body: input });
}

export type LibraryFacetsResponse = Schema<'LibraryFacetsResponse'>;

export async function getLibraryFacets(signal?: AbortSignal): Promise<Schema<'LibraryFacetsResponse'>> {
  return apiRequest<Schema<'LibraryFacetsResponse'>>('/api/library/facets', { signal });
}

export async function searchLibrary(q: string, limit = 6, signal?: AbortSignal): Promise<LibrarySearchResponse> {
  const params = new URLSearchParams();
  params.set('q', q);
  params.set('limit', String(limit));
  return apiRequest<LibrarySearchResponse>(`/api/library/search?${params.toString()}`, { signal });
}

export interface GetMbUnlinkedOptions {
  page?: number;
  pageSize?: number;
  kind?: MbUnlinkedKind;
  signal?: AbortSignal;
}

export async function getMbUnlinked(options: GetMbUnlinkedOptions = {}): Promise<MbUnlinkedPage> {
  const params = new URLSearchParams();
  if (options.page !== undefined) params.set('page', String(options.page));
  if (options.pageSize !== undefined) params.set('page_size', String(options.pageSize));
  if (options.kind) params.set('kind', options.kind);
  const qs = params.toString();
  return apiRequest<MbUnlinkedPage>(`/api/library/musicbrainz/unlinked${qs ? `?${qs}` : ''}`, { signal: options.signal });
}

export async function getMatchSuggestions(albumId: string | number, signal?: AbortSignal): Promise<MatchSuggestionsResponse> {
  return apiRequest<MatchSuggestionsResponse>(`/api/library/musicbrainz/unlinked/${encodeURIComponent(String(albumId))}/suggestions`, { signal });
}

export async function applyMatch(albumId: string | number, body: MatchApplyRequest): Promise<MatchApplyResponse> {
  return apiRequest<MatchApplyResponse>(`/api/library/musicbrainz/unlinked/${encodeURIComponent(String(albumId))}/apply`, {
    method: 'POST',
    body,
  });
}

export interface GetStoredSuggestionsOptions {
  page?: number;
  pageSize?: number;
  signal?: AbortSignal;
}

export async function getStoredSuggestions(options: GetStoredSuggestionsOptions = {}): Promise<StoredMatchSuggestionsPage> {
  const params = new URLSearchParams();
  if (options.page !== undefined) params.set('page', String(options.page));
  if (options.pageSize !== undefined) params.set('page_size', String(options.pageSize));
  const qs = params.toString();
  return apiRequest<StoredMatchSuggestionsPage>(`/api/library/musicbrainz/suggestions${qs ? `?${qs}` : ''}`, {
    signal: options.signal,
  });
}

export async function applyStoredSuggestions(albumIds: string[]): Promise<StoredMatchApplyResponse> {
  return apiRequest<StoredMatchApplyResponse>('/api/library/musicbrainz/suggestions/apply', {
    method: 'POST',
    body: { album_ids: albumIds },
  });
}

export async function getDuplicateChoices(signal?: AbortSignal): Promise<DuplicateChoicesResponse> {
  return apiRequest<DuplicateChoicesResponse>('/api/library/duplicates', { signal });
}

export async function resolveDuplicateChoice(id: number, choice: DuplicateResolveChoice): Promise<DuplicateResolveResponse> {
  return apiRequest<DuplicateResolveResponse>(`/api/library/duplicates/${id}/resolve`, {
    method: 'POST',
    body: { choice },
  });
}

export async function getMbReleaseSeed(albumId: string | number, redirectUri?: string, signal?: AbortSignal): Promise<MbReleaseSeed> {
  const params = new URLSearchParams();
  if (redirectUri) params.set('redirect_uri', redirectUri);
  const qs = params.toString();
  return apiRequest<MbReleaseSeed>(`/api/library/albums/${albumId}/musicbrainz-seed${qs ? `?${qs}` : ''}`, { signal });
}

export async function linkMbRelease(albumId: string | number, releaseMbid: string): Promise<AlbumItem> {
  return apiRequest<AlbumItem>(`/api/library/albums/${albumId}/musicbrainz-link`, {
    method: 'POST',
    body: { release_mbid: releaseMbid },
  });
}

export async function getAlbumEditions(
  albumId: string | number,
  signal?: AbortSignal
): Promise<AlbumEditionsResponse> {
  return apiRequest<AlbumEditionsResponse>(
    `/api/library/albums/${encodeURIComponent(String(albumId))}/editions`,
    { signal }
  );
}

export async function previewAlbumEdition(
  albumId: string | number,
  releaseId: string,
  signal?: AbortSignal
): Promise<AlbumEditionPreview> {
  return apiRequest<AlbumEditionPreview>(
    `/api/library/albums/${encodeURIComponent(String(albumId))}/editions/${encodeURIComponent(releaseId)}/preview`,
    { signal }
  );
}

export async function applyAlbumEdition(
  albumId: string | number,
  releaseId: string
): Promise<AlbumEditionApplyResponse> {
  return apiRequest<AlbumEditionApplyResponse>(
    `/api/library/albums/${encodeURIComponent(String(albumId))}/edition`,
    {
      method: 'POST',
      body: { release_id: releaseId },
    }
  );
}

export async function getAcoustidContributions(signal?: AbortSignal): Promise<Schema<'AcoustidContributionsResponse'>> {
  return apiRequest<Schema<'AcoustidContributionsResponse'>>('/api/library/acoustid/contributions', { signal });
}

export async function getWrongFiles(signal?: AbortSignal): Promise<WrongFilesResponse> {
  return apiRequest<WrongFilesResponse>('/api/library/wrong-files', { signal });
}

export async function startWrongFileCheck(): Promise<RenameVerifyStatus> {
  return apiRequest<RenameVerifyStatus>('/api/library/wrong-files/check', { method: 'POST' });
}

export async function getWrongFileCheckStatus(): Promise<RenameVerifyStatus> {
  return apiRequest<RenameVerifyStatus>('/api/library/wrong-files/check');
}

export async function deleteLibraryFile(fileId: string): Promise<void> {
  await apiRequest<void>(`/api/library/files/${encodeURIComponent(fileId)}?delete_file_from_disk=true`, {
    method: 'DELETE',
  });
}

/**
 * Moves an album's files to the recycle bin (admin, native mode); only `fileIds` when given. Seeding files are kept.
 * With `unmonitor`, the tracks whose file was deleted stop being monitored.
 */
export async function deleteAlbumFiles(
  albumId: number | string,
  options: { fileIds?: string[]; unmonitor?: boolean } = {}
): Promise<Schema<'AlbumDeleteFilesResponse'>> {
  const body: { file_ids?: string[]; unmonitor?: boolean } = {};
  if (options.fileIds) body.file_ids = options.fileIds;
  if (options.unmonitor) body.unmonitor = true;
  return apiRequest<Schema<'AlbumDeleteFilesResponse'>>(
    `/api/library/albums/${encodeURIComponent(String(albumId))}/delete-files`,
    { method: 'POST', body }
  );
}

export type ServerLinkEntity = 'track' | 'album' | 'artist';

/** Where a song, album or artist lives on each connected media server. The first call may take a moment. */
export async function getServerLinks(
  entity: ServerLinkEntity,
  id: string,
  signal?: AbortSignal
): Promise<ServerLink[]> {
  return apiRequest<ServerLink[]>(`/api/library/${entity}s/${encodeURIComponent(id)}/server-links`, { signal });
}
