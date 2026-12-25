import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ChevronDown, ChevronRight, Disc3 } from 'lucide-react';
import type { AlbumItem, ArtistItem, TrackItem } from '@/types/models';
import { getAlbumsPaged, getArtistsIndex, getArtistsPaged, getTracksPaged } from '@/services/libraryService';
import { errorMessage } from '@/services/apiClient';
import { pagedFetcher } from '@/hooks/useVirtualPagedList';
import { useLibraryCatalog, type LibrarySortOption } from '@/hooks/useLibraryCatalog';
import { useLibraryInProgressView } from '@/hooks/useLibraryInProgress';
import { FlatList, ScrubberRail, type FlatListColumn } from '@/components/lists';
import { MonitorLed, deriveStatusLed } from '@/components/ui';
import type { LibraryStatus } from './LibraryStatusControl';
import { CoverImage } from './CoverImage';
import { sizedArtUrl } from './artSrc';
import { buildTrackColumns } from './tracksColumns';
import { Toolbox, type TrackToolboxHost } from './toolbox';

const ARTIST_SORT_OPTIONS: ReadonlyArray<LibrarySortOption> = [
  { key: 'name', label: 'Name', defaultDir: 'asc' },
];

const fetchArtists = pagedFetcher<ArtistItem>(getArtistsPaged);
const getArtistKey = (a: ArtistItem): string | number => a.id;

export interface TracksArtistOutlineProps {
  query: string;
  monitoredOnly: boolean;
  ownedOnly: boolean;
  status: LibraryStatus | null;
  statusFilter: LibraryStatus | null;
  facets?: Readonly<Record<string, string | readonly string[]>>;
  reloadToken: number;
  refreshToken?: number;
  columnKeys: ReadonlyArray<string>;
  toolboxHost: TrackToolboxHost;
  resolveTrackMonitored: (track: TrackItem) => boolean | null;
  onOpenArtist: (artistId: string) => void;
  onOpenAlbum: (albumId: string) => void;
  footer: React.ReactNode;
  onTotalChange?: (total: number) => void;
}

interface AlbumSongsBlockProps {
  albumId: string;
  owned: boolean;
  tracksCacheRef: React.MutableRefObject<Map<string, TrackItem[]>>;
  songColumns: ReadonlyArray<FlatListColumn<TrackItem>>;
  songGridVars: React.CSSProperties;
  toolboxHost: TrackToolboxHost;
  resolveTrackMonitored: (track: TrackItem) => boolean | null;
  isTrackActive: (track: TrackItem) => boolean;
}

