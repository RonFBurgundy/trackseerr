import { useCallback, useState } from 'react';
import { bulkEditAlbums } from '@/services/libraryService';
import { errorMessage } from '@/services/apiClient';
import type { PhysicalFormat, PhysicalPlan } from '@/types/models';

/** What a bulk "At home" edit changes; an omitted field is left as it is. */
export interface AlbumPhysicalChange {
  formats?: ReadonlyArray<PhysicalFormat>;
  plan?: PhysicalPlan;
}

export interface UseAlbumBulkEditReturn {
  busy: boolean;
  /** Resolves true when the server applied the change. */
  apply: (albumIds: ReadonlyArray<string | number>, monitored: boolean) => Promise<boolean>;
  /** Adds a format to (or, with an empty list, clears the formats of) every selected album, and/or sets the digital plan. */
  applyPhysical: (albumIds: ReadonlyArray<string | number>, change: AlbumPhysicalChange) => Promise<boolean>;
}

export function useAlbumBulkEdit(onToast: (msg: string, tone?: 'ok' | 'error') => void): UseAlbumBulkEditReturn {
  const [busy, setBusy] = useState<boolean>(false);

  const apply = useCallback(
    async (albumIds: ReadonlyArray<string | number>, monitored: boolean): Promise<boolean> => {
      if (albumIds.length === 0) return false;
      setBusy(true);
      try {
        const res = await bulkEditAlbums({ album_ids: albumIds.map(String), monitored, physical_mode: 'replace' });
        onToast(`${res.albums_updated.toLocaleString()} ${res.albums_updated === 1 ? 'album' : 'albums'} ${monitored ? 'monitored' : 'unmonitored'}`);
        if ((res.skipped_excluded ?? 0) > 0) {
          onToast(`Skipped ${res.skipped_excluded} excluded`);
        }
        return true;
      } catch (err: unknown) {
        onToast(errorMessage(err, 'Bulk edit failed'), 'error');
        return false;
      } finally {
        setBusy(false);
      }
    },
    [onToast]
  );

  const applyPhysical = useCallback(
    async (albumIds: ReadonlyArray<string | number>, change: AlbumPhysicalChange): Promise<boolean> => {
      if (albumIds.length === 0) return false;
      setBusy(true);
      try {
        const res = await bulkEditAlbums({
          album_ids: albumIds.map(String),
          // Choosing a format adds it; an empty list ("Clear At home") replaces everything.
          physical_mode: change.formats !== undefined && change.formats.length > 0 ? 'add' : 'replace',
          ...(change.formats !== undefined ? { physical_formats: [...change.formats] } : {}),
          ...(change.plan !== undefined ? { physical_plan: change.plan } : {}),
        });
        onToast(`${res.albums_updated.toLocaleString()} ${res.albums_updated === 1 ? 'album' : 'albums'} updated`);
        return true;
      } catch (err: unknown) {
        onToast(errorMessage(err, 'Bulk edit failed'), 'error');
        return false;
      } finally {
        setBusy(false);
      }
    },
    [onToast]
  );

  return { busy, apply, applyPhysical };
}
