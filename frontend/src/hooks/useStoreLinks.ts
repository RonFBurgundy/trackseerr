import { useEffect, useRef, useState } from 'react';
import { getStoreLinks, type GetStoreLinksParams } from '@/services/storeLinksService';
import type { StoreLinkItem } from '@/types/models';

export interface UseStoreLinksReturn {
  links: StoreLinkItem[];
  loading: boolean;
}

/**
 * Fetches ranked store links once per distinct params while `enabled`.
 * Errors fall back to an empty list with a console warning (no toast).
 */
export function useStoreLinks(params: GetStoreLinksParams, enabled: boolean): UseStoreLinksReturn {
  const releaseGroupMbid = params.releaseGroupMbid ?? null;
  const artistMbid = params.artistMbid ?? null;
  const artist = params.artist ?? null;
  const album = params.album ?? null;

  const [links, setLinks] = useState<StoreLinkItem[]>([]);
  const [loading, setLoading] = useState<boolean>(false);
  const cacheRef = useRef<Map<string, StoreLinkItem[]>>(new Map());

  useEffect(() => {
    if (!enabled || (!releaseGroupMbid && !artistMbid && !artist && !album)) {
      setLinks([]);
      setLoading(false);
      return undefined;
    }

    const cacheKey = JSON.stringify([releaseGroupMbid, artistMbid, artist, album]);
    const cached = cacheRef.current.get(cacheKey);
    if (cached) {
      setLinks(cached);
      setLoading(false);
      return undefined;
    }

    let cancelled = false;
    setLinks([]);
    setLoading(true);

    getStoreLinks({ releaseGroupMbid, artistMbid, artist, album })
      .then((res) => {
        if (cancelled) return;
        cacheRef.current.set(cacheKey, res);
        setLinks(res);
        setLoading(false);
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        console.warn('Failed to load store links:', err);
        setLinks([]);
        setLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [enabled, releaseGroupMbid, artistMbid, artist, album]);

  return { links, loading };
}
