import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { ListQuery, ListSortDir, PagedResponse } from '@/types/activity';
import { errorMessage } from '@/services/apiClient';

export type ListKey = string | number;

export interface FetchPageRequest {
  /** 1-based page number. */
  page: number;
  pageSize: number;
  sortKey: string;
  sortDir: ListSortDir;
  filters: Readonly<Record<string, string | readonly string[]>>;
  signal: AbortSignal;
}

export interface FetchPageResult<T> {
  items: T[];
  total: number;
  /** Server-reported data source (`native` | `lidarr`), when the endpoint provides it. */
  mode?: string | null;
}

export type FetchPage<T> = (req: FetchPageRequest) => Promise<FetchPageResult<T>>;

export interface FetchLiteRequest {
  sortKey: string;
  sortDir: ListSortDir;
  filters: Readonly<Record<string, string | readonly string[]>>;
}

export interface LiteRow {
  id: string;
  title: string;
  subtitle: string;
}

export interface LiteResult {
  total: number;
  capped: boolean;
  rows: ReadonlyArray<readonly string[]>;
}

export type FetchLite = (req: FetchLiteRequest, signal?: AbortSignal) => Promise<LiteResult>;

export interface UseVirtualPagedListOptions<T> {
  pageSize?: number;
  sortKey: string;
  sortDir: ListSortDir;
  filters?: Readonly<Record<string, string | readonly string[]>>;
  /** Stable identity per item; used for tombstones and to keep unchanged row objects across refreshes. */
  getKey: (item: T) => ListKey;
  /** When false nothing is fetched (e.g. non-admin). Default true. */
  enabled?: boolean;
  /** Pages kept in the sparse cache (LRU); pages in the visible range are never evicted. Default 20. */
  maxCachedPages?: number;
  /**
   * Optional key for persisting the loaded page + lite cache across unmounts and sort/filter switches.
   * Keeps up to 6 recent queries per `persistKey` for 10 minutes; switching back seeds rows immediately
   * and silently revalidates in the background.
   */
  persistKey?: string;
  /** Optional lite-row endpoint requested in parallel with page 1 on every reset. */
  fetchLite?: FetchLite;
  /**
   * Max total rows to fill completely in the background after page 1 lands.
   * Lists larger than `fillAll` keep LRU eviction plus a 4-page prefetch window around the visible range.
   */
  fillAll?: number;
}

export type ScrollToIndexFn = (index: number) => void;

export interface VirtualPagedList<T> {
  /** Known total (after tombstones). 0 until the first page or lite payload arrives. */
  total: number;
  /** True while a user-driven page request (initial load, scroll into an unloaded range) is in flight. */
  loading: boolean;
  /** Last failed load. Rows whose page failed stay placeholders until `retry` or `reload`. */
  error: string | null;
  mode: string | null;
  /** Bumps on every cache change; consumers re-read `getItem` / `getLite` when it changes. */
  version: number;
  /** Bumps whenever the list is reset (sort/filter/pageSize/enabled change, `reload`); views scroll back to the top. */
  generation: number;
  /** The loaded item at `index`, or `undefined` for a placeholder. */
  getItem: (index: number) => T | undefined;
  /** Compact `{ id, title, subtitle }` row at `index` from `fetchLite`, or `undefined` if unavailable. */
  getLite: (index: number) => LiteRow | undefined;
  /** All currently loaded items in index order (selection over loaded rows). */
  getLoadedItems: () => T[];
  /** Declares the visible (+overscan) index range; fetches the missing pages (deduped, abortable, debounced while scrubbing). */
  ensureRange: (startIndex: number, endIndex: number) => void;
  /** Jumps to an absolute item index through the view bound with `bindScroller`. */
  scrollToOffset: (index: number) => void;
  /** Called by the view that owns the virtualizer so `scrollToOffset` can reach it. Returns an unbind function. */
  bindScroller: (fn: ScrollToIndexFn) => () => void;
  /** Silently re-fetches the visible pages in place (polling). Never shows placeholders or flicker. */
  refresh: () => Promise<void>;
  /** Optimistically hides items by key, then re-fetches the visible pages so later rows do not skip. */
  removeItems: (keys: ReadonlySet<ListKey>) => void;
  /** Discards everything and reloads from page 1. */
  reload: () => void;
  /** Re-requests pages that failed, for the current range. */
  retry: () => void;
}

