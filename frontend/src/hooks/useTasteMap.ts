import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { TasteMap, TasteMapArtist, TasteMapGenre, TasteMapWindow } from '@/types/models';
import { getTasteMap } from '@/services/discoveryService';
import { addTasteFeedback } from '@/services/accountService';
import { errorMessage } from '@/services/apiClient';

export type DiscoverViewMode = 'feed' | 'map';

const BUILD_POLL_MS = 10_000;
const MAX_BUILD_POLLS = 12;
const VIEW_MODE_PREFIX = 'trackseerr.discover.view.';

function readViewMode(userId: string | undefined): DiscoverViewMode {
  try {
    return localStorage.getItem(`${VIEW_MODE_PREFIX}${userId ?? 'anon'}`) === 'map' ? 'map' : 'feed';
  } catch {
    return 'feed';
  }
}

export interface UseDiscoverViewModeReturn {
  mode: DiscoverViewMode;
  setMode: (mode: DiscoverViewMode) => void;
}

/** Feed / Map choice for Discover, remembered per user in this browser (Feed is the default). */
export function useDiscoverViewMode(userId: string | undefined): UseDiscoverViewModeReturn {
  const [mode, setModeState] = useState<DiscoverViewMode>(() => readViewMode(userId));
  const [forUser, setForUser] = useState<string | undefined>(userId);
  if (forUser !== userId) {
    setForUser(userId);
    setModeState(readViewMode(userId));
  }
  const setMode = useCallback(
    (next: DiscoverViewMode): void => {
      setModeState(next);
      try {
        localStorage.setItem(`${VIEW_MODE_PREFIX}${userId ?? 'anon'}`, next);
      } catch {
        // Storage can be blocked (private window); the choice then lasts only for this session.
      }
    },
    [userId],
  );
  return { mode, setMode };
}

/** What the card under the map is showing. */
export type TasteMapSelection =
  | { kind: 'artist'; key: string }
  | { kind: 'genre'; name: string };

export interface UseTasteMapReturn {
  window: TasteMapWindow;
  setWindow: (window: TasteMapWindow) => void;
  /** The map for the current window; stays on the previous window's map while the next one loads. */
  data: TasteMap | null;
  isLoading: boolean;
  error: string | null;
  reload: () => void;
  /** True while the server is still drawing this window's map (it is polled every 10s until ready). */
  isBuilding: boolean;
  /** Forget the saved maps, so the next visit to a window fetches a fresh one. */
  clearCache: () => void;
  selection: TasteMapSelection | null;
  setSelection: (selection: TasteMapSelection | null) => void;
  selectedArtist: TasteMapArtist | null;
  selectedGenre: TasteMapGenre | null;
  likeGenre: (name: string) => Promise<void>;
}

/** Loads the taste map for Discover's Map view (one request per window, cached for the session) and holds the selection. */
export function useTasteMap(
  enabled: boolean,
  onToast: (message: string, tone?: 'ok' | 'error') => void,
): UseTasteMapReturn {
  const [window, setWindowState] = useState<TasteMapWindow>('365d');
  const [data, setData] = useState<TasteMap | null>(null);
  const [isLoading, setIsLoading] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const [selection, setSelection] = useState<TasteMapSelection | null>(null);
  const [reloadNonce, setReloadNonce] = useState<number>(0);
  const cacheRef = useRef<Map<TasteMapWindow, TasteMap>>(new Map());
  const buildPollsRef = useRef<number>(0);

  useEffect(() => {
    if (!enabled) return;
    const cached = cacheRef.current.get(window);
    if (cached) {
      setData(cached);
      setError(null);
      setIsLoading(false);
      return;
    }
    let cancelled = false;
    let pollTimer: ReturnType<typeof setTimeout> | null = null;
    setIsLoading(true);
    setError(null);
    getTasteMap(window)
      .then((map) => {
        if (cancelled) return;
        if (map.status === 'building') {
          buildPollsRef.current += 1;
          if (buildPollsRef.current >= MAX_BUILD_POLLS) {
            buildPollsRef.current = 0;
            setData(null);
            setError('Your map is taking too long to draw');
            return;
          }
          setData(map);
          pollTimer = globalThis.setTimeout(() => setReloadNonce((n) => n + 1), BUILD_POLL_MS);
          return;
        }
        buildPollsRef.current = 0;
        cacheRef.current.set(window, map);
        setData(map);
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(errorMessage(err, 'Could not draw your map'));
      })
      .finally(() => {
        if (!cancelled) setIsLoading(false);
      });
    return () => {
      cancelled = true;
      if (pollTimer !== null) globalThis.clearTimeout(pollTimer);
    };
  }, [enabled, window, reloadNonce]);

  const setWindow = useCallback((next: TasteMapWindow): void => setWindowState(next), []);
  const reload = useCallback((): void => {
    cacheRef.current.delete(window);
    buildPollsRef.current = 0;
    setReloadNonce((n) => n + 1);
  }, [window]);

  const clearCache = useCallback((): void => cacheRef.current.clear(), []);
  const isBuilding = data?.status === 'building' && data.window === window;

  const selectedArtist = useMemo<TasteMapArtist | null>(() => {
    if (selection?.kind !== 'artist' || !data) return null;
    return data.artists.find((a) => a.key === selection.key) ?? null;
  }, [selection, data]);
  const selectedGenre = useMemo<TasteMapGenre | null>(() => {
    if (selection?.kind !== 'genre' || !data) return null;
    return data.genres.find((g) => g.name === selection.name) ?? null;
  }, [selection, data]);

  const likeGenre = useCallback(
    async (name: string): Promise<void> => {
      try {
        await addTasteFeedback('like_genre', name);
        cacheRef.current.clear();
        onToast(`Discover will lean toward ${name}`, 'ok');
      } catch (err: unknown) {
        onToast(errorMessage(err, 'Could not save that'), 'error');
      }
    },
    [onToast],
  );

  return {
    window,
    setWindow,
    data,
    isLoading,
    error,
    reload,
    isBuilding,
    clearCache,
    selection,
    setSelection,
    selectedArtist,
    selectedGenre,
    likeGenre,
  };
}
