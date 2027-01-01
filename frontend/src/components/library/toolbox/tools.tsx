import React from 'react';
import {
  ArrowDown,
  ArrowUp,
  ArrowUpDown,
  Ban,
  BookmarkPlus,
  CheckSquare,
  Compass,
  Copy,
  Disc,
  Disc3,
  ExternalLink,
  FileText,
  FileWarning,
  Headphones,
  Flag,
  FolderInput,
  HardDrive,
  History,
  House,
  ListFilter,
  Loader2,
  RefreshCw,
  Search,
  ShoppingBag,
  Sliders,
  SlidersHorizontal,
  Tag,
  Trash2,
  User,
  UserPlus,
} from 'lucide-react';
import type { AlbumItem, ArtistItem, TrackItem } from '@/types/models';
import { MonitorLed, type OverflowMenuItem } from '@/components/ui';
import { openInMediaServer } from '@/lib';
import { refreshArtist, searchAlbum, setAlbumCollecting, toggleAlbumMonitored } from '@/services/libraryService';
import {
  type ToolboxDialogKind,
  type ToolContext,
  type ToolEntity,
  type LibraryToolbarItem,
  type ToolEnv,
  type ToolboxHostBase,
  type ToolHostMap,
  type TrackToolboxHost,
} from './hosts';

export interface ToolItemMap {
  album: AlbumItem;
  artist: ArtistItem;
  track: TrackItem;
  library: LibraryToolbarItem;
}

/** Menu sections in their fixed display order. `top` has no heading. */
export type ToolSection = 'top' | 'view' | 'add' | 'search' | 'files' | 'cleanup' | 'collect' | 'library' | 'goto';

/** Host callbacks and data a tool may need. A tool whose `needs` entry is missing from the host is left out. */
export type ToolHandlerKey =
  | 'onImport'
  | 'onRename'
  | 'onRetag'
  | 'onOpenAlbum'
  | 'onOpenArtist'
  | 'onToggleMonitored'
  | 'onSelectAlbums'
  | 'hideOutside'
  | 'onOpenMbUnlinked'
  | 'selectAction'
  | 'sortAction'
  | 'issues'
  | 'taste';

export interface ToolEnabled {
  disabled: boolean;
  /** Why the tool is unavailable. */
  reason?: string;
}

/** Per-item overrides of a tool's static label, icon and state. */
export interface ToolView {
  label?: string;
  icon?: React.ReactNode;
  /** Set for toggles ("Monitored", "Getting it myself"). */
  checked?: boolean;
  title?: string;
  /** Turns the row into a disclosure with these nested rows (store links). */
  children?: OverflowMenuItem[];
}

/** What choosing a tool does. */
export type ToolAction<E extends ToolEntity> =
  /** Nothing itself (a disclosure whose children act). */
  | { kind: 'none' }
  /** Opens a dialog the host component renders; a function picks the dialog from the item's state. */
  | { kind: 'dialog'; dialog: ToolboxDialogKind | ((item: ToolItemMap[E], host: ToolHostMap[E]) => ToolboxDialogKind) }
  /** Calls the host (opens a window the host owns). */
  | { kind: 'call'; call: (item: ToolItemMap[E], host: ToolHostMap[E]) => void }
  /** Calls the server; the menu row shows a spinner meanwhile and `failure` is the toast on error. */
  | { kind: 'run'; run: (item: ToolItemMap[E], host: ToolHostMap[E]) => Promise<void>; failure: string }
  /** Opens the collection picker for the album the item stands for. */
  | { kind: 'picker'; album: (item: ToolItemMap[E]) => AlbumItem };

export type AlbumToolId =
  | 'monitored'
  | 'search-now'
  | 'manual-search'
  | 'import'
  | 'rename'
  | 'retag'
  | 'change-edition'
  | 'delete'
  | 'collecting'
  | 'at-home'
  | 'open-album'
  | 'open-in'
  | 'history'
  | 'add-to-collection'
  | 'exclude';

export type ArtistToolId =
  | 'select-albums'
  | 'hide-outside'
  | 'rename'
  | 'retag'
  | 'where-to-buy'
  | 'open-in'
  | 'taste-more'
  | 'taste-hide'
  | 'refresh'
  | 'mb-unlinked'
  | 'exclude';

export type TrackToolId =
  | 'monitored'
  | 'manual-search'
  | 'rename-file'
  | 'retag-file'
  | 'delete-file'
  | 'history'
  | 'report'
  | 'exclude'
  | 'open-album'
  | 'open-owned-album'
  | 'open-artist'
  | 'open-in'
  | 'musicbrainz';

export type LibraryToolId =
  | 'filter'
  | 'sort-by'
  | 'owned'
  | 'select'
  | 'add-artist'
  | 'import'
  | 'scan'
  | 'rename'
  | 'retag'
  | 'mb-unlinked'
  | 'duplicates'
  | 'wrong-files';

