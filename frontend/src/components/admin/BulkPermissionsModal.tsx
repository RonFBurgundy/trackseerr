import React, { useState } from 'react';
import { Loader2 } from 'lucide-react';
import { ObsidianModal, StatusMessage, TapeDeckButton } from '@/components/ui';
import type { AdminUser } from '@/types/account';
import type { Schema } from '@/types/apiSchema';
import { errorMessage } from '@/services/apiClient';
import { PermissionSwitches } from './PermissionSwitches';

export interface BulkPermissionsModalProps {
  /** The users selected when the modal was opened (a snapshot, so clearing the selection keeps the names). */
  users: AdminUser[];
  onClose: () => void;
  onApply: (ids: string[], add: number, remove: number) => Promise<Schema<'BulkPermissionsResult'>>;
  /** Runs once the change has been saved, so the panel can clear its selection. */
  onSaved: () => void;
}

/** Adds and removes permission bits on several users at once. */
export const BulkPermissionsModal: React.FC<BulkPermissionsModalProps> = ({
  users,
  onClose,
  onApply,
  onSaved,
}) => {
  const [add, setAdd] = useState<number>(0);
  const [remove, setRemove] = useState<number>(0);
  const [isBusy, setIsBusy] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<Schema<'BulkPermissionsResult'> | null>(null);

  // A bit switched on in one list is switched off in the other.
  const changeAdd = (next: number): void => {
    setAdd(next);
    setRemove((r) => r & ~next);
  };
  const changeRemove = (next: number): void => {
    setRemove(next);
    setAdd((a) => a & ~next);
  };

  const nameOf = (id: string): string => users.find((u) => u.id === id)?.username ?? id;

  const save = async (): Promise<void> => {
    setIsBusy(true);
    setError(null);
    try {
      setResult(
        await onApply(
          users.map((u) => u.id),
          add,
          remove
        )
      );
      onSaved();
    } catch (err: unknown) {
      setError(errorMessage(err, 'Could not update permissions'));
    } finally {
      setIsBusy(false);
    }
  };

  return (
    <ObsidianModal
      isOpen
      onClose={onClose}
      title="Edit permissions"
      subtitle={`${users.length} ${users.length === 1 ? 'user' : 'users'} selected`}
      maxWidth="sm:max-w-3xl"
      footer={
        result ? (
          <TapeDeckButton variant="amber" onClick={onClose}>
            Done
          </TapeDeckButton>
        ) : (
          <>
            <TapeDeckButton type="button" onClick={onClose}>
              Cancel
            </TapeDeckButton>
            <TapeDeckButton
              type="button"
              variant="amber"
              disabled={(add === 0 && remove === 0) || isBusy}
              icon={isBusy ? <Loader2 className="h-4 w-4 animate-spin" /> : undefined}
              onClick={() => void save()}
            >
              Save
            </TapeDeckButton>
          </>
        )
      }
    >
      {result ? (
        <div className="space-y-3 text-xs font-mono">
          <p className="text-neutral-300">
            Updated {result.updated.length} · Unchanged {result.unchanged.length} · Failed{' '}
            {result.failed.length}
          </p>
          {result.failed.length > 0 && (
            <ul className="space-y-1">
              {result.failed.map((f) => (
                <li key={f.id}>
                  <StatusMessage variant="error">
                    {nameOf(f.id)}: {f.detail}
                  </StatusMessage>
                </li>
              ))}
            </ul>
          )}
        </div>
      ) : (
        <div className="space-y-4">
          <section className="space-y-2">
            <h3 className="text-xs uppercase font-mono tracking-wider text-[var(--text-secondary)]">Add</h3>
            <PermissionSwitches idPrefix="bulk-perm-add" value={add} onChange={changeAdd} />
          </section>
          <section className="space-y-2">
            <h3 className="text-xs uppercase font-mono tracking-wider text-[var(--text-secondary)]">Remove</h3>
            <PermissionSwitches idPrefix="bulk-perm-remove" value={remove} onChange={changeRemove} />
          </section>
          {error && <StatusMessage variant="error">{error}</StatusMessage>}
        </div>
      )}
    </ObsidianModal>
  );
};