const DEFAULT_PAGE_SIZE = 50;
const DEFAULT_MAX_CACHED_PAGES = 20;
/** Debounce for requesting newly visible pages, so dragging a scrubber does not fetch every page it crosses. */
const RANGE_DEBOUNCE_MS = 70;
const MAX_FILL_CONCURRENCY = 3;
const LARGE_LIST_PREFETCH_PAGES = 4;
const PERSIST_MAX_QUERIES_PER_KEY = 6;
const PERSIST_MAX_TOTAL_ENTRIES = 24;
const PERSIST_TTL_MS = 10 * 60_000;

/** How long a removed key stays hidden from page results, covering the server finishing the delete. */
export const TOMBSTONE_TTL_MS = 30_000;

function isAbort(err: unknown): boolean {
  return err instanceof DOMException && err.name === 'AbortError';
}

/** Drops expired tombstones in place and returns the keys that are still hidden. */
export function liveTombstones(tombstones: Map<ListKey, number>, now: number): ReadonlySet<ListKey> {
  for (const [key, expiresAt] of tombstones) {
    if (expiresAt <= now) tombstones.delete(key);
  }
  return new Set(tombstones.keys());
}

/** Keeps the previous object for rows whose content is unchanged so memoized rows do not re-render. */
export function reuseUnchanged<T>(prev: readonly T[], next: readonly T[], getKey: (item: T) => ListKey): T[] {
  const prevByKey = new Map<ListKey, T>(prev.map((p) => [getKey(p), p]));
  return next.map((n) => {
    const old = prevByKey.get(getKey(n));
    return old !== undefined && JSON.stringify(old) === JSON.stringify(n) ? old : n;
  });
}

interface CachedPage<T> {
  items: T[];
}

type RequestKind = 'user' | 'refresh' | 'fill' | 'prefetch';

interface InFlight {
  controller: AbortController;
  token: number;
  silent: boolean;
  kind: RequestKind;
}

interface PersistedEntry {
  persistKey: string;
  queryKey: string;
  pages: Map<string, CachedPage<unknown>>;
  liteRows: LiteRow[];
  total: number;
  mode: string | null;
  storedAt: number;
}

const persistStore = new Map<string, PersistedEntry>();

function persistEntryKey(persistKey: string, queryKey: string): string {
  return `${persistKey}::${queryKey}`;
}

function readPersistedEntry<T>(
  persistKey: string,
  expectedQueryKey: string
): { pages: Map<string, CachedPage<T>>; liteRows: LiteRow[]; total: number; mode: string | null } | null {
  const fullKey = persistEntryKey(persistKey, expectedQueryKey);
  const entry = persistStore.get(fullKey);
  if (!entry) return null;
  if (Date.now() - entry.storedAt >= PERSIST_TTL_MS) {
    persistStore.delete(fullKey);
    return null;
  }
  // Touch LRU recency.
  persistStore.delete(fullKey);
  persistStore.set(fullKey, entry);
  return {
    pages: new Map(entry.pages) as Map<string, CachedPage<T>>,
    liteRows: entry.liteRows.slice(),
    total: entry.total,
    mode: entry.mode,
  };
}

function writePersistedEntry(persistKey: string, entry: PersistedEntry): void {
  const fullKey = persistEntryKey(persistKey, entry.queryKey);
  persistStore.delete(fullKey);
  persistStore.set(fullKey, entry);

  // Enforce max 6 cached queries per persistKey (evicting oldest for that persistKey).
  let countForKey = 0;
  for (const existing of persistStore.values()) {
    if (existing.persistKey === persistKey) countForKey += 1;
  }
  if (countForKey > PERSIST_MAX_QUERIES_PER_KEY) {
    for (const [k, existing] of persistStore) {
      if (existing.persistKey !== persistKey) continue;
      persistStore.delete(k);
      countForKey -= 1;
      if (countForKey <= PERSIST_MAX_QUERIES_PER_KEY) break;
    }
  }

  while (persistStore.size > PERSIST_MAX_TOTAL_ENTRIES) {
    const oldest = persistStore.keys().next().value;
    if (oldest === undefined) break;
    persistStore.delete(oldest);
  }
}