export type ToolId = AlbumToolId | ArtistToolId | TrackToolId | LibraryToolId;

/** One entry of the registry. */
export interface ToolDef<E extends ToolEntity = ToolEntity, Id extends string = string> {
  id: Id;
  entity: E;
  section: ToolSection;
  label: string;
  icon: React.ReactNode;
  adminOnly: boolean;
  /** Only when TrackSeerr manages the library. */
  nativeOnly?: boolean;
  /** Only when Lidarr manages the library. */
  lidarrOnly?: boolean;
  /** Where the tool may appear. Omitted means everywhere. */
  contexts?: readonly ToolContext[];
  /** Removes data; shown with a red icon. */
  destructive: boolean;
  /** Also works on a selection (used by the bulk bars). */
  bulk?: boolean;
  needs?: ToolHandlerKey;
  /** Hidden unless collections exist. */
  requiresCollect?: boolean;
  /** Hidden for items the tool is meaningless on (no album to open, no recording to link). */
  isVisible?: (item: ToolItemMap[E], host: ToolHostMap[E]) => boolean;
  isEnabled?: (item: ToolItemMap[E], host: ToolHostMap[E]) => ToolEnabled;
  view?: (item: ToolItemMap[E], host: ToolHostMap[E]) => ToolView;
  act: ToolAction<E>;
}

export type AlbumToolDef = ToolDef<'album', AlbumToolId>;
export type ArtistToolDef = ToolDef<'artist', ArtistToolId>;
export type TrackToolDef = ToolDef<'track', TrackToolId>;
export type LibraryToolDef = ToolDef<'library', LibraryToolId>;

const ICON = 'h-3.5 w-3.5';

/** Section order and headings, defined once for every place a toolbox appears. */
export const TOOL_SECTIONS: ReadonlyArray<{ section: ToolSection; heading: string | null }> = [
  { section: 'top', heading: null },
  { section: 'view', heading: 'View' },
  { section: 'add', heading: 'Add' },
  { section: 'search', heading: 'Search' },
  { section: 'files', heading: 'Files' },
  { section: 'cleanup', heading: 'Clean up' },
  { section: 'collect', heading: 'Collect' },
  { section: 'library', heading: 'Library' },
  { section: 'goto', heading: 'Go to' },
];

function excludedWithArtist(album: AlbumItem, env: ToolEnv): boolean {
  return Boolean(
    env.artistExcluded || (album.exclusion_reason && album.exclusion_reason.toLowerCase().startsWith('excluded artist'))
  );
}

/** Shared by the three "Open in..." tools: where the item lives on each connected media server (loaded lazily). */
function openInVisible(host: ToolboxHostBase): boolean {
  return host.serverLinks === undefined || host.serverLinks.length > 0;
}

function openInView(host: ToolboxHostBase): ToolView {
  if (host.serverLinks === undefined) {
    return {
      children: [
        {
          key: 'open-in-loading',
          label: 'Finding it on your media servers\u2026',
          icon: <Loader2 className={`${ICON} animate-spin`} />,
          disabled: true,
          onSelect: () => {},
        },
      ],
    };
  }
  return {
    children: host.serverLinks.map((link) => ({
      key: `open-in-${link.server_id}`,
      label: `Open in ${link.server_name}`,
      icon: <ExternalLink className={`${ICON} text-[#e599cf]`} />,
      onSelect: () => {
        window.open(link.url, '_blank', 'noopener,noreferrer');
      },
    })),
  };
}

