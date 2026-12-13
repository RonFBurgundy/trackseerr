import React, { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import {
  Ban,
  CheckSquare,
  Disc,
  ExternalLink,
  FileText,
  Globe,
  HardDrive,
  Loader2,
  Music,
  Radio,
  RefreshCw,
  Search,
  ShoppingBag,
  Shuffle,
  Tag,
  User,
} from 'lucide-react';
import type { AlbumItem, ArtistDiscographyAlbum, AudioPreviewTrack, DiscoveryItem, DiscoveryStatus, RequestItemOptions } from '@/types/models';
import type { UseIssuesReturn } from '@/hooks/useIssues';
import { MONITOR_OPTIONS } from '@/types/monitoring';
import type { MetadataProfilePreview } from '@/types/metadataProfiles';
import { useArtistDetail, type MonitorPreset } from '@/hooks/useArtistDetail';
import { useLibraryInProgressView } from '@/hooks/useLibraryInProgress';
import { useLidarrSearch } from '@/hooks/useLidarrSearch';
import { useMetadataProfileDryRun, useMetadataProfilePreview, useMetadataProfiles } from '@/hooks/useMetadataProfiles';
import { useDiscographyFilter } from '@/hooks/useDiscographyFilter';
import { useAlbumStatusFilter } from '@/hooks/useAlbumStatusFilter';
import { useBulkSelection } from '@/hooks/useBulkSelection';
import { useAlbumBulkEdit, type AlbumPhysicalChange } from '@/hooks/useAlbumBulkEdit';
import { useAlbumBulkActions } from '@/hooks/useAlbumBulkActions';
import { useStoreLinks } from '@/hooks/useStoreLinks';
import { useArtistShows } from '@/hooks/useConcerts';
import { ShowsRow } from '@/components/concerts';
import { errorMessage } from '@/services/apiClient';
import { deleteExclusion } from '@/services/exclusionsService';
import { ConfirmDialog, MachinedCard, MonitorLed, TactileSwitch, TapeDeckButton, TabStrip, CassetteLoader, OverflowMenu, deriveStatusLed, type OverflowMenuItem } from '@/components/ui';
import { DetailHeaderBar, PageFrame } from '@/components/layout';

import { ArtistAlbumCard } from './ArtistAlbumCard';
import { ItemOriginCaption } from './ItemOriginCaption';
import { ExcludeConfirm } from './ExcludeConfirm';
import { AlbumBulkBar } from './AlbumBulkBar';
import { DiscographyFilter } from './DiscographyFilter';
import { LibraryStatusControl } from './LibraryStatusControl';
import { ArtistRestOfDiscography } from './ArtistRestOfDiscography';
import { ArtistTagsRow } from './ArtistTagsRow';
import { genreNames } from './genres';

type DiscographyTab = 'studio' | 'singles_eps' | 'live' | 'remixes' | 'compilations';

interface DiscographyTabDefinition {
  id: DiscographyTab;
  full: string;
  short: string;
  icon: React.ReactNode;
}

const ALL_DISCOGRAPHY_TABS: readonly DiscographyTabDefinition[] = [
  { id: 'studio', full: 'Studio Albums', short: 'Studio', icon: <Disc className="h-3.5 w-3.5" /> },
  { id: 'singles_eps', full: 'EPs & Singles', short: 'Singles', icon: <Music className="h-3.5 w-3.5" /> },
  { id: 'live', full: 'Live Recordings', short: 'Live', icon: <Radio className="h-3.5 w-3.5" /> },
  { id: 'remixes', full: 'Remixes', short: 'Remixes', icon: <Shuffle className="h-3.5 w-3.5" /> },
  { id: 'compilations', full: 'Compilations & Box Sets', short: 'Compilations', icon: <HardDrive className="h-3.5 w-3.5" /> },
];

export interface ArtistDetailProps {
  artistId: number | string;
  isAdmin: boolean;
  canCollect: boolean;
  /** Lidarr manages the library: per-track monitoring is unavailable and Search buttons appear. */
  lidarrMode: boolean;
  onBack: () => void;
  /** Opens the album detail modal (route-driven). */
  onOpenAlbum: (album: AlbumItem) => void;
  /** Opens Manual Import scoped to an album (native mode, admin). */
  onImportAlbum: (album: AlbumItem) => void;
  /** Opens Batch Rename scoped to one album (native mode, admin). */
  onRenameAlbum?: (album: AlbumItem) => void;
  /** Opens Bulk Retag scoped to one album (native mode, admin). */
  onRetagAlbum?: (album: AlbumItem) => void;
  /** Opens Batch Rename scoped to this artist (native mode, admin). */
  onRenameFiles?: () => void;
  /** Opens Bulk Retag scoped to this artist (native mode, admin). */
  onRetagFiles?: () => void;
  /** Opens the "Not on MusicBrainz" list (admin, native mode). */
  onOpenMbUnlinked?: () => void;
  /** Called after a change that the paged lists should pick up. */
  onChanged: () => void;
  onToggleArtistMonitored: (artistId: number | string, monitored: boolean) => Promise<void>;
  onToggleAlbumMonitored: (albumId: number | string, monitored: boolean) => Promise<void>;
  onToggleTrackMonitored: (trackId: number | string, monitored: boolean) => Promise<void>;
  onToast: (msg: string, tone?: 'ok' | 'error') => void;
  /** Request flow shared with Discover, for the admin-only rest-of-discography section. */
  onRequestItem: (item: DiscoveryItem, options?: RequestItemOptions) => Promise<void>;
  onRequestDiscography: (artist: string, albums: ArtistDiscographyAlbum[]) => Promise<void>;
  onViewInDiscover: (discoveryId: string) => void;
  /** Release detail modal wiring for the rest-of-discography section. */
  onPlayTrack: (track: AudioPreviewTrack) => void;
  currentPreviewTrackId?: string;
  isPreviewPlaying: boolean;
  requestedIds: ReadonlyMap<string, DiscoveryStatus>;
  onDropOptimistic?: (ids: readonly string[]) => void;
  issuesHook: UseIssuesReturn;
}

/** 32px icon key: the page actions live inside the hero, so they stay small on every viewport. */
const ICON_KEY = '!min-h-8 !h-8 !w-8 !p-0 shrink-0';
const COMPACT_SELECT =
  "h-8 min-h-8 min-w-0 appearance-none rounded-[3px] border border-[#2a2a2a] bg-[#141414] bg-[url(\"data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='10' height='10' viewBox='0 0 24 24' fill='none' stroke='%23a3a3a3' stroke-width='3'%3E%3Cpath d='m6 9 6 6 6-6'/%3E%3C/svg%3E\")] bg-[length:10px] bg-[right_4px_center] bg-no-repeat py-0 pl-1.5 pr-4 text-xs font-mono text-neutral-300 focus:border-[#e5a00d] focus:outline-none disabled:opacity-50";

const SINGLE_TYPES = ['single', 'ep', 'singles', 'eps'];
const STUDIO_TYPES = ['album', 'studio'];

function categorize(albums: AlbumItem[]): Record<DiscographyTab, AlbumItem[]> {
  const result: Record<DiscographyTab, AlbumItem[]> = {
    studio: [],
    singles_eps: [],
    live: [],
    remixes: [],
    compilations: [],
  };

  for (const album of albums) {
    const secTypes = (album.secondary_types ?? []).map((t) => t.toLowerCase());
    if (secTypes.includes('remix') || secTypes.includes('dj-mix')) {
      result.remixes.push(album);
    } else if (secTypes.includes('live')) {
      result.live.push(album);
    } else if (secTypes.includes('compilation')) {
      result.compilations.push(album);
    } else {
      const type = (album.album_type ?? '').toLowerCase();
      if (!album.album_type || STUDIO_TYPES.includes(type)) {
        result.studio.push(album);
      } else if (SINGLE_TYPES.includes(type)) {
        result.singles_eps.push(album);
      } else if (type === 'live') {
        result.live.push(album);
      } else {
        result.compilations.push(album);
      }
    }
  }

  return result;
}

export const ArtistDetail: React.FC<ArtistDetailProps> = ({
  artistId,
  isAdmin,
  canCollect,
  lidarrMode,
  onBack,
  onOpenAlbum,
  onImportAlbum,
  onRenameAlbum,
  onRetagAlbum,
  onRenameFiles,
  onRetagFiles,
  onOpenMbUnlinked,
  onChanged,
  onToggleArtistMonitored,
  onToggleAlbumMonitored,
  onToggleTrackMonitored,
  onToast,
  onRequestItem,
  onRequestDiscography,
  onViewInDiscover,
  onPlayTrack,
  currentPreviewTrackId,
  isPreviewPlaying,
  requestedIds,
  onDropOptimistic,
  issuesHook,
}) => {
  const detail = useArtistDetail(artistId, onToast, onChanged);
  const showsTarget = useMemo(() => (isAdmin ? { artistId } : null), [isAdmin, artistId]);
  const artistShows = useArtistShows(showsTarget, onToast);
  const { artist, loading, refreshing, patchAlbumMonitored, patchArtistMonitored, patchArtistTags, reloadArtist } = detail;
  const { links: artistStoreLinks } = useStoreLinks(
    { artistMbid: artist?.mbid, artist: artist?.name },
    !!artist
  );
  const { isArtistActive, settledVersion } = useLibraryInProgressView();
  const lastSettledRef = useRef<number>(settledVersion);
  useEffect(() => {
    if (settledVersion > lastSettledRef.current) {
      lastSettledRef.current = settledVersion;
      void reloadArtist();
    }
  }, [settledVersion, reloadArtist]);
  const [excludeOpen, setExcludeOpen] = useState<boolean>(false);
  const [removeArtistConfirmOpen, setRemoveArtistConfirmOpen] = useState<boolean>(false);
  const [removeArtistBusy, setRemoveArtistBusy] = useState<boolean>(false);

  const handleRemoveArtistExclusion = async (): Promise<void> => {
    if (!artist?.exclusion_id) return;
    setRemoveArtistBusy(true);
    try {
      await deleteExclusion(artist.exclusion_id);
      onToast('Exclusion removed', 'ok');
      setRemoveArtistConfirmOpen(false);
      await reloadArtist();
    } catch (err: unknown) {
      onToast(errorMessage(err, 'Failed to remove exclusion'), 'error');
    } finally {
      setRemoveArtistBusy(false);
    }
  };
  const [tab, setTab] = useState<DiscographyTab>('studio');
  const filter = useDiscographyFilter(artistId);
  const { filterAlbums } = filter;
  const albumStatus = useAlbumStatusFilter(artistId);
  const { filterAlbums: filterAlbumsByStatus } = albumStatus;
  const categorized = useMemo(
    () => categorize(filterAlbumsByStatus(filterAlbums(artist?.albums ?? []))),
    [artist, filterAlbums, filterAlbumsByStatus]
  );
  const [hideOutside, setHideOutside] = useState<boolean>(false);
  const metadataProfiles = useMetadataProfiles(isAdmin && !lidarrMode, onToast);
  const metadataProfileId = artist?.metadata_profile_id ?? null;

  useEffect(() => {
    setHideOutside(metadataProfileId !== null);
  }, [artist?.id, metadataProfileId]);

  const dryRun = useMetadataProfileDryRun(artistId, onToast);
  const [pendingProfile, setPendingProfile] = useState<{ id: number | null; preview: MetadataProfilePreview } | null>(null);
  const [profileBusy, setProfileBusy] = useState<boolean>(false);

  const requestProfileChange = async (id: number | null): Promise<void> => {
    if (profileBusy) return;
    setProfileBusy(true);
    try {
      const preview = await dryRun(id);
      if (!preview) return;
      const w = preview.would_change;
      if (w.albums_to_monitor + w.albums_to_unmonitor + w.tracks_to_monitor + w.tracks_to_unmonitor === 0) {
        await detail.applyMetadataProfile(id, true, w);
      } else {
        setPendingProfile({ id, preview });
      }
    } finally {
      setProfileBusy(false);
    }
  };

  const resolveProfileChange = async (applyToExisting: boolean): Promise<void> => {
    if (!pendingProfile) return;
    const { id, preview } = pendingProfile;
    setProfileBusy(true);
    try {
      await detail.applyMetadataProfile(id, applyToExisting, preview.would_change);
    } finally {
      setPendingProfile(null);
      setProfileBusy(false);
    }
  };

  const pendingName =
    pendingProfile?.id == null
      ? 'no metadata profile'
      : (metadataProfiles.profiles.find((p) => p.id === pendingProfile.id)?.name ?? 'the profile');
  const pendingParts: string[] = [];
  if (pendingProfile) {
    const w = pendingProfile.preview.would_change;
    const plural = (n: number, one: string): string => `${n} ${one}${n === 1 ? '' : 's'}`;
    if (w.albums_to_monitor > 0 || w.tracks_to_monitor > 0)
      pendingParts.push(`monitor ${plural(w.albums_to_monitor, 'album')} (${plural(w.tracks_to_monitor, 'track')})`);
    if (w.albums_to_unmonitor > 0 || w.tracks_to_unmonitor > 0)
      pendingParts.push(`unmonitor ${plural(w.albums_to_unmonitor, 'album')} (${plural(w.tracks_to_unmonitor, 'track')})`);
  }

  const profilePreview = useMetadataProfilePreview(artistId, metadataProfileId, artist?.albums?.length ?? 0);
  const hasOutside = metadataProfileId !== null && (artist?.albums ?? []).some((a) => a.in_profile === false);
  const filteredCategorized = useMemo(() => {
    if (!hideOutside || !hasOutside) return categorized;
    const res: Record<DiscographyTab, AlbumItem[]> = {
      studio: categorized.studio.filter((a) => a.in_profile !== false),
      singles_eps: categorized.singles_eps.filter((a) => a.in_profile !== false),
      live: categorized.live.filter((a) => a.in_profile !== false),
      remixes: categorized.remixes.filter((a) => a.in_profile !== false),
      compilations: categorized.compilations.filter((a) => a.in_profile !== false),
    };
    return res;
  }, [categorized, hideOutside, hasOutside]);

  const albums = filteredCategorized[tab];

  // A filter that empties the open tab (or hiding outside profile) jumps to the first tab that still has matches.
  useEffect(() => {
    if (filter.searching || filteredCategorized[tab].length > 0) return;
    const next = (['studio', 'singles_eps', 'live', 'remixes', 'compilations'] as const).find(
      (id) => filteredCategorized[id].length > 0
    );
    if (next) setTab(next);
  }, [filter.searching, filteredCategorized, tab]);

  const canBulkEdit = isAdmin && !lidarrMode;
  const selection = useBulkSelection();
  const { exit: exitSelection } = selection;
  const bulk = useAlbumBulkEdit(onToast);
  const bulkActions = useAlbumBulkActions(Array.from(selection.selected), onToast, () => void reloadArtist());

  const handleBulkPhysical = async (change: AlbumPhysicalChange): Promise<boolean> => {
    const ok = await bulk.applyPhysical(Array.from(selection.selected), change);
    if (ok) void reloadArtist();
    return ok;
  };

  const handleBulkApply = async (monitored: boolean): Promise<boolean> => {
    const ids = Array.from(selection.selected);
    const ok = await bulk.apply(ids, monitored);
    if (ok) {
      const picked = new Set(ids);
      for (const a of artist?.albums ?? []) {
        if (picked.has(a.id) && !(monitored && a.excluded)) {
          patchAlbumMonitored(a.id, monitored);
        }
      }
      void reloadArtist();
    }
    return ok;
  };

  const genreList = genreNames(artist?.genres);

  const toggleAlbum = useCallback(
    async (albumId: number | string, current: boolean): Promise<void> => {
      try {
        await onToggleAlbumMonitored(albumId, !current);
        patchAlbumMonitored(albumId, !current);
        void reloadArtist();
      } catch (err: unknown) {
        onToast(errorMessage(err, 'Failed to update album monitoring'), 'error');
      }
    },
    [onToggleAlbumMonitored, patchAlbumMonitored, reloadArtist, onToast]
  );

  const toggleArtist = useCallback(
    async (val: boolean): Promise<void> => {
      try {
        await onToggleArtistMonitored(artistId, val);
        patchArtistMonitored(val);
        onChanged();
        void reloadArtist();
      } catch (err: unknown) {
        onToast(errorMessage(err, 'Failed to update artist monitoring'), 'error');
      }
    },
    [onToggleArtistMonitored, artistId, patchArtistMonitored, onChanged, reloadArtist, onToast]
  );

  const handleAlbumAdded = useCallback((): void => {
    void reloadArtist();
  }, [reloadArtist]);

  const lidarrSearch = useLidarrSearch(onToast);
  const presetId = useId();
  const metadataProfileSelectId = useId();
  const preset = (p: MonitorPreset): void => void detail.applyPreset(p);
  // Lidarr's own preset set has no existing/future; those are native-library only.
  const presetOptions = MONITOR_OPTIONS.filter(
    (o) => !lidarrMode || (o.value !== 'existing' && o.value !== 'future')
  );

  const visibleTabs = useMemo(() => {
    const withCounts = ALL_DISCOGRAPHY_TABS.filter((t) => filteredCategorized[t.id].length > 0);
    if (withCounts.length === 0) {
      return ALL_DISCOGRAPHY_TABS.filter((t) => t.id === tab);
    }
    return withCounts;
  }, [filteredCategorized, tab]);

  const artistToolItems: OverflowMenuItem[] = [];
  if (canBulkEdit && !loading && !selection.active) {
    artistToolItems.push({
      key: 'select',
      label: 'Select albums',
      icon: <CheckSquare className="h-3.5 w-3.5" />,
      onSelect: selection.enter,
    });
  }
  if (hasOutside) {
    artistToolItems.push({
      key: 'hide-outside',
      label: 'Hide outside profile',
      checked: hideOutside,
      onSelect: () => setHideOutside((v) => !v),
    });
  }
  artistToolItems.push({
    key: 'refresh',
    label: 'Refresh discography',
    icon: refreshing ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />,
    disabled: refreshing,
    onSelect: () => void detail.refreshDiscography(),
  });
  if (!lidarrMode && onRenameFiles) {
    artistToolItems.push({
      key: 'rename',
      label: 'Rename files…',
      icon: <FileText className="h-3.5 w-3.5" />,
      onSelect: onRenameFiles,
    });
  }
  if (!lidarrMode && onRetagFiles) {
    artistToolItems.push({
      key: 'retag',
      label: 'Retag files…',
      icon: <Tag className="h-3.5 w-3.5" />,
      onSelect: onRetagFiles,
    });
  }
  if (isAdmin && !lidarrMode && onOpenMbUnlinked) {
    artistToolItems.push({
      key: 'musicbrainz-unlinked',
      label: 'Not on MusicBrainz…',
      icon: <Disc className="h-3.5 w-3.5" />,
      onSelect: onOpenMbUnlinked,
    });
  }
  if (isAdmin && !lidarrMode) {
    if (artist?.excluded) {
      artistToolItems.push({
        key: 'exclude',
        label: 'Remove exclusion',
        icon: <Ban className="h-3.5 w-3.5 text-red-400" />,
        onSelect: () => setRemoveArtistConfirmOpen(true),
      });
    } else {
      artistToolItems.push({
        key: 'exclude',
        label: 'Exclude artist…',
        icon: <Ban className="h-3.5 w-3.5" />,
        onSelect: () => setExcludeOpen(true),
      });
    }
  }
  if (artistStoreLinks.length > 0) {
    artistToolItems.push({
      key: 'where-to-buy',
      label: 'Where to buy',
      icon: <ShoppingBag className="h-3.5 w-3.5" />,
      onSelect: () => {},
      children: artistStoreLinks.map((link) => ({
        key: `store-${link.store}-${link.url}`,
        label: link.label,
        icon: <ExternalLink className="h-3.5 w-3.5 text-[#e599cf]" />,
        onSelect: () => {
          window.open(link.url, '_blank', 'noopener,noreferrer');
        },
      })),
    });
  }

  return (
    <PageFrame nav={<DetailHeaderBar parentLabel="Artists" title={artist?.name} onBack={onBack} />}>
    <div className="space-y-2 sm:space-y-4">
      <MachinedCard className="relative overflow-hidden">
        {artist?.banner_url && (
          <div className="absolute inset-0 z-0 pointer-events-none">
            <img src={artist.banner_url} alt="" className="w-full h-full object-cover opacity-20 filter blur-xs" />
            <div className="absolute inset-0 bg-gradient-to-t from-[#141414] via-[#141414]/85 to-transparent" />
          </div>
        )}
        <div className="relative z-10 grid grid-cols-[7rem_minmax(0,1fr)] sm:grid-cols-[9rem_minmax(0,1fr)] gap-x-2 gap-y-2 sm:gap-x-4 sm:gap-y-0 p-2 sm:p-4">
          <div className="relative h-28 w-28 sm:h-36 sm:w-36 sm:row-span-2 rounded-[4px] bg-[#1a1a1a] border-2 border-[#e5a00d]/70 overflow-hidden flex items-center justify-center shadow-xl">
            {artist?.image_url ? (
              <img
                src={artist.image_url}
                alt={artist.name}
                className="absolute inset-0 w-full h-full object-cover"
                loading="lazy"
                decoding="async"
              />
            ) : (
              <User className="h-10 w-10 text-neutral-600" />
            )}
          </div>

          <div className="min-w-0 flex flex-col gap-1.5 sm:gap-2 sm:self-start">
            <div className="flex items-start gap-1.5 min-w-0">
              <div className="min-w-0 flex-1">
                <span className="hidden sm:block text-micro font-mono uppercase tracking-widest text-[#e5a00d]">
                  Artist Catalog
                </span>
                <h2 className="text-[length:calc(17px*var(--text-scale,1))] sm:text-3xl font-black text-white font-mono tracking-tight leading-tight line-clamp-2 sm:line-clamp-1 break-words text-left">
                  {artist?.name}
                </h2>
                {artist && <ItemOriginCaption entity="artist" entityId={artist.id} title={artist.name} />}
              </div>
              {isAdmin && (
                <div className="flex shrink-0 items-center gap-1.5">
                  {lidarrMode && (
                    <TapeDeckButton
                      size="sm"
                      className={ICON_KEY}
                      disabled={lidarrSearch.busyKey === `artist:${artistId}`}
                      onClick={() => void lidarrSearch.searchArtist(artistId)}
                      icon={
                        lidarrSearch.busyKey === `artist:${artistId}` ? (
                          <Loader2 className="h-4 w-4 animate-spin" />
                        ) : (
                          <Search className="h-4 w-4" />
                        )
                      }
                      aria-label="Search for this artist"
                      title="Ask Lidarr to search for this artist's monitored missing albums"
                    />
                  )}
                  {artistToolItems.length > 0 && (
                    <OverflowMenu label="Artist tools" className="shrink-0" items={artistToolItems} />
                  )}
                </div>
              )}
            </div>

            <div
              className="flex flex-nowrap items-center gap-1.5 overflow-x-auto snap-x snap-proximity [scrollbar-width:none] [&::-webkit-scrollbar]:hidden"
              aria-label="Genres"
            >
              {artist?.country && (
                <span className="snap-start shrink-0 inline-flex h-[22px] items-center gap-1 px-1.5 rounded-[2px] text-tiny font-mono font-bold bg-neutral-800 text-neutral-200 border border-neutral-700">
                  <Globe className="h-3 w-3 text-[#e5a00d]" />
                  {artist.country}
                </span>
              )}
              {genreList.map((g) => (
                <span
                  key={g}
                  className="snap-start shrink-0 whitespace-nowrap inline-flex h-[22px] items-center px-1.5 rounded-[2px] text-tiny font-mono bg-[#e5a00d]/10 text-[#e5a00d] border border-[#e5a00d]/30"
                >
                  {g}
                </span>
              ))}
            </div>

            {isAdmin && !lidarrMode && artist && (
              <ArtistTagsRow
                artistId={artistId}
                artistName={artist.name}
                tagIds={artist.tags ?? []}
                onSaved={patchArtistTags}
                onToast={onToast}
              />
            )}
          </div>

          {(artist?.mbid || (isAdmin && artist) || artist?.bio) && (
            <div className="col-span-2 sm:col-span-1 sm:col-start-2 min-w-0 flex flex-col gap-1.5 sm:gap-2 sm:self-end">
              <div className="flex items-center gap-1 sm:gap-2 min-w-0">
              {artist?.mbid && (
                <a
                  href={`https://musicbrainz.org/artist/${artist.mbid}`}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="relative inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-[3px] bg-[#ba478f]/20 text-[#e599cf] border border-[#ba478f]/40 hover:bg-[#ba478f]/30 transition-colors after:absolute after:-inset-1 after:content-['']"
                  title={`MusicBrainz Artist: ${artist.mbid}`}
                  aria-label="Open on MusicBrainz"
                >
                  <ExternalLink className="h-4 w-4" />
                </a>
              )}
              {isAdmin && artist && (
                <>
                  <label htmlFor={presetId} className="sr-only">
                    Apply monitor preset
                  </label>
                  <select
                    id={presetId}
                    name="monitor_preset"
                    className={`${COMPACT_SELECT} flex-[4_1_0] sm:flex-none sm:w-48`}
                    value=""
                    disabled={artist.excluded === true}
                    title={
                      artist.excluded
                        ? `${artist.exclusion_reason || 'Excluded'}. Remove the exclusion to monitor it.`
                        : undefined
                    }
                    onChange={(e) => {
                      const picked = presetOptions.find((o) => o.value === e.target.value);
                      if (picked) preset(picked.value);
                    }}
                  >
                    <option value="" disabled>
                      Monitor
                    </option>
                    {presetOptions.map((o) => (
                      <option key={o.value} value={o.value}>
                        {o.label}
                      </option>
                    ))}
                  </select>
                  {!lidarrMode && (
                    <>
                      <label htmlFor={metadataProfileSelectId} className="sr-only">
                        Metadata profile
                      </label>
                      <select
                        id={metadataProfileSelectId}
                        name="metadata_profile"
                        className={`${COMPACT_SELECT} flex-[5_1_0] sm:flex-none sm:w-44`}
                        value={metadataProfileId === null ? '' : String(metadataProfileId)}
                        disabled={profileBusy}
                        onChange={(e) => void requestProfileChange(e.target.value === '' ? null : Number(e.target.value))}
                      >
                        <option value="">No profile</option>
                        {metadataProfiles.profiles.map((p) => (
                          <option key={p.id} value={String(p.id)}>
                            {p.name}
                          </option>
                        ))}
                      </select>
                    </>
                  )}
                  <span className="inline-flex items-center gap-2 shrink-0">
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
                    <TactileSwitch
                      checked={!artist.excluded && artist.monitored === true}
                      disabled={artist.excluded === true}
                      variant={artist.excluded ? 'danger' : 'default'}
                      title={
                        artist.excluded
                          ? `${artist.exclusion_reason || 'Excluded'}. Remove the exclusion to monitor it.`
                          : undefined
                      }
                      onChange={(val) => void toggleArtist(val)}
                      label={
                        artist.excluded
                          ? 'Excluded'
                          : artist.monitored
                          ? 'Monitored'
                          : 'Unmonitored'
                      }
                      ariaLabel={
                        artist.excluded
                          ? `Excluded: ${artist.name}`
                          : `Monitor ${artist.name}`
                      }
                      className="shrink-0 max-sm:-mx-1 [&>span]:sr-only"
                    />
                  </span>
                </>
              )}
            </div>

            {artist?.bio && (
              <p className="hidden sm:block text-xs text-neutral-300 font-mono line-clamp-1 bg-black/40 px-2.5 py-1.5 rounded-[3px] border border-white/5">
                {artist.bio}
              </p>
            )}
            </div>
          )}
        </div>

        <div className="relative z-10 flex items-center justify-start gap-2 sm:gap-3 border-t border-[#1f1f1f] bg-black/30 px-2 sm:px-4 py-0.5 sm:py-1 text-tiny leading-4 whitespace-nowrap overflow-x-auto [scrollbar-width:none] [&::-webkit-scrollbar]:hidden font-mono text-neutral-400">
          <span>{artist?.albums?.length || artist?.album_count || 0} Releases</span>
          <span aria-hidden="true">&bull;</span>
          <span>{artist?.track_file_count ?? 0} Tracks in Library</span>
          {profilePreview.preview && (
            <>
              <span aria-hidden="true">&bull;</span>
              <span title="Releases outside the profile are not auto-monitored but stay in the catalog">
                {profilePreview.preview.matching} of {profilePreview.preview.total} releases in profile
              </span>
            </>
          )}
        </div>

        <div className="relative z-10 flex items-center gap-1.5 border-t border-[#1f1f1f] p-1 sm:p-1.5">
          <TabStrip className="min-w-0 flex-1">
            {visibleTabs.map((t) => (
              <TapeDeckButton key={t.id} size="sm" active={tab === t.id} onClick={() => setTab(t.id)} icon={t.icon}>
                <span className="hidden sm:inline">{t.full}</span>
                <span className="sm:hidden">{t.short}</span> ({filteredCategorized[t.id].length})
              </TapeDeckButton>
            ))}
          </TabStrip>
          <LibraryStatusControl
            tab="albums"
            value={albumStatus.status}
            onChange={albumStatus.setStatus}
            lidarrMode={lidarrMode}
            count={albumStatus.status ? Object.values(filteredCategorized).reduce((n, list) => n + list.length, 0) : null}
          />
          <DiscographyFilter value={filter.text} onChange={filter.setText} onClear={filter.clear} searching={filter.searching} />
        </div>
        {canBulkEdit && !loading && selection.active && (
          <div className="relative z-10 border-t border-[#1f1f1f] p-1.5">
            <AlbumBulkBar
              count={selection.selected.size}
              busy={bulk.busy}
              selectLabel="Select tab"
              onSelectAll={() => selection.selectKeys(albums.map((a) => a.id))}
              onClear={selection.clear}
              onDone={exitSelection}
              onApply={handleBulkApply}
              onApplyPhysical={handleBulkPhysical}
              actions={bulkActions}
            />
          </div>
        )}
      </MachinedCard>

      {!loading && (
        <ShowsRow title="On tour" shows={artistShows.items} limit={6} onToggleSaved={(show) => void artistShows.toggleSaved(show)} onToast={onToast} />
      )}

      {loading ? (
        <div className="py-20">
          <CassetteLoader size="md" />
        </div>
      ) : (
        <div className="space-y-2 sm:space-y-4">
          {albums.map((album) => (
            <ArtistAlbumCard
              key={album.id}
              album={album}
              isAdmin={isAdmin}
              canCollect={canCollect}
              lidarrMode={lidarrMode}
              artistExcluded={artist?.excluded === true}
              onOpenAlbum={onOpenAlbum}
              onImportAlbum={onImportAlbum}
              onRenameAlbum={onRenameAlbum}
              onRetagAlbum={onRetagAlbum}
              onToggleAlbumMonitored={(id, cur) => void toggleAlbum(id, cur)}
              onToggleTrackMonitored={onToggleTrackMonitored}
              onToast={onToast}
              onRefresh={() => void reloadArtist()}
              trackFilter={filter.trackFilterFor(album.id)}
              selected={
                canBulkEdit && selection.active
                  ? { checked: selection.isSelected(album.id), onToggle: () => selection.toggle(album.id) }
                  : undefined
              }
            />
          ))}
          {albums.length === 0 && (
            <div className="text-center py-12 text-neutral-500 font-mono text-sm">
              {filter.active || albumStatus.status ? 'No releases match' : 'No releases categorized under this tab.'}
            </div>
          )}
        </div>
      )}
      {isAdmin && !loading && artist && (
        <ArtistRestOfDiscography
          libraryArtistId={String(artistId)}
          onRequestItem={onRequestItem}
          onRequestDiscography={onRequestDiscography}
          onViewInDiscover={onViewInDiscover}
          onPlayTrack={onPlayTrack}
          currentPreviewTrackId={currentPreviewTrackId}
          isPreviewPlaying={isPreviewPlaying}
          requestedIds={requestedIds}
          onDropOptimistic={onDropOptimistic}
          onAlbumAdded={handleAlbumAdded}
          issuesHook={issuesHook}
          onToast={onToast}
          canCollect={!lidarrMode}
        />
      )}
      <ConfirmDialog
        isOpen={pendingProfile !== null}
        title="Apply metadata profile?"
        confirmLabel="Apply to existing"
        onConfirm={() => void resolveProfileChange(true)}
        secondaryLabel="Future releases only"
        onSecondary={() => void resolveProfileChange(false)}
        onCancel={() => setPendingProfile(null)}
        busy={profileBusy}
      >
        <p>
          Applying {pendingName} to existing releases will {pendingParts.join(' and ')}. Manual monitoring choices for
          this artist will be replaced.
        </p>
      </ConfirmDialog>
      {artist && (
        <>
          <ExcludeConfirm
            isOpen={excludeOpen}
            scope="artist"
            name={artist.name}
            payload={{ library_artist_id: String(artist.id) }}
            onClose={() => setExcludeOpen(false)}
            onSuccess={() => {
              patchArtistMonitored(false);
              onChanged();
              void reloadArtist();
            }}
            onToast={onToast}
          />
          <ConfirmDialog
            isOpen={removeArtistConfirmOpen}
            title="Remove exclusion?"
            confirmLabel="Remove exclusion"
            onConfirm={() => void handleRemoveArtistExclusion()}
            onCancel={() => setRemoveArtistConfirmOpen(false)}
            busy={removeArtistBusy}
          >
            <p className="text-xs sm:text-sm font-mono text-neutral-300">
              Allow &ldquo;{artist.name}&rdquo; again? It stays unmonitored until you monitor it.
            </p>
          </ConfirmDialog>
        </>
      )}
    </div>
    </PageFrame>
  );
};
