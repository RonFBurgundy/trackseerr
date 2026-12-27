import React, { useEffect, useId, useMemo, useState } from 'react';
import { Loader2, Trash2 } from 'lucide-react';
import { ConfirmDialog, ListRow, ObsidianModal, SelectionCheckbox, StatusChip, TapeDeckButton } from '@/components/ui';
import { useAlbumDeleteFiles } from '@/hooks/useAlbumDeleteFiles';
import { useAlbumTracks } from '@/hooks/useAlbumTracks';
import { formatBytes } from '@/components/lists/formatters';
import type { TrackItem } from '@/types/models';
import { getQualityBadge } from './trackFormat';

export interface DeleteFilesModalProps {
  isOpen: boolean;
  albumId: number | string | null;
  /** Limit the window to this song's file (ticked at first). */
  trackId?: number | string;
  onClose: () => void;
  /** Fires after the files went to the recycle bin. */
  onDeleted: () => void;
  onToast: (msg: string, tone?: 'ok' | 'error') => void;
}

interface FileRow {
  fileId: string;
  track: TrackItem;
}

function fileName(path: string | null | undefined): string {
  if (!path) return '';
  const parts = path.split(/[\\/]/);
  return parts[parts.length - 1] ?? path;
}

function trackLabel(track: TrackItem): string {
  const disc = track.disc_number && track.disc_number > 0 ? `${track.disc_number}-` : '';
  const num = track.track_number !== null && track.track_number !== undefined ? String(track.track_number).padStart(2, '0') : '--';
  return `${disc}${num}`;
}

