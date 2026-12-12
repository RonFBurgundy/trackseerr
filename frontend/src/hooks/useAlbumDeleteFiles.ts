import { useCallback, useState } from 'react';
import { errorMessage } from '@/services/apiClient';
import { deleteAlbumFiles } from '@/services/libraryService';

export interface UseAlbumDeleteFilesOptions {
  onToast: (message: string, tone?: 'ok' | 'error') => void;
}

export interface UseAlbumDeleteFilesReturn {
  busy: boolean;
  /** Moves the album's files to the recycle bin; resolves true when the request went through. Failures are toasted. */
  deleteFiles: (albumId: number | string) => Promise<boolean>;
}

/** "Delete files" for one album: owns the busy flag and the result toast. */
export function useAlbumDeleteFiles({ onToast }: UseAlbumDeleteFilesOptions): UseAlbumDeleteFilesReturn {
  const [busy, setBusy] = useState<boolean>(false);

  const deleteFiles = useCallback(
    async (albumId: number | string): Promise<boolean> => {
      setBusy(true);
      try {
        const result = await deleteAlbumFiles(albumId);
        const kept = result.kept.length;
        const moved = `Moved ${result.deleted} ${result.deleted === 1 ? 'file' : 'files'} to the recycle bin`;
        onToast(kept > 0 ? `${moved} · ${kept} kept (still seeding or outside the library)` : moved, 'ok');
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
