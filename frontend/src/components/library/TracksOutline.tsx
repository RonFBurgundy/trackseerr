import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { CheckSquare, ChevronDown, Disc3, User } from 'lucide-react';
import type { ListSortDir } from '@/types/activity';
import type { AlbumItem, ArtistItem, TrackItem } from '@/types/models';
import { getAlbumsPaged, getArtistsIndex, getArtistsPaged, getTracksPaged } from '@/services/libraryService';
import { errorMessage } from '@/services/apiClient';
import { pagedFetcher, type ListKey, type VirtualPagedList } from '@/hooks/useVirtualPagedList';
import { useLibraryCatalog, type LibrarySortOption } from '@/hooks/useLibraryCatalog';
import { useLibraryInProgressView } from '@/hooks/useLibraryInProgress';
import { useMonitoredOverrides } from '@/hooks/useMonitoredOverrides';
import { formatFans } from '@/lib';
import { FlatList, ScrubberRail, formatDateTime, type FlatListColumn } from '@/components/lists';
import { MonitorLed, SelectionCheckbox, TactileSwitch, deriveStatusLed } from '@/components/ui';
import type { LibraryStatus } from './LibraryStatusControl';
import { CoverImage } from './CoverImage';
import { sizedArtUrl } from './artSrc';
import { deriveAlbumLed } from './albumLed';
import { genreNames } from './genres';
import { qualityRank } from './trackFormat';
import {
  TRACK_COLUMN_DEF_MAP,
  formatAddedDate,
  formatGenre,
  type TrackColumnDeps,
} from './tracksColumns';
import {
  Toolbox,
  type AlbumToolboxHost,
  type ArtistToolboxHost,
  type TrackToolboxHost,
} from './toolbox';

const ACTIONS_WIDTH = '104px';
const SELECT_COLUMN_WIDTH = '44px';
const PAGE_SIZE = 200;
const SEARCH_SONG_CAP = 1000;
const SHOWCASE_SIZE = 140;
const SHOWCASE_THUMB_SIZE = 28;
const SHOWCASE_PAD_Y = 4;
const EXPANDED_BLOCK_MIN_HEIGHT = SHOWCASE_SIZE + SHOWCASE_PAD_Y * 2;
const SHOWCASE_ANIMATION_MS = 250;

function prefersReducedMotion(): boolean {
  return (
    typeof window !== 'undefined' &&
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(prefers-reduced-motion: reduce)').matches
  );
}

const ARTIST_SORT_OPTIONS: ReadonlyArray<LibrarySortOption> = [
  { key: 'name', label: 'Artist', defaultDir: 'asc' },
  { key: 'popularity', label: 'Popularity', defaultDir: 'desc' },
];

type SortLevel = 'artist' | 'album' | 'song';
type AlbumSortKey = 'album' | 'year';
type SongSortKey = 'track' | 'title' | 'duration' | 'format' | 'bitrate' | 'sample' | 'size_bytes' | 'added_at';

interface AlbumSortState {
  key: AlbumSortKey;
  dir: ListSortDir;
}

interface SongSortState {
  key: SongSortKey;
  dir: ListSortDir;
}

const SONG_DEFAULT_DIR: Record<SongSortKey, ListSortDir> = {
  track: 'asc',
  title: 'asc',
  duration: 'asc',
  format: 'desc',
  bitrate: 'desc',
  sample: 'desc',
  size_bytes: 'desc',
  added_at: 'desc',
};

const COL_TO_SORT_KEY: Readonly<Record<string, { level: SortLevel; key: string }>> = {
  artist: { level: 'artist', key: 'name' },
  popularity: { level: 'artist', key: 'popularity' },
  album: { level: 'album', key: 'album' },
  year: { level: 'album', key: 'year' },
  track: { level: 'song', key: 'track' },
  title: { level: 'song', key: 'title' },
  time: { level: 'song', key: 'duration' },
  format: { level: 'song', key: 'format' },
  bitrate: { level: 'song', key: 'bitrate' },
  sample: { level: 'song', key: 'sample' },
  size: { level: 'song', key: 'size_bytes' },
  added: { level: 'song', key: 'added_at' },
};

function isAlbumSortKey(key: string): key is AlbumSortKey {
  return key === 'album' || key === 'year';
}

function isSongSortKey(key: string): key is SongSortKey {
  return (
    key === 'track' ||
    key === 'title' ||
    key === 'duration' ||
    key === 'format' ||
    key === 'bitrate' ||
    key === 'sample' ||
    key === 'size_bytes' ||
    key === 'added_at'
  );
}

const fetchArtists = pagedFetcher<ArtistItem>(getArtistsPaged);
const getArtistKey = (a: ArtistItem): string | number => a.id;

function compareStrings(a: string, b: string, dir: ListSortDir): number {
  const cmp = a.localeCompare(b, undefined, { sensitivity: 'base' });
  return dir === 'asc' ? cmp : -cmp;
}

function compareNullableNumber(
  a: number | null | undefined,
  b: number | null | undefined,
  dir: ListSortDir
): number {
  const aVal = typeof a === 'number' && Number.isFinite(a) ? a : null;
  const bVal = typeof b === 'number' && Number.isFinite(b) ? b : null;
  if (aVal === null && bVal === null) return 0;
  if (aVal === null) return 1;
  if (bVal === null) return -1;
  if (aVal === bVal) return 0;
  return dir === 'asc' ? aVal - bVal : bVal - aVal;
}

function albumDateKey(album: AlbumItem): string | null {
  const raw = album.release_date?.trim();
  if (raw) {
    const parts = raw.slice(0, 10).split('-');
    const y = parts[0] ?? '';
    if (/^\d{4}$/.test(y)) {
      const m = (parts[1] ?? '00').padStart(2, '0');
      const d = (parts[2] ?? '00').padStart(2, '0');
      return `${y}-${m}-${d}`;
    }
  }
  if (album.year != null && Number.isFinite(album.year) && album.year > 0) {
    return `${String(album.year).padStart(4, '0')}-00-00`;
  }
  return null;
}

function sortAlbums(albums: ReadonlyArray<AlbumItem>, sort: AlbumSortState): AlbumItem[] {
  const copy = [...albums];
  copy.sort((a, b) => {
    if (sort.key === 'album') {
      const titleA = a.sort_title || a.title || '';
      const titleB = b.sort_title || b.title || '';
      const cmp = compareStrings(titleA, titleB, sort.dir);
      if (cmp !== 0) return cmp;
      const dateA = albumDateKey(a);
      const dateB = albumDateKey(b);
      if (dateA && dateB) {
        const dateCmp = dateA.localeCompare(dateB);
        if (dateCmp !== 0) return dateCmp;
      } else if (dateA || dateB) {
        return dateA ? -1 : 1;
      }
      return String(a.id).localeCompare(String(b.id));
    }

    const dateA = albumDateKey(a);
    const dateB = albumDateKey(b);
    if (dateA === null && dateB !== null) return 1;
    if (dateA !== null && dateB === null) return -1;
    if (dateA !== null && dateB !== null) {
      const cmp = dateA.localeCompare(dateB);
      if (cmp !== 0) return sort.dir === 'asc' ? cmp : -cmp;
    }
    return compareStrings(a.sort_title || a.title || '', b.sort_title || b.title || '', 'asc');
  });
  return copy;
}

function albumOrderCmp(a: TrackItem, b: TrackItem): number {
  const discDiff = (a.disc_number ?? 1) - (b.disc_number ?? 1);
  if (discDiff !== 0) return discDiff;
  const numA = a.track_number ?? Number.MAX_SAFE_INTEGER;
  const numB = b.track_number ?? Number.MAX_SAFE_INTEGER;
  if (numA !== numB) return numA - numB;
  return compareStrings(a.sort_title || a.title || '', b.sort_title || b.title || '', 'asc');
}

function trackSampleRank(track: TrackItem): number | null {
  const file = track.file;
  if (!file) return null;
  const bits = file.bits_per_sample != null && file.bits_per_sample > 0 ? file.bits_per_sample : 0;
  const rate = file.sample_rate != null && file.sample_rate > 0 ? file.sample_rate : 0;
  if (bits === 0 && rate === 0) return null;
  return bits * 1_000_000 + rate;
}

function sortTracks(tracks: ReadonlyArray<TrackItem>, sort: SongSortState): TrackItem[] {
  const copy = [...tracks];
  copy.sort((a, b) => {
    let cmp = 0;
    switch (sort.key) {
      case 'track': {
        const aNum = a.track_number != null ? (a.disc_number ?? 1) * 10000 + a.track_number : null;
        const bNum = b.track_number != null ? (b.disc_number ?? 1) * 10000 + b.track_number : null;
        cmp = compareNullableNumber(aNum, bNum, sort.dir);
        break;
      }
      case 'title':
        cmp = compareStrings(a.sort_title || a.title || '', b.sort_title || b.title || '', sort.dir);
        break;
      case 'duration':
        cmp = compareNullableNumber(
          a.duration_seconds != null && a.duration_seconds > 0 ? a.duration_seconds : null,
          b.duration_seconds != null && b.duration_seconds > 0 ? b.duration_seconds : null,
          sort.dir
        );
        break;
      case 'format': {
        const rankA = qualityRank(a);
        const rankB = qualityRank(b);
        cmp = compareNullableNumber(rankA >= 0 ? rankA : null, rankB >= 0 ? rankB : null, sort.dir);
        break;
      }
      case 'bitrate':
        cmp = compareNullableNumber(
          a.file?.bitrate && a.file.bitrate > 0 ? a.file.bitrate : null,
          b.file?.bitrate && b.file.bitrate > 0 ? b.file.bitrate : null,
          sort.dir
        );
        break;
      case 'sample':
        cmp = compareNullableNumber(trackSampleRank(a), trackSampleRank(b), sort.dir);
        break;
      case 'size_bytes':
        cmp = compareNullableNumber(
          a.file?.size_bytes && a.file.size_bytes > 0 ? a.file.size_bytes : null,
          b.file?.size_bytes && b.file.size_bytes > 0 ? b.file.size_bytes : null,
          sort.dir
        );
        break;
      case 'added_at': {
        const tsA = a.created_at ? Date.parse(a.created_at) : NaN;
        const tsB = b.created_at ? Date.parse(b.created_at) : NaN;
        cmp = compareNullableNumber(
          Number.isFinite(tsA) ? tsA : null,
          Number.isFinite(tsB) ? tsB : null,
          sort.dir
        );
        break;
      }
    }
    return cmp !== 0 ? cmp : albumOrderCmp(a, b);
  });
  return copy;
}

interface SearchAlbumGroup {
  album: AlbumItem;
  tracks: TrackItem[];
}

interface SearchArtistGroup {
  artist: ArtistItem;
  albums: SearchAlbumGroup[];
  trackIds: ListKey[];
}

