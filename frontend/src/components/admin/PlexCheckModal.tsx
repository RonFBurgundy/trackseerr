import React, { useCallback, useEffect, useState } from 'react';
import { Loader2 } from 'lucide-react';
import {
  CassetteLoader,
  ConfirmDialog,
  ListRow,
  ObsidianModal,
  SelectionCheckbox,
  StatusChip,
  StatusMessage,
  TapeDeckButton,
} from '@/components/ui';
import type { Schema } from '@/types/apiSchema';
import type { UseAdminUsersReturn } from '@/hooks/useAdminUsers';
import { plexCheckUsers } from '@/services/adminUsersService';
import { errorMessage } from '@/services/apiClient';

type MissingUser = Schema<'PlexCheckMissingUser'>;

export interface PlexCheckModalProps {
  adminHook: UseAdminUsersReturn;
  onClose: () => void;
}

function formatSeen(iso: string | null | undefined): string {
  if (!iso) return 'Never signed in';
  const d = new Date(iso);
  return `Last login ${Number.isNaN(d.getTime()) ? iso : d.toLocaleDateString()}`;
}

/** Lists Plex sign-in users who are no longer on the Plex server's account; the admin disables or deletes them. */
export const PlexCheckModal: React.FC<PlexCheckModalProps> = ({ adminHook, onClose }) => {
  const [loading, setLoading] = useState<boolean>(true);
  const [checked, setChecked] = useState<number>(0);
  const [missing, setMissing] = useState<MissingUser[]>([]);
  const [plexError, setPlexError] = useState<string | null>(null);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState<boolean>(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [confirmDelete, setConfirmDelete] = useState<boolean>(false);

  const load = useCallback(async (): Promise<void> => {
    setLoading(true);
    setActionError(null);
    try {
      const res = await plexCheckUsers();
      setChecked(res.checked);
      setMissing(res.missing);
      setPlexError(res.error ?? null);
      setSelected(new Set());
    } catch (err: unknown) {
      setPlexError(errorMessage(err, 'Could not check users against Plex'));
      setMissing([]);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const toggle = (id: string): void => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const chosen = missing.filter((u) => selected.has(u.id));

  const run = async (action: (u: MissingUser) => Promise<void>): Promise<void> => {
    setBusy(true);
    setActionError(null);
    const failures: string[] = [];
    for (const u of chosen) {
      try {
        await action(u);
      } catch (err: unknown) {
        failures.push(`${u.username}: ${errorMessage(err, 'failed')}`);
      }
    }
    await adminHook.refresh();
    await load();
    if (failures.length > 0) setActionError(failures.join(' | '));
    setBusy(false);
  };

  const disableSelected = (): Promise<void> => run((u) => adminHook.setDisabled(u.id, true));
  const deleteSelected = async (): Promise<void> => {
    setConfirmDelete(false);
    await run((u) => adminHook.remove(u.id, u.username));
  };

  const busyIcon = busy ? <Loader2 className="h-4 w-4 animate-spin" /> : undefined;

  return (
    <>
      <ObsidianModal
        isOpen
        onClose={onClose}
        title="Check against Plex"
        subtitle={
          plexError || loading
            ? undefined
            : `${missing.length} of ${checked} Plex ${checked === 1 ? 'user' : 'users'} not found on your Plex server`
        }
        maxWidth="sm:max-w-3xl"
        footer={
          <>
            <TapeDeckButton type="button" onClick={onClose}>
              Close
            </TapeDeckButton>
            {missing.length > 0 && (
              <>
                <TapeDeckButton
                  type="button"
                  disabled={chosen.length === 0 || busy}
                  icon={busyIcon}
                  onClick={() => void disableSelected()}
                >
                  Disable selected ({chosen.length})
                </TapeDeckButton>
                <TapeDeckButton
                  type="button"
                  variant="amber"
                  disabled={chosen.length === 0 || busy}
                  onClick={() => setConfirmDelete(true)}
                >
                  Delete selected ({chosen.length})
                </TapeDeckButton>
              </>
            )}
          </>
        }
      >
        <div className="space-y-3">
          {loading ? (
            <div className="flex justify-center py-10">
              <CassetteLoader size="md" />
            </div>
          ) : plexError ? (
            <StatusMessage variant="error">{plexError}</StatusMessage>
          ) : missing.length === 0 ? (
            <p className="py-6 text-center text-xs font-mono text-neutral-400">
              Everyone here is still on your Plex server.
            </p>
          ) : (
            <div className="flex flex-col gap-1">
              {missing.map((u) => (
                <ListRow
                  key={u.id}
                  as="div"
                  leading={
                    <SelectionCheckbox
                      inline
                      name={`plex-check-${u.id}`}
                      checked={selected.has(u.id)}
                      label={`Select ${u.username}`}
                      onChange={() => toggle(u.id)}
                    />
                  }
                  title={u.username}
                  titleText={u.username}
                  subtitle={formatSeen(u.last_seen_at)}
                  chips={
                    u.linked ? undefined : (
                      <StatusChip tone="attention" title="No linked media server account, so plays are not recorded">
                        Not linked
                      </StatusChip>
                    )
                  }
                />
              ))}
            </div>
          )}
          {actionError && <StatusMessage variant="error">{actionError}</StatusMessage>}
        </div>
      </ObsidianModal>
      <ConfirmDialog
        isOpen={confirmDelete}
        title="Delete selected users?"
        confirmLabel="Delete"
        busy={busy}
        onConfirm={() => void deleteSelected()}
        onCancel={() => setConfirmDelete(false)}
      >
        {chosen.length} {chosen.length === 1 ? 'user' : 'users'} and their requests, plays and playlists will be
        deleted. They cannot sign in again unless you restore them.
      </ConfirmDialog>
    </>
  );
};
