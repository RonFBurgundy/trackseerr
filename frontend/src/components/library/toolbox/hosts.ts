import type { AlbumItem, ArtistItem, StoreLinkItem, TrackItem } from '@/types/models';
import type { UseIssuesReturn } from '@/hooks/useIssues';

/** What a tool acts on. */
export type ToolEntity = 'album' | 'artist' | 'track';

/** Where a toolbox is shown. A context only filters which tools appear. */
export type ToolContext = 'artist-page' | 'library-tile' | 'album-window' | 'tracklist' | 'tracks-tab';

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
}

/** What a place that shows albums (a card, tile or window) supplies. Callbacks it leaves out hide the tools that need them. */
export interface AlbumToolboxHost extends ToolboxHostBase {
  /** `updated` is the fresh album when the server returned one. */
  onChanged: (updated?: AlbumItem) => void;
  /** Opens the album window (Where to buy). */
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

/** What a place that shows artists (the artist page or a Library tile) supplies. */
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
}

/** What a place that shows songs (a tracklist or the Tracks tab) supplies. */
export interface TrackToolboxHost extends ToolboxHostBase {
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

export interface ToolHostMap {
  album: AlbumToolboxHost;
  artist: ArtistToolboxHost;
  track: TrackToolboxHost;
}

/** The dialog a tool opened. The collection picker has its own state. */
export type ToolboxDialogKind =
  | 'delete'
  | 'history'
  | 'manual-search'
  | 'at-home'
  | 'exclude'
  | 'remove-exclusion'
  | 'report'
  | 'view-report';