function buildSearchTree(tracks: ReadonlyArray<TrackItem>): {
  artists: SearchArtistGroup[];
  allTrackIds: ListKey[];
  albumMapByArtist: Map<string, SearchAlbumGroup[]>;
  artistIds: string[];
  albumIds: string[];
} {
  const artistBuckets = new Map<
    string,
    {
      artistId: string;
      artistName: string;
      albums: Map<string, { album: AlbumItem; tracks: TrackItem[] }>;
      trackIds: ListKey[];
      fileCount: number;
    }
  >();
  const allTrackIds: ListKey[] = [];

  for (const t of tracks) {
    allTrackIds.push(t.id);
    const artistId = t.artist_id ? String(t.artist_id) : `name:${t.artist_name || 'unknown'}`;
    const artistName = t.artist_name || 'Unknown Artist';
    let artistEntry = artistBuckets.get(artistId);
    if (!artistEntry) {
      artistEntry = {
        artistId,
        artistName,
        albums: new Map(),
        trackIds: [],
        fileCount: 0,
      };
      artistBuckets.set(artistId, artistEntry);
    }
    artistEntry.trackIds.push(t.id);
    if (t.has_file || t.file) artistEntry.fileCount += 1;

    const albumId = t.album_id ? String(t.album_id) : `title:${t.album_title || 'unknown'}`;
    let albumEntry = artistEntry.albums.get(albumId);
    if (!albumEntry) {
      const parsedYear = t.year ? Number.parseInt(t.year, 10) : NaN;
      albumEntry = {
        album: {
          id: albumId,
          artist_id: t.artist_id ?? null,
          artist_name: artistName,
          title: t.album_title || 'Unknown Album',
          cover_url: t.album_cover_url ?? null,
          year: Number.isFinite(parsedYear) ? parsedYear : null,
          collecting_since: t.album_collecting ? 'true' : null,
          genres: t.genre ?? null,
          monitored: null,
          monitored_by_hand: false,
          track_count: 0,
          track_file_count: 0,
        },
        tracks: [],
      };
      artistEntry.albums.set(albumId, albumEntry);
    }
    albumEntry.tracks.push(t);
    albumEntry.album.track_count = (albumEntry.album.track_count ?? 0) + 1;
    if (t.has_file || t.file) {
      albumEntry.album.track_file_count = (albumEntry.album.track_file_count ?? 0) + 1;
    }
  }

  const artists: SearchArtistGroup[] = [];
  const albumMapByArtist = new Map<string, SearchAlbumGroup[]>();
  const artistIds: string[] = [];
  const albumIds: string[] = [];

  for (const entry of artistBuckets.values()) {
    const albums = Array.from(entry.albums.values());
    const ownedAlbumCount = albums.filter((a) => (a.album.track_file_count ?? 0) > 0).length;
    const artist: ArtistItem = {
      id: entry.artistId,
      name: entry.artistName,
      album_count: albums.length,
      owned_album_count: ownedAlbumCount,
      track_count: entry.trackIds.length,
      track_file_count: entry.fileCount,
      monitored: null,
    };
    artists.push({ artist, albums, trackIds: entry.trackIds });
    albumMapByArtist.set(entry.artistId, albums);
    artistIds.push(entry.artistId);
    for (const a of albums) {
      albumIds.push(String(a.album.id));
    }
  }

  return { artists, allTrackIds, albumMapByArtist, artistIds, albumIds };
}

function sortSearchArtists(
  groups: ReadonlyArray<SearchArtistGroup>,
  sortKey: string,
  sortDir: ListSortDir
): SearchArtistGroup[] {
  const copy = [...groups];
  copy.sort((a, b) => {
    if (sortKey === 'popularity') {
      const cmp = compareNullableNumber(a.artist.popularity, b.artist.popularity, sortDir);
      if (cmp !== 0) return cmp;
    }
    return compareStrings(a.artist.sort_name || a.artist.name || '', b.artist.sort_name || b.artist.name || '', sortDir);
  });
  return copy;
}

export interface TracksOutlineProps {
  query: string;
  monitoredOnly: boolean;
  ownedOnly: boolean;
  status: LibraryStatus | null;
  statusFilter: LibraryStatus | null;
  facets?: Readonly<Record<string, string | readonly string[]>>;
  reloadToken: number;
  refreshToken?: number;
  columnKeys: ReadonlyArray<string>;
  artistArt: boolean;
  albumArt: boolean;
  isAdmin: boolean;
  lidarrMode: boolean;
  canBulkEdit: boolean;
  selecting: boolean;
  selectedTrackIds: ReadonlySet<ListKey>;
  onEnterSelection: () => void;
  onToggleTrackSelection: (trackId: ListKey) => void;
  onSetTrackSelection: (keys: Iterable<ListKey>) => void;
  onSelectAllTracks: () => void;
  onClearSelection: () => void;
  selectAllBusy: boolean;
  allMatchingCount: number | null;
  onToggleArtistMonitored: (artistId: number | string, monitored: boolean) => Promise<void>;
  onToggleAlbumMonitored: (albumId: number | string, monitored: boolean) => Promise<void>;
  onToggleTrackMonitored: (trackId: number | string, monitored: boolean) => Promise<void>;
  onToast: (msg: string, tone?: 'ok' | 'error') => void;
  toolboxHost: TrackToolboxHost;
  onOpenArtist: (artistId: string) => void;
  onOpenAlbum: (albumId: string) => void;
  onImportAlbum?: (album: AlbumItem) => void;
  onRenameAlbum?: (album: AlbumItem) => void;
  onRetagAlbum?: (album: AlbumItem) => void;
  onRenameArtist?: (artistId: string) => void;
  onRetagArtist?: (artistId: string) => void;
  footer: React.ReactNode;
  onTotalChange?: (total: number) => void;
}

interface OutlineColumnSpec {
  colKey: string;
  flatCol: FlatListColumn<ArtistItem>;
  trackTruncate: boolean;
  renderTrack: (track: TrackItem) => React.ReactNode;
}

interface AlbumSongsBlockProps {
  artist: ArtistItem;
  album: AlbumItem;
  owned: boolean;
  preloadedTracks?: ReadonlyArray<TrackItem>;
  tracksCacheRef: React.MutableRefObject<Map<string, TrackItem[]>>;
  trackVersion: number;
  songSort: SongSortState;
  outlineColumns: ReadonlyArray<OutlineColumnSpec>;
  gridVars: React.CSSProperties;
  isAdmin: boolean;
  canBulkEdit: boolean;
  selecting: boolean;
  selectedTrackIds: ReadonlySet<ListKey>;
  onToggleTrackSelection: (trackId: ListKey) => void;
  toolboxHost: TrackToolboxHost;
  resolveTrackMonitored: (track: TrackItem) => boolean | null;
  onToggleTrackMonitored: (albumId: string, trackId: number | string, next: boolean) => Promise<void>;
  onInvalidateAlbumTracks: (albumId: string, artistId: string) => void;
  isTrackActive: (track: TrackItem) => boolean;
}

const AlbumSongsBlock: React.FC<AlbumSongsBlockProps> = React.memo(
  ({
    artist,
    album,
    owned,
    preloadedTracks,
    tracksCacheRef,
    trackVersion,
    songSort,
    outlineColumns,
    gridVars,
    isAdmin,
    canBulkEdit,
    selecting,
    selectedTrackIds,
    onToggleTrackSelection,
    toolboxHost,
    resolveTrackMonitored,
    onToggleTrackMonitored,
    onInvalidateAlbumTracks,
    isTrackActive,
  }) => {
    const artistId = String(artist.id);
    const albumId = String(album.id);
    const cacheKey = `${albumId}:${owned ? '1' : '0'}`;
    const cached = preloadedTracks ? undefined : tracksCacheRef.current.get(cacheKey);
    const [fetchedTracks, setFetchedTracks] = useState<TrackItem[] | null>(() => cached ?? null);
    const [error, setError] = useState<string | null>(null);

    useEffect(() => {
      if (preloadedTracks) {
        setError(null);
        return undefined;
      }
      const hit = tracksCacheRef.current.get(cacheKey);
      if (hit) {
        setFetchedTracks(hit);
        setError(null);
        return undefined;
      }
      const controller = new AbortController();
      setFetchedTracks(null);
      setError(null);
      const loadAll = async (): Promise<void> => {
        const records: TrackItem[] = [];
        for (let page = 1; ; page += 1) {
          const res = await getTracksPaged(
            {
              page,
              pageSize: PAGE_SIZE,
              sortKey: 'album',
              sortDir: 'asc',
              filters: { album_id: albumId, ...(owned ? { has_file: 'true' } : {}) },
            },
            controller.signal
          );
          if (controller.signal.aborted) return;
          records.push(...res.records);
          if (res.records.length === 0 || records.length >= res.total) break;
        }
        tracksCacheRef.current.set(cacheKey, records);
        setFetchedTracks(records);
      };
      void loadAll().catch((err: unknown) => {
        if (controller.signal.aborted) return;
        setError(errorMessage(err, 'Failed to load songs'));
      });
      return () => controller.abort();
    }, [preloadedTracks, albumId, owned, cacheKey, tracksCacheRef, trackVersion]);

    const tracks = preloadedTracks ?? fetchedTracks;
    const sortedTracks = useMemo(
      () => (tracks === null ? null : sortTracks(tracks, songSort)),
      [tracks, songSort]
    );

    const artistExcluded = artist.excluded === true;
    const albumExcluded = album.excluded === true && !artistExcluded;

    const songHost = useMemo<TrackToolboxHost>(
      () => ({
        ...toolboxHost,
        artistExcluded,
        albumExcluded,
        parent: {
          albumId: album.id,
          albumTitle: album.title,
          artistName: artist.name || 'Unknown Artist',
        },
        onChanged: () => onInvalidateAlbumTracks(albumId, artistId),
      }),
      [toolboxHost, artistExcluded, albumExcluded, album.id, album.title, artist.name, onInvalidateAlbumTracks, albumId, artistId]
    );

    if (error) {
      return (
        <div className="border-b border-[#1c1c1c] bg-[#111111] pl-16 pr-3 py-2 text-xs text-status-error">
          {error}
        </div>
      );
    }

    if (sortedTracks === null) {
      return (
        <div className="flex min-h-[36px] items-center border-b border-[#1c1c1c] bg-[#111111] pl-16 pr-3 text-xs font-mono text-neutral-500">
          Loading songs…
        </div>
      );
    }

    if (sortedTracks.length === 0) {
      return (
        <div className="flex min-h-[36px] items-center border-b border-[#1c1c1c] bg-[#111111] pl-16 pr-3 text-xs font-mono text-neutral-500">
          No songs found for this album.
        </div>
      );
    }

    return (
      <div style={gridVars}>
        {sortedTracks.map((t, idx) => {
          const isExcluded = t.excluded === true;
          const monitored = resolveTrackMonitored(t);
          const active = isTrackActive(t);
          const hasFile = Boolean(t.has_file || t.file);
          const showState = monitored !== null || isExcluded || active || hasFile;
          const exclusionTooltip = isExcluded
            ? `${t.exclusion_reason || 'Excluded'}. Remove the exclusion to monitor it.`
            : undefined;
          return (
            <div
              key={t.id}
              role="row"
              className={`grid [grid-template-columns:var(--cols)] xl:[grid-template-columns:var(--cols-xl)] gap-3 items-center px-3 min-h-[36px] border-b border-[#1c1c1c] border-l-2 border-l-transparent hover:bg-[#1a1a1a] ${
                idx % 2 === 0 ? 'bg-[#111111]' : 'bg-[#141414]'
              }`}
            >
              {canBulkEdit && (
                <div role="cell" className="flex items-center justify-center">
                  {selecting ? (
                    <SelectionCheckbox
                      inline
                      name="select-song"
                      checked={selectedTrackIds.has(t.id)}
                      onChange={() => onToggleTrackSelection(t.id)}
                      label={`Select ${t.title ?? 'song'}`}
                    />
                  ) : null}
                </div>
              )}
              {outlineColumns.map((col) => {
                if (col.colKey === 'artist' || col.colKey === 'album' || col.colKey === 'popularity') {
                  return <div key={col.flatCol.key} role="cell" className="min-w-0" />;
                }
                const value = col.renderTrack(t);
                return (
                  <div
                    key={col.flatCol.key}
                    role="cell"
                    className={`min-w-0 font-mono text-compact py-0.5 text-neutral-300 ${
                      col.flatCol.align === 'right' ? 'text-right' : ''
                    }`}
                  >
                    {col.trackTruncate ? (
                      <div className="min-w-0 truncate" title={typeof value === 'string' ? value : undefined}>
                        {value}
                      </div>
                    ) : (
                      <div className="min-w-0 break-words">{value}</div>
                    )}
                  </div>
                );
              })}
              <div role="cell" className="flex items-center justify-end gap-2">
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
                    onChange={(val) => void onToggleTrackMonitored(albumId, t.id, val)}
                    title={exclusionTooltip ?? (monitored ? 'Monitored' : 'Unmonitored')}
                    ariaLabel={isExcluded ? `Excluded: ${t.title}` : `Monitor ${t.title}`}
                  />
                )}
                <Toolbox
                  entity="track"
                  item={t}
                  context="tracks-tab"
                  host={songHost}
                  label={`Tools for ${t.title ?? 'song'}`}
                />
              </div>
            </div>
          );
        })}
      </div>
    );
  }
);
AlbumSongsBlock.displayName = 'AlbumSongsBlock';

