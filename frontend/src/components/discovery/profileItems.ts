import type {
  ArtistDiscographyAlbum,
  ArtistProfileAlbum,
  ArtistProfileTrack,
  DiscoveryItem,
  DiscoveryStatus,
} from '@/types/models';
import { isDiscoveryStatus } from '@/types/models';

/** Statuses meaning the release is already (at least partly) in the library. */
export function isOwnedStatus(status: DiscoveryStatus | undefined): boolean {
  return status === 'in_library' || status === 'available' || status === 'cutoff_unmet';
}

export function isPendingStatus(status: DiscoveryStatus | undefined): boolean {
  return status === 'requested' || status === 'pending';
}

/** Statuses meaning the release already has an active request or is monitored in the library. */
export function isActiveStatus(status: DiscoveryStatus | undefined): boolean {
  return (
    status === 'requested' ||
    status === 'pending' ||
    status === 'processing' ||
    status === 'monitored' ||
    status === 'collecting'
  );
}

/** Request statuses (as stored) that no longer block a new request. */
const DEAD_REQUEST_STATUSES: ReadonlySet<string> = new Set(['rejected', 'declined', 'deleted']);

/** True while the request is still live, or its state is unknown (a request id with no status counts as live). */
export function isLiveRequest(requestId?: string | null, requestStatus?: string | null): boolean {
  if (!requestId) return false;
  return !(requestStatus != null && DEAD_REQUEST_STATUSES.has(requestStatus.toLowerCase()));
}

/**
 * Status to display. Server owned, monitored and collecting statuses win. Otherwise a live request (an id whose status is
 * not rejected or declined) makes the item `requested`, whatever the library status (`partial`, `none`) says; a rejected
 * request leaves it requestable. Without a request, other active server statuses win, then the optimistic status, else the server status.
 */
export function effectiveStatus(
  status: string | null | undefined,
  id: string,
  optimistic: ReadonlyMap<string, DiscoveryStatus>,
  requestId?: string | null,
  requestStatus?: string | null
): DiscoveryStatus {
  const base: DiscoveryStatus = isDiscoveryStatus(status) ? status : 'none';
  if (isOwnedStatus(base) || base === 'monitored' || base === 'collecting') return base;
  if (isLiveRequest(requestId, requestStatus)) return base === 'processing' ? 'processing' : 'requested';
  if (isActiveStatus(base)) return base;
  return optimistic.get(id) ?? base;
}

/** The discovery-album shape the tracklist modal and the request flow consume. */
export function profileAlbumToItem(album: ArtistProfileAlbum, status: DiscoveryStatus): DiscoveryItem {
  return {
    id: album.id,
    title: album.title,
    artist: album.artist,
    cover_url: album.cover_url ?? undefined,
    release_date: album.release_date ?? undefined,
    type: 'album',
    status,
    artist_discovery_id: album.artist_discovery_id ?? undefined,
    library_album_id: album.library_album_id ?? undefined,
    request_id: album.request_id ?? undefined,
    request_status: album.request_status ?? undefined,
  };
}

/** Library album id of a Discover album, from the item or a `library:album:<id>` Discover id; null for catalog-only albums. */
export function libraryAlbumIdOf(item: DiscoveryItem): string | null {
  if (item.library_album_id) return item.library_album_id;
  const prefix = 'library:album:';
  return item.id.startsWith(prefix) ? item.id.slice(prefix.length) : null;
}

export function profileTrackToItem(track: ArtistProfileTrack, artist: string, cover?: string): DiscoveryItem {
  return {
    id: track.id,
    title: track.title,
    artist,
    album: track.album ?? undefined,
    cover_url: cover,
    type: 'track',
    preview_url: track.preview_url ?? undefined,
    status: track.status,
    request_id: track.request_id ?? undefined,
    request_status: track.request_status ?? undefined,
  };
}

export function profileAlbumToDiscography(album: ArtistProfileAlbum): ArtistDiscographyAlbum {
  return {
    id: album.id,
    title: album.title,
    artist: album.artist,
    cover_url: album.cover_url ?? undefined,
    release_date: album.release_date ?? undefined,
    record_type: album.record_type ?? undefined,
  };
}

/** Albums and singles/EPs we do not own and nobody has asked for yet: what "request everything missing" sends. */
export function missingReleases(
  albums: readonly ArtistProfileAlbum[],
  optimistic: ReadonlyMap<string, DiscoveryStatus>
): ArtistProfileAlbum[] {
  return albums.filter((a) => {
    const status = effectiveStatus(a.status, a.id, optimistic);
    return status === 'missing' || status === 'none' || status === 'rejected';
  });
}

export function releaseYear(date: string | null | undefined): string | undefined {
  return date ? date.slice(0, 4) : undefined;
}
