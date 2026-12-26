import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { Columns3 } from 'lucide-react';
import type { ListSortDir } from '@/types/activity';
import type { AlbumItem, TrackItem } from '@/types/models';
import { getTracksPaged } from '@/services/libraryService';
import { type ListKey } from '@/hooks/useVirtualPagedList';
import { OUTLINE_ARTIST_SORT_OPTIONS } from '@/hooks/useTracksOutlineData';
import { useBulkSelection } from '@/hooks/useBulkSelection';
import { useTrackBulkEdit } from '@/hooks/useTrackBulkEdit';
import { useSelectAllMatching } from '@/hooks/useSelectAllMatching';
import { useMediaQuery } from '@/hooks/useMediaQuery';
import {
  LOCKED_TRACK_COLUMNS,
  PHONE_DETAIL_OPTIONS,
  useTracksViewPrefs,
} from '@/hooks/useTracksViewPrefs';
import { OverflowMenu, type OverflowMenuItem } from '@/components/ui';
import type { UseIssuesReturn } from '@/hooks/useIssues';
import { LibrarySortControl } from './LibrarySortControl';
import { LibraryStatusControl, type LibraryStatus } from './LibraryStatusControl';
import { LibraryToolbarPortal, type LibrarySelectAction, type LibrarySortAction } from './LibraryToolbarPortal';
import { AlbumBulkBar } from './AlbumBulkBar';
import { TracksOutline } from './TracksOutline';
import { TracksOutlineMobile } from './TracksOutlineMobile';
import { TRACK_COLUMN_DEFS } from './tracksColumns';
import { type TrackToolboxHost } from './toolbox';

const getKey = (t: TrackItem): string | number => t.id;

export interface TracksPanelProps {
  query: string;
  monitoredOnly: boolean;
  status: LibraryStatus | null;
  statusFilter: LibraryStatus | null;
  onStatusChange: (status: LibraryStatus | null) => void;
  lidarrMode: boolean;
  /** When true, filter to tracks that have a file on disk. */
  ownedOnly: boolean;
  isAdmin: boolean;
  reloadToken: number;
  /** Bumps when background work settles; refreshes visible rows in place. */
  refreshToken?: number;
  onToggleArtistMonitored: (artistId: number | string, monitored: boolean) => Promise<void>;
  onToggleAlbumMonitored: (albumId: number | string, monitored: boolean) => Promise<void>;
  onToggleMonitored: (trackId: number | string, monitored: boolean) => Promise<void>;
  /** Toolbar slot in the page header row; status, sort (phone) and columns/row details render there. */
  toolbarSlot: HTMLElement | null;
  /** Stats footer, rendered right after the list. */
  footer: React.ReactNode;
  onToast: (msg: string, tone?: 'ok' | 'error') => void;
  onSelectActionChange: (action: LibrarySelectAction | null) => void;
  onSortActionChange: (action: LibrarySortAction | null) => void;
  facets?: Readonly<Record<string, string | readonly string[]>>;
  onOpenArtist: (artistId: string) => void;
  onOpenAlbum: (albumId: string) => void;
  onImportAlbum?: (album: AlbumItem) => void;
  onRenameAlbum?: (album: AlbumItem) => void;
  onRetagAlbum?: (album: AlbumItem) => void;
  onRenameArtist?: (artistId: string) => void;
  onRetagArtist?: (artistId: string) => void;
  /** The reader's issue list; lets a song's ⋮ report a problem. */
  issues?: UseIssuesReturn;
}

