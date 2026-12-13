import type { AlbumItem } from '@/types/models';
import type { MonitorLedState } from '@/components/ui/MonitorLed';
import { deriveStatusLed } from '@/components/ui/statusLed';

/** The status light for one album; shared by the album tile, the album card and the artist-page status filter. */
export function deriveAlbumLed(album: AlbumItem, inProgress: boolean): MonitorLedState {
  return deriveStatusLed({
    monitored: album.monitored ?? null,
    excluded: album.excluded === true,
    total: album.track_count,
    files: album.track_file_count,
    missing: album.missing_track_count,
    cutoffUnmet: album.cutoff_unmet_track_count,
    inProgress,
    collecting: !!album.collecting_since,
  });
}
