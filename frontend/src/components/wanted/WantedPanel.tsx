import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { Ban, FolderInput, History, ListFilter, PlayCircle, Search } from 'lucide-react';
import type { IndexFetcher, ListSortDir, WantedCutoffRecord, WantedListName, WantedRecord } from '@/types/activity';
import { getWantedCutoff, getWantedIndex, getWantedMissing, searchWanted } from '@/services/activityService';
import { errorMessage } from '@/services/apiClient';
import { openInMediaServer } from '@/lib/openInMediaServer';
import { pagedFetcher, useVirtualPagedList } from '@/hooks/useVirtualPagedList';
import { useGroupIndex } from '@/hooks/useGroupIndex';
import { useListSelection } from '@/hooks/useListSelection';
import { useDebouncedValue } from '@/hooks/useDebouncedValue';
import { ConfirmDangerButton, SearchBar, StatusChip, TapeDeckButton, type OverflowMenuItem } from '@/components/ui';
import { ExcludeConfirm } from '@/components/library/ExcludeConfirm';
import { ItemHistoryModal } from '@/components/library/ItemHistoryModal';
import { LibraryLink } from '@/components/activity/LibraryLink';
import { AlbumOverlay } from '@/components/library';
import { ManualImportModal } from '@/components/manualImport';
import { ManualSearchModal } from '@/components/manualSearch';
import type { UseIssuesReturn } from '@/hooks/useIssues';
import type { Navigate } from '@/hooks/useAppRoute';
import type { ManualSearchTarget } from '@/types/manualSearch';
import type { ManualImportScope } from '@/types/manualImport';
import {
  FlatList,
  ListPanel,
  ScrubberRail,
  formatCalendarDate,
  formatDateTime,
  orDash,
  type FlatListColumn,
} from '@/components/lists';

export interface WantedPanelProps {
  list: WantedListName;
  onToast: (msg: string, tone?: 'ok' | 'error') => void;
  /** Album modal tools (report keys, track monitoring) and jumps out of the list. */
  issuesHook: UseIssuesReturn;
  onToggleTrackMonitored: (trackId: number | string, monitored: boolean) => Promise<void>;
  onNavigate: Navigate;
}

/** Missing rows have no quality fields; cutoff rows carry both. */
type WantedRow = WantedRecord & Partial<Pick<WantedCutoffRecord, 'current_quality' | 'cutoff_quality'>>;

const fetchMissing = pagedFetcher<WantedRow>(getWantedMissing);
const fetchCutoff = pagedFetcher<WantedRow>(getWantedCutoff);
/** Largest native "search all" batch the backend queues in one call. */
const MAX_NATIVE_SEARCH_ALL = 1000;
const getKey = (r: WantedRow): string | number => r.id;

/** Plain-English "why is this wanted" text for the Why column. */
export function wantedReason(r: Pick<WantedRecord, 'wanted_via' | 'wanted_by' | 'wanted_label'>): string {
  const via = r.wanted_via;
  if (!via) return '-';
  const by = r.wanted_by;
  const label = r.wanted_label;
  switch (via) {
    case 'playlist':
      return label ? `Playlist: ${label}` : 'Playlist';
    case 'request':
      return by ? `Requested by ${by}` : 'Requested';
    case 'user':
      return by ? `Monitored by ${by}` : 'Monitored by hand';
    case 'monitored':
      return by ? `Monitored by ${by}` : 'Monitored';
    case 'import_list':
      return `Import list${label ? `: ${label}` : ''}`;
    case 'library':
      return 'Library';
    default:
      return via;
  }
}