/** Every album tool, in menu order within each section. */
export const ALBUM_TOOLS: readonly AlbumToolDef[] = [
  {
    id: 'monitored',
    entity: 'album',
    act: {
      kind: 'run',
      failure: 'Failed to update monitoring',
      run: async (album, host) => {
        if (host.onToggleMonitored) {
          host.onToggleMonitored(album);
          return;
        }
        await toggleAlbumMonitored(album.id, album.monitored !== true);
        host.onChanged();
      },
    },
    section: 'top',
    label: 'Monitored',
    icon: <Sliders className={`${ICON} text-[#e5a00d]`} />,
    adminOnly: true,
    destructive: false,
    bulk: true,
    isEnabled: (album) => ({ disabled: album.excluded === true }),
    view: (album) =>
      album.excluded
        ? {
            label: 'Excluded',
            icon: <Ban className={`${ICON} text-red-400`} />,
            checked: false,
            title: `${album.exclusion_reason || 'Excluded'}. Remove the exclusion to monitor it.`,
          }
        : { checked: album.monitored === true },
  },
  {
    id: 'search-now',
    entity: 'album',
    act: {
      kind: 'run',
      failure: 'Failed to search for album',
      run: async (album, host) => {
        const res = await searchAlbum(album.id);
        host.onToast(res.message ?? (host.lidarrMode ? 'Album search queued in Lidarr' : 'Search started'));
      },
    },
    section: 'search',
    label: 'Search now',
    icon: <Search className={ICON} />,
    adminOnly: true,
    destructive: false,
    bulk: true,
    view: (_album, env) => ({
      title: env.lidarrMode ? 'Ask Lidarr to search for this album' : 'Search for the songs this album is still missing',
    }),
  },
  {
    id: 'manual-search',
    entity: 'album',
    act: { kind: 'dialog', dialog: 'manual-search' },
    section: 'search',
    label: 'Manual search…',
    icon: <ListFilter className={ICON} />,
    adminOnly: true,
    nativeOnly: true,
    destructive: false,
    view: () => ({ title: 'Search indexers and pick a release' }),
  },
  {
    id: 'import',
    entity: 'album',
    act: { kind: 'call', call: (album, host) => host.onImport?.(album) },
    section: 'files',
    label: 'Import files…',
    icon: <FolderInput className={ICON} />,
    adminOnly: true,
    nativeOnly: true,
    destructive: false,
    needs: 'onImport',
  },
  {
    id: 'rename',
    entity: 'album',
    act: { kind: 'call', call: (album, host) => host.onRename?.(album) },
    section: 'files',
    label: 'Rename files…',
    icon: <FileText className={ICON} />,
    adminOnly: true,
    nativeOnly: true,
    destructive: false,
    needs: 'onRename',
    view: () => ({ title: 'Rename files for this album based on the naming pattern' }),
  },
  {
    id: 'retag',
    entity: 'album',
    act: { kind: 'call', call: (album, host) => host.onRetag?.(album) },
    section: 'files',
    label: 'Retag files…',
    icon: <Tag className={ICON} />,
    adminOnly: true,
    nativeOnly: true,
    destructive: false,
    needs: 'onRetag',
    view: () => ({ title: 'Retag files for this album' }),
  },
  {
    id: 'change-edition',
    entity: 'album',
    act: { kind: 'dialog', dialog: 'change-edition' },
    section: 'files',
    label: 'Change edition…',
    icon: <Disc3 className={ICON} />,
    adminOnly: true,
    nativeOnly: true,
    destructive: false,
    isEnabled: (album) =>
      !album.mb_release_group_id
        ? { disabled: true, reason: 'Link this album to MusicBrainz first (Find match)' }
        : { disabled: false, reason: 'Pick which edition of this album you have' },
  },
  {
    id: 'delete',
    entity: 'album',
    act: { kind: 'dialog', dialog: 'delete' },
    section: 'files',
    label: 'Delete files…',
    icon: <Trash2 className={`${ICON} text-red-400`} />,
    adminOnly: true,
    nativeOnly: true,
    destructive: true,
    isEnabled: (album) =>
      (album.track_file_count ?? 0) === 0
        ? { disabled: true, reason: 'This album has no files to delete' }
        : { disabled: false, reason: "Move this album's files to the recycle bin" },
  },
  {
    id: 'collecting',
    entity: 'album',
    act: {
      kind: 'run',
      failure: 'Failed to update album status',
      run: async (album, host) => {
        const next = !album.collecting_since;
        const updated = await setAlbumCollecting(album.id, next);
        host.onToast(
          next
            ? 'Getting it myself: automatic downloads are off for this album'
            : 'Automatic downloads are back on for this album'
        );
        host.onChanged(updated);
      },
    },
    section: 'collect',
    label: 'Getting it myself',
    icon: <MonitorLed state="collecting" />,
    adminOnly: true,
    nativeOnly: true,
    destructive: false,
    bulk: true,
    isEnabled: (album) =>
      album.excluded === true
        ? { disabled: true, reason: `${album.exclusion_reason || 'Excluded'}. Remove the exclusion first.` }
        : { disabled: false },
    view: (album) => ({
      checked: !!album.collecting_since,
      title: 'Stop automatic downloads for this album while you buy or rip it',
    }),
  },
  {
    id: 'at-home',
    entity: 'album',
    act: { kind: 'dialog', dialog: 'at-home' },
    section: 'collect',
    label: 'At home…',
    icon: <House className={ICON} />,
    adminOnly: true,
    nativeOnly: true,
    destructive: false,
    bulk: true,
    view: () => ({ title: 'Record the CD, vinyl or cassette you own' }),
  },
  {
    id: 'open-album',
    entity: 'album',
    act: { kind: 'call', call: (album, host) => host.onOpenAlbum?.(album) },
    section: 'goto',
    label: 'Open album',
    icon: <Disc className={ICON} />,
    adminOnly: false,
    destructive: false,
    // The album window is already open.
    contexts: ['artist-page', 'tracks-tab'],
    needs: 'onOpenAlbum',
  },
  {
    id: 'history',
    entity: 'album',
    act: { kind: 'dialog', dialog: 'history' },
    section: 'library',
    label: 'History',
    icon: <History className={ICON} />,
    adminOnly: false,
    nativeOnly: true,
    destructive: false,
    view: () => ({ title: 'See what happened to this album' }),
  },
  {
    id: 'add-to-collection',
    entity: 'album',
    act: { kind: 'picker', album: (album) => album },
    section: 'library',
    label: 'Add to Collection',
    icon: <BookmarkPlus className={`${ICON} text-[#e5a00d]`} />,
    adminOnly: true,
    destructive: false,
    bulk: true,
    requiresCollect: true,
  },
  {
    id: 'exclude',
    entity: 'album',
    act: { kind: 'dialog', dialog: (album) => (album.excluded ? 'remove-exclusion' : 'exclude') },
    section: 'library',
    label: 'Exclude album…',
    icon: <Ban className={ICON} />,
    adminOnly: true,
    nativeOnly: true,
    destructive: false,
    bulk: true,
    isEnabled: (album, env) =>
      album.excluded && excludedWithArtist(album, env)
        ? { disabled: true, reason: 'Excluded with the artist (undo on artist page)' }
        : { disabled: false },
    view: (album, env) => {
      if (!album.excluded) return {};
      return excludedWithArtist(album, env)
        ? { label: 'Excluded with the artist', icon: <Ban className={`${ICON} text-neutral-500`} /> }
        : { label: 'Remove exclusion', icon: <Ban className={`${ICON} text-red-400`} /> };
    },
  },
  {
    id: 'open-in',
    entity: 'album',
    section: 'goto',
    label: 'Open in\u2026',
    icon: <ExternalLink className={ICON} />,
    adminOnly: false,
    destructive: false,
    isVisible: (_item, host) => openInVisible(host),
    view: (_item, host) => openInView(host),
    // Row menus can't expand the per-server list, so selecting the row itself opens the primary server.
    act: { kind: 'call', call: (item, host) => void openInMediaServer('album', item.id, host.onToast) },
  },
];