/** Pick which of an album's files go to the recycle bin (all ticked at first). Shared by the album card and window. */
export const DeleteFilesModal: React.FC<DeleteFilesModalProps> = ({ isOpen, albumId, trackId, onClose, onDeleted, onToast }) => {
  const { tracks, loading, error } = useAlbumTracks(isOpen ? albumId : null);
  const { busy, deleteFiles } = useAlbumDeleteFiles({ onToast });
  const [unticked, setUnticked] = useState<Set<string>>(new Set());
  const [unmonitor, setUnmonitor] = useState<boolean>(false);
  const [confirmOpen, setConfirmOpen] = useState<boolean>(false);
  const uid = useId();
  const unmonitorId = `${uid}-unmonitor`;
  const selectAllId = `${uid}-select-all`;

  useEffect(() => {
    if (!isOpen) {
      setUnticked(new Set());
      setUnmonitor(false);
      setConfirmOpen(false);
    }
  }, [isOpen]);

  const rows = useMemo<FileRow[]>(
    () =>
      tracks.flatMap((track) =>
        track.file && track.file.id && (trackId === undefined || String(track.id) === String(trackId))
          ? [{ fileId: track.file.id, track }]
          : []
      ),
    [tracks, trackId]
  );
  const selectedIds = useMemo(() => rows.map((r) => r.fileId).filter((id) => !unticked.has(id)), [rows, unticked]);
  const count = selectedIds.length;
  const allSelected = rows.length > 0 && count === rows.length;

  const toggle = (id: string): void => {
    setUnticked((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };
  const toggleAll = (): void => {
    setUnticked(allSelected ? new Set(rows.map((r) => r.fileId)) : new Set());
  };

  const confirm = async (): Promise<void> => {
    if (albumId === null) return;
    const ok = await deleteFiles(albumId, selectedIds, unmonitor);
    setConfirmOpen(false);
    if (ok) {
      onClose();
      onDeleted();
    }
  };

  const noun = count === 1 ? 'file' : 'files';
  const footer = (
    <div className="flex w-full flex-col gap-2 sm:flex-row sm:items-center sm:justify-end">
      <div className="flex items-center gap-2 text-xs text-neutral-300 sm:mr-auto">
        <SelectionCheckbox
          id={unmonitorId}
          name="delete-files-unmonitor"
          checked={unmonitor}
          onChange={() => setUnmonitor((v) => !v)}
          label="Also unmonitor these songs so they aren't downloaded again"
          inline
        />
        <label htmlFor={unmonitorId} className="cursor-pointer">
          Also unmonitor these songs so they aren&apos;t downloaded again
        </label>
      </div>
      <div className="flex items-center justify-end gap-2">
        <TapeDeckButton onClick={onClose}>Cancel</TapeDeckButton>
        <TapeDeckButton
          variant="danger"
          disabled={loading || busy || count === 0}
          onClick={() => setConfirmOpen(true)}
          icon={busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <Trash2 className="h-4 w-4" />}
        >
          {`Delete ${count} ${noun}`}
        </TapeDeckButton>
      </div>
    </div>
  );

  return (
    <>
      <ObsidianModal
        isOpen={isOpen}
        onClose={onClose}
        title="Delete files"
        subtitle="Pick the files to move to the recycle bin"
        maxWidth="sm:max-w-3xl"
        footer={footer}
      >
        <div className="h-full sm:h-auto flex flex-col min-h-0 flex-1 gap-2">
          {loading && (
            <div className="flex flex-col items-center justify-center gap-2 py-14 text-xs font-mono uppercase tracking-widest text-[var(--text-secondary)]">
              <Loader2 className="h-6 w-6 animate-spin text-[var(--accent-amber)]" />
              <span>Loading files...</span>
            </div>
          )}
          {!loading && error && <p className="py-6 text-center text-sm text-[var(--status-error)]">{error}</p>}
          {!loading && !error && rows.length === 0 && (
            <p className="py-6 text-center text-sm text-[var(--text-secondary)]">{trackId === undefined ? 'This album has no files.' : 'This song has no file.'}</p>
          )}
          {!loading && !error && rows.length > 0 && (
            <>
              <div className="shrink-0 flex items-center gap-2 py-1.5 border-b border-[#222222] text-xs font-mono">
                <SelectionCheckbox
                  id={selectAllId}
                  name="delete-files-select-all"
                  checked={allSelected}
                  onChange={toggleAll}
                  label="Select all"
                  inline
                />
                <label htmlFor={selectAllId} className="text-neutral-300 whitespace-nowrap cursor-pointer">
                  Select all
                </label>
                <span className="text-neutral-400 whitespace-nowrap">
                  <strong className="text-white">{count}</strong> of {rows.length} files selected
                </span>
              </div>
              <div className="space-y-1">
                {rows.map(({ fileId, track }) => {
                  const badge = getQualityBadge(track);
                  const name = fileName(track.file?.file_path ?? track.file?.relative_path);
                  return (
                    <ListRow
                      key={fileId}
                      as="div"
                      className="mb-1"
                      leading={
                        <SelectionCheckbox
                          name={`delete-file-${fileId}`}
                          checked={!unticked.has(fileId)}
                          onChange={() => toggle(fileId)}
                          label={`Delete ${track.title ?? name}`}
                          inline
                        />
                      }
                      title={`${trackLabel(track)}  ${track.title ?? name}`}
                      titleText={track.title ?? name}
                      subtitle={name}
                      chips={
                        <>
                          <StatusChip tone={badge.tone} title={badge.title}>
                            {badge.label}
                          </StatusChip>
                          <StatusChip tone="neutral">{formatBytes(track.file?.size_bytes)}</StatusChip>
                        </>
                      }
                    />
                  );
                })}
              </div>
            </>
          )}
        </div>
      </ObsidianModal>
      <ConfirmDialog
        isOpen={confirmOpen}
        title={`Delete ${count} ${noun}?`}
        confirmLabel="Delete files"
        onConfirm={() => void confirm()}
        onCancel={() => setConfirmOpen(false)}
        busy={busy}
      >
        <p>
          {`Move ${count} ${noun} to the recycle bin? `}
          {unmonitor
            ? "These songs will be unmonitored, so TrackSeerr won't download them again. "
            : 'If the album is monitored, those songs go back to Wanted. '}
          Files a download client is still seeding are kept.
        </p>
      </ConfirmDialog>
    </>
  );
};
