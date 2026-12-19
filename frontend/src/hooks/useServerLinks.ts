import { useEffect, useRef, useState } from 'react';
import { getServerLinks, type ServerLinkEntity } from '@/services/libraryService';
import type { ServerLink } from '@/types/models';

export interface UseServerLinksReturn {
  links: ServerLink[];
  loading: boolean;
  /** True once the lookup for the current item has finished (even with no links). */
  loaded: boolean;
}

/**
 * Fetches the media server links of one item once per distinct (entity, id) while `enabled`.
 * Errors fall back to an empty list with a console warning (no toast).
 */
export function useServerLinks(entity: ServerLinkEntity, id: string | null, enabled: boolean): UseServerLinksReturn {
  const [links, setLinks] = useState<ServerLink[]>([]);
  const [loading, setLoading] = useState<boolean>(false);
  const [doneKey, setDoneKey] = useState<string | null>(null);
  const cacheRef = useRef<Map<string, ServerLink[]>>(new Map());

  useEffect(() => {
    if (!enabled || !id) {
      setLinks([]);
      setLoading(false);
      return undefined;
    }

    const cacheKey = `${entity}:${id}`;
    const cached = cacheRef.current.get(cacheKey);
    if (cached) {
      setLinks(cached);
      setLoading(false);
      setDoneKey(cacheKey);
      return undefined;
    }

    const controller = new AbortController();
    setLinks([]);
    setLoading(true);

    getServerLinks(entity, id, controller.signal)
      .then((res) => {
        if (controller.signal.aborted) return;
        cacheRef.current.set(cacheKey, res);
        setLinks(res);
        setLoading(false);
        setDoneKey(cacheKey);
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted) return;
        console.warn('Failed to load media server links:', err);
        setLinks([]);
        setLoading(false);
        setDoneKey(cacheKey);
      });

    return () => {
      controller.abort();
    };
  }, [entity, id, enabled]);

  const loaded = enabled && id !== null && doneKey === `${entity}:${id}`;
  return { links, loading, loaded };
}