/** Every artist tool, in menu order within each section. */
export const ARTIST_TOOLS: readonly ArtistToolDef[] = [
  {
    id: 'select-albums',
    entity: 'artist',
    section: 'top',
    label: 'Select albums',
    icon: <CheckSquare className={ICON} />,
    adminOnly: true,
    destructive: false,
    contexts: ['artist-page'],
    needs: 'onSelectAlbums',
    act: { kind: 'call', call: (_artist, host) => host.onSelectAlbums?.() },
  },
  {
    id: 'hide-outside',
    entity: 'artist',
    section: 'top',
    label: 'Hide outside profile',
    icon: <ListFilter className={ICON} />,
    adminOnly: false,
    destructive: false,
    contexts: ['artist-page'],
    needs: 'hideOutside',
    view: (_artist, host) => ({
      checked: host.hideOutside?.active === true,
      title: 'Hide releases the metadata profile leaves out',
    }),
    act: { kind: 'call', call: (_artist, host) => host.hideOutside?.onToggle() },
  },
  {
    id: 'rename',
    entity: 'artist',
    section: 'files',
    label: 'Rename files…',
    icon: <FileText className={ICON} />,
    adminOnly: true,
    nativeOnly: true,
    destructive: false,
    needs: 'onRename',
    view: () => ({ title: "Rename this artist's files based on the naming pattern" }),
    act: { kind: 'call', call: (artist, host) => host.onRename?.(artist) },
  },
  {
    id: 'retag',
    entity: 'artist',
    section: 'files',
    label: 'Retag files…',
    icon: <Tag className={ICON} />,
    adminOnly: true,
    nativeOnly: true,
    destructive: false,
    needs: 'onRetag',
    view: () => ({ title: "Retag this artist's files" }),
    act: { kind: 'call', call: (artist, host) => host.onRetag?.(artist) },
  },
  {
    id: 'where-to-buy',
    entity: 'artist',
    section: 'collect',
    label: 'Listen & buy',
    icon: <ShoppingBag className={ICON} />,
    adminOnly: false,
    destructive: false,
    // Store links are looked up per artist, so only the artist page has them.
    contexts: ['artist-page'],
    isVisible: (_artist, host) => (host.storeLinks?.length ?? 0) > 0,
    view: (_artist, host) => ({
      children: (host.storeLinks ?? []).map((link) => ({
        key: `store-${link.store}-${link.url}`,
        label: link.label,
        icon: link.listen ? (
          <Headphones className={`${ICON} text-[#e599cf]`} />
        ) : (
          <ExternalLink className={`${ICON} text-[#e599cf]`} />
        ),
        title: link.listen ? 'Has previews' : undefined,
        onSelect: () => {
          window.open(link.url, '_blank', 'noopener,noreferrer');
        },
      })),
    }),
    act: { kind: 'none' },
  },
  {
    id: 'taste-more',
    entity: 'artist',
    section: 'library',
    label: 'More like this',
    icon: <Compass className={ICON} />,
    adminOnly: false,
    destructive: false,
    needs: 'taste',
    view: (_artist, host) => ({
      checked: host.taste?.state === 'more',
      title: 'Mark as favourite and lift similar artists in Discover',
    }),
    act: {
      kind: 'call',
      call: (_artist, host) => {
        if (host.taste?.state === 'more') host.taste.onClear();
        else host.taste?.onMore();
      },
    },
  },
  {
    id: 'taste-hide',
    entity: 'artist',
    section: 'library',
    label: 'Not for me',
    icon: <Compass className={ICON} />,
    adminOnly: false,
    destructive: false,
    needs: 'taste',
    view: (_artist, host) => ({
      checked: host.taste?.state === 'hidden',
      title: 'Lower similar artists in Discover',
    }),
    act: {
      kind: 'call',
      call: (_artist, host) => {
        if (host.taste?.state === 'hidden') host.taste.onClear();
        else host.taste?.onHide();
      },
    },
  },
  {
    id: 'refresh',
    entity: 'artist',
    section: 'library',
    label: 'Refresh discography',
    icon: <RefreshCw className={ICON} />,
    adminOnly: true,
    destructive: false,
    view: () => ({ title: 'Look for new releases from this artist' }),
    act: {
      kind: 'run',
      failure: 'Failed to refresh discography',
      run: async (artist, host) => {
        if (host.onRefreshDiscography) {
          await host.onRefreshDiscography();
          return;
        }
        await refreshArtist(artist.id);
        host.onToast('Discography refreshed');
        host.onChanged();
      },
    },
  },
  {
    id: 'mb-unlinked',
    entity: 'artist',
    section: 'library',
    label: 'Not on MusicBrainz…',
    icon: <Disc className={ICON} />,
    adminOnly: true,
    nativeOnly: true,
    destructive: false,
    needs: 'onOpenMbUnlinked',
    view: () => ({ title: 'Releases and songs that could not be matched to MusicBrainz' }),
    act: { kind: 'call', call: (artist, host) => host.onOpenMbUnlinked?.(artist) },
  },
  {
    id: 'exclude',
    entity: 'artist',
    section: 'library',
    label: 'Exclude artist…',
    icon: <Ban className={ICON} />,
    adminOnly: true,
    nativeOnly: true,
    destructive: false,
    view: (artist) =>
      artist.excluded ? { label: 'Remove exclusion', icon: <Ban className={`${ICON} text-red-400`} /> } : {},
    act: { kind: 'dialog', dialog: (artist) => (artist.excluded ? 'remove-exclusion' : 'exclude') },
  },
  {
    id: 'open-in',
    entity: 'artist',
    section: 'goto',
    label: 'Open in\u2026',
    icon: <ExternalLink className={ICON} />,
    adminOnly: false,
    destructive: false,
    isVisible: (_item, host) => openInVisible(host),
    view: (_item, host) => openInView(host),
    // Row menus can't expand the per-server list, so selecting the row itself opens the primary server.
    act: { kind: 'call', call: (item, host) => void openInMediaServer('artist', item.id, host.onToast) },
  },
];