const AlbumSongsBlock: React.FC<AlbumSongsBlockProps> = React.memo(
  ({
    albumId,
    owned,
    tracksCacheRef,
    songColumns,
    songGridVars,
    toolboxHost,
    resolveTrackMonitored,
    isTrackActive,
  }) => {
    const cacheKey = `${albumId}:${owned ? '1' : '0'}`;
    const cached = tracksCacheRef.current.get(cacheKey);
    const [tracks, setTracks] = useState<TrackItem[] | null>(() => cached ?? null);
    const [error, setError] = useState<string | null>(null);

    useEffect(() => {
      const hit = tracksCacheRef.current.get(cacheKey);
      if (hit) {
        setTracks(hit);
        setError(null);
        return undefined;
      }
      const controller = new AbortController();
      setTracks(null);
      setError(null);
      void getTracksPaged(
        {
          page: 1,
          pageSize: 200,
          sortKey: 'album',
          sortDir: 'asc',
          filters: { album_id: albumId, ...(owned ? { has_file: 'true' } : {}) },
        },
        controller.signal
      )
        .then((res) => {
          if (controller.signal.aborted) return;
          tracksCacheRef.current.set(cacheKey, res.records);
          setTracks(res.records);
        })
        .catch((err: unknown) => {
          if (controller.signal.aborted) return;
          setError(errorMessage(err, 'Failed to load songs'));
        });
      return () => controller.abort();
    }, [albumId, owned, cacheKey, tracksCacheRef]);

    if (error) {
      return (
        <div className="border-b border-[#1c1c1c] bg-[#111111] px-10 py-1.5 text-xs text-status-error">
          {error}
        </div>
      );
    }

    if (tracks === null) {
      return (
        <div className="border-b border-[#1c1c1c] bg-[#111111] px-10 py-1.5 text-xs font-mono text-neutral-500">
          Loading songs…
        </div>
      );
    }

    if (tracks.length === 0) {
      return (
        <div className="border-b border-[#1c1c1c] bg-[#111111] px-10 py-1.5 text-xs font-mono text-neutral-500">
          No songs found for this album.
        </div>
      );
    }

    return (
      <div className="border-b border-[#222222] bg-[#111111]" style={songGridVars}>
        <div
          role="row"
          className="grid [grid-template-columns:var(--cols)] gap-3 items-center px-3 py-1 bg-[#121212] border-b border-[#2a2a2a] text-micro uppercase tracking-wider text-neutral-400 font-mono"
        >
          {songColumns.map((col) => (
            <div key={col.key} role="columnheader" className={col.align === 'right' ? 'text-right' : ''}>
              {col.label}
            </div>
          ))}
          <div role="columnheader" className="text-right">
            Status
          </div>
        </div>
        {tracks.map((t, idx) => {
          const isExcluded = t.excluded === true;
          const monitored = resolveTrackMonitored(t);
          const active = isTrackActive(t);
          const hasFile = Boolean(t.has_file || t.file);
          const showState = monitored !== null || isExcluded || active || hasFile;
          return (
            <div
              key={t.id}
              role="row"
              className={`grid [grid-template-columns:var(--cols)] gap-3 items-center px-3 py-0 min-h-[28px] border-b border-[#1c1c1c] border-l-2 border-l-transparent hover:bg-[#1a1a1a] ${
                idx % 2 === 0 ? 'bg-[#111111]' : 'bg-[#141414]'
              }`}
            >
              {songColumns.map((col, colIdx) => {
                const value = col.render(t);
                return (
                  <div
                    key={col.key}
                    role="cell"
                    className={`min-w-0 font-mono text-compact py-0.5 ${
                      col.align === 'right' ? 'text-right' : ''
                    } ${colIdx === 0 ? 'text-white font-bold' : 'text-neutral-300'}`}
                  >
                    {col.truncate ? (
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
                <Toolbox
                  entity="track"
                  item={t}
                  context="tracks-tab"
                  host={toolboxHost}
                  compact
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

interface ArtistAlbumsBlockProps {
  artistId: string;
  owned: boolean;
  albumsCacheRef: React.MutableRefObject<Map<string, AlbumItem[]>>;
  tracksCacheRef: React.MutableRefObject<Map<string, TrackItem[]>>;
  expandedAlbums: ReadonlySet<string>;
  onToggleAlbum: (albumId: string) => void;
  onOpenAlbum: (albumId: string) => void;
  songColumns: ReadonlyArray<FlatListColumn<TrackItem>>;
  songGridVars: React.CSSProperties;
  toolboxHost: TrackToolboxHost;
  resolveTrackMonitored: (track: TrackItem) => boolean | null;
  isTrackActive: (track: TrackItem) => boolean;
}

const ArtistAlbumsBlock: React.FC<ArtistAlbumsBlockProps> = React.memo(
  ({
    artistId,
    owned,
    albumsCacheRef,
    tracksCacheRef,
    expandedAlbums,
    onToggleAlbum,
    onOpenAlbum,
    songColumns,
    songGridVars,
    toolboxHost,
    resolveTrackMonitored,
    isTrackActive,
  }) => {
    const cacheKey = `${artistId}:${owned ? '1' : '0'}`;
    const cached = albumsCacheRef.current.get(cacheKey);
    const [albums, setAlbums] = useState<AlbumItem[] | null>(() => cached ?? null);
    const [error, setError] = useState<string | null>(null);

    useEffect(() => {
      const hit = albumsCacheRef.current.get(cacheKey);
      if (hit) {
        setAlbums(hit);
        setError(null);
        return undefined;
      }
      const controller = new AbortController();
      setAlbums(null);
      setError(null);
      void getAlbumsPaged(
        {
          page: 1,
          pageSize: 200,
          sortKey: 'release_date',
          sortDir: 'asc',
          filters: { artist_id: artistId, ...(owned ? { has_file: 'true' } : {}) },
        },
        controller.signal
      )
        .then((res) => {
          if (controller.signal.aborted) return;
          albumsCacheRef.current.set(cacheKey, res.records);
          setAlbums(res.records);
        })
        .catch((err: unknown) => {
          if (controller.signal.aborted) return;
          setError(errorMessage(err, 'Failed to load albums'));
        });
      return () => controller.abort();
    }, [artistId, owned, cacheKey, albumsCacheRef]);

    if (error) {
      return (
        <div className="border-b border-[#1c1c1c] bg-obsidian-surface px-8 py-2 text-xs text-status-error">
          {error}
        </div>
      );
    }

    if (albums === null) {
      return (
        <div className="border-b border-[#1c1c1c] bg-obsidian-surface px-8 py-2 text-xs font-mono text-neutral-500">
          Loading albums…
        </div>
      );
    }

    if (albums.length === 0) {
      return (
        <div className="border-b border-[#1c1c1c] bg-obsidian-surface px-8 py-2 text-xs font-mono text-neutral-500">
          No albums found for this artist.
        </div>
      );
    }

    return (
      <div className="border-b border-[#222222] bg-obsidian-surface">
        {albums.map((album) => {
          const albumId = String(album.id);
          const albumTitle = album.title || 'Unknown Album';
          const isAlbumExpanded = expandedAlbums.has(albumId);
          const ChevronIcon = isAlbumExpanded ? ChevronDown : ChevronRight;
          const year = album.year ?? (album.release_date ? album.release_date.slice(0, 4) : null);
          const trackCount = owned
            ? (album.track_file_count ?? album.track_count ?? album.total_tracks)
            : (album.track_count ?? album.total_tracks);

          return (
            <div key={albumId}>
              <div
                onClick={(e) => {
                  if (e.target instanceof Element && e.target.closest('button,a')) return;
                  onToggleAlbum(albumId);
                }}
                className="flex min-h-[54px] cursor-pointer items-center gap-3 border-t border-obsidian-borderDefault border-b border-b-[#1c1c1c] bg-obsidian-surface pl-6 pr-3 py-1.5 hover:bg-[#1a1a1a]"
              >
                <button
                  type="button"
                  onClick={() => onToggleAlbum(albumId)}
                  aria-expanded={isAlbumExpanded}
                  aria-label={isAlbumExpanded ? `Collapse ${albumTitle}` : `Expand ${albumTitle}`}
                  className="flex h-7 w-7 shrink-0 items-center justify-center rounded-[3px] text-neutral-400 transition-colors hover:bg-obsidian-elevated hover:text-white focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-amber"
                >
                  <ChevronIcon className="h-4 w-4" aria-hidden="true" />
                </button>

                <CoverImage
                  src={album.cover_url ? sizedArtUrl(album.cover_url, 250) : null}
                  alt=""
                  width={40}
                  height={40}
                  loading="lazy"
                  decoding="async"
                  className="h-10 w-10 shrink-0 rounded-[3px] object-cover"
                  fallback={
                    <div
                      className="flex h-10 w-10 shrink-0 items-center justify-center rounded-[3px] bg-obsidian-elevated text-neutral-600"
                      aria-hidden="true"
                    >
                      <Disc3 className="h-4 w-4" />
                    </div>
                  }
                />

                <div className="min-w-0 flex-1">
                  <div className="min-w-0 truncate">
                    <button
                      type="button"
                      onClick={() => onOpenAlbum(albumId)}
                      className="max-w-full truncate text-left text-sm font-bold text-white hover:underline"
                      title={`Open album: ${albumTitle}`}
                      aria-label={`Open album ${albumTitle}`}
                    >
                      {albumTitle}
                    </button>
                  </div>
                  {(year || typeof trackCount === 'number') && (
                    <div className="mt-0.5 flex min-w-0 items-center gap-1.5 text-xs text-neutral-400 tabular-nums">
                      {year && <span>{year}</span>}
                      {year && typeof trackCount === 'number' && (
                        <span className="text-neutral-600" aria-hidden="true">
                          ·
                        </span>
                      )}
                      {typeof trackCount === 'number' && (
                        <span>
                          {trackCount} {trackCount === 1 ? 'song' : 'songs'}
                        </span>
                      )}
                    </div>
                  )}
                </div>
              </div>

              {isAlbumExpanded && (
                <AlbumSongsBlock
                  albumId={albumId}
                  owned={owned}
                  tracksCacheRef={tracksCacheRef}
                  songColumns={songColumns}
                  songGridVars={songGridVars}
                  toolboxHost={toolboxHost}
                  resolveTrackMonitored={resolveTrackMonitored}
                  isTrackActive={isTrackActive}
                />
              )}
            </div>
          );
        })}
      </div>
    );
  }
);
ArtistAlbumsBlock.displayName = 'ArtistAlbumsBlock';

/** Desktop Tracks → Artists outline: virtualized A–Z artists, expanding to albums (oldest first) and songs. */
export const TracksArtistOutline: React.FC<TracksArtistOutlineProps> = ({
  query,
  monitoredOnly,
  ownedOnly,
  status,
  statusFilter,
  facets,
  reloadToken,
  refreshToken = 0,
  columnKeys,
  toolboxHost,
  resolveTrackMonitored,
  onOpenArtist,
  onOpenAlbum,
  footer,
  onTotalChange,
}) => {
  const owned = ownedOnly && !statusFilter && !monitoredOnly;
  const catalogFilters = useMemo<Readonly<Record<string, string | readonly string[]>>>(
    () => ({
      ...(facets ?? {}),
      ...(statusFilter ? { status: statusFilter } : {}),
      ...(owned ? { has_file: 'true' } : {}),
    }),
    [facets, statusFilter, owned]
  );

  const { list, index } = useLibraryCatalog<ArtistItem>({
    fetchPage: fetchArtists,
    fetchIndex: getArtistsIndex,
    getKey: getArtistKey,
    sortOptions: ARTIST_SORT_OPTIONS,
    query,
    monitoredOnly,
    extraFilters: catalogFilters,
    persistKey: 'library:tracks-artists',
  });
  const { reload, refresh, total } = list;
  const { isArtistActive, isTrackActive } = useLibraryInProgressView();

  const [expandedArtists, setExpandedArtists] = useState<ReadonlySet<string>>(() => new Set());
  const [expandedAlbums, setExpandedAlbums] = useState<ReadonlySet<string>>(() => new Set());

  const albumsCacheRef = useRef<Map<string, AlbumItem[]>>(new Map());
  const tracksCacheRef = useRef<Map<string, TrackItem[]>>(new Map());

  const hasActiveFacets = Boolean(facets && Object.keys(facets).length > 0);
  const filtersKey = JSON.stringify([query, monitoredOnly, owned, statusFilter, facets ?? {}]);

  useEffect(() => {
    setExpandedArtists(new Set());
    setExpandedAlbums(new Set());
  }, [filtersKey]);

  useEffect(() => {
    onTotalChange?.(total);
  }, [total, onTotalChange]);

  useEffect(() => {
    if (reloadToken > 0) reload();
  }, [reloadToken, reload]);

  useEffect(() => {
    if (refreshToken > 0) void refresh();
  }, [refreshToken, refresh]);

  const toggleArtist = useCallback((artistId: string): void => {
    setExpandedArtists((prev) => {
      const next = new Set(prev);
      if (next.has(artistId)) next.delete(artistId);
      else next.add(artistId);
      return next;
    });
  }, []);

  const toggleAlbum = useCallback((albumId: string): void => {
    setExpandedAlbums((prev) => {
      const next = new Set(prev);
      if (next.has(albumId)) next.delete(albumId);
      else next.add(albumId);
      return next;
    });
  }, []);

  const songColumns = useMemo(
    () =>
      buildTrackColumns(
        columnKeys.filter((c) => c !== 'artist' && c !== 'album'),
        {
          art: false,
          onOpenArtist,
          onOpenAlbum,
        }
      ),
    [columnKeys, onOpenArtist, onOpenAlbum]
  );

  const songGridVars = useMemo(
    () =>
      ({
        '--cols': [...songColumns.map((c) => c.width ?? 'minmax(0,1fr)'), '64px'].join(' '),
      }) as React.CSSProperties,
    [songColumns]
  );

  const columns = useMemo<ReadonlyArray<FlatListColumn<ArtistItem>>>(
    () => [
      {
        key: 'name',
        label: 'Artist',
        width: 'minmax(0,1fr)',
        render: (artist) => {
          const artistId = String(artist.id);
          const expanded = expandedArtists.has(artistId);
          const ChevronIcon = expanded ? ChevronDown : ChevronRight;
          const albumCount = owned ? (artist.owned_album_count ?? 0) : (artist.album_count ?? 0);
          const trackCount = owned ? (artist.track_file_count ?? 0) : (artist.track_count ?? 0);
          return (
            <div
              onClick={(e) => {
                if (e.target instanceof Element && e.target.closest('button,a')) return;
                toggleArtist(artistId);
              }}
              className="flex min-w-0 cursor-pointer items-center gap-2"
            >
              <button
                type="button"
                onClick={() => toggleArtist(artistId)}
                aria-expanded={expanded}
                aria-label={expanded ? `Collapse ${artist.name}` : `Expand ${artist.name}`}
                className="flex h-6 w-6 shrink-0 items-center justify-center rounded-[3px] text-neutral-400 transition-colors hover:bg-obsidian-elevated hover:text-white focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-amber"
              >
                <ChevronIcon className="h-3.5 w-3.5" aria-hidden="true" />
              </button>
              <button
                type="button"
                onClick={() => onOpenArtist(artistId)}
                className="min-w-0 truncate text-left font-semibold text-white hover:underline"
                title={`Open artist: ${artist.name}`}
                aria-label={`Open artist ${artist.name}`}
              >
                {artist.name}
              </button>
              <span className="shrink-0 font-mono text-xs font-normal tabular-nums text-neutral-400">
                {albumCount} {albumCount === 1 ? 'album' : 'albums'} · {trackCount}{' '}
                {trackCount === 1 ? 'song' : 'songs'}
              </span>
            </div>
          );
        },
      },
    ],
    [expandedArtists, toggleArtist, onOpenArtist, owned]
  );

  const rowActions = useCallback(
    (artist: ArtistItem): React.ReactNode => (
      <div className="flex items-center justify-end">
        <MonitorLed
          state={deriveStatusLed({
            monitored: artist.monitored ?? null,
            excluded: artist.excluded === true,
            total: artist.track_count,
            files: artist.track_file_count,
            missing: artist.missing_track_count,
            cutoffUnmet: artist.cutoff_unmet_track_count,
            inProgress: isArtistActive(artist.id),
            collectingMissing: artist.collecting_missing_track_count,
          })}
        />
      </div>
    ),
    [isArtistActive]
  );

  const rowExpansion = useCallback(
    (artist: ArtistItem): React.ReactNode | null => {
      const artistId = String(artist.id);
      if (!expandedArtists.has(artistId)) return null;
      return (
        <ArtistAlbumsBlock
          artistId={artistId}
          owned={owned}
          albumsCacheRef={albumsCacheRef}
          tracksCacheRef={tracksCacheRef}
          expandedAlbums={expandedAlbums}
          onToggleAlbum={toggleAlbum}
          onOpenAlbum={onOpenAlbum}
          songColumns={songColumns}
          songGridVars={songGridVars}
          toolboxHost={toolboxHost}
          resolveTrackMonitored={resolveTrackMonitored}
          isTrackActive={isTrackActive}
        />
      );
    },
    [
      expandedArtists,
      expandedAlbums,
      toggleAlbum,
      onOpenAlbum,
      songColumns,
      songGridVars,
      toolboxHost,
      resolveTrackMonitored,
      isTrackActive,
    ]
  );

  const handleSortChange = useCallback((): void => {
    // Outline is fixed to A–Z by artist name.
  }, []);

  return (
    <FlatList<ArtistItem>
      ariaLabel="Artists outline"
      columns={columns}
      list={list}
      getKey={getArtistKey}
      sortKey="name"
      sortDir="asc"
      onSortChange={handleSortChange}
      rowActions={rowActions}
      actionsLabel="Status"
      actionsWidth="56px"
      layout="table"
      density="compact"
      zebra
      hideMobileSortBar
      rowExpansion={rowExpansion}
      emptyMessage={
        hasActiveFacets
          ? 'Nothing in your library matches these filters.'
          : query
          ? 'No artists match your search.'
          : status
          ? 'Nothing matches this status filter.'
          : 'No artists found in library.'
      }
      rail={<ScrubberRail groups={index.groups} pending={index.pending} ariaLabel="Jump to artist" />}
      footer={footer}
    />
  );
};
