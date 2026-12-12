import React from 'react';
import {
  Ban,
  BookmarkPlus,
  FileText,
  FolderInput,
  History,
  House,
  ListFilter,
  Loader2,
  Search,
  ShoppingBag,
  Tag,
  Trash2,
} from 'lucide-react';
import type { AlbumItem } from '@/types/models';
import { MonitorLed, type OverflowMenuItem } from '@/components/ui';

export type AlbumToolKey =
  | 'search'
  | 'manual-search'
  | 'history'
  | 'import'
  | 'rename'
  | 'retag'
  | 'delete'
  | 'collecting'
  | 'at-home'
  | 'where-to-buy'
  | 'exclude'
  | 'collect';

/** One entry of the shared album tool list; the album card menu and the album window both render from it. */
export interface AlbumTool {
  key: AlbumToolKey;
  label: string;
  icon: React.ReactNode;
  disabled: boolean;
  /** Why the tool is unavailable, or a short hint when it is available. */
  title?: string;
  /** Set for toggles ("Getting it myself"). */
  checked?: boolean;
  /** Removes data; rendered as a danger key / red icon. */
  destructive: boolean;
  onSelect: () => void;
}

export interface AlbumToolHandlers {
  /** Lidarr mode only. */
  onLidarrSearch: () => void;
  onManualSearch: () => void;
  onHistory: () => void;
  onImport: () => void;
  /** Left out when the host cannot open the rename tool. */
  onRename?: () => void;
  /** Left out when the host cannot open the retag tool. */
  onRetag?: () => void;
  /** Opens the existing delete-files confirm. */
  onDelete: () => void;
  onToggleCollecting: () => void;
  onAtHome: () => void;
  /** Left out where Where to buy is its own key (the album window). */
  onWhereToBuy?: () => void;
  /** Opens the existing exclude confirm. */
  onExclude: () => void;
  /** Opens the existing remove-exclusion confirm. */
  onRemoveExclusion: () => void;
  onCollect: () => void;
}

export interface UseAlbumToolsOptions {
  album: AlbumItem | null;
  isAdmin: boolean;
  lidarrMode: boolean;
  canCollect: boolean;
  /** True when the parent artist is excluded. */
  artistExcluded?: boolean;
  /** Lidarr search in flight. */
  searching?: boolean;
  handlers: AlbumToolHandlers;
}

const ICON = 'h-3.5 w-3.5';

/** The one ordered list of album tools, filtered for role and library mode. */
export function useAlbumTools({
  album,
  isAdmin,
  lidarrMode,
  canCollect,
  artistExcluded = false,
  searching = false,
  handlers,
}: UseAlbumToolsOptions): AlbumTool[] {
  const tools: AlbumTool[] = [];
  if (album === null) return tools;
  const native = isAdmin && !lidarrMode;

  if (isAdmin && lidarrMode) {
    tools.push({
      key: 'search',
      label: 'Search',
      icon: searching ? <Loader2 className={`${ICON} animate-spin`} /> : <Search className={ICON} />,
      disabled: searching,
      title: 'Ask Lidarr to search for this album',
      destructive: false,
      onSelect: handlers.onLidarrSearch,
    });
  }
  if (native) {
    tools.push({
      key: 'manual-search',
      label: 'Manual search…',
      icon: <ListFilter className={ICON} />,
      disabled: false,
      title: 'Search indexers and pick a release',
      destructive: false,
      onSelect: handlers.onManualSearch,
    });
  }
  tools.push({
    key: 'history',
    label: 'History',
    icon: <History className={ICON} />,
    disabled: false,
    title: 'See what happened to this album',
    destructive: false,
    onSelect: handlers.onHistory,
  });
  if (native) {
    tools.push({
      key: 'import',
      label: 'Import files…',
      icon: <FolderInput className={ICON} />,
      disabled: false,
      destructive: false,
      onSelect: handlers.onImport,
    });
    const { onRename, onRetag } = handlers;
    if (onRename) {
      tools.push({
        key: 'rename',
        label: 'Rename files…',
        icon: <FileText className={ICON} />,
        disabled: false,
        title: 'Rename files for this album based on naming pattern',
        destructive: false,
        onSelect: onRename,
      });
    }
    if (onRetag) {
      tools.push({
        key: 'retag',
        label: 'Retag files…',
        icon: <Tag className={ICON} />,
        disabled: false,
        title: 'Retag files for this album',
        destructive: false,
        onSelect: onRetag,
      });
    }
    const noFiles = (album.track_file_count ?? 0) === 0;
    tools.push({
      key: 'delete',
      label: 'Delete files…',
      icon: <Trash2 className={`${ICON} text-red-400`} />,
      disabled: noFiles,
      title: noFiles ? 'This album has no files to delete' : "Move this album's files to the recycle bin",
      destructive: true,
      onSelect: handlers.onDelete,
    });
    tools.push({
      key: 'collecting',
      label: 'Getting it myself',
      icon: <MonitorLed state="collecting" />,
      disabled: false,
      checked: !!album.collecting_since,
      title: 'Stop automatic downloads for this album while you buy or rip it',
      destructive: false,
      onSelect: handlers.onToggleCollecting,
    });
    tools.push({
      key: 'at-home',
      label: 'At home…',
      icon: <House className={ICON} />,
      disabled: false,
      title: 'Record the CD, vinyl or cassette you own',
      destructive: false,
      onSelect: handlers.onAtHome,
    });
  }
  if (handlers.onWhereToBuy) {
    tools.push({
      key: 'where-to-buy',
      label: 'Where to buy…',
      icon: <ShoppingBag className={ICON} />,
      disabled: false,
      destructive: false,
      onSelect: handlers.onWhereToBuy,
    });
  }
  if (native) {
    if (album.excluded) {
      const withArtist = Boolean(
        artistExcluded || (album.exclusion_reason && album.exclusion_reason.toLowerCase().startsWith('excluded artist'))
      );
      tools.push(
        withArtist
          ? {
              key: 'exclude',
              label: 'Excluded with the artist',
              icon: <Ban className={`${ICON} text-neutral-500`} />,
              disabled: true,
              title: 'Excluded with the artist (undo on artist page)',
              destructive: false,
              onSelect: () => {},
            }
          : {
              key: 'exclude',
              label: 'Remove exclusion',
              icon: <Ban className={`${ICON} text-red-400`} />,
              disabled: false,
              destructive: false,
              onSelect: handlers.onRemoveExclusion,
            }
      );
    } else {
      tools.push({
        key: 'exclude',
        label: 'Exclude album…',
        icon: <Ban className={ICON} />,
        disabled: false,
        destructive: false,
        onSelect: handlers.onExclude,
      });
    }
  }
  if (canCollect) {
    tools.push({
      key: 'collect',
      label: 'Add to Collection',
      icon: <BookmarkPlus className={`${ICON} text-[#e5a00d]`} />,
      disabled: false,
      destructive: false,
      onSelect: handlers.onCollect,
    });
  }
  return tools;
}

/** Maps tools onto overflow menu rows, in order. */
export function albumToolMenuItems(tools: readonly AlbumTool[]): OverflowMenuItem[] {
  return tools.map((tool) => ({
    key: tool.key,
    label: tool.label,
    icon: tool.icon,
    disabled: tool.disabled,
    checked: tool.checked,
    title: tool.title,
    onSelect: tool.onSelect,
  }));
}