const EXCLUDED_WITH_ARTIST = 'excluded artist';
const EXCLUDED_WITH_ALBUM = 'excluded album';

export function trackExcludedWithArtist(track: TrackItem, host: TrackToolboxHost): boolean {
  return Boolean(host.artistExcluded || track.exclusion_reason?.toLowerCase().startsWith(EXCLUDED_WITH_ARTIST));
}

export function trackExcludedWithAlbum(track: TrackItem, host: TrackToolboxHost): boolean {
  return (
    !trackExcludedWithArtist(track, host) &&
    Boolean(host.albumExcluded || track.exclusion_reason?.toLowerCase().startsWith(EXCLUDED_WITH_ALBUM))
  );
}

/** The artist a song belongs to: the tracklist's own album first, then the song record. */
export function trackArtistName(track: TrackItem, host: TrackToolboxHost): string {
  return host.parent?.artistName || track.artist_name || 'Unknown Artist';
}

/** The file tools need a file to act on. */
function songFileEnabled(track: TrackItem): ToolEnabled {
  return track.has_file || track.file ? { disabled: false } : { disabled: true, reason: 'This song has no file' };
}

/** Every song tool, in menu order within each section. */
export const TRACK_TOOLS: readonly TrackToolDef[] = [
  {
    id: 'monitored',
    entity: 'track',
    section: 'top',
    label: 'Monitored',
    icon: <Sliders className={`${ICON} text-[#e5a00d]`} />,
    adminOnly: true,
    nativeOnly: true,
    destructive: false,
    // The tracklist rows and the desktop table carry their own monitor switch.
    contexts: ['tracks-tab'],
    needs: 'onToggleMonitored',
    isVisible: (track, host) => track.excluded === true || (host.resolveMonitored?.(track) ?? track.monitored ?? null) !== null,
    isEnabled: (track) => ({ disabled: track.excluded === true }),
    view: (track, host) =>
      track.excluded
        ? {
            label: 'Excluded',
            icon: <Ban className={`${ICON} text-red-400`} />,
            checked: false,
            title: `${track.exclusion_reason || 'Excluded'}. Remove the exclusion to monitor it.`,
          }
        : { checked: (host.resolveMonitored?.(track) ?? track.monitored) === true },
    act: { kind: 'call', call: (track, host) => host.onToggleMonitored?.(track) },
  },
  {
    id: 'manual-search',
    entity: 'track',
    section: 'search',
    label: 'Manual search…',
    icon: <ListFilter className={ICON} />,
    adminOnly: true,
    nativeOnly: true,
    destructive: false,
    view: () => ({ title: 'Search indexers and pick a release' }),
    act: { kind: 'dialog', dialog: 'manual-search' },
  },
  {
    id: 'rename-file',
    entity: 'track',
    section: 'files',
    label: 'Rename file…',
    icon: <FileText className={ICON} />,
    adminOnly: true,
    nativeOnly: true,
    destructive: false,
    isEnabled: songFileEnabled,
    view: () => ({ title: 'Rename this song\'s file based on the naming pattern' }),
    act: { kind: 'dialog', dialog: 'rename-file' },
  },
  {
    id: 'retag-file',
    entity: 'track',
    section: 'files',
    label: 'Retag file…',
    icon: <Tag className={ICON} />,
    adminOnly: true,
    nativeOnly: true,
    destructive: false,
    isEnabled: songFileEnabled,
    view: () => ({ title: 'Retag this song\'s file' }),
    act: { kind: 'dialog', dialog: 'retag-file' },
  },
  {
    id: 'delete-file',
    entity: 'track',
    section: 'files',
    label: 'Delete file…',
    icon: <Trash2 className={`${ICON} text-red-400`} />,
    adminOnly: true,
    nativeOnly: true,
    destructive: true,
    isEnabled: songFileEnabled,
    view: () => ({ title: 'Move this song\'s file to the recycle bin' }),
    act: { kind: 'dialog', dialog: 'delete-file' },
  },
  {
    id: 'history',
    entity: 'track',
    section: 'library',
    label: 'History',
    icon: <History className={ICON} />,
    adminOnly: false,
    nativeOnly: true,
    destructive: false,
    view: () => ({ title: 'See what happened to this song' }),
    act: { kind: 'dialog', dialog: 'history' },
  },
  {
    id: 'report',
    entity: 'track',
    section: 'library',
    label: 'Report issue',
    icon: <Flag className={ICON} />,
    adminOnly: true,
    destructive: false,
    needs: 'issues',
    view: (track, host) =>
      host.issues?.findActive(track.title ?? '', trackArtistName(track, host)) ? { label: 'View your report' } : {},
    act: {
      kind: 'dialog',
      dialog: (track, host) =>
        host.issues?.findActive(track.title ?? '', trackArtistName(track, host)) ? 'view-report' : 'report',
    },
  },
  {
    id: 'exclude',
    entity: 'track',
    section: 'library',
    label: 'Exclude song…',
    icon: <Ban className={ICON} />,
    adminOnly: true,
    nativeOnly: true,
    destructive: false,
    isEnabled: (track, host) => {
      if (!track.excluded) return { disabled: false };
      if (trackExcludedWithArtist(track, host)) {
        return { disabled: true, reason: 'Excluded with the artist (undo on artist page)' };
      }
      if (trackExcludedWithAlbum(track, host)) {
        return { disabled: true, reason: 'Excluded with the album (undo on album)' };
      }
      return { disabled: false };
    },
    view: (track, host) => {
      if (!track.excluded) return {};
      if (trackExcludedWithArtist(track, host)) {
        return { label: 'Excluded with the artist', icon: <Ban className={`${ICON} text-neutral-500`} /> };
      }
      if (trackExcludedWithAlbum(track, host)) {
        return { label: 'Excluded with the album', icon: <Ban className={`${ICON} text-neutral-500`} /> };
      }
      return { label: 'Remove exclusion', icon: <Ban className={`${ICON} text-red-400`} /> };
    },
    act: { kind: 'dialog', dialog: (track) => (track.excluded ? 'remove-exclusion' : 'exclude') },
  },
  {
    id: 'open-album',
    entity: 'track',
    section: 'goto',
    label: 'Open album',
    icon: <Disc className={ICON} />,
    adminOnly: false,
    destructive: false,
    // A tracklist already sits inside its album.
    contexts: ['tracks-tab'],
    needs: 'onOpenAlbum',
    isVisible: (track) => Boolean(track.album_id),
    act: { kind: 'call', call: (track, host) => (track.album_id ? host.onOpenAlbum?.(track.album_id) : undefined) },
  },
  {
    id: 'open-owned-album',
    entity: 'track',
    section: 'goto',
    label: 'Open other album',
    icon: <Disc className={ICON} />,
    adminOnly: false,
    destructive: false,
    contexts: ['tracklist'],
    needs: 'onOpenAlbum',
    isVisible: (track) => Boolean(track.owned_elsewhere?.album_id),
    view: (track) => ({
      label: `Open ${track.owned_elsewhere?.album_title ?? 'album'}`,
      icon: <Disc className={ICON} />,
    }),
    act: {
      kind: 'call',
      call: (track, host) => {
        if (track.owned_elsewhere?.album_id) host.onOpenAlbum?.(track.owned_elsewhere.album_id);
      },
    },
  },
  {
    id: 'open-artist',
    entity: 'track',
    section: 'goto',
    label: 'Open artist',
    icon: <User className={ICON} />,
    adminOnly: false,
    destructive: false,
    contexts: ['tracks-tab'],
    needs: 'onOpenArtist',
    isVisible: (track) => Boolean(track.artist_id),
    act: { kind: 'call', call: (track, host) => (track.artist_id ? host.onOpenArtist?.(track.artist_id) : undefined) },
  },
  {
    id: 'musicbrainz',
    entity: 'track',
    section: 'goto',
    label: 'Open on MusicBrainz',
    icon: <ExternalLink className={ICON} />,
    adminOnly: false,
    destructive: false,
    contexts: ['tracklist'],
    isVisible: (track, host) => Boolean(track.mb_recording_id) && host.phone !== false,
    act: {
      kind: 'call',
      call: (track) => {
        window.open(`https://musicbrainz.org/recording/${track.mb_recording_id}`, '_blank', 'noopener,noreferrer');
      },
    },
  },
  {
    id: 'open-in',
    entity: 'track',
    section: 'goto',
    label: 'Open in\u2026',
    icon: <ExternalLink className={ICON} />,
    adminOnly: false,
    destructive: false,
    isVisible: (_item, host) => openInVisible(host),
    view: (_item, host) => openInView(host),
    // Row menus can't expand the per-server list, so selecting the row itself opens the primary server.
    act: { kind: 'call', call: (item, host) => void openInMediaServer('track', item.id, host.onToast) },
  },
];

