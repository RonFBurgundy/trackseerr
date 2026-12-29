import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { ListSortDir } from '@/types/activity';
import type { AlbumItem, ArtistItem, TrackItem } from '@/types/models';
import { getAlbumsPaged, getArtistsIndex, getArtistsLite, getArtistsPaged, getTracksPaged } from '@/services/libraryService';
import { errorMessage } from '@/services/apiClient';
import { pagedFetcher, type ListKey, type VirtualPagedList } from './useVirtualPagedList';
import { useLibraryCatalog, type LibrarySortOption } from './useLibraryCatalog';
import type { UseGroupIndexReturn } from './useGroupIndex';
import { useLibraryInProgressView } from './useLibraryInProgress';
import { useMonitoredOverrides } from './useMonitoredOverrides';
import { genreNames } from '@/components/library/genres';
import { qualityRank } from '@/components/library/trackFormat';
import type { LibraryStatus } from '@/components/library/LibraryStatusControl';

export const OUTLINE_PAGE_SIZE = 200;
export const SEARCH_SONG_CAP = 1000;
export const SHOWCASE_ANIMATION_MS = 250;

export function prefersReducedMotion(): boolean {
  return (
    typeof window !== 'undefined' &&
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(prefers-reduced-motion: reduce)').matches
  );
}

export const OUTLINE_ARTIST_SORT_OPTIONS: ReadonlyArray<LibrarySortOption> = [
  { key: 'name', label: 'Artist', defaultDir: 'asc' },
  { key: 'popularity', label: 'Popularity', defaultDir: 'desc' },
  { key: 'genre', label: 'Genre', defaultDir: 'asc' },
];

export type SortLevel = 'artist' | 'album' | 'song';
export type AlbumSortKey = 'album' | 'year' | 'genre' | 'added_at';
export type SongSortKey =
  | 'track'
  | 'title'
  | 'duration'
  | 'format'
  | 'bitrate'
  | 'sample'
  | 'size_bytes'
  | 'added_at'
  | 'genre'
  | 'year';

export interface AlbumSortState {
  key: AlbumSortKey;
  dir: ListSortDir;
}

export interface SongSortState {
  key: SongSortKey;
  dir: ListSortDir;
}

export const SONG_DEFAULT_DIR: Readonly<Record<SongSortKey, ListSortDir>> = {
  track: 'asc',
  title: 'asc',
  duration: 'asc',
  format: 'desc',
  bitrate: 'desc',
  sample: 'desc',
  size_bytes: 'desc',
  added_at: 'desc',
  genre: 'asc',
  year: 'asc',
};

export const COL_TO_SORT_KEY: Readonly<Record<string, { level: SortLevel; key: string }>> = {
  artist: { level: 'artist', key: 'name' },
  popularity: { level: 'artist', key: 'popularity' },
  genre: { level: 'artist', key: 'genre' },
  album: { level: 'album', key: 'album' },
  year: { level: 'album', key: 'year' },
  track: { level: 'song', key: 'track' },
  title: { level: 'song', key: 'title' },
  time: { level: 'song', key: 'duration' },
  format: { level: 'song', key: 'format' },
  bitrate: { level: 'song', key: 'bitrate' },
  sample: { level: 'song', key: 'sample' },
  size: { level: 'song', key: 'size_bytes' },
  added: { level: 'album', key: 'added_at' },
};

export function isAlbumSortKey(key: string): key is AlbumSortKey {
  return key === 'album' || key === 'year' || key === 'genre' || key === 'added_at';
}

export function isSongSortKey(key: string): key is SongSortKey {
  return (
    key === 'track' ||
    key === 'title' ||
    key === 'duration' ||
    key === 'format' ||
    key === 'bitrate' ||
    key === 'sample' ||
    key === 'size_bytes' ||
    key === 'added_at' ||
    key === 'genre' ||
    key === 'year'
  );
}

const fetchArtists = pagedFetcher<ArtistItem>(getArtistsPaged);
export const getOutlineArtistKey = (a: ArtistItem): string | number => a.id;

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

function compareNullableString(
  a: string | null | undefined,
  b: string | null | undefined,
  dir: ListSortDir
): number {
  const aVal = a?.trim() || null;
  const bVal = b?.trim() || null;
  if (aVal === null && bVal === null) return 0;
  if (aVal === null) return 1;
  if (bVal === null) return -1;
  return compareStrings(aVal, bVal, dir);
}

