import React, { useState } from 'react';
import { Copy, Pencil, Star, Trash2 } from 'lucide-react';
import { ConfirmDialog, ListRow, StatusChip } from '@/components/ui';
import type { CustomFormat } from '@/types/customFormats';
import type { QualityDefinition } from '@/types/qualityDefinitions';
import type { QualityProfile } from '@/types/qualityProfiles';
import type { UseQualityProfilesReturn } from '@/hooks/useQualityProfiles';
import { entryLabel } from '@/hooks/useQualityProfileDraft';
import { EmptyNote, ProfileSection } from './ProfileSection';
import { QualityProfileEditorModal, type QualityProfileTarget } from './QualityProfileEditorModal';

export interface QualityProfilesSectionProps {
  manager: UseQualityProfilesReturn;
  definitions: readonly QualityDefinition[];
  formats: readonly CustomFormat[];
}

function summary(p: QualityProfile, titleOf: (q: string) => string): string {
  const allowed = p.items.filter((e) => e.allowed).map((e) => (e.type === 'group' ? e.name : titleOf(e.quality)));
  return allowed.length > 0 ? allowed.join(', ') : 'Nothing allowed';
}

export const QualityProfilesSection: React.FC<QualityProfilesSectionProps> = ({ manager, definitions, formats }) => {
  const { profiles, loading, save, copy, remove, makeDefault } = manager;
  const [editing, setEditing] = useState<QualityProfileTarget | null>(null);
  const [confirmDelete, setConfirmDelete] = useState<QualityProfile | null>(null);
  const titleOf = (quality: string): string => definitions.find((d) => d.quality === quality)?.title ?? quality;

  return (
    <ProfileSection
      title="Quality Profiles"
      hint="Which qualities are allowed, in what order of preference, and how custom formats score releases."
      addLabel="Add"
      onAdd={() => setEditing('new')}
    >
      {loading && profiles.length === 0 ? (
        <EmptyNote>Loading quality profiles...</EmptyNote>
      ) : profiles.length === 0 ? (
        <EmptyNote>No quality profiles defined yet.</EmptyNote>
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
          {profiles.map((p) => {
            const cutoffTitle = titleOf(p.cutoff);
            return (
              <ListRow
                key={p.id}
                as="div"
                title={p.name}
                titleText={p.name}
                subtitle={
                  <span className="font-mono">
                    Cutoff: {cutoffTitle} | Upgrades {p.upgrade_allowed ? 'on' : 'off'} | {p.items.filter((e) => e.allowed).length}/
                    {p.items.length} allowed
                  </span>
                }
                chips={p.is_default ? <StatusChip tone="neutral">Default</StatusChip> : undefined}
                details={
                  <p className="text-tiny font-mono text-[var(--text-muted)]" title={p.items.map(entryLabel).join(', ')}>
                    {summary(p, titleOf)}
                  </p>
                }
                primaryActionKey="edit"
                actions={[
                  { key: 'edit', label: 'Edit', icon: <Pencil className="h-3.5 w-3.5" />, onSelect: () => setEditing(p) },
                  { key: 'copy', label: 'Duplicate', icon: <Copy className="h-3.5 w-3.5" />, onSelect: () => void copy(p.id) },
                  {
                    key: 'default',
                    label: 'Make default',
                    icon: <Star className="h-3.5 w-3.5" />,
                    disabled: p.is_default,
                    onSelect: () => void makeDefault(p.id),
                  },
                  {
                    key: 'delete',
                    label: 'Delete',
                    icon: <Trash2 className="h-3.5 w-3.5" />,
                    variant: 'danger',
                    disabled: p.is_default,
                    onSelect: () => setConfirmDelete(p),
                  },
                ]}
              />
            );
          })}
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
        This removes the quality profile from TrackSeerr.
      </ConfirmDialog>
      <QualityProfileEditorModal target={editing} definitions={definitions} formats={formats} onClose={() => setEditing(null)} onSave={save} />
    </ProfileSection>
  );
};