/** The Library page's top toolbar. Every tool acts on the page, so the page host owns the windows they open. */
const LIBRARY_PAGED_TABS: readonly LibraryToolbarItem['tab'][] = ['artists', 'albums', 'tracks'];

export const LIBRARY_TOOLS: readonly LibraryToolDef[] = [
  {
    id: 'filter',
    entity: 'library',
    section: 'view',
    label: 'Filter…',
    icon: <SlidersHorizontal className={ICON} />,
    adminOnly: true,
    nativeOnly: true,
    destructive: false,
    contexts: ['library-toolbar'],
    isVisible: (page) => LIBRARY_PAGED_TABS.includes(page.tab),
    view: (_page, host) => ({
      label: host.activeFilterCount > 0 ? `Filter (${host.activeFilterCount})…` : 'Filter…',
    }),
    act: { kind: 'call', call: (_page, host) => host.onOpenFilters() },
  },
  {
    id: 'sort-by',
    entity: 'library',
    section: 'view',
    label: 'Sort by',
    icon: <ArrowUpDown className={ICON} />,
    adminOnly: false,
    destructive: false,
    contexts: ['library-toolbar'],
    needs: 'sortAction',
    view: (_page, host) => {
      const sort = host.sortAction;
      if (!sort) return {};
      return {
        children: [
          ...sort.options.map((opt) => ({
            key: `sort-${opt.key}`,
            label: opt.label,
            checked: sort.sortKey === opt.key,
            keepOpen: true,
            onSelect: () => {
              if (opt.key !== sort.sortKey) {
                sort.onChange(opt.key, opt.defaultDir);
              }
            },
          })),
          {
            key: 'sort-dir-asc',
            label: 'Ascending',
            icon: <ArrowUp className={ICON} />,
            checked: sort.sortDir === 'asc',
            keepOpen: true,
            onSelect: () => sort.onChange(sort.sortKey, 'asc'),
          },
          {
            key: 'sort-dir-desc',
            label: 'Descending',
            icon: <ArrowDown className={ICON} />,
            checked: sort.sortDir === 'desc',
            keepOpen: true,
            onSelect: () => sort.onChange(sort.sortKey, 'desc'),
          },
        ],
      };
    },
    act: { kind: 'none' },
  },
  {
    id: 'owned',
    entity: 'library',
    section: 'view',
    label: 'Owned only',
    icon: <HardDrive className={ICON} />,
    adminOnly: false,
    nativeOnly: true,
    destructive: false,
    contexts: ['library-toolbar'],
    isVisible: (page) => page.tab === 'albums' || page.tab === 'tracks',
    view: (_page, host) => ({ checked: host.ownedOnly }),
    act: { kind: 'call', call: (_page, host) => host.onToggleOwnedOnly() },
  },
  {
    id: 'select',
    entity: 'library',
    section: 'view',
    label: 'Select items',
    icon: <CheckSquare className={ICON} />,
    adminOnly: false,
    destructive: false,
    contexts: ['library-toolbar'],
    needs: 'selectAction',
    view: (_page, host) => ({ checked: host.selectAction?.active === true }),
    act: { kind: 'call', call: (_page, host) => host.selectAction?.toggle() },
  },
  {
    id: 'add-artist',
    entity: 'library',
    section: 'add',
    label: 'Add artist…',
    icon: <UserPlus className={ICON} />,
    adminOnly: true,
    destructive: false,
    contexts: ['library-toolbar'],
    act: { kind: 'call', call: (_page, host) => host.onAddArtist() },
  },
  {
    id: 'import',
    entity: 'library',
    section: 'add',
    label: 'Manual import…',
    icon: <FolderInput className={ICON} />,
    adminOnly: true,
    nativeOnly: true,
    destructive: false,
    contexts: ['library-toolbar'],
    act: { kind: 'call', call: (_page, host) => host.onImport() },
  },
  {
    id: 'scan',
    entity: 'library',
    section: 'add',
    label: 'Scan library',
    icon: <RefreshCw className={ICON} />,
    adminOnly: true,
    nativeOnly: true,
    destructive: false,
    contexts: ['library-toolbar'],
    view: (_page, host) =>
      host.isScanning
        ? { label: 'Cancel scan', icon: <Loader2 className="h-3.5 w-3.5 animate-spin" /> }
        : { label: 'Scan library', icon: <RefreshCw className={ICON} /> },
    act: { kind: 'call', call: (_page, host) => host.onToggleScan() },
  },
  {
    id: 'rename',
    entity: 'library',
    section: 'files',
    label: 'Rename files…',
    icon: <FileText className={ICON} />,
    adminOnly: true,
    nativeOnly: true,
    destructive: false,
    contexts: ['library-toolbar'],
    act: { kind: 'call', call: (_page, host) => host.onRename() },
  },
  {
    id: 'retag',
    entity: 'library',
    section: 'files',
    label: 'Retag files…',
    icon: <Tag className={ICON} />,
    adminOnly: true,
    nativeOnly: true,
    destructive: false,
    contexts: ['library-toolbar'],
    act: { kind: 'call', call: (_page, host) => host.onRetag() },
  },
  {
    id: 'mb-unlinked',
    entity: 'library',
    section: 'cleanup',
    label: 'Not on MusicBrainz…',
    icon: <Disc className={ICON} />,
    adminOnly: true,
    nativeOnly: true,
    destructive: false,
    contexts: ['library-toolbar'],
    act: { kind: 'call', call: (_page, host) => host.onOpenMbUnlinked() },
  },
  {
    id: 'duplicates',
    entity: 'library',
    section: 'cleanup',
    label: 'Duplicates…',
    icon: <Copy className={ICON} />,
    adminOnly: true,
    nativeOnly: true,
    destructive: false,
    contexts: ['library-toolbar'],
    view: (_page, host) => ({
      label: host.duplicateCount > 0 ? `Duplicates (${host.duplicateCount})…` : 'Duplicates…',
    }),
    act: { kind: 'call', call: (_page, host) => host.onOpenDuplicates() },
  },
  {
    id: 'wrong-files',
    entity: 'library',
    section: 'cleanup',
    label: 'Wrong files…',
    icon: <FileWarning className={ICON} />,
    adminOnly: true,
    nativeOnly: true,
    destructive: false,
    contexts: ['library-toolbar'],
    act: { kind: 'call', call: (_page, host) => host.onOpenWrongFiles() },
  },
];

