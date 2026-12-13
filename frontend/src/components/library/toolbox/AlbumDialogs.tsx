import React, { useMemo, useState } from 'react';
import type { AlbumItem } from '@/types/models';
import { ConfirmDialog } from '@/components/ui';
import { ManualSearchModal } from '@/components/manualSearch';
import type { ManualSearchTarget } from '@/types/manualSearch';
import { errorMessage } from '@/services/apiClient';
import { deleteExclusion } from '@/services/exclusionsService';
import { AddToCollectionModal } from '../AddToCollectionModal';
import { AtHomeModal } from '../AtHomeModal';
import { ChangeEditionModal } from '../ChangeEditionModal';
import { DeleteFilesModal } from '../DeleteFilesModal';
import { ExcludeConfirm } from '../ExcludeConfirm';
import { ItemHistoryModal } from '../ItemHistoryModal';
import type { AlbumToolboxHost } from './hosts';
import type { UseToolboxReturn } from './useToolbox';

export interface AlbumDialogsProps {
  album: AlbumItem;
  host: AlbumToolboxHost;
  toolbox: UseToolboxReturn;
}

/** The dialogs opened by album tools; only the open one is mounted. */
export const AlbumDialogs: React.FC<AlbumDialogsProps> = ({ album, host, toolbox }) => {
  const { dialog, closeDialog, picker } = toolbox;
  const { onToast, onChanged } = host;
  const [removeBusy, setRemoveBusy] = useState<boolean>(false);
  const hasFiles = (album.track_file_count ?? 0) > 0;

  // The search restarts whenever the target object changes, so keep it stable across renders.
  const searchTarget = useMemo<ManualSearchTarget>(
    () => ({
      artist: album.artist_name || 'Unknown Artist',
      album: album.title,
      itemType: 'album',
      albumId: album.id,
      hasFiles,
    }),
    [album.artist_name, album.title, album.id, hasFiles]
  );

  const removeExclusion = async (): Promise<void> => {
    if (!album.exclusion_id) return;
    setRemoveBusy(true);
    try {
      await deleteExclusion(album.exclusion_id);
      onToast('Exclusion removed', 'ok');
      closeDialog();
      onChanged();
    } catch (err: unknown) {
      onToast(errorMessage(err, 'Failed to remove exclusion'), 'error');
    } finally {
      setRemoveBusy(false);
    }
  };

  return (
    <>
      {dialog === 'delete' && (
        <DeleteFilesModal
          isOpen
          albumId={album.id}
          onClose={closeDialog}
          onDeleted={() => onChanged()}
          onToast={onToast}
        />
      )}
      {dialog === 'change-edition' && (
        <ChangeEditionModal
          isOpen
          album={album}
          onClose={closeDialog}
          onApplied={() => onChanged()}
          onToast={onToast}
          onRename={
            host.onRename
              ? () => {
                  closeDialog();
                  host.onRename?.(album);
                }
              : undefined
          }
          onRetag={
            host.onRetag
              ? () => {
                  closeDialog();
                  host.onRetag?.(album);
                }
              : undefined
          }
        />
      )}
      {dialog === 'history' && (
        <ItemHistoryModal
          isOpen
          onClose={closeDialog}
          entity="album"
          entityId={String(album.id)}
          title={album.title ?? ''}
          canReject={host.isAdmin && !host.lidarrMode && hasFiles}
          onToast={onToast}
          onRejected={() => onChanged()}
        />
      )}
      {dialog === 'manual-search' && (
        <ManualSearchModal
          target={searchTarget}
          onClose={closeDialog}
          onToast={onToast}
          onGrabbed={() => onChanged()}
          onRejected={() => onChanged()}
        />
      )}
      {dialog === 'at-home' && (
        <AtHomeModal album={album} onClose={closeDialog} onSaved={(updated) => onChanged(updated)} onToast={onToast} />
      )}
      {dialog === 'exclude' && (
        <ExcludeConfirm
          isOpen
          scope="album"
          name={album.title ?? 'Album'}
          payload={{ library_album_id: String(album.id) }}
          onClose={closeDialog}
          onSuccess={() => {
            host.onExcluded?.(album);
            onChanged();
          }}
          onToast={onToast}
        />
      )}
      {dialog === 'remove-exclusion' && (
        <ConfirmDialog
          isOpen
          title="Remove exclusion?"
          confirmLabel="Remove exclusion"
          onConfirm={() => void removeExclusion()}
          onCancel={closeDialog}
          busy={removeBusy}
        >
          <p className="text-xs sm:text-sm font-mono text-neutral-300">
            Allow &ldquo;{album.title}&rdquo; again? It stays unmonitored until you monitor it.
          </p>
        </ConfirmDialog>
      )}
      {picker.album !== null && <AddToCollectionModal picker={picker} />}
    </>
  );
};
