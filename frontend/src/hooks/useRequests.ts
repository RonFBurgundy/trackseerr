import { useState, useEffect, useCallback, useMemo } from 'react';
import type { RequestItem, UserQuota } from '@/types/models';
import type { Schema } from '@/types/apiSchema';
import {
  getRequests,
  getRequestsIndex,
  getRequestSources,
  getUserQuota,
  createRequest as apiCreateRequest,
  approveRequest as apiApproveRequest,
  bulkApproveRequests as apiBulkApproveRequests,
  rejectRequest as apiRejectRequest,
  bulkRejectRequests as apiBulkRejectRequests,
  deleteRequest as apiDeleteRequest,
  retryRequest as apiRetryRequest,
} from '@/services/requestService';
import { useVirtualPagedList, type FetchPage, type ListKey, type VirtualPagedList } from './useVirtualPagedList';
import { useGroupIndex, type UseGroupIndexReturn } from './useGroupIndex';
import { usePolling } from '@/hooks/usePolling';
import { ApiError } from '@/services/apiClient';

export type RequestFilter = 'all' | 'pending' | 'approved' | 'fulfilled' | 'rejected';

/** What a single-item request needs; a DiscoveryItem satisfies it. */
export interface RequestableItem {
  id?: string;
  title: string;
  artist: string;
  album?: string;
  cover_url?: string;
  type?: string;
  preview_url?: string;
  release_date?: string;
  /** Admin album requests only: add as "Getting it myself" without searching. */
  collecting?: boolean;
}

const LOCAL_ID_PREFIXES = ['library:', 'lastfm:', 'listenbrainz:'] as const;

/** Strips local/non-provider IDs so they are not sent as `foreign_id` to the backend. */
export function toRequestForeignId(id: string | null | undefined): string | undefined {
  if (!id) return undefined;
  if (LOCAL_ID_PREFIXES.some((prefix) => id.startsWith(prefix))) return undefined;
  return id;
}

export interface UseRequestsOptions {
  /** Called with the affected request id and `foreign_id` when a request is rejected or deleted. */
  onCleared?: (requestId: string, foreignId: string | null) => void;
}

export interface UseRequestsReturn {
  list: VirtualPagedList<RequestItem>;
  requests: RequestItem[];
  index: UseGroupIndexReturn;
  quota: UserQuota | null;
  filter: RequestFilter;
  source: string;
  sources: Schema<'RequestSourceCount'>[];
  isLoading: boolean;
  error: string | null;
  total: number;
  setFilter: (filter: RequestFilter) => void;
  setSource: (source: string) => void;
  submitRequest: (item: RequestableItem) => Promise<RequestItem | null>;
  approve: (id: string) => Promise<void>;
  approveAll: () => Promise<Schema<'BulkApproveResult'>>;
  approveSelected: (ids: string[]) => Promise<Schema<'BulkApproveResult'>>;
  rejectSelected: (ids: string[]) => Promise<Schema<'BulkRejectResult'>>;
  reject: (id: string, reason?: string) => Promise<string | null>;
  remove: (id: string) => Promise<string | null>;
  retry: (id: string) => Promise<Schema<'RetryResult'>>;
  refresh: () => Promise<void>;
}

const getKey = (item: RequestItem): ListKey => item.id;

