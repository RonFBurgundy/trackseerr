import { useCallback, useRef, useState } from 'react';
import type { DiscoveryItem, DiscoveryStatus } from '@/types/models';
import { getDiscoveryAlbumDetail } from '@/services/discoveryService';

export interface DiscoveryAlbumTrack {
  id: string;
  title: string;
  duration_seconds?: number;
  track_number?: number;
  disc_number?: number;
  status?: DiscoveryStatus;
  request_id?: string | null;
  request_status?: string | null;
  album_discovery_id?: string;
}

export interface UseDiscoveryAlbumReturn {
  album: DiscoveryItem | null;
  tracks: DiscoveryAlbumTrack[];
  isLoading: boolean;
  /** Open an album, or the album a track belongs to (via `album_discovery_id`; a track id is never sent as an album id). */
  open: (item: DiscoveryItem) => Promise<void>;
  close: () => void;
  /** Re-fetch the open album's detail (status, library id, tracks) without closing it. */
  refresh: () => Promise<void>;
}

function isTrackArray(value: unknown): value is DiscoveryAlbumTrack[] {
  return (
    Array.isArray(value) &&
    value.every((t) => typeof t === 'object' && t !== null && 'id' in t && 'title' in t)
  );
}

function isTrackItem(item: DiscoveryItem): boolean {
  return item.type === 'track' || item.id.includes(':track:');
}

/** The album to load for `item`: itself, or for a track its parent album built from the track's fields. */
function resolveAlbumTarget(item: DiscoveryItem): DiscoveryItem | null {
  if (item.id.startsWith('library:album:')) return item;
  if (!isTrackItem(item)) return item;
  if (!item.album_discovery_id) return null;
  return {
    id: item.album_discovery_id,
    title: item.album || item.title,
    artist: item.artist,
    cover_url: item.cover_url,
    release_date: item.release_date,
    type: 'album',
    artist_discovery_id: item.artist_discovery_id,
  };
}

function textField(data: Record<string, unknown>, key: string): string | undefined {
  const value = data[key];
  return typeof value === 'string' && value ? value : undefined;
}

/** Fill the header from the loaded album (a track-derived header only knows the track's fields). */
function mergeAlbumHeader(prev: DiscoveryItem, data: Record<string, unknown>): DiscoveryItem {
  const status = textField(data, 'status');
  return {
    ...prev,
    title: textField(data, 'title') ?? prev.title,
    cover_url: textField(data, 'cover_url') ?? prev.cover_url,
    release_date: textField(data, 'release_date') ?? prev.release_date,
    artist_discovery_id: textField(data, 'artist_discovery_id') ?? prev.artist_discovery_id,
    status: (status as DiscoveryStatus | undefined) ?? prev.status,
    library_album_id: textField(data, 'library_album_id') ?? prev.library_album_id,
    request_id: textField(data, 'request_id') ?? prev.request_id,
    request_status: textField(data, 'request_status') ?? prev.request_status,
  };
}

/** Album tracklist modal state: which album is open and its lazily loaded tracks. */
export function useDiscoveryAlbum(onLoaded?: (ids: readonly string[]) => void): UseDiscoveryAlbumReturn {
  const [album, setAlbum] = useState<DiscoveryItem | null>(null);
  const [tracks, setTracks] = useState<DiscoveryAlbumTrack[]>([]);
  const [isLoading, setIsLoading] = useState<boolean>(false);
  const generation = useRef<number>(0);
  const detailIdRef = useRef<string | undefined>(undefined);
  const onLoadedRef = useRef(onLoaded);
  onLoadedRef.current = onLoaded;

  const open = useCallback(async (item: DiscoveryItem): Promise<void> => {
    const target = resolveAlbumTarget(item);
    if (!target) {
      console.warn('Cannot open album for a track without album_discovery_id', item.id);
      return;
    }
    const isNonCatalog =
      target.id.startsWith('lastfm:') || target.id.startsWith('listenbrainz:') || target.id.startsWith('apple:');
    const detailId = isNonCatalog ? undefined : (item.album_discovery_id ?? target.id);
    const ticket = ++generation.current;
    detailIdRef.current = detailId;
    setAlbum(target);
    setTracks([]);
    if (!detailId) {
      setIsLoading(false);
      return;
    }
    setIsLoading(true);
    try {
      const data = await getDiscoveryAlbumDetail(detailId);
      if (ticket === generation.current) {
        const loadedTracks = isTrackArray(data.tracks) ? data.tracks : [];
        setTracks(loadedTracks);
        setAlbum((prev) => (prev ? mergeAlbumHeader(prev, data) : prev));
        const ids = [target.id, ...loadedTracks.map((t) => t.id)];
        if (detailId !== target.id) ids.push(detailId);
        onLoadedRef.current?.(ids);
      }
    } catch (err: unknown) {
      // The modal still shows the album header; the empty tracklist message covers the failure.
      console.warn('Failed to load album tracklist', err);
    } finally {
      if (ticket === generation.current) setIsLoading(false);
    }
  }, []);

  const close = useCallback((): void => {
    generation.current += 1;
    detailIdRef.current = undefined;
    setAlbum(null);
    setTracks([]);
    setIsLoading(false);
  }, []);

  const refresh = useCallback(async (): Promise<void> => {
    const detailId = detailIdRef.current;
    if (!detailId) return;
    const ticket = generation.current;
    try {
      const data = await getDiscoveryAlbumDetail(detailId);
      if (ticket === generation.current) {
        if (isTrackArray(data.tracks)) setTracks(data.tracks);
        setAlbum((prev) => (prev ? mergeAlbumHeader(prev, data) : prev));
      }
    } catch (err: unknown) {
      console.warn('Failed to refresh album', err);
    }
  }, []);

  return { album, tracks, isLoading, open, close, refresh };
}
