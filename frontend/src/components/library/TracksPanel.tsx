import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { Columns3 } from 'lucide-react';
import type { TrackItem } from '@/types/models';
import { getTracksIndex, getTracksPaged } from '@/services/libraryService';
import { errorMessage } from '@/services/apiClient';
import { pagedFetcher } from '@/hooks/useVirtualPagedList';
import { useLibraryCatalog, type LibrarySortOption } from '@/hooks/useLibraryCatalog';
import { useLibraryInProgressView } from '@/hooks/useLibraryInProgress';
import { useMonitoredOverrides } from '@/hooks/useMonitoredOverrides';
import { useBulkSelection } from '@/hooks/useBulkSelection';
import { useTrackBulkEdit } from '@/hooks/useTrackBulkEdit';
import { useSelectAllMatching } from '@/hooks/useSelectAllMatching';
import { useMediaQuery } from '@/hooks/useMediaQuery';
import { useTracksViewPrefs } from '@/hooks/useTracksViewPrefs';
import {
  FlatList,
  ScrubberRail,
  formatBytes,
  formatDateTime,
  orDash,
  type FlatListColumn,
} from '@/components/lists';
import { formatDuration } from '@/components/system/formatters';
import {
  MonitorLed,
  OverflowMenu,
  SegmentedChoice,
  StatusChip,
  TactileSwitch,
  TapeDeckButton,
  deriveStatusLed,
  type OverflowMenuItem,
  type SegmentedChoiceOption,
} from '@/components/ui';
import type { UseIssuesReturn } from '@/hooks/useIssues';
import { LibrarySortControl } from './LibrarySortControl';
import { LibraryStatusControl, type LibraryStatus } from './LibraryStatusControl';
import { LibraryToolbarPortal, type LibrarySelectAction } from './LibraryToolbarPortal';
import { AlbumBulkBar } from './AlbumBulkBar';
import { getQualityBadge } from './trackFormat';
import { TrackAlbumHeader } from './TrackAlbumHeader';
import { TracksArtistOutline } from './TracksArtistOutline';
import { TRACK_COLUMN_DEFS, buildTrackColumns } from './tracksColumns';
import { Toolbox, type TrackToolboxHost } from './toolbox';

const SORT_OPTIONS: ReadonlyArray<LibrarySortOption> = [
  { key: 'title', label: 'Title', defaultDir: 'asc' },
  { key: 'duration', label: 'Time', defaultDir: 'asc' },
  { key: 'artist', label: 'Artist', defaultDir: 'asc' },
  { key: 'album', label: 'Album', defaultDir: 'asc' },
  { key: 'year', label: 'Year', defaultDir: 'desc' },
  { key: 'popularity', label: 'Popularity', defaultDir: 'desc' },
  { key: 'added_at', label: 'Added', defaultDir: 'desc' },
  { key: 'size_bytes', label: 'Size', defaultDir: 'desc' },
];

const ALBUMS_SORT_KEYS: ReadonlySet<string> = new Set(['artist', 'album', 'year']);

const ALBUMS_SORT_OPTIONS: ReadonlyArray<LibrarySortOption> = SORT_OPTIONS.filter((o) =>
  ALBUMS_SORT_KEYS.has(o.key)
);

const SHOW_OPTIONS: ReadonlyArray<SegmentedChoiceOption> = [
  { id: 'songs', label: 'Songs' },
  { id: 'albums', label: 'Albums' },
  { id: 'artists', label: 'Artists' },
];

const fetchTracks = pagedFetcher<TrackItem>(getTracksPaged);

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
  onToggleMonitored: (trackId: number | string, monitored: boolean) => Promise<void>;
  /** Toolbar slot in the page header row; select and sort render there. */
  toolbarSlot: HTMLElement | null;
  /** Stats footer, rendered right after the list. */
  footer: React.ReactNode;
  onToast: (msg: string, tone?: 'ok' | 'error') => void;
  onSelectActionChange: (action: LibrarySelectAction | null) => void;
  facets?: Readonly<Record<string, string | readonly string[]>>;
  onOpenArtist: (artistId: string) => void;
  onOpenAlbum: (albumId: string) => void;
  /** The reader's issue list; lets a song's ⋮ report a problem. */
  issues?: UseIssuesReturn;
}

