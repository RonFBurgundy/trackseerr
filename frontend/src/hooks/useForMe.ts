import { useCallback, useEffect, useRef, useState } from 'react';
import type { DiscoveryItem, ForMeRow } from '@/types/models';
import { getForMe, getForMeRow, refreshForMe } from '@/services/discoveryService';

const STALE_RETRY_MS = 20_000;
const ROW_PAGE_SIZE = 20;

export interface UseForMeReturn {
  rows: ForMeRow[];
  isLoading: boolean;
  error: string | null;
  builtAt: string | null;
  refresh: () => Promise<void>;
}

/** Loads the personalized "For Me" feed when enabled; retries once after 20s if the server marks the feed stale. */
export function useForMe(enabled: boolean = true): UseForMeReturn {
  const [rows, setRows] = useState<ForMeRow[]>([]);
  const [isLoading, setIsLoading] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const [builtAt, setBuiltAt] = useState<string | null>(null);

  const mountedRef = useRef(true);
  const loadedRef = useRef(false);
  const staleTimerRef = useRef<number | null>(null);
  const staleRetriedRef = useRef(false);

  const clearStaleTimer = useCallback(() => {
    if (staleTimerRef.current !== null) {
      window.clearTimeout(staleTimerRef.current);
      staleTimerRef.current = null;
    }
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      clearStaleTimer();
    };
  }, [clearStaleTimer]);

  const scheduleStaleRefetch = useCallback(() => {
    if (staleRetriedRef.current) return;
    staleRetriedRef.current = true;
    clearStaleTimer();
    staleTimerRef.current = window.setTimeout(() => {
      staleTimerRef.current = null;
      void getForMe()
        .then((feed) => {
          if (!mountedRef.current) return;
          setRows(feed.rows);
          setBuiltAt(feed.built_at ?? null);
        })
        .catch(() => {
          // Background stale refresh is best-effort; keep currently displayed rows.
        });
    }, STALE_RETRY_MS);
  }, [clearStaleTimer]);

  useEffect(() => {
    if (!enabled || loadedRef.current) return;
    loadedRef.current = true;
    staleRetriedRef.current = false;
    let cancelled = false;
    setIsLoading(true);
    setError(null);

    void getForMe()
      .then((feed) => {
        if (cancelled || !mountedRef.current) return;
        setRows(feed.rows);
        setBuiltAt(feed.built_at ?? null);
        if (feed.stale) {
          scheduleStaleRefetch();
        }
      })
      .catch((err: unknown) => {
        if (cancelled || !mountedRef.current) return;
        const msg = err instanceof Error ? err.message : 'Failed to load For Me feed';
        setError(msg);
      })
      .finally(() => {
        if (!cancelled && mountedRef.current) {
          setIsLoading(false);
        }
      });

    return () => {
      cancelled = true;
      loadedRef.current = false;
    };
  }, [enabled, scheduleStaleRefetch]);

  const refresh = useCallback(async () => {
    clearStaleTimer();
    staleRetriedRef.current = false;
    setIsLoading(true);
    setError(null);
    try {
      const feed = await refreshForMe();
      if (!mountedRef.current) return;
      setRows(feed.rows);
      setBuiltAt(feed.built_at ?? null);
      if (feed.stale) {
        scheduleStaleRefetch();
      }
    } catch (err: unknown) {
      if (!mountedRef.current) return;
      const msg = err instanceof Error ? err.message : 'Failed to refresh For Me feed';
      setError(msg);
    } finally {
      if (mountedRef.current) {
        setIsLoading(false);
      }
    }
  }, [clearStaleTimer, scheduleStaleRefetch]);

  return { rows, isLoading, error, builtAt, refresh };
}

export interface UseForMeRowReturn {
  row: ForMeRow | null;
  items: DiscoveryItem[];
  isLoading: boolean;
  error: string | null;
  hasMore: boolean;
  loadMore: () => Promise<void>;
}

/** Paginates a single "For Me" row in pages of 20 items. */
export function useForMeRow(key: string | undefined): UseForMeRowReturn {
  const [row, setRow] = useState<ForMeRow | null>(null);
  const [items, setItems] = useState<DiscoveryItem[]>([]);
  const [isLoading, setIsLoading] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);

  const mountedRef = useRef(true);
  const activeKeyRef = useRef<string | undefined>(key);
  activeKeyRef.current = key;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (!key) {
      setRow(null);
      setItems([]);
      setError(null);
      setIsLoading(false);
      return;
    }

    let cancelled = false;
    setRow(null);
    setItems([]);
    setError(null);
    setIsLoading(true);

    void getForMeRow(key, 0, ROW_PAGE_SIZE)
      .then((page) => {
        if (cancelled || !mountedRef.current || activeKeyRef.current !== key) return;
        setRow({
          key: page.key,
          title: page.title,
          kind: page.kind,
          total: page.total,
          items: page.items,
        });
        setItems(page.items);
      })
      .catch((err: unknown) => {
        if (cancelled || !mountedRef.current || activeKeyRef.current !== key) return;
        const msg = err instanceof Error ? err.message : 'Failed to load row';
        setError(msg);
      })
      .finally(() => {
        if (!cancelled && mountedRef.current && activeKeyRef.current === key) {
          setIsLoading(false);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [key]);

  const total = row?.total ?? 0;
  const hasMore = row !== null && items.length < total;

  const loadMore = useCallback(async () => {
    if (!key || isLoading || !hasMore) return;
    setIsLoading(true);
    setError(null);
    try {
      const page = await getForMeRow(key, items.length, ROW_PAGE_SIZE);
      if (!mountedRef.current || activeKeyRef.current !== key) return;
      setItems((prev) => {
        const next = [...prev, ...page.items];
        setRow({
          key: page.key,
          title: page.title,
          kind: page.kind,
          total: page.total,
          items: next,
        });
        return next;
      });
    } catch (err: unknown) {
      if (!mountedRef.current || activeKeyRef.current !== key) return;
      const msg = err instanceof Error ? err.message : 'Failed to load more items';
      setError(msg);
    } finally {
      if (mountedRef.current && activeKeyRef.current === key) {
        setIsLoading(false);
      }
    }
  }, [key, isLoading, hasMore, items.length]);

  return { row, items, isLoading, error, hasMore, loadMore };
}
