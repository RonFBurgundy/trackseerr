import React, { useState } from 'react';
import { Download, RefreshCw, Trash2 } from 'lucide-react';
import { ConfirmDialog, ListRow, StatusChip, TapeDeckButton } from '@/components/ui';
import type { PendingRelease } from '@/types/delayProfiles';
import type { UsePendingReleasesReturn } from '@/hooks/useDelayProfiles';
import { EmptyNote } from './ProfileSection';

function releasesIn(iso: string): string {
  const ms = Date.parse(iso) - Date.now();
  if (Number.isNaN(ms)) return 'unknown';
  if (ms <= 0) return 'due now';
  const min = Math.ceil(ms / 60000);
  return min >= 120 ? `in ${Math.round(min / 60)} h` : `in ${min} min`;
}

/** Releases currently held back by a delay profile, with drop and grab-now. */
export const PendingReleasesList: React.FC<{ manager: UsePendingReleasesReturn }> = ({ manager }) => {
  const { pending, loading, drop, grabNow, reload } = manager;
  const [confirmDelete, setConfirmDelete] = useState<PendingRelease | null>(null);
  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between gap-2">
        <h4 className="text-xs font-bold uppercase tracking-wider text-neutral-300">Pending releases ({pending.length})</h4>
        <TapeDeckButton size="sm" aria-label="Refresh pending releases" onClick={() => void reload()} disabled={loading} icon={<RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />} />
      </div>
      {pending.length === 0 ? (
        <EmptyNote>Nothing is waiting on a delay.</EmptyNote>
      ) : (
        <ul className="space-y-2">
          {pending.map((p) => (
            <ListRow
              key={p.id}
              as="li"
              title={p.title}
              titleText={p.title}
              subtitle={
                <span className="font-mono">
                  {[p.artist_name, p.protocol, p.quality, p.format_score !== null ? `score ${p.format_score}` : null]
                    .filter(Boolean)
                    .join(' | ')}
                </span>
              }
              chips={<StatusChip tone="info">Grabs {releasesIn(p.release_at)}</StatusChip>}
              details={p.reason ? <p className="text-tiny font-mono text-neutral-400">{p.reason}</p> : undefined}
              primaryActionKey="grab"
              actions={[
                { key: 'grab', label: 'Grab', icon: <Download className="h-3.5 w-3.5" />, onSelect: () => void grabNow(p.id) },
                { key: 'delete', label: 'Delete', icon: <Trash2 className="h-3.5 w-3.5" />, variant: 'danger', onSelect: () => setConfirmDelete(p) },
              ]}
            />
          ))}
        </ul>
      )}
      <ConfirmDialog
        isOpen={confirmDelete !== null}
        title={confirmDelete ? `Delete ${confirmDelete.title}?` : 'Delete?'}
        confirmLabel="Delete"
        onConfirm={() => {
          if (confirmDelete) void drop(confirmDelete.id);
          setConfirmDelete(null);
        }}
        onCancel={() => setConfirmDelete(null)}
      >
        This drops the pending release from the delay queue.
      </ConfirmDialog>
    </div>
  );
};
