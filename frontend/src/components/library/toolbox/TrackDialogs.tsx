import React, { useMemo, useRef, useState } from 'react';
import type { TrackItem } from '@/types/models';
import { MEDIA_ISSUE_TYPES } from '@/types/models';
import { ConfirmDialog } from '@/components/ui';
import { IssueDetailModal, ReportIssueModal } from '@/components/issues';
import { ManualSearchModal } from '@/components/manualSearch';
import type { ManualSearchTarget } from '@/types/manualSearch';
import type { UseIssuesReturn } from '@/hooks/useIssues';
import { errorMessage } from '@/services/apiClient';
import { deleteExclusion } from '@/services/exclusionsService';
import { ExcludeConfirm } from '../ExcludeConfirm';
import { DeleteFilesModal } from '../DeleteFilesModal';
import { ItemHistoryModal } from '../ItemHistoryModal';
import { RenameModal } from '../RenameModal';
import { RetagModal } from '../RetagModal';
import { IssueClosePrompt } from '../IssueClosePrompt';
import { useCloseIssuesPrompt, type CloseIssuesScope } from '@/hooks/useCloseIssuesPrompt';
import type { TrackToolboxHost } from './hosts';
import { trackArtistName, trackExcludedWithAlbum, trackExcludedWithArtist } from './tools';
import type { UseToolboxReturn } from './useToolbox';

export interface TrackDialogsProps {
  track: TrackItem;
  host: TrackToolboxHost;
  toolbox: UseToolboxReturn;
}

interface ViewReportProps {
  track: TrackItem;
  host: TrackToolboxHost;
  issues: UseIssuesReturn;
  onClose: () => void;
}

/** The reader's open report for a song. The issue is fixed when the window opens so closing it there keeps the window up. */
const ViewReportDialog: React.FC<ViewReportProps> = ({ track, host, issues, onClose }) => {
  const [issueId] = useState<string | null>(
    () => issues.findActive(track.title ?? '', trackArtistName(track, host))?.id ?? null
  );
  return (
    <IssueDetailModal
      issueId={issueId}
      isAdmin={host.isAdmin}
      onClose={onClose}
      onChanged={(changed) => {
        if (changed) issues.patch(changed);
        else void issues.refresh();
      }}
    />
  );
};

/** The dialogs opened by song tools; only the open one is mounted. */
export const TrackDialogs: React.FC<TrackDialogsProps> = ({ track, host, toolbox }) => {
  const { dialog, closeDialog } = toolbox;
  const { onToast, onChanged, issues } = host;
  const closePrompt = useCloseIssuesPrompt(host.isAdmin, onToast);
  const pendingCloseCheckRef = useRef<CloseIssuesScope | null>(null);
  const [removeBusy, setRemoveBusy] = useState<boolean>(false);
  const artist = trackArtistName(track, host);
  const albumId = host.parent?.albumId ?? track.album_id ?? null;
  const albumTitle = host.parent?.albumTitle ?? track.album_title ?? null;
  const hasFiles = Boolean(track.has_file || track.file);

  // The search restarts whenever the target object changes, so keep it stable across renders.
  const searchTarget = useMemo<ManualSearchTarget>(
    () => ({ artist, album: albumTitle, title: track.title, itemType: 'track', albumId, trackId: track.id, hasFiles }),
    [artist, albumTitle, track.title, albumId, track.id, hasFiles]
  );

  const removeExclusion = async (): Promise<void> => {
    if (!track.exclusion_id) return;
    setRemoveBusy(true);
    try {
      await deleteExclusion(track.exclusion_id);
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
      {dialog === 'history' && (
        <ItemHistoryModal
          isOpen
          onClose={closeDialog}
          entity="track"
          entityId={String(track.id)}
          title={track.title ?? ''}
          canReject={host.isAdmin && !host.lidarrMode && hasFiles}
          canExclude={host.isAdmin && !host.lidarrMode}
          onToast={onToast}
          onRejected={onChanged}
          excluded={track.excluded === true}
          exclusionId={track.exclusion_id}
          exclusionReason={track.exclusion_reason}
          artistExcluded={trackExcludedWithArtist(track, host)}
          albumExcluded={trackExcludedWithAlbum(track, host)}
          onExclusionChanged={onChanged}
        />
      )}
      {dialog === 'rename-file' && (
        <RenameModal
          scope={{ trackId: String(track.id), trackTitle: track.title ?? undefined }}
          onClose={() => {
            const captured = pendingCloseCheckRef.current;
            pendingCloseCheckRef.current = null;
            closeDialog();
            if (captured) void closePrompt.check(captured);
          }}
          onRenamed={() => {
            onToast('File renamed', 'ok');
            onChanged();
            pendingCloseCheckRef.current = { trackId: String(track.id) };
          }}
        />
      )}
      {dialog === 'retag-file' && (
        <RetagModal
          scope={{ trackId: String(track.id), trackTitle: track.title ?? undefined }}
          onClose={() => {
            const captured = pendingCloseCheckRef.current;
            pendingCloseCheckRef.current = null;
            closeDialog();
            if (captured) void closePrompt.check(captured);
          }}
          onRetagged={() => {
            onToast('File retagged', 'ok');
            onChanged();
            pendingCloseCheckRef.current = { trackId: String(track.id) };
          }}
        />
      )}
      {dialog === 'delete-file' && (
        <DeleteFilesModal
          isOpen
          albumId={albumId}
          trackId={track.id}
          onClose={closeDialog}
          onDeleted={() => onChanged()}
          onToast={onToast}
        />
      )}
      {dialog === 'manual-search' && (
        <ManualSearchModal target={searchTarget} onClose={closeDialog} onToast={onToast} onGrabbed={onChanged} onRejected={onChanged} />
      )}
      <IssueClosePrompt
        pending={closePrompt.pending}
        comment={closePrompt.comment}
        onCommentChange={closePrompt.setComment}
        busy={closePrompt.busy}
        onConfirm={() => void closePrompt.closeAll()}
        onDismiss={closePrompt.dismiss}
      />
      {dialog === 'exclude' && (
        <ExcludeConfirm
          isOpen
          scope="track"
          name={track.title ?? 'Song'}
          payload={{ library_track_id: String(track.id) }}
          onClose={closeDialog}
          onSuccess={onChanged}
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
            Allow &ldquo;{track.title}&rdquo; again? It stays unmonitored until you monitor it.
          </p>
        </ConfirmDialog>
      )}
      {dialog === 'report' && issues && (
        <ReportIssueModal
          isOpen
          onClose={closeDialog}
          mediaTitle={track.title ?? ''}
          artist={artist}
          reference={albumId !== null ? { albumId: String(albumId), trackId: String(track.id) } : undefined}
          types={MEDIA_ISSUE_TYPES}
          isAdmin
          onSubmit={issues.submit}
        />
      )}
      {dialog === 'view-report' && issues && (
        <ViewReportDialog track={track} host={host} issues={issues} onClose={closeDialog} />
      )}
    </>
  );
};
