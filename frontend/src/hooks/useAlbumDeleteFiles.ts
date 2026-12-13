import { useCallback, useState } from 'react';
import { errorMessage } from '@/services/apiClient';
import { deleteAlbumFiles } from '@/services/libraryService';

export interface UseAlbumDeleteFilesOptions {
  onToast: (message: string, tone?: 'ok' | 'error') => void;
}

export interface UseAlbumDeleteFilesReturn {
  busy: boolean;
  /**
   * Moves the chosen files of an album to the recycle bin (`fileIds`), optionally unmonitoring their songs.
   * Resolves true when the request went through. Failures are toasted.
   */
  deleteFiles: (albumId: number | string, fileIds: string[], unmonitor: boolean) => Promise<boolean>;
}

function resultMessage(deleted: number, kept: number, unmonitored: number): string {
  let message = `Moved ${deleted} ${deleted === 1 ? 'file' : 'files'} to the recycle bin`;
  if (kept > 0) message += ` · ${kept} kept (still seeding or outside the library)`;
  if (unmonitored > 0) message += ` · ${unmonitored} unmonitored`;
  return message;
}

/** "Delete files" for one album: owns the busy flag and the result toast. */
export function useAlbumDeleteFiles({ onToast }: UseAlbumDeleteFilesOptions): UseAlbumDeleteFilesReturn {
  const [busy, setBusy] = useState<boolean>(false);

  const deleteFiles = useCallback(
    async (albumId: number | string, fileIds: string[], unmonitor: boolean): Promise<boolean> => {
      setBusy(true);
      try {
        const result = await deleteAlbumFiles(albumId, { fileIds, unmonitor });
        onToast(resultMessage(result.deleted, result.kept.length, result.unmonitored ?? 0), 'ok');
        return true;
      } catch (err: unknown) {
        onToast(errorMessage(err, 'Failed to delete files'), 'error');
        return false;
      } finally {
        setBusy(false);
      }
    },
    [onToast]
  );

  return { busy, deleteFiles };
}
