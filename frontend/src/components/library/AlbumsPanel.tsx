import React, { useCallback, useEffect, useMemo } from 'react';
import type { AlbumItem } from '@/types/models';
import { getAlbumsIndex, getAlbumsPaged } from '@/services/libraryService';
import { pagedFetcher } from '@/hooks/useVirtualPagedList';
import { useLibraryCatalog, type LibrarySortOption } from '@/hooks/useLibraryCatalog';
import { useMediaQuery } from '@/hooks/useMediaQuery';
import { useSelectAllMatching } from '@/hooks/useSelectAllMatching';
import { useBulkSelection } from '@/hooks/useBulkSelection';
import { useAlbumBulkEdit, type AlbumPhysicalChange } from '@/hooks/useAlbumBulkEdit';
import { useAlbumBulkActions } from '@/hooks/useAlbumBulkActions';
import { useLibraryInProgressView } from '@/hooks/useLibraryInProgress';
import { deriveAlbumLed } from './albumLed';
import { ScrubberRail, VirtualGrid } from '@/components/lists';
import { LibrarySortControl } from './LibrarySortControl';
import { LibraryStatusControl, type LibraryStatus } from './LibraryStatusControl';
import { LibraryToolbarPortal, type LibrarySelectAction } from './LibraryToolbarPortal';
import { AlbumTile } from './AlbumTile';
import { AlbumBulkBar } from './AlbumBulkBar';
import type { AlbumToolboxHost } from './toolbox';

const SORT_OPTIONS: ReadonlyArray<LibrarySortOption> = [
  { key: 'title', label: 'Title', defaultDir: 'asc' },
  { key: 'artist', label: 'Artist', defaultDir: 'asc' },
  { key: 'release_date', label: 'Released', defaultDir: 'desc' },
  { key: 'added_at', label: 'Added', defaultDir: 'desc' },
  { key: 'popularity', label: 'Popularity', defaultDir: 'desc' },
];

/** Exact height under the square art: p-1.5 padding, 16px title, 2px gap, 14px detail line, 2px borders. */
const CAPTION_HEIGHT = 46;

const fetchAlbums = pagedFetcher<AlbumItem>(getAlbumsPaged);
const getKey = (a: AlbumItem): string | number => a.id;

export interface AlbumsPanelProps {
  query: string;
  monitoredOnly: boolean;
  status: LibraryStatus | null;
  statusFilter: LibraryStatus | null;
  onStatusChange: (status: LibraryStatus | null) => void;
  lidarrMode: boolean;
  /** When true, filter to albums that have at least one file on disk. */
  ownedOnly: boolean;
  isAdmin: boolean;
  reloadToken: number;
  /** Bumps when background work settles; refreshes visible rows in place. */
  refreshToken?: number;
  onOpenAlbum: (album: AlbumItem) => void;
  /** Collections exist (native mode). */
  canCollect: boolean;
  /** Opens Manual Import scoped to this album. */
  onImportAlbum: (album: AlbumItem) => void;
  /** Opens Batch Rename scoped to this album. */
  onRenameAlbum: (album: AlbumItem) => void;
  /** Opens Bulk Retag scoped to this album. */
  onRetagAlbum: (album: AlbumItem) => void;
  /** Toolbar slot in the page header row; select and sort render there. */
  toolbarSlot: HTMLElement | null;
  /** Stats footer, rendered after the last row inside the scroll area. */
  footer: React.ReactNode;
  onModeChange: (mode: string | null) => void;
  onToast: (msg: string, tone?: 'ok' | 'error') => void;
  onSelectActionChange: (action: LibrarySelectAction | null) => void;
  facets?: Readonly<Record<string, string | readonly string[]>>;
}

