import React, { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { ChevronDown, Disc, Loader2 } from 'lucide-react';
import type { AlbumItem } from '@/types/models';
import type { UseIssuesReturn } from '@/hooks/useIssues';
import { useAlbumTracks } from '@/hooks/useAlbumTracks';
import { useLibraryInProgressView } from '@/hooks/useLibraryInProgress';
import { deriveAlbumLed } from './albumLed';
import { textMatches } from '@/hooks/useDiscographyFilter';
import { useMediaQuery } from '@/hooks/useMediaQuery';
import { isRowToggleClick } from '@/components/lists/rowClick';
import { errorMessage } from '@/services/apiClient';
import { CoverImage } from './CoverImage';
import {
  MachinedCard,
  MonitorLed,
  SelectionCheckbox,
  StatusChip,
  TactileSwitch,
} from '@/components/ui';
import { AlbumTrackList } from './AlbumTrackList';
import { IssueStatusChip } from '@/components/issues';
import { Toolbox, type AlbumToolboxHost, type TrackToolboxHost } from './toolbox';
import { physicalChipLabel } from './physical';

export interface ArtistAlbumCardProps {
  album: AlbumItem;
  isAdmin: boolean;
  canCollect: boolean;
  lidarrMode: boolean;
  /** Opens the album detail modal. */
  onOpenAlbum: (album: AlbumItem) => void;
  /** Opens another album detail modal by id (for "On <album>" tracklist chips). */
  onOpenAlbumById?: (albumId: string) => void;
  /** Opens Manual Import scoped to this album (native mode, admin). */
  onImportAlbum: (album: AlbumItem) => void;
  /** Opens Batch Rename scoped to this album (native mode, admin). */
  onRenameAlbum?: (album: AlbumItem) => void;
  /** Opens Bulk Retag scoped to this album (native mode, admin). */
  onRetagAlbum?: (album: AlbumItem) => void;
  onToggleAlbumMonitored: (albumId: number | string, currentMonitored: boolean) => void;
  onToggleTrackMonitored: (trackId: number | string, monitored: boolean) => Promise<void>;
  onToast: (msg: string, tone?: 'ok' | 'error') => void;
  /** Present while the bulk editor is active. */
  selected?: { checked: boolean; onToggle: () => void };
  /** Set when the discography filter matched this album through its tracks: opens it and narrows the list. */
  trackFilter?: string;
  /** True when the parent artist is excluded. */
  artistExcluded?: boolean;
  /** Refreshes parent record when exclusions change. */
  onRefresh?: () => void;
  /** The reader's issue list; lets a song's ⋮ report a problem. */
  issues?: UseIssuesReturn;
}

/** One release in an artist's discography; expanding it loads the tracks through the paged endpoint. */
export const ArtistAlbumCard: React.FC<ArtistAlbumCardProps> = ({
  album,
  isAdmin,
  canCollect,
  lidarrMode,
  onOpenAlbum,
  onOpenAlbumById,
  onImportAlbum,
  onRenameAlbum,
  onRetagAlbum,
  onToggleAlbumMonitored,
  onToggleTrackMonitored,
  onToast,
  selected,
  trackFilter,
  artistExcluded = false,
  onRefresh,
  issues,
}) => {
  const { isAlbumActive } = useLibraryInProgressView();
  const [expanded, setExpanded] = useState<boolean>(false);
  const isDesktop = useMediaQuery('(min-width: 1024px)');
  // An album that matched the discography filter through its tracks opens itself to show them.
  useEffect(() => {
    if (trackFilter !== undefined) setExpanded(true);
  }, [trackFilter]);
  const tracksId = useId();
  const { tracks, loading, error, patchMonitored, patchAllMonitored, reload } = useAlbumTracks(expanded ? album.id : null);

  const prevAlbumMonitoredRef = useRef<boolean | undefined | null>(null);
  const trackDrivenAlbumChangeRef = useRef<boolean>(false);
  useEffect(() => {
    if (prevAlbumMonitoredRef.current === null) {
      prevAlbumMonitoredRef.current = album.monitored;
      return;
    }
    if (prevAlbumMonitoredRef.current !== album.monitored) {
      prevAlbumMonitoredRef.current = album.monitored;
      if (trackDrivenAlbumChangeRef.current) {
        trackDrivenAlbumChangeRef.current = false;
        return;
      }
      if (expanded && typeof album.monitored === 'boolean') {
        patchAllMonitored(album.monitored);
        void reload();
      }
    }
  }, [album.monitored, expanded, patchAllMonitored, reload]);
  // Narrow to the matching tracks when the filter matched through them; fall back to all if the lookup was broader.
  const shownTracks = useMemo(() => {
    if (trackFilter === undefined) return tracks;
    const hits = tracks.filter((t) => textMatches(trackFilter, t.title));
    return hits.length > 0 ? hits : tracks;
  }, [tracks, trackFilter]);

  const handleTrackToggle = useCallback(
    async (trackId: number | string, current: boolean): Promise<void> => {
      try {
        await onToggleTrackMonitored(trackId, !current);
        patchMonitored(trackId, !current);
        if (onRefresh) {
          if (!current && album.monitored !== true) {
            trackDrivenAlbumChangeRef.current = true;
          }
          onRefresh();
        }
      } catch (err: unknown) {
        onToast(errorMessage(err, 'Failed to update track monitoring'), 'error');
      }
    },
    [onToggleTrackMonitored, patchMonitored, album.monitored, onRefresh, onToast]
  );

  const toggleExpanded = (): void => setExpanded((v) => !v);

  const trackArtistExcluded =
    artistExcluded || Boolean(album.exclusion_reason?.toLowerCase().startsWith('excluded artist'));
  const trackAlbumExcluded = album.excluded === true && !trackArtistExcluded;

  const trackHost: TrackToolboxHost = {
    isAdmin,
    lidarrMode,
    canCollect,
    artistExcluded: trackArtistExcluded,
    albumExcluded: trackAlbumExcluded,
    onToast,
    onChanged: () => {
      void reload();
      onRefresh?.();
    },
    parent: { albumId: album.id, albumTitle: album.title, artistName: album.artist_name || 'Unknown Artist' },
    issues,
  };

  const toolboxHost: AlbumToolboxHost = {
    isAdmin,
    lidarrMode,
    canCollect,
    artistExcluded,
    onToast,
    onChanged: () => {
      void reload();
      onRefresh?.();
    },
    onOpenAlbum,
    onImport: onImportAlbum,
    onRename: onRenameAlbum,
    onRetag: onRetagAlbum,
    onToggleMonitored: (a) => onToggleAlbumMonitored(a.id, a.monitored === true),
  };

  return (
    <MachinedCard className={`relative p-2 sm:p-4 space-y-2 sm:space-y-4 ${selected?.checked ? 'ring-1 ring-[#e5a00d]' : ''}`}>
      <div
        className="flex flex-row items-center justify-between gap-2 sm:gap-4 lg:cursor-pointer"
        onClick={
          isDesktop
            ? (e: React.MouseEvent<HTMLElement>) => {
                if (isRowToggleClick(e)) toggleExpanded();
              }
            : undefined
        }
      >
        <div className="flex items-center gap-2 sm:gap-3 min-w-0 flex-1">
          {selected && (
            <SelectionCheckbox
              inline
              checked={selected.checked}
              label={`Select ${album.title}`}
              onChange={selected.onToggle}
            />
          )}
          <div className="flex items-center gap-2 sm:gap-3 min-w-0 flex-1">
          <button
            type="button"
            aria-label={`Open ${album.title ?? 'album'}`}
            onClick={() => onOpenAlbum(album)}
            className={`h-10 w-10 sm:h-12 sm:w-12 rounded-[3px] bg-[#1a1a1a] border border-[#262626] overflow-hidden flex-shrink-0 flex items-center justify-center cursor-pointer p-0 focus:outline-none focus-visible:ring-1 focus-visible:ring-[#e5a00d] ${
              album.in_profile === false ? 'opacity-60' : ''
            }`}
          >
            <CoverImage
              src={album.cover_url}
              alt=""
              className="w-full h-full object-cover"
              loading="lazy"
              fallback={<Disc className="h-6 w-6 text-neutral-600" />}
            />
          </button>
          <div className="min-w-0 flex-1">
            <h4 className="font-bold text-compact sm:text-sm leading-tight text-white truncate" title={album.title ?? undefined}>
              <button
                type="button"
                aria-label={`Open ${album.title ?? 'album'}`}
                onClick={() => onOpenAlbum(album)}
                className="max-w-full truncate text-left font-bold cursor-pointer hover:underline focus:outline-none focus-visible:underline focus-visible:ring-1 focus-visible:ring-[#e5a00d]"
              >
                {album.title}
              </button>
            </h4>
            <p className="text-tiny sm:text-xs text-neutral-400 font-mono mt-0.5">
              {album.release_date ? album.release_date.substring(0, 4) : (album.year ?? 'Unknown Year')} &bull;{' '}
              {album.track_count ?? tracks.length} {(album.track_count ?? tracks.length) === 1 ? 'track' : 'tracks'}
              {(album.track_file_count ?? 0) > 0 && <> &bull; {album.track_file_count} in library</>}
              {album.in_profile === false && (
                <span
                  title="Outside metadata profile — not auto-monitored"
                  aria-label={`${album.album_type ?? 'album'}: outside metadata profile, not auto-monitored`}
                >
                  <StatusChip tone="off" className="ml-2 align-middle">
                    {album.album_type ?? 'album'}
                  </StatusChip>
                </span>
              )}
              {physicalChipLabel(album) && (
                <span title="Physical copies you have at home">
                  <StatusChip tone="neutral" className="ml-2 align-middle">
                    {physicalChipLabel(album)}
                  </StatusChip>
                </span>
              )}
              {album.collecting_since && (
                <span title="Automatic downloads are off until the files arrive">
                  <StatusChip tone="collecting" className="ml-2 align-middle">
                    Getting it myself
                  </StatusChip>
                </span>
              )}
            </p>
          </div>
          </div>
        </div>

        <div className="flex items-center flex-shrink-0 -my-1.5">
          {isAdmin && (
            <span className="inline-flex items-center gap-2">
              <MonitorLed
                state={deriveAlbumLed(album, isAlbumActive(album.id))}
              />
              <span className="hidden sm:inline-flex">
                <TactileSwitch
                  checked={album.monitored === true}
                  disabled={album.excluded === true}
                  variant={album.excluded ? 'danger' : 'default'}
                  title={
                    album.excluded
                      ? `${album.exclusion_reason || 'Excluded'}. Remove the exclusion to monitor it.`
                      : undefined
                  }
                  ariaLabel={album.excluded ? `Excluded: ${album.title ?? ''}` : `Monitor ${album.title ?? ''}`}
                  onChange={() => onToggleAlbumMonitored(album.id, album.monitored === true)}
                />
              </span>
            </span>
          )}
          <button
            type="button"
            aria-label={expanded ? `Hide tracks for ${album.title}` : `Show tracks for ${album.title}`}
            aria-expanded={expanded}
            aria-controls={tracksId}
            onClick={toggleExpanded}
            className="inline-flex h-9 w-9 items-center justify-center rounded-[3px] text-neutral-400 hover:text-white focus:outline-none focus-visible:ring-1 focus-visible:ring-[#e5a00d]"
          >
            {loading ? (
              <Loader2 className="h-4 w-4 animate-spin text-[#e5a00d]" />
            ) : (
              <ChevronDown className={`h-4 w-4 transition-transform duration-150 ${expanded ? 'rotate-180' : ''}`} />
            )}
          </button>
          <Toolbox entity="album" item={album} context="artist-page" host={toolboxHost} label={`Tools for ${album.title}`} />
        </div>
      </div>

      {expanded && (
        <div id={tracksId} className="pt-2 border-t border-[#1f1f1f]">
          <AlbumTrackList
            tracks={shownTracks}
            loading={loading}
            error={error}
            isAdmin={isAdmin}
            canMonitorTracks={!lidarrMode}
            toolbox={trackHost}
            albumMonitored={album.monitored === true}
            albumCollecting={!!album.collecting_since}
            onOpenAlbum={onOpenAlbumById}
            rowChips={
              issues
                ? (t) => {
                    const ex = issues.findActive(t.title ?? '', album.artist_name || 'Unknown Artist');
                    return ex ? <IssueStatusChip status={ex.status} /> : null;
                  }
                : undefined
            }
            onToggleMonitored={(id, cur) => void handleTrackToggle(id, cur)}
          />
        </div>
      )}
    </MachinedCard>
  );
};