interface AlbumRowProps {
  artist: ArtistItem;
  album: AlbumItem;
  rowIndex: number;
  owned: boolean;
  albumArt: boolean;
  isExpanded: boolean;
  isAdmin: boolean;
  lidarrMode: boolean;
  canBulkEdit: boolean;
  selecting: boolean;
  selectedTrackIds: ReadonlySet<ListKey>;
  onToggleTrackSelection: (trackId: ListKey) => void;
  onToggleAlbumSelection: (albumId: string, preloadedTracks?: ReadonlyArray<TrackItem>) => void;
  isAlbumSelectionBusy: (albumId: string) => boolean;
  selectionCacheVersion: number;
  preloadedTracks?: ReadonlyArray<TrackItem>;
  outlineColumns: ReadonlyArray<OutlineColumnSpec>;
  tracksCacheRef: React.MutableRefObject<Map<string, TrackItem[]>>;
  trackVersion: number;
  songSort: SongSortState;
  gridVars: React.CSSProperties;
  toolboxHost: TrackToolboxHost;
  resolveAlbumMonitored: (album: AlbumItem) => boolean | null;
  resolveTrackMonitored: (track: TrackItem) => boolean | null;
  onToggleAlbum: (albumId: string) => void;
  onOpenAlbum: (albumId: string) => void;
  onImportAlbum?: (album: AlbumItem) => void;
  onRenameAlbum?: (album: AlbumItem) => void;
  onRetagAlbum?: (album: AlbumItem) => void;
  onToggleAlbumMonitored: (artistId: string, album: AlbumItem) => Promise<void>;
  onToggleTrackMonitored: (albumId: string, trackId: number | string, next: boolean) => Promise<void>;
  onAlbumChanged: (artistId: string, albumId: string, updated?: AlbumItem) => void;
  onAlbumExcluded: (artistId: string, album: AlbumItem) => void;
  onInvalidateAlbumTracks: (albumId: string, artistId: string) => void;
  onToast: (msg: string, tone?: 'ok' | 'error') => void;
  isAlbumActive: (albumId: string | number) => boolean;
  isTrackActive: (track: TrackItem) => boolean;
}

const AlbumRow: React.FC<AlbumRowProps> = React.memo(
  ({
    artist,
    album,
    rowIndex,
    owned,
    albumArt,
    isExpanded,
    isAdmin,
    lidarrMode,
    canBulkEdit,
    selecting,
    selectedTrackIds,
    onToggleTrackSelection,
    onToggleAlbumSelection,
    isAlbumSelectionBusy,
    selectionCacheVersion,
    preloadedTracks,
    outlineColumns,
    tracksCacheRef,
    trackVersion,
    songSort,
    gridVars,
    toolboxHost,
    resolveAlbumMonitored,
    resolveTrackMonitored,
    onToggleAlbum,
    onOpenAlbum,
    onImportAlbum,
    onRenameAlbum,
    onRetagAlbum,
    onToggleAlbumMonitored,
    onToggleTrackMonitored,
    onAlbumChanged,
    onAlbumExcluded,
    onInvalidateAlbumTracks,
    onToast,
    isAlbumActive,
    isTrackActive,
  }) => {
    const artistId = String(artist.id);
    const albumId = String(album.id);
    const albumTitle = album.title || 'Unknown Album';
    const year = album.year ?? (album.release_date ? album.release_date.slice(0, 4) : null);
    const trackCount = owned
      ? (album.track_file_count ?? album.track_count ?? album.total_tracks)
      : (album.track_count ?? album.total_tracks);
    const albumGenre = genreNames(album.genres).join(', ');
    const isExcluded = album.excluded === true;
    const monitored = resolveAlbumMonitored(album);
    const effectiveAlbum = monitored !== album.monitored ? { ...album, monitored } : album;
    const showSwitch = isAdmin && (monitored !== null || isExcluded);

    const albumTracksForSelection = useMemo(
      () => preloadedTracks ?? tracksCacheRef.current.get(`${albumId}:${owned ? '1' : '0'}`),
      // selectionCacheVersion and trackVersion signal updates to tracksCacheRef
      [preloadedTracks, tracksCacheRef, albumId, owned, selectionCacheVersion, trackVersion]
    );
    const albumChecked =
      selecting &&
      albumTracksForSelection !== undefined &&
      albumTracksForSelection.length > 0 &&
      albumTracksForSelection.every((t) => selectedTrackIds.has(t.id));

    const albumHost = useMemo<AlbumToolboxHost>(
      () => ({
        isAdmin,
        lidarrMode,
        canCollect: !lidarrMode,
        artistExcluded: artist.excluded === true,
        onToast,
        onChanged: (updated) => onAlbumChanged(artistId, albumId, updated),
        onOpenAlbum: (a) => onOpenAlbum(String(a.id)),
        onImport: onImportAlbum,
        onRename: onRenameAlbum,
        onRetag: onRetagAlbum,
        onToggleMonitored: (a) => void onToggleAlbumMonitored(artistId, a),
        onExcluded: (a) => onAlbumExcluded(artistId, a),
      }),
      [
        isAdmin,
        lidarrMode,
        artist.excluded,
        onToast,
        onAlbumChanged,
        artistId,
        albumId,
        onOpenAlbum,
        onImportAlbum,
        onRenameAlbum,
        onRetagAlbum,
        onToggleAlbumMonitored,
        onAlbumExcluded,
      ]
    );

    return (
      <div>
        <div
          role="row"
          onClick={(e) => {
            if (e.target instanceof Element && e.target.closest('button,a,label')) return;
            onToggleAlbum(albumId);
          }}
          className={`grid [grid-template-columns:var(--cols)] xl:[grid-template-columns:var(--cols-xl)] gap-3 items-center px-3 min-h-[36px] border-b border-[#1c1c1c] border-l-2 border-l-transparent cursor-pointer hover:bg-[#1a1a1a] ${
            rowIndex % 2 === 0 ? 'bg-[#111111]' : 'bg-[#141414]'
          }`}
        >
          {canBulkEdit && (
            <div role="cell" className="flex items-center justify-center">
              {selecting ? (
                <SelectionCheckbox
                  inline
                  name="select-album"
                  checked={albumChecked}
                  disabled={isAlbumSelectionBusy(albumId)}
                  onChange={() => onToggleAlbumSelection(albumId, preloadedTracks)}
                  label={`Select all songs in ${albumTitle}`}
                />
              ) : null}
            </div>
          )}
          {outlineColumns.map((col) => {
            if (col.colKey === 'album') {
              return (
                <div key={col.flatCol.key} role="cell" className="flex min-w-0 items-center gap-2 pl-2">
                  <button
                    type="button"
                    onClick={() => onToggleAlbum(albumId)}
                    aria-expanded={isExpanded}
                    aria-label={isExpanded ? `Hide songs for ${albumTitle}` : `Show songs for ${albumTitle}`}
                    className="inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-[3px] text-neutral-400 hover:text-white focus:outline-none focus-visible:ring-1 focus-visible:ring-[#e5a00d]"
                  >
                    <ChevronDown
                      className={`h-4 w-4 transition-transform duration-150 ${isExpanded ? 'rotate-180' : ''}`}
                      aria-hidden="true"
                    />
                  </button>
                  {albumArt && (
                    <CoverImage
                      src={album.cover_url ? sizedArtUrl(album.cover_url, 64) : null}
                      alt=""
                      width={32}
                      height={32}
                      loading="lazy"
                      decoding="async"
                      className="h-8 w-8 shrink-0 rounded-[3px] object-cover"
                      fallback={
                        <div
                          className="flex h-8 w-8 shrink-0 items-center justify-center rounded-[3px] bg-obsidian-elevated text-neutral-600"
                          aria-hidden="true"
                        >
                          <Disc3 className="h-4 w-4" />
                        </div>
                      }
                    />
                  )}
                  <button
                    type="button"
                    onClick={() => onOpenAlbum(albumId)}
                    className="min-w-0 flex-1 truncate text-left font-mono text-compact font-bold text-white hover:underline focus:outline-none focus-visible:ring-1 focus-visible:ring-[#e5a00d]"
                    title={
                      typeof trackCount === 'number'
                        ? `Open album: ${albumTitle} (${trackCount} ${trackCount === 1 ? 'song' : 'songs'})`
                        : `Open album: ${albumTitle}`
                    }
                    aria-label={`Open album ${albumTitle}`}
                  >
                    {albumTitle}
                  </button>
                </div>
              );
            }
            if (col.colKey === 'year') {
              return (
                <div key={col.flatCol.key} role="cell" className="min-w-0 font-mono text-compact py-0.5 text-neutral-400">
                  {year ? <span className="tabular-nums">{year}</span> : null}
                </div>
              );
            }
            if (col.colKey === 'genre') {
              return (
                <div key={col.flatCol.key} role="cell" className="min-w-0 font-mono text-compact py-0.5 text-neutral-400">
                  {albumGenre ? (
                    <div className="min-w-0 truncate" title={formatGenre(albumGenre)}>
                      {formatGenre(albumGenre)}
                    </div>
                  ) : null}
                </div>
              );
            }
            if (col.colKey === 'title') {
              return (
                <div key={col.flatCol.key} role="cell" className="min-w-0 font-mono text-xs py-0.5 text-neutral-500 tabular-nums">
                  {typeof trackCount === 'number' ? (
                    <div className="min-w-0 truncate">
                      {trackCount} {trackCount === 1 ? 'song' : 'songs'}
                    </div>
                  ) : null}
                </div>
              );
            }
            if (col.colKey === 'added') {
              return (
                <div key={col.flatCol.key} role="cell" className="min-w-0 font-mono text-compact py-0.5 text-neutral-400">
                  {album.created_at ? (
                    <div className="min-w-0 truncate tabular-nums" title={formatDateTime(album.created_at)}>
                      {formatAddedDate(album.created_at)}
                    </div>
                  ) : null}
                </div>
              );
            }
            return <div key={col.flatCol.key} role="cell" className="min-w-0" />;
          })}
          <div role="cell" className="flex items-center justify-end gap-2">
            <MonitorLed state={deriveAlbumLed(effectiveAlbum, isAlbumActive(album.id))} />
            {showSwitch && (
              <TactileSwitch
                checked={!isExcluded && monitored === true}
                disabled={isExcluded}
                variant={isExcluded ? 'danger' : 'default'}
                title={
                  isExcluded
                    ? `${album.exclusion_reason || 'Excluded'}. Remove the exclusion to monitor it.`
                    : (monitored ? 'Monitored' : 'Unmonitored')
                }
                ariaLabel={isExcluded ? `Excluded: ${albumTitle}` : `Monitor ${albumTitle}`}
                onChange={() => void onToggleAlbumMonitored(artistId, effectiveAlbum)}
              />
            )}
            <Toolbox
              entity="album"
              item={effectiveAlbum}
              context="tracks-tab"
              host={albumHost}
              label={`Tools for ${albumTitle}`}
            />
          </div>
        </div>

        {isExpanded && (
          <AlbumSongsBlock
            artist={artist}
            album={effectiveAlbum}
            owned={owned}
            preloadedTracks={preloadedTracks}
            tracksCacheRef={tracksCacheRef}
            trackVersion={trackVersion}
            songSort={songSort}
            outlineColumns={outlineColumns}
            gridVars={gridVars}
            isAdmin={isAdmin}
            canBulkEdit={canBulkEdit}
            selecting={selecting}
            selectedTrackIds={selectedTrackIds}
            onToggleTrackSelection={onToggleTrackSelection}
            toolboxHost={toolboxHost}
            resolveTrackMonitored={resolveTrackMonitored}
            onToggleTrackMonitored={onToggleTrackMonitored}
            onInvalidateAlbumTracks={onInvalidateAlbumTracks}
            isTrackActive={isTrackActive}
          />
        )}
      </div>
    );
  }
);
AlbumRow.displayName = 'AlbumRow';

