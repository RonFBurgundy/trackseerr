import React, { useState } from 'react';
import type { AlbumItem } from '@/types/models';
import { ConfirmDialog } from '@/components/ui';
import { errorMessage } from '@/services/apiClient';
import { deleteExclusion } from '@/services/exclusionsService';
import { ExcludeConfirm } from './ExcludeConfirm';

export interface AlbumExclusionDialogsProps {
  album: AlbumItem;
  excludeOpen: boolean;
  removeOpen: boolean;
  onCloseExclude: () => void;
  onCloseRemove: () => void;
  /** Fires after the album was excluded. */
  onExcluded: () => void;
  /** Fires after the exclusion was removed. */
  onRemoved: () => void;
  onToast: (msg: string, tone?: 'ok' | 'error') => void;
}

/** Exclude and remove-exclusion confirms shared by the album card and the album window. */
export const AlbumExclusionDialogs: React.FC<AlbumExclusionDialogsProps> = ({
  album,
  excludeOpen,
  removeOpen,
  onCloseExclude,
  onCloseRemove,
  onExcluded,
  onRemoved,
  onToast,
}) => {
  const [removeBusy, setRemoveBusy] = useState<boolean>(false);
  const remove = async (): Promise<void> => {
    if (!album.exclusion_id) return;
    setRemoveBusy(true);
    try {
      await deleteExclusion(album.exclusion_id);
      onToast('Exclusion removed', 'ok');
      onCloseRemove();
      onRemoved();
    } catch (err: unknown) {
      onToast(errorMessage(err, 'Failed to remove exclusion'), 'error');
    } finally {
      setRemoveBusy(false);
    }
  };
  return (
    <>
      <ExcludeConfirm
        isOpen={excludeOpen}
        scope="album"
        name={album.title ?? 'Album'}
        payload={{ library_album_id: String(album.id) }}
        onClose={onCloseExclude}
        onSuccess={onExcluded}
        onToast={onToast}
      />
      <ConfirmDialog
        isOpen={removeOpen}
        title="Remove exclusion?"
        confirmLabel="Remove exclusion"
        onConfirm={() => void remove()}
        onCancel={onCloseRemove}
        busy={removeBusy}
      >
        <p className="text-xs sm:text-sm font-mono text-neutral-300">
          Allow &ldquo;{album.title}&rdquo; again? It stays unmonitored until you monitor it.
        </p>
      </ConfirmDialog>
    </>
  );
};
