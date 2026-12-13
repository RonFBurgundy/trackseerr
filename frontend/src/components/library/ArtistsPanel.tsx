import React, { useCallback, useEffect, useMemo } from 'react';
import { Plus } from 'lucide-react';
import type { ArtistItem } from '@/types/models';
import { getArtistsIndex, getArtistsPaged } from '@/services/libraryService';
import { pagedFetcher } from '@/hooks/useVirtualPagedList';
import { useLibraryCatalog, type LibrarySortOption } from '@/hooks/useLibraryCatalog';
import { useMediaQuery } from '@/hooks/useMediaQuery';
import { useBulkSelection } from '@/hooks/useBulkSelection';
import { useArtistBulkEdit } from '@/hooks/useArtistBulkEdit';
import { useQualityProfiles } from '@/hooks/useQualityProfiles';
import { useMetadataProfiles } from '@/hooks/useMetadataProfiles';
import { ScrubberRail, VirtualGrid } from '@/components/lists';
import { TapeDeckButton } from '@/components/ui';
import { LibrarySortControl } from './LibrarySortControl';
import { LibraryStatusControl, type LibraryStatus } from './LibraryStatusControl';
import { LibraryToolbarPortal, type LibrarySelectAction } from './LibraryToolbarPortal';
import { ArtistTile } from './ArtistTile';
import type { ArtistToolboxHost } from './toolbox';
import { ArtistBulkBar } from './ArtistBulkBar';

const SORT_OPTIONS: ReadonlyArray<LibrarySortOption> = [
  { key: 'name', label: 'Name', defaultDir: 'asc' },
  { key: 'added_at', label: 'Added', defaultDir: 'desc' },
  { key: 'album_count', label: 'Albums', defaultDir: 'desc' },
  { key: 'formed', label: 'Formed', defaultDir: 'asc' },
  { key: 'popularity', label: 'Popularity', defaultDir: 'desc' },
];

/** Exact height under the square art: p-1.5 padding, 16px title, 2px gap, 14px detail line, 2px borders. */
const CAPTION_HEIGHT = 46;

const fetchArtists = pagedFetcher<ArtistItem>(getArtistsPaged);
const getKey = (a: ArtistItem): string | number => a.id;

export interface ArtistsPanelProps {
  query: string;
  monitoredOnly: boolean;
  status: LibraryStatus | null;
  statusFilter: LibraryStatus | null;
  onStatusChange: (status: LibraryStatus | null) => void;
  lidarrMode: boolean;
  isAdmin: boolean;
  /** Changes when the catalog was rebuilt (scan finished); the list reloads. */
  reloadToken: number;
  /** Bumps when background work settles; refreshes visible rows in place. */
  refreshToken?: number;
  onOpenArtist: (artistId: number | string) => void;
  /** Collections exist (native mode). */
  canCollect: boolean;
  /** Opens Batch Rename scoped to this artist. */
  onRenameArtist: (artist: ArtistItem) => void;
  /** Opens Bulk Retag scoped to this artist. */
  onRetagArtist: (artist: ArtistItem) => void;
  /** Opens the "Not on MusicBrainz" list. */
  onOpenMbUnlinked: () => void;
  /** Toolbar slot in the page header row; select and sort render there. */
  toolbarSlot: HTMLElement | null;
  /** Stats footer, rendered after the last row inside the scroll area. */
  footer: React.ReactNode;
  onModeChange: (mode: string | null) => void;
  onToast: (msg: string, tone?: 'ok' | 'error') => void;
  onSelectActionChange: (action: LibrarySelectAction | null) => void;
  facets?: Readonly<Record<string, string | readonly string[]>>;
  onAddArtist?: (initialQuery?: string) => void;
}