function clearPersistedEntries(persistKey: string): void {
  for (const [k, existing] of persistStore) {
    if (existing.persistKey === persistKey) persistStore.delete(k);
  }
}

/**
 * Virtualized, sparsely paged list with a known total.
 *
 * Pages are fetched on demand for the range the view reports through `ensureRange`; unloaded indexes read as
 * `undefined` (placeholders). When `fetchLite` is provided, compact `[id, title, subtitle]` rows load in parallel
 * with page 1 so scrubbing never shows blank text. When `fillAll` is set and `total <= fillAll`, remaining pages
 * fill silently in the background (nearest to the visible range first, max 3 in flight, yielding to user requests).
 * A generation counter discards responses from before a sort/filter reset, and a per-page token discards superseded
 * requests of the same page.
 */
export function useVirtualPagedList<T>(
  fetchPage: FetchPage<T>,
  options: UseVirtualPagedListOptions<T>
): VirtualPagedList<T> {
  const {
    pageSize = DEFAULT_PAGE_SIZE,
    sortKey,
    sortDir,
    filters,
    getKey,
    enabled = true,
    maxCachedPages = DEFAULT_MAX_CACHED_PAGES,
    persistKey,
    fetchLite,
    fillAll,
  } = options;

  const [total, setTotal] = useState<number>(0);
  const [loading, setLoading] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const [mode, setMode] = useState<string | null>(null);
  const [version, setVersion] = useState<number>(0);
  const [generation, setGeneration] = useState<number>(0);
  const [resetNonce, setResetNonce] = useState<number>(0);

  // Latest callbacks/params live in refs so a new closure identity never resets the list.
  const fetchRef = useRef<FetchPage<T>>(fetchPage);
  const fetchLiteRef = useRef<FetchLite | undefined>(fetchLite);
  const getKeyRef = useRef<(item: T) => ListKey>(getKey);
  fetchRef.current = fetchPage;
  fetchLiteRef.current = fetchLite;
  getKeyRef.current = getKey;

  const filtersJson = JSON.stringify(filters ?? {});
  const paramsRef = useRef({ pageSize, sortKey, sortDir, filtersJson, maxCachedPages, fillAll });
  paramsRef.current = { pageSize, sortKey, sortDir, filtersJson, maxCachedPages, fillAll };

  /** Cache key includes the query so a page can never be read under a different sort/filter. */
  const cacheRef = useRef<Map<string, CachedPage<T>>>(new Map());
  const liteRowsRef = useRef<LiteRow[]>([]);
  const liteAbortRef = useRef<AbortController | null>(null);
  const inflightRef = useRef<Map<number, InFlight>>(new Map());
  const failedRef = useRef<Set<number>>(new Set());
  const fillFailedRef = useRef<Set<number>>(new Set());
  const tombstonesRef = useRef<Map<ListKey, number>>(new Map());
  const totalRef = useRef<number>(0);
  const modeRef = useRef<string | null>(null);
  const generationRef = useRef<number>(0);
  const tokenRef = useRef<number>(0);
  const page0LandedRef = useRef<boolean>(false);
  const rangeRef = useRef<{ start: number; end: number } | null>(null);
  const rangeTimerRef = useRef<number | null>(null);
  const userPendingRef = useRef<number>(0);
  const scrollerRef = useRef<ScrollToIndexFn | null>(null);
  const enabledRef = useRef<boolean>(enabled);
  enabledRef.current = enabled;
  const persistKeyRef = useRef<string | undefined>(persistKey);
  persistKeyRef.current = persistKey;
  const scheduleFillRef = useRef<() => void>(() => {});

  const queryKey = useCallback((): string => {
    const p = paramsRef.current;
    return `${p.sortKey}|${p.sortDir}|${p.filtersJson}|${p.pageSize}`;
  }, []);
  const pageCacheKey = useCallback((page: number): string => `${queryKey()}|${page}`, [queryKey]);

  const bump = useCallback((): void => setVersion((v) => v + 1), []);

  const syncPersistStore = useCallback((): void => {
    const pk = persistKeyRef.current;
    if (!pk) return;
    writePersistedEntry(pk, {
      persistKey: pk,
      queryKey: queryKey(),
      pages: new Map(cacheRef.current),
      liteRows: liteRowsRef.current.slice(),
      total: totalRef.current,
      mode: modeRef.current,
      storedAt: Date.now(),
    });
  }, [queryKey]);

  const visiblePages = useCallback((): Set<number> => {
    const pages = new Set<number>();
    const range = rangeRef.current;
    if (!range) return pages;
    const ps = paramsRef.current.pageSize;
    for (let p = Math.floor(range.start / ps); p <= Math.floor(range.end / ps); p += 1) pages.add(p);
    return pages;
  }, []);

  const evictLru = useCallback((): void => {
    const cache = cacheRef.current;
    const p = paramsRef.current;
    const isFillingAll =
      p.fillAll !== undefined && p.fillAll > 0 && totalRef.current > 0 && totalRef.current <= p.fillAll;
    const max = isFillingAll
      ? Math.max(p.maxCachedPages, Math.ceil(totalRef.current / p.pageSize))
      : p.maxCachedPages;
    if (cache.size <= max) return;
    const keepPages = visiblePages();
    for (const key of cache.keys()) {
      if (cache.size <= max) break;
      const page = Number(key.slice(key.lastIndexOf('|') + 1));
      if (keepPages.has(page)) continue;
      cache.delete(key);
    }
  }, [visiblePages]);

  const setLoadingFlag = useCallback((): void => {
    setLoading(userPendingRef.current > 0);
  }, []);

  /** Drops every cached page except `keep` (alignment is no longer trustworthy after the total moved). */
  const dropOtherPages = useCallback((keep: ReadonlySet<number>): void => {
    const cache = cacheRef.current;
    for (const key of Array.from(cache.keys())) {
      const page = Number(key.slice(key.lastIndexOf('|') + 1));
      if (!keep.has(page)) cache.delete(key);
    }
  }, []);

  /** Requests compact lite rows in parallel with page 1. Failures are ignored silently. */
  const requestLite = useCallback(async (): Promise<void> => {
    if (!enabledRef.current || !fetchLiteRef.current) return;
    if (liteAbortRef.current) {
      liteAbortRef.current.abort();
      liteAbortRef.current = null;
    }
    const generationAtStart = generationRef.current;
    const controller = new AbortController();
    liteAbortRef.current = controller;
    const p = paramsRef.current;
    try {
      const res = await fetchLiteRef.current(
        {
          sortKey: p.sortKey,
          sortDir: p.sortDir,
          filters: JSON.parse(p.filtersJson) as Record<string, string | readonly string[]>,
        },
        controller.signal
      );
      if (generationAtStart !== generationRef.current) return;

      const hidden = liveTombstones(tombstonesRef.current, Date.now());
      const hiddenStrings = hidden.size > 0 ? new Set(Array.from(hidden, String)) : null;
      const rows: LiteRow[] = [];
      for (const raw of res.rows) {
        const id = raw[0] ?? '';
        if (hiddenStrings?.has(id)) continue;
        rows.push({
          id,
          title: raw[1] ?? '',
          subtitle: raw[2] ?? '',
        });
      }
      const hiddenCount = res.rows.length - rows.length;
      const liteTotal = Math.max(0, res.total - hiddenCount);

      liteRowsRef.current = rows;
      if (totalRef.current === 0 && liteTotal > 0) {
        totalRef.current = liteTotal;
        setTotal(liteTotal);
      }
      bump();
      syncPersistStore();
    } catch (err: unknown) {
      if (isAbort(err) || generationAtStart !== generationRef.current) return;
      // Lite rows are a progressive enhancement; never block or error the list if unavailable (e.g. Lidarr mode).
    } finally {
      if (liteAbortRef.current === controller) liteAbortRef.current = null;
    }
  }, [bump, syncPersistStore]);

  /**
   * Requests one page. `silent` requests (refresh, fill, prefetch, post-removal) never raise the loading flag or
   * the error. A non-forced request for a page already in flight is deduped; a forced one supersedes it.
   */
  const requestPage = useCallback(
    async (page: number, silent: boolean, force: boolean, kind: RequestKind = silent ? 'refresh' : 'user'): Promise<void> => {
      if (!enabledRef.current) return;
      const existing = inflightRef.current.get(page);
      if (existing && !force) return;
      if (existing) existing.controller.abort();
      const generationAtStart = generationRef.current;
      const controller = new AbortController();
      tokenRef.current += 1;
      const token = tokenRef.current;
      inflightRef.current.set(page, { controller, token, silent, kind });
      if (!silent) {
        userPendingRef.current += 1;
        setLoadingFlag();
        setError(null);
      }
      const p = paramsRef.current;
      const cacheKey = pageCacheKey(page);
      try {
        const res = await fetchRef.current({
          page: page + 1,
          pageSize: p.pageSize,
          sortKey: p.sortKey,
          sortDir: p.sortDir,
          filters: JSON.parse(p.filtersJson) as Record<string, string | readonly string[]>,
          signal: controller.signal,
        });
        if (generationAtStart !== generationRef.current) return;
        const current = inflightRef.current.get(page);
        if (!current || current.token !== token) return;

        if (page === 0) page0LandedRef.current = true;

        const hidden = liveTombstones(tombstonesRef.current, Date.now());
        const keyOf = getKeyRef.current;
        const visible = res.items.filter((item) => !hidden.has(keyOf(item)));
        const hiddenCount = res.items.length - visible.length;
        const newTotal = Math.max(0, res.total - hiddenCount);

        failedRef.current.delete(page);
        fillFailedRef.current.delete(page);
        const prevPage = cacheRef.current.get(cacheKey);
        cacheRef.current.delete(cacheKey);
        cacheRef.current.set(cacheKey, {
          items: prevPage ? reuseUnchanged(prevPage.items, visible, keyOf) : visible,
        });

        const totalMoved = newTotal !== totalRef.current;
        if (totalMoved) {
          const wasKnown = totalRef.current > 0;
          totalRef.current = newTotal;
          setTotal(newTotal);
          if (wasKnown) {
            // Rows were inserted or deleted somewhere: every other cached page may be misaligned. Abort any
            // background fill/prefetch for old offsets, re-fetch visible pages in place, and drop the rest.
            for (const [inFlightPage, f] of inflightRef.current) {
              if (inFlightPage !== page && (f.kind === 'fill' || f.kind === 'prefetch')) {
                f.controller.abort();
                inflightRef.current.delete(inFlightPage);
              }
            }
            fillFailedRef.current.clear();
            const vis = visiblePages();
            const keep = new Set<number>([page]);
            dropOtherPages(keep);
            for (const vp of vis) {
              if (vp !== page && vp * p.pageSize < newTotal) void requestPage(vp, true, true, 'refresh');
            }
          }
        }
        if (res.mode !== undefined) {
          const nextMode = res.mode ?? null;
          modeRef.current = nextMode;
          setMode(nextMode);
        }
        evictLru();
        bump();
        syncPersistStore();
      } catch (err: unknown) {
        if (isAbort(err) || generationAtStart !== generationRef.current) return;
        const current = inflightRef.current.get(page);
        if (!current || current.token !== token) return;
        if (kind === 'fill' || kind === 'prefetch') {
          fillFailedRef.current.add(page);
        } else if (!silent) {
          failedRef.current.add(page);
          setError(errorMessage(err, 'Failed to load list'));
        }
      } finally {
        const current = inflightRef.current.get(page);
        if (current && current.token === token) inflightRef.current.delete(page);
        if (!silent && generationAtStart === generationRef.current) {
          userPendingRef.current = Math.max(0, userPendingRef.current - 1);
          setLoadingFlag();
        }
        if (generationAtStart === generationRef.current && page0LandedRef.current) {
          scheduleFillRef.current();
        }
      }
    },
    [bump, dropOtherPages, evictLru, pageCacheKey, setLoadingFlag, syncPersistStore, visiblePages]
  );

  /**
   * Background fill scheduler: once page 1 has landed and `total <= fillAll`, fetches every remaining page
   * silently, at most 3 in flight, nearest to the visible range first, yielding whenever a user-driven
   * `ensureRange` request is in flight.
   */
  const scheduleFill = useCallback((): void => {
    if (!enabledRef.current || !page0LandedRef.current) return;
    const p = paramsRef.current;
    if (p.fillAll === undefined || p.fillAll <= 0) return;
    const totalNow = totalRef.current;
    if (totalNow <= 0 || totalNow > p.fillAll) return;
    if (userPendingRef.current > 0) return;

    let fillInFlight = 0;
    for (const f of inflightRef.current.values()) {
      if (f.kind === 'fill') fillInFlight += 1;
    }
    if (fillInFlight >= MAX_FILL_CONCURRENCY) return;

    const ps = p.pageSize;
    const pageCount = Math.ceil(totalNow / ps);
    const range = rangeRef.current;
    const visCenterPage = range ? Math.floor((range.start + range.end) / 2 / ps) : 0;

    const missing: number[] = [];
    for (let page = 0; page < pageCount; page += 1) {
      if (
        cacheRef.current.has(pageCacheKey(page)) ||
        inflightRef.current.has(page) ||
        failedRef.current.has(page) ||
        fillFailedRef.current.has(page)
      ) {
        continue;
      }
      missing.push(page);
    }
    if (missing.length === 0) return;

    missing.sort((a, b) => Math.abs(a - visCenterPage) - Math.abs(b - visCenterPage) || a - b);

    const slots = MAX_FILL_CONCURRENCY - fillInFlight;
    for (let i = 0; i < slots && i < missing.length; i += 1) {
      void requestPage(missing[i], true, false, 'fill');
    }
  }, [pageCacheKey, requestPage]);

  scheduleFillRef.current = scheduleFill;

  // Reset + first page (+ parallel lite request) on sort/filter/pageSize/persistKey change, enable toggle, or reload().
  useEffect(() => {
    generationRef.current += 1;
    for (const f of inflightRef.current.values()) f.controller.abort();
    inflightRef.current.clear();
    if (liteAbortRef.current) {
      liteAbortRef.current.abort();
      liteAbortRef.current = null;
    }
    failedRef.current.clear();
    fillFailedRef.current.clear();
    cacheRef.current.clear();
    liteRowsRef.current = [];
    page0LandedRef.current = false;
    userPendingRef.current = 0;
    rangeRef.current = null;
    if (rangeTimerRef.current !== null) {
      window.clearTimeout(rangeTimerRef.current);
      rangeTimerRef.current = null;
    }

    const persisted = enabled && persistKey ? readPersistedEntry<T>(persistKey, queryKey()) : null;
    if (persisted) {
      cacheRef.current = persisted.pages;
      liteRowsRef.current = persisted.liteRows;
      totalRef.current = persisted.total;
      modeRef.current = persisted.mode;
      setTotal(persisted.total);
      setMode(persisted.mode);
      setError(null);
      setLoading(false);
      setGeneration((g) => g + 1);
      bump();
      // Silently revalidate page 0 and lite rows without showing placeholders.
      void requestPage(0, true, true, 'refresh');
      if (fetchLiteRef.current) void requestLite();
    } else {
      totalRef.current = 0;
      setTotal(0);
      setError(null);
      setLoading(false);
      setGeneration((g) => g + 1);
      bump();
      if (!enabled) return undefined;
      void requestPage(0, false, true, 'user');
      if (fetchLiteRef.current) void requestLite();
    }
    return () => {
      generationRef.current += 1;
      for (const f of inflightRef.current.values()) f.controller.abort();
      inflightRef.current.clear();
      if (liteAbortRef.current) {
        liteAbortRef.current.abort();
        liteAbortRef.current = null;
      }
    };
  }, [sortKey, sortDir, filtersJson, pageSize, enabled, resetNonce, persistKey, queryKey, requestPage, requestLite, bump]);

  useEffect(
    () => () => {
      if (rangeTimerRef.current !== null) window.clearTimeout(rangeTimerRef.current);
    },
    []
  );

  const getItem = useCallback(
    (index: number): T | undefined => {
      if (index < 0 || index >= totalRef.current) return undefined;
      const ps = paramsRef.current.pageSize;
      const page = cacheRef.current.get(pageCacheKey(Math.floor(index / ps)));
      return page?.items[index % ps];
    },
    [pageCacheKey]
  );

  const getLite = useCallback((index: number): LiteRow | undefined => {
    if (index < 0 || index >= liteRowsRef.current.length) return undefined;
    return liteRowsRef.current[index];
  }, []);

  const getLoadedItems = useCallback((): T[] => {
    const pages: Array<[number, CachedPage<T>]> = [];
    for (const [key, page] of cacheRef.current) {
      pages.push([Number(key.slice(key.lastIndexOf('|') + 1)), page]);
    }
    pages.sort((a, b) => a[0] - b[0]);
    return pages.flatMap(([, page]) => page.items);
  }, []);

  const fetchMissing = useCallback(
    (start: number, end: number): void => {
      const p = paramsRef.current;
      const ps = p.pageSize;
      const totalNow = totalRef.current;
      if (totalNow <= 0) return;
      const pageCount = Math.ceil(totalNow / ps);
      const lastIndex = Math.min(end, totalNow - 1);
      const first = Math.floor(Math.max(0, start) / ps);
      const last = Math.floor(lastIndex / ps);
      const prefetchActive = p.fillAll !== undefined && p.fillAll > 0 && totalNow > p.fillAll;
      const preFirst = Math.max(0, first - LARGE_LIST_PREFETCH_PAGES);
      const preLast = Math.min(pageCount - 1, last + LARGE_LIST_PREFETCH_PAGES);

      // Abort stale in-flight requests the user has scrolled away from (scrubbing across many pages).
      for (const [page, f] of inflightRef.current) {
        if (!f.silent && (page < first - 1 || page > last + 1)) {
          // The aborted request settles through its own `finally`, which releases its loading count.
          f.controller.abort();
          inflightRef.current.delete(page);
        } else if (f.kind === 'prefetch' && (page < preFirst || page > preLast)) {
          f.controller.abort();
          inflightRef.current.delete(page);
        }
      }

      for (let page = first; page <= last; page += 1) {
        const key = pageCacheKey(page);
        const cached = cacheRef.current.get(key);
        if (cached) {
          // Touch for LRU recency.
          cacheRef.current.delete(key);
          cacheRef.current.set(key, cached);
          continue;
        }
        if (failedRef.current.has(page) || inflightRef.current.has(page)) continue;
        void requestPage(page, false, false, 'user');
      }

      if (prefetchActive) {
        // Large list (> fillAll): prefetch 4 pages on either side of the visible range, nearest first.
        for (let offset = 1; offset <= LARGE_LIST_PREFETCH_PAGES; offset += 1) {
          const candidates = [last + offset, first - offset];
          for (const page of candidates) {
            if (page < preFirst || page > preLast) continue;
            if (
              cacheRef.current.has(pageCacheKey(page)) ||
              inflightRef.current.has(page) ||
              failedRef.current.has(page) ||
              fillFailedRef.current.has(page)
            ) {
              continue;
            }
            void requestPage(page, true, false, 'prefetch');
          }
        }
      } else if (page0LandedRef.current) {
        scheduleFillRef.current();
      }
    },
    [pageCacheKey, requestPage]
  );

  const ensureRange = useCallback(
    (startIndex: number, endIndex: number): void => {
      if (!enabledRef.current) return;
      rangeRef.current = { start: Math.max(0, startIndex), end: Math.max(startIndex, endIndex) };
      const ps = paramsRef.current.pageSize;
      const first = Math.floor(rangeRef.current.start / ps);
      const last = Math.floor(Math.min(rangeRef.current.end, Math.max(0, totalRef.current - 1)) / ps);
      let missing = false;
      for (let page = first; page <= last; page += 1) {
        if (!cacheRef.current.has(pageCacheKey(page)) && !failedRef.current.has(page)) {
          missing = true;
          break;
        }
      }
      if (!missing) {
        fetchMissing(rangeRef.current.start, rangeRef.current.end);
        return;
      }
      if (rangeTimerRef.current !== null) window.clearTimeout(rangeTimerRef.current);
      rangeTimerRef.current = window.setTimeout(() => {
        rangeTimerRef.current = null;
        const range = rangeRef.current;
        if (range) fetchMissing(range.start, range.end);
      }, RANGE_DEBOUNCE_MS);
    },
    [fetchMissing, pageCacheKey]
  );

  const refresh = useCallback(async (): Promise<void> => {
    if (!enabledRef.current || totalRef.current <= 0) return;
    const vis = visiblePages();
    if (vis.size === 0) vis.add(0);
    const ps = paramsRef.current.pageSize;
    const jobs: Array<Promise<void>> = [];
    for (const page of vis) {
      if (page * ps >= totalRef.current) continue;
      // A user-driven request for the page is already fetching fresh data; do not double up.
      const existing = inflightRef.current.get(page);
      if (existing && !existing.silent) continue;
      jobs.push(requestPage(page, true, true, 'refresh'));
    }
    await Promise.all(jobs);
  }, [requestPage, visiblePages]);

  const removeItems = useCallback(
    (keys: ReadonlySet<ListKey>): void => {
      if (keys.size === 0) return;
      const expiresAt = Date.now() + TOMBSTONE_TTL_MS;
      for (const key of keys) tombstonesRef.current.set(key, expiresAt);
      if (liteRowsRef.current.length > 0) {
        const stringKeys = new Set(Array.from(keys, String));
        liteRowsRef.current = liteRowsRef.current.filter((row) => !stringKeys.has(row.id));
      }
      const keyOf = getKeyRef.current;
      let removed = 0;
      let firstAffected = Number.POSITIVE_INFINITY;
      for (const [cacheKey, page] of cacheRef.current) {
        const after = page.items.filter((item) => !keys.has(keyOf(item)));
        if (after.length !== page.items.length) {
          removed += page.items.length - after.length;
          firstAffected = Math.min(firstAffected, Number(cacheKey.slice(cacheKey.lastIndexOf('|') + 1)));
          cacheRef.current.set(cacheKey, { items: after });
        }
      }
      const nextTotal = Math.max(0, totalRef.current - removed);
      totalRef.current = nextTotal;
      setTotal(nextTotal);
      // Every row after the removed one moved up by one: pages from the first affected page onward are misaligned.
      // Visible ones stay on screen (stale) while they are re-fetched in place; the rest are dropped.
      const vis = visiblePages();
      for (const cacheKey of Array.from(cacheRef.current.keys())) {
        const page = Number(cacheKey.slice(cacheKey.lastIndexOf('|') + 1));
        if (page >= firstAffected && !vis.has(page)) cacheRef.current.delete(cacheKey);
      }
      bump();
      syncPersistStore();
      if (removed === 0) {
        // Not loaded locally, so nothing shifted visibly; just reconcile with the server.
        void refresh();
        return;
      }
      const ps = paramsRef.current.pageSize;
      for (const page of vis) {
        if (page >= firstAffected && page * ps < nextTotal) void requestPage(page, true, true, 'refresh');
      }
    },
    [bump, refresh, requestPage, syncPersistStore, visiblePages]
  );

  const reload = useCallback((): void => {
    if (persistKeyRef.current) clearPersistedEntries(persistKeyRef.current);
    setResetNonce((n) => n + 1);
  }, []);

  const retry = useCallback((): void => {
    failedRef.current.clear();
    fillFailedRef.current.clear();
    setError(null);
    if (totalRef.current === 0) {
      void requestPage(0, false, true, 'user');
      if (fetchLiteRef.current) void requestLite();
      return;
    }
    const range = rangeRef.current;
    if (range) fetchMissing(range.start, range.end);
  }, [fetchMissing, requestLite, requestPage]);

  const bindScroller = useCallback((fn: ScrollToIndexFn): (() => void) => {
    scrollerRef.current = fn;
    return () => {
      if (scrollerRef.current === fn) scrollerRef.current = null;
    };
  }, []);

  const scrollToOffset = useCallback((index: number): void => {
    const clamped = Math.max(0, Math.min(index, Math.max(0, totalRef.current - 1)));
    scrollerRef.current?.(clamped);
  }, []);

  return useMemo(
    () => ({
      total,
      loading,
      error,
      mode,
      version,
      generation,
      getItem,
      getLite,
      getLoadedItems,
      ensureRange,
      scrollToOffset,
      bindScroller,
      refresh,
      removeItems,
      reload,
      retry,
    }),
    [
      total,
      loading,
      error,
      mode,
      version,
      generation,
      getItem,
      getLite,
      getLoadedItems,
      ensureRange,
      scrollToOffset,
      bindScroller,
      refresh,
      removeItems,
      reload,
      retry,
    ]
  );
}

/** Adapts a `{mode, total, records}` list endpoint (phase 3 contract) to `FetchPage`. */
export function pagedFetcher<T>(
  endpoint: (q: ListQuery, signal?: AbortSignal) => Promise<PagedResponse<T>>
): FetchPage<T> {
  return async (req) => {
    const res = await endpoint(
      { page: req.page, pageSize: req.pageSize, sortKey: req.sortKey, sortDir: req.sortDir, filters: req.filters },
      req.signal
    );
    return { items: res.records, total: res.total, mode: res.mode };
  };
}
