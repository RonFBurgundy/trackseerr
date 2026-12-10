import { useState, useCallback } from 'react';
import type { DiscoveryItem } from '@/types/models';
import { search as apiSearch } from '@/services/discoveryService';

export type DiscoveryCategory = 'feed' | 'search';

export interface UseDiscoveryReturn {
  category: DiscoveryCategory;
  query: string;
  items: DiscoveryItem[];
  isLoading: boolean;
  error: string | null;
  search: (query: string) => Promise<void>;
  clearSearch: () => void;
  refresh: () => Promise<void>;
}

/** `enabled` is accepted for caller compatibility; search loads on demand. */
export function useDiscovery(_enabled: boolean = true): UseDiscoveryReturn {
  const [category, setCategory] = useState<DiscoveryCategory>('feed');
  const [query, setQuery] = useState<string>('');
  const [items, setItems] = useState<DiscoveryItem[]>([]);
  const [isLoading, setIsLoading] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);

  const loadSearch = useCallback(async (searchVal: string) => {
    setIsLoading(true);
    setError(null);
    try {
      const data = await apiSearch(searchVal);
      setItems(data);
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : 'Failed to load discovery items';
      setError(msg);
      setItems([]);
    } finally {
      setIsLoading(false);
    }
  }, []);

  const search = useCallback(async (searchQuery: string) => {
    setQuery(searchQuery);
    if (!searchQuery.trim()) {
      setCategory('feed');
      return;
    }
    setCategory('search');
    await loadSearch(searchQuery);
  }, [loadSearch]);

  const clearSearch = useCallback(() => {
    setQuery('');
    setCategory('feed');
  }, []);

  const refresh = useCallback(async () => {
    if (category === 'search' && query.trim()) {
      await loadSearch(query);
    }
  }, [category, query, loadSearch]);

  return {
    category,
    query,
    items,
    isLoading,
    error,
    search,
    clearSearch,
    refresh,
  };
}
