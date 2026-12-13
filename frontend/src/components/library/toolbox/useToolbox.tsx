import { useCallback, useMemo, useState } from 'react';
import { Loader2 } from 'lucide-react';
import type { AlbumItem } from '@/types/models';
import type { OverflowMenuItem } from '@/components/ui';
import { useAddToCollection, type UseAddToCollectionReturn } from '@/hooks/useAddToCollection';
import { errorMessage } from '@/services/apiClient';
import { searchAlbum, setAlbumCollecting, toggleAlbumMonitored } from '@/services/libraryService';
import { TOOLS, TOOL_SECTIONS, isToolAvailable, type AlbumToolId, type ToolContext, type ToolEnv } from './tools';

/** What the host (a card, tile, window or row) supplies. Callbacks it leaves out hide the tools that need them. */
export interface ToolboxHost extends ToolEnv {
  onToast: (msg: string, tone?: 'ok' | 'error') => void;
  /** Runs after a tool changed the item; `updated` is the fresh album when the server returned one. */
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

/** The dialog a tool opened. The collection picker has its own state. */
export type ToolboxDialogKind = 'delete' | 'history' | 'manual-search' | 'at-home' | 'exclude' | 'remove-exclusion';

export interface UseToolboxReturn {
  /** The grouped menu rows: headings plus tools, empty sections dropped. */
  items: OverflowMenuItem[];
  dialog: ToolboxDialogKind | null;
  closeDialog: () => void;
  picker: UseAddToCollectionReturn;
}

const NOOP = (): void => {};

/** A tool id, or the Remove exclusion state the Exclude tool turns into. */
type SelectedTool = AlbumToolId | 'remove-exclusion';

/**
 * The one toolbox: builds the grouped menu for an item in a context and owns the dialogs its tools open.
 * Only the album entity exists so far; artist and track tools join the same registry.
 */
export function useToolbox(
  entity: 'album',
  item: AlbumItem | null,
  context: ToolContext,
  host: ToolboxHost
): UseToolboxReturn {
  const [dialog, setDialog] = useState<ToolboxDialogKind | null>(null);
  const [busyTool, setBusyTool] = useState<AlbumToolId | null>(null);
  const { onToast, onChanged } = host;
  const picker = useAddToCollection(onToast, onChanged);
  const closeDialog = useCallback((): void => setDialog(null), []);

  const run = useCallback(
    async (id: AlbumToolId, album: AlbumItem): Promise<void> => {
      setBusyTool(id);
      try {
        if (id === 'search-now') {
          const res = await searchAlbum(album.id);
          onToast(res.message ?? (host.lidarrMode ? 'Album search queued in Lidarr' : 'Search started'));
        } else if (id === 'monitored') {
          await toggleAlbumMonitored(album.id, album.monitored !== true);
          onChanged();
        } else if (id === 'collecting') {
          const next = !album.collecting_since;
          const updated = await setAlbumCollecting(album.id, next);
          onToast(
            next
              ? 'Getting it myself: automatic downloads are off for this album'
              : 'Automatic downloads are back on for this album'
          );
          onChanged(updated);
        }
      } catch (err: unknown) {
        onToast(
          errorMessage(
            err,
            id === 'search-now'
              ? 'Failed to search for album'
              : id === 'monitored'
                ? 'Failed to update monitoring'
                : 'Failed to update album status'
          ),
          'error'
        );
      } finally {
        setBusyTool(null);
      }
    },
    [host.lidarrMode, onToast, onChanged]
  );

  const select = useCallback(
    (id: SelectedTool, album: AlbumItem): void => {
      switch (id) {
        case 'monitored':
          if (host.onToggleMonitored) host.onToggleMonitored(album);
          else void run(id, album);
          return;
        case 'search-now':
        case 'collecting':
          void run(id, album);
          return;
        case 'manual-search':
        case 'delete':
        case 'history':
        case 'at-home':
        case 'exclude':
        case 'remove-exclusion':
          setDialog(id);
          return;
        case 'import':
          host.onImport?.(album);
          return;
        case 'rename':
          host.onRename?.(album);
          return;
        case 'retag':
          host.onRetag?.(album);
          return;
        case 'where-to-buy':
          host.onOpenAlbum?.(album);
          return;
        case 'add-to-collection':
          void picker.open(album);
          return;
        default:
          return;
      }
    },
    [host, run, picker]
  );

  const items = useMemo<OverflowMenuItem[]>(() => {
    if (item === null) return [];
    const out: OverflowMenuItem[] = [];
    for (const { section, heading } of TOOL_SECTIONS) {
      const tools = TOOLS.filter(
        (t) => t.entity === entity && t.section === section && isToolAvailable(t, host, context, host)
      );
      if (tools.length === 0) continue;
      if (heading) {
        out.push({ key: `heading-${section}`, label: heading, heading: true, onSelect: NOOP });
      }
      for (const tool of tools) {
        const view = tool.view?.(item, host) ?? {};
        const enabled = tool.isEnabled?.(item, host) ?? { disabled: false };
        const busy = busyTool === tool.id;
        // An excluded album's exclusion row turns into Remove exclusion, which has its own dialog.
        const id: SelectedTool =
          tool.id === 'exclude' && item.excluded && !enabled.disabled ? 'remove-exclusion' : tool.id;
        out.push({
          key: tool.id,
          label: view.label ?? tool.label,
          icon: busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : (view.icon ?? tool.icon),
          disabled: enabled.disabled || busy,
          checked: view.checked,
          title: enabled.reason ?? view.title,
          onSelect: () => select(id, item),
        });
      }
    }
    return out;
  }, [entity, item, context, host, busyTool, select]);

  return { items, dialog, closeDialog, picker };
}