/** Desktop & Phone: Artist > Album > Song outline with responsive layout and bulk selection. */
export const TracksPanel: React.FC<TracksPanelProps> = ({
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
  onToggleArtistMonitored,
  onToggleAlbumMonitored,
  onToggleMonitored,
  toolbarSlot,
  footer,
  onToast,
  onSelectActionChange,
  onSortActionChange,
  facets,
  onOpenArtist,
  onOpenAlbum,
  onImportAlbum,
  onRenameAlbum,
  onRetagAlbum,
  onRenameArtist,
  onRetagArtist,
  issues,
}) => {
  const isDesktop = useMediaQuery('(min-width: 1024px)');
  const {
    prefs,
    toggleColumn,
    togglePhoneDetail,
    setArtistArt,
    setAlbumArt,
    resetColumns,
    resetPhoneDetails,
  } = useTracksViewPrefs();
  const [artistTotal, setArtistTotal] = useState<number>(0);
  const [allMatchingCount, setAllMatchingCount] = useState<number | null>(null);
  const [outlineReload, setOutlineReload] = useState<number>(0);
  const [phoneSort, setPhoneSort] = useState<{ key: string; dir: ListSortDir }>({
    key: OUTLINE_ARTIST_SORT_OPTIONS[0].key,
    dir: OUTLINE_ARTIST_SORT_OPTIONS[0].defaultDir,
  });

  const catalogFilters = useMemo<Readonly<Record<string, string | readonly string[]>>>(
    () => ({
      ...(facets ?? {}),
      ...(ownedOnly && !statusFilter && !monitoredOnly ? { has_file: 'true' } : {}),
      ...(statusFilter ? { status: statusFilter } : {}),
    }),
    [facets, ownedOnly, statusFilter, monitoredOnly]
  );

  const hasActiveFacets = Boolean(facets && Object.keys(facets).length > 0);
  const facetsJson = JSON.stringify(facets ?? {});

  // Track bulk edit is native-only: the route answers 409 when Lidarr manages the library.
  const canBulkEdit = isAdmin && !lidarrMode;
  const selection = useBulkSelection();
  const { active: selecting, exit: exitSelection, selectKeys, clear: clearSelection } = selection;
  const bulk = useTrackBulkEdit(onToast);
  const filters = useMemo<Record<string, string | readonly string[]>>(
    () => ({
      ...catalogFilters,
      q: query.trim(),
      monitored_only: monitoredOnly ? 'true' : '',
    }),
    [query, monitoredOnly, catalogFilters]
  );
  const selectAll = useSelectAllMatching<TrackItem>(getTracksPaged, getKey, filters, 'title', onToast);
  const { collect: collectAllIds } = selectAll;

  useEffect(() => {
    setAllMatchingCount(null);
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

  const handleSelectAll = useCallback(async (): Promise<void> => {
    const keys = await collectAllIds();
    if (keys) {
      setAllMatchingCount(keys.length);
      selectKeys(keys);
    }
  }, [collectAllIds, selectKeys]);

  const handleClearSelection = useCallback((): void => {
    setAllMatchingCount(null);
    clearSelection();
  }, [clearSelection]);

  const handleSetTrackSelection = useCallback(
    (keys: Iterable<ListKey>): void => {
      setAllMatchingCount(null);
      selectKeys(keys);
    },
    [selectKeys]
  );

  const handleBulkApply = useCallback(
    async (monitored: boolean): Promise<boolean> => {
      const ok = await bulk.apply(Array.from(selection.selected), monitored);
      if (ok) {
        setOutlineReload((v) => v + 1);
      }
      return ok;
    },
    [bulk, selection.selected]
  );

  const handlePhoneSortChange = useCallback((key: string, dir?: ListSortDir): void => {
    setPhoneSort((prev) => {
      if (dir !== undefined) return { key, dir };
      if (key === prev.key) return { key, dir: prev.dir === 'asc' ? 'desc' : 'asc' };
      const opt = OUTLINE_ARTIST_SORT_OPTIONS.find((o) => o.key === key);
      return { key, dir: opt?.defaultDir ?? 'asc' };
    });
  }, []);

  useEffect(() => {
    onSortActionChange({
      options: OUTLINE_ARTIST_SORT_OPTIONS,
      sortKey: phoneSort.key,
      sortDir: phoneSort.dir,
      onChange: handlePhoneSortChange,
    });
    return () => {
      onSortActionChange(null);
    };
  }, [phoneSort.key, phoneSort.dir, handlePhoneSortChange, onSortActionChange]);

  const columnMenuItems = useMemo<OverflowMenuItem[]>(() => {
    const items: OverflowMenuItem[] = [
      { key: 'heading-columns', label: 'Show columns', heading: true, onSelect: () => {} },
    ];
    for (const def of TRACK_COLUMN_DEFS) {
      if (def.key === 'art') continue;
      const locked = LOCKED_TRACK_COLUMNS.has(def.key);
      items.push({
        key: def.key,
        label: def.label,
        checked: locked || prefs.columns.includes(def.key),
        disabled: locked,
        keepOpen: true,
        onSelect: () => toggleColumn(def.key),
      });
    }
    items.push(
      { key: 'heading-art', label: 'Art', heading: true, onSelect: () => {} },
      {
        key: 'artist-art',
        label: 'Artist art',
        checked: prefs.artistArt,
        keepOpen: true,
        onSelect: () => setArtistArt(!prefs.artistArt),
      },
      {
        key: 'album-art',
        label: 'Album art',
        checked: prefs.albumArt,
        keepOpen: true,
        onSelect: () => setAlbumArt(!prefs.albumArt),
      },
      {
        key: 'reset-columns',
        label: 'Reset columns',
        onSelect: resetColumns,
      }
    );
    return items;
  }, [prefs.columns, prefs.artistArt, prefs.albumArt, toggleColumn, setArtistArt, setAlbumArt, resetColumns]);

  const phoneMenuItems = useMemo<OverflowMenuItem[]>(() => {
    const items: OverflowMenuItem[] = [
      { key: 'heading-rows', label: 'Show on rows', heading: true, onSelect: () => {} },
    ];
    for (const opt of PHONE_DETAIL_OPTIONS) {
      items.push({
        key: opt.key,
        label: opt.label,
        checked: prefs.phoneDetails.includes(opt.key),
        keepOpen: true,
        onSelect: () => togglePhoneDetail(opt.key),
      });
    }
    items.push(
      { key: 'heading-art', label: 'Art', heading: true, onSelect: () => {} },
      {
        key: 'artist-art',
        label: 'Artist art',
        checked: prefs.artistArt,
        keepOpen: true,
        onSelect: () => setArtistArt(!prefs.artistArt),
      },
      {
        key: 'album-art',
        label: 'Album art',
        checked: prefs.albumArt,
        keepOpen: true,
        onSelect: () => setAlbumArt(!prefs.albumArt),
      },
      {
        key: 'reset-phone-details',
        label: 'Reset',
        onSelect: resetPhoneDetails,
      }
    );
    return items;
  }, [
    prefs.phoneDetails,
    prefs.artistArt,
    prefs.albumArt,
    togglePhoneDetail,
    setArtistArt,
    setAlbumArt,
    resetPhoneDetails,
  ]);

  const tableHost = useMemo<TrackToolboxHost>(
    () => ({
      isAdmin,
      lidarrMode,
      canCollect: !lidarrMode,
      onToast,
      onChanged: () => setOutlineReload((v) => v + 1),
      onOpenAlbum,
      onOpenArtist,
      issues,
    }),
    [isAdmin, lidarrMode, onToast, onOpenAlbum, onOpenArtist, issues]
  );

  return (
    <section className="flex min-h-0 flex-col gap-2" aria-label="Tracks">
      <LibraryToolbarPortal slot={toolbarSlot}>
        <LibraryStatusControl
          tab="tracks"
          value={status}
          onChange={onStatusChange}
          lidarrMode={lidarrMode}
          count={artistTotal}
        />
        {!isDesktop && (
          <LibrarySortControl
            options={OUTLINE_ARTIST_SORT_OPTIONS}
            sortKey={phoneSort.key}
            sortDir={phoneSort.dir}
            onChange={handlePhoneSortChange}
          />
        )}
        <OverflowMenu
          items={isDesktop ? columnMenuItems : phoneMenuItems}
          label={isDesktop ? 'Columns' : 'Show on rows'}
          triggerIcon={<Columns3 className="h-4 w-4" />}
        />
      </LibraryToolbarPortal>
      {canBulkEdit && selecting && (
        <AlbumBulkBar
          noun="tracks"
          count={selection.selected.size}
          busy={bulk.busy}
          selectBusy={selectAll.busy}
          selectLabel={
            hasActiveFacets || query || monitoredOnly || ownedOnly || statusFilter
              ? 'All matching tracks'
              : 'All tracks'
          }
          onSelectAll={() => void handleSelectAll()}
          onClear={handleClearSelection}
          onDone={exitSelection}
          onApply={handleBulkApply}
        />
      )}
      {isDesktop ? (
        <TracksOutline
          query={query}
          monitoredOnly={monitoredOnly}
          ownedOnly={ownedOnly}
          status={status}
          statusFilter={statusFilter}
          facets={facets}
          reloadToken={reloadToken + outlineReload}
          refreshToken={refreshToken}
          columnKeys={prefs.columns}
          artistArt={prefs.artistArt}
          albumArt={prefs.albumArt}
          isAdmin={isAdmin}
          lidarrMode={lidarrMode}
          canBulkEdit={canBulkEdit}
          selecting={canBulkEdit && selecting}
          selectedTrackIds={selection.selected}
          onEnterSelection={selection.enter}
          onToggleTrackSelection={selection.toggle}
          onSetTrackSelection={handleSetTrackSelection}
          onSelectAllTracks={() => void handleSelectAll()}
          onClearSelection={handleClearSelection}
          selectAllBusy={selectAll.busy}
          allMatchingCount={allMatchingCount}
          onToggleArtistMonitored={onToggleArtistMonitored}
          onToggleAlbumMonitored={onToggleAlbumMonitored}
          onToggleTrackMonitored={onToggleMonitored}
          onToast={onToast}
          toolboxHost={tableHost}
          onOpenArtist={onOpenArtist}
          onOpenAlbum={onOpenAlbum}
          onImportAlbum={onImportAlbum}
          onRenameAlbum={onRenameAlbum}
          onRetagAlbum={onRetagAlbum}
          onRenameArtist={onRenameArtist}
          onRetagArtist={onRetagArtist}
          footer={footer}
          onTotalChange={setArtistTotal}
        />
      ) : (
        <TracksOutlineMobile
          query={query}
          monitoredOnly={monitoredOnly}
          ownedOnly={ownedOnly}
          status={status}
          statusFilter={statusFilter}
          facets={facets}
          reloadToken={reloadToken + outlineReload}
          refreshToken={refreshToken}
          artistSort={phoneSort}
          phoneDetails={prefs.phoneDetails}
          artistArt={prefs.artistArt}
          albumArt={prefs.albumArt}
          isAdmin={isAdmin}
          lidarrMode={lidarrMode}
          canBulkEdit={canBulkEdit}
          selecting={canBulkEdit && selecting}
          selectedTrackIds={selection.selected}
          onToggleTrackSelection={selection.toggle}
          onSetTrackSelection={handleSetTrackSelection}
          allMatchingCount={allMatchingCount}
          onToggleArtistMonitored={onToggleArtistMonitored}
          onToggleAlbumMonitored={onToggleAlbumMonitored}
          onToggleTrackMonitored={onToggleMonitored}
          onToast={onToast}
          toolboxHost={tableHost}
          onOpenArtist={onOpenArtist}
          onOpenAlbum={onOpenAlbum}
          onImportAlbum={onImportAlbum}
          onRenameAlbum={onRenameAlbum}
          onRetagAlbum={onRetagAlbum}
          onRenameArtist={onRenameArtist}
          onRetagArtist={onRetagArtist}
          footer={footer}
          onTotalChange={setArtistTotal}
        />
      )}
    </section>
  );
};
