import { useCallback, useState } from 'react';
import { bulkEditAlbums } from '@/services/libraryService';
import { errorMessage } from '@/services/apiClient';
import { chunkArray, partialFailure } from '@/utils/batch';
import type { PhysicalFormat, PhysicalPlan } from '@/types/models';

/** What a bulk "At home" edit changes; an omitted field is left as it is. */
export interface AlbumPhysicalChange {
  formats?: ReadonlyArray<PhysicalFormat>;
  plan?: PhysicalPlan;
}

/** Combined bulk edit payload for albums; an omitted field is left as it is. */
export interface AlbumBulkEditChange extends AlbumPhysicalChange {
  monitored?: boolean;
  collecting?: boolean;
}

/** `ok`: the whole change applied. `partial`: some batches applied before one failed, so the list should reload. */
export interface AlbumBulkEditResult {
  ok: boolean;
  partial: boolean;
}

export interface UseAlbumBulkEditReturn {
  busy: boolean;
  /** Resolves true when the server applied the change. */
  apply: (albumIds: ReadonlyArray<string | number>, monitored: boolean) => Promise<boolean>;
  /** Adds a format to (or, with an empty list, clears the formats of) every selected album, and/or sets the digital plan. */
  applyPhysical: (albumIds: ReadonlyArray<string | number>, change: AlbumPhysicalChange) => Promise<boolean>;
  /** Applies monitored, collecting, and/or physical changes in one request. */
  applyEdit: (albumIds: ReadonlyArray<string | number>, change: AlbumBulkEditChange) => Promise<AlbumBulkEditResult>;
}

function formatSkippedSuffix(skippedExcluded: number | null | undefined): string {
  const skipped = skippedExcluded ?? 0;
  return skipped > 0 ? `, ${skipped.toLocaleString()} excluded skipped` : '';
}

function formatEditToast(albumsUpdated: number, skippedExcluded: number | null | undefined, change: AlbumBulkEditChange): string {
  const count = `${albumsUpdated.toLocaleString()} ${albumsUpdated === 1 ? 'album' : 'albums'}`;
  const hasPhysical = change.formats !== undefined || change.plan !== undefined;
  let msg = `${count} updated`;
  if (change.monitored !== undefined && change.collecting === undefined && !hasPhysical) {
    msg = `${count} ${change.monitored ? 'monitored' : 'unmonitored'}`;
  } else if (change.collecting !== undefined && change.monitored === undefined && !hasPhysical) {
    msg = `${count}: Getting it myself ${change.collecting ? 'on' : 'off'}`;
  }
  return msg + formatSkippedSuffix(skippedExcluded);
}

export function useAlbumBulkEdit(onToast: (msg: string, tone?: 'ok' | 'error') => void): UseAlbumBulkEditReturn {
  const [busy, setBusy] = useState<boolean>(false);

  const applyEdit = useCallback(
    async (albumIds: ReadonlyArray<string | number>, change: AlbumBulkEditChange): Promise<AlbumBulkEditResult> => {
      if (albumIds.length === 0) return { ok: false, partial: false };
      setBusy(true);
      let albumsUpdated = 0;
      let skippedExcluded = 0;
      try {
        const batches = chunkArray(albumIds.map(String));
        const physicalMode = change.formats !== undefined && change.formats.length > 0 ? 'add' : 'replace';
        for (const batch of batches) {
          const res = await bulkEditAlbums({
            album_ids: batch,
            ...(change.monitored !== undefined ? { monitored: change.monitored } : {}),
            ...(change.collecting !== undefined ? { collecting: change.collecting } : {}),
            // Choosing a format adds it; an empty list ("Clear At home") or no format change uses 'replace'.
            physical_mode: physicalMode,
            ...(change.formats !== undefined ? { physical_formats: [...change.formats] } : {}),
            ...(change.plan !== undefined ? { physical_plan: change.plan } : {}),
          });
          albumsUpdated += res.albums_updated;
          skippedExcluded += res.skipped_excluded ?? 0;
        }
        onToast(formatEditToast(albumsUpdated, skippedExcluded, change));
        return { ok: true, partial: false };
      } catch (err: unknown) {
        onToast(partialFailure(errorMessage(err, 'Bulk edit failed'), albumsUpdated), 'error');
        return { ok: false, partial: albumsUpdated > 0 };
      } finally {
        setBusy(false);
      }
    },
    [onToast]
  );

  const apply = useCallback(
    (albumIds: ReadonlyArray<string | number>, monitored: boolean): Promise<boolean> =>
      applyEdit(albumIds, { monitored }).then((r) => r.ok),
    [applyEdit]
  );

  const applyPhysical = useCallback(
    (albumIds: ReadonlyArray<string | number>, change: AlbumPhysicalChange): Promise<boolean> =>
      applyEdit(albumIds, change).then((r) => r.ok),
    [applyEdit]
  );

  return { busy, apply, applyPhysical, applyEdit };
}