function albumTimestamp(album: AlbumItem): number | null {
  const ts = album.created_at ? Date.parse(album.created_at) : NaN;
  return Number.isFinite(ts) ? ts : null;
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

/** The album's own genre text, or the artist's genres when the album has none. */
export function albumGenreText(album: AlbumItem, artistGenres?: string | readonly string[] | null): string {
  const own = genreNames(album.genres);
  return (own.length > 0 ? own : genreNames(artistGenres).slice(0, 2)).join(', ');
}

export function sortAlbums(
  albums: ReadonlyArray<AlbumItem>,
  sort: AlbumSortState,
  artistGenres?: string | readonly string[] | null
): AlbumItem[] {
  const copy = [...albums];
  copy.sort((a, b) => {
    if (sort.key === 'genre' || sort.key === 'added_at') {
      const cmp =
        sort.key === 'genre'
          ? compareNullableString(albumGenreText(a, artistGenres), albumGenreText(b, artistGenres), sort.dir)
          : compareNullableNumber(albumTimestamp(a), albumTimestamp(b), sort.dir);
      if (cmp !== 0) return cmp;
      return compareStrings(a.sort_title || a.title || '', b.sort_title || b.title || '', 'asc');
    }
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

export function sortTracks(tracks: ReadonlyArray<TrackItem>, sort: SongSortState): TrackItem[] {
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
      case 'genre':
        cmp = compareNullableString(a.genre, b.genre, sort.dir);
        break;
      case 'year':
        cmp = 0;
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

export interface SearchAlbumGroup {
  album: AlbumItem;
  tracks: TrackItem[];
}

export interface SearchArtistGroup {
  artist: ArtistItem;
  albums: SearchAlbumGroup[];
  trackIds: ListKey[];
}

export function buildSearchTree(tracks: ReadonlyArray<TrackItem>): {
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

export function sortSearchArtists(
  groups: ReadonlyArray<SearchArtistGroup>,
  sortKey: string,
  sortDir: ListSortDir
): SearchArtistGroup[] {
  const copy = [...groups];
  copy.sort((a, b) => {
    if (sortKey === 'popularity') {
      const cmp = compareNullableNumber(a.artist.fame, b.artist.fame, sortDir);
      if (cmp !== 0) return cmp;
    } else if (sortKey === 'genre') {
      const cmp = compareNullableString(
        genreNames(a.artist.genres).join(', '),
        genreNames(b.artist.genres).join(', '),
        sortDir
      );
      if (cmp !== 0) return cmp;
    }
    return compareStrings(
      a.artist.sort_name || a.artist.name || '',
      b.artist.sort_name || b.artist.name || '',
      sortKey === 'name' ? sortDir : 'asc'
    );
  });
  return copy;
}

export interface BeforeArtistOpenInfo {
  artistId: string;
  prevId: string | undefined;
  hadPrevAbove: boolean;
}

export interface UseTracksOutlineDataOptions {
  query: string;
  monitoredOnly: boolean;
  ownedOnly: boolean;
  statusFilter: LibraryStatus | null;
  facets?: Readonly<Record<string, string | readonly string[]>>;
  reloadToken: number;
  refreshToken?: number;
  lidarrMode: boolean;
  selecting: boolean;
  selectedTrackIds: ReadonlySet<ListKey>;
  onSetTrackSelection: (keys: Iterable<ListKey>) => void;
  allMatchingCount: number | null;
  onToggleArtistMonitored: (artistId: number | string, monitored: boolean) => Promise<void>;
  onToggleAlbumMonitored: (albumId: number | string, monitored: boolean) => Promise<void>;
  onToggleTrackMonitored: (trackId: number | string, monitored: boolean) => Promise<void>;
  onToast: (msg: string, tone?: 'ok' | 'error') => void;
  onTotalChange?: (total: number) => void;
  /** Whether closing an expanded artist waits `SHOWCASE_ANIMATION_MS` for the close transition. */
  animateArtistClose?: boolean;
  /** Optional controlled artist sort (used by the phone toolbar sort control). */
  controlledArtistSort?: { key: string; dir: ListSortDir };
  /** Called right before switching to a newly opened artist in single-artist mode. */
  onBeforeArtistOpen?: (info: BeforeArtistOpenInfo) => void;
}

export interface UseTracksOutlineDataReturn {
  isSearchMode: boolean;
  owned: boolean;
  hasActiveFacets: boolean;
  activeList: VirtualPagedList<ArtistItem>;
  index: UseGroupIndexReturn;
  searchCapped: boolean;
  searchAllTrackIds: ReadonlyArray<ListKey>;
  searchAlbumMapByArtist: ReadonlyMap<string, SearchAlbumGroup[]>;
  searchArtistTrackIdsMap: ReadonlyMap<string, ListKey[]>;
  artistSortKey: string;
  artistSortDir: ListSortDir;
  activeLevel: SortLevel;
  albumSort: AlbumSortState;
  songSort: SongSortState;
  activeSortKey: string;
  activeSortDir: ListSortDir;
  handleSortChange: (key: string) => void;
  expandedArtists: ReadonlySet<string>;
  closingArtists: ReadonlySet<string>;
  expandedAlbums: ReadonlySet<string>;
  toggleArtist: (artistId: string) => void;
  collapseArtist: (artistId: string) => void;
  toggleAlbum: (albumId: string) => void;
  albumVersion: number;
  trackVersion: number;
  selectionCacheVersion: number;
  getCachedArtistAlbums: (artistId: string) => AlbumItem[] | undefined;
  getCachedAlbumTracks: (albumId: string) => TrackItem[] | undefined;
  loadArtistAlbums: (artistId: string, signal?: AbortSignal) => Promise<AlbumItem[]>;
  loadAlbumTracks: (albumId: string, signal?: AbortSignal) => Promise<TrackItem[]>;
  resolveArtistMonitored: (artist: ArtistItem) => boolean | null;
  resolveAlbumMonitored: (album: AlbumItem) => boolean | null;
  resolveTrackMonitored: (track: TrackItem) => boolean | null;
  handleArtistToggle: (artist: ArtistItem, next: boolean) => Promise<void>;
  handleAlbumToggle: (artistId: string, album: AlbumItem) => Promise<void>;
  handleTrackToggle: (albumId: string, trackId: number | string, next: boolean) => Promise<void>;
  handleArtistChanged: (artistId: string) => void;
  handleArtistExcluded: (artist: ArtistItem) => void;
  handleAlbumChanged: (artistId: string, albumId: string, updated?: AlbumItem) => void;
  handleAlbumExcluded: (artistId: string, album: AlbumItem) => void;
  handleInvalidateAlbumTracks: (albumId: string, artistId: string) => void;
  handleToggleArtistSelection: (artistId: string) => Promise<void>;
  handleToggleAlbumSelection: (albumId: string, preloadedTracks?: ReadonlyArray<TrackItem>) => Promise<void>;
  isArtistSelectionBusy: (artistId: string) => boolean;
  isAlbumSelectionBusy: (albumId: string) => boolean;
  isArtistSelected: (artistId: string) => boolean;
  isAlbumSelected: (albumId: string, preloadedTracks?: ReadonlyArray<TrackItem>) => boolean;
  isAllSelected: boolean;
  isArtistActive: (artistId: string | number) => boolean;
  isAlbumActive: (albumId: string | number) => boolean;
  isTrackActive: (track: TrackItem) => boolean;
}

/**
 * Shared non-visual state, lazy fetchers, caches, open-state rules, search tree, and selection logic for both the
 * desktop and mobile Tracks outlines.
 */
export function useTracksOutlineData(options: UseTracksOutlineDataOptions): UseTracksOutlineDataReturn {
  const {
    query,
    monitoredOnly,
    ownedOnly,
    statusFilter,
    facets,
    reloadToken,
    refreshToken = 0,
    lidarrMode,
    selecting,
    selectedTrackIds,
    onSetTrackSelection,
    allMatchingCount,
    onToggleArtistMonitored,
    onToggleAlbumMonitored,
    onToggleTrackMonitored,
    onToast,
    onTotalChange,
    animateArtistClose = true,
    controlledArtistSort,
    onBeforeArtistOpen,
  } = options;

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

  const {
    list: browseList,
    index,
    sortKey: artistSortKey,
    sortDir: artistSortDir,
    changeSort,
  } = useLibraryCatalog<ArtistItem>({
    fetchPage: fetchArtists,
    fetchIndex: getArtistsIndex,
    fetchLite: getArtistsLite,
    fillAll: 12000,
    pageSize: OUTLINE_PAGE_SIZE,
    getKey: getOutlineArtistKey,
    sortOptions: OUTLINE_ARTIST_SORT_OPTIONS,
    query,
    monitoredOnly,
    enabled: !isSearchMode,
    extraFilters: catalogFilters,
    persistKey: 'library:tracks-artists',
  });
  const { reload, refresh } = browseList;
  const { isArtistActive, isAlbumActive, isTrackActive } = useLibraryInProgressView();

  useEffect(() => {
    if (
      controlledArtistSort &&
      (controlledArtistSort.key !== artistSortKey || controlledArtistSort.dir !== artistSortDir)
    ) {
      changeSort(controlledArtistSort.key, controlledArtistSort.dir);
    }
  }, [controlledArtistSort, artistSortKey, artistSortDir, changeSort]);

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
          { page, pageSize: OUTLINE_PAGE_SIZE, sortKey: 'artist', sortDir: 'asc', filters: searchFilters },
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

  const searchArtists = useMemo(() => sortedSearchGroups.map((g) => g.artist), [sortedSearchGroups]);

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
      getLite: () => undefined,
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
      if (!animateArtistClose || prefersReducedMotion()) {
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
    [animateArtistClose, cancelCloseTimer]
  );

  const toggleArtist = useCallback(
    (artistId: string): void => {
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
      onBeforeArtistOpen?.({ artistId, prevId, hadPrevAbove });
      setExpandedArtists(new Set([artistId]));
      setExpandedAlbums(new Set());
    },
    [
      isSearchMode,
      selecting,
      expandedArtists,
      closingArtists,
      beginClosingArtist,
      cancelCloseTimer,
      activeList,
      onBeforeArtistOpen,
    ]
  );

  const collapseArtist = useCallback(
    (artistId: string): void => {
      if (!expandedArtists.has(artistId) || closingArtists.has(artistId)) return;
      beginClosingArtist(artistId, !isSearchMode && !selecting);
    },
    [expandedArtists, closingArtists, beginClosingArtist, isSearchMode, selecting]
  );

  const toggleAlbum = useCallback((albumId: string): void => {
    setExpandedAlbums((prev) => {
      const next = new Set(prev);
      if (next.has(albumId)) next.delete(albumId);
      else next.add(albumId);
      return next;
    });
  }, []);

  const getCachedArtistAlbums = useCallback(
    (artistId: string): AlbumItem[] | undefined =>
      albumsCacheRef.current.get(`${artistId}:${owned ? '1' : '0'}`),
    [owned]
  );

  const getCachedAlbumTracks = useCallback(
    (albumId: string): TrackItem[] | undefined =>
      tracksCacheRef.current.get(`${albumId}:${owned ? '1' : '0'}`),
    [owned]
  );

  const loadArtistAlbums = useCallback(
    async (artistId: string, signal?: AbortSignal): Promise<AlbumItem[]> => {
      const cacheKey = `${artistId}:${owned ? '1' : '0'}`;
      const hit = albumsCacheRef.current.get(cacheKey);
      if (hit) return hit;

      const records: AlbumItem[] = [];
      for (let page = 1; ; page += 1) {
        const res = await getAlbumsPaged(
          {
            page,
            pageSize: OUTLINE_PAGE_SIZE,
            sortKey: 'release_date',
            sortDir: 'asc',
            filters: { artist_id: artistId, ...(owned ? { has_file: 'true' } : {}) },
          },
          signal
        );
        if (signal?.aborted) return records;
        records.push(...res.records);
        if (res.records.length === 0 || records.length >= res.total) break;
      }
      albumsCacheRef.current.set(cacheKey, records);
      return records;
    },
    [owned]
  );

  const loadAlbumTracks = useCallback(
    async (albumId: string, signal?: AbortSignal): Promise<TrackItem[]> => {
      const cacheKey = `${albumId}:${owned ? '1' : '0'}`;
      const hit = tracksCacheRef.current.get(cacheKey);
      if (hit) return hit;

      const records: TrackItem[] = [];
      for (let page = 1; ; page += 1) {
        const res = await getTracksPaged(
          {
            page,
            pageSize: OUTLINE_PAGE_SIZE,
            sortKey: 'album',
            sortDir: 'asc',
            filters: { album_id: albumId, ...(owned ? { has_file: 'true' } : {}) },
          },
          signal
        );
        if (signal?.aborted) return records;
        records.push(...res.records);
        if (res.records.length === 0 || records.length >= res.total) break;
      }
      tracksCacheRef.current.set(cacheKey, records);
      return records;
    },
    [owned]
  );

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

  const resolveArtistMonitored = useCallback(
    (artist: ArtistItem): boolean | null => artistOverrides.resolve(artist.id, artist.monitored ?? null),
    [artistOverrides]
  );

  const resolveAlbumMonitored = useCallback(
    (album: AlbumItem): boolean | null => albumOverrides.resolve(album.id, album.monitored ?? null),
    [albumOverrides]
  );

  const resolveTrackMonitored = useCallback(
    (track: TrackItem): boolean | null => trackOverrides.resolve(track.id, track.monitored ?? null),
    [trackOverrides]
  );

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

  const isArtistSelectionBusy = useCallback(
    (artistId: string): boolean => pendingArtistSelectionRef.current.has(artistId),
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
        const records = await loadAlbumTracks(albumId);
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
    [owned, loadAlbumTracks, toggleTrackGroup, onToast]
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
            pageSize: OUTLINE_PAGE_SIZE,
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

  const isArtistSelected = useCallback(
    (artistId: string): boolean => {
      if (!selecting) return false;
      const ids = isSearchMode
        ? searchArtistTrackIdsMap.get(artistId)
        : artistTrackIdsCacheRef.current.get(`${artistId}:${owned ? '1' : '0'}`);
      return ids !== undefined && ids.length > 0 && ids.every((id) => selectedTrackIds.has(id));
    },
    // selectionCacheVersion signals updates to artistTrackIdsCacheRef
    [selecting, isSearchMode, searchArtistTrackIdsMap, owned, selectedTrackIds, selectionCacheVersion]
  );

  const isAlbumSelected = useCallback(
    (albumId: string, preloadedTracks?: ReadonlyArray<TrackItem>): boolean => {
      if (!selecting) return false;
      const tracks = preloadedTracks ?? tracksCacheRef.current.get(`${albumId}:${owned ? '1' : '0'}`);
      return tracks !== undefined && tracks.length > 0 && tracks.every((t) => selectedTrackIds.has(t.id));
    },
    // selectionCacheVersion and trackVersion signal updates to tracksCacheRef
    [selecting, owned, selectedTrackIds, selectionCacheVersion, trackVersion]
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

  const activeSortKey =
    activeLevel === 'artist' ? artistSortKey : activeLevel === 'album' ? albumSort.key : songSort.key;
  const activeSortDir =
    activeLevel === 'artist' ? artistSortDir : activeLevel === 'album' ? albumSort.dir : songSort.dir;

  const handleSortChange = useCallback(
    (key: string): void => {
      if (key === 'name' || key === 'popularity' || key === 'genre') {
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
        // Genre sorts every level together; other artist sorts clear a genre sort below them.
        setAlbumSort((prev) =>
          key === 'genre'
            ? { key: 'genre', dir: nextDir }
            : prev.key === 'genre'
              ? { key: 'year', dir: 'asc' }
              : prev
        );
        setSongSort((prev) =>
          key === 'genre'
            ? { key: 'genre', dir: nextDir }
            : prev.key === 'genre'
              ? { key: 'track', dir: 'asc' }
              : prev
        );
        setActiveLevel('artist');
        return;
      }

      if (key === 'added_at') {
        const nextDir: ListSortDir =
          activeLevel === 'album' && albumSort.key === key ? (albumSort.dir === 'asc' ? 'desc' : 'asc') : 'desc';
        setAlbumSort({ key, dir: nextDir });
        setSongSort({ key, dir: nextDir });
        setActiveLevel('album');
        return;
      }

      if (isAlbumSortKey(key)) {
        setAlbumSort((prev) => {
          if (activeLevel === 'album' && prev.key === key) {
            return { key, dir: prev.dir === 'asc' ? 'desc' : 'asc' };
          }
          return { key, dir: 'asc' };
        });
        // Song year equals album year, so songs just follow album order.
        setSongSort({ key: 'track', dir: 'asc' });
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
    [activeLevel, albumSort, artistSortKey, artistSortDir, changeSort]
  );

  return {
    isSearchMode,
    owned,
    hasActiveFacets,
    activeList,
    index,
    searchCapped: searchState.capped,
    searchAllTrackIds: searchState.allTrackIds,
    searchAlbumMapByArtist: searchState.albumMapByArtist,
    searchArtistTrackIdsMap,
    artistSortKey,
    artistSortDir,
    activeLevel,
    albumSort,
    songSort,
    activeSortKey,
    activeSortDir,
    handleSortChange,
    expandedArtists,
    closingArtists,
    expandedAlbums,
    toggleArtist,
    collapseArtist,
    toggleAlbum,
    albumVersion,
    trackVersion,
    selectionCacheVersion,
    getCachedArtistAlbums,
    getCachedAlbumTracks,
    loadArtistAlbums,
    loadAlbumTracks,
    resolveArtistMonitored,
    resolveAlbumMonitored,
    resolveTrackMonitored,
    handleArtistToggle,
    handleAlbumToggle,
    handleTrackToggle,
    handleArtistChanged,
    handleArtistExcluded,
    handleAlbumChanged,
    handleAlbumExcluded,
    handleInvalidateAlbumTracks,
    handleToggleArtistSelection,
    handleToggleAlbumSelection,
    isArtistSelectionBusy,
    isAlbumSelectionBusy,
    isArtistSelected,
    isAlbumSelected,
    isAllSelected,
    isArtistActive,
    isAlbumActive,
    isTrackActive,
  };
}
