import React from 'react';
import { ConfirmDialog } from '@/components/ui';
import { useAlbumDeleteFiles } from '@/hooks/useAlbumDeleteFiles';

export interface AlbumDeleteFilesConfirmProps {
  isOpen: boolean;
  albumId: number | string | null;
  onClose: () => void;
  /** Fires after the files went to the recycle bin. */
  onDeleted: () => void;
  onToast: (msg: string, tone?: 'ok' | 'error') => void;
}

/** The "Delete this album's files?" confirm shared by the album card and the album window. */
export const AlbumDeleteFilesConfirm: React.FC<AlbumDeleteFilesConfirmProps> = ({
  isOpen,
  albumId,
  onClose,
  onDeleted,
  onToast,
}) => {
  const { busy, deleteFiles } = useAlbumDeleteFiles({ onToast });
  const confirm = async (): Promise<void> => {
    if (albumId === null) return;
    const ok = await deleteFiles(albumId);
    onClose();
    if (ok) onDeleted();
  };
  return (
    <ConfirmDialog
      isOpen={isOpen}
      title="Delete this album's files?"
      confirmLabel="Delete files"
      onConfirm={() => void confirm()}
      onCancel={onClose}
      busy={busy}
    >
      <p>
        The files go to the recycle bin. The album stays in your library, and if it&apos;s monitored TrackSeerr will
        look for it again. Files a download client is still seeding are kept.
      </p>
    </ConfirmDialog>
  );
};
