import { useCallback, useMemo, useState } from 'react';
import { Loader2 } from 'lucide-react';
import type { OverflowMenuItem } from '@/components/ui';
import { useAddToCollection, type UseAddToCollectionReturn } from '@/hooks/useAddToCollection';
import { errorMessage } from '@/services/apiClient';
import type { ToolboxDialogKind, ToolContext, ToolEntity, ToolHostMap } from './hosts';
import { TOOL_SECTIONS, isToolAvailable, toolsFor, type ToolDef, type ToolItemMap } from './tools';

export interface UseToolboxReturn {
  /** The grouped menu rows: headings plus tools, empty sections dropped. */
  items: OverflowMenuItem[];
  dialog: ToolboxDialogKind | null;
  closeDialog: () => void;
  picker: UseAddToCollectionReturn;
}

const NOOP = (): void => {};

/**
 * The one toolbox: builds the grouped menu for an item of any entity in a context and owns the dialog its tools open.
 * The registry (`tools.tsx`) says what each tool is and does; this hook only filters and runs them.
 */
export function useToolbox<E extends ToolEntity>(
  entity: E,
  item: ToolItemMap[E] | null,
  context: ToolContext,
  host: ToolHostMap[E]
): UseToolboxReturn {
  const [dialog, setDialog] = useState<ToolboxDialogKind | null>(null);
  const [busyTool, setBusyTool] = useState<string | null>(null);
  const { onToast, onChanged } = host;
  const picker = useAddToCollection(onToast, onChanged);
  const closeDialog = useCallback((): void => setDialog(null), []);

  const select = useCallback(
    (tool: ToolDef<E>, target: ToolItemMap[E]): void => {
      const act = tool.act;
      switch (act.kind) {
        case 'none':
          return;
        case 'call':
          act.call(target, host);
          return;
        case 'dialog':
          setDialog(typeof act.dialog === 'function' ? act.dialog(target, host) : act.dialog);
          return;
        case 'picker':
          void picker.open(act.album(target));
          return;
        case 'run': {
          const { run, failure } = act;
          setBusyTool(tool.id);
          void run(target, host)
            .catch((err: unknown) => onToast(errorMessage(err, failure), 'error'))
            .finally(() => setBusyTool(null));
          return;
        }
      }
    },
    [host, picker, onToast]
  );

  const items = useMemo<OverflowMenuItem[]>(() => {
    if (item === null) return [];
    const tools = toolsFor(entity);
    const out: OverflowMenuItem[] = [];
    for (const { section, heading } of TOOL_SECTIONS) {
      const inSection = tools.filter(
        (t) =>
          t.section === section && isToolAvailable(t, host, context, host) && (t.isVisible?.(item, host) ?? true)
      );
      if (inSection.length === 0) continue;
      if (heading) {
        out.push({ key: `heading-${section}`, label: heading, heading: true, onSelect: NOOP });
      }
      for (const tool of inSection) {
        const view = tool.view?.(item, host) ?? {};
        const enabled = tool.isEnabled?.(item, host) ?? { disabled: false };
        const busy = busyTool === tool.id;
        out.push({
          key: tool.id,
          label: view.label ?? tool.label,
          icon: busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : (view.icon ?? tool.icon),
          disabled: enabled.disabled || busy,
          checked: view.checked,
          title: enabled.reason ?? view.title,
          children: view.children,
          onSelect: () => select(tool, item),
        });
      }
    }
    return out;
  }, [entity, item, context, host, busyTool, select]);

  return { items, dialog, closeDialog, picker };
}
