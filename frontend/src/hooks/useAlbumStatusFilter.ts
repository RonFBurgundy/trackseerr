import { useCallback, useEffect, useMemo, useState } from 'react';
import type { AlbumItem } from '@/types/models';
import { deriveAlbumLed } from '@/components/library/albumLed';
import type { LibraryStatus } from '@/components/library/LibraryStatusControl';
import { useLibraryInProgressView } from './useLibraryInProgress';

export interface UseAlbumStatusFilterReturn {
  status: LibraryStatus | null;
  setStatus: (status: LibraryStatus | null) => void;
  /** Keeps the albums whose status light (or release date, for Upcoming) matches the chosen status. */
  filterAlbums: (albums: AlbumItem[]) => AlbumItem[];
}

function isUpcoming(album: AlbumItem, today: string): boolean {
  return !!album.release_date && album.release_date.substring(0, 10) > today;
}

/** Client-side status filter for one artist's already-loaded albums, using the same light the album cards show. */
export function useAlbumStatusFilter(artistId: number | string): UseAlbumStatusFilterReturn {
  const [status, setStatus] = useState<LibraryStatus | null>(null);

  useEffect(() => {
    setStatus(null);
  }, [artistId]);

  const { isAlbumActive } = useLibraryInProgressView();

  const filterAlbums = useCallback(
    (albums: AlbumItem[]): AlbumItem[] => {
      if (status === null) return albums;
      const today = new Date().toISOString().substring(0, 10);
      return albums.filter((a) => {
        if (status === 'monitored') return a.monitored === true;
        if (status === 'upcoming') return isUpcoming(a, today);
        return deriveAlbumLed(a, isAlbumActive(a.id)) === status;
      });
    },
    [status, isAlbumActive]
  );

  return useMemo(() => ({ status, setStatus, filterAlbums }), [status, filterAlbums]);
}
