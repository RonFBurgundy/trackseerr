import React, { useState } from 'react';
import { Pencil, Pin, Trash2 } from 'lucide-react';
import { ConfirmDialog, ListRow, SortableList, SortControls, StatusChip } from '@/components/ui';
import type { LibraryManagerMode } from '@/types/models';
import type { DelayProfile } from '@/types/delayProfiles';
import { useDelayProfiles, usePendingReleases } from '@/hooks/useDelayProfiles';
import { DelayProfileEditorModal, type DelayProfileTarget } from './DelayProfileEditorModal';
import { PendingReleasesList } from './PendingReleasesList';
import { EmptyNote, ProfileSection } from './ProfileSection';

function describe(p: DelayProfile): string {
  const d = p.delays;
  return `prefers ${p.preferred_protocol} | delay usenet ${d.usenet}m, torrent ${d.torrent}m, soulseek ${d.soulseek}m`;
}

function profileChips(p: DelayProfile): React.ReactNode {
  if (!p.is_default && p.tags.length === 0) return undefined;
  return (
    <>
      {p.is_default && <StatusChip tone="neutral">Default, last</StatusChip>}
      {p.tags.map((t) => (
        <StatusChip key={t} tone="neutral">
          {t}
        </StatusChip>
      ))}
    </>
  );
}

function profileDetails(p: DelayProfile): React.ReactNode {
  return (
    <p className="text-tiny font-mono text-neutral-400">
      {p.bypass_if_highest_quality ? 'Bypass at highest quality' : 'No quality bypass'}
      {p.bypass_if_above_score !== null ? ` | bypass above score ${p.bypass_if_above_score}` : ''}
    </p>
  );
}

export interface DelayProfilesSectionProps {
  enabled: boolean;
  libraryMode: LibraryManagerMode;
  onToast: (msg: string, tone?: 'ok' | 'error') => void;
}

/** Ordered delay profiles (first match wins; the default is pinned last) plus the queue of held-back releases. */
export const DelayProfilesSection: React.FC<DelayProfilesSectionProps> = ({ enabled, libraryMode, onToast }) => {
  const { profiles, loading, save, remove, reorder } = useDelayProfiles(enabled, onToast);
  const pending = usePendingReleases(enabled, onToast);
  const [editing, setEditing] = useState<DelayProfileTarget | null>(null);
  const [confirmDelete, setConfirmDelete] = useState<DelayProfile | null>(null);
  const movable = profiles.filter((p) => !p.is_default);
  const pinned = profiles.filter((p) => p.is_default);

  return (
    <ProfileSection
      title="Delay Profiles"
      hint="Hold a release back for a while so a better one can show up. The first matching profile applies; the default is always last."
      onAdd={() => setEditing('new')}
    >
      {loading && profiles.length === 0 ? (
        <EmptyNote>Loading delay profiles...</EmptyNote>
      ) : (
        <div className="space-y-2">
          <SortableList
            ariaLabel="Delay profiles in priority order"
            items={movable}
            getKey={(p) => String(p.id)}
            onReorder={(next) => void reorder(next.map((p) => p.id))}
            className="space-y-2"
            renderItem={(p, state) => (
              <ListRow
                as="div"
                title={p.name}
                titleText={p.name}
                subtitle={<span className="font-mono">{describe(p)}</span>}
                chips={profileChips(p)}
                details={profileDetails(p)}
                trailing={<SortControls state={state} label={p.name} />}
                primaryActionKey="edit"
                actions={[
                  { key: 'edit', label: 'Edit', icon: <Pencil className="h-3.5 w-3.5" />, onSelect: () => setEditing(p) },
                  { key: 'delete', label: 'Delete', icon: <Trash2 className="h-3.5 w-3.5" />, variant: 'danger', onSelect: () => setConfirmDelete(p) },
                ]}
              />
            )}
          />
          {pinned.map((p) => (
            <ListRow
              key={p.id}
              as="div"
              title={p.name}
              titleText={p.name}
              subtitle={<span className="font-mono">{describe(p)}</span>}
              chips={profileChips(p)}
              details={profileDetails(p)}
              trailing={
                <span className="inline-flex h-7 w-7 items-center justify-center text-neutral-600" title="Pinned last" aria-hidden="true">
                  <Pin className="h-3.5 w-3.5" />
                </span>
              }
              primaryActionKey="edit"
              actions={[
                { key: 'edit', label: 'Edit', icon: <Pencil className="h-3.5 w-3.5" />, onSelect: () => setEditing(p) },
              ]}
            />
          ))}
        </div>
      )}
      <ConfirmDialog
        isOpen={confirmDelete !== null}
        title={confirmDelete ? `Delete ${confirmDelete.name}?` : 'Delete?'}
        confirmLabel="Delete"
        onConfirm={() => {
          if (confirmDelete) void remove(confirmDelete.id);
          setConfirmDelete(null);
        }}
        onCancel={() => setConfirmDelete(null)}
      >
        This removes the delay profile from TrackSeerr.
      </ConfirmDialog>
      <PendingReleasesList manager={pending} />
      <DelayProfileEditorModal target={editing} libraryMode={libraryMode} onClose={() => setEditing(null)} onSave={save} />
    </ProfileSection>
  );
};
