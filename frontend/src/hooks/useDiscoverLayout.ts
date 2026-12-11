import { useCallback, useEffect, useRef, useState } from 'react';
import type { Schema } from '@/types/apiSchema';
import { getDiscoverLayout, saveDiscoverLayout } from '@/services/discoveryService';

export interface UseDiscoverLayoutReturn {
  rows: Schema<'DiscoverLayoutRow'>[];
  isLoading: boolean;
  error: string | null;
  load: () => Promise<void>;
  save: (rows: Schema<'DiscoverLayoutRowUpdate'>[]) => Promise<boolean>;
}

/** Loads and persists the user's Discover "For Me" row visibility and ordering. */
export function useDiscoverLayout(): UseDiscoverLayoutReturn {
  const [rows, setRows] = useState<Schema<'DiscoverLayoutRow'>[]>([]);
  const [isLoading, setIsLoading] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const load = useCallback(async (): Promise<void> => {
    setIsLoading(true);
    setError(null);
    try {
      const layout = await getDiscoverLayout();
      if (!mountedRef.current) return;
      setRows(layout.rows);
    } catch (err: unknown) {
      if (!mountedRef.current) return;
      const msg = err instanceof Error ? err.message : 'Failed to load Discover layout';
      setError(msg);
    } finally {
      if (mountedRef.current) {
        setIsLoading(false);
      }
    }
  }, []);

  const save = useCallback(async (nextRows: Schema<'DiscoverLayoutRowUpdate'>[]): Promise<boolean> => {
    setIsLoading(true);
    setError(null);
    try {
      const layout = await saveDiscoverLayout(nextRows);
      if (!mountedRef.current) return false;
      setRows(layout.rows);
      return true;
    } catch (err: unknown) {
      if (!mountedRef.current) return false;
      const msg = err instanceof Error ? err.message : 'Failed to save Discover layout';
      setError(msg);
      return false;
    } finally {
      if (mountedRef.current) {
        setIsLoading(false);
      }
    }
  }, []);

  return { rows, isLoading, error, load, save };
}