/** `enabled` must stay false until the user is signed in: every request route needs a session. */
export function useRequests(enabled: boolean = true, options?: UseRequestsOptions): UseRequestsReturn {
  const onCleared = options?.onCleared;
  const [quota, setQuota] = useState<UserQuota | null>(null);
  const [filter, setFilter] = useState<RequestFilter>('all');
  const [source, setSource] = useState<string>('all');
  const [sources, setSources] = useState<Schema<'RequestSourceCount'>[]>([]);
  const [actionError, setActionError] = useState<string | null>(null);

  const fetchPage = useCallback<FetchPage<RequestItem>>(
    async (req) => {
      const res = await getRequests(
        {
          status: req.filters.status as string | undefined,
          source: req.filters.source as string | undefined,
          page: req.page,
          pageSize: req.pageSize,
        },
        req.signal
      );
      return {
        items: res.requests || [],
        total: res.total ?? res.count ?? 0,
      };
    },
    []
  );

  const filters = useMemo<Record<string, string>>(() => {
    const f: Record<string, string> = {};
    if (filter && filter !== 'all') f.status = filter;
    if (source && source !== 'all') f.source = source;
    return f;
  }, [filter, source]);

  const list = useVirtualPagedList<RequestItem>(fetchPage, {
    sortKey: 'created_at',
    sortDir: 'desc',
    filters,
    getKey,
    enabled,
  });

  const index = useGroupIndex(getRequestsIndex, {
    sortKey: 'created_at',
    sortDir: 'desc',
    filters,
    total: list.total,
    enabled,
  });

  const loadSources = useCallback(async (signal?: AbortSignal) => {
    try {
      const res = await getRequestSources(signal);
      setSources(res.sources || []);
    } catch {
      // Background count fetch failure shouldn't crash the list
    }
  }, []);

  const loadQuota = useCallback(async () => {
    try {
      const quotaData = await getUserQuota();
      if (quotaData) setQuota(quotaData);
    } catch {
      // Ignore quota fetch error for unauthenticated/exempt
    }
  }, []);

  const refresh = useCallback(async () => {
    setActionError(null);
    const pList = list.total === 0 ? (list.reload(), Promise.resolve()) : list.refresh();
    await Promise.all([
      pList,
      loadSources(),
      loadQuota(),
    ]);
  }, [list, loadSources, loadQuota]);

  useEffect(() => {
    if (!enabled) return;
    void loadSources();
    void loadQuota();
  }, [enabled, loadSources, loadQuota]);

  const loadedItems = useMemo(() => list.getLoadedItems(), [list]);
  const hasActiveRequests = useMemo(
    () =>
      loadedItems.some(
        (r) =>
          r.status === 'approved' ||
          r.status === 'processing' ||
          Boolean(r.status_reason)
      ),
    [loadedItems]
  );

  usePolling(
    () => {
      void list.refresh();
    },
    15_000,
    enabled && hasActiveRequests
  );

  const submitRequest = useCallback(
    async (item: RequestableItem): Promise<RequestItem | null> => {
      setActionError(null);
      try {
        const created = await apiCreateRequest({
          title: item.title,
          artist: item.artist,
          album: item.album,
          cover_url: item.cover_url,
          item_type: item.type === 'track' ? 'track' : 'album',
          foreign_id: toRequestForeignId(item.id),
          preview_url: item.preview_url,
          release_date: item.release_date,
          ...(item.collecting ? { collecting: true } : {}),
        });
        await refresh();
        return created;
      } catch (err: unknown) {
        if (
          err instanceof ApiError &&
          err.status === 409 &&
          err.message.includes('already submitted an active request')
        ) {
          await refresh();
          return null;
        }
        const msg = err instanceof Error ? err.message : 'Failed to submit request';
        setActionError(msg);
        throw err;
      }
    },
    [refresh]
  );

  const approve = useCallback(
    async (id: string) => {
      setActionError(null);
      try {
        await apiApproveRequest(id);
        if (filter === 'pending') {
          list.removeItems(new Set([id]));
        } else {
          await list.refresh();
        }
        await Promise.all([loadSources(), loadQuota()]);
      } catch (err: unknown) {
        const msg = err instanceof Error ? err.message : 'Failed to approve request';
        setActionError(msg);
        throw err;
      }
    },
    [filter, list, loadSources, loadQuota]
  );

  const approveAll = useCallback(async () => {
    setActionError(null);
    try {
      const result = await apiBulkApproveRequests({
        source: source && source !== 'all' ? source : undefined,
      });
      list.reload();
      await Promise.all([loadSources(), loadQuota()]);
      return result;
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : 'Failed to approve requests';
      setActionError(msg);
      throw err;
    }
  }, [source, list, loadSources, loadQuota]);

  const approveSelected = useCallback(
    async (ids: string[]) => {
      setActionError(null);
      try {
        const result = await apiBulkApproveRequests({ ids });
        list.reload();
        await Promise.all([loadSources(), loadQuota()]);
        return result;
      } catch (err: unknown) {
        const msg = err instanceof Error ? err.message : 'Failed to approve requests';
        setActionError(msg);
        throw err;
      }
    },
    [list, loadSources, loadQuota]
  );

  const rejectSelected = useCallback(
    async (ids: string[]) => {
      setActionError(null);
      try {
        const beforeById = new Map(list.getLoadedItems().map((r) => [r.id, r]));
        const result = await apiBulkRejectRequests(ids);
        for (const id of ids) {
          onCleared?.(id, beforeById.get(id)?.foreign_id ?? null);
        }
        list.reload();
        await Promise.all([loadSources(), loadQuota()]);
        return result;
      } catch (err: unknown) {
        const msg = err instanceof Error ? err.message : 'Failed to reject requests';
        setActionError(msg);
        throw err;
      }
    },
    [list, loadSources, loadQuota, onCleared]
  );

  const reject = useCallback(
    async (id: string, reason?: string): Promise<string | null> => {
      setActionError(null);
      try {
        const before = list.getLoadedItems().find((r) => r.id === id);
        const updated = await apiRejectRequest(id, reason);
        const foreignId = updated.foreign_id ?? before?.foreign_id ?? null;
        onCleared?.(id, foreignId);
        if (filter === 'pending') {
          list.removeItems(new Set([id]));
        } else {
          await list.refresh();
        }
        await Promise.all([loadSources(), loadQuota()]);
        return foreignId;
      } catch (err: unknown) {
        const msg = err instanceof Error ? err.message : 'Failed to reject request';
        setActionError(msg);
        throw err;
      }
    },
    [filter, list, loadSources, loadQuota, onCleared]
  );

  const remove = useCallback(
    async (id: string): Promise<string | null> => {
      setActionError(null);
      try {
        const before = list.getLoadedItems().find((r) => r.id === id);
        const foreignId = before?.foreign_id ?? null;
        await apiDeleteRequest(id);
        onCleared?.(id, foreignId);
        list.removeItems(new Set([id]));
        await Promise.all([loadSources(), loadQuota()]);
        return foreignId;
      } catch (err: unknown) {
        const msg = err instanceof Error ? err.message : 'Failed to delete request';
        setActionError(msg);
        throw err;
      }
    },
    [list, loadSources, loadQuota, onCleared]
  );

  const retry = useCallback(
    async (id: string) => {
      setActionError(null);
      try {
        return await apiRetryRequest(id);
      } finally {
        await Promise.all([list.refresh(), loadSources()]);
      }
    },
    [list, loadSources]
  );

  return {
    list,
    requests: loadedItems,
    index,
    quota,
    filter,
    source,
    sources,
    isLoading: list.loading,
    error: actionError || list.error,
    total: list.total,
    setFilter,
    setSource,
    submitRequest,
    approve,
    approveAll,
    approveSelected,
    rejectSelected,
    reject,
    remove,
    retry,
    refresh,
  };
}