/** The registry, one list per entity. */
export type ToolsByEntity = { [E in ToolEntity]: readonly ToolDef<E>[] };

export const TOOLS_BY_ENTITY: ToolsByEntity = {
  album: ALBUM_TOOLS,
  artist: ARTIST_TOOLS,
  track: TRACK_TOOLS,
  library: LIBRARY_TOOLS,
};

/** The tools of one entity. */
export function toolsFor<E extends ToolEntity>(entity: E): readonly ToolDef<E>[] {
  return TOOLS_BY_ENTITY[entity];
}

/** Host callbacks, only the presence of which matters here. */
export type ToolHandlerPresence = Readonly<Partial<Record<ToolHandlerKey, unknown>>>;

/** True when the tool applies for this viewer, library mode, place and host. */
export function isToolAvailable(
  tool: Pick<ToolDef, 'adminOnly' | 'nativeOnly' | 'lidarrOnly' | 'contexts' | 'needs' | 'requiresCollect'>,
  env: ToolEnv,
  context: ToolContext,
  handlers: ToolHandlerPresence
): boolean {
  if (tool.adminOnly && !env.isAdmin) return false;
  if (tool.nativeOnly && env.lidarrMode) return false;
  if (tool.lidarrOnly && !env.lidarrMode) return false;
  if (tool.contexts && !tool.contexts.includes(context)) return false;
  if (tool.needs && !handlers[tool.needs]) return false;
  if (tool.requiresCollect && !env.canCollect) return false;
  return true;
}
