import { useCallback, useEffect, useState } from 'react';
import type { ArtistItem } from '@/types/models';
import type { MonitorOption } from '@/types/monitoring';
import { errorMessage } from '@/services/apiClient';
import { getArtistDetail, refreshArtist, setArtistMonitoringPreset } from '@/services/libraryService';
import type { MetadataProfileWouldChange } from '@/types/metadataProfiles';
import { setArtistMetadataProfile } from '@/services/metadataProfileService';

export type ArtistDetailData = ArtistItem;
export type MonitorPreset = MonitorOption;

export interface UseArtistDetailReturn {
  artist: ArtistDetailData | null;
  loading: boolean;
  refreshing: boolean;
  refreshDiscography: () => Promise<void>;
  applyPreset: (preset: MonitorPreset) => Promise<void>;
  /**
   * Sets (null clears) the artist's metadata profile. `applyToExisting` recomputes existing albums and tracks;
   * false saves the profile for future releases only. `wouldChange` (the dry run) feeds the success toast.
   */
  applyMetadataProfile: (
    profileId: number | null,
    applyToExisting: boolean,
    wouldChange?: MetadataProfileWouldChange
  ) => Promise<void>;
  patchAlbumMonitored: (albumId: number | string, monitored: boolean) => void;
  patchArtistMonitored: (monitored: boolean) => void;
  patchArtistTags: (tagIds: number[]) => void;
  reloadArtist: () => Promise<void>;
}

/** Artist detail (with its releases) from `/api/library/artists/{id}`; works in native and Lidarr mode. */
export function useArtistDetail(
  artistId: number | string,
  onToast: (msg: string, tone?: 'ok' | 'error') => void,
  onChanged: () => void
): UseArtistDetailReturn {
  const [artist, setArtist] = useState<ArtistDetailData | null>(null);
  const [loading, setLoading] = useState<boolean>(false);
  const [refreshing, setRefreshing] = useState<boolean>(false);

  useEffect(() => {
    let cancelled = false;
    setArtist(null);
    setLoading(true);
    getArtistDetail(artistId)
      .then((data) => {
        if (!cancelled) setArtist(data);
      })
      .catch((err: unknown) => {
        if (!cancelled) onToast(errorMessage(err, 'Failed to load artist details'), 'error');
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [artistId, onToast]);

  const refreshDiscography = useCallback(async (): Promise<void> => {
    setRefreshing(true);
    try {
      await refreshArtist(artistId);
      setArtist(await getArtistDetail(artistId));
      onChanged();
      onToast('Discography refreshed');
    } catch (err: unknown) {
      onToast(errorMessage(err, 'Failed to refresh discography'), 'error');
    } finally {
      setRefreshing(false);
    }
  }, [artistId, onChanged, onToast]);

  const applyPreset = useCallback(
    async (preset: MonitorPreset): Promise<void> => {
      try {
        await setArtistMonitoringPreset(artistId, preset);
        setArtist(await getArtistDetail(artistId));
        onChanged();
        onToast(`Master monitoring set to '${preset.replace('_', ' ')}'`);
      } catch (err: unknown) {
        onToast(errorMessage(err, 'Failed to apply monitoring preset'), 'error');
      }
    },
    [artistId, onChanged, onToast]
  );

  const monitored = artist?.monitored ?? true;
  const applyMetadataProfile = useCallback(
    async (
      profileId: number | null,
      applyToExisting: boolean,
      wouldChange?: MetadataProfileWouldChange
    ): Promise<void> => {
      try {
        await setArtistMetadataProfile(artistId, monitored, profileId, applyToExisting);
        setArtist(await getArtistDetail(artistId));
        onChanged();
        if (!applyToExisting) {
          onToast('Profile saved; existing releases unchanged');
        } else if (wouldChange && (wouldChange.albums_to_monitor > 0 || wouldChange.albums_to_unmonitor > 0)) {
          onToast(`Profile applied: +${wouldChange.albums_to_monitor} / \u2212${wouldChange.albums_to_unmonitor} albums`);
        } else {
          onToast('Profile applied; no album changes');
        }
      } catch (err: unknown) {
        onToast(errorMessage(err, 'Failed to apply metadata profile'), 'error');
      }
    },
    [artistId, monitored, onChanged, onToast]
  );

  const patchAlbumMonitored = useCallback((albumId: number | string, monitored: boolean): void => {
    setArtist((prev) => {
      if (!prev) return prev;
      let delta = 0;
      const albums = prev.albums?.map((a) => {
        if (a.id !== albumId) return a;
        const nextMissing = monitored ? Math.max((a.track_count ?? 0) - (a.track_file_count ?? 0), 0) : 0;
        const prevMissing = typeof a.missing_track_count === 'number' ? a.missing_track_count : 0;
        delta = nextMissing - prevMissing;
        return { ...a, monitored, missing_track_count: nextMissing };
      });
      const missing_track_count =
        typeof prev.missing_track_count === 'number'
          ? Math.max(prev.missing_track_count + delta, 0)
          : prev.missing_track_count;
      return { ...prev, albums, missing_track_count };
    });
  }, []);

  const patchArtistMonitored = useCallback((monitored: boolean): void => {
    setArtist((prev) => (prev ? { ...prev, monitored } : prev));
  }, []);

  const patchArtistTags = useCallback((tagIds: number[]): void => {
    setArtist((prev) => (prev ? { ...prev, tags: tagIds } : prev));
  }, []);

  const reloadArtist = useCallback(async (): Promise<void> => {
    try {
      const data = await getArtistDetail(artistId);
      setArtist(data);
      onChanged();
    } catch (err: unknown) {
      onToast(errorMessage(err, 'Failed to reload artist details'), 'error');
    }
  }, [artistId, onChanged, onToast]);

  return {
    artist,
    loading,
    refreshing,
    refreshDiscography,
    applyPreset,
    applyMetadataProfile,
    patchAlbumMonitored,
    patchArtistMonitored,
    patchArtistTags,
    reloadArtist,
  };
}
