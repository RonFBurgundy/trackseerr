import React, { useCallback, useEffect, useMemo } from 'react';
import type { TrackItem } from '@/types/models';
import { getTracksIndex, getTracksPaged } from '@/services/libraryService';
import { errorMessage } from '@/services/apiClient';
import { pagedFetcher } from '@/hooks/useVirtualPagedList';
import { useLibraryCatalog, type LibrarySortOption } from '@/hooks/useLibraryCatalog';
import { useMonitoredOverrides } from '@/hooks/useMonitoredOverrides';
import { useBulkSelection } from '@/hooks/useBulkSelection';
import { useTrackBulkEdit } from '@/hooks/useTrackBulkEdit';
import { useSelectAllMatching } from '@/hooks/useSelectAllMatching';
import { useTracksOwnedOnly } from '@/hooks/useTracksOwnedOnly';
import {
  FlatList,
  ScrubberRail,
  formatBytes,
  formatDateTime,
  orDash,
  type FlatListColumn,
} from '@/components/lists';
import { MonitorLed, OverflowMenu, StatusChip, TactileSwitch } from '@/components/ui';
import { LibrarySortControl } from './LibrarySortControl';
import { LibraryToolbarPortal, type LibrarySelectAction } from './LibraryToolbarPortal';
import { AlbumBulkBar } from './AlbumBulkBar';
import { getQualityBadge } from './trackFormat';

const SORT_OPTIONS: ReadonlyArray<LibrarySortOption> = [
  { key: 'title', label: 'Title', defaultDir: 'asc' },
  { key: 'artist', label: 'Artist', defaultDir: 'asc' },
  { key: 'album', label: 'Album', defaultDir: 'asc' },
  { key: 'year', label: 'Year', defaultDir: 'desc' },
  { key: 'popularity', label: 'Popularity', defaultDir: 'desc' },
  { key: 'added_at', label: 'Added', defaultDir: 'desc' },
  { key: 'size_bytes', label: 'Size', defaultDir: 'desc' },
];

const fetchTracks = pagedFetcher<TrackItem>(getTracksPaged);
/** A table cell that opens an artist or album; plain text when the track carries no id. */
function linkCell(
  text: string | null | undefined,
  id: string | null | undefined,
  kind: 'artist' | 'album',
  onOpen: (id: string) => void
): React.ReactNode {
  const label = orDash(text);
  if (!id || !text) return label;
  return (
    <button
      type="button"
      onClick={(e) => {
        e.stopPropagation();
        onOpen(id);
      }}
      className="min-w-0 max-w-full truncate text-left hover:text-white hover:underline"
      title={`Open ${kind}: ${text}`}
      aria-label={`Open ${kind} ${text}`}
    >
      {label}
    </button>
  );
}

const getKey = (t: TrackItem): string | number => t.id;

export interface TracksPanelProps {
  query: string;
  monitoredOnly: boolean;
  isAdmin: boolean;
  reloadToken: number;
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
}