interface ArtistAlbumsBlockProps {
  artist: ArtistItem;
  owned: boolean;
  albumArt: boolean;
  isAdmin: boolean;
  lidarrMode: boolean;
  canBulkEdit: boolean;
  selecting: boolean;
  selectedTrackIds: ReadonlySet<ListKey>;
  onToggleTrackSelection: (trackId: ListKey) => void;
  onToggleAlbumSelection: (albumId: string, preloadedTracks?: ReadonlyArray<TrackItem>) => void;
  isAlbumSelectionBusy: (albumId: string) => boolean;
  selectionCacheVersion: number;
  preloadedAlbums?: ReadonlyArray<SearchAlbumGroup>;
  albumsCacheRef: React.MutableRefObject<Map<string, AlbumItem[]>>;
  tracksCacheRef: React.MutableRefObject<Map<string, TrackItem[]>>;
  albumVersion: number;
  trackVersion: number;
  albumSort: AlbumSortState;
  songSort: SongSortState;
  expandedAlbums: ReadonlySet<string>;
  onToggleAlbum: (albumId: string) => void;
  onOpenAlbum: (albumId: string) => void;
  onImportAlbum?: (album: AlbumItem) => void;
  onRenameAlbum?: (album: AlbumItem) => void;
  onRetagAlbum?: (album: AlbumItem) => void;
  outlineColumns: ReadonlyArray<OutlineColumnSpec>;
  gridVars: React.CSSProperties;
  toolboxHost: TrackToolboxHost;
  resolveAlbumMonitored: (album: AlbumItem) => boolean | null;
  resolveTrackMonitored: (track: TrackItem) => boolean | null;
  onToggleAlbumMonitored: (artistId: string, album: AlbumItem) => Promise<void>;
  onToggleTrackMonitored: (albumId: string, trackId: number | string, next: boolean) => Promise<void>;
  onAlbumChanged: (artistId: string, albumId: string, updated?: AlbumItem) => void;
  onAlbumExcluded: (artistId: string, album: AlbumItem) => void;
  onInvalidateAlbumTracks: (albumId: string, artistId: string) => void;
  onToast: (msg: string, tone?: 'ok' | 'error') => void;
  isAlbumActive: (albumId: string | number) => boolean;
  isTrackActive: (track: TrackItem) => boolean;
}

const ArtistAlbumsBlock: React.FC<ArtistAlbumsBlockProps> = React.memo(
  ({
    artist,
    owned,
    albumArt,
    isAdmin,
    lidarrMode,
    canBulkEdit,
    selecting,
    selectedTrackIds,
    onToggleTrackSelection,
    onToggleAlbumSelection,
    isAlbumSelectionBusy,
    selectionCacheVersion,
    preloadedAlbums,
    albumsCacheRef,
    tracksCacheRef,
    albumVersion,
    trackVersion,
    albumSort,
    songSort,
    expandedAlbums,
    onToggleAlbum,
    onOpenAlbum,
    onImportAlbum,
    onRenameAlbum,
    onRetagAlbum,
    outlineColumns,
    gridVars,
    toolboxHost,
    resolveAlbumMonitored,
    resolveTrackMonitored,
    onToggleAlbumMonitored,
    onToggleTrackMonitored,
    onAlbumChanged,
    onAlbumExcluded,
    onInvalidateAlbumTracks,
    onToast,
    isAlbumActive,
    isTrackActive,
  }) => {
    const artistId = String(artist.id);
    const cacheKey = `${artistId}:${owned ? '1' : '0'}`;
    const cached = preloadedAlbums ? undefined : albumsCacheRef.current.get(cacheKey);
    const [fetchedAlbums, setFetchedAlbums] = useState<AlbumItem[] | null>(() => cached ?? null);
    const [error, setError] = useState<string | null>(null);

    useEffect(() => {
      if (preloadedAlbums) {
        setError(null);
        return undefined;
      }
      const hit = albumsCacheRef.current.get(cacheKey);
      if (hit) {
        setFetchedAlbums(hit);
        setError(null);
        return undefined;
      }
      const controller = new AbortController();
      setFetchedAlbums(null);
      setError(null);
      const loadAll = async (): Promise<void> => {
        const records: AlbumItem[] = [];
        for (let page = 1; ; page += 1) {
          const res = await getAlbumsPaged(
            {
              page,
              pageSize: PAGE_SIZE,
              sortKey: 'release_date',
              sortDir: 'asc',
              filters: { artist_id: artistId, ...(owned ? { has_file: 'true' } : {}) },
            },
            controller.signal
          );
          if (controller.signal.aborted) return;
          records.push(...res.records);
          if (res.records.length === 0 || records.length >= res.total) break;
        }
        albumsCacheRef.current.set(cacheKey, records);
        setFetchedAlbums(records);
      };
      void loadAll().catch((err: unknown) => {
        if (controller.signal.aborted) return;
        setError(errorMessage(err, 'Failed to load albums'));
      });
      return () => controller.abort();
    }, [preloadedAlbums, artistId, owned, cacheKey, albumsCacheRef, albumVersion]);

    const preloadedTrackMap = useMemo(() => {
      if (!preloadedAlbums) return null;
      const map = new Map<string, TrackItem[]>();
      for (const entry of preloadedAlbums) {
        map.set(String(entry.album.id), entry.tracks);
      }
      return map;
    }, [preloadedAlbums]);

    const albums = useMemo(
      () => (preloadedAlbums ? preloadedAlbums.map((entry) => entry.album) : fetchedAlbums),
      [preloadedAlbums, fetchedAlbums]
    );

    const sortedAlbums = useMemo(
      () => (albums === null ? null : sortAlbums(albums, albumSort)),
      [albums, albumSort]
    );

    if (error) {
      return (
        <div className="border-b border-[#1c1c1c] bg-obsidian-surface pl-12 pr-3 py-2 text-xs text-status-error">
          {error}
        </div>
      );
    }

    if (sortedAlbums === null) {
      return (
        <div className="flex min-h-[36px] items-center border-b border-[#1c1c1c] bg-obsidian-surface pl-12 pr-3 text-xs font-mono text-neutral-500">
          Loading albums…
        </div>
      );
    }

    if (sortedAlbums.length === 0) {
      return (
        <div className="flex min-h-[36px] items-center border-b border-[#1c1c1c] bg-obsidian-surface pl-12 pr-3 text-xs font-mono text-neutral-500">
          No albums found for this artist.
        </div>
      );
    }

    return (
      <div className="relative" style={gridVars}>
        {sortedAlbums.map((album, idx) => {
          const albumId = String(album.id);
          return (
            <AlbumRow
              key={albumId}
              artist={artist}
              album={album}
              rowIndex={idx}
              owned={owned}
              albumArt={albumArt}
              isExpanded={expandedAlbums.has(albumId)}
              isAdmin={isAdmin}
              lidarrMode={lidarrMode}
              canBulkEdit={canBulkEdit}
              selecting={selecting}
              selectedTrackIds={selectedTrackIds}
              onToggleTrackSelection={onToggleTrackSelection}
              onToggleAlbumSelection={onToggleAlbumSelection}
              isAlbumSelectionBusy={isAlbumSelectionBusy}
              selectionCacheVersion={selectionCacheVersion}
              preloadedTracks={preloadedTrackMap?.get(albumId)}
              outlineColumns={outlineColumns}
              tracksCacheRef={tracksCacheRef}
              trackVersion={trackVersion}
              songSort={songSort}
              gridVars={gridVars}
              toolboxHost={toolboxHost}
              resolveAlbumMonitored={resolveAlbumMonitored}
              resolveTrackMonitored={resolveTrackMonitored}
              onToggleAlbum={onToggleAlbum}
              onOpenAlbum={onOpenAlbum}
              onImportAlbum={onImportAlbum}
              onRenameAlbum={onRenameAlbum}
              onRetagAlbum={onRetagAlbum}
              onToggleAlbumMonitored={onToggleAlbumMonitored}
              onToggleTrackMonitored={onToggleTrackMonitored}
              onAlbumChanged={onAlbumChanged}
              onAlbumExcluded={onAlbumExcluded}
              onInvalidateAlbumTracks={onInvalidateAlbumTracks}
              onToast={onToast}
              isAlbumActive={isAlbumActive}
              isTrackActive={isTrackActive}
            />
          );
        })}
      </div>
    );
  }
);
ArtistAlbumsBlock.displayName = 'ArtistAlbumsBlock';

interface ArtistShowcaseOverlayProps {
  artist: ArtistItem;
  artistId: string;
  albumCount: number;
  trackCount: number;
  headerHeight: number;
  canBulkEdit: boolean;
  gridVars: React.CSSProperties;
  closing: boolean;
  onOpenArtist: (artistId: string) => void;
}

const ArtistShowcaseOverlay: React.FC<ArtistShowcaseOverlayProps> = React.memo(
  ({ artist, artistId, albumCount, trackCount, headerHeight, canBulkEdit, gridVars, closing, onOpenArtist }) => {
    const [grown, setGrown] = useState<boolean>(() => prefersReducedMotion());

    useEffect(() => {
      if (prefersReducedMotion()) {
        setGrown(true);
        return undefined;
      }
      const raf = requestAnimationFrame(() => setGrown(true));
      return () => cancelAnimationFrame(raf);
    }, []);

    const showExpanded = !closing && grown;
    const size = showExpanded ? SHOWCASE_SIZE : SHOWCASE_THUMB_SIZE;

    return (
      <div
        className="pointer-events-none absolute inset-0 z-[2] grid [grid-template-columns:var(--cols)] xl:[grid-template-columns:var(--cols-xl)] gap-3 px-3 border-l-2 border-l-transparent"
        style={gridVars}
      >
        {canBulkEdit && <div />}
        <div className="relative h-full min-w-0">
          <div className="sticky pl-11 py-1" style={{ top: headerHeight }}>
            <div
              style={{ width: size, height: size }}
              className="relative overflow-hidden rounded-[4px] transition-[width,height] duration-[250ms] ease-out motion-reduce:transition-none"
            >
              <CoverImage
                src={artist.image_url ? sizedArtUrl(artist.image_url, 250) : null}
                alt=""
                width={SHOWCASE_SIZE}
                height={SHOWCASE_SIZE}
                loading="lazy"
                decoding="async"
                className="h-full w-full rounded-[4px] object-cover"
                fallback={
                  <div
                    className="flex h-full w-full items-center justify-center rounded-[4px] bg-obsidian-elevated text-neutral-600"
                    aria-hidden="true"
                  >
                    <User className="h-1/2 w-1/2" />
                  </div>
                }
              />
              <div
                className={`pointer-events-none absolute inset-x-0 bottom-0 rounded-b-[4px] bg-gradient-to-t from-black/80 to-transparent px-2 pb-1.5 pt-6 transition-[opacity,transform] duration-[250ms] ease-out motion-reduce:transition-none ${
                  showExpanded ? 'opacity-100 translate-y-0' : 'opacity-0 translate-y-1.5'
                }`}
              >
                <button
                  type="button"
                  onClick={(e) => {
                    e.stopPropagation();
                    onOpenArtist(artistId);
                  }}
                  tabIndex={showExpanded ? 0 : -1}
                  className="pointer-events-auto block w-full truncate text-left text-xs font-bold text-white hover:underline focus:outline-none focus-visible:ring-1 focus-visible:ring-[#e5a00d]"
                  title={`Open artist: ${artist.name} (${albumCount} ${albumCount === 1 ? 'album' : 'albums'}, ${trackCount} ${trackCount === 1 ? 'song' : 'songs'})`}
                  aria-label={`Open artist ${artist.name}`}
                >
                  {artist.name}
                </button>
              </div>
            </div>
          </div>
        </div>
      </div>
    );
  }
);
ArtistShowcaseOverlay.displayName = 'ArtistShowcaseOverlay';

interface ArtistActionsCellProps {
  artist: ArtistItem;
  isAdmin: boolean;
  lidarrMode: boolean;
  monitored: boolean | null;
  inProgress: boolean;
  onToggleArtistMonitored: (artist: ArtistItem, next: boolean) => Promise<void>;
  onArtistChanged: (artistId: string) => void;
  onArtistExcluded: (artist: ArtistItem) => void;
  onRenameArtist?: (artistId: string) => void;
  onRetagArtist?: (artistId: string) => void;
  onToast: (msg: string, tone?: 'ok' | 'error') => void;
}

