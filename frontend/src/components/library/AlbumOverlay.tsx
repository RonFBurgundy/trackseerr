import React, { useCallback, useEffect, useRef, useState } from 'react';
import { AlbumDetailModal } from './AlbumDetailModal';
import { RenameModal, type RenameScope } from './RenameModal';
import { RetagModal, type RetagScope } from './RetagModal';
import { ManualImportModal } from '@/components/manualImport';
import { errorMessage } from '@/services/apiClient';
import { getAlbumDetail } from '@/services/libraryService';
import { useLibraryManager } from '@/hooks/useLibraryManager';
import { useCloseIssuesPrompt, type CloseIssuesScope } from '@/hooks/useCloseIssuesPrompt';
import { IssueClosePrompt } from './IssueClosePrompt';
import type { UseIssuesReturn } from '@/hooks/useIssues';
import type { Navigate } from '@/hooks/useAppRoute';
import type { AlbumItem } from '@/types/models';
import type { ManualImportScope } from '@/types/manualImport';

export interface AlbumOverlayProps {
  /** Album to show; null keeps everything closed. */
  albumId: string | null;
  isAdmin: boolean;
  issuesHook: UseIssuesReturn;
  onToggleTrackMonitored: (trackId: number | string, monitored: boolean) => Promise<void>;
  onToast: (msg: string, tone?: 'ok' | 'error') => void;
  /** Deliberate jumps out of the list underneath (artist page, a different album). */
  onNavigate: Navigate;
  /** The album modal was dismissed. */
  onClose: () => void;
  /** A tool changed files or the album, so the list underneath must reload. */
  onChanged: () => void;
}

/**
 * The library's album modal, opened on top of a work queue (Needs review, Wanted, Issues). Rename, Retag and Manual import are the same
 * components Library uses; the list underneath stays mounted so scroll position survives.
 */
export const AlbumOverlay: React.FC<AlbumOverlayProps> = ({
  albumId,
  isAdmin,
  issuesHook,
  onToggleTrackMonitored,
  onToast,
  onNavigate,
  onClose,
  onChanged,
}) => {
  const [album, setAlbum] = useState<AlbumItem | null>(null);
  const pendingCloseCheckRef = useRef<CloseIssuesScope | null>(null);
  const [importScope, setImportScope] = useState<ManualImportScope | null>(null);
  const [renameScope, setRenameScope] = useState<RenameScope | null>(null);
  const [retagScope, setRetagScope] = useState<RetagScope | null>(null);
  const manager = useLibraryManager(isAdmin);
  const lidarrMode = manager.state?.mode === 'lidarr';

  useEffect(() => {
    if (albumId === null) {
      setAlbum(null);
      return undefined;
    }
    let cancelled = false;
    getAlbumDetail(albumId)
      .then((detail) => {
        if (!cancelled) setAlbum(detail);
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        onToast(errorMessage(err, 'Album not found'), 'error');
        onClose();
      });
    return () => {
      cancelled = true;
    };
  }, [albumId, onToast, onClose]);

  const toolDone = useCallback(
    (message: string): void => {
      onToast(message);
      onChanged();
    },
    [onToast, onChanged]
  );

  const closePrompt = useCloseIssuesPrompt(isAdmin, onToast);

  const goToArtist = useCallback(
    (artistId: number | string): void => onNavigate({ tab: 'library', sub: 'artists', detail: { artistId: String(artistId) } }),
    [onNavigate]
  );

  return (
    <>
      <AlbumDetailModal
        album={albumId === null ? null : album}
        isAdmin={isAdmin}
        issuesHook={issuesHook}
        canCollect={!lidarrMode}
        lidarrMode={lidarrMode}
        onClose={onClose}
        onGoToArtist={goToArtist}
        onImportFiles={(a) => setImportScope({ kind: 'album', albumId: String(a.id), title: a.title ?? '' })}
        onRenameFiles={(a) => setRenameScope({ albumId: String(a.id), albumTitle: a.title || undefined })}
        onRetagFiles={(a) => setRetagScope({ albumId: String(a.id), albumTitle: a.title || undefined })}
        onToggleTrackMonitored={onToggleTrackMonitored}
        onAlbumUpdated={(updated) => {
          setAlbum(updated);
          onChanged();
        }}
        onToast={onToast}
        onOpenAlbum={(id) => onNavigate({ tab: 'library', sub: 'albums', detail: { albumId: id } })}
      />
      <ManualImportModal scope={importScope} onClose={() => setImportScope(null)} onImported={() => toolDone('Files imported')} />
      <RenameModal
        scope={renameScope}
        onClose={() => {
          const captured = pendingCloseCheckRef.current;
          pendingCloseCheckRef.current = null;
          setRenameScope(null);
          if (captured) void closePrompt.check(captured);
        }}
        onRenamed={() => {
          toolDone('Files renamed');
          if (renameScope) {
            pendingCloseCheckRef.current = { albumId: renameScope.albumId, trackId: renameScope.trackId };
          }
        }}
      />
      <RetagModal
        scope={retagScope}
        onClose={() => {
          const captured = pendingCloseCheckRef.current;
          pendingCloseCheckRef.current = null;
          setRetagScope(null);
          if (captured) void closePrompt.check(captured);
        }}
        onRetagged={() => {
          toolDone('Files retagged');
          if (retagScope) {
            pendingCloseCheckRef.current = { albumId: retagScope.albumId, trackId: retagScope.trackId };
          }
        }}
      />
      <IssueClosePrompt
        pending={closePrompt.pending}
        comment={closePrompt.comment}
        onCommentChange={closePrompt.setComment}
        busy={closePrompt.busy}
        onConfirm={() => void closePrompt.closeAll()}
        onDismiss={closePrompt.dismiss}
      />
    </>
  );
};
