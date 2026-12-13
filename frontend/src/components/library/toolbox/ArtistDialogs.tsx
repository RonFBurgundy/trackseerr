import React, { useState } from 'react';
import type { ArtistItem } from '@/types/models';
import { ConfirmDialog } from '@/components/ui';
import { errorMessage } from '@/services/apiClient';
import { deleteExclusion } from '@/services/exclusionsService';
import { ExcludeConfirm } from '../ExcludeConfirm';
import type { ArtistToolboxHost } from './hosts';
import type { UseToolboxReturn } from './useToolbox';

export interface ArtistDialogsProps {
  artist: ArtistItem;
  host: ArtistToolboxHost;
  toolbox: UseToolboxReturn;
}

/** The dialogs opened by artist tools; only the open one is mounted. */
export const ArtistDialogs: React.FC<ArtistDialogsProps> = ({ artist, host, toolbox }) => {
  const { dialog, closeDialog } = toolbox;
  const { onToast, onChanged } = host;
  const [removeBusy, setRemoveBusy] = useState<boolean>(false);

  const removeExclusion = async (): Promise<void> => {
    if (!artist.exclusion_id) return;
    setRemoveBusy(true);
    try {
      await deleteExclusion(artist.exclusion_id);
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
      {dialog === 'exclude' && (
        <ExcludeConfirm
          isOpen
          scope="artist"
          name={artist.name}
          payload={{ library_artist_id: String(artist.id) }}
          onClose={closeDialog}
          onSuccess={() => {
            host.onExcluded?.(artist);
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
            Allow &ldquo;{artist.name}&rdquo; again? It stays unmonitored until you monitor it.
          </p>
        </ConfirmDialog>
      )}
    </>
  );
};