/** Every track as a virtualized table with a scrubber (native library only). */
export const TracksPanel: React.FC<TracksPanelProps> = ({
  query,
  monitoredOnly,
  isAdmin,
  reloadToken,
  onToggleMonitored,
  toolbarSlot,
  footer,
  onToast,
  onSelectActionChange,
  facets,
  onOpenArtist,
  onOpenAlbum,
}) => {
  const { ownedOnly, setOwnedOnly } = useTracksOwnedOnly();
  const catalogFilters = useMemo<Readonly<Record<string, string | readonly string[]>>>(
    () => ({ ...(facets ?? {}), ...(ownedOnly ? { has_file: 'true' } : {}) }),
    [facets, ownedOnly]
  );
  const { list, index, sortKey, sortDir, changeSort } = useLibraryCatalog<TrackItem>({
    fetchPage: fetchTracks,
    fetchIndex: getTracksIndex,
    getKey,
    sortOptions: SORT_OPTIONS,
    query,
    monitoredOnly,
    extraFilters: catalogFilters,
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
    exitSelection();
  }, [query, monitoredOnly, ownedOnly, facetsJson, exitSelection]);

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

  const columns = useMemo<FlatListColumn<TrackItem>[]>(
    () => [
      { key: 'title', label: 'Title', sortable: true, width: 'minmax(0,1.4fr)', mobile: 'title', render: (t) => linkCell(t.title, t.album_id, 'album', onOpenAlbum) },
      { key: 'artist', label: 'Artist', sortable: true, width: 'minmax(0,1fr)', mobile: 'sub', render: (t) => linkCell(t.artist_name, t.artist_id, 'artist', onOpenArtist) },
      { key: 'album', label: 'Album', sortable: true, width: 'minmax(0,1fr)', mobile: 'sub', render: (t) => linkCell(t.album_title, t.album_id, 'album', onOpenAlbum) },
      {
        key: 'quality',
        label: 'Quality',
        width: '130px',
        mobile: 'end',
        render: (t) => {
          const badge = getQualityBadge(t);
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
    ],
    [onOpenArtist, onOpenAlbum]
  );

  const rowActions = useCallback(
    (t: TrackItem): React.ReactNode => {
      const isExcluded = t.excluded === true;
      const monitored = overrides.resolve(t.id, t.monitored ?? null);
      // Unknown (Lidarr mode may not report it): no indicator at all rather than a false "Unmonitored".
      if (monitored === null && !isExcluded) return null;
      const exclusionTooltip = isExcluded
        ? `${t.exclusion_reason || 'Excluded'}. Remove the exclusion to monitor it.`
        : undefined;
      return (
        <div className="flex items-center justify-end gap-2">
          <MonitorLed state={isExcluded ? 'excluded' : monitored ? 'monitored' : 'unmonitored'} />
          {isAdmin && (
            <>
              <span className="hidden sm:inline-flex">
                <TactileSwitch
                  checked={!isExcluded && monitored === true}
                  disabled={isExcluded}
                  variant={isExcluded ? 'danger' : 'default'}
                  onChange={(val) => void handleToggle(t.id, val)}
                  title={exclusionTooltip ?? (monitored ? 'Monitored' : 'Unmonitored')}
                  ariaLabel={isExcluded ? `Excluded: ${t.title}` : `Monitor ${t.title}`}
                />
              </span>
              <span className="sm:hidden">
                <OverflowMenu
                  label={`Actions for ${t.title ?? 'track'}`}
                  items={[
                    {
                      key: 'monitor',
                      label: isExcluded ? 'Excluded' : 'Monitored',
                      checked: !isExcluded && monitored === true,
                      disabled: isExcluded,
                      title: exclusionTooltip,
                      onSelect: () => void handleToggle(t.id, !(monitored === true)),
                    },
                  ]}
                />
              </span>
            </>
          )}
        </div>
      );
    },
    [overrides, isAdmin, handleToggle]
  );

  return (
    <section className="flex min-h-0 flex-col gap-2" aria-label="Tracks">
      <LibraryToolbarPortal slot={toolbarSlot}>
        <TactileSwitch
          id="library-tracks-owned-only"
          name="tracks-owned-only"
          label="Owned only"
          checked={ownedOnly}
          onChange={setOwnedOnly}
          title="Show only tracks that have a file"
        />
        <LibrarySortControl options={SORT_OPTIONS} sortKey={sortKey} sortDir={sortDir} onChange={changeSort} />
      </LibraryToolbarPortal>
      {canBulkEdit && selecting && (
        <AlbumBulkBar
          noun="tracks"
          count={selection.selected.size}
          busy={bulk.busy}
          selectBusy={selectAll.busy}
          selectLabel={
            hasActiveFacets || query || monitoredOnly || ownedOnly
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
        actionsWidth="200px"
        mobileLayout="compact"
        hideMobileSortBar
        emptyMessage={
          hasActiveFacets
            ? 'Nothing in your library matches these filters.'
            : query
            ? 'No tracks match your search.'
            : ownedOnly
            ? 'No owned tracks match \u2014 turn off Owned only to include missing tracks'
            : 'No tracks found in library.'
        }
        rail={<ScrubberRail groups={index.groups} pending={index.pending} ariaLabel="Jump to group" />}
      />
      {footer}
    </section>
  );
};
