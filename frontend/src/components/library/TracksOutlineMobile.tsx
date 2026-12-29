import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { ChevronDown, ChevronUp, Disc3, User } from 'lucide-react';
import { useVirtualizer } from '@tanstack/react-virtual';
import type { ListSortDir } from '@/types/activity';
import type { AlbumItem, ArtistItem, TrackItem } from '@/types/models';
import { errorMessage } from '@/services/apiClient';
import { type ListKey, type LiteRow } from '@/hooks/useVirtualPagedList';
import { useFillViewportHeight } from '@/hooks/useFillViewportHeight';
import { useMediaQuery } from '@/hooks/useMediaQuery';
import { useStickyFits } from '@/hooks/useStickyFits';
import { useTrackScrollSpeed } from '@/hooks/useScrollSettled';
import type { PhoneDetailKey } from '@/hooks/useTracksViewPrefs';
import {
  SHOWCASE_ANIMATION_MS,
  albumGenreText,
  getOutlineArtistKey,
  prefersReducedMotion,
  sortAlbums,
  sortTracks,
  useTracksOutlineData,
  type AlbumSortState,
  type BeforeArtistOpenInfo,
  type SearchAlbumGroup,
  type SongSortState,
} from '@/hooks/useTracksOutlineData';
import {
  ListErrorBar,
  ListStates,
  ListViewportContext,
  ScrubberRail,
  cancelJumpsOnUserScroll,
  createScrollJumper,
  formatBytes,
  isRowToggleClick,
  type ListViewport,
} from '@/components/lists';
import {
  ListRow,
  MonitorLed,
  OverflowMenu,
  SelectionCheckbox,
  StatusChip,
  TactileSwitch,
  deriveStatusLed,
  type ListRowAction,
  type ListRowMonitor,
  type OverflowMenuItem,
} from '@/components/ui';
import type { LibraryStatus } from './LibraryStatusControl';
import { CoverImage } from './CoverImage';
import { sizedArtUrl } from './artSrc';
import { deriveAlbumLed } from './albumLed';
import { getQualityBadge } from './trackFormat';
import { genreNames } from './genres';
import {
  formatAddedDate,
  formatBitrate,
  formatGenre,
  formatSample,
  formatTrackNumber,
  formatTrackTime,
} from './tracksColumns';
import {
  ToolboxDialogs,
  toRowActions,
  useToolbox,
  type AlbumToolboxHost,
  type ArtistToolboxHost,
  type TrackToolboxHost,
} from './toolbox';

const FALLBACK_MAX_HEIGHT = 'clamp(360px, calc(100dvh - 240px), 1000px)';
const BOX_BORDER_PX = 2;
// Real CollapsedArtistRowMobile height: wrapper py-0.5 (4px) + ListRow border (2px) + ListRow py-1.5 (12px)
// + inner content (h-10 art = 40px when artistArt is on; text-sm 20px + text-xs 16px = 36px when off).
const COLLAPSED_ROW_CHROME_PX = 4 + 2 + 12;
const COLLAPSED_ROW_ESTIMATE_PX = COLLAPSED_ROW_CHROME_PX + 40; // 58px with artistArt
const COLLAPSED_ROW_NO_ART_PX = COLLAPSED_ROW_CHROME_PX + 36; // 54px without artistArt
const OVERSCAN_ROWS = 6;
const HERO_MAX_HEIGHT = 160;
const HERO_MIN_HEIGHT = 56;
const HERO_SCROLL_RANGE = HERO_MAX_HEIGHT - HERO_MIN_HEIGHT;

const DEFAULT_ALBUM_SORT: AlbumSortState = { key: 'year', dir: 'asc' };
const DEFAULT_SONG_SORT: SongSortState = { key: 'track', dir: 'asc' };