/** Artists as a virtualized cover grid with a scrubber; search and sort are server-side. */
export const ArtistsPanel: React.FC<ArtistsPanelProps> = ({
  query,
  monitoredOnly,
  status,
  statusFilter,
  onStatusChange,
  lidarrMode,
  isAdmin,
  reloadToken,
  refreshToken = 0,
  onOpenArtist,
  canCollect,
  onRenameArtist,
  onRetagArtist,
  onOpenMbUnlinked,
  toolbarSlot,
  footer,
  onModeChange,
  onToast,
  onSelectActionChange,
  facets,
  onAddArtist,
}) => {
  const catalogFilters = useMemo<Readonly<Record<string, string | readonly string[]>>>(
    () => ({ ...(facets ?? {}), ...(statusFilter ? { status: statusFilter } : {}) }),
    [facets, statusFilter]
  );
  const { list, index, sortKey, sortDir, changeSort } = useLibraryCatalog<ArtistItem>({
    fetchPage: fetchArtists,
    fetchIndex: getArtistsIndex,
    getKey,
    sortOptions: SORT_OPTIONS,
    query,
    monitoredOnly,
    extraFilters: catalogFilters,
  });
  const phone = useMediaQuery('(max-width: 639px)');
  const { reload, refresh, mode } = list;

  const hasActiveFacets = Boolean(facets && Object.keys(facets).length > 0);
  const facetsJson = JSON.stringify(facets ?? {});

  // Bulk editing is a native-library, admin-only action; Lidarr owns monitoring in its own mode.
  const canBulkEdit = isAdmin && mode !== 'lidarr';
  const selection = useBulkSelection();
  const { toggle: toggleSelected, isSelected, allMatching, active: selecting, exit: exitSelection } = selection;
  const bulk = useArtistBulkEdit(selection, list.total, onToast, reload, JSON.stringify([query, monitoredOnly, statusFilter, facetsJson]));
  const profiles = useQualityProfiles(selecting, onToast);
  const metadataProfiles = useMetadataProfiles(selecting && canBulkEdit, onToast);
  const unfiltered = !query && !monitoredOnly && !statusFilter && !hasActiveFacets;

  // Filters change what "all" would mean in the user's head; drop the selection rather than act on a stale view.
  useEffect(() => {
    exitSelection();
  }, [query, monitoredOnly, statusFilter, facetsJson, exitSelection]);

  useEffect(() => {
    onSelectActionChange(
      canBulkEdit ? { active: selecting, toggle: selecting ? exitSelection : selection.enter } : null
    );
    return () => {
      onSelectActionChange(null);
    };
  }, [canBulkEdit, selecting, exitSelection, selection.enter, onSelectActionChange]);

  useEffect(() => onModeChange(mode), [mode, onModeChange]);
  useEffect(() => {
    if (reloadToken > 0) reload();
  }, [reloadToken, reload]);
  useEffect(() => {
    if (refreshToken > 0) void refresh();
  }, [refreshToken, refresh]);

  const toolboxHost = useMemo<ArtistToolboxHost>(
    () => ({
      isAdmin,
      lidarrMode,
      canCollect,
      onToast,
      onChanged: () => void refresh(),
      onRename: onRenameArtist,
      onRetag: onRetagArtist,
      onOpenMbUnlinked: onOpenMbUnlinked,
    }),
    [isAdmin, lidarrMode, canCollect, onToast, refresh, onRenameArtist, onRetagArtist, onOpenMbUnlinked]
  );

  const renderItem = useCallback(
    (artist: ArtistItem): React.ReactNode => (
      <ArtistTile
        artist={artist}
        monitored={artist.monitored === true}
        onOpen={onOpenArtist}
        toolbox={toolboxHost}
        selection={
          selecting
            ? { checked: isSelected(artist.id), locked: allMatching, onToggle: () => toggleSelected(artist.id) }
            : undefined
        }
      />
    ),
    [onOpenArtist, toolboxHost, selecting, isSelected, allMatching, toggleSelected]
  );

  return (
    <section className="flex min-h-0 flex-col gap-2" aria-label="Artists">
      <LibraryToolbarPortal slot={toolbarSlot}>
        <LibraryStatusControl tab="artists" value={status} onChange={onStatusChange} lidarrMode={lidarrMode} count={list.total} />
        <LibrarySortControl options={SORT_OPTIONS} sortKey={sortKey} sortDir={sortDir} onChange={changeSort} />
      </LibraryToolbarPortal>
      {canBulkEdit && selecting && (
        <ArtistBulkBar
          selection={selection}
          total={list.total}
          canSelectAll={unfiltered}
          edit={bulk}
          profiles={profiles.profiles}
          profilesLoading={profiles.loading}
          metadataProfiles={metadataProfiles.profiles}
          metadataProfilesLoading={metadataProfiles.loading}
        />
      )}
      <VirtualGrid<ArtistItem>
        list={list}
        getKey={getKey}
        renderItem={renderItem}
        fixedColumns={phone ? 3 : undefined}
        minTileWidth={128}
        gap={phone ? 8 : 12}
        captionHeight={CAPTION_HEIGHT}
        emptyMessage={
          hasActiveFacets
            ? 'Nothing in your library matches these filters.'
            : query
            ? 'No artists match your search.'
            : status
            ? 'Nothing matches this status filter.'
            : 'No artists found in library.'
        }
        emptyAction={
          isAdmin && query && onAddArtist ? (
            <TapeDeckButton
              size="sm"
              icon={<Plus className="h-3.5 w-3.5" />}
              onClick={() => onAddArtist(query)}
            >
              Add “{query}” as artist
            </TapeDeckButton>
          ) : undefined
        }
        ariaLabel="Artists"
        rail={<ScrubberRail groups={index.groups} pending={index.pending} ariaLabel="Jump to group" />}
        footer={
          <>
            {isAdmin && query && list.total > 0 && list.total < 3 && onAddArtist && (
              <div className="flex flex-col items-center gap-2 py-4 text-center">
                <p className="font-mono text-xs text-neutral-400">
                  {list.total === 1 ? '1 artist matches your search.' : `${list.total} artists match your search.`}
                </p>
                <TapeDeckButton
                  size="sm"
                  icon={<Plus className="h-3.5 w-3.5" />}
                  onClick={() => onAddArtist(query)}
                >
                  Add “{query}” as artist
                </TapeDeckButton>
              </div>
            )}
            {footer}
          </>
        }
      />
    </section>
  );
};
