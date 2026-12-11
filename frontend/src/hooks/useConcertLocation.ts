import { useCallback, useEffect, useRef, useState } from 'react';
import {
  createCalendarFeed,
  deleteConcertLocation,
  disableCalendarFeed,
  getCalendarFeedStatus,
  getConcertLocation,
  saveConcertLocation,
  searchConcertPlaces,
} from '@/services/accountService';
import { ApiError, errorMessage } from '@/services/apiClient';
import type { Schema } from '@/types/apiSchema';
import { useDebouncedValue } from './useDebouncedValue';

export type ConcertPlace = Schema<'PlaceResult'>;
export type ConcertLocation = Schema<'ConcertLocation'>;

export const DEFAULT_RADIUS_KM = 80;
const MIN_QUERY_LENGTH = 2;
const SEARCH_DEBOUNCE_MS = 350;

export interface UseConcertLocationReturn {
  saved: ConcertLocation | null;
  loading: boolean;
  query: string;
  setQuery: (value: string) => void;
  results: ConcertPlace[];
  searching: boolean;
  searchError: string | null;
  picked: ConcertPlace | null;
  pick: (place: ConcertPlace) => void;
  radiusKm: number;
  setRadiusKm: (value: number) => void;
  saving: boolean;
  canSave: boolean;
  save: () => Promise<void>;
  remove: () => Promise<void>;
  feedEnabled: boolean;
  feedUrl: string | null;
  feedBusy: boolean;
  createFeed: () => Promise<void>;
  turnOffFeed: () => Promise<void>;
}

export function useConcertLocation(
  onToast?: (msg: string, tone?: 'ok' | 'error') => void
): UseConcertLocationReturn {
  const [saved, setSaved] = useState<ConcertLocation | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [query, setQuery] = useState<string>('');
  const [results, setResults] = useState<ConcertPlace[]>([]);
  const [searching, setSearching] = useState<boolean>(false);
  const [searchError, setSearchError] = useState<string | null>(null);
  const [picked, setPicked] = useState<ConcertPlace | null>(null);
  const [radiusKm, setRadiusKm] = useState<number>(DEFAULT_RADIUS_KM);
  const [saving, setSaving] = useState<boolean>(false);
  const [feedEnabled, setFeedEnabled] = useState<boolean>(false);
  const [feedUrl, setFeedUrl] = useState<string | null>(null);
  const [feedBusy, setFeedBusy] = useState<boolean>(false);
  const toastRef = useRef(onToast);
  toastRef.current = onToast;

  useEffect(() => {
    let active = true;
    const load = async (): Promise<void> => {
      try {
        const [loc, feed] = await Promise.all([getConcertLocation(), getCalendarFeedStatus()]);
        if (!active) return;
        setSaved(loc.location);
        if (loc.location) setRadiusKm(loc.location.radius_km);
        setFeedEnabled(feed.enabled);
      } catch (err) {
        if (active) toastRef.current?.(errorMessage(err, 'Could not load your concert settings'), 'error');
      } finally {
        if (active) setLoading(false);
      }
    };
    void load();
    return () => {
      active = false;
    };
  }, []);

  const debouncedQuery = useDebouncedValue(query.trim(), SEARCH_DEBOUNCE_MS);

  useEffect(() => {
    if (debouncedQuery.length < MIN_QUERY_LENGTH) {
      setResults([]);
      setSearchError(null);
      setSearching(false);
      return undefined;
    }
    const controller = new AbortController();
    setSearching(true);
    setSearchError(null);
    searchConcertPlaces(debouncedQuery, controller.signal)
      .then((res) => {
        setResults(res.results);
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted) return;
        setResults([]);
        setSearchError(
          err instanceof ApiError && err.status === 502
            ? 'City search is unavailable right now'
            : errorMessage(err, 'City search failed. Try again.')
        );
      })
      .finally(() => {
        if (!controller.signal.aborted) setSearching(false);
      });
    return () => controller.abort();
  }, [debouncedQuery]);

  const pick = useCallback((place: ConcertPlace): void => {
    setPicked(place);
    setQuery('');
    setResults([]);
  }, []);

  const save = useCallback(async (): Promise<void> => {
    const place = picked;
    const label = place?.label ?? saved?.label;
    const latitude = place?.latitude ?? saved?.latitude;
    const longitude = place?.longitude ?? saved?.longitude;
    if (label === undefined || latitude === undefined || longitude === undefined) return;
    setSaving(true);
    try {
      const res = await saveConcertLocation({
        label,
        latitude,
        longitude,
        country_code: place ? place.country_code ?? null : saved?.country_code ?? null,
        radius_km: radiusKm,
      });
      setSaved(res.location);
      setPicked(null);
      toastRef.current?.('Concert city saved');
    } catch (err) {
      toastRef.current?.(errorMessage(err, 'Could not save your city. Try again.'), 'error');
    } finally {
      setSaving(false);
    }
  }, [picked, saved, radiusKm]);

  const remove = useCallback(async (): Promise<void> => {
    setSaving(true);
    try {
      await deleteConcertLocation();
      setSaved(null);
      setPicked(null);
      setRadiusKm(DEFAULT_RADIUS_KM);
      toastRef.current?.('Concert city removed');
    } catch (err) {
      toastRef.current?.(errorMessage(err, 'Could not remove your city. Try again.'), 'error');
    } finally {
      setSaving(false);
    }
  }, []);

  const createFeed = useCallback(async (): Promise<void> => {
    setFeedBusy(true);
    try {
      const res = await createCalendarFeed();
      setFeedEnabled(res.enabled);
      setFeedUrl(`${window.location.origin}${res.path}`);
    } catch (err) {
      toastRef.current?.(errorMessage(err, 'Could not create the calendar link. Try again.'), 'error');
    } finally {
      setFeedBusy(false);
    }
  }, []);

  const turnOffFeed = useCallback(async (): Promise<void> => {
    setFeedBusy(true);
    try {
      const res = await disableCalendarFeed();
      setFeedEnabled(res.enabled);
      setFeedUrl(null);
      toastRef.current?.('Calendar link turned off');
    } catch (err) {
      toastRef.current?.(errorMessage(err, 'Could not turn off the calendar link. Try again.'), 'error');
    } finally {
      setFeedBusy(false);
    }
  }, []);

  const radiusChanged = saved !== null && saved.radius_km !== radiusKm;
  const canSave = !saving && (picked !== null || radiusChanged);

  return {
    saved,
    loading,
    query,
    setQuery,
    results,
    searching,
    searchError,
    picked,
    pick,
    radiusKm,
    setRadiusKm,
    saving,
    canSave,
    save,
    remove,
    feedEnabled,
    feedUrl,
    feedBusy,
    createFeed,
    turnOffFeed,
  };
}
