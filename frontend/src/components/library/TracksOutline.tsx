import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { CheckSquare, ChevronDown, Disc3, User } from 'lucide-react';
import type { AlbumItem, ArtistItem, TrackItem } from '@/types/models';
import { errorMessage } from '@/services/apiClient';
import { type ListKey, type LiteRow } from '@/hooks/useVirtualPagedList';
import {
  COL_TO_SORT_KEY,
  getOutlineArtistKey,
  prefersReducedMotion,
  sortAlbums,
  albumGenreText,
  sortTracks,
  useTracksOutlineData,
  type BeforeArtistOpenInfo,
  type SearchAlbumGroup,
  type SongSortState,
  type AlbumSortState,
} from '@/hooks/useTracksOutlineData';
import { FlatList, ScrubberRail, formatDateTime, isRowToggleClick, type FlatListColumn } from '@/components/lists';
import { MonitorLed, SelectionCheckbox, StatusChip, TactileSwitch, deriveStatusLed } from '@/components/ui';
import { getOutlineQualityBadge } from './trackFormat';
import type { LibraryStatus } from './LibraryStatusControl';
import { CoverImage } from './CoverImage';
import { sizedArtUrl } from './artSrc';
import { deriveAlbumLed } from './albumLed';
import { genreNames } from './genres';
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
const SHOWCASE_SIZE = 140;
const SHOWCASE_THUMB_SIZE = 28;
const SHOWCASE_PAD_Y = 4;
const EXPANDED_BLOCK_MIN_HEIGHT = SHOWCASE_SIZE + SHOWCASE_PAD_Y * 2;
// Real collapsed artist row height on desktop: h-9 / min-h-[36px] inner + FlatList compact cell lg:py-0.5 (2px * 2) + border-b (1px).
const ARTIST_ROW_INNER_HEIGHT = 36;
const ARTIST_ROW_CELL_PAD_Y = 2;
const ARTIST_ROW_BORDER_B = 1;
const COLLAPSED_ARTIST_ROW_HEIGHT =
  ARTIST_ROW_INNER_HEIGHT + ARTIST_ROW_CELL_PAD_Y * 2 + ARTIST_ROW_BORDER_B;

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
  albumArt: boolean;
  onOpenAlbum: (albumId: string) => void;
  preloadedTracks?: ReadonlyArray<TrackItem>;
  getCachedAlbumTracks: (albumId: string) => TrackItem[] | undefined;
  loadAlbumTracks: (albumId: string, signal?: AbortSignal) => Promise<TrackItem[]>;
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
    albumArt,
    onOpenAlbum,
    preloadedTracks,
    getCachedAlbumTracks,
    loadAlbumTracks,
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
    const cached = preloadedTracks ? undefined : getCachedAlbumTracks(albumId);
    const [fetchedTracks, setFetchedTracks] = useState<TrackItem[] | null>(() => cached ?? null);
    const [error, setError] = useState<string | null>(null);

    useEffect(() => {
      if (preloadedTracks) {
        setError(null);
        return undefined;
      }
      const hit = getCachedAlbumTracks(albumId);
      if (hit) {
        setFetchedTracks(hit);
        setError(null);
        return undefined;
      }
      const controller = new AbortController();
      setFetchedTracks(null);
      setError(null);
      void loadAlbumTracks(albumId, controller.signal)
        .then((records) => {
          if (controller.signal.aborted) return;
          setFetchedTracks(records);
        })
        .catch((err: unknown) => {
          if (controller.signal.aborted) return;
          setError(errorMessage(err, 'Failed to load songs'));
        });
      return () => controller.abort();
    }, [preloadedTracks, albumId, getCachedAlbumTracks, loadAlbumTracks, trackVersion]);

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
                if (col.colKey === 'artist' || col.colKey === 'popularity') {
                  return <div key={col.flatCol.key} role="cell" className="min-w-0" />;
                }
                if (col.colKey === 'album') {
                  if (!t.file && !t.has_file && t.owned_elsewhere) {
                    const otherAlbumTitle = t.owned_elsewhere.album_title ?? 'another release';
                    const label = `On ${otherAlbumTitle}`;
                    const otherAlbumId = t.owned_elsewhere.album_id;
                    return (
                      <div
                        key={col.flatCol.key}
                        role="cell"
                        className={`min-w-0 ${albumArt ? 'pl-[92px]' : 'pl-[52px]'}`}
                      >
                        {otherAlbumId ? (
                          <button
                            type="button"
                            onClick={() => onOpenAlbum(otherAlbumId)}
                            className="block max-w-full truncate text-left text-xs text-neutral-400 hover:underline focus:outline-none focus-visible:ring-1 focus-visible:ring-[#e5a00d]"
                            title={label}
                          >
                            {label}
                          </button>
                        ) : (
                          <div className="truncate text-xs text-neutral-400" title={label}>
                            {label}
                          </div>
                        )}
                      </div>
                    );
                  }
                  return <div key={col.flatCol.key} role="cell" className="min-w-0" />;
                }
                if (col.colKey === 'format') {
                  const badge = getOutlineQualityBadge(t, undefined, t.album_collecting === true);
                  return (
                    <div key={col.flatCol.key} role="cell" className="min-w-0 font-mono text-compact py-0.5 text-neutral-300">
                      <StatusChip tone={badge.tone} title={badge.title}>
                        {badge.label}
                      </StatusChip>
                    </div>
                  );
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
  isAlbumSelected: (albumId: string, preloadedTracks?: ReadonlyArray<TrackItem>) => boolean;
  isAlbumSelectionBusy: (albumId: string) => boolean;
  preloadedTracks?: ReadonlyArray<TrackItem>;
  outlineColumns: ReadonlyArray<OutlineColumnSpec>;
  getCachedAlbumTracks: (albumId: string) => TrackItem[] | undefined;
  loadAlbumTracks: (albumId: string, signal?: AbortSignal) => Promise<TrackItem[]>;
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
    isAlbumSelected,
    isAlbumSelectionBusy,
    preloadedTracks,
    outlineColumns,
    getCachedAlbumTracks,
    loadAlbumTracks,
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
    const albumGenre = albumGenreText(album, artist.genres);
    const isExcluded = album.excluded === true;
    const monitored = resolveAlbumMonitored(album);
    const effectiveAlbum = monitored !== album.monitored ? { ...album, monitored } : album;
    const showSwitch = isAdmin && (monitored !== null || isExcluded);

    const albumChecked = isAlbumSelected(albumId, preloadedTracks);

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
            if (!isRowToggleClick(e)) return;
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
                    <button
                      type="button"
                      onClick={() => onOpenAlbum(albumId)}
                      tabIndex={-1}
                      aria-label={`Open album ${albumTitle}`}
                      className="block shrink-0 cursor-pointer rounded-[3px] focus:outline-none focus-visible:ring-1 focus-visible:ring-[#e5a00d]"
                    >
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
                    </button>
                  )}
                  <span className="min-w-0 flex-1">
                  <button
                    type="button"
                    onClick={() => onOpenAlbum(albumId)}
                    className="block max-w-full cursor-pointer truncate text-left font-mono text-compact font-bold text-white hover:underline focus:outline-none focus-visible:ring-1 focus-visible:ring-[#e5a00d]"
                    title={
                      typeof trackCount === 'number'
                        ? `Open album: ${albumTitle} (${trackCount} ${trackCount === 1 ? 'song' : 'songs'})`
                        : `Open album: ${albumTitle}`
                    }
                    aria-label={`Open album ${albumTitle}`}
                  >
                    {albumTitle}
                  </button>
                  </span>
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
            albumArt={albumArt}
            onOpenAlbum={onOpenAlbum}
            preloadedTracks={preloadedTracks}
            getCachedAlbumTracks={getCachedAlbumTracks}
            loadAlbumTracks={loadAlbumTracks}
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
  isAlbumSelected: (albumId: string, preloadedTracks?: ReadonlyArray<TrackItem>) => boolean;
  isAlbumSelectionBusy: (albumId: string) => boolean;
  preloadedAlbums?: ReadonlyArray<SearchAlbumGroup>;
  getCachedArtistAlbums: (artistId: string) => AlbumItem[] | undefined;
  loadArtistAlbums: (artistId: string, signal?: AbortSignal) => Promise<AlbumItem[]>;
  getCachedAlbumTracks: (albumId: string) => TrackItem[] | undefined;
  loadAlbumTracks: (albumId: string, signal?: AbortSignal) => Promise<TrackItem[]>;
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
    isAlbumSelected,
    isAlbumSelectionBusy,
    preloadedAlbums,
    getCachedArtistAlbums,
    loadArtistAlbums,
    getCachedAlbumTracks,
    loadAlbumTracks,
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
    const cached = preloadedAlbums ? undefined : getCachedArtistAlbums(artistId);
    const [fetchedAlbums, setFetchedAlbums] = useState<AlbumItem[] | null>(() => cached ?? null);
    const [error, setError] = useState<string | null>(null);

    useEffect(() => {
      if (preloadedAlbums) {
        setError(null);
        return undefined;
      }
      const hit = getCachedArtistAlbums(artistId);
      if (hit) {
        setFetchedAlbums(hit);
        setError(null);
        return undefined;
      }
      const controller = new AbortController();
      setFetchedAlbums(null);
      setError(null);
      void loadArtistAlbums(artistId, controller.signal)
        .then((records) => {
          if (controller.signal.aborted) return;
          setFetchedAlbums(records);
        })
        .catch((err: unknown) => {
          if (controller.signal.aborted) return;
          setError(errorMessage(err, 'Failed to load albums'));
        });
      return () => controller.abort();
    }, [preloadedAlbums, artistId, getCachedArtistAlbums, loadArtistAlbums, albumVersion]);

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
      () => (albums === null ? null : sortAlbums(albums, albumSort, artist.genres)),
      [albums, albumSort, artist.genres]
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
              isAlbumSelected={isAlbumSelected}
              isAlbumSelectionBusy={isAlbumSelectionBusy}
              preloadedTracks={preloadedTrackMap?.get(albumId)}
              outlineColumns={outlineColumns}
              getCachedAlbumTracks={getCachedAlbumTracks}
              loadAlbumTracks={loadAlbumTracks}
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
              <button
                type="button"
                onClick={(e) => {
                  e.stopPropagation();
                  onOpenArtist(artistId);
                }}
                tabIndex={-1}
                aria-label={`Open artist ${artist.name}`}
                className="pointer-events-auto block h-full w-full cursor-pointer rounded-[4px] focus:outline-none focus-visible:ring-1 focus-visible:ring-[#e5a00d]"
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
              </button>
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
  const pendingSourceRef = useRef<HTMLElement | null>(null);

  interface PendingArtistAnchor {
    artistId: string;
    scroller: HTMLElement;
    offsetBefore: number;
    hadPrevAbove: boolean;
  }

  const pendingAnchorRef = useRef<PendingArtistAnchor | null>(null);

  const onBeforeArtistOpen = useCallback(({ artistId, hadPrevAbove }: BeforeArtistOpenInfo): void => {
    const sourceEl = pendingSourceRef.current;
    pendingSourceRef.current = null;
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
  }, []);

  const data = useTracksOutlineData({
    query,
    monitoredOnly,
    ownedOnly,
    statusFilter,
    facets,
    reloadToken,
    refreshToken,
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
    animateArtistClose: artistArt,
    onBeforeArtistOpen,
  });

  const {
    isSearchMode,
    owned,
    hasActiveFacets,
    activeList,
    index,
    searchCapped,
    searchAlbumMapByArtist,
    albumSort,
    songSort,
    activeSortKey,
    activeSortDir,
    handleSortChange,
    expandedArtists,
    closingArtists,
    expandedAlbums,
    toggleArtist: dataToggleArtist,
    toggleAlbum,
    albumVersion,
    trackVersion,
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
  } = data;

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

  const toggleArtist = useCallback(
    (artistId: string, sourceEl?: HTMLElement | null): void => {
      pendingSourceRef.current = sourceEl ?? null;
      dataToggleArtist(artistId);
      pendingSourceRef.current = null;
    },
    [dataToggleArtist]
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
                <div data-artist-row-id={artistId} className="flex min-h-[36px] min-w-0 items-center gap-2">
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
                      <button
                        type="button"
                        onClick={() => onOpenArtist(artistId)}
                        tabIndex={-1}
                        aria-label={`Open artist ${artist.name}`}
                        className="block shrink-0 cursor-pointer rounded-[3px] focus:outline-none focus-visible:ring-1 focus-visible:ring-[#e5a00d]"
                      >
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
                      </button>
                    ))}
                  <span className="min-w-0 flex-1">
                  <button
                    type="button"
                    onClick={() => onOpenArtist(artistId)}
                    tabIndex={showcaseActive ? -1 : 0}
                    aria-hidden={showcaseActive || undefined}
                    className={`block max-w-full cursor-pointer truncate text-left font-semibold text-white hover:underline focus:outline-none focus-visible:ring-1 focus-visible:ring-[#e5a00d] transition-opacity duration-[250ms] ease-out motion-reduce:transition-none ${
                      showcaseActive ? 'pointer-events-none opacity-0' : 'opacity-100'
                    }`}
                    title={`Open artist: ${artist.name} (${albumCount} ${albumCount === 1 ? 'album' : 'albums'}, ${trackCount} ${trackCount === 1 ? 'song' : 'songs'})`}
                    aria-label={`Open artist ${artist.name}`}
                  >
                    {artist.name}
                  </button>
                  </span>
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
              artist.fame != null ? (
                <span className="tabular-nums text-neutral-400" title="Popularity score, 0 to 100">
                  {Math.round(artist.fame)}
                </span>
              ) : null,
          },
        });
        continue;
      }

      if (colKey === 'genre') {
        specs.push({
          colKey,
          trackTruncate: true,
          renderTrack: (t) => (def.render ? def.render(t, trackColumnDeps) : null),
          flatCol: {
            key: sortId,
            label: def.label,
            sortable: true,
            width: def.width,
            align: def.align,
            truncate: true,
            render: (artist) => {
              const names = genreNames(artist.genres);
              if (names.length === 0) return null;
              const shown = formatGenre(names.slice(0, 3).join(', '));
              return (
                <span className="text-neutral-400" title={formatGenre(names.join(', '))}>
                  {shown}
                </span>
              );
            },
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
            sortable: true,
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
          sortable: true,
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
      return (
        <SelectionCheckbox
          inline
          name="select-artist"
          checked={isArtistSelected(artistId)}
          disabled={isArtistSelectionBusy(artistId)}
          onChange={() => void handleToggleArtistSelection(artistId)}
          label={`Select all songs by ${artist.name}`}
        />
      );
    };
  }, [canBulkEdit, selecting, isArtistSelected, isArtistSelectionBusy, handleToggleArtistSelection]);

  const rowActions = useCallback(
    (artist: ArtistItem): React.ReactNode => {
      const monitored = resolveArtistMonitored(artist);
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
      resolveArtistMonitored,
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
          isAlbumSelected={isAlbumSelected}
          isAlbumSelectionBusy={isAlbumSelectionBusy}
          preloadedAlbums={isSearchMode ? searchAlbumMapByArtist.get(artistId) : undefined}
          getCachedArtistAlbums={getCachedArtistAlbums}
          loadArtistAlbums={loadArtistAlbums}
          getCachedAlbumTracks={getCachedAlbumTracks}
          loadAlbumTracks={loadAlbumTracks}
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
      isAlbumSelected,
      isAlbumSelectionBusy,
      searchAlbumMapByArtist,
      getCachedArtistAlbums,
      loadArtistAlbums,
      getCachedAlbumTracks,
      loadAlbumTracks,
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

  const handleArtistRowClick = useCallback(
    (artist: ArtistItem, e: React.MouseEvent<HTMLElement>): void => {
      if (!isRowToggleClick(e)) return;
      toggleArtist(String(artist.id), e.currentTarget.querySelector<HTMLElement>('[data-artist-row-id]'));
    },
    [toggleArtist]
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

  const renderPlaceholder = useCallback(
    (rowIndex: number, lite: LiteRow | undefined): React.ReactNode => {
      const rowBg = rowIndex % 2 === 0 ? 'bg-[#111111]' : 'bg-[#141414]';
      return (
        <div
          role="row"
          aria-busy="true"
          style={{ ...gridVars, height: COLLAPSED_ARTIST_ROW_HEIGHT }}
          className={`grid [grid-template-columns:var(--cols)] xl:[grid-template-columns:var(--cols-xl)] gap-3 items-center px-3 border-b border-[#1c1c1c] border-l-2 border-l-transparent overflow-hidden ${rowBg}`}
        >
          {canBulkEdit && <div role="cell" />}
          {outlineColumns.map((col, idx) => {
            if (col.colKey === 'artist') {
              return (
                <div
                  key={col.flatCol.key}
                  role="cell"
                  className="min-w-0 font-mono text-xs lg:text-compact lg:py-0.5 text-white font-bold text-sm lg:text-compact"
                >
                  <div className="flex min-h-[36px] min-w-0 items-center gap-2">
                    <div className="h-9 w-9 shrink-0" aria-hidden="true" />
                    {artistArt && (
                      <div
                        className="h-7 w-7 shrink-0 rounded-[3px] bg-obsidian-elevated"
                        aria-hidden="true"
                      />
                    )}
                    <span className="min-w-0 flex-1">
                      {lite?.title ? (
                        <span className="block max-w-full truncate text-left font-semibold text-white">
                          {lite.title}
                        </span>
                      ) : (
                        <span
                          className="block h-2.5 w-32 rounded-[2px] bg-[#1d1d1d] animate-pulse"
                          aria-hidden="true"
                        />
                      )}
                    </span>
                  </div>
                </div>
              );
            }
            if (col.colKey === 'title' && lite?.subtitle) {
              return (
                <div
                  key={col.flatCol.key}
                  role="cell"
                  className="min-w-0 font-mono text-xs lg:text-compact lg:py-0.5 text-neutral-300 truncate"
                >
                  <span className="font-mono text-xs tabular-nums text-neutral-500">{lite.subtitle}</span>
                </div>
              );
            }
            return (
              <div
                key={col.flatCol.key}
                role="cell"
                className={idx !== 0 && col.flatCol.xlOnly ? 'hidden xl:block min-w-0' : 'min-w-0'}
              />
            );
          })}
          <div role="cell" />
        </div>
      );
    },
    [gridVars, canBulkEdit, outlineColumns, artistArt]
  );

  return (
    <FlatList<ArtistItem>
      ariaLabel="Tracks outline"
      columns={flatColumns}
      list={activeList}
      getKey={getOutlineArtistKey}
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
      onRowClick={handleArtistRowClick}
      rowMinHeight={rowMinHeight}
      renderPlaceholder={renderPlaceholder}
      placeholderHeight={COLLAPSED_ARTIST_ROW_HEIGHT}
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
          {isSearchMode && searchCapped && (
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
