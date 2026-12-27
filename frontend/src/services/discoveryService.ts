import { apiRequest } from './apiClient';
import type { Schema } from '@/types/apiSchema';
import type {
  ArtistProfile,
  ArtistProfileAlbum,
  ArtistProfileLibraryOnly,
  ArtistProfileTarget,
  ArtistProfileTrack,
  DiscoveryItem,
  DiscoveryStatus,
  DiscoveryTrackDetail,
  ForMeFeed,
  ForMeRow,
  ForMeRowPage,
  TasteMap,
  TasteMapTimeline,
  TasteMapWindow,
} from '@/types/models';
import { isDiscoveryStatus } from '@/types/models';

/** Server items carry `item_type`; the UI reads `type`. Fall back to the id prefix, then album. */
function normalizeItem(raw: Schema<'DiscoveryItem'>): DiscoveryItem {
  const fromId = raw.id.split(':')[1];
  const kind = raw.item_type ?? fromId;
  return { ...raw, type: kind === 'track' || kind === 'artist' ? kind : 'album' };
}

function normalizeItems(items: Schema<'DiscoveryItem'>[] | undefined): DiscoveryItem[] {
  return (items || []).map(normalizeItem);
}

function normalizeForMeRow(row: Schema<'ForMeRow'>): ForMeRow {
  return { ...row, items: normalizeItems(row.items) };
}

function normalizeForMeFeed(raw: Schema<'ForMeFeed'>): ForMeFeed {
  return { ...raw, rows: raw.rows.map(normalizeForMeRow) };
}

export async function getForMe(): Promise<ForMeFeed> {
  const raw = await apiRequest<Schema<'ForMeFeed'>>('/api/discovery/for-me');
  return normalizeForMeFeed(raw);
}

export async function refreshForMe(): Promise<ForMeFeed> {
  const raw = await apiRequest<Schema<'ForMeFeed'>>('/api/discovery/for-me/refresh', { method: 'POST' });
  return normalizeForMeFeed(raw);
}

export async function getDiscoverLayout(): Promise<Schema<'DiscoverLayout'>> {
  return apiRequest<Schema<'DiscoverLayout'>>('/api/discovery/for-me/layout');
}

export async function saveDiscoverLayout(
  rows: Schema<'DiscoverLayoutRowUpdate'>[]
): Promise<Schema<'DiscoverLayout'>> {
  const payload: Schema<'DiscoverLayoutUpdate'> = { rows };
  return apiRequest<Schema<'DiscoverLayout'>>('/api/discovery/for-me/layout', {
    method: 'PUT',
    body: JSON.stringify(payload),
  });
}

export async function getForMeRow(key: string, offset: number = 0, limit: number = 20): Promise<ForMeRowPage> {
  const params = new URLSearchParams({ offset: String(offset), limit: String(limit) });
  const raw = await apiRequest<Schema<'ForMeRowPage'>>(
    `/api/discovery/for-me/rows/${encodeURIComponent(key)}?${params.toString()}`
  );
  return { ...raw, items: normalizeItems(raw.items) };
}

export async function search(query: string, type: string = 'all'): Promise<DiscoveryItem[]> {
  const params = new URLSearchParams({ q: query });
  if (type && type !== 'all') {
    params.set('type', type);
  }
  const res = await apiRequest<{ items: Schema<'DiscoveryItem'>[] }>(`/api/discovery/search?${params.toString()}`);
  return normalizeItems(res.items);
}

export async function getDiscoveryAlbumDetail(albumId: string): Promise<Record<string, unknown>> {
  return apiRequest<Record<string, unknown>>(`/api/discovery/album/${encodeURIComponent(albumId)}`);
}

export async function getDiscoveryTrackDetail(trackId: string): Promise<DiscoveryTrackDetail> {
  return apiRequest<DiscoveryTrackDetail>(`/api/discovery/track/${encodeURIComponent(trackId)}`);
}

function toStatus(value: string | null | undefined): DiscoveryStatus {
  return isDiscoveryStatus(value) ? value : 'none';
}

/** Discography rows are always addressable (the server omits the id only on library-only rows); an id-less row cannot be requested or opened. */
function toProfileAlbum(album: Schema<'ProfileAlbum'>): ArtistProfileAlbum[] {
  if (album.id == null) return [];
  return [{ ...album, id: album.id, artist: album.artist ?? '', status: toStatus(album.status) }];
}

function toLibraryOnly(album: Schema<'ProfileAlbum'>): ArtistProfileLibraryOnly {
  return { ...album, status: toStatus(album.status) };
}

function toProfileTrack(track: Schema<'ProfileTopTrack'>): ArtistProfileTrack[] {
  if (track.id == null) return [];
  return [{ ...track, id: track.id, title: track.title ?? '', status: toStatus(track.status) }];
}

function normalizeProfile(raw: Schema<'ArtistProfileResponse'>): ArtistProfile {
  const { top_tracks: tracks, discography, ...rest } = raw;
  return {
    ...rest,
    top_tracks: tracks.flatMap(toProfileTrack),
    discography: {
      albums: discography.albums.flatMap(toProfileAlbum),
      singles_eps: discography.singles_eps.flatMap(toProfileAlbum),
      compilations: discography.compilations.flatMap(toProfileAlbum),
      library_only: discography.library_only.map(toLibraryOnly),
    },
  };
}

export async function getArtistProfile(target: ArtistProfileTarget): Promise<ArtistProfile> {
  const params = new URLSearchParams();
  if ('discoveryId' in target) params.set('discovery_id', target.discoveryId);
  else params.set('library_artist_id', target.libraryArtistId);
  const raw = await apiRequest<Schema<'ArtistProfileResponse'>>(`/api/discovery/artist-profile?${params.toString()}`);
  return normalizeProfile(raw);
}

/** The signed-in user's taste map (genre islands, artist lights, similarity links) for one profile window. */
export async function getTasteMap(window: TasteMapWindow): Promise<TasteMap> {
  return apiRequest<Schema<'TasteMap'>>(`/api/discovery/map?window=${window}`);
}

/** Monthly rolling-12-month taste weights for scrubbing the user's All Time taste map through time. */
export async function getTasteMapTimeline(): Promise<TasteMapTimeline> {
  return apiRequest<Schema<'TasteMapTimeline'>>('/api/discovery/map/timeline');
}