export interface TracksOutlineMobileProps {
  query: string;
  monitoredOnly: boolean;
  ownedOnly: boolean;
  status: LibraryStatus | null;
  statusFilter: LibraryStatus | null;
  facets?: Readonly<Record<string, string | readonly string[]>>;
  reloadToken: number;
  refreshToken?: number;
  artistSort: { key: string; dir: ListSortDir };
  phoneDetails: ReadonlyArray<PhoneDetailKey>;
  artistArt: boolean;
  albumArt: boolean;
  isAdmin: boolean;
  lidarrMode: boolean;
  canBulkEdit: boolean;
  selecting: boolean;
  selectedTrackIds: ReadonlySet<ListKey>;
  onToggleTrackSelection: (trackId: ListKey) => void;
  onSetTrackSelection: (keys: Iterable<ListKey>) => void;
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

function buildPhoneTrackSubtitle(
  track: TrackItem,
  details: ReadonlyArray<PhoneDetailKey>,
  albumGenre?: string | null
): string | undefined {
  const parts: string[] = [];
  for (const key of details) {
    switch (key) {
      case 'track': {
        const val = formatTrackNumber(track);
        if (val !== '—') parts.push(`#${val}`);
        break;
      }
      case 'time': {
        const val = formatTrackTime(track.duration_seconds);
        if (val !== '—') parts.push(val);
        break;
      }
      case 'year': {
        if (track.year) parts.push(String(track.year));
        break;
      }
      case 'genre': {
        const val = formatGenre(track.genre || albumGenre);
        if (val !== '—') parts.push(val);
        break;
      }
      case 'sample': {
        const val = formatSample(track.file);
        if (val !== '—') parts.push(val);
        break;
      }
      case 'size': {
        if (track.file?.size_bytes) parts.push(formatBytes(track.file.size_bytes));
        break;
      }
      case 'bitrate': {
        const val = formatBitrate(track.file);
        if (val !== '—') parts.push(val);
        break;
      }
      case 'added': {
        if (track.created_at) parts.push(formatAddedDate(track.created_at));
        break;
      }
      case 'format':
      case 'popularity':
        break;
    }
  }
  return parts.length > 0 ? parts.join(' · ') : undefined;
}

function buildPhoneArtistSubtitle(
  artist: ArtistItem,
  albumCount: number,
  trackCount: number,
  details: ReadonlyArray<PhoneDetailKey>
): string {
  const parts: string[] = [
    `${albumCount} ${albumCount === 1 ? 'album' : 'albums'}`,
    `${trackCount} ${trackCount === 1 ? 'song' : 'songs'}`,
  ];
  if (details.includes('genre')) {
    const names = genreNames(artist.genres);
    const genre = formatGenre(names.slice(0, 3).join(', '));
    if (genre !== '—') parts.push(genre);
  }
  if (details.includes('popularity') && artist.fame != null) {
    parts.push(String(Math.round(artist.fame)));
  }
  return parts.join(' · ');
}

interface TrackRowMobileProps {
  track: TrackItem;
  albumId: string;
  albumGenre?: string | null;
  phoneDetails: ReadonlyArray<PhoneDetailKey>;
  isAdmin: boolean;
  canBulkEdit: boolean;
  selecting: boolean;
  selected: boolean;
  onToggleTrackSelection: (trackId: ListKey) => void;
  songHost: TrackToolboxHost;
  monitored: boolean | null;
  active: boolean;
  onToggleTrackMonitored: (albumId: string, trackId: number | string, next: boolean) => Promise<void>;
}

const TrackRowMobile: React.FC<TrackRowMobileProps> = React.memo(
  ({
    track: t,
    albumId,
    albumGenre,
    phoneDetails,
    isAdmin,
    canBulkEdit,
    selecting,
    selected,
    onToggleTrackSelection,
    songHost,
    monitored,
    active,
    onToggleTrackMonitored,
  }) => {
    const tools = useToolbox('track', t, 'tracks-tab', songHost);
    const isExcluded = t.excluded === true;
    const hasFile = Boolean(t.has_file || t.file);
    const showState = monitored !== null || isExcluded || active || hasFile;
    const ledState = deriveStatusLed({
      monitored,
      excluded: isExcluded,
      total: 1,
      files: hasFile ? 1 : 0,
      cutoffUnmet: t.file?.cutoff_met === false ? 1 : 0,
      inProgress: active,
      collecting: t.album_collecting === true,
    });
    const showFormat = phoneDetails.includes('format');
    const badge = showFormat ? getQualityBadge(t, undefined, t.album_collecting === true) : null;
    const subtitle = buildPhoneTrackSubtitle(t, phoneDetails, albumGenre);
    const title = t.title || 'Untitled';
    const exclusionTooltip = isExcluded
      ? `${t.exclusion_reason || 'Excluded'}. Remove the exclusion to monitor it.`
      : undefined;

    const monitor: ListRowMonitor | undefined =
      isAdmin && showState
        ? {
            state: ledState,
            checked: !isExcluded && monitored === true,
            disabled: isExcluded,
            disabledReason: exclusionTooltip,
            onToggle: () => void onToggleTrackMonitored(albumId, t.id, !(monitored === true)),
            label: isExcluded ? `Excluded: ${title}` : `Monitor ${title}`,
          }
        : undefined;

    const chips =
      showFormat || isExcluded ? (
        isExcluded ? (
          <StatusChip tone="off" title={t.exclusion_reason || 'Excluded'}>
            Excluded
          </StatusChip>
        ) : badge ? (
          <StatusChip tone={badge.tone} title={badge.title}>
            {badge.label}
          </StatusChip>
        ) : null
      ) : undefined;

    const actions = toRowActions(tools.items);

    return (
      <>
        <ListRow
          className="border-l-2 border-l-[#242424] bg-[#111111]"
          tone={isExcluded ? 'dim' : 'default'}
          leading={
            <div className="flex items-center gap-1">
              {canBulkEdit && selecting && (
                <SelectionCheckbox
                  inline
                  name="select-song"
                  checked={selected}
                  onChange={() => onToggleTrackSelection(t.id)}
                  label={`Select ${title}`}
                />
              )}
              <span className="inline-block w-6 text-right font-mono text-xs tabular-nums text-neutral-500">
                {formatTrackNumber(t)}
              </span>
            </div>
          }
          title={title}
          titleText={title}
          subtitle={subtitle}
          chips={chips}
          monitor={monitor}
          trailing={!isAdmin && showState ? <MonitorLed state={ledState} /> : undefined}
          actions={actions.length > 0 ? actions : undefined}
        />
        <ToolboxDialogs entity="track" item={t} host={songHost} toolbox={tools} />
      </>
    );
  }
);
TrackRowMobile.displayName = 'TrackRowMobile';

interface AlbumSongsBlockMobileProps {
  artist: ArtistItem;
  album: AlbumItem;
  preloadedTracks?: ReadonlyArray<TrackItem>;
  getCachedAlbumTracks: (albumId: string) => TrackItem[] | undefined;
  loadAlbumTracks: (albumId: string, signal?: AbortSignal) => Promise<TrackItem[]>;
  trackVersion: number;
  phoneDetails: ReadonlyArray<PhoneDetailKey>;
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

const AlbumSongsBlockMobile: React.FC<AlbumSongsBlockMobileProps> = React.memo(
  ({
    artist,
    album,
    preloadedTracks,
    getCachedAlbumTracks,
    loadAlbumTracks,
    trackVersion,
    phoneDetails,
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
      () => (tracks === null ? null : sortTracks(tracks, DEFAULT_SONG_SORT)),
      [tracks]
    );

    const artistExcluded = artist.excluded === true;
    const albumExcluded = album.excluded === true && !artistExcluded;

    const songHost = useMemo<TrackToolboxHost>(
      () => ({
        ...toolboxHost,
        phone: true,
        artistExcluded,
        albumExcluded,
        parent: {
          albumId: album.id,
          albumTitle: album.title,
          artistName: artist.name || 'Unknown Artist',
        },
        onChanged: () => onInvalidateAlbumTracks(albumId, artistId),
      }),
      [
        toolboxHost,
        artistExcluded,
        albumExcluded,
        album.id,
        album.title,
        artist.name,
        onInvalidateAlbumTracks,
        albumId,
        artistId,
      ]
    );

    if (error) {
      return <div className="pl-3 py-2 text-xs text-status-error">{error}</div>;
    }

    if (sortedTracks === null) {
      return <div className="pl-3 py-2 text-xs font-mono text-neutral-500">Loading songs…</div>;
    }

    if (sortedTracks.length === 0) {
      return (
        <div className="pl-3 py-2 text-xs font-mono text-neutral-500">No songs found for this album.</div>
      );
    }

    return (
      <div className="flex flex-col gap-1 pl-3 pt-1">
        {sortedTracks.map((t) => (
          <TrackRowMobile
            key={t.id}
            track={t}
            albumId={albumId}
            phoneDetails={phoneDetails}
            isAdmin={isAdmin}
            canBulkEdit={canBulkEdit}
            selecting={selecting}
            selected={selectedTrackIds.has(t.id)}
            onToggleTrackSelection={onToggleTrackSelection}
            songHost={songHost}
            monitored={resolveTrackMonitored(t)}
            active={isTrackActive(t)}
            onToggleTrackMonitored={onToggleTrackMonitored}
          />
        ))}
      </div>
    );
  }
);
AlbumSongsBlockMobile.displayName = 'AlbumSongsBlockMobile';

interface AlbumRowMobileProps {
  artist: ArtistItem;
  album: AlbumItem;
  owned: boolean;
  albumArt: boolean;
  phoneDetails: ReadonlyArray<PhoneDetailKey>;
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
  getCachedAlbumTracks: (albumId: string) => TrackItem[] | undefined;
  loadAlbumTracks: (albumId: string, signal?: AbortSignal) => Promise<TrackItem[]>;
  trackVersion: number;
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

const AlbumRowMobile: React.FC<AlbumRowMobileProps> = React.memo(
  ({
    artist,
    album,
    owned,
    albumArt,
    phoneDetails,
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
    getCachedAlbumTracks,
    loadAlbumTracks,
    trackVersion,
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
    const isExcluded = album.excluded === true;
    const monitored = resolveAlbumMonitored(album);
    const effectiveAlbum = monitored !== album.monitored ? { ...album, monitored } : album;
    const showSwitch = isAdmin && (monitored !== null || isExcluded);
    const albumChecked = isAlbumSelected(albumId, preloadedTracks);
    const ledState = deriveAlbumLed(effectiveAlbum, isAlbumActive(album.id));

    const albumGenre = albumGenreText(album, artist.genres);
    const subtitleParts: string[] = [];
    if (year) subtitleParts.push(String(year));
    if (typeof trackCount === 'number') {
      subtitleParts.push(`${trackCount} ${trackCount === 1 ? 'song' : 'songs'}`);
    }
    if (phoneDetails.includes('genre')) {
      const formattedGenre = formatGenre(albumGenre);
      if (formattedGenre !== '—') subtitleParts.push(formattedGenre);
    }
    const subtitle = subtitleParts.join(' · ') || undefined;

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

    const tools = useToolbox('album', effectiveAlbum, 'tracks-tab', albumHost);
    // ListRow owns the Monitored toggle when `monitor` is passed; drop the duplicate toolbox item.
    const actions = useMemo(
      () => toRowActions(tools.items.filter((item) => item.key !== 'monitored')),
      [tools.items]
    );

    const monitor: ListRowMonitor | undefined = showSwitch
      ? {
          state: ledState,
          checked: !isExcluded && monitored === true,
          disabled: isExcluded,
          disabledReason: isExcluded
            ? `${album.exclusion_reason || 'Excluded'}. Remove the exclusion to monitor it.`
            : undefined,
          onToggle: () => void onToggleAlbumMonitored(artistId, effectiveAlbum),
          label: isExcluded ? `Excluded: ${albumTitle}` : `Monitor ${albumTitle}`,
        }
      : undefined;

    const leading =
      (canBulkEdit && selecting) || albumArt ? (
        <div className="flex items-center gap-1.5">
          {canBulkEdit && selecting && (
            <SelectionCheckbox
              inline
              name="select-album"
              checked={albumChecked}
              disabled={isAlbumSelectionBusy(albumId)}
              onChange={() => onToggleAlbumSelection(albumId, preloadedTracks)}
              label={`Select all songs in ${albumTitle}`}
            />
          )}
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
                width={48}
                height={48}
                loading="lazy"
                decoding="async"
                className="h-12 w-12 shrink-0 rounded-[3px] object-cover"
                fallback={
                  <div
                    className="flex h-12 w-12 shrink-0 items-center justify-center rounded-[3px] bg-obsidian-elevated text-neutral-600"
                    aria-hidden="true"
                  >
                    <Disc3 className="h-5 w-5" />
                  </div>
                }
              />
            </button>
          )}
        </div>
      ) : undefined;

    const trailing = (
      <div className="flex items-center gap-1">
        {!showSwitch && <MonitorLed state={ledState} />}
        <button
          type="button"
          onClick={() => onToggleAlbum(albumId)}
          aria-expanded={isExpanded}
          aria-label={isExpanded ? `Hide songs for ${albumTitle}` : `Show songs for ${albumTitle}`}
          className="relative inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-[3px] text-neutral-400 hover:text-white focus:outline-none focus-visible:ring-1 focus-visible:ring-[#e5a00d] after:absolute after:-inset-1 after:content-['']"
        >
          <ChevronDown
            className={`h-4 w-4 transition-transform duration-150 ${isExpanded ? 'rotate-180' : ''}`}
            aria-hidden="true"
          />
        </button>
      </div>
    );

    return (
      <div className="pl-2">
        <div
          onClick={(e) => {
            if (!isRowToggleClick(e)) return;
            onToggleAlbum(albumId);
          }}
          className="cursor-pointer"
        >
          <ListRow
            className="border-l-2 border-l-[#2a2a2a] bg-[#131313]"
            tone={isExcluded ? 'dim' : 'default'}
            leading={leading}
            title={
              <button
                type="button"
                onClick={() => onOpenAlbum(albumId)}
                className="block max-w-full cursor-pointer truncate text-left hover:underline focus:outline-none focus-visible:ring-1 focus-visible:ring-[#e5a00d]"
                aria-label={`Open album ${albumTitle}`}
              >
                {albumTitle}
              </button>
            }
            titleText={albumTitle}
            subtitle={subtitle}
            monitor={monitor}
            trailing={trailing}
            actions={actions.length > 0 ? actions : undefined}
          />
        </div>
        <ToolboxDialogs entity="album" item={effectiveAlbum} host={albumHost} toolbox={tools} />

        {isExpanded && (
          <AlbumSongsBlockMobile
            artist={artist}
            album={effectiveAlbum}
            preloadedTracks={preloadedTracks}
            getCachedAlbumTracks={getCachedAlbumTracks}
            loadAlbumTracks={loadAlbumTracks}
            trackVersion={trackVersion}
            phoneDetails={phoneDetails}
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
AlbumRowMobile.displayName = 'AlbumRowMobile';

interface ArtistAlbumsBlockMobileProps {
  artist: ArtistItem;
  owned: boolean;
  albumArt: boolean;
  phoneDetails: ReadonlyArray<PhoneDetailKey>;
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
  expandedAlbums: ReadonlySet<string>;
  onToggleAlbum: (albumId: string) => void;
  onOpenAlbum: (albumId: string) => void;
  onImportAlbum?: (album: AlbumItem) => void;
  onRenameAlbum?: (album: AlbumItem) => void;
  onRetagAlbum?: (album: AlbumItem) => void;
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

const ArtistAlbumsBlockMobile: React.FC<ArtistAlbumsBlockMobileProps> = React.memo(
  ({
    artist,
    owned,
    albumArt,
    phoneDetails,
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
    expandedAlbums,
    onToggleAlbum,
    onOpenAlbum,
    onImportAlbum,
    onRenameAlbum,
    onRetagAlbum,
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
      () => (albums === null ? null : sortAlbums(albums, DEFAULT_ALBUM_SORT)),
      [albums]
    );

    if (error) {
      return <div className="px-3 py-2 text-xs text-status-error">{error}</div>;
    }

    if (sortedAlbums === null) {
      return <div className="px-3 py-2 text-xs font-mono text-neutral-500">Loading albums…</div>;
    }

    if (sortedAlbums.length === 0) {
      return <div className="px-3 py-2 text-xs font-mono text-neutral-500">No albums found for this artist.</div>;
    }

    return (
      <div className="flex flex-col gap-1 px-1.5 py-1.5 bg-[#0f0f0f] border-b border-[#222222]">
        {sortedAlbums.map((album) => {
          const albumId = String(album.id);
          return (
            <AlbumRowMobile
              key={albumId}
              artist={artist}
              album={album}
              owned={owned}
              albumArt={albumArt}
              phoneDetails={phoneDetails}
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
              getCachedAlbumTracks={getCachedAlbumTracks}
              loadAlbumTracks={loadAlbumTracks}
              trackVersion={trackVersion}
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
ArtistAlbumsBlockMobile.displayName = 'ArtistAlbumsBlockMobile';

interface CollapsedArtistRowMobileProps {
  artist: ArtistItem;
  owned: boolean;
  artistArt: boolean;
  phoneDetails: ReadonlyArray<PhoneDetailKey>;
  isAdmin: boolean;
  lidarrMode: boolean;
  canBulkEdit: boolean;
  selecting: boolean;
  selected: boolean;
  selectionBusy: boolean;
  monitored: boolean | null;
  inProgress: boolean;
  onToggleArtist: (artistId: string, sourceEl?: HTMLElement | null) => void;
  onOpenArtist: (artistId: string) => void;
  onToggleArtistSelection: (artistId: string) => void;
  onToggleArtistMonitored: (artist: ArtistItem, next: boolean) => Promise<void>;
  onArtistChanged: (artistId: string) => void;
  onArtistExcluded: (artist: ArtistItem) => void;
  onRenameArtist?: (artistId: string) => void;
  onRetagArtist?: (artistId: string) => void;
  onToast: (msg: string, tone?: 'ok' | 'error') => void;
}

const CollapsedArtistRowMobile: React.FC<CollapsedArtistRowMobileProps> = React.memo(
  ({
    artist,
    owned,
    artistArt,
    phoneDetails,
    isAdmin,
    lidarrMode,
    canBulkEdit,
    selecting,
    selected,
    selectionBusy,
    monitored,
    inProgress,
    onToggleArtist,
    onOpenArtist,
    onToggleArtistSelection,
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
    const albumCount = owned ? (artist.owned_album_count ?? 0) : (artist.album_count ?? 0);
    const trackCount = owned ? (artist.track_file_count ?? 0) : (artist.track_count ?? 0);
    const ledState = deriveStatusLed({
      monitored,
      excluded: isExcluded,
      total: artist.track_count,
      files: artist.track_file_count,
      missing: artist.missing_track_count,
      cutoffUnmet: artist.cutoff_unmet_track_count,
      inProgress,
      collectingMissing: artist.collecting_missing_track_count,
    });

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

    const tools = useToolbox('artist', artist, 'tracks-tab', artistHost);
    const actions = useMemo<ListRowAction[]>(
      () => [
        {
          key: 'open-artist',
          label: 'Open artist',
          icon: <User className="h-4 w-4" aria-hidden="true" />,
          onSelect: () => onOpenArtist(artistId),
        },
        ...toRowActions(tools.items),
      ],
      [tools.items, onOpenArtist, artistId]
    );

    const monitor: ListRowMonitor | undefined = showSwitch
      ? {
          state: ledState,
          checked: !isExcluded && monitored === true,
          disabled: isExcluded,
          disabledReason: isExcluded
            ? `${artist.exclusion_reason || 'Excluded'}. Remove the exclusion to monitor it.`
            : undefined,
          onToggle: () => void onToggleArtistMonitored(artist, !(monitored === true)),
          label: isExcluded ? `Excluded: ${artist.name}` : `Monitor ${artist.name}`,
        }
      : undefined;

    const leading =
      (canBulkEdit && selecting) || artistArt ? (
        <div className="flex items-center gap-1.5">
          {canBulkEdit && selecting && (
            <SelectionCheckbox
              inline
              name="select-artist"
              checked={selected}
              disabled={selectionBusy}
              onChange={() => onToggleArtistSelection(artistId)}
              label={`Select all songs by ${artist.name}`}
            />
          )}
          {artistArt && (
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
                    <User className="h-5 w-5" />
                  </div>
                }
              />
            </button>
          )}
        </div>
      ) : undefined;

    return (
      <div
        data-artist-row-id={artistId}
        onClick={(e) => {
          if (!isRowToggleClick(e)) return;
          onToggleArtist(artistId, e.currentTarget);
        }}
        className="cursor-pointer px-1.5 py-0.5"
      >
        <ListRow
          tone={isExcluded ? 'dim' : 'default'}
          leading={leading}
          title={
            <button
              type="button"
              onClick={() => onOpenArtist(artistId)}
              className="block max-w-full cursor-pointer truncate text-left hover:underline focus:outline-none focus-visible:ring-1 focus-visible:ring-[#e5a00d]"
              aria-label={`Open artist ${artist.name}`}
            >
              {artist.name}
            </button>
          }
          titleText={artist.name}
          subtitle={buildPhoneArtistSubtitle(artist, albumCount, trackCount, phoneDetails)}
          monitor={monitor}
          trailing={!showSwitch ? <MonitorLed state={ledState} /> : undefined}
          actions={actions.length > 0 ? actions : undefined}
        />
        <ToolboxDialogs entity="artist" item={artist} host={artistHost} toolbox={tools} />
      </div>
    );
  }
);
CollapsedArtistRowMobile.displayName = 'CollapsedArtistRowMobile';

interface ExpandedArtistHeroMobileProps {
  artist: ArtistItem;
  owned: boolean;
  artistArt: boolean;
  phoneDetails: ReadonlyArray<PhoneDetailKey>;
  closing: boolean;
  scrollElement: HTMLElement | null;
  isAdmin: boolean;
  lidarrMode: boolean;
  canBulkEdit: boolean;
  selecting: boolean;
  selected: boolean;
  selectionBusy: boolean;
  monitored: boolean | null;
  inProgress: boolean;
  onOpenArtist: (artistId: string) => void;
  onCollapse: (artistId: string, sourceEl?: HTMLElement | null) => void;
  onToggleArtistSelection: (artistId: string) => void;
  onToggleArtistMonitored: (artist: ArtistItem, next: boolean) => Promise<void>;
  onArtistChanged: (artistId: string) => void;
  onArtistExcluded: (artist: ArtistItem) => void;
  onRenameArtist?: (artistId: string) => void;
  onRetagArtist?: (artistId: string) => void;
  onToast: (msg: string, tone?: 'ok' | 'error') => void;
  children: React.ReactNode;
}

const ExpandedArtistHeroMobile: React.FC<ExpandedArtistHeroMobileProps> = React.memo(
  ({
    artist,
    owned,
    artistArt,
    phoneDetails,
    closing,
    scrollElement,
    isAdmin,
    lidarrMode,
    canBulkEdit,
    selecting,
    selected,
    selectionBusy,
    monitored,
    inProgress,
    onOpenArtist,
    onCollapse,
    onToggleArtistSelection,
    onToggleArtistMonitored,
    onArtistChanged,
    onArtistExcluded,
    onRenameArtist,
    onRetagArtist,
    onToast,
    children,
  }) => {
    const artistId = String(artist.id);
    const reduced = prefersReducedMotion();
    const [grown, setGrown] = useState<boolean>(() => !artistArt || reduced);
    const [openingPhase, setOpeningPhase] = useState<boolean>(() => artistArt && !reduced);
    const phone = useMediaQuery('(max-width: 639px)');
    const containerRef = useRef<HTMLDivElement | null>(null);
    const stickyRef = useRef<HTMLDivElement | null>(null);

    useEffect(() => {
      if (!artistArt || prefersReducedMotion()) {
        setGrown(true);
        setOpeningPhase(false);
        return undefined;
      }
      const raf = requestAnimationFrame(() => setGrown(true));
      const timer = window.setTimeout(() => setOpeningPhase(false), SHOWCASE_ANIMATION_MS + 20);
      return () => {
        cancelAnimationFrame(raf);
        window.clearTimeout(timer);
      };
    }, [artistArt]);

    // Drive `--hero-p` (0 at 160px strip -> 1 at 56px sticky bar) from scroll position, throttled by rAF.
    useLayoutEffect(() => {
      const stickyEl = stickyRef.current;
      const containerEl = containerRef.current;
      if (!stickyEl || !containerEl) return undefined;

      if (!artistArt) {
        stickyEl.style.setProperty('--hero-p', '1');
        return undefined;
      }

      const measure = (): void => {
        if (!scrollElement) {
          stickyEl.style.setProperty('--hero-p', '0');
          return;
        }
        const wrapperTop =
          containerEl.getBoundingClientRect().top - scrollElement.getBoundingClientRect().top;
        const scrolledPast = Math.max(0, -wrapperTop);
        const progress = Math.min(1, scrolledPast / HERO_SCROLL_RANGE);
        stickyEl.style.setProperty('--hero-p', progress.toFixed(4));
      };

      measure();
      if (!scrollElement) return undefined;

      let rafId: number | null = null;
      const onScroll = (): void => {
        if (rafId !== null) return;
        rafId = requestAnimationFrame(() => {
          rafId = null;
          measure();
        });
      };

      scrollElement.addEventListener('scroll', onScroll, { passive: true });
      window.addEventListener('resize', onScroll);
      return () => {
        if (rafId !== null) cancelAnimationFrame(rafId);
        scrollElement.removeEventListener('scroll', onScroll);
        window.removeEventListener('resize', onScroll);
      };
    }, [artistArt, scrollElement]);

    const showExpanded = !closing && grown;
    const spacerHeight = artistArt ? (showExpanded ? HERO_MAX_HEIGHT : HERO_MIN_HEIGHT) : HERO_MIN_HEIGHT;
    const animatingHeight = artistArt && (openingPhase || closing);

    const isExcluded = artist.excluded === true;
    const showSwitch = isAdmin && (monitored !== null || isExcluded);
    const albumCount = owned ? (artist.owned_album_count ?? 0) : (artist.album_count ?? 0);
    const trackCount = owned ? (artist.track_file_count ?? 0) : (artist.track_count ?? 0);
    const ledState = deriveStatusLed({
      monitored,
      excluded: isExcluded,
      total: artist.track_count,
      files: artist.track_file_count,
      missing: artist.missing_track_count,
      cutoffUnmet: artist.cutoff_unmet_track_count,
      inProgress,
      collectingMissing: artist.collecting_missing_track_count,
    });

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

    const tools = useToolbox('artist', artist, 'tracks-tab', artistHost);

    const heroMenuItems = useMemo<OverflowMenuItem[]>(() => {
      const openArtistItem: OverflowMenuItem = {
        key: 'open-artist',
        label: 'Open artist',
        icon: <User className="h-4 w-4" aria-hidden="true" />,
        onSelect: () => onOpenArtist(artistId),
      };
      if (!phone || !showSwitch) return [openArtistItem, ...tools.items];
      return [
        openArtistItem,
        {
          key: 'monitor',
          label: isExcluded ? 'Excluded' : 'Monitored',
          checked: !isExcluded && monitored === true,
          disabled: isExcluded,
          title: isExcluded
            ? `${artist.exclusion_reason || 'Excluded'}. Remove the exclusion to monitor it.`
            : undefined,
          onSelect: () => void onToggleArtistMonitored(artist, !(monitored === true)),
        },
        ...tools.items,
      ];
    }, [phone, showSwitch, tools.items, isExcluded, monitored, artist, onToggleArtistMonitored, onOpenArtist, artistId]);

    const stickyHeightStyle: React.CSSProperties = !artistArt
      ? { height: HERO_MIN_HEIGHT }
      : animatingHeight
      ? { height: showExpanded ? HERO_MAX_HEIGHT : HERO_MIN_HEIGHT }
      : { height: `calc(${HERO_MAX_HEIGHT}px - ${HERO_SCROLL_RANGE}px * var(--hero-p, 0))` };

    return (
      <div ref={containerRef} data-artist-row-id={artistId} className="relative">
        {/* Flow spacer holds the hero's resting height so scroll-driven shrinking never shifts albums underneath. */}
        <div
          style={{ height: spacerHeight }}
          className="transition-[height] duration-[250ms] ease-out motion-reduce:transition-none"
          aria-hidden="true"
        />

        {/* Sticky hero overlay spans the whole artist block and tracks scroll progress continuously. */}
        <div className="pointer-events-none absolute inset-0 z-10">
          <div
            ref={stickyRef}
            style={stickyHeightStyle}
            onClick={(e) => {
              if (!isRowToggleClick(e)) return;
              onCollapse(artistId, e.currentTarget);
            }}
            className={`sticky top-0 pointer-events-auto w-full overflow-hidden bg-[#121212] border-b border-[#2a2a2a] cursor-pointer ${
              animatingHeight ? 'transition-[height] duration-[250ms] ease-out motion-reduce:transition-none' : ''
            }`}
          >
            {artistArt && (
              <>
                <div
                  className="pointer-events-none absolute inset-0"
                  style={{ opacity: 'calc(1 - var(--hero-p, 0))' }}
                >
                  {/* Hit area shrinks to nothing as the strip collapses, where the small thumbnail takes over. */}
                  <button
                    type="button"
                    onClick={(e) => {
                      e.stopPropagation();
                      onOpenArtist(artistId);
                    }}
                    tabIndex={-1}
                    aria-label={`Open artist ${artist.name}`}
                    style={{ height: 'min(100%, calc(400% * (1 - var(--hero-p, 0))))' }}
                    className="pointer-events-auto absolute inset-x-0 top-0 block w-full cursor-pointer focus:outline-none focus-visible:ring-1 focus-visible:ring-[#e5a00d]"
                  >
                    <CoverImage
                      src={artist.image_url ? sizedArtUrl(artist.image_url, 500) : null}
                      alt=""
                      width={500}
                      height={HERO_MAX_HEIGHT}
                      loading="lazy"
                      decoding="async"
                      className="h-full w-full object-cover"
                      fallback={
                        <div
                          className="flex h-full w-full items-center justify-center bg-[#181818] text-neutral-700"
                          aria-hidden="true"
                        >
                          <User className="h-14 w-14" />
                        </div>
                      }
                    />
                  </button>
                </div>
                <div
                  aria-hidden="true"
                  className="pointer-events-none absolute inset-0 bg-gradient-to-t from-black/80 to-transparent"
                  style={{ opacity: 'calc(1 - var(--hero-p, 0))' }}
                />
              </>
            )}

            <div className="pointer-events-none relative z-10 flex h-full items-end px-2.5 pb-2 gap-2">
              <div className="flex min-w-0 flex-1 items-center min-h-[40px]">
                {canBulkEdit && selecting && (
                  <div className="pointer-events-auto mr-1.5 shrink-0">
                    <SelectionCheckbox
                      inline
                      name="select-artist"
                      checked={selected}
                      disabled={selectionBusy}
                      onChange={() => onToggleArtistSelection(artistId)}
                      label={`Select all songs by ${artist.name}`}
                    />
                  </div>
                )}
                {artistArt && (
                  <button
                    type="button"
                    onClick={(e) => {
                      e.stopPropagation();
                      onOpenArtist(artistId);
                    }}
                    tabIndex={-1}
                    aria-label={`Open artist ${artist.name}`}
                    className="pointer-events-auto block shrink-0 cursor-pointer overflow-hidden rounded-[3px] focus:outline-none focus-visible:ring-1 focus-visible:ring-[#e5a00d]"
                    style={{
                      width: 'calc(32px * var(--hero-p, 0))',
                      height: '32px',
                      marginRight: 'calc(8px * var(--hero-p, 0))',
                      opacity: 'var(--hero-p, 0)',
                    }}
                  >
                    <CoverImage
                      src={artist.image_url ? sizedArtUrl(artist.image_url, 64) : null}
                      alt=""
                      width={32}
                      height={32}
                      loading="lazy"
                      decoding="async"
                      className="h-8 w-8 rounded-[3px] object-cover"
                      fallback={
                        <div className="flex h-8 w-8 items-center justify-center rounded-[3px] bg-obsidian-elevated text-neutral-600">
                          <User className="h-4 w-4" />
                        </div>
                      }
                    />
                  </button>
                )}
                <div className="min-w-0 flex-1">
                  <button
                    type="button"
                    onClick={(e) => {
                      e.stopPropagation();
                      onOpenArtist(artistId);
                    }}
                    className="pointer-events-auto block max-w-full truncate text-left text-sm font-bold text-white hover:underline focus:outline-none focus-visible:ring-1 focus-visible:ring-[#e5a00d]"
                    title={`Open artist: ${artist.name}`}
                    aria-label={`Open artist ${artist.name}`}
                  >
                    {artist.name}
                  </button>
                  {artistArt && (
                    <div
                      className="overflow-hidden truncate text-xs font-mono tabular-nums text-neutral-300"
                      style={{
                        opacity: 'calc(1 - var(--hero-p, 0))',
                        maxHeight: 'calc(18px * (1 - var(--hero-p, 0)))',
                      }}
                    >
                      {buildPhoneArtistSubtitle(artist, albumCount, trackCount, phoneDetails)}
                    </div>
                  )}
                </div>
              </div>

              <div className="pointer-events-auto flex shrink-0 items-center gap-1.5 min-h-[40px]">
                <MonitorLed state={ledState} />
                {showSwitch && (
                  <span className="hidden sm:inline-flex">
                    <TactileSwitch
                      checked={!isExcluded && monitored === true}
                      disabled={isExcluded}
                      variant={isExcluded ? 'danger' : 'default'}
                      onChange={(val) => void onToggleArtistMonitored(artist, val)}
                      title={
                        isExcluded
                          ? `${artist.exclusion_reason || 'Excluded'}. Remove the exclusion to monitor it.`
                          : monitored
                          ? 'Monitored'
                          : 'Unmonitored'
                      }
                      ariaLabel={isExcluded ? `Excluded: ${artist.name}` : `Monitor ${artist.name}`}
                    />
                  </span>
                )}
                <OverflowMenu
                  items={heroMenuItems}
                  label={`Tools for ${artist.name}`}
                  onOpen={tools.onMenuOpen}
                />
                <button
                  type="button"
                  onClick={(e) => {
                    e.stopPropagation();
                    onCollapse(artistId, e.currentTarget);
                  }}
                  aria-expanded={true}
                  aria-label={`Collapse ${artist.name}`}
                  title={`Collapse ${artist.name}`}
                  className="relative inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-[3px] text-neutral-300 hover:text-white focus:outline-none focus-visible:ring-1 focus-visible:ring-[#e5a00d] after:absolute after:-inset-1 after:content-['']"
                >
                  <ChevronUp className="h-4 w-4" aria-hidden="true" />
                </button>
              </div>
            </div>
          </div>
        </div>

        <ToolboxDialogs entity="artist" item={artist} host={artistHost} toolbox={tools} />

        {/* Albums list renders right below the flow spacer. */}
        {children}
      </div>
    );
  }
);
ExpandedArtistHeroMobile.displayName = 'ExpandedArtistHeroMobile';

interface PlaceholderArtistRowProps {
  lite?: LiteRow;
  artistArt: boolean;
  height: number;
}

const PlaceholderArtistRow: React.FC<PlaceholderArtistRowProps> = React.memo(({ lite, artistArt, height }) => (
  <div role="listitem" aria-busy="true" className="px-1.5 py-0.5" style={{ height }}>
    <div className="rounded-[3px] border border-[#222222] bg-[#141414] min-w-0 h-full flex items-center">
      <div className="flex items-center gap-2 sm:gap-3 px-2.5 py-1.5 min-w-0 w-full">
        {artistArt && (
          <div className="h-10 w-10 shrink-0 rounded-[3px] bg-obsidian-elevated" aria-hidden="true" />
        )}
        {lite && (lite.title || lite.subtitle) ? (
          <div className="min-w-0 flex-1">
            <p className="text-sm text-white truncate">{lite.title}</p>
            <div className="flex items-center min-w-0">
              <span className="text-xs text-neutral-400 truncate">{lite.subtitle || '\u00A0'}</span>
            </div>
          </div>
        ) : (
          <div className="min-w-0 flex-1 space-y-2">
            <div className="h-3 w-2/5 rounded-[2px] bg-[#1d1d1d] animate-pulse" />
            <div className="h-2.5 w-3/5 rounded-[2px] bg-[#191919] animate-pulse" />
          </div>
        )}
      </div>
    </div>
  </div>
));
PlaceholderArtistRow.displayName = 'PlaceholderArtistRow';

/** Mobile Tracks outline: virtualized Artist > Album > Song tree with a sticky growing/shrinking artist hero. */
export const TracksOutlineMobile: React.FC<TracksOutlineMobileProps> = ({
  query,
  monitoredOnly,
  ownedOnly,
  status,
  statusFilter,
  facets,
  reloadToken,
  refreshToken = 0,
  artistSort,
  phoneDetails,
  artistArt,
  albumArt,
  isAdmin,
  lidarrMode,
  canBulkEdit,
  selecting,
  selectedTrackIds,
  onToggleTrackSelection,
  onSetTrackSelection,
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
  const effectivePhoneDetails = useMemo<ReadonlyArray<PhoneDetailKey>>(() => {
    const extra: PhoneDetailKey[] = [];
    if (artistSort.key === 'genre' && !phoneDetails.includes('genre')) {
      extra.push('genre');
    }
    if (artistSort.key === 'popularity' && !phoneDetails.includes('popularity')) {
      extra.push('popularity');
    }
    return extra.length > 0 ? [...phoneDetails, ...extra] : phoneDetails;
  }, [phoneDetails, artistSort.key]);

  const wrapperRef = useRef<HTMLDivElement | null>(null);
  const [scrollEl, setScrollEl] = useState<HTMLDivElement | null>(null);
  useTrackScrollSpeed(scrollEl);
  const fillHeight = useFillViewportHeight(wrapperRef);
  const overlayRail = useMediaQuery('(max-width: 1023px)');
  const jumperRef = useRef(createScrollJumper());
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
    controlledArtistSort: artistSort,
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
    expandedArtists,
    closingArtists,
    expandedAlbums,
    toggleArtist: dataToggleArtist,
    collapseArtist: dataCollapseArtist,
    toggleAlbum,
    albumVersion,
    trackVersion,
    getCachedArtistAlbums,
    loadArtistAlbums,
    getCachedAlbumTracks,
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
    isArtistActive,
    isAlbumActive,
    isTrackActive,
  } = data;

  const { total, loading, error, getItem, getLite, ensureRange, version, generation, reload, retry, bindScroller } =
    activeList;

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

    const ensureHeroVisible = (): void => {
      if (!artistArt) return;
      const rowRect = wrapperEl.getBoundingClientRect();
      const scrollerRect = scroller.getBoundingClientRect();
      const heroBottom = rowRect.top + HERO_MAX_HEIGHT;
      if (heroBottom > scrollerRect.bottom) {
        scroller.scrollTop += heroBottom - scrollerRect.bottom;
      }
    };

    if (!hadPrevAbove) {
      pendingAnchorRef.current = null;
      ensureHeroVisible();
      return undefined;
    }

    const anchorAndFinish = (): boolean => {
      const currentOffset = wrapperEl.getBoundingClientRect().top - scroller.getBoundingClientRect().top;
      const delta = currentOffset - offsetBefore;
      if (Math.abs(delta) > 0.5) {
        scroller.scrollTop += delta;
        ensureHeroVisible();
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
      ensureHeroVisible();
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

  const collapseArtist = useCallback(
    (artistId: string, sourceEl?: HTMLElement | null): void => {
      // If collapsing from the 56px sticky bar after scrolling down, keep the collapsed artist row at top.
      const scroller = scrollEl ?? sourceEl?.closest('.virtual-scroll');
      const wrapperEl = sourceEl?.closest('[data-index]') ?? sourceEl?.closest('[data-artist-row-id]');
      if (scroller instanceof HTMLElement && wrapperEl instanceof HTMLElement) {
        const wrapperTop = wrapperEl.getBoundingClientRect().top - scroller.getBoundingClientRect().top;
        if (wrapperTop < -1) {
          scroller.scrollTop += wrapperTop;
        }
      }
      dataCollapseArtist(artistId);
    },
    [scrollEl, dataCollapseArtist]
  );

  const collapsedRowHeight = artistArt ? COLLAPSED_ROW_ESTIMATE_PX : COLLAPSED_ROW_NO_ART_PX;

  const virtualizer = useVirtualizer({
    count: total,
    getScrollElement: () => scrollEl,
    estimateSize: () => collapsedRowHeight,
    overscan: OVERSCAN_ROWS,
  });

  useEffect(() => {
    virtualizer.measure();
  }, [virtualizer, collapsedRowHeight]);

  const scrollToOffset = useCallback(
    (idx: number): void => {
      jumperRef.current.jump(() => virtualizer.scrollToIndex(idx, { align: 'start' }));
    },
    [virtualizer]
  );

  useEffect(() => bindScroller(scrollToOffset), [bindScroller, scrollToOffset]);
  useEffect(() => {
    const jumper = jumperRef.current;
    return () => jumper.cancel();
  }, []);
  useEffect(() => {
    if (!scrollEl) return undefined;
    return cancelJumpsOnUserScroll(scrollEl, jumperRef.current);
  }, [scrollEl]);
  useEffect(() => {
    if (scrollEl) scrollEl.scrollTop = 0;
  }, [generation, scrollEl]);

  const virtualItems = virtualizer.getVirtualItems();
  const firstIndex = virtualItems.length > 0 ? virtualItems[0].index : -1;
  const lastIndex = virtualItems.length > 0 ? virtualItems[virtualItems.length - 1].index : -1;
  useEffect(() => {
    if (firstIndex >= 0) ensureRange(firstIndex, lastIndex);
  }, [firstIndex, lastIndex, total, version, ensureRange]);

  const viewportHeight = virtualizer.scrollRect?.height ?? 0;
  const scrollOffset = virtualizer.scrollOffset ?? 0;
  const contentHeight = virtualizer.getTotalSize();
  const fits = useStickyFits(contentHeight, viewportHeight, collapsedRowHeight);
  const atEnd = !fits && scrollOffset + viewportHeight >= contentHeight - 2;
  const topRow = virtualItems.find((vi) => vi.end > scrollOffset + 1);
  const topIndex = topRow ? topRow.index : 0;

  const viewport = useMemo<ListViewport>(
    () => ({
      scrollElement: scrollEl,
      topIndex,
      atEnd,
      overlayRail,
      total,
      loading,
      fits,
      scrollToOffset,
    }),
    [scrollEl, topIndex, atEnd, overlayRail, total, loading, fits, scrollToOffset]
  );

  const hasRows = total > 0;
  const emptyMessage = isSearchMode
    ? 'No songs, albums or artists match your search.'
    : hasActiveFacets
    ? 'Nothing in your library matches these filters.'
    : status
    ? 'Nothing matches this status filter.'
    : ownedOnly
    ? 'No owned tracks match \u2014 turn off Owned only in the \u22ef menu to include missing tracks'
    : 'No artists found in library.';

  return (
    <ListViewportContext.Provider value={viewport}>
      <div ref={wrapperRef} className="relative flex items-stretch gap-1.5">
        <div className="flex-1 min-w-0 border border-[#222222] rounded-[4px] bg-[#141414] overflow-hidden">
          <div
            ref={setScrollEl}
            tabIndex={0}
            role="region"
            aria-label="Tracks outline (scrollable)"
            className="virtual-scroll relative"
            style={{
              maxHeight: fillHeight !== null ? fillHeight - BOX_BORDER_PX : FALLBACK_MAX_HEIGHT,
            }}
          >
            <ListStates
              total={total}
              loading={loading}
              error={error}
              emptyMessage={emptyMessage}
              onReload={reload}
            />

            {hasRows && (
              <div
                role="list"
                aria-label="Tracks outline"
                aria-busy={loading}
                className="relative w-full"
                style={{ height: virtualizer.getTotalSize() }}
              >
                {virtualItems.map((vi) => {
                  const artist = getItem(vi.index);
                  if (artist === undefined) {
                    return (
                      <div
                        key={vi.index}
                        data-index={vi.index}
                        ref={virtualizer.measureElement}
                        className="absolute left-0 w-full"
                        style={{ top: vi.start }}
                      >
                        <PlaceholderArtistRow
                          lite={getLite(vi.index)}
                          artistArt={artistArt}
                          height={collapsedRowHeight}
                        />
                      </div>
                    );
                  }

                  const artistId = String(artist.id);
                  const isExpanded = expandedArtists.has(artistId);
                  const isClosing = closingArtists.has(artistId);
                  const monitored = resolveArtistMonitored(artist);

                  return (
                    <div
                      key={getOutlineArtistKey(artist)}
                      data-index={vi.index}
                      ref={virtualizer.measureElement}
                      role="listitem"
                      className="absolute left-0 w-full"
                      style={{ top: vi.start }}
                    >
                      {isExpanded ? (
                        <ExpandedArtistHeroMobile
                          artist={artist}
                          owned={owned}
                          artistArt={artistArt}
                          phoneDetails={effectivePhoneDetails}
                          closing={isClosing}
                          scrollElement={scrollEl}
                          isAdmin={isAdmin}
                          lidarrMode={lidarrMode}
                          canBulkEdit={canBulkEdit}
                          selecting={selecting}
                          selected={isArtistSelected(artistId)}
                          selectionBusy={isArtistSelectionBusy(artistId)}
                          monitored={monitored}
                          inProgress={isArtistActive(artist.id)}
                          onOpenArtist={onOpenArtist}
                          onCollapse={collapseArtist}
                          onToggleArtistSelection={(id) => void handleToggleArtistSelection(id)}
                          onToggleArtistMonitored={handleArtistToggle}
                          onArtistChanged={handleArtistChanged}
                          onArtistExcluded={handleArtistExcluded}
                          onRenameArtist={onRenameArtist}
                          onRetagArtist={onRetagArtist}
                          onToast={onToast}
                        >
                          <ArtistAlbumsBlockMobile
                            artist={artist}
                            owned={owned}
                            albumArt={albumArt}
                            phoneDetails={effectivePhoneDetails}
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
                            expandedAlbums={expandedAlbums}
                            onToggleAlbum={toggleAlbum}
                            onOpenAlbum={onOpenAlbum}
                            onImportAlbum={onImportAlbum}
                            onRenameAlbum={onRenameAlbum}
                            onRetagAlbum={onRetagAlbum}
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
                        </ExpandedArtistHeroMobile>
                      ) : (
                        <CollapsedArtistRowMobile
                          artist={artist}
                          owned={owned}
                          artistArt={artistArt}
                          phoneDetails={effectivePhoneDetails}
                          isAdmin={isAdmin}
                          lidarrMode={lidarrMode}
                          canBulkEdit={canBulkEdit}
                          selecting={selecting}
                          selected={isArtistSelected(artistId)}
                          selectionBusy={isArtistSelectionBusy(artistId)}
                          monitored={monitored}
                          inProgress={isArtistActive(artist.id)}
                          onToggleArtist={toggleArtist}
                          onOpenArtist={onOpenArtist}
                          onToggleArtistSelection={(id) => void handleToggleArtistSelection(id)}
                          onToggleArtistMonitored={handleArtistToggle}
                          onArtistChanged={handleArtistChanged}
                          onArtistExcluded={handleArtistExcluded}
                          onRenameArtist={onRenameArtist}
                          onRetagArtist={onRetagArtist}
                          onToast={onToast}
                        />
                      )}
                    </div>
                  );
                })}
              </div>
            )}

            {isSearchMode && searchCapped && (
              <div className="px-3 py-2 text-xs font-mono text-neutral-500 border-t border-[#1c1c1c]">
                Showing the first 1,000 matching songs. Type more to narrow it down.
              </div>
            )}
            {footer}
          </div>
          {error !== null && hasRows && <ListErrorBar error={error} onRetry={retry} />}
        </div>
        {!isSearchMode && (
          <aside className={overlayRail ? 'absolute right-px inset-y-px z-20' : 'shrink-0 self-stretch'}>
            <ScrubberRail groups={index.groups} pending={index.pending} ariaLabel="Jump to artist" />
          </aside>
        )}
      </div>
    </ListViewportContext.Provider>
  );
};
