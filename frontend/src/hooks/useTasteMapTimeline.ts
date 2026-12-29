import { useEffect, useRef, useState } from 'react';
import type { TasteMapTimeline } from '@/types/models';
import { getTasteMapTimeline } from '@/services/discoveryService';
import { errorMessage } from '@/services/apiClient';

const BUILD_POLL_MS = 10_000;
const MAX_BUILD_POLLS = 60;

/** Per-user in-memory cache of ready taste map timelines for the current browser session. */
const timelineCache = new Map<string, TasteMapTimeline>();

export interface UseTasteMapTimelineReturn {
  data: TasteMapTimeline | null;
  isLoading: boolean;
  isBuilding: boolean;
  error: string | null;
}

/**
 * Loads the signed-in user's monthly rolling-12-month taste map timeline when the All Time map is active,
 * polling every 10s while the server is still building it and caching ready timelines in memory per user.
 */
export function useTasteMapTimeline(
  enabled: boolean,
  userId: string | undefined,
): UseTasteMapTimelineReturn {
  const userKey = userId ?? 'anon';
  const [data, setData] = useState<TasteMapTimeline | null>(() => timelineCache.get(userKey) ?? null);
  const [isLoading, setIsLoading] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const [pollNonce, setPollNonce] = useState<number>(0);
  const [forUser, setForUser] = useState<string>(userKey);
  const buildPollsRef = useRef<number>(0);

  if (forUser !== userKey) {
    setForUser(userKey);
    setData(timelineCache.get(userKey) ?? null);
    setError(null);
    buildPollsRef.current = 0;
  }

  useEffect(() => {
    if (!enabled) return;
    const cached = timelineCache.get(userKey);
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
    getTasteMapTimeline()
      .then((timeline) => {
        if (cancelled) return;
        if (timeline.status === 'building') {
          buildPollsRef.current += 1;
          if (buildPollsRef.current >= MAX_BUILD_POLLS) {
            buildPollsRef.current = 0;
            setError('Your taste timeline is taking too long to build');
            return;
          }
          setData(timeline);
          pollTimer = globalThis.setTimeout(() => setPollNonce((n) => n + 1), BUILD_POLL_MS);
          return;
        }
        buildPollsRef.current = 0;
        timelineCache.set(userKey, timeline);
        setData(timeline);
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(errorMessage(err, 'Could not load taste timeline'));
      })
      .finally(() => {
        if (!cancelled) setIsLoading(false);
      });
    return () => {
      cancelled = true;
      if (pollTimer !== null) globalThis.clearTimeout(pollTimer);
    };
  }, [enabled, userKey, pollNonce]);

  return {
    data,
    isLoading,
    isBuilding: data?.status === 'building',
    error,
  };
}
