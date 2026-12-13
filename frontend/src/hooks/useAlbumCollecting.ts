import { useCallback, useState } from 'react';
import { libraryAlbumIdOf } from '@/components/discovery/profileItems';
import { errorMessage } from '@/services/apiClient';
import { setAlbumCollecting } from '@/services/libraryService';
import type { DiscoveryItem, RequestItemOptions } from '@/types/models';

export interface UseAlbumCollectingOptions {
  /** Creates the request; called with `{ collecting: true }` for albums not yet in the library. */
  onRequest: (item: DiscoveryItem, options?: RequestItemOptions) => Promise<void>;
  onToast: (message: string, tone?: 'ok' | 'error') => void;
  /** Called after a successful change so the surrounding page can refresh. */
  onDone?: () => Promise<void> | void;
}

export interface UseAlbumCollectingReturn {
  busy: boolean;
  /** Turn "Getting it myself" on or off for a Discover album; resolves true when the change went through. */
  setCollecting: (item: DiscoveryItem, collecting: boolean) => Promise<boolean>;
}

/**
 * "Getting it myself" from a Discover album: a library album is switched through the collecting endpoint, an album that is
 * not in the library yet is added with a `collecting` request (no search). Failures are toasted, never thrown.
 */
export function useAlbumCollecting({ onRequest, onToast, onDone }: UseAlbumCollectingOptions): UseAlbumCollectingReturn {
  const [busy, setBusy] = useState<boolean>(false);

  const setCollecting = useCallback(
    async (item: DiscoveryItem, collecting: boolean): Promise<boolean> => {
      setBusy(true);
      try {
        const libraryId = libraryAlbumIdOf(item);
        if (libraryId) {
          await setAlbumCollecting(libraryId, collecting);
        } else if (collecting) {
          await onRequest(item, { collecting: true });
        } else {
          return false;
        }
        onToast(
          collecting
            ? 'Getting it myself: added to your library, automatic downloads off'
            : 'Automatic downloads are back on for this album',
          'ok'
        );
        await onDone?.();
        return true;
      } catch (err: unknown) {
        onToast(errorMessage(err, 'Failed to update album status'), 'error');
        return false;
      } finally {
        setBusy(false);
      }
    },
    [onRequest, onToast, onDone]
  );

  return { busy, setCollecting };
}
