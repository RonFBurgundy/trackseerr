import React from 'react';
import {
  Ban,
  BookmarkPlus,
  FileText,
  FolderInput,
  History,
  House,
  ListFilter,
  Search,
  ShoppingBag,
  Sliders,
  Tag,
  Trash2,
} from 'lucide-react';
import type { AlbumItem, ArtistItem, TrackItem } from '@/types/models';
import { MonitorLed } from '@/components/ui';

/** What a tool acts on. Run 1 ships the album tools; artist and track tools join this same list. */
export type ToolEntity = 'album' | 'artist' | 'track';

/** Menu sections in their fixed display order. `top` has no heading. */
export type ToolSection = 'top' | 'search' | 'files' | 'collect' | 'library' | 'goto';

/** Where a toolbox is shown. A context only filters which tools appear. */
export type ToolContext = 'artist-page' | 'library-tile' | 'album-window' | 'tracklist' | 'tracks-tab';

export interface ToolItemMap {
  album: AlbumItem;
  artist: ArtistItem;
  track: TrackItem;
}

/** The viewer and library mode a tool list is built for. */
export interface ToolEnv {
  isAdmin: boolean;
  /** True when Lidarr manages the library. */
  lidarrMode: boolean;
  /** Collections exist (native mode). */
  canCollect: boolean;
  /** True when the parent artist is excluded. */
  artistExcluded?: boolean;
}

/** Host callbacks a tool may need. A tool whose `needs` callback is missing is left out of the menu. */
export type ToolHandlerKey = 'onImport' | 'onRename' | 'onRetag' | 'onOpenAlbum';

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
}

export type AlbumToolId =
  | 'monitored'
  | 'search-now'
  | 'manual-search'
  | 'import'
  | 'rename'
  | 'retag'
  | 'delete'
  | 'collecting'
  | 'at-home'
  | 'where-to-buy'
  | 'history'
  | 'add-to-collection'
  | 'exclude';

export type ToolId = AlbumToolId;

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
  isEnabled?: (item: ToolItemMap[E], env: ToolEnv) => ToolEnabled;
  view?: (item: ToolItemMap[E], env: ToolEnv) => ToolView;
}

export type AlbumToolDef = ToolDef<'album', AlbumToolId>;

const ICON = 'h-3.5 w-3.5';

/** Section order and headings, defined once for every place a toolbox appears. */
export const TOOL_SECTIONS: ReadonlyArray<{ section: ToolSection; heading: string | null }> = [
  { section: 'top', heading: null },
  { section: 'search', heading: 'Search' },
  { section: 'files', heading: 'Files' },
  { section: 'collect', heading: 'Collect' },
  { section: 'library', heading: 'Library' },
  { section: 'goto', heading: 'Go to' },
];

function excludedWithArtist(album: AlbumItem, env: ToolEnv): boolean {
  return Boolean(
    env.artistExcluded || (album.exclusion_reason && album.exclusion_reason.toLowerCase().startsWith('excluded artist'))
  );
}

/** Every album tool, in menu order within each section. */
export const ALBUM_TOOLS: readonly AlbumToolDef[] = [
  {
    id: 'monitored',
    entity: 'album',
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
    id: 'delete',
    entity: 'album',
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
    section: 'collect',
    label: 'Getting it myself',
    icon: <MonitorLed state="collecting" />,
    adminOnly: true,
    nativeOnly: true,
    destructive: false,
    bulk: true,
    view: (album) => ({
      checked: !!album.collecting_since,
      title: 'Stop automatic downloads for this album while you buy or rip it',
    }),
  },
  {
    id: 'at-home',
    entity: 'album',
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
    id: 'where-to-buy',
    entity: 'album',
    section: 'collect',
    label: 'Where to buy…',
    icon: <ShoppingBag className={ICON} />,
    adminOnly: false,
    destructive: false,
    // The album window already carries its own pink Where to buy key.
    contexts: ['artist-page', 'library-tile'],
    needs: 'onOpenAlbum',
  },
  {
    id: 'history',
    entity: 'album',
    section: 'library',
    label: 'History',
    icon: <History className={ICON} />,
    adminOnly: false,
    destructive: false,
    view: () => ({ title: 'See what happened to this album' }),
  },
  {
    id: 'add-to-collection',
    entity: 'album',
    section: 'library',
    label: 'Add to Collection',
    icon: <BookmarkPlus className={`${ICON} text-[#e5a00d]`} />,
    adminOnly: false,
    destructive: false,
    bulk: true,
    requiresCollect: true,
  },
  {
    id: 'exclude',
    entity: 'album',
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
];

/** The registry. Artist and track tools are added to this same list. */
export const TOOLS: readonly AlbumToolDef[] = ALBUM_TOOLS;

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
