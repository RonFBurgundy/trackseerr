import { useCallback, useMemo, useState } from 'react';
import { bulkEditAlbums, bulkExcludeAlbums, searchAlbums } from '@/services/libraryService';
import { errorMessage } from '@/services/apiClient';
import { useAddToCollection, type UseAddToCollectionReturn } from './useAddToCollection';

export interface UseAlbumBulkActionsReturn {
  busy: boolean;
  /** Searches for the wanted songs of every selected album and toasts the server's answer. */
  searchSelected: () => Promise<void>;
  /** Turns "Getting it myself" on or off for every selected album; resolves true when the server applied it. */
  setCollecting: (collecting: boolean) => Promise<boolean>;
  /** Excludes every selected album; resolves true when the server applied it. */
  excludeSelected: (reason: string) => Promise<boolean>;
  /** The Add to Collection picker; call `picker.openBulk(ids)` and render it with AddToCollectionModal. */
  picker: UseAddToCollectionReturn;
  /** The selection these actions apply to. */
  selectedIds: ReadonlyArray<string>;
}

/**
 * The selection-bar actions beyond Monitored / At home: Search selected, Getting it myself, Exclude and Add to
 * Collection. `onChanged` runs after any of them changed data so the host can reload its list.
 */
export function useAlbumBulkActions(
  selectedIds: ReadonlyArray<string | number>,
  onToast: (msg: string, tone?: 'ok' | 'error') => void,
  onChanged: () => void | Promise<void>
): UseAlbumBulkActionsReturn {
  const [busy, setBusy] = useState<boolean>(false);
  // The caller rebuilds the array every render; key on its content so the callbacks stay stable.
  const idKey = selectedIds.join(',');
  const ids = useMemo<ReadonlyArray<string>>(() => (idKey === '' ? [] : idKey.split(',')), [idKey]);
  const picker = useAddToCollection(onToast, onChanged);

  const searchSelected = useCallback(async (): Promise<void> => {
    if (ids.length === 0) return;
    setBusy(true);
    try {
      const res = await searchAlbums(ids);
      onToast(res.message ?? `Search started for ${ids.length.toLocaleString()} ${ids.length === 1 ? 'album' : 'albums'}`);
    } catch (err: unknown) {
      onToast(errorMessage(err, 'Search failed'), 'error');
    } finally {
      setBusy(false);
    }
  }, [ids, onToast]);

  const setCollecting = useCallback(
    async (collecting: boolean): Promise<boolean> => {
      if (ids.length === 0) return false;
      setBusy(true);
      try {
        const res = await bulkEditAlbums({ album_ids: [...ids], collecting, physical_mode: 'replace' });
        const skipped = res.skipped_excluded ?? 0;
        onToast(
          `${res.albums_updated.toLocaleString()} ${res.albums_updated === 1 ? 'album' : 'albums'}: Getting it myself ${collecting ? 'on' : 'off'}` +
            (skipped > 0 ? `, ${skipped.toLocaleString()} excluded skipped` : '')
        );
        await onChanged();
        return true;
      } catch (err: unknown) {
        onToast(errorMessage(err, 'Bulk edit failed'), 'error');
        return false;
      } finally {
        setBusy(false);
      }
    },
    [ids, onToast, onChanged]
  );

  const excludeSelected = useCallback(
    async (reason: string): Promise<boolean> => {
      if (ids.length === 0) return false;
      setBusy(true);
      try {
        const res = await bulkExcludeAlbums(ids, reason.trim() || undefined);
        onToast(
          `Excluded ${res.excluded.toLocaleString()} ${res.excluded === 1 ? 'album' : 'albums'}` +
            (res.skipped > 0 ? `, ${res.skipped.toLocaleString()} skipped` : '')
        );
        await onChanged();
        return true;
      } catch (err: unknown) {
        onToast(errorMessage(err, 'Failed to exclude albums'), 'error');
        return false;
      } finally {
        setBusy(false);
      }
    },
    [ids, onToast, onChanged]
  );

  return { busy, searchSelected, setCollecting, excludeSelected, picker, selectedIds: ids };
}