/** Missing / Cutoff Unmet list. Cutoff rows carry current and cutoff quality (absent on missing rows). */
export const WantedPanel: React.FC<WantedPanelProps> = ({
  list: listName,
  onToast,
  issuesHook,
  onToggleTrackMonitored,
  onNavigate,
}) => {
  const isCutoff = listName === 'cutoff';
  const [sortKey, setSortKey] = useState<string>('artist');
  const [sortDir, setSortDir] = useState<ListSortDir>('asc');
  const [busy, setBusy] = useState<boolean>(false);
  const [openAlbumId, setOpenAlbumId] = useState<string | null>(null);
  const [importScope, setImportScope] = useState<ManualImportScope | null>(null);
  const [searchTarget, setSearchTarget] = useState<ManualSearchTarget | null>(null);
  const [excludeTarget, setExcludeTarget] = useState<{
    scope: 'track' | 'album';
    name: string;
    id: string | number;
    payload: { library_track_id?: string; library_album_id?: string };
  } | null>(null);
  const [searchInput, setSearchInput] = useState<string>('');
  const [historyTarget, setHistoryTarget] = useState<{ trackId: string; title: string } | null>(null);
  const { selected, setSelected, clear } = useListSelection();
  const searchQuery = useDebouncedValue(searchInput.trim(), 300);
  const filters = useMemo(() => (searchQuery ? { q: searchQuery } : undefined), [searchQuery]);

  const list = useVirtualPagedList<WantedRow>(isCutoff ? fetchCutoff : fetchMissing, {
    sortKey,
    sortDir,
    getKey,
    filters,
  });

  // A new search changes the rows under the selection.
  useEffect(() => {
    clear();
  }, [searchQuery, clear]);

  const fetchIndex = useCallback<IndexFetcher>((q, signal) => getWantedIndex(listName, q, signal), [listName]);
  // Native mode only; Lidarr answers `groups: []`, which hides the rail.
  const index = useGroupIndex(fetchIndex, { sortKey, sortDir, filters, total: list.total, enabled: list.mode !== 'lidarr' });

  const onSortChange = useCallback((key: string, dir: ListSortDir) => {
    setSortKey(key);
    setSortDir(dir);
  }, []);

  const runSearch = useCallback(
    async (body: Parameters<typeof searchWanted>[0], clearSelection: boolean) => {
      setBusy(true);
      try {
        const res = await searchWanted(body);
        if (res.queued === 0) {
          // Nothing was queued (a batch is already running, or everything was searched moments ago).
          onToast(res.message || 'No searches were queued', 'error');
          return;
        }
        const queued = `Queued ${res.queued} ${res.queued === 1 ? 'search' : 'searches'}`;
        onToast(res.message ? `${queued}. ${res.message}` : queued);
        if (clearSelection) clear();
      } catch (err: unknown) {
        // 409 and other server refusals carry a readable `detail`; shown verbatim.
        onToast(errorMessage(err, 'Search failed'), 'error');
      } finally {
        setBusy(false);
      }
    },
    [onToast, clear]
  );

  const lidarrMode = list.mode === 'lidarr';

  // If the manager flips to Lidarr while an unsortable column is the active sort, fall back to the default.
  useEffect(() => {
    if (lidarrMode && (sortKey === 'last_searched_at' || sortKey === 'added_at')) {
      setSortKey('artist');
      setSortDir('asc');
    }
  }, [lidarrMode, sortKey]);

  const columns = useMemo<FlatListColumn<WantedRow>[]>(() => {
    const cols: FlatListColumn<WantedRow>[] = [
      { key: 'artist', label: 'Artist', sortable: true, width: 'minmax(0,1.1fr)', mobile: 'title', render: (r) => <LibraryLink kind="artist" id={r.artist_id} label={r.artist} /> },
      {
        key: 'album',
        label: 'Album',
        sortable: true,
        width: 'minmax(0,1.1fr)',
        mobile: 'sub',
        render: (r) => (
          <>
            <LibraryLink kind="album" id={r.album_id} label={r.album} onOpenAlbum={setOpenAlbumId} />
            {r.collecting && (
              <StatusChip tone="collecting" className="ml-2 align-middle">
                Getting it myself
              </StatusChip>
            )}
          </>
        ),
      },
      { key: 'title', label: 'Title', sortable: true, width: 'minmax(0,1.2fr)', mobile: 'sub', render: (r) => (r.item_type === 'album' ? '-' : orDash(r.title)) },
      { key: 'release_date', label: 'Release date', sortable: true, width: '120px', mobile: 'meta', cardLabel: 'Released', render: (r) => formatCalendarDate(r.release_date) },
      // Lidarr has no sort key for last search time or added time, so these columns stay plain in lidarr mode.
      { key: 'last_searched_at', label: 'Last searched', sortable: !lidarrMode, width: '150px', mobile: 'meta', cardLabel: 'Searched', render: (r) => formatDateTime(r.last_searched_at) },
      { key: 'added_at', label: 'Added', sortable: !lidarrMode, width: '150px', mobile: 'meta', cardLabel: 'Added', render: (r) => formatDateTime(r.added_at) },
    ];
    if (!lidarrMode) {
      cols.push({
        key: 'wanted_via',
        label: 'Why',
        width: 'minmax(0,0.9fr)',
        mobile: 'meta',
        render: (r) => <span title={r.wanted_at ? formatDateTime(r.wanted_at) : undefined}>{wantedReason(r)}</span>,
      });
    }
    if (isCutoff) {
      cols.push(
        { key: 'current_quality', label: 'Current', width: '100px', mobile: 'meta', render: (r) => orDash(r.current_quality) },
        { key: 'cutoff_quality', label: 'Cutoff', width: '100px', mobile: 'meta', render: (r) => orDash(r.cutoff_quality) }
      );
    }
    return cols;
  }, [isCutoff, lidarrMode]);

  // The native side queues at most 1000 per call; Lidarr runs its own all-items command.
  const searchAllCapped = list.mode === 'native' && list.total > MAX_NATIVE_SEARCH_ALL;
  const searchAllLabel = searchAllCapped ? `Search all (up to ${MAX_NATIVE_SEARCH_ALL})` : `Search all ${list.total}`;

  const rowMenu = useCallback(
    (r: WantedRow): OverflowMenuItem[] => {
      if (r.source !== 'native') return [];
      const items: OverflowMenuItem[] = [
        {
          key: 'manual-search',
          label: 'Manual search…',
          icon: <ListFilter className="h-3.5 w-3.5" />,
          onSelect: () =>
            setSearchTarget({
              artist: r.artist ?? '',
              album: r.album,
              title: r.item_type === 'album' ? null : r.title,
              itemType: r.item_type === 'album' ? 'album' : 'track',
              albumId: r.album_id,
              // Native wanted rows are tracks; r.id is the library track id.
              trackId: r.item_type === 'track' ? r.id : undefined,
              hasFiles: isCutoff,
            }),
        },
      ];
      if (r.album_id) {
        items.push({
          key: 'import-files',
          label: 'Import files…',
          icon: <FolderInput className="h-3.5 w-3.5" />,
          onSelect: () =>
            setImportScope({
              kind: 'album',
              albumId: r.album_id ?? '',
              title: r.album || 'Album',
            }),
        });
      }
      if (r.track_id) {
        const trackId = r.track_id;
        items.push({
          key: 'history',
          label: 'History',
          icon: <History className="h-3.5 w-3.5" />,
          onSelect: () => setHistoryTarget({ trackId: String(trackId), title: `${r.artist ?? ''} – ${r.title}` }),
        });
      }
      if (isCutoff && r.track_id) {
        const trackId = String(r.track_id);
        items.push({
          key: 'open-in',
          label: 'Open in media server',
          icon: <PlayCircle className="h-3.5 w-3.5" />,
          onSelect: () => {
            void openInMediaServer('track', trackId, onToast);
          },
        });
      }
      items.push({
        key: 'exclude',
        label: 'Exclude…',
        icon: <Ban className="h-3.5 w-3.5" />,
        onSelect: () => {
          const isAlbum = r.item_type === 'album';
          const scope = isAlbum ? 'album' : 'track';
          const name = (isAlbum ? r.album : r.title) || r.title || r.album || 'item';
          const payload = isAlbum
            ? { library_album_id: String(r.album_id ?? r.id) }
            : { library_track_id: String(r.id) };
          setExcludeTarget({ scope, name, id: r.id, payload });
        },
      });
      return items;
    },
    [isCutoff, onToast]
  );

  const rowMenuLabel = useCallback(
    (r: WantedRow) => `Actions for ${r.title || r.album || r.artist || 'item'}`,
    []
  );

  const rowDetails = useCallback((r: WantedRow): React.ReactNode | null => {
    const details: { label: string; value: string }[] = [];
    if (r.added_at) details.push({ label: 'Added', value: formatDateTime(r.added_at) });

    if (details.length === 0) return null;
    return (
      <div className="flex flex-col gap-0.5">
        {details.map((d) => (
          <div key={d.label}>
            <span className="text-neutral-500">{d.label}:</span> {d.value}
          </div>
        ))}
      </div>
    );
  }, []);

  const toolbar = (
    <>
      {!lidarrMode && (
        <SearchBar
          id="wanted-search"
          name="wanted-filter"
          ariaLabel="Search wanted songs"
          value={searchInput}
          onChange={setSearchInput}
          placeholder="Search artist, album or song…"
          className="min-w-0 flex-1"
        />
      )}
      <TapeDeckButton
        size="sm"
        variant="amber"
        disabled={busy || selected.size === 0}
        onClick={() => void runSearch({ ids: Array.from(selected) }, true)}
        aria-label={`Search selected${selected.size > 0 ? ` (${selected.size})` : ''}`}
        title="Search selected"
        collapseLabel
        icon={<Search className="h-3.5 w-3.5" />}
      >
        Search selected{selected.size > 0 ? ` (${selected.size})` : ''}
      </TapeDeckButton>
      <ConfirmDangerButton
        icon={<Search className="h-3.5 w-3.5" />}
        idleLabel="Search all"
        collapseLabel
        ariaLabel={`${searchAllLabel}: ${isCutoff ? 'cutoff unmet' : 'missing'} items`}
        confirmLabel={searchAllLabel}
        disabled={busy || list.total === 0}
        onConfirm={() => void runSearch({ all: true, list: listName }, false)}
      />
    </>
  );

  return (
    <ListPanel
      title={isCutoff ? 'Cutoff Unmet' : 'Missing'}
      description={
        isCutoff
          ? 'Files below their quality profile cutoff.'
          : 'Monitored items that are not in the library.'
      }
      mode={list.mode}
      total={list.total}
      actions={toolbar}
    >
      <FlatList
        ariaLabel={isCutoff ? 'Cutoff unmet' : 'Missing'}
        columns={columns}
        list={list}
        getKey={getKey}
        sortKey={sortKey}
        sortDir={sortDir}
        onSortChange={onSortChange}
        selectedKeys={selected}
        onSelectedKeysChange={setSelected}
        layout="card"
        rowMenu={rowMenu}
        rowMenuLabel={rowMenuLabel}
        rowDetails={rowDetails}
        emptyMessage={
          searchQuery
            ? 'No wanted songs match your search.'
            : isCutoff
              ? 'Nothing is below its cutoff.'
              : 'Nothing is missing.'
        }
        rail={<ScrubberRail groups={index.groups} pending={index.pending} ariaLabel="Jump to group" />}
      />
      <ManualSearchModal
        target={searchTarget}
        onClose={() => setSearchTarget(null)}
        onToast={onToast}
        onGrabbed={() => void list.refresh()}
        onRejected={() => void list.refresh()}
      />
      <AlbumOverlay
        albumId={openAlbumId}
        isAdmin
        issuesHook={issuesHook}
        onToggleTrackMonitored={onToggleTrackMonitored}
        onToast={onToast}
        onNavigate={onNavigate}
        onClose={() => {
          setOpenAlbumId(null);
          void list.refresh();
        }}
        onChanged={() => void list.refresh()}
      />
      <ManualImportModal
        scope={importScope}
        onClose={() => setImportScope(null)}
        onImported={() => {
          onToast('Files imported');
          void list.refresh();
        }}
      />
      {historyTarget && (
        <ItemHistoryModal
          isOpen
          onClose={() => setHistoryTarget(null)}
          entity="track"
          entityId={historyTarget.trackId}
          title={historyTarget.title}
        />
      )}
      {excludeTarget && (
        <ExcludeConfirm
          isOpen
          scope={excludeTarget.scope}
          name={excludeTarget.name}
          payload={excludeTarget.payload}
          onClose={() => setExcludeTarget(null)}
          onSuccess={() => {
            list.removeItems(new Set([excludeTarget.id]));
            setExcludeTarget(null);
          }}
          onToast={onToast}
        />
      )}
    </ListPanel>
  );
};