/** Albums as a virtualized cover grid with a scrubber; search and sort are server-side. */
export const AlbumsPanel: React.FC<AlbumsPanelProps> = ({
  query,
  monitoredOnly,
  status,
  statusFilter,
  onStatusChange,
  lidarrMode,
  ownedOnly,
  isAdmin,
  reloadToken,
  refreshToken = 0,
  onOpenAlbum,
  canCollect,
  onImportAlbum,
  onRenameAlbum,
  onRetagAlbum,
  toolbarSlot,
  footer,
  onModeChange,
  onToast,
  onSelectActionChange,
  facets,
}) => {
  const catalogFilters = useMemo<Readonly<Record<string, string | readonly string[]>>>(
    () => ({
      ...(facets ?? {}),
      ...(ownedOnly && !statusFilter && !monitoredOnly ? { has_file: 'true' } : {}),
      ...(statusFilter ? { status: statusFilter } : {}),
    }),
    [facets, ownedOnly, statusFilter, monitoredOnly]
  );
  const { list, index, sortKey, sortDir, changeSort } = useLibraryCatalog<AlbumItem>({
    fetchPage: fetchAlbums,
    fetchIndex: getAlbumsIndex,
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

  const canBulkEdit = isAdmin && mode !== 'lidarr';
  const selection = useBulkSelection();
  const { toggle: toggleSelected, isSelected, active: selecting, exit: exitSelection, selectKeys } = selection;
  const bulk = useAlbumBulkEdit(onToast);
  const afterBulkChange = useCallback((): void => reload(), [reload]);
  const bulkActions = useAlbumBulkActions(Array.from(selection.selected), onToast, afterBulkChange);
  const filters = useMemo<Record<string, string | readonly string[]>>(
    () => ({
      ...catalogFilters,
      q: query.trim(),
      monitored_only: monitoredOnly ? 'true' : '',
    }),
    [query, monitoredOnly, catalogFilters]
  );
  const selectAll = useSelectAllMatching<AlbumItem>(getAlbumsPaged, getKey, filters, 'title', onToast);
  const { collect: collectAllIds } = selectAll;

  const handleSelectAll = useCallback(async (): Promise<void> => {
    const keys = await collectAllIds();
    if (keys) selectKeys(keys);
  }, [collectAllIds, selectKeys]);

  useEffect(() => {
    exitSelection();
  }, [query, monitoredOnly, ownedOnly, statusFilter, facetsJson, exitSelection]);

  useEffect(() => {
    onSelectActionChange(
      canBulkEdit ? { active: selecting, toggle: selecting ? exitSelection : selection.enter } : null
    );
    return () => {
      onSelectActionChange(null);
    };
  }, [canBulkEdit, selecting, exitSelection, selection.enter, onSelectActionChange]);

  const handleBulkApply = useCallback(
    async (monitored: boolean): Promise<boolean> => {
      const ok = await bulk.apply(Array.from(selection.selected), monitored);
      if (ok) reload();
      return ok;
    },
    [bulk, selection.selected, reload]
  );

  const handleBulkPhysical = useCallback(
    async (change: AlbumPhysicalChange): Promise<boolean> => {
      const ok = await bulk.applyPhysical(Array.from(selection.selected), change);
      if (ok) reload();
      return ok;
    },
    [bulk, selection.selected, reload]
  );

  useEffect(() => onModeChange(mode), [mode, onModeChange]);
  useEffect(() => {
    if (reloadToken > 0) reload();
  }, [reloadToken, reload]);
  useEffect(() => {
    if (refreshToken > 0) void refresh();
  }, [refreshToken, refresh]);

  const { isAlbumActive } = useLibraryInProgressView();

  const toolboxHost = useMemo<AlbumToolboxHost>(
    () => ({
      isAdmin,
      lidarrMode,
      canCollect,
      onToast,
      onChanged: () => void refresh(),
      onOpenAlbum,
      onImport: onImportAlbum,
      onRename: onRenameAlbum,
      onRetag: onRetagAlbum,
    }),
    [isAdmin, lidarrMode, canCollect, onToast, refresh, onOpenAlbum, onImportAlbum, onRenameAlbum, onRetagAlbum]
  );

  const renderItem = useCallback(
    (album: AlbumItem): React.ReactNode => (
      <AlbumTile
        album={album}
        ledState={deriveAlbumLed(album, isAlbumActive(album.id))}
        onOpen={onOpenAlbum}
        toolbox={toolboxHost}
        selection={
          selecting ? { checked: isSelected(album.id), locked: false, onToggle: () => toggleSelected(album.id) } : undefined
        }
      />
    ),
    [onOpenAlbum, toolboxHost, selecting, isSelected, toggleSelected, isAlbumActive]
  );

  return (
    <section className="flex min-h-0 flex-col gap-2" aria-label="Albums">
      <LibraryToolbarPortal slot={toolbarSlot}>
        <LibraryStatusControl tab="albums" value={status} onChange={onStatusChange} lidarrMode={lidarrMode} count={list.total} />
        <LibrarySortControl options={SORT_OPTIONS} sortKey={sortKey} sortDir={sortDir} onChange={changeSort} />
      </LibraryToolbarPortal>
      {canBulkEdit && selecting && (
        <AlbumBulkBar
          count={selection.selected.size}
          busy={bulk.busy}
          selectBusy={selectAll.busy}
          selectLabel={
            hasActiveFacets || query || monitoredOnly || ownedOnly || statusFilter
              ? `All ${list.total.toLocaleString()} matching albums`
              : `All ${list.total.toLocaleString()} albums`
          }
          onSelectAll={() => void handleSelectAll()}
          onClear={selection.clear}
          onDone={exitSelection}
          onApply={handleBulkApply}
          onApplyPhysical={handleBulkPhysical}
          actions={bulkActions}
        />
      )}
      <VirtualGrid<AlbumItem>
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
            ? 'No albums match your search.'
            : status
            ? 'Nothing matches this status filter.'
            : ownedOnly
            ? 'No owned albums match \u2014 turn off Owned only in the \u22ef menu to include albums you don\u2019t have'
            : 'No albums found in library.'
        }
        ariaLabel="Albums"
        rail={<ScrubberRail groups={index.groups} pending={index.pending} ariaLabel="Jump to group" />}
        footer={footer}
      />
    </section>
  );
};
