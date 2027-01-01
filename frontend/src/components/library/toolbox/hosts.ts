import type { AlbumItem, ArtistItem, ServerLink, StoreLinkItem, TrackItem } from '@/types/models';
import type { UseIssuesReturn } from '@/hooks/useIssues';
import type { LibrarySortAction } from '../LibraryToolbarPortal';

/** What a tool acts on. */
export type ToolEntity = 'album' | 'artist' | 'track' | 'library';

/** Where a toolbox is shown. A context only filters which tools appear. */
export type ToolContext = 'artist-page' | 'album-window' | 'tracklist' | 'tracks-tab' | 'library-toolbar';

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

/** Callbacks every host supplies. */
export interface ToolboxHostBase extends ToolEnv {
  onToast: (msg: string, tone?: 'ok' | 'error') => void;
  /** Runs after a tool changed the item. */
  onChanged: () => void;
  /** Where the item lives on each media server. useToolbox fills these in once the menu is first opened. */
  serverLinks?: readonly ServerLink[];
  serverLinksLoading?: boolean;
}

/** What a place that shows albums (a card, tile or window) supplies. Callbacks it leaves out hide the tools that need them. */
export interface AlbumToolboxHost extends ToolboxHostBase {
  /** `updated` is the fresh album when the server returned one. */
  onChanged: (updated?: AlbumItem) => void;
  /** Opens the album window (Listen & buy). */
  onOpenAlbum?: (album: AlbumItem) => void;
  /** Opens Manual Import for the album. */
  onImport?: (album: AlbumItem) => void;
  /** Opens Batch Rename for the album. */
  onRename?: (album: AlbumItem) => void;
  /** Opens Bulk Retag for the album. */
  onRetag?: (album: AlbumItem) => void;
  /** Replaces the default monitor toggle (the artist page updates its list in place). */
  onToggleMonitored?: (album: AlbumItem) => void;
  /** Runs after the album was excluded, before `onChanged`. */
  onExcluded?: (album: AlbumItem) => void;
}

/** What a place that shows artists (the artist page) supplies. */
export interface ArtistToolboxHost extends ToolboxHostBase {
  /** Enters album selection (artist page). */
  onSelectAlbums?: () => void;
  /** Present only when some albums fall outside the metadata profile (artist page). */
  hideOutside?: { active: boolean; onToggle: () => void };
  /** Replaces the default discography refresh (the artist page reloads its own record). */
  onRefreshDiscography?: () => Promise<void>;
  /** Opens Batch Rename for the artist. */
  onRename?: (artist: ArtistItem) => void;
  /** Opens Bulk Retag for the artist. */
  onRetag?: (artist: ArtistItem) => void;
  /** Opens the "Not on MusicBrainz" list. */
  onOpenMbUnlinked?: (artist: ArtistItem) => void;
  /** Runs after the artist was excluded, before `onChanged`. */
  onExcluded?: (artist: ArtistItem) => void;
  /** Ranked store links; the artist page loads them. */
  storeLinks?: readonly StoreLinkItem[];
  /** Per-user taste feedback for this artist (artist page). */
  taste?: { state: 'more' | 'hidden' | 'none'; onMore: () => void; onHide: () => void; onClear: () => void };
}

/** What a place that shows songs (a tracklist or the Tracks tab) supplies. */
export interface TrackToolboxHost extends ToolboxHostBase {
  /** True when the parent album itself is excluded (not the artist). */
  albumExcluded?: boolean;
  /** True on phone viewports (< 640px) where desktop trailing links are hidden. */
  phone?: boolean;
  /** The album the tracklist belongs to; fills in anything the track record lacks. */
  parent?: { albumId: string | number; albumTitle: string | null | undefined; artistName: string };
  /** Opens an album by id (Tracks tab). */
  onOpenAlbum?: (albumId: string) => void;
  /** Opens an artist by id (Tracks tab). */
  onOpenArtist?: (artistId: string) => void;
  /** Turns monitoring on or off (Tracks tab on phones; the desktop table has its own switch). */
  onToggleMonitored?: (track: TrackItem) => void;
  /** The current monitored state of a row, or null when unknown. */
  resolveMonitored?: (track: TrackItem) => boolean | null;
  /** The reader's issue list; without it the report tools are hidden. */
  issues?: UseIssuesReturn;
}

/** The Library tab the toolbar belongs to. */
export type LibraryToolbarTab = 'artists' | 'albums' | 'tracks' | 'collections';

/** The "item" of the Library toolbox: the page itself, described by its current tab. */
export interface LibraryToolbarItem {
  tab: LibraryToolbarTab;
}

/** What the Library page supplies for its top toolbar. Every tool acts on the page, so the page owns the windows. */
export interface LibraryToolboxHost extends ToolboxHostBase {
  /** Opens the add-artist window. */
  onAddArtist: () => void;
  /** Opens the "Not on MusicBrainz" list. */
  onOpenMbUnlinked: () => void;
  /** Opens the duplicates window. */
  onOpenDuplicates: () => void;
  /** How many duplicate groups were found; shown in the label. */
  duplicateCount: number;
  /** Opens the wrong-files window. */
  onOpenWrongFiles: () => void;
  /** Opens the filter sheet. */
  onOpenFilters: () => void;
  /** How many filters are on; shown in the label. */
  activeFilterCount: number;
  ownedOnly: boolean;
  onToggleOwnedOnly: () => void;
  /** Present when the open tab can select items. */
  selectAction?: { active: boolean; toggle: () => void };
  /** Present on phones when the open tab supports sorting. */
  sortAction?: LibrarySortAction;
  /** Opens Manual Import for a folder. */
  onImport: () => void;
  /** Opens Batch Rename for the whole library. */
  onRename: () => void;
  /** Opens Bulk Retag for the whole library. */
  onRetag: () => void;
  /** True while a library scan runs. */
  isScanning: boolean;
  /** Starts a scan, or cancels the running one. */
  onToggleScan: () => void;
}

export interface ToolHostMap {
  album: AlbumToolboxHost;
  artist: ArtistToolboxHost;
  track: TrackToolboxHost;
  library: LibraryToolboxHost;
}

/** The dialog a tool opened. The collection picker has its own state. */
export type ToolboxDialogKind =
  | 'delete'
  | 'change-edition'
  | 'history'
  | 'manual-search'
  | 'at-home'
  | 'exclude'
  | 'remove-exclusion'
  | 'report'
  | 'view-report'
  | 'rename-file'
  | 'retag-file'
  | 'delete-file';
