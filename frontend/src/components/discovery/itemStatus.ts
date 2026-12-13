import type { ArtistProfileAlbum, DiscoveryStatus } from '@/types/models';
import type { StatusTone } from '@/components/ui';
import { effectiveStatus, isOwnedStatus, isPendingStatus } from './profileItems';
import { formatSpineDate } from './spineDate';

/** What the request button may do for an item. Only `requestable` offers a new request. */
export type RequestState = 'requestable' | 'requested' | 'processing' | 'monitored' | 'owned' | 'collecting' | 'unavailable';

export interface SpineMeta {
  tone: StatusTone;
  label: string;
  hint: string;
}

/** The fields of a Discover item (album, track, or profile row) the status rule reads. */
export interface StatusSource {
  id: string;
  status?: string | null;
  request_id?: string | null;
  request_status?: string | null;
  release_status?: string | null;
  release_date?: string | null;
}

/** The top-left chip over a card's artwork. */
export type StatusChipKind = 'Requested' | 'Monitored' | 'Processing' | 'Pending approval';

export interface ResolvedItemStatus {
  /** The one status shown everywhere for this item. */
  status: DiscoveryStatus;
  /** The strip on a card: in library, getting it, partly here, or the release-date badge. */
  spine: SpineMeta | null;
  /** The top-left chip: requested, monitored or processing (never shown for owned items). */
  chip: StatusChipKind | null;
  request: RequestState;
}

/** Request-button state for an already resolved status. A rejected or declined request is `requestable`. */
export function requestStateOf(status: DiscoveryStatus): RequestState {
  if (isOwnedStatus(status)) return 'owned';
  if (status === 'collecting') return 'collecting';
  if (status === 'processing') return 'processing';
  if (isPendingStatus(status)) return 'requested';
  if (status === 'monitored') return 'monitored';
  return 'requestable';
}

function releaseSpine(releaseStatus: string | null | undefined, releaseDate: string | null | undefined): SpineMeta | null {
  const date = formatSpineDate(releaseDate);
  if (releaseStatus === 'upcoming') {
    return { tone: 'info', label: date ?? 'OUT SOON', hint: date ? `Out soon · ${date}` : 'Out soon' };
  }
  if (releaseStatus === 'missing') {
    return { tone: 'attention', label: date ?? 'NEW', hint: date ? `New · ${date}` : 'New' };
  }
  return null;
}

/** Card strip for a resolved status. Precedence: in library, getting it, partly here, release date. */
export function spineFor(item: StatusSource, status: DiscoveryStatus): SpineMeta | null {
  if (isOwnedStatus(status)) return { tone: 'success', label: 'IN LIBRARY', hint: 'In library' };
  if (status === 'collecting') return { tone: 'collecting', label: 'GETTING IT', hint: 'Getting it myself' };
  if (status === 'partial' || item.status === 'partial' || item.release_status === 'partial') {
    return { tone: 'attention', label: 'PARTLY HERE', hint: 'Partly in library' };
  }
  return releaseSpine(item.release_status, item.release_date);
}

/** Top-left chip for a resolved status. */
export function chipFor(
  status: DiscoveryStatus,
  isAdmin = true,
  requestStatus?: string | null
): StatusChipKind | null {
  switch (requestStateOf(status)) {
    case 'requested':
      return status === 'pending' || requestStatus?.toLowerCase() === 'pending' ? 'Pending approval' : 'Requested';
    case 'monitored':
      return isAdmin ? 'Monitored' : 'Requested';
    case 'processing':
      return 'Processing';
    default:
      return null;
  }
}

/** Describes an item whose display status is already known (for example after the optimistic overlay). */
export function describeStatus(item: StatusSource, status: DiscoveryStatus, isAdmin = true): ResolvedItemStatus {
  return {
    status,
    spine: spineFor(item, status),
    chip: chipFor(status, isAdmin, item.request_status),
    request: requestStateOf(status),
  };
}

/**
 * The one status rule for every Discover surface (cards, rows, previews, request buttons), for admins and requesters alike.
 * `busy` marks a request in flight for this item, which shows as processing.
 */
export function resolveItemStatus(
  item: StatusSource,
  optimistic: ReadonlyMap<string, DiscoveryStatus> = new Map(),
  busy = false,
  isAdmin = true
): ResolvedItemStatus {
  const status: DiscoveryStatus = busy
    ? 'processing'
    : effectiveStatus(item.status, item.id, optimistic, item.request_id, item.request_status);
  return describeStatus(item, status, isAdmin);
}

/** Albums and singles/EPs we do not own and nobody has asked for yet: what "request everything missing" sends. */
export function missingReleases(
  albums: readonly ArtistProfileAlbum[],
  optimistic: ReadonlyMap<string, DiscoveryStatus>
): ArtistProfileAlbum[] {
  return albums.filter((a) => resolveItemStatus(a, optimistic).request === 'requestable');
}
