import { useCallback, useEffect, useState } from 'react';
import {
  getFavoriteArtistRatings,
  getFavoriteArtists,
  getFavoriteArtistSuggestions,
  saveFavoriteArtists,
  skipOnboarding,
  type ArtistSuggestion,
  type FavoriteArtistsResponse,
  type FavoriteArtistsUpdate,
  type FavoriteRatingStatus,
} from '@/services/accountService';
import { errorMessage } from '@/services/apiClient';
import { useDebouncedValue } from './useDebouncedValue';

export interface UseFavoriteArtistsReturn {
  /** Last server state; null until the first load finishes. */
  data: FavoriteArtistsResponse | null;
  isLoading: boolean;
  isSaving: boolean;
  /** Message for the last failed load or save. */
  error: string | null;
  reload: () => Promise<void>;
  /** Resolves true when the picks were stored. */
  save: (artists: FavoriteArtistsUpdate['artists'], shareRatings: boolean | null) => Promise<boolean>;
  /** Resolves true when onboarding was marked done without picks. */
  skip: () => Promise<boolean>;
}

/** The signed-in user's favourite artists, onboarding state, and rating hand-off settings. */
export function useFavoriteArtists(enabled: boolean = true): UseFavoriteArtistsReturn {
  const [data, setData] = useState<FavoriteArtistsResponse | null>(null);
  const [isLoading, setIsLoading] = useState<boolean>(enabled);
  const [isSaving, setIsSaving] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);

  const reload = useCallback(async () => {
    setIsLoading(true);
    setError(null);
    try {
      setData(await getFavoriteArtists());
    } catch (err: unknown) {
      setError(errorMessage(err, 'Could not load your favourite artists'));
    } finally {
      setIsLoading(false);
    }
  }, []);

  useEffect(() => {
    if (enabled) void reload();
  }, [enabled, reload]);

  const save = useCallback(
    async (artists: FavoriteArtistsUpdate['artists'], shareRatings: boolean | null): Promise<boolean> => {
      setIsSaving(true);
      setError(null);
      try {
        setData(await saveFavoriteArtists({ artists, share_ratings: shareRatings }));
        return true;
      } catch (err: unknown) {
        setError(errorMessage(err, 'Could not save your picks'));
        return false;
      } finally {
        setIsSaving(false);
      }
    },
    []
  );

  const skip = useCallback(async (): Promise<boolean> => {
    setIsSaving(true);
    setError(null);
    try {
      setData(await skipOnboarding());
      return true;
    } catch (err: unknown) {
      setError(errorMessage(err, 'Could not skip'));
      return false;
    } finally {
      setIsSaving(false);
    }
  }, []);

  return { data, isLoading, isSaving, error, reload, save, skip };
}

export interface UseArtistSuggestionsReturn {
  results: ArtistSuggestion[];
  isLoading: boolean;
  error: string | null;
}

/**
 * Deezer artist search for `query`; with an empty query, "more like these" for `seeds` (nothing without seeds).
 * Searches are debounced 300ms.
 */
export function useArtistSuggestions(
  query: string,
  seeds: readonly string[],
  enabled: boolean
): UseArtistSuggestionsReturn {
  const [results, setResults] = useState<ArtistSuggestion[]>([]);
  const [isLoading, setIsLoading] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const debouncedQuery = useDebouncedValue(query.trim(), 300);
  const debouncedSeeds = useDebouncedValue(seeds.join('\n'), 300);

  useEffect(() => {
    if (!enabled) return undefined;
    const seedList = debouncedSeeds ? debouncedSeeds.split('\n') : [];
    if (!debouncedQuery && seedList.length === 0) {
      setResults([]);
      setError(null);
      return undefined;
    }
    let cancelled = false;
    setIsLoading(true);
    setError(null);
    getFavoriteArtistSuggestions(debouncedQuery, seedList)
      .then((rows) => {
        if (!cancelled) setResults(rows);
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        setResults([]);
        setError(errorMessage(err, 'Artist search failed'));
      })
      .finally(() => {
        if (!cancelled) setIsLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [enabled, debouncedQuery, debouncedSeeds]);

  return { results, isLoading, error };
}

/** What happened to each pick on each rating server; reloads when `refreshKey` changes. */
export function useFavoriteRatingStatuses(enabled: boolean, refreshKey: unknown): FavoriteRatingStatus[] {
  const [rows, setRows] = useState<FavoriteRatingStatus[]>([]);
  useEffect(() => {
    if (!enabled) {
      setRows([]);
      return undefined;
    }
    let cancelled = false;
    getFavoriteArtistRatings()
      .then((next) => {
        if (!cancelled) setRows(next);
      })
      .catch((err: unknown) => {
        console.warn('Could not load rating hand-off status', err);
        if (!cancelled) setRows([]);
      });
    return () => {
      cancelled = true;
    };
  }, [enabled, refreshKey]);
  return rows;
}
