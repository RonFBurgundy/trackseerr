import React, { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { Ban, BookmarkPlus, ChevronDown, Disc, FolderInput, History, House, Info, ListFilter, Loader2, Search, ShoppingBag, Sliders } from 'lucide-react';
import type { AlbumItem } from '@/types/models';
import type { ManualSearchTarget } from '@/types/manualSearch';
import { useAlbumTracks } from '@/hooks/useAlbumTracks';
import { useLibraryInProgressView } from '@/hooks/useLibraryInProgress';
import { deriveAlbumLed } from './albumLed';
import { textMatches } from '@/hooks/useDiscographyFilter';
import { useLidarrSearch } from '@/hooks/useLidarrSearch';
import { errorMessage } from '@/services/apiClient';
import { deleteExclusion } from '@/services/exclusionsService';
import { setAlbumCollecting } from '@/services/libraryService';
import { CoverImage } from './CoverImage';
import {
  ConfirmDialog,
  MachinedCard,
  MonitorLed,
  OverflowMenu,
  SelectionCheckbox,
  StatusChip,
  TactileSwitch,
  type OverflowMenuItem,
} from '@/components/ui';
import { ManualSearchModal } from '@/components/manualSearch';
import { AlbumTrackList } from './AlbumTrackList';
import { ItemHistoryModal } from './ItemHistoryModal';
import { ExcludeConfirm } from './ExcludeConfirm';
import { AtHomeModal } from './AtHomeModal';
import { physicalChipLabel } from './physical';

export interface ArtistAlbumCardProps {
  album: AlbumItem;
  isAdmin: boolean;
  canCollect: boolean;
  lidarrMode: boolean;
  onCollect: (album: AlbumItem) => void;
  /** Opens the album detail modal. */
  onOpenAlbum: (album: AlbumItem) => void;
  /** Opens Manual Import scoped to this album (native mode, admin). */
  onImportAlbum: (album: AlbumItem) => void;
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
}

/** One release in an artist's discography; expanding it loads the tracks through the paged endpoint. */
export const ArtistAlbumCard: React.FC<ArtistAlbumCardProps> = ({
  album,
  isAdmin,
  canCollect,
  lidarrMode,
  onCollect,
  onOpenAlbum,
  onImportAlbum,
  onToggleAlbumMonitored,
  onToggleTrackMonitored,
  onToast,
  selected,
  trackFilter,
  artistExcluded = false,
  onRefresh,
}) => {
  const { isAlbumActive } = useLibraryInProgressView();
  const [expanded, setExpanded] = useState<boolean>(false);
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
  const lidarrSearch = useLidarrSearch(onToast);
  const searching = lidarrSearch.busyKey === `album:${album.id}`;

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

  const [historyOpen, setHistoryOpen] = useState<boolean>(false);
  const [excludeOpen, setExcludeOpen] = useState<boolean>(false);
  const [removeConfirmOpen, setRemoveConfirmOpen] = useState<boolean>(false);
  const [atHomeOpen, setAtHomeOpen] = useState<boolean>(false);
  const [removeBusy, setRemoveBusy] = useState<boolean>(false);
  const [searchTarget, setSearchTarget] = useState<ManualSearchTarget | null>(null);
  const toggleExpanded = (): void => setExpanded((v) => !v);

  const isExcludedWithArtist = Boolean(
    album.excluded &&
      (artistExcluded ||
        (album.exclusion_reason && album.exclusion_reason.toLowerCase().startsWith('excluded artist')))
  );

  const handleRemoveExclusion = async (): Promise<void> => {
    if (!album.exclusion_id) return;
    setRemoveBusy(true);
    try {
      await deleteExclusion(album.exclusion_id);
      onToast('Exclusion removed', 'ok');
      setRemoveConfirmOpen(false);
      onRefresh?.();
    } catch (err: unknown) {
      onToast(errorMessage(err, 'Failed to remove exclusion'), 'error');
    } finally {
      setRemoveBusy(false);
    }
  };

  const handleToggleCollecting = async (): Promise<void> => {
    const next = !album.collecting_since;
    try {
      await setAlbumCollecting(album.id, next);
      onToast(
        next
          ? 'Getting it myself: automatic downloads are off for this album'
          : 'Automatic downloads are back on for this album',
        'ok'
      );
      onRefresh?.();
    } catch (err: unknown) {
      onToast(errorMessage(err, 'Failed to update album status'), 'error');
    }
  };

  const menuItems: OverflowMenuItem[] = [];
  if (isAdmin) {
    if (album.excluded) {
      menuItems.push({
        key: 'monitor',
        label: 'Excluded',
        icon: <Ban className="h-3.5 w-3.5 text-red-400" />,
        disabled: true,
        checked: false,
        title: `${album.exclusion_reason || 'Excluded'}. Remove the exclusion to monitor it.`,
        onSelect: () => {},
      });
    } else {
      menuItems.push({
        key: 'monitor',
        label: 'Monitored',
        icon: <Sliders className="h-3.5 w-3.5 text-[#e5a00d]" />,
        checked: album.monitored === true,
        onSelect: () => onToggleAlbumMonitored(album.id, album.monitored === true),
      });
    }
    if (!lidarrMode) {
      menuItems.push({
        key: 'collecting',
        label: 'Getting it myself',
        icon: <MonitorLed state="collecting" />,
        checked: !!album.collecting_since,
        title: 'Stop automatic downloads for this album while you buy or rip it',
        onSelect: () => void handleToggleCollecting(),
      });
    }
  }
  if (isAdmin && lidarrMode) {
    menuItems.push({
      key: 'search',
      label: 'Search',
      icon: <Search className="h-3.5 w-3.5" />,
      disabled: searching,
      onSelect: () => void lidarrSearch.searchAlbum(album.id),
    });
  }
  menuItems.push({
    key: 'details',
    label: 'Album details',
    icon: <Info className="h-3.5 w-3.5" />,
    onSelect: () => onOpenAlbum(album),
  });
  if (isAdmin && !lidarrMode) {
    menuItems.push({
      key: 'at-home',
      label: 'At home…',
      icon: <House className="h-3.5 w-3.5" />,
      title: 'Record the CD, vinyl or cassette you own',
      onSelect: () => setAtHomeOpen(true),
    });
  }
  menuItems.push({
    key: 'where-to-buy',
    label: 'Where to buy…',
    icon: <ShoppingBag className="h-3.5 w-3.5" />,
    onSelect: () => onOpenAlbum(album),
  });
  if (isAdmin && !lidarrMode) {
    menuItems.push({
      key: 'manual-search',
      label: 'Manual search…',
      icon: <ListFilter className="h-3.5 w-3.5" />,
      onSelect: () =>
        setSearchTarget({
          artist: album.artist_name || 'Unknown Artist',
          album: album.title,
          itemType: 'album',
          albumId: album.id,
        }),
    });
  }
  menuItems.push({
    key: 'history',
    label: 'History',
    icon: <History className="h-3.5 w-3.5" />,
    onSelect: () => setHistoryOpen(true),
  });
  if (isAdmin && !lidarrMode) {
    menuItems.push({
      key: 'import',
      label: 'Import files',
      icon: <FolderInput className="h-3.5 w-3.5" />,
      onSelect: () => onImportAlbum(album),
    });
    if (album.excluded) {
      if (isExcludedWithArtist) {
        menuItems.push({
          key: 'exclude',
          label: 'Excluded with the artist',
          icon: <Ban className="h-3.5 w-3.5 text-neutral-500" />,
          disabled: true,
          title: 'Excluded with the artist (undo on artist page)',
          onSelect: () => {},
        });
      } else {
        menuItems.push({
          key: 'exclude',
          label: 'Remove exclusion',
          icon: <Ban className="h-3.5 w-3.5 text-red-400" />,
          onSelect: () => setRemoveConfirmOpen(true),
        });
      }
    } else {
      menuItems.push({
        key: 'exclude',
        label: 'Exclude album…',
        icon: <Ban className="h-3.5 w-3.5" />,
        onSelect: () => setExcludeOpen(true),
      });
    }
  }
  if (canCollect) {
    menuItems.push({
      key: 'collect',
      label: 'Add to Collection',
      icon: <BookmarkPlus className="h-3.5 w-3.5 text-[#e5a00d]" />,
      onSelect: () => onCollect(album),
    });
  }

  return (
    <MachinedCard className={`relative p-2 sm:p-4 space-y-2 sm:space-y-4 ${selected?.checked ? 'ring-1 ring-[#e5a00d]' : ''}`}>
      <div className="flex flex-row items-center justify-between gap-2 sm:gap-4">
        <div className="flex items-center gap-2 sm:gap-3 min-w-0 flex-1">
          {selected && (
            <SelectionCheckbox
              inline
              checked={selected.checked}
              label={`Select ${album.title}`}
              onChange={selected.onToggle}
            />
          )}
          <div className="flex items-center gap-2 sm:gap-3 cursor-pointer min-w-0 flex-1" onClick={toggleExpanded}>
          <div
            className={`h-10 w-10 sm:h-12 sm:w-12 rounded-[3px] bg-[#1a1a1a] border border-[#262626] overflow-hidden flex-shrink-0 flex items-center justify-center ${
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
          </div>
          <div className="min-w-0 flex-1">
            <h4 className="font-bold text-compact sm:text-sm leading-tight text-white truncate" title={album.title ?? undefined}>
              {album.title}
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
          <OverflowMenu items={menuItems} label={`Actions for ${album.title}`} />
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
            canReject={isAdmin && !lidarrMode}
            onToast={onToast}
            albumMonitored={album.monitored === true}
            albumCollecting={!!album.collecting_since}
            artistExcluded={artistExcluded || album.excluded === true}
            rowActions={
              isAdmin && !lidarrMode
                ? (t) => [
                    {
                      key: 'search',
                      label: 'Manual search',
                      icon: <ListFilter className="h-3.5 w-3.5" />,
                      onSelect: () =>
                        setSearchTarget({
                          artist: album.artist_name || 'Unknown Artist',
                          album: album.title,
                          title: t.title,
                          itemType: 'track',
                          albumId: album.id,
                          trackId: t.id,
                        }),
                    },
                  ]
                : undefined
            }
            onToggleMonitored={(id, cur) => void handleTrackToggle(id, cur)}
            onRefresh={() => {
              void reload();
              onRefresh?.();
            }}
          />
        </div>
      )}
      {historyOpen && (
        <ItemHistoryModal isOpen onClose={() => setHistoryOpen(false)} entity="album" entityId={String(album.id)} title={album.title ?? ''} canReject={isAdmin && !lidarrMode} onToast={onToast} />
      )}
      <AtHomeModal
        album={atHomeOpen ? album : null}
        onClose={() => setAtHomeOpen(false)}
        onSaved={() => onRefresh?.()}
        onToast={onToast}
      />
      <ExcludeConfirm
        isOpen={excludeOpen}
        scope="album"
        name={album.title ?? 'Album'}
        payload={{ library_album_id: String(album.id) }}
        onClose={() => setExcludeOpen(false)}
        onSuccess={() => {
          if (album.monitored) {
            onToggleAlbumMonitored(album.id, true);
          }
          onRefresh?.();
        }}
        onToast={onToast}
      />
      <ConfirmDialog
        isOpen={removeConfirmOpen}
        title="Remove exclusion?"
        confirmLabel="Remove exclusion"
        onConfirm={() => void handleRemoveExclusion()}
        onCancel={() => setRemoveConfirmOpen(false)}
        busy={removeBusy}
      >
        <p className="text-xs sm:text-sm font-mono text-neutral-300">
          Allow &ldquo;{album.title}&rdquo; again? It stays unmonitored until you monitor it.
        </p>
      </ConfirmDialog>
      <ManualSearchModal
        target={searchTarget}
        onClose={() => setSearchTarget(null)}
        onToast={onToast}
        onGrabbed={() => void reload()}
      />
    </MachinedCard>
  );
};
