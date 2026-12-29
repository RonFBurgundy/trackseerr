import React, { useCallback, useState } from 'react';
import { Plus, RefreshCw, Pencil, History, Trash2 } from 'lucide-react';
import { PageActionsPortal } from '@/components/layout';
import { TapeDeckButton, TactileSwitch, CassetteLoader, ListRow, StatusChip, ConfirmDialog } from '@/components/ui';
import { useImportLists } from '@/hooks/useImportLists';
import { useImportListEditor } from '@/hooks/useImportListEditor';
import { useMonitoringDefaults } from '@/hooks/useMonitoringDefaults';
import { useQualityProfiles } from '@/hooks/useQualityProfiles';
import type { LibraryManagerMode } from '@/types/models';
import { LIST_MONITOR_MODE_LABELS, type ImportList } from '@/types/importLists';
import { ImportListEditorModal } from './ImportListEditorModal';
import { ImportListHistoryModal } from './ImportListHistoryModal';
import { ItunesImportCard } from './ItunesImportCard';
import { formatTimestamp } from '@/lib';

export interface ImportListsPanelProps {
  libraryMode: LibraryManagerMode;
  onToast: (msg: string, tone?: 'ok' | 'error') => void;
  showAdvanced?: boolean;
  onShowAdvancedChange?: (next: boolean) => void;
}

const COUNT_LABELS: ReadonlyArray<{ key: keyof ImportList['item_counts']; label: string }> = [
  { key: 'applied', label: 'applied' },
  { key: 'pending', label: 'pending' },
  { key: 'unresolved', label: 'unresolved' },
  { key: 'failed', label: 'failed' },
  { key: 'skipped', label: 'skipped' },
];

export const ImportListsPanel: React.FC<ImportListsPanelProps> = ({
  libraryMode,
  onToast,
  showAdvanced = false,
  onShowAdvancedChange,
}) => {
  const toast = useCallback((msg: string, tone: 'ok' | 'error' = 'ok') => onToast(msg, tone), [onToast]);
  const lists = useImportLists(true, toast);
  const defaults = useMonitoringDefaults();
  const quality = useQualityProfiles(true, toast);
  const editor = useImportListEditor(lists.providers, defaults.addMonitorOption, lists.refresh, toast);
  const [historyList, setHistoryList] = useState<ImportList | null>(null);
  const [confirmDelete, setConfirmDelete] = useState<ImportList | null>(null);

  const providerLabel = (id: string): string => lists.providers.find((p) => p.provider === id)?.label ?? id;

  return (
    <div className="space-y-4">
      <PageActionsPortal>
        <div className="flex items-center justify-end gap-3">
          {onShowAdvancedChange && (
            <TactileSwitch
              checked={showAdvanced}
              onChange={onShowAdvancedChange}
              label="Show advanced"
              name="show_advanced"
            />
          )}
          <TapeDeckButton
            size="sm"
            variant="amber"
            aria-label="Add list"
            title="Add list"
            icon={<Plus className="h-3.5 w-3.5" />}
            collapseLabel
            disabled={lists.providers.length === 0}
            onClick={editor.openNew}
          >
            Add List
          </TapeDeckButton>
        </div>
      </PageActionsPortal>
      <div className="text-xs font-mono text-neutral-400">
        Pull artists, albums and tracks from external services on a schedule.
      </div>

      {lists.loading && (
        <div className="flex justify-center py-12">
          <CassetteLoader size="md" />
        </div>
      )}

      {!lists.loading && lists.lists.length === 0 && (
        <div className="text-center py-12 text-neutral-500 font-mono text-sm">No import lists configured.</div>
      )}

      <div className="grid grid-cols-1 gap-2 content-start">
        {lists.lists.map((l) => (
          <ListRow
            key={l.id}
            as="div"
            title={l.name}
            titleText={l.name}
            subtitle={
              <>
                Mode: {LIST_MONITOR_MODE_LABELS[l.monitor_mode]} ·{' '}
                {l.last_synced_at ? `Last sync: ${formatTimestamp(l.last_synced_at)}` : 'Never synced'}
              </>
            }
            tone={l.enabled ? 'default' : 'dim'}
            chips={
              <>
                <StatusChip tone="neutral">{providerLabel(l.provider)}</StatusChip>
                {l.last_status && (
                  <StatusChip tone={l.last_status === 'ok' ? 'success' : 'error'}>
                    {l.last_status.toUpperCase()}
                  </StatusChip>
                )}
                {!l.enabled && <StatusChip tone="off">Disabled</StatusChip>}
              </>
            }
            trailing={
              <TactileSwitch
                checked={l.enabled}
                onChange={(v) => void lists.setEnabled(l, v)}
                title={l.enabled ? 'Disable list' : 'Enable list'}
                ariaLabel={`Enable import list ${l.name}`}
              />
            }
            details={
              <div className="space-y-1 text-tiny font-mono">
                {l.last_status === 'error' && l.last_error && (
                  <div className="text-status-error break-words" role="alert">
                    {l.last_error}
                  </div>
                )}
                <div className="flex flex-wrap gap-x-3 gap-y-0.5 text-neutral-400">
                  {COUNT_LABELS.map((c) => (
                    <span key={c.key}>
                      {l.item_counts[c.key]} {c.label}
                    </span>
                  ))}
                </div>
              </div>
            }
            primaryActionKey="edit"
            actions={[
              {
                key: 'sync',
                label: 'Sync now',
                disabled: lists.syncingIds.has(l.id),
                icon: <RefreshCw className={`h-3.5 w-3.5 ${lists.syncingIds.has(l.id) ? 'animate-spin' : ''}`} />,
                onSelect: () => void lists.syncNow(l.id),
              },
              {
                key: 'edit',
                label: 'Edit',
                icon: <Pencil className="h-3.5 w-3.5" />,
                onSelect: () => editor.openEdit(l),
              },
              {
                key: 'history',
                label: 'History',
                icon: <History className="h-3.5 w-3.5" />,
                onSelect: () => setHistoryList(l),
              },
              {
                key: 'delete',
                label: 'Delete',
                variant: 'danger',
                icon: <Trash2 className="h-3.5 w-3.5" />,
                onSelect: () => setConfirmDelete(l),
              },
            ]}
          />
        ))}
      </div>

      <ConfirmDialog
        isOpen={confirmDelete !== null}
        title={confirmDelete ? `Delete ${confirmDelete.name}?` : 'Delete?'}
        confirmLabel="Delete"
        onConfirm={() => {
          if (confirmDelete) void lists.remove(confirmDelete.id);
          setConfirmDelete(null);
        }}
        onCancel={() => setConfirmDelete(null)}
      >
        This removes the import list from TrackSeerr.
      </ConfirmDialog>

      <ItunesImportCard />

      <ImportListEditorModal
        editor={editor}
        providers={lists.providers}
        profiles={quality.profiles}
        libraryMode={libraryMode}
        showAdvanced={showAdvanced}
        onShowAdvancedChange={onShowAdvancedChange}
      />
      <ImportListHistoryModal list={historyList} onClose={() => setHistoryList(null)} />
    </div>
  );
};
