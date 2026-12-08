import React, { useState } from 'react';
import { Pencil, Trash2 } from 'lucide-react';
import { ConfirmDialog, ListRow, StatusChip, TactileSwitch, isRegexTerm } from '@/components/ui';
import type { IndexerItem, LibraryManagerMode } from '@/types/models';
import type { QualityProfile } from '@/types/qualityProfiles';
import { SEEDED_RELEASE_PROFILE_NAME, type ReleaseProfile } from '@/types/releaseProfiles';
import { useReleaseProfiles } from '@/hooks/useReleaseProfiles';
import { EmptyNote, ProfileSection } from './ProfileSection';
import { ReleaseProfileEditorModal, type ReleaseProfileTarget } from './ReleaseProfileEditorModal';

export interface ReleaseProfilesSectionProps {
  enabled: boolean;
  libraryMode: LibraryManagerMode;
  indexers: readonly IndexerItem[];
  qualityProfiles: readonly QualityProfile[];
  onToast: (msg: string, tone?: 'ok' | 'error') => void;
}

const Terms: React.FC<{ label: string; terms: readonly string[] }> = ({ label, terms }) =>
  terms.length === 0 ? null : (
    <p className="break-words text-tiny font-mono text-neutral-400">
      <span className="text-neutral-500">{label}: </span>
      {terms.map((t, i) => (
        <span key={t} className={isRegexTerm(t) ? 'text-[var(--accent-amber)]' : ''}>
          {i > 0 ? ', ' : ''}
          {t}
        </span>
      ))}
    </p>
  );

/** Term-based release profiles: required / ignored terms with optional indexer and quality-profile scope. */
export const ReleaseProfilesSection: React.FC<ReleaseProfilesSectionProps> = ({ enabled, libraryMode, indexers, qualityProfiles, onToast }) => {
  const { profiles, loading, save, remove, toggleEnabled } = useReleaseProfiles(enabled, onToast);
  const [editing, setEditing] = useState<ReleaseProfileTarget | null>(null);
  const [confirmDelete, setConfirmDelete] = useState<ReleaseProfile | null>(null);

  return (
    <ProfileSection
      title="Release Profiles"
      hint="Reject or require releases by words or /regex/ before they are scored."
      onAdd={() => setEditing('new')}
    >
      {loading && profiles.length === 0 ? (
        <EmptyNote>Loading release profiles...</EmptyNote>
      ) : profiles.length === 0 ? (
        <EmptyNote>No release profiles defined.</EmptyNote>
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
          {profiles.map((p) => (
            <ListRow
              key={p.id}
              as="div"
              title={p.name}
              titleText={p.name}
              tone={p.enabled ? 'default' : 'dim'}
              subtitle={
                <span className="font-mono">
                  {p.indexer_ids.length === 0 ? 'All indexers' : `${p.indexer_ids.length} indexer(s)`} |{' '}
                  {p.quality_profile_ids.length === 0 ? 'all quality profiles' : `${p.quality_profile_ids.length} quality profile(s)`}
                </span>
              }
              chips={
                p.name === SEEDED_RELEASE_PROFILE_NAME || !p.enabled ? (
                  <>
                    {p.name === SEEDED_RELEASE_PROFILE_NAME && <StatusChip tone="neutral">Suggested default</StatusChip>}
                    {!p.enabled && <StatusChip tone="off">Disabled</StatusChip>}
                  </>
                ) : undefined
              }
              details={
                p.required.length > 0 || p.ignored.length > 0 ? (
                  <div className="space-y-1">
                    <Terms label="Must contain" terms={p.required} />
                    <Terms label="Must not contain" terms={p.ignored} />
                  </div>
                ) : undefined
              }
              trailing={<TactileSwitch ariaLabel={`Enable ${p.name}`} checked={p.enabled} onChange={(v) => void toggleEnabled(p, v)} />}
              primaryActionKey="edit"
              actions={[
                { key: 'edit', label: 'Edit', icon: <Pencil className="h-3.5 w-3.5" />, onSelect: () => setEditing(p) },
                { key: 'delete', label: 'Delete', icon: <Trash2 className="h-3.5 w-3.5" />, variant: 'danger', onSelect: () => setConfirmDelete(p) },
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
        This removes the release profile from TrackSeerr.
      </ConfirmDialog>
      <ReleaseProfileEditorModal
        target={editing}
        libraryMode={libraryMode}
        indexers={indexers}
        qualityProfiles={qualityProfiles}
        onClose={() => setEditing(null)}
        onSave={save}
      />
    </ProfileSection>
  );
};