/** Every track as a virtualized table with a scrubber (native library only). */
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
  onToggleMonitored,
  toolbarSlot,
  footer,
  onToast,
  onSelectActionChange,
  facets,
  onOpenArtist,
  onOpenAlbum,
  issues,
}) => {
  const isDesktop = useMediaQuery('(min-width: 1024px)');
  const { prefs, setShow, toggleColumn, setArt, resetColumns } = useTracksViewPrefs();
  const albumsMode = isDesktop && prefs.show === 'albums';
  const artistsMode = isDesktop && prefs.show === 'artists';
  const [artistTotal, setArtistTotal] = useState<number>(0);
  const [collapsedAlbums, setCollapsedAlbums] = useState<ReadonlySet<string>>(() => new Set());
  const { isTrackActive } = useLibraryInProgressView();
  const catalogFilters = useMemo<Readonly<Record<string, string | readonly string[]>>>(
    () => ({
      ...(facets ?? {}),
      ...(ownedOnly && !statusFilter && !monitoredOnly ? { has_file: 'true' } : {}),
      ...(statusFilter ? { status: statusFilter } : {}),
    }),
    [facets, ownedOnly, statusFilter, monitoredOnly]
  );
  const { list, index, sortKey, sortDir, changeSort } = useLibraryCatalog<TrackItem>({
    fetchPage: fetchTracks,
    fetchIndex: getTracksIndex,
    getKey,
    sortOptions: SORT_OPTIONS,
    query,
    monitoredOnly,
    extraFilters: catalogFilters,
    persistKey: 'library:tracks',
  });
  const overrides = useMonitoredOverrides();
  const { refresh, reload } = list;

  const hasActiveFacets = Boolean(facets && Object.keys(facets).length > 0);
  const facetsJson = JSON.stringify(facets ?? {});

  // Track bulk edit is native-only: the route answers 409 when Lidarr manages the library.
  const canBulkEdit = isAdmin && list.mode !== 'lidarr';
  const selection = useBulkSelection();
  const { active: selecting, exit: exitSelection, selectKeys } = selection;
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
    if (albumsMode && !ALBUMS_SORT_KEYS.has(sortKey)) {
      changeSort('artist', 'asc');
    }
  }, [albumsMode, sortKey, changeSort]);

  useEffect(() => {
    setCollapsedAlbums(new Set());
  }, [query, monitoredOnly, ownedOnly, statusFilter, facetsJson, sortKey, sortDir, albumsMode]);

  useEffect(() => {
    exitSelection();
  }, [query, monitoredOnly, ownedOnly, statusFilter, facetsJson, exitSelection]);

  useEffect(() => {
    onSelectActionChange(
      canBulkEdit && !artistsMode ? { active: selecting, toggle: selecting ? exitSelection : selection.enter } : null
    );
    return () => {
      onSelectActionChange(null);
    };
  }, [canBulkEdit, artistsMode, selecting, exitSelection, selection.enter, onSelectActionChange]);

  const handleSelectAll = useCallback(async (): Promise<void> => {
    const keys = await collectAllIds();
    if (keys) selectKeys(keys);
  }, [collectAllIds, selectKeys]);

  const handleBulkApply = useCallback(
    async (monitored: boolean): Promise<boolean> => {
      const ok = await bulk.apply(Array.from(selection.selected), monitored);
      if (ok) reload();
      return ok;
    },
    [bulk, selection.selected, reload]
  );

  useEffect(() => {
    if (reloadToken > 0) reload();
  }, [reloadToken, reload]);
  useEffect(() => {
    if (refreshToken > 0) void refresh();
  }, [refreshToken, refresh]);

  const handleToggle = useCallback(
    async (trackId: number | string, next: boolean): Promise<void> => {
      try {
        await onToggleMonitored(trackId, next);
        overrides.set(trackId, next);
        await refresh();
      } catch (err: unknown) {
        onToast(errorMessage(err, 'Failed to update monitoring'), 'error');
      } finally {
        overrides.clear(trackId);
      }
    },
    [overrides, onToggleMonitored, refresh, onToast]
  );

  const onSortChange = useCallback(
    (key: string, dir: 'asc' | 'desc') => changeSort(key, dir),
    [changeSort]
  );

  const columns = useMemo<FlatListColumn<TrackItem>[]>(() => {
    if (isDesktop) {
      const visible = albumsMode ? prefs.columns.filter((c) => c !== 'album') : prefs.columns;
      const cols = buildTrackColumns(visible, {
        art: albumsMode ? false : prefs.art,
        onOpenArtist,
        onOpenAlbum,
      });
      if (!albumsMode) return cols;
      return cols.map((col) =>
        col.sortable && !ALBUMS_SORT_KEYS.has(col.key) ? { ...col, sortable: false } : col
      );
    }
    return [
      {
        key: 'title',
        label: 'Title',
        sortable: true,
        width: 'minmax(0,1.4fr)',
        mobile: 'title',
        render: (t) => orDash(t.title),
      },
      {
        key: 'artist',
        label: 'Artist',
        sortable: true,
        width: 'minmax(0,1fr)',
        mobile: 'sub',
        render: (t) => orDash(t.artist_name),
      },
      {
        key: 'album',
        label: 'Album',
        sortable: true,
        width: 'minmax(0,1fr)',
        mobile: 'sub',
        render: (t) => orDash(t.album_title),
      },
      {
        key: 'quality',
        label: 'Quality',
        width: '130px',
        mobile: 'end',
        render: (t) => {
          const badge = getQualityBadge(t, undefined, t.album_collecting === true);
          return <StatusChip tone={badge.tone} title={badge.title}>{badge.label}</StatusChip>;
        },
      },
      {
        key: 'size_bytes',
        label: 'Size',
        sortable: true,
        width: '90px',
        hideOnMobile: true,
        render: (t) => (t.file?.size_bytes ? formatBytes(t.file.size_bytes) : '-'),
      },
      {
        key: 'added_at',
        label: 'Added',
        sortable: true,
        width: '150px',
        xlOnly: true,
        hideOnMobile: true,
        render: (t) => formatDateTime(t.created_at),
      },
    ];
  }, [isDesktop, albumsMode, prefs.columns, prefs.art, onOpenArtist, onOpenAlbum]);

  const toggleAlbumCollapsed = useCallback((albumKey: string): void => {
    setCollapsedAlbums((prev) => {
      const next = new Set(prev);
      if (next.has(albumKey)) next.delete(albumKey);
      else next.add(albumKey);
      return next;
    });
  }, []);

  const groupHeader = useCallback(
    (t: TrackItem, prev: TrackItem | undefined): React.ReactNode | null => {
      if (prev !== undefined && prev.album_id === t.album_id) return null;
      const albumKey = String(t.album_id);
      return (
        <TrackAlbumHeader
          track={t}
          collapsed={collapsedAlbums.has(albumKey)}
          onToggle={() => toggleAlbumCollapsed(albumKey)}
          onOpenAlbum={onOpenAlbum}
          onOpenArtist={onOpenArtist}
        />
      );
    },
    [collapsedAlbums, toggleAlbumCollapsed, onOpenAlbum, onOpenArtist]
  );

  const rowHidden = useCallback(
    (t: TrackItem): boolean => collapsedAlbums.has(String(t.album_id)),
    [collapsedAlbums]
  );

  const columnMenuItems = useMemo<OverflowMenuItem[]>(() => {
    const items: OverflowMenuItem[] = [
      { key: 'heading-columns', label: 'Show columns', heading: true, onSelect: () => {} },
    ];
    for (const def of TRACK_COLUMN_DEFS) {
      if (def.key === 'art' || def.key === 'title') continue;
      items.push({
        key: def.key,
        label: def.label,
        checked: prefs.columns.includes(def.key),
        keepOpen: true,
        onSelect: () => toggleColumn(def.key),
      });
    }
    items.push({
      key: 'reset-columns',
      label: 'Reset columns',
      onSelect: resetColumns,
    });
    return items;
  }, [prefs.columns, toggleColumn, resetColumns]);

  const resolveMonitored = useCallback(
    (t: TrackItem): boolean | null => overrides.resolve(t.id, t.monitored ?? null),
    [overrides]
  );

  // The desktop table has its own monitor switch; phones get Monitored as the first row of the toolbox.
  const tableHost = useMemo<TrackToolboxHost>(
    () => ({
      isAdmin,
      lidarrMode,
      canCollect: !lidarrMode,
      onToast,
      onChanged: () => void refresh(),
      onOpenAlbum,
      onOpenArtist,
      issues,
    }),
    [isAdmin, lidarrMode, onToast, refresh, onOpenAlbum, onOpenArtist, issues]
  );
  const phoneHost = useMemo<TrackToolboxHost>(
    () => ({
      ...tableHost,
      resolveMonitored,
      onToggleMonitored: (t) => void handleToggle(t.id, !(resolveMonitored(t) === true)),
    }),
    [tableHost, resolveMonitored, handleToggle]
  );

  const rowActions = useCallback(
    (t: TrackItem): React.ReactNode => {
      const isExcluded = t.excluded === true;
      const monitored = resolveMonitored(t);
      const active = isTrackActive(t);
      const hasFile = Boolean(t.has_file || t.file);
      // Unknown (Lidarr mode may not report it): no indicator at all rather than a false "Unmonitored".
      const showState = monitored !== null || isExcluded || active || hasFile;
      const exclusionTooltip = isExcluded
        ? `${t.exclusion_reason || 'Excluded'}. Remove the exclusion to monitor it.`
        : undefined;
      return (
        <div className="flex items-center justify-end gap-2">
          {showState && (
            <MonitorLed
              state={deriveStatusLed({
                monitored,
                excluded: isExcluded,
                total: 1,
                files: hasFile ? 1 : 0,
                cutoffUnmet: t.file?.cutoff_met === false ? 1 : 0,
                inProgress: active,
                collecting: t.album_collecting === true,
              })}
            />
          )}
          {isAdmin && showState && (
            <TactileSwitch
              checked={!isExcluded && monitored === true}
              disabled={isExcluded}
              variant={isExcluded ? 'danger' : 'default'}
              onChange={(val) => void handleToggle(t.id, val)}
              title={exclusionTooltip ?? (monitored ? 'Monitored' : 'Unmonitored')}
              ariaLabel={isExcluded ? `Excluded: ${t.title}` : `Monitor ${t.title}`}
            />
          )}
          <Toolbox
            entity="track"
            item={t}
            context="tracks-tab"
            host={tableHost}
            compact
            label={`Tools for ${t.title ?? 'song'}`}
          />
        </div>
      );
    },
    [resolveMonitored, isTrackActive, isAdmin, handleToggle, tableHost]
  );

  const rowMenuNode = useCallback(
    (t: TrackItem): React.ReactNode => (
      <Toolbox
        entity="track"
        item={t}
        context="tracks-tab"
        host={phoneHost}
        label={`Actions for ${t.title ?? 'track'}`}
      />
    ),
    [phoneHost]
  );

  const rowMonitor = useCallback(
    (t: TrackItem): React.ReactNode => {
      const isExcluded = t.excluded === true;
      const monitored = overrides.resolve(t.id, t.monitored ?? null);
      const active = isTrackActive(t);
      const hasFile = Boolean(t.has_file || t.file);
      if (monitored === null && !isExcluded && !active && !hasFile) return null;
      return (
        <div className="flex items-center shrink-0">
          <MonitorLed
            state={deriveStatusLed({
              monitored,
              excluded: isExcluded,
              total: 1,
              files: hasFile ? 1 : 0,
              cutoffUnmet: t.file?.cutoff_met === false ? 1 : 0,
              inProgress: active,
              collecting: t.album_collecting === true,
            })}
          />
        </div>
      );
    },
    [overrides, isTrackActive]
  );

  const rowDetails = useCallback((t: TrackItem): React.ReactNode | null => {
    const details: { label: string; value: string; breakAll?: boolean }[] = [];
    if (t.album_title) details.push({ label: 'Album', value: t.album_title });
    if (t.artist_name) details.push({ label: 'Artist', value: t.artist_name });
    if (t.track_number != null) {
      const trackLabel = t.disc_number != null ? `${t.disc_number}-${t.track_number}` : String(t.track_number);
      details.push({ label: 'Track', value: trackLabel });
    }
    if (t.duration_seconds != null && t.duration_seconds > 0) {
      details.push({ label: 'Length', value: formatDuration(t.duration_seconds * 1000) });
    }
    if (t.file?.size_bytes) details.push({ label: 'Size', value: formatBytes(t.file.size_bytes) });
    if (t.file?.file_path) details.push({ label: 'File path', value: t.file.file_path, breakAll: true });
    if (t.created_at) details.push({ label: 'Added', value: formatDateTime(t.created_at) });

    if (details.length === 0) return null;
    return (
      <div className="flex flex-col gap-0.5">
        {details.map((d) => (
          <div key={d.label} className={d.breakAll ? 'break-all' : undefined}>
            <span className="text-neutral-500">{d.label}:</span> {d.value}
          </div>
        ))}
      </div>
    );
  }, []);

  return (
    <section className="flex min-h-0 flex-col gap-2" aria-label="Tracks">
      <LibraryToolbarPortal slot={toolbarSlot}>
        {isDesktop && (
          <SegmentedChoice
            name="tracks-show"
            ariaLabel="Show"
            options={SHOW_OPTIONS}
            value={prefs.show}
            onChange={(id) => {
              if (id === 'songs' || id === 'albums' || id === 'artists') setShow(id);
            }}
          />
        )}
        <LibraryStatusControl
          tab="tracks"
          value={status}
          onChange={onStatusChange}
          lidarrMode={lidarrMode}
          count={artistsMode ? artistTotal : list.total}
        />
        {!artistsMode && (
          <LibrarySortControl
            options={albumsMode ? ALBUMS_SORT_OPTIONS : SORT_OPTIONS}
            sortKey={sortKey}
            sortDir={sortDir}
            onChange={changeSort}
          />
        )}
        {isDesktop && (
          <>
            {!artistsMode && (
              <TapeDeckButton
                size="sm"
                active={prefs.art}
                aria-pressed={prefs.art}
                onClick={() => setArt(!prefs.art)}
              >
                Art
              </TapeDeckButton>
            )}
            <OverflowMenu
              items={columnMenuItems}
              label="Columns"
              triggerLabel="Columns"
              triggerIcon={<Columns3 className="h-3.5 w-3.5" />}
            />
          </>
        )}
      </LibraryToolbarPortal>
      {artistsMode ? (
        <TracksArtistOutline
          query={query}
          monitoredOnly={monitoredOnly}
          ownedOnly={ownedOnly}
          status={status}
          statusFilter={statusFilter}
          facets={facets}
          reloadToken={reloadToken}
          refreshToken={refreshToken}
          columnKeys={prefs.columns}
          toolboxHost={tableHost}
          resolveTrackMonitored={resolveMonitored}
          onOpenArtist={onOpenArtist}
          onOpenAlbum={onOpenAlbum}
          footer={footer}
          onTotalChange={setArtistTotal}
        />
      ) : (
        <>
          {canBulkEdit && selecting && (
            <AlbumBulkBar
              noun="tracks"
              count={selection.selected.size}
              busy={bulk.busy}
              selectBusy={selectAll.busy}
              selectLabel={
                hasActiveFacets || query || monitoredOnly || ownedOnly || statusFilter
                  ? `All ${list.total.toLocaleString()} matching tracks`
                  : `All ${list.total.toLocaleString()} tracks`
              }
              onSelectAll={() => void handleSelectAll()}
              onClear={selection.clear}
              onDone={exitSelection}
              onApply={handleBulkApply}
            />
          )}
          <FlatList<TrackItem>
            ariaLabel="Tracks"
            columns={columns}
            list={list}
            getKey={getKey}
            sortKey={sortKey}
            sortDir={sortDir}
            onSortChange={onSortChange}
            selectedKeys={canBulkEdit && selecting ? selection.selected : undefined}
            onSelectedKeysChange={canBulkEdit && selecting ? selectKeys : undefined}
            rowActions={rowActions}
            actionsLabel="Monitoring"
            actionsWidth="124px"
            layout={isDesktop ? 'table' : 'card'}
            mobileLayout="compact"
            density={isDesktop ? 'compact' : undefined}
            zebra={isDesktop}
            groupHeader={albumsMode ? groupHeader : undefined}
            rowHidden={albumsMode ? rowHidden : undefined}
            hideMobileSortBar
            rowMenuNode={!isDesktop ? rowMenuNode : undefined}
            rowMonitor={!isDesktop ? rowMonitor : undefined}
            rowDetails={!isDesktop ? rowDetails : undefined}
            emptyMessage={
              hasActiveFacets
                ? 'Nothing in your library matches these filters.'
                : query
                ? 'No tracks match your search.'
                : status
                ? 'Nothing matches this status filter.'
                : ownedOnly
                ? 'No owned tracks match \u2014 turn off Owned only in the \u22ef menu to include missing tracks'
                : 'No tracks found in library.'
            }
            rail={<ScrubberRail groups={index.groups} pending={index.pending} ariaLabel="Jump to group" />}
            footer={footer}
          />
        </>
      )}
    </section>
  );
};
