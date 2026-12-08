import { useMemo, useSyncExternalStore } from 'react';
import { getLibraryInProgress } from '@/services/libraryService';
import type { LibraryInProgress } from '@/types/models';

const POLL_INTERVAL_MS = 10_000;

interface LibraryInProgressSnapshot {
  tracks: ReadonlySet<string>;
  albums: ReadonlySet<string>;
  albumDownloads: ReadonlySet<string>;
  artists: ReadonlySet<string>;
  settledVersion: number;
}

const EMPTY_SET: ReadonlySet<string> = new Set<string>();

const EMPTY_SNAPSHOT: LibraryInProgressSnapshot = {
  tracks: EMPTY_SET,
  albums: EMPTY_SET,
  albumDownloads: EMPTY_SET,
  artists: EMPTY_SET,
  settledVersion: 0,
};

let currentSnapshot: LibraryInProgressSnapshot = EMPTY_SNAPSHOT;
let currentSignature = '|||';
const subscribers = new Set<() => void>();
const passiveSubscribers = new Set<() => void>();
let timer: number | null = null;
let inFlight = false;
let visibilityAttached = false;

function sortedJoin(ids: readonly string[]): string {
  return [...ids].sort().join(',');
}

function buildSignature(data: LibraryInProgress): string {
  return `${sortedJoin(data.track_ids)}|${sortedJoin(data.album_ids)}|${sortedJoin(data.album_download_ids)}|${sortedJoin(data.artist_ids)}`;
}

function clearTimer(): void {
  if (timer !== null) {
    window.clearInterval(timer);
    timer = null;
  }
}

async function pollOnce(): Promise<void> {
  if (inFlight || subscribers.size === 0) return;
  inFlight = true;
  try {
    const data = await getLibraryInProgress();
    if (subscribers.size === 0) return;

    const nextTracks = new Set<string>(data.track_ids);
    const nextAlbums = new Set<string>(data.album_ids);
    const nextAlbumDownloads = new Set<string>(data.album_download_ids);
    const nextArtists = new Set<string>(data.artist_ids);

    let settled = false;
    for (const id of currentSnapshot.tracks) {
      if (!nextTracks.has(id)) {
        settled = true;
        break;
      }
    }
    if (!settled) {
      for (const id of currentSnapshot.albums) {
        if (!nextAlbums.has(id)) {
          settled = true;
          break;
        }
      }
    }

    const nextSignature = buildSignature(data);
    if (!settled && nextSignature === currentSignature) {
      return;
    }

    currentSignature = nextSignature;
    currentSnapshot = {
      tracks: nextTracks,
      albums: nextAlbums,
      albumDownloads: nextAlbumDownloads,
      artists: nextArtists,
      settledVersion: settled ? currentSnapshot.settledVersion + 1 : currentSnapshot.settledVersion,
    };
    for (const listener of subscribers) {
      listener();
    }
    for (const listener of passiveSubscribers) {
      listener();
    }
  } catch {
    // Background poll: keep the last snapshot and skip this tick without toasting so transient errors don't spam.
  } finally {
    inFlight = false;
  }
}

function startTimer(): void {
  clearTimer();
  timer = window.setInterval(() => {
    void pollOnce();
  }, POLL_INTERVAL_MS);
}

function onVisibilityChange(): void {
  if (document.visibilityState === 'visible') {
    void pollOnce();
    startTimer();
  } else {
    clearTimer();
  }
}

function startPolling(): void {
  if (!visibilityAttached) {
    document.addEventListener('visibilitychange', onVisibilityChange);
    visibilityAttached = true;
  }
  if (document.visibilityState === 'visible') {
    void pollOnce();
    startTimer();
  }
}

function stopPolling(): void {
  clearTimer();
  if (visibilityAttached) {
    document.removeEventListener('visibilitychange', onVisibilityChange);
    visibilityAttached = false;
  }
}

function subscribe(listener: () => void): () => void {
  const wasEmpty = subscribers.size === 0;
  subscribers.add(listener);
  if (wasEmpty) {
    startPolling();
  }
  return () => {
    subscribers.delete(listener);
    if (subscribers.size === 0) {
      stopPolling();
    }
  };
}

function subscribePassive(listener: () => void): () => void {
  passiveSubscribers.add(listener);
  return () => {
    passiveSubscribers.delete(listener);
  };
}

function getSnapshot(): LibraryInProgressSnapshot {
  return currentSnapshot;
}

function noopSubscribe(): () => void {
  return () => {};
}

function getEmptySnapshot(): LibraryInProgressSnapshot {
  return EMPTY_SNAPSHOT;
}

export interface UseLibraryInProgressReturn {
  isTrackActive: (track: { id: string | number; album_id?: string | null }) => boolean;
  isAlbumActive: (id: string | number) => boolean;
  isArtistActive: (id: string | number) => boolean;
  settledVersion: number;
}

function useInProgressResult(snapshot: LibraryInProgressSnapshot): UseLibraryInProgressReturn {
  return useMemo(
    () => ({
      isTrackActive: (track: { id: string | number; album_id?: string | null }): boolean =>
        snapshot.tracks.has(String(track.id)) ||
        (track.album_id != null && snapshot.albumDownloads.has(String(track.album_id))),
      isAlbumActive: (id: string | number): boolean => snapshot.albums.has(String(id)),
      isArtistActive: (id: string | number): boolean => snapshot.artists.has(String(id)),
      settledVersion: snapshot.settledVersion,
    }),
    [snapshot]
  );
}

/**
 * Subscribes to the shared 10s poll of `/api/library/in-progress` while `enabled` is true.
 * One module-level timer serves all callers and pauses when the tab is hidden.
 */
export function useLibraryInProgress(enabled: boolean = true): UseLibraryInProgressReturn {
  const snapshot = useSyncExternalStore(
    enabled ? subscribe : noopSubscribe,
    enabled ? getSnapshot : getEmptySnapshot
  );

  return useInProgressResult(snapshot);
}

/**
 * Passive reader of the shared `/api/library/in-progress` store.
 * Reads the latest snapshot without starting polling or incrementing the active subscriber count.
 */
export function useLibraryInProgressView(): UseLibraryInProgressReturn {
  const snapshot = useSyncExternalStore(subscribePassive, getSnapshot);
  return useInProgressResult(snapshot);
}