const ArtistActionsCell: React.FC<ArtistActionsCellProps> = React.memo(
  ({
    artist,
    isAdmin,
    lidarrMode,
    monitored,
    inProgress,
    onToggleArtistMonitored,
    onArtistChanged,
    onArtistExcluded,
    onRenameArtist,
    onRetagArtist,
    onToast,
  }) => {
    const artistId = String(artist.id);
    const isExcluded = artist.excluded === true;
    const showSwitch = isAdmin && (monitored !== null || isExcluded);

    const artistHost = useMemo<ArtistToolboxHost>(
      () => ({
        isAdmin,
        lidarrMode,
        canCollect: !lidarrMode,
        onToast,
        onChanged: () => onArtistChanged(artistId),
        onRename: onRenameArtist ? (a) => onRenameArtist(String(a.id)) : undefined,
        onRetag: onRetagArtist ? (a) => onRetagArtist(String(a.id)) : undefined,
        onExcluded: (a) => onArtistExcluded(a),
      }),
      [isAdmin, lidarrMode, onToast, onArtistChanged, artistId, onRenameArtist, onRetagArtist, onArtistExcluded]
    );

    return (
      <div className="flex items-center justify-end gap-2">
        <MonitorLed
          state={deriveStatusLed({
            monitored,
            excluded: isExcluded,
            total: artist.track_count,
            files: artist.track_file_count,
            missing: artist.missing_track_count,
            cutoffUnmet: artist.cutoff_unmet_track_count,
            inProgress,
            collectingMissing: artist.collecting_missing_track_count,
          })}
        />
        {showSwitch && (
          <TactileSwitch
            checked={!isExcluded && monitored === true}
            disabled={isExcluded}
            variant={isExcluded ? 'danger' : 'default'}
            onChange={(val) => void onToggleArtistMonitored(artist, val)}
            title={
              isExcluded
                ? `${artist.exclusion_reason || 'Excluded'}. Remove the exclusion to monitor it.`
                : (monitored ? 'Monitored' : 'Unmonitored')
            }
            ariaLabel={isExcluded ? `Excluded: ${artist.name}` : `Monitor ${artist.name}`}
          />
        )}
        <Toolbox
          entity="artist"
          item={artist}
          context="tracks-tab"
          host={artistHost}
          label={`Tools for ${artist.name}`}
        />
      </div>
    );
  }
);
ArtistActionsCell.displayName = 'ArtistActionsCell';

