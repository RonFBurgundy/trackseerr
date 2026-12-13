import { useCallback, useState } from 'react';
import type { AlbumItem, CollectionItem } from '@/types/models';
import { addAlbumToCollection, addAlbumsToCollection, getCollections } from '@/services/libraryService';
import { errorMessage } from '@/services/apiClient';
import { chunkArray, partialFailure } from '@/utils/batch';

export interface UseAddToCollectionReturn {
  /** The single album being added, or null. */
  album: AlbumItem | null;
  /** The ids of a selection being added, or null. */
  bulkIds: ReadonlyArray<string> | null;
  collections: CollectionItem[];
  loading: boolean;
  adding: boolean;
  open: (album: AlbumItem) => Promise<void>;
  /** Opens the same picker for a whole selection. */
  openBulk: (albumIds: ReadonlyArray<string | number>) => Promise<void>;
  close: () => void;
  add: (collectionId: string, collectionName: string) => Promise<void>;
}

/**
 * State for the "Add to Collection" picker, for one album or a selection. `onAdded` runs after the server accepted
 * the albums.
 */
export function useAddToCollection(
  onToast: (msg: string, tone?: 'ok' | 'error') => void,
  onAdded: () => void | Promise<void>
): UseAddToCollectionReturn {
  const [album, setAlbum] = useState<AlbumItem | null>(null);
  const [bulkIds, setBulkIds] = useState<ReadonlyArray<string> | null>(null);
  const [collections, setCollections] = useState<CollectionItem[]>([]);
  const [loading, setLoading] = useState<boolean>(false);
  const [adding, setAdding] = useState<boolean>(false);

  const loadCollections = useCallback(async (): Promise<void> => {
    setLoading(true);
    try {
      setCollections(await getCollections());
    } catch (err: unknown) {
      onToast(errorMessage(err, 'Failed to load collections'), 'error');
    } finally {
      setLoading(false);
    }
  }, [onToast]);

  const open = useCallback(
    async (target: AlbumItem): Promise<void> => {
      setBulkIds(null);
      setAlbum(target);
      await loadCollections();
    },
    [loadCollections]
  );

  const openBulk = useCallback(
    async (albumIds: ReadonlyArray<string | number>): Promise<void> => {
      if (albumIds.length === 0) return;
      setAlbum(null);
      setBulkIds(albumIds.map(String));
      await loadCollections();
    },
    [loadCollections]
  );

  const close = useCallback((): void => {
    setAlbum(null);
    setBulkIds(null);
  }, []);

  const add = useCallback(
    async (collectionId: string, collectionName: string): Promise<void> => {
      if (adding) return;
      setAdding(true);
      try {
        if (bulkIds) {
          let added = 0;
          let skipped = 0;
          try {
            for (const batch of chunkArray(bulkIds)) {
              const res = await addAlbumsToCollection(collectionId, batch);
              added += res.added;
              skipped += res.skipped;
            }
          } catch (err: unknown) {
            if (added + skipped > 0) {
              onToast(partialFailure(errorMessage(err, 'Error adding albums to collection'), added + skipped), 'error');
              await onAdded();
              return;
            }
            throw err;
          }
          onToast(
            `Added ${added.toLocaleString()} ${added === 1 ? 'album' : 'albums'} to ${collectionName}` +
              (skipped > 0 ? `, ${skipped.toLocaleString()} already there` : '')
          );
          setBulkIds(null);
          await onAdded();
          return;
        }
        if (!album) return;
        const ok = await addAlbumToCollection(collectionId, album.id);
        if (ok) {
          onToast(`Added "${album.title}" to ${collectionName}`);
          setAlbum(null);
          await onAdded();
        } else {
          onToast('Failed to add album to collection', 'error');
        }
      } catch (err: unknown) {
        onToast(errorMessage(err, 'Error adding album to collection'), 'error');
      } finally {
        setAdding(false);
      }
    },
    [adding, album, bulkIds, onToast, onAdded]
  );

  return { album, bulkIds, collections, loading, adding, open, openBulk, close, add };
}
