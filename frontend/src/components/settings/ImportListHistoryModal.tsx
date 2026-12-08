import React from 'react';
import {
  CassetteLoader,
  ListRow,
  ObsidianModal,
  StatusChip,
  TabStrip,
  TapeDeckButton,
  type StatusTone,
} from '@/components/ui';
import { StatusMessage } from '@/components/ui/FormField';
import { useImportListItems, IMPORT_ITEMS_PAGE_SIZE } from '@/hooks/useImportListItems';
import { LIST_MONITOR_MODE_LABELS, type ImportList, type ImportListItemStatus } from '@/types/importLists';

export interface ImportListHistoryModalProps {
  list: ImportList | null;
  onClose: () => void;
}

const FILTERS: ReadonlyArray<{ value: ImportListItemStatus | null; label: string }> = [
  { value: null, label: 'All' },
  { value: 'applied', label: 'Applied' },
  { value: 'pending', label: 'Pending' },
  { value: 'unresolved', label: 'Unresolved' },
  { value: 'failed', label: 'Failed' },
  { value: 'skipped', label: 'Skipped' },
];

const STATUS_TONE: Readonly<Record<ImportListItemStatus, StatusTone>> = {
  applied: 'success',
  pending: 'info',
  unresolved: 'attention',
  skipped: 'off',
  failed: 'error',
};

function formatDate(iso: string | null | undefined): string | null {
  if (!iso) return null;
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleDateString();
}

export const ImportListHistoryModal: React.FC<ImportListHistoryModalProps> = ({ list, onClose }) => {
  const h = useImportListItems(list?.id ?? null);
  const from = h.total === 0 ? 0 : h.offset + 1;
  const to = Math.min(h.offset + IMPORT_ITEMS_PAGE_SIZE, h.total);

  return (
    <ObsidianModal
      isOpen={list !== null}
      onClose={onClose}
      title="Import History"
      subtitle={list?.name}
      maxWidth="sm:max-w-4xl"
      footer={
        <>
          <TapeDeckButton disabled={h.offset === 0 || h.loading} onClick={h.prev}>
            Prev
          </TapeDeckButton>
          <span className="self-center text-xs font-mono text-neutral-400">
            {from}-{to} of {h.total}
          </span>
          <TapeDeckButton disabled={to >= h.total || h.loading} onClick={h.next}>
            Next
          </TapeDeckButton>
        </>
      }
    >
      <div className="space-y-4">
        <TabStrip aria-label="Filter by status">
          {FILTERS.map((f) => (
            <TapeDeckButton
              key={f.label}
              size="sm"
              active={h.status === f.value}
              aria-current={h.status === f.value ? 'page' : undefined}
              onClick={() => h.setStatus(f.value)}
            >
              {f.label}
            </TapeDeckButton>
          ))}
        </TabStrip>

        {h.error && <StatusMessage variant="error">{h.error}</StatusMessage>}

        {h.loading && (
          <div className="flex justify-center py-8">
            <CassetteLoader size="sm" />
          </div>
        )}

        {!h.loading && !h.error && h.items.length === 0 && (
          <div className="text-center py-8 text-neutral-500 font-mono text-sm">No items.</div>
        )}

        {!h.loading && h.items.length > 0 && (
          <div className="flex flex-col gap-1">
            {h.items.map((it) => {
              const track = it.track_title?.trim() || '';
              const album = it.album_title?.trim() || '';
              const artist = it.artist_name?.trim() || '';
              const primaryTitle = track || album || artist || '-';
              const remainingNames = track
                ? [artist, album].filter(Boolean)
                : album
                  ? [artist].filter(Boolean)
                  : [];
              const appliedLabel = it.applied_level
                ? `Applied: ${LIST_MONITOR_MODE_LABELS[it.applied_level]}`
                : null;
              const seenDate = formatDate(it.last_seen_at);
              const subtitleParts = [...remainingNames, appliedLabel, seenDate].filter(
                (part): part is string => Boolean(part),
              );

              return (
                <ListRow
                  key={it.id}
                  as="div"
                  title={primaryTitle}
                  titleText={primaryTitle}
                  subtitle={subtitleParts.length > 0 ? subtitleParts.join(' · ') : undefined}
                  tone={it.status === 'skipped' ? 'dim' : 'default'}
                  chips={
                    <>
                      <StatusChip tone="neutral">{it.kind}</StatusChip>
                      <StatusChip tone={STATUS_TONE[it.status]}>{it.status}</StatusChip>
                    </>
                  }
                  details={
                    it.error ? (
                      <p className="font-mono text-xs text-status-error break-words">{it.error}</p>
                    ) : undefined
                  }
                />
              );
            })}
          </div>
        )}
      </div>
    </ObsidianModal>
  );
};