/** Desktop Tracks outline: Artist > Album > Song sharing one column grid and one sticky header row. */
export const TracksOutline: React.FC<TracksOutlineProps> = ({
  query,
  monitoredOnly,
  ownedOnly,
  status,
  statusFilter,
  facets,
  reloadToken,
  refreshToken = 0,
  columnKeys,
  artistArt,
  albumArt,
  isAdmin,
  lidarrMode,
  canBulkEdit,
  selecting,
  selectedTrackIds,
  onEnterSelection,
  onToggleTrackSelection,
  onSetTrackSelection,
  onSelectAllTracks,
  onClearSelection,
  selectAllBusy,
  allMatchingCount,
  onToggleArtistMonitored,
  onToggleAlbumMonitored,
  onToggleTrackMonitored,
  onToast,
  toolboxHost,
  onOpenArtist,
  onOpenAlbum,
  onImportAlbum,
  onRenameAlbum,
  onRetagAlbum,
  onRenameArtist,
  onRetagArtist,
  footer,
  onTotalChange,
}) => {
  const trimmedQuery = query.trim();
  const isSearchMode = trimmedQuery.length > 0;
  const owned = ownedOnly && !statusFilter && !monitoredOnly;
  const catalogFilters = useMemo<Readonly<Record<string, string | readonly string[]>>>(
    () => ({
      ...(facets ?? {}),
      ...(statusFilter ? { status: statusFilter } : {}),
      ...(owned ? { has_file: 'true' } : {}),
    }),
    [facets, statusFilter, owned]
  );

  const { list: browseList, index, sortKey: artistSortKey, sortDir: artistSortDir, changeSort } =
    useLibraryCatalog<ArtistItem>({
      fetchPage: fetchArtists,
      fetchIndex: getArtistsIndex,
      getKey: getArtistKey,
      sortOptions: ARTIST_SORT_OPTIONS,
      query,
      monitoredOnly,
      enabled: !isSearchMode,
      extraFilters: catalogFilters,
      persistKey: 'library:tracks-artists',
    });
  const { reload, refresh } = browseList;
  const { isArtistActive, isAlbumActive, isTrackActive } = useLibraryInProgressView();

  const artistOverrides = useMonitoredOverrides();
  const albumOverrides = useMonitoredOverrides();
  const trackOverrides = useMonitoredOverrides();

  const [activeLevel, setActiveLevel] = useState<SortLevel>('artist');
  const [albumSort, setAlbumSort] = useState<AlbumSortState>({ key: 'year', dir: 'asc' });
  const [songSort, setSongSort] = useState<SongSortState>({ key: 'track', dir: 'asc' });

  const [expandedArtists, setExpandedArtists] = useState<ReadonlySet<string>>(() => new Set());
  const [closingArtists, setClosingArtists] = useState<ReadonlySet<string>>(() => new Set());
  const closingTimersRef = useRef<Map<string, number>>(new Map());
  const [expandedAlbums, setExpandedAlbums] = useState<ReadonlySet<string>>(() => new Set());

  useEffect(() => {
    const timers = closingTimersRef.current;
    return () => {
      for (const timer of timers.values()) {
        window.clearTimeout(timer);
      }
      timers.clear();
    };
  }, []);
  const [albumVersion, setAlbumVersion] = useState<number>(0);
  const [trackVersion, setTrackVersion] = useState<number>(0);
  const [selectionCacheVersion, setSelectionCacheVersion] = useState<number>(0);

  const albumsCacheRef = useRef<Map<string, AlbumItem[]>>(new Map());
  const tracksCacheRef = useRef<Map<string, TrackItem[]>>(new Map());
  const artistTrackIdsCacheRef = useRef<Map<string, ListKey[]>>(new Map());
  const pendingAlbumSelectionRef = useRef<Set<string>>(new Set());
  const pendingArtistSelectionRef = useRef<Set<string>>(new Set());

  const [searchState, setSearchState] = useState<{
    groups: SearchArtistGroup[];
    allTrackIds: ListKey[];
    albumMapByArtist: Map<string, SearchAlbumGroup[]>;
    loading: boolean;
    error: string | null;
    capped: boolean;
    generation: number;
  }>({
    groups: [],
    allTrackIds: [],
    albumMapByArtist: new Map(),
    loading: false,
    error: null,
    capped: false,
    generation: 0,
  });
  const [searchReloadNonce, setSearchReloadNonce] = useState<number>(0);

  const hasActiveFacets = Boolean(facets && Object.keys(facets).length > 0);
  const filtersKey = JSON.stringify([query, monitoredOnly, owned, statusFilter, facets ?? {}]);

  const searchFilters = useMemo<Record<string, string | readonly string[]>>(
    () => ({
      ...catalogFilters,
      q: trimmedQuery,
      monitored_only: monitoredOnly ? 'true' : '',
    }),
    [catalogFilters, trimmedQuery, monitoredOnly]
  );

  useEffect(() => {
    if (!isSearchMode) {
      setSearchState((prev) =>
        prev.groups.length === 0 && !prev.loading && prev.error === null && !prev.capped
          ? prev
          : {
              groups: [],
              allTrackIds: [],
              albumMapByArtist: new Map(),
              loading: false,
              error: null,
              capped: false,
              generation: prev.generation + 1,
            }
      );
      return undefined;
    }

    const controller = new AbortController();
    setSearchState((prev) => ({
      ...prev,
      loading: true,
      error: null,
      capped: false,
    }));

    const run = async (): Promise<void> => {
      const records: TrackItem[] = [];
      let serverTotal = 0;
      for (let page = 1; ; page += 1) {
        const res = await getTracksPaged(
          { page, pageSize: PAGE_SIZE, sortKey: 'artist', sortDir: 'asc', filters: searchFilters },
          controller.signal
        );
        if (controller.signal.aborted) return;
        serverTotal = res.total;
        const remaining = SEARCH_SONG_CAP - records.length;
        if (remaining > 0) {
          records.push(...res.records.slice(0, remaining));
        }
        if (res.records.length === 0 || records.length >= SEARCH_SONG_CAP || records.length >= res.total) {
          break;
        }
      }
      if (controller.signal.aborted) return;
      const tree = buildSearchTree(records);
      setExpandedArtists(new Set(tree.artistIds));
      setExpandedAlbums(new Set(tree.albumIds));
      setSearchState((prev) => ({
        groups: tree.artists,
        allTrackIds: tree.allTrackIds,
        albumMapByArtist: tree.albumMapByArtist,
        loading: false,
        error: null,
        capped: records.length >= SEARCH_SONG_CAP && serverTotal > SEARCH_SONG_CAP,
        generation: prev.generation + 1,
      }));
    };

    void run().catch((err: unknown) => {
      if (controller.signal.aborted) return;
      setSearchState((prev) => ({
        ...prev,
        groups: [],
        allTrackIds: [],
        albumMapByArtist: new Map(),
        loading: false,
        error: errorMessage(err, 'Failed to search tracks'),
        capped: false,
      }));
    });

    return () => controller.abort();
  }, [isSearchMode, searchFilters, reloadToken, refreshToken, searchReloadNonce]);

  const sortedSearchGroups = useMemo(
    () => (isSearchMode ? sortSearchArtists(searchState.groups, artistSortKey, artistSortDir) : []),
    [isSearchMode, searchState.groups, artistSortKey, artistSortDir]
  );

  const searchArtists = useMemo(
    () => sortedSearchGroups.map((g) => g.artist),
    [sortedSearchGroups]
  );

  const searchArtistTrackIdsMap = useMemo(() => {
    const map = new Map<string, ListKey[]>();
    for (const g of sortedSearchGroups) {
      map.set(String(g.artist.id), g.trackIds);
    }
    return map;
  }, [sortedSearchGroups]);

  const searchScrollerRef = useRef<((index: number) => void) | null>(null);
  const searchList = useMemo<VirtualPagedList<ArtistItem>>(
    () => ({
      total: searchArtists.length,
      loading: searchState.loading,
      error: searchState.error,
      mode: lidarrMode ? 'lidarr' : 'native',
      version: searchState.generation,
      generation: searchState.generation,
      getItem: (idx) => searchArtists[idx],
      getLoadedItems: () => searchArtists,
      ensureRange: () => {},
      scrollToOffset: (idx) => searchScrollerRef.current?.(idx),
      bindScroller: (fn) => {
        searchScrollerRef.current = fn;
        return () => {
          if (searchScrollerRef.current === fn) searchScrollerRef.current = null;
        };
      },
      refresh: async () => {
        setSearchReloadNonce((n) => n + 1);
      },
      removeItems: () => {},
      reload: () => setSearchReloadNonce((n) => n + 1),
      retry: () => setSearchReloadNonce((n) => n + 1),
    }),
    [searchArtists, searchState.loading, searchState.error, searchState.generation, lidarrMode]
  );

  const activeList = isSearchMode ? searchList : browseList;

  useEffect(() => {
    if (!isSearchMode) {
      setExpandedArtists(new Set());
      setExpandedAlbums(new Set());
    }
    albumsCacheRef.current.clear();
    tracksCacheRef.current.clear();
    artistTrackIdsCacheRef.current.clear();
    setSelectionCacheVersion((v) => v + 1);
  }, [filtersKey, isSearchMode]);

  useEffect(() => {
    onTotalChange?.(activeList.total);
  }, [activeList.total, onTotalChange]);

  useEffect(() => {
    if (reloadToken > 0) {
      albumsCacheRef.current.clear();
      tracksCacheRef.current.clear();
      artistTrackIdsCacheRef.current.clear();
      setAlbumVersion((v) => v + 1);
      setTrackVersion((v) => v + 1);
      setSelectionCacheVersion((v) => v + 1);
      if (!isSearchMode) reload();
    }
  }, [reloadToken, reload, isSearchMode]);

  useEffect(() => {
    if (refreshToken > 0) {
      albumsCacheRef.current.clear();
      tracksCacheRef.current.clear();
      artistTrackIdsCacheRef.current.clear();
      setAlbumVersion((v) => v + 1);
      setTrackVersion((v) => v + 1);
      setSelectionCacheVersion((v) => v + 1);
      if (!isSearchMode) void refresh();
    }
  }, [refreshToken, refresh, isSearchMode]);

  interface PendingArtistAnchor {
    artistId: string;
    scroller: HTMLElement;
    offsetBefore: number;
    hadPrevAbove: boolean;
  }

  const pendingAnchorRef = useRef<PendingArtistAnchor | null>(null);

  useLayoutEffect(() => {
    if (isSearchMode) {
      pendingAnchorRef.current = null;
      return undefined;
    }
    const pending = pendingAnchorRef.current;
    if (!pending) return undefined;

    const { artistId, scroller, offsetBefore, hadPrevAbove } = pending;
    const cellEl = scroller.querySelector<HTMLElement>(`[data-artist-row-id="${CSS.escape(artistId)}"]`);
    const wrapperEl = cellEl?.closest<HTMLElement>('[data-index]') ?? cellEl;
    if (!wrapperEl) {
      pendingAnchorRef.current = null;
      return undefined;
    }

    const ensurePhotoVisible = (): void => {
      if (!artistArt) return;
      const rowRect = wrapperEl.getBoundingClientRect();
      const scrollerRect = scroller.getBoundingClientRect();
      const photoBottom = rowRect.top + SHOWCASE_PAD_Y + SHOWCASE_SIZE;
      if (photoBottom > scrollerRect.bottom) {
        scroller.scrollTop += photoBottom - scrollerRect.bottom;
      }
    };

    if (!hadPrevAbove) {
      pendingAnchorRef.current = null;
      ensurePhotoVisible();
      return undefined;
    }

    const anchorAndFinish = (): boolean => {
      const currentOffset = wrapperEl.getBoundingClientRect().top - scroller.getBoundingClientRect().top;
      const delta = currentOffset - offsetBefore;
      if (Math.abs(delta) > 0.5) {
        scroller.scrollTop += delta;
        ensurePhotoVisible();
        return true;
      }
      return false;
    };

    if (anchorAndFinish()) {
      pendingAnchorRef.current = null;
      return undefined;
    }

    let done = false;
    const finish = (): void => {
      if (done) return;
      done = true;
      observer.disconnect();
      window.clearTimeout(timer);
      pendingAnchorRef.current = null;
    };

    const observer = new MutationObserver(() => {
      if (anchorAndFinish()) {
        finish();
      }
    });
    observer.observe(wrapperEl, { attributes: true, attributeFilter: ['style'] });

    const timer = window.setTimeout(() => {
      ensurePhotoVisible();
      finish();
    }, 120);

    return () => {
      if (!done) {
        observer.disconnect();
        window.clearTimeout(timer);
      }
    };
  }, [expandedArtists, isSearchMode, artistArt]);

  const cancelCloseTimer = useCallback((artistId: string): void => {
    const existing = closingTimersRef.current.get(artistId);
    if (existing !== undefined) {
      window.clearTimeout(existing);
      closingTimersRef.current.delete(artistId);
    }
    setClosingArtists((prev) => {
      if (!prev.has(artistId)) return prev;
      const next = new Set(prev);
      next.delete(artistId);
      return next;
    });
  }, []);

  const beginClosingArtist = useCallback(
    (artistId: string, clearAlbums: boolean): void => {
      if (!artistArt || prefersReducedMotion()) {
        cancelCloseTimer(artistId);
        setExpandedArtists((prev) => {
          if (!prev.has(artistId)) return prev;
          const next = new Set(prev);
          next.delete(artistId);
          return next;
        });
        if (clearAlbums) setExpandedAlbums(new Set());
        return;
      }
      if (closingTimersRef.current.has(artistId)) return;
      setClosingArtists((prev) => {
        if (prev.has(artistId)) return prev;
        const next = new Set(prev);
        next.add(artistId);
        return next;
      });
      const timer = window.setTimeout(() => {
        closingTimersRef.current.delete(artistId);
        setClosingArtists((prev) => {
          if (!prev.has(artistId)) return prev;
          const next = new Set(prev);
          next.delete(artistId);
          return next;
        });
        setExpandedArtists((prev) => {
          if (!prev.has(artistId)) return prev;
          const next = new Set(prev);
          next.delete(artistId);
          return next;
        });
        if (clearAlbums) setExpandedAlbums(new Set());
      }, SHOWCASE_ANIMATION_MS);
      closingTimersRef.current.set(artistId, timer);
    },
    [artistArt, cancelCloseTimer]
  );

  const toggleArtist = useCallback(
    (artistId: string, sourceEl?: HTMLElement | null): void => {
      if (isSearchMode || selecting) {
        if (expandedArtists.has(artistId) && !closingArtists.has(artistId)) {
          beginClosingArtist(artistId, false);
          return;
        }
        cancelCloseTimer(artistId);
        setExpandedArtists((prev) => {
          if (prev.has(artistId)) return prev;
          const next = new Set(prev);
          next.add(artistId);
          return next;
        });
        return;
      }
      if (expandedArtists.has(artistId) && !closingArtists.has(artistId)) {
        beginClosingArtist(artistId, true);
        return;
      }
      cancelCloseTimer(artistId);
      const prevId = expandedArtists.values().next().value as string | undefined;
      let hadPrevAbove = false;
      if (prevId && prevId !== artistId) {
        cancelCloseTimer(prevId);
        let prevIdx = -1;
        let nextIdx = -1;
        for (let i = 0; i < activeList.total; i += 1) {
          const item = activeList.getItem(i);
          if (!item) continue;
          const id = String(item.id);
          if (id === prevId) prevIdx = i;
          else if (id === artistId) nextIdx = i;
          if (prevIdx >= 0 && nextIdx >= 0) break;
        }
        hadPrevAbove = prevIdx >= 0 && nextIdx > prevIdx;
      }
      const scroller = sourceEl?.closest('.virtual-scroll');
      const wrapperEl = sourceEl?.closest('[data-index]') ?? sourceEl;
      if (scroller instanceof HTMLElement && wrapperEl instanceof HTMLElement) {
        pendingAnchorRef.current = {
          artistId,
          scroller,
          offsetBefore: wrapperEl.getBoundingClientRect().top - scroller.getBoundingClientRect().top,
          hadPrevAbove,
        };
      } else {
        pendingAnchorRef.current = null;
      }
      setExpandedArtists(new Set([artistId]));
      setExpandedAlbums(new Set());
    },
    [isSearchMode, selecting, expandedArtists, closingArtists, beginClosingArtist, cancelCloseTimer, activeList]
  );

  const toggleAlbum = useCallback((albumId: string): void => {
    setExpandedAlbums((prev) => {
      const next = new Set(prev);
      if (next.has(albumId)) next.delete(albumId);
      else next.add(albumId);
      return next;
    });
  }, []);

  const invalidateArtistCaches = useCallback((artistId: string): void => {
    const prefix = `${artistId}:`;
    let removedAlbums: AlbumItem[] = [];
    for (const [k, listForKey] of albumsCacheRef.current.entries()) {
      if (k.startsWith(prefix)) {
        removedAlbums = removedAlbums.concat(listForKey);
        albumsCacheRef.current.delete(k);
      }
    }
    for (const a of removedAlbums) {
      const aPrefix = `${String(a.id)}:`;
      for (const tk of tracksCacheRef.current.keys()) {
        if (tk.startsWith(aPrefix)) tracksCacheRef.current.delete(tk);
      }
    }
    setAlbumVersion((v) => v + 1);
    setTrackVersion((v) => v + 1);
  }, []);

  const patchCachedAlbum = useCallback(
    (artistId: string, albumId: string | number, patch: Partial<AlbumItem>): void => {
      const prefix = `${artistId}:`;
      const targetId = String(albumId);
      let changed = false;
      for (const [k, listForKey] of albumsCacheRef.current.entries()) {
        if (!k.startsWith(prefix)) continue;
        albumsCacheRef.current.set(
          k,
          listForKey.map((item) => (String(item.id) === targetId ? { ...item, ...patch } : item))
        );
        changed = true;
      }
      if (changed) setAlbumVersion((v) => v + 1);
    },
    []
  );

  const patchCachedAlbumTracksMonitored = useCallback((albumId: string | number, monitored: boolean): void => {
    const prefix = `${String(albumId)}:`;
    let changed = false;
    for (const [k, listForKey] of tracksCacheRef.current.entries()) {
      if (!k.startsWith(prefix)) continue;
      tracksCacheRef.current.set(
        k,
        listForKey.map((t) => (t.excluded ? t : { ...t, monitored }))
      );
      changed = true;
    }
    if (changed) setTrackVersion((v) => v + 1);
  }, []);

  const patchCachedTrackMonitored = useCallback(
    (albumId: string, trackId: number | string, monitored: boolean): void => {
      const prefix = `${albumId}:`;
      const targetId = String(trackId);
      let changed = false;
      for (const [k, listForKey] of tracksCacheRef.current.entries()) {
        if (!k.startsWith(prefix)) continue;
        tracksCacheRef.current.set(
          k,
          listForKey.map((t) => (String(t.id) === targetId ? { ...t, monitored } : t))
        );
        changed = true;
      }
      if (changed) setTrackVersion((v) => v + 1);
    },
    []
  );

  const handleArtistToggle = useCallback(
    async (artist: ArtistItem, next: boolean): Promise<void> => {
      artistOverrides.set(artist.id, next);
      try {
        await onToggleArtistMonitored(artist.id, next);
        invalidateArtistCaches(String(artist.id));
        await refresh();
      } catch (err: unknown) {
        onToast(errorMessage(err, 'Failed to update artist monitoring'), 'error');
      } finally {
        artistOverrides.clear(artist.id);
      }
    },
    [artistOverrides, onToggleArtistMonitored, invalidateArtistCaches, refresh, onToast]
  );

  const handleAlbumToggle = useCallback(
    async (artistId: string, album: AlbumItem): Promise<void> => {
      const current = albumOverrides.resolve(album.id, album.monitored ?? null) === true;
      const next = !current;
      albumOverrides.set(album.id, next);
      try {
        await onToggleAlbumMonitored(album.id, next);
        patchCachedAlbum(artistId, album.id, { monitored: next });
        patchCachedAlbumTracksMonitored(album.id, next);
        void refresh();
      } catch (err: unknown) {
        onToast(errorMessage(err, 'Failed to update album monitoring'), 'error');
      } finally {
        albumOverrides.clear(album.id);
      }
    },
    [albumOverrides, onToggleAlbumMonitored, patchCachedAlbum, patchCachedAlbumTracksMonitored, refresh, onToast]
  );

  const handleTrackToggle = useCallback(
    async (albumId: string, trackId: number | string, next: boolean): Promise<void> => {
      trackOverrides.set(trackId, next);
      try {
        await onToggleTrackMonitored(trackId, next);
        patchCachedTrackMonitored(albumId, trackId, next);
        void refresh();
      } catch (err: unknown) {
        onToast(errorMessage(err, 'Failed to update monitoring'), 'error');
      } finally {
        trackOverrides.clear(trackId);
      }
    },
    [trackOverrides, onToggleTrackMonitored, patchCachedTrackMonitored, refresh, onToast]
  );

  const handleArtistChanged = useCallback(
    (artistId: string): void => {
      invalidateArtistCaches(artistId);
      void refresh();
    },
    [invalidateArtistCaches, refresh]
  );

  const handleArtistExcluded = useCallback(
    (artist: ArtistItem): void => {
      artistOverrides.set(artist.id, false);
    },
    [artistOverrides]
  );

  const handleAlbumChanged = useCallback(
    (artistId: string, albumId: string, updated?: AlbumItem): void => {
      if (updated) {
        patchCachedAlbum(artistId, albumId, updated);
      } else {
        const prefix = `${artistId}:`;
        for (const k of albumsCacheRef.current.keys()) {
          if (k.startsWith(prefix)) albumsCacheRef.current.delete(k);
        }
        setAlbumVersion((v) => v + 1);
        const aPrefix = `${albumId}:`;
        for (const k of tracksCacheRef.current.keys()) {
          if (k.startsWith(aPrefix)) tracksCacheRef.current.delete(k);
        }
        setTrackVersion((v) => v + 1);
      }
      void refresh();
    },
    [patchCachedAlbum, refresh]
  );

  const handleAlbumExcluded = useCallback(
    (artistId: string, album: AlbumItem): void => {
      patchCachedAlbum(artistId, album.id, { excluded: true, monitored: false });
    },
    [patchCachedAlbum]
  );

  const handleInvalidateAlbumTracks = useCallback(
    (albumId: string, artistId: string): void => {
      const aPrefix = `${albumId}:`;
      for (const k of tracksCacheRef.current.keys()) {
        if (k.startsWith(aPrefix)) tracksCacheRef.current.delete(k);
      }
      setTrackVersion((v) => v + 1);
      const artPrefix = `${artistId}:`;
      for (const k of albumsCacheRef.current.keys()) {
        if (k.startsWith(artPrefix)) albumsCacheRef.current.delete(k);
      }
      setAlbumVersion((v) => v + 1);
      void refresh();
    },
    [refresh]
  );

  const resolveAlbumMonitored = useCallback(
    (album: AlbumItem): boolean | null => albumOverrides.resolve(album.id, album.monitored ?? null),
    [albumOverrides]
  );

  const resolveTrackMonitored = useCallback(
    (track: TrackItem): boolean | null => trackOverrides.resolve(track.id, track.monitored ?? null),
    [trackOverrides]
  );

  const orderedColumnKeys = useMemo<string[]>(() => {
    const seen = new Set<string>();
    const rest: string[] = [];
    for (const key of columnKeys) {
      if (key === 'art' || seen.has(key) || !TRACK_COLUMN_DEF_MAP.has(key)) continue;
      seen.add(key);
      if (key !== 'artist' && key !== 'album') {
        rest.push(key);
      }
    }
    if (!seen.has('title')) {
      rest.unshift('title');
    }
    return ['artist', 'album', ...rest];
  }, [columnKeys]);

  const trackColumnDeps = useMemo<TrackColumnDeps>(
    () => ({
      art: false,
      onOpenArtist,
      onOpenAlbum,
    }),
    [onOpenArtist, onOpenAlbum]
  );

  const outlineColumns = useMemo<OutlineColumnSpec[]>(() => {
    const specs: OutlineColumnSpec[] = [];
    for (const colKey of orderedColumnKeys) {
      const def = TRACK_COLUMN_DEF_MAP.get(colKey);
      if (!def) continue;
      const mapped = COL_TO_SORT_KEY[colKey];
      const sortId = mapped?.key ?? colKey;

      if (colKey === 'artist') {
        specs.push({
          colKey,
          trackTruncate: false,
          renderTrack: () => null,
          flatCol: {
            key: sortId,
            label: def.label,
            sortable: true,
            width: def.width,
            align: def.align,
            render: (artist) => {
              const artistId = String(artist.id);
              const isExpanded = expandedArtists.has(artistId);
              const isClosing = closingArtists.has(artistId);
              const expanded = isExpanded && !isClosing;
              const showShowcase = artistArt && isExpanded;
              const showcaseActive = showShowcase && !isClosing;
              const albumCount = owned ? (artist.owned_album_count ?? 0) : (artist.album_count ?? 0);
              const trackCount = owned ? (artist.track_file_count ?? 0) : (artist.track_count ?? 0);
              return (
                <div
                  data-artist-row-id={artistId}
                  onClick={(e) => {
                    if (e.target instanceof Element && e.target.closest('button,a,label')) return;
                    toggleArtist(artistId, e.currentTarget);
                  }}
                  className="flex min-h-[36px] min-w-0 cursor-pointer items-center gap-2"
                >
                  <button
                    type="button"
                    onClick={(e) => toggleArtist(artistId, e.currentTarget)}
                    aria-expanded={expanded}
                    aria-label={expanded ? `Collapse ${artist.name}` : `Expand ${artist.name}`}
                    className="inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-[3px] text-neutral-400 hover:text-white focus:outline-none focus-visible:ring-1 focus-visible:ring-[#e5a00d]"
                  >
                    <ChevronDown
                      className={`h-4 w-4 transition-transform duration-150 ${expanded ? 'rotate-180' : ''}`}
                      aria-hidden="true"
                    />
                  </button>
                  {artistArt &&
                    (showShowcase ? (
                      <div className="h-7 w-7 shrink-0" aria-hidden="true" />
                    ) : (
                      <CoverImage
                        src={artist.image_url ? sizedArtUrl(artist.image_url, 64) : null}
                        alt=""
                        width={SHOWCASE_THUMB_SIZE}
                        height={SHOWCASE_THUMB_SIZE}
                        loading="lazy"
                        decoding="async"
                        className="h-7 w-7 shrink-0 rounded-[3px] object-cover"
                        fallback={
                          <div
                            className="flex h-7 w-7 shrink-0 items-center justify-center rounded-[3px] bg-obsidian-elevated text-neutral-600"
                            aria-hidden="true"
                          >
                            <User className="h-3.5 w-3.5" />
                          </div>
                        }
                      />
                    ))}
                  <button
                    type="button"
                    onClick={() => onOpenArtist(artistId)}
                    tabIndex={showcaseActive ? -1 : 0}
                    aria-hidden={showcaseActive || undefined}
                    className={`min-w-0 flex-1 truncate text-left font-semibold text-white hover:underline focus:outline-none focus-visible:ring-1 focus-visible:ring-[#e5a00d] transition-opacity duration-[250ms] ease-out motion-reduce:transition-none ${
                      showcaseActive ? 'pointer-events-none opacity-0' : 'opacity-100'
                    }`}
                    title={`Open artist: ${artist.name} (${albumCount} ${albumCount === 1 ? 'album' : 'albums'}, ${trackCount} ${trackCount === 1 ? 'song' : 'songs'})`}
                    aria-label={`Open artist ${artist.name}`}
                  >
                    {artist.name}
                  </button>
                </div>
              );
            },
          },
        });
        continue;
      }

      if (colKey === 'popularity') {
        specs.push({
          colKey,
          trackTruncate: false,
          renderTrack: () => null,
          flatCol: {
            key: sortId,
            label: def.label,
            sortable: true,
            width: def.width,
            align: def.align,
            truncate: true,
            render: (artist) =>
              artist.popularity != null ? (
                <span className="tabular-nums text-neutral-400">{formatFans(artist.popularity)}</span>
              ) : null,
          },
        });
        continue;
      }

      if (colKey === 'title') {
        specs.push({
          colKey,
          trackTruncate: true,
          renderTrack: (t) => (def.render ? def.render(t, trackColumnDeps) : null),
          flatCol: {
            key: sortId,
            label: def.label,
            sortable: Boolean(mapped),
            width: def.width,
            align: def.align,
            truncate: true,
            render: (artist) => {
              const albumCount = owned ? (artist.owned_album_count ?? 0) : (artist.album_count ?? 0);
              const trackCount = owned ? (artist.track_file_count ?? 0) : (artist.track_count ?? 0);
              return (
                <span className="font-mono text-xs tabular-nums text-neutral-500">
                  {albumCount} {albumCount === 1 ? 'album' : 'albums'} · {trackCount}{' '}
                  {trackCount === 1 ? 'song' : 'songs'}
                </span>
              );
            },
          },
        });
        continue;
      }

      specs.push({
        colKey,
        trackTruncate: colKey !== 'format',
        renderTrack: (t) => (def.render ? def.render(t, trackColumnDeps) : null),
        flatCol: {
          key: sortId,
          label: def.label,
          sortable: Boolean(mapped),
          width: def.width,
          align: def.align,
          render: () => null,
        },
      });
    }
    return specs;
  }, [orderedColumnKeys, expandedArtists, closingArtists, owned, artistArt, toggleArtist, onOpenArtist, trackColumnDeps]);

  const flatColumns = useMemo<ReadonlyArray<FlatListColumn<ArtistItem>>>(
    () => outlineColumns.map((c) => c.flatCol),
    [outlineColumns]
  );

  const { gridVars, minTableWidth } = useMemo<{ gridVars: React.CSSProperties; minTableWidth: string }>(() => {
    const tracks = [
      canBulkEdit ? SELECT_COLUMN_WIDTH : null,
      ...flatColumns.map((c) => c.width ?? 'minmax(0,1fr)'),
      ACTIONS_WIDTH,
    ].filter((t): t is string => t !== null);
    const template = tracks.join(' ');
    const minPxSum = tracks.reduce((sum, track) => {
      const m = /^(?:minmax\()?\s*(\d+)px/.exec(track);
      return sum + (m ? Number(m[1]) : 0);
    }, 0);
    const gapsPx = Math.max(0, tracks.length - 1) * 12;
    const paddingPx = 24;
    return {
      gridVars: {
        '--cols': template,
        '--cols-xl': template,
      } as React.CSSProperties,
      minTableWidth: `${minPxSum + gapsPx + paddingPx}px`,
    };
  }, [canBulkEdit, flatColumns]);

  const toggleTrackGroup = useCallback(
    (ids: ReadonlyArray<ListKey>): void => {
      if (ids.length === 0) return;
      const allIn = ids.every((id) => selectedTrackIds.has(id));
      const next = new Set(selectedTrackIds);
      if (allIn) {
        for (const id of ids) next.delete(id);
      } else {
        for (const id of ids) next.add(id);
      }
      onSetTrackSelection(next);
    },
    [selectedTrackIds, onSetTrackSelection]
  );

  const isAlbumSelectionBusy = useCallback(
    (albumId: string): boolean => pendingAlbumSelectionRef.current.has(albumId),
    []
  );

  const handleToggleAlbumSelection = useCallback(
    async (albumId: string, preloadedTracks?: ReadonlyArray<TrackItem>): Promise<void> => {
      if (preloadedTracks) {
        toggleTrackGroup(preloadedTracks.map((t) => t.id));
        return;
      }
      const cacheKey = `${albumId}:${owned ? '1' : '0'}`;
      const hit = tracksCacheRef.current.get(cacheKey);
      if (hit) {
        toggleTrackGroup(hit.map((t) => t.id));
        return;
      }
      if (pendingAlbumSelectionRef.current.has(albumId)) return;
      pendingAlbumSelectionRef.current.add(albumId);
      setSelectionCacheVersion((v) => v + 1);
      try {
        const records: TrackItem[] = [];
        for (let page = 1; ; page += 1) {
          const res = await getTracksPaged({
            page,
            pageSize: PAGE_SIZE,
            sortKey: 'album',
            sortDir: 'asc',
            filters: { album_id: albumId, ...(owned ? { has_file: 'true' } : {}) },
          });
          records.push(...res.records);
          if (res.records.length === 0 || records.length >= res.total) break;
        }
        tracksCacheRef.current.set(cacheKey, records);
        setTrackVersion((v) => v + 1);
        setSelectionCacheVersion((v) => v + 1);
        toggleTrackGroup(records.map((t) => t.id));
      } catch (err: unknown) {
        onToast(errorMessage(err, 'Failed to load album songs'), 'error');
      } finally {
        pendingAlbumSelectionRef.current.delete(albumId);
        setSelectionCacheVersion((v) => v + 1);
      }
    },
    [owned, toggleTrackGroup, onToast]
  );

  const handleToggleArtistSelection = useCallback(
    async (artistId: string): Promise<void> => {
      if (isSearchMode) {
        const ids = searchArtistTrackIdsMap.get(artistId);
        if (ids) toggleTrackGroup(ids);
        return;
      }
      const cacheKey = `${artistId}:${owned ? '1' : '0'}`;
      const hit = artistTrackIdsCacheRef.current.get(cacheKey);
      if (hit) {
        toggleTrackGroup(hit);
        return;
      }
      if (pendingArtistSelectionRef.current.has(artistId)) return;
      pendingArtistSelectionRef.current.add(artistId);
      setSelectionCacheVersion((v) => v + 1);
      try {
        const keys = new Set<ListKey>();
        for (let page = 1; ; page += 1) {
          const res = await getTracksPaged({
            page,
            pageSize: PAGE_SIZE,
            sortKey: 'title',
            sortDir: 'asc',
            filters: { artist_id: artistId, ...(owned ? { has_file: 'true' } : {}) },
          });
          for (const t of res.records) keys.add(t.id);
          if (res.records.length === 0 || keys.size >= res.total) break;
        }
        const ids = Array.from(keys);
        artistTrackIdsCacheRef.current.set(cacheKey, ids);
        setSelectionCacheVersion((v) => v + 1);
        toggleTrackGroup(ids);
      } catch (err: unknown) {
        onToast(errorMessage(err, 'Failed to load artist songs'), 'error');
      } finally {
        pendingArtistSelectionRef.current.delete(artistId);
        setSelectionCacheVersion((v) => v + 1);
      }
    },
    [isSearchMode, searchArtistTrackIdsMap, owned, toggleTrackGroup, onToast]
  );

  const isAllSelected = useMemo(() => {
    if (!selecting) return false;
    if (isSearchMode && !searchState.capped) {
      return (
        searchState.allTrackIds.length > 0 &&
        searchState.allTrackIds.every((id) => selectedTrackIds.has(id))
      );
    }
    return allMatchingCount !== null && allMatchingCount > 0 && selectedTrackIds.size >= allMatchingCount;
  }, [selecting, isSearchMode, searchState.capped, searchState.allTrackIds, selectedTrackIds, allMatchingCount]);

  const selectHeader = useMemo<React.ReactNode>(() => {
    if (!canBulkEdit) return undefined;
    if (selecting) {
      return (
        <SelectionCheckbox
          inline
          name="select-all-matching"
          checked={isAllSelected}
          disabled={selectAllBusy}
          onChange={() => {
            if (isAllSelected) onClearSelection();
            else onSelectAllTracks();
          }}
          label={isAllSelected ? 'Clear selection' : 'Select all matching songs'}
        />
      );
    }
    return (
      <button
        type="button"
        onClick={onEnterSelection}
        aria-label="Select songs"
        title="Select"
        className="relative inline-flex h-9 w-9 items-center justify-center rounded-[3px] text-neutral-400 hover:text-white hover:bg-[#1c1c1c] focus:outline-none focus-visible:ring-1 focus-visible:ring-[#e5a00d]"
      >
        <CheckSquare className="h-4 w-4" aria-hidden="true" />
      </button>
    );
  }, [canBulkEdit, selecting, isAllSelected, selectAllBusy, onClearSelection, onSelectAllTracks, onEnterSelection]);

  const selectCell = useMemo<((artist: ArtistItem) => React.ReactNode) | undefined>(() => {
    if (!canBulkEdit || !selecting) return undefined;
    return (artist: ArtistItem) => {
      const artistId = String(artist.id);
      const ids = isSearchMode
        ? searchArtistTrackIdsMap.get(artistId)
        : artistTrackIdsCacheRef.current.get(`${artistId}:${owned ? '1' : '0'}`);
      const checked = ids !== undefined && ids.length > 0 && ids.every((id) => selectedTrackIds.has(id));
      const busy = pendingArtistSelectionRef.current.has(artistId);
      return (
        <SelectionCheckbox
          inline
          name="select-artist"
          checked={checked}
          disabled={busy}
          onChange={() => void handleToggleArtistSelection(artistId)}
          label={`Select all songs by ${artist.name}`}
        />
      );
    };
  }, [
    canBulkEdit,
    selecting,
    isSearchMode,
    searchArtistTrackIdsMap,
    owned,
    selectedTrackIds,
    selectionCacheVersion,
    handleToggleArtistSelection,
  ]);

  const activeSortKey =
    activeLevel === 'artist' ? artistSortKey : activeLevel === 'album' ? albumSort.key : songSort.key;
  const activeSortDir =
    activeLevel === 'artist' ? artistSortDir : activeLevel === 'album' ? albumSort.dir : songSort.dir;

  const handleSortChange = useCallback(
    (key: string): void => {
      if (key === 'name' || key === 'popularity') {
        const nextDir: ListSortDir =
          activeLevel === 'artist' && artistSortKey === key
            ? artistSortDir === 'asc'
              ? 'desc'
              : 'asc'
            : key === 'popularity'
              ? 'desc'
              : 'asc';
        if (artistSortKey !== key || artistSortDir !== nextDir) {
          changeSort(key, nextDir);
        }
        setActiveLevel('artist');
        return;
      }

      if (isAlbumSortKey(key)) {
        setAlbumSort((prev) => {
          if (activeLevel === 'album' && prev.key === key) {
            return { key, dir: prev.dir === 'asc' ? 'desc' : 'asc' };
          }
          return { key, dir: 'asc' };
        });
        setActiveLevel('album');
        return;
      }

      if (isSongSortKey(key)) {
        setSongSort((prev) => {
          if (activeLevel === 'song' && prev.key === key) {
            return { key, dir: prev.dir === 'asc' ? 'desc' : 'asc' };
          }
          return { key, dir: SONG_DEFAULT_DIR[key] };
        });
        setActiveLevel('song');
      }
    },
    [activeLevel, artistSortKey, artistSortDir, changeSort]
  );

  const rowActions = useCallback(
    (artist: ArtistItem): React.ReactNode => {
      const monitored = artistOverrides.resolve(artist.id, artist.monitored ?? null);
      return (
        <ArtistActionsCell
          artist={artist}
          isAdmin={isAdmin}
          lidarrMode={lidarrMode}
          monitored={monitored}
          inProgress={isArtistActive(artist.id)}
          onToggleArtistMonitored={handleArtistToggle}
          onArtistChanged={handleArtistChanged}
          onArtistExcluded={handleArtistExcluded}
          onRenameArtist={onRenameArtist}
          onRetagArtist={onRetagArtist}
          onToast={onToast}
        />
      );
    },
    [
      artistOverrides,
      isAdmin,
      lidarrMode,
      isArtistActive,
      handleArtistToggle,
      handleArtistChanged,
      handleArtistExcluded,
      onRenameArtist,
      onRetagArtist,
      onToast,
    ]
  );

  const rowExpansion = useCallback(
    (artist: ArtistItem): React.ReactNode | null => {
      const artistId = String(artist.id);
      if (!expandedArtists.has(artistId)) return null;
      return (
        <ArtistAlbumsBlock
          artist={artist}
          owned={owned}
          albumArt={albumArt}
          isAdmin={isAdmin}
          lidarrMode={lidarrMode}
          canBulkEdit={canBulkEdit}
          selecting={selecting}
          selectedTrackIds={selectedTrackIds}
          onToggleTrackSelection={onToggleTrackSelection}
          onToggleAlbumSelection={(albumId, preloadedTracks) =>
            void handleToggleAlbumSelection(albumId, preloadedTracks)
          }
          isAlbumSelectionBusy={isAlbumSelectionBusy}
          selectionCacheVersion={selectionCacheVersion}
          preloadedAlbums={isSearchMode ? searchState.albumMapByArtist.get(artistId) : undefined}
          albumsCacheRef={albumsCacheRef}
          tracksCacheRef={tracksCacheRef}
          albumVersion={albumVersion}
          trackVersion={trackVersion}
          albumSort={albumSort}
          songSort={songSort}
          expandedAlbums={expandedAlbums}
          onToggleAlbum={toggleAlbum}
          onOpenAlbum={onOpenAlbum}
          onImportAlbum={onImportAlbum}
          onRenameAlbum={onRenameAlbum}
          onRetagAlbum={onRetagAlbum}
          outlineColumns={outlineColumns}
          gridVars={gridVars}
          toolboxHost={toolboxHost}
          resolveAlbumMonitored={resolveAlbumMonitored}
          resolveTrackMonitored={resolveTrackMonitored}
          onToggleAlbumMonitored={handleAlbumToggle}
          onToggleTrackMonitored={handleTrackToggle}
          onAlbumChanged={handleAlbumChanged}
          onAlbumExcluded={handleAlbumExcluded}
          onInvalidateAlbumTracks={handleInvalidateAlbumTracks}
          onToast={onToast}
          isAlbumActive={isAlbumActive}
          isTrackActive={isTrackActive}
        />
      );
    },
    [
      expandedArtists,
      owned,
      albumArt,
      isSearchMode,
      isAdmin,
      lidarrMode,
      canBulkEdit,
      selecting,
      selectedTrackIds,
      onToggleTrackSelection,
      handleToggleAlbumSelection,
      isAlbumSelectionBusy,
      selectionCacheVersion,
      isSearchMode,
      searchState.albumMapByArtist,
      albumVersion,
      trackVersion,
      albumSort,
      songSort,
      expandedAlbums,
      toggleAlbum,
      onOpenAlbum,
      onImportAlbum,
      onRenameAlbum,
      onRetagAlbum,
      outlineColumns,
      gridVars,
      toolboxHost,
      resolveAlbumMonitored,
      resolveTrackMonitored,
      handleAlbumToggle,
      handleTrackToggle,
      handleAlbumChanged,
      handleAlbumExcluded,
      handleInvalidateAlbumTracks,
      onToast,
      isAlbumActive,
      isTrackActive,
    ]
  );

  const rowOverlay = useCallback(
    (artist: ArtistItem, headerHeight: number): React.ReactNode | null => {
      if (!artistArt) return null;
      const artistId = String(artist.id);
      if (!expandedArtists.has(artistId)) return null;
      const albumCount = owned ? (artist.owned_album_count ?? 0) : (artist.album_count ?? 0);
      const trackCount = owned ? (artist.track_file_count ?? 0) : (artist.track_count ?? 0);
      return (
        <ArtistShowcaseOverlay
          artist={artist}
          artistId={artistId}
          albumCount={albumCount}
          trackCount={trackCount}
          headerHeight={headerHeight}
          canBulkEdit={canBulkEdit}
          gridVars={gridVars}
          closing={closingArtists.has(artistId)}
          onOpenArtist={onOpenArtist}
        />
      );
    },
    [artistArt, expandedArtists, closingArtists, owned, canBulkEdit, gridVars, onOpenArtist]
  );

  const rowMinHeight = useCallback(
    (artist: ArtistItem): number | undefined => {
      if (!artistArt) return undefined;
      return expandedArtists.has(String(artist.id)) ? EXPANDED_BLOCK_MIN_HEIGHT : undefined;
    },
    [artistArt, expandedArtists]
  );

  return (
    <FlatList<ArtistItem>
      ariaLabel="Tracks outline"
      columns={flatColumns}
      list={activeList}
      getKey={getArtistKey}
      sortKey={activeSortKey}
      sortDir={activeSortDir}
      onSortChange={handleSortChange}
      selectHeader={selectHeader}
      selectColumnWidth={canBulkEdit ? SELECT_COLUMN_WIDTH : undefined}
      selectCell={selectCell}
      rowActions={rowActions}
      actionsLabel="Monitoring"
      actionsWidth={ACTIONS_WIDTH}
      layout="table"
      density="compact"
      zebra
      hideMobileSortBar
      minTableWidth={minTableWidth}
      rowExpansion={rowExpansion}
      rowOverlay={rowOverlay}
      rowMinHeight={rowMinHeight}
      emptyMessage={
        isSearchMode
          ? 'No songs, albums or artists match your search.'
          : hasActiveFacets
          ? 'Nothing in your library matches these filters.'
          : status
          ? 'Nothing matches this status filter.'
          : ownedOnly
          ? 'No owned tracks match \u2014 turn off Owned only in the \u22ef menu to include missing tracks'
          : 'No artists found in library.'
      }
      rail={
        isSearchMode ? undefined : (
          <ScrubberRail groups={index.groups} pending={index.pending} ariaLabel="Jump to artist" />
        )
      }
      footer={
        <>
          {isSearchMode && searchState.capped && (
            <div className="px-3 py-2 text-xs font-mono text-neutral-500 border-t border-[#1c1c1c]">
              Showing the first 1,000 matching songs. Type more to narrow it down.
            </div>
          )}
          {footer}
        </>
      }
    />
  );
};
