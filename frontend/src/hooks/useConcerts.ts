import { useCallback, useEffect, useRef, useState } from 'react';
import type { ArtistShowsTarget, ConcertShow, ConcertShowList } from '@/types/concerts';
import { errorMessage } from '@/services/apiClient';
import {
  getArtistShows,
  getNearbyShows,
  getSavedShows,
  saveShow,
  unsaveShow,
} from '@/services/concertService';

export type ConcertToast = (message: string, tone?: 'ok' | 'error') => void;

interface ShowListState {
  items: ConcertShow[];
  locationSet: boolean;
  locationLabel: string | null;
  radiusKm: number | null;
  lastCheckedAt: string | null;
  isLoading: boolean;
  error: string | null;
  reload: () => Promise<void>;
  /** Resolves true when the server accepted the change (false after a rollback). */
  toggleSaved: (show: ConcertShow) => Promise<boolean>;
}

/**
 * Shared loader for the three show lists. `toggleSaved` flips the card at once and rolls
 * back with a toast if the server refuses; `dropWhenUnsaved` removes a card that was un-saved.
 */
function useShowList(
  fetcher: (signal: AbortSignal) => Promise<ConcertShowList>,
  enabled: boolean,
  onToast: ConcertToast | undefined,
  dropWhenUnsaved: boolean
): ShowListState {
  const [items, setItems] = useState<ConcertShow[]>([]);
  const [locationSet, setLocationSet] = useState<boolean>(true);
  const [locationLabel, setLocationLabel] = useState<string | null>(null);
  const [radiusKm, setRadiusKm] = useState<number | null>(null);
  const [lastCheckedAt, setLastCheckedAt] = useState<string | null>(null);
  const [isLoading, setIsLoading] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const toastRef = useRef(onToast);
  toastRef.current = onToast;
  const abortRef = useRef<AbortController | null>(null);

  const load = useCallback(async (): Promise<void> => {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    setIsLoading(true);
    setError(null);
    try {
      const data = await fetcher(controller.signal);
      if (controller.signal.aborted) return;
      setItems(data.items);
      setLocationSet(data.location_set);
      setLocationLabel(data.location_label ?? null);
      setRadiusKm(data.radius_km ?? null);
      setLastCheckedAt(data.last_checked_at ?? null);
    } catch (err: unknown) {
      if (controller.signal.aborted) return;
      setError(errorMessage(err, 'Could not load shows'));
      setItems([]);
    } finally {
      if (!controller.signal.aborted) setIsLoading(false);
    }
  }, [fetcher]);

  useEffect(() => {
    if (!enabled) return undefined;
    void load();
    return () => abortRef.current?.abort();
  }, [enabled, load]);

  const toggleSaved = useCallback(
    async (show: ConcertShow): Promise<boolean> => {
      const next = !show.saved;
      const patch = (saved: boolean): void => {
        setItems((prev) =>
          prev
            .map((s) => (s.id === show.id ? { ...s, saved } : s))
            .filter((s) => !(dropWhenUnsaved && !s.saved))
        );
      };
      patch(next);
      try {
        if (next) await saveShow(show.id);
        else await unsaveShow(show.id);
        return true;
      } catch (err: unknown) {
        setItems((prev) => (prev.some((s) => s.id === show.id) ? prev.map((s) => (s.id === show.id ? { ...s, saved: show.saved } : s)) : [...prev, show]));
        toastRef.current?.(errorMessage(err, next ? 'Could not save this show' : 'Could not remove this show'), 'error');
        return false;
      }
    },
    [dropWhenUnsaved]
  );

  return { items, locationSet, locationLabel, radiusKm, lastCheckedAt, isLoading, error, reload: load, toggleSaved };
}

/** Upcoming shows near the signed-in user's saved city, ranked for the user (Discover only). */
export function useNearbyShows(enabled: boolean = true, onToast?: ConcertToast): ShowListState {
  const fetcher = useCallback((signal: AbortSignal) => getNearbyShows(90, 60, signal, 'for_you'), []);
  return useShowList(fetcher, enabled, onToast, false);
}

/** Shows for one artist; `null` target waits (nothing is fetched). */
export function useArtistShows(
  target: ArtistShowsTarget | null,
  onToast?: ConcertToast
): ShowListState {
  const key = target === null ? null : 'name' in target ? `n:${target.name}` : `i:${target.artistId}`;
  const targetRef = useRef(target);
  targetRef.current = target;
  const fetcher = useCallback(
    (signal: AbortSignal) => {
      const t = targetRef.current;
      return t === null ? Promise.resolve<ConcertShowList>({ items: [], location_set: true }) : getArtistShows(t, signal);
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `key` captures the target's identity
    [key]
  );
  return useShowList(fetcher, key !== null, onToast, false);
}

/** The user's saved upcoming shows (for the Calendar). Un-saving removes the show from the list. */
export function useSavedShows(enabled: boolean = true, onToast?: ConcertToast): ShowListState {
  const fetcher = useCallback((signal: AbortSignal) => getSavedShows(signal), []);
  return useShowList(fetcher, enabled, onToast, true);
}
