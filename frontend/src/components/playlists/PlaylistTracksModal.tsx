import React, { useMemo, useState } from 'react';
import { AlertCircle, Check, PlayCircle } from 'lucide-react';
import { ConfirmDialog, ListRow, ObsidianModal, PageLoader, StatusChip, TabStrip, TapeDeckButton, type ListRowAction } from '@/components/ui';
import { usePlaylistTracks } from '@/hooks/usePlaylistTracks';
import { createTrackAlias } from '@/services/trackFixService';
import { errorMessage } from '@/services/apiClient';
import { openInMediaServer } from '@/lib/openInMediaServer';
import type { Schema } from '@/types/apiSchema';
import type { DiscoveryItem, DiscoveryStatus } from '@/types/models';
import { FindTrackPanel } from './FindTrackPanel';
import { MONITOR_STATE_BADGES, MONITOR_STATE_TONE } from './monitorStateBadges';

export interface PlaylistTracksModalProps {
  isOpen: boolean;
  onClose: () => void;
  playlistId: string | null;
  playlistName: string;
  /** Admins only: jump to the match-missing flow for this playlist. */
  onOpenMissing?: () => void;
  /** Admins see "Mark unmatchable" on missing rows. */
  isAdmin: boolean;
  /** Request a catalog song that is not in the library yet (from the Fix panel). */
  onRequest: (item: DiscoveryItem) => Promise<DiscoveryStatus | void>;
  /** IDs of discovery items requested during this session. */
  requestedIds?: ReadonlyMap<string, DiscoveryStatus>;
  /** Called when the modal closes after a request or track update so the parent can refresh missing tracks. */
  onTracksChanged?: () => void;
  /** Reports the result of "Open in media server". */
  onToast: (message: string, tone?: 'ok' | 'error') => void;
}

type TrackFilter = 'all' | 'missing';

export const PlaylistTracksModal: React.FC<PlaylistTracksModalProps> = ({
  isOpen,
  onClose,
  playlistId,
  playlistName,
  onOpenMissing,
  isAdmin,
  onRequest,
  requestedIds,
  onTracksChanged,
  onToast,
}) => {
  const { data, loading, error, reload } = usePlaylistTracks(isOpen ? playlistId : null);
  const [filter, setFilter] = useState<TrackFilter>('all');
  const [fixing, setFixing] = useState<Schema<'PlaylistTrackItem'> | null>(null);
  const [requestedSinceOpen, setRequestedSinceOpen] = useState<boolean>(false);
  const [changedSinceOpen, setChangedSinceOpen] = useState<boolean>(false);
  const [confirmIgnore, setConfirmIgnore] = useState<number | null>(null);
  const [ignoring, setIgnoring] = useState<boolean>(false);
  const [actionError, setActionError] = useState<string | null>(null);

  const close = (): void => {
    const shouldReload = requestedSinceOpen;
    const shouldNotify = changedSinceOpen || requestedSinceOpen;
    setFixing(null);
    setRequestedSinceOpen(false);
    setChangedSinceOpen(false);
    setConfirmIgnore(null);
    setActionError(null);
    if (shouldReload) void reload();
    if (shouldNotify) onTracksChanged?.();
    onClose();
  };

  const handleOpenMissing = onOpenMissing
    ? (): void => {
        const shouldNotify = changedSinceOpen || requestedSinceOpen;
        setFixing(null);
        setRequestedSinceOpen(false);
        setChangedSinceOpen(false);
        setConfirmIgnore(null);
        setActionError(null);
        if (shouldNotify) onTracksChanged?.();
        onOpenMissing();
      }
    : undefined;

  const markUnmatchable = async (track: Schema<'PlaylistTrackItem'>): Promise<void> => {
    setIgnoring(true);
    setActionError(null);
    try {
      await createTrackAlias({ kind: 'ignore', source_title: track.title, source_artist: track.artist });
      setConfirmIgnore(null);
      setChangedSinceOpen(true);
      await reload();
    } catch (err: unknown) {
      setActionError(errorMessage(err, 'Failed to mark the track unmatchable'));
    } finally {
      setIgnoring(false);
    }
  };

  const visible = useMemo(() => {
    const tracks = data?.tracks ?? [];
    return filter === 'missing' ? tracks.filter((t) => t.status === 'missing') : tracks;
  }, [data, filter]);

  const confirmTrack = useMemo(
    () =>
      confirmIgnore !== null
        ? (data?.tracks ?? []).find((t) => t.position === confirmIgnore) ?? null
        : null,
    [confirmIgnore, data]
  );

  let summary = '';
  if (data) {
    const count = `${data.total} track${data.total === 1 ? '' : 's'}`;
    summary = data.synced ? `${count} \u00b7 ${data.missing} missing` : `${count} \u00b7 not synced yet`;
  }

  const footer =
    handleOpenMissing && data && data.missing > 0 ? (
      <TapeDeckButton size="sm" variant="amber" onClick={handleOpenMissing} icon={<AlertCircle className="h-3.5 w-3.5" />}>
        Fix missing
      </TapeDeckButton>
    ) : undefined;

  return (
    <ObsidianModal
      isOpen={isOpen}
      onClose={close}
      title={playlistName}
      subtitle={summary || undefined}
      footer={footer}
    >
      {fixing && playlistId !== null ? (
        <FindTrackPanel
          playlistId={playlistId}
          playlistName={playlistName}
          track={{ title: fixing.title, artist: fixing.artist }}
          isAdmin={isAdmin}
          requestedIds={requestedIds}
          onRequested={() => {
            setRequestedSinceOpen(true);
            setChangedSinceOpen(true);
          }}
          onBack={() => {
            setFixing(null);
            if (requestedSinceOpen) {
              setRequestedSinceOpen(false);
              void reload();
            }
          }}
          onRequest={onRequest}
          onDone={() => {
            setFixing(null);
            setRequestedSinceOpen(false);
            setChangedSinceOpen(true);
            void reload();
          }}
        />
      ) : (
      <div className="flex flex-col gap-3 min-h-0">
        {actionError && (
          <p role="alert" className="text-xs font-mono text-[var(--status-error)]">
            {actionError}
          </p>
        )}
        <TabStrip aria-label="Filter playlist tracks" className="self-start">
          <TapeDeckButton size="sm" active={filter === 'all'} onClick={() => setFilter('all')}>
            All
          </TapeDeckButton>
          <TapeDeckButton size="sm" active={filter === 'missing'} onClick={() => setFilter('missing')}>
            Missing
          </TapeDeckButton>
        </TabStrip>

        {loading && (
          <PageLoader size="sm" />
        )}

        {!loading && error && (
          <div className="flex flex-col items-start gap-2 py-4">
            <p className="text-xs text-[#ef4444] font-mono">{error}</p>
            <TapeDeckButton size="sm" onClick={() => void reload()}>
              Retry
            </TapeDeckButton>
          </div>
        )}

        {!loading && !error && data && visible.length === 0 && (
          <p className="py-6 text-center text-xs text-neutral-500 font-mono">
            {filter === 'missing' ? 'No missing tracks.' : 'No tracks in this playlist.'}
          </p>
        )}

        {!loading && !error && visible.length > 0 && (
          <ul className="flex flex-col gap-1">
            {visible.map((t, idx) => {
              const hasChips =
                t.status === 'missing' ||
                t.status === 'ignored' ||
                t.suggestion === 'approved' ||
                t.suggestion === 'pending' ||
                t.status === 'pending';

              const chips = hasChips ? (
                <>
                  {t.status === 'missing' && <StatusChip tone="attention">Missing</StatusChip>}
                  {t.status === 'missing' && t.monitor_state && t.monitor_state !== 'not_monitored' && (
                    <StatusChip
                      tone={MONITOR_STATE_TONE[t.monitor_state]}
                      title={MONITOR_STATE_BADGES[t.monitor_state].title}
                    >
                      {MONITOR_STATE_BADGES[t.monitor_state].label}
                    </StatusChip>
                  )}
                  {t.status === 'ignored' && <StatusChip tone="off">Ignored</StatusChip>}
                  {t.suggestion === 'approved' && (
                    <StatusChip tone="success" title="Fixed - applies next sync">
                      Fixed
                    </StatusChip>
                  )}
                  {t.suggestion === 'pending' && (
                    <StatusChip tone="info" title="Suggested - awaiting admin">
                      Suggested
                    </StatusChip>
                  )}
                  {t.status === 'pending' && <StatusChip tone="info">Pending</StatusChip>}
                </>
              ) : undefined;

              const actions: ListRowAction[] = [];
              if (t.status === 'missing' && !t.suggestion) {
                actions.push({
                  key: 'fix',
                  label: 'Fix',
                  variant: 'amber',
                  onSelect: () => setFixing(t),
                });
              }
              if (isAdmin && t.status === 'matched' && t.library_track_id) {
                const libraryTrackId = t.library_track_id;
                actions.push({
                  key: 'open-in',
                  label: 'Open in media server',
                  icon: <PlayCircle className="h-3.5 w-3.5" />,
                  onSelect: () => {
                    void openInMediaServer('track', libraryTrackId, onToast);
                  },
                });
              }
              if (isAdmin && t.status === 'missing') {
                actions.push({
                  key: 'unmatchable',
                  label: 'Mark unmatchable',
                  onSelect: () => setConfirmIgnore(t.position),
                });
              }

              return (
                <ListRow
                  key={`${t.position}-${idx}`}
                  as="li"
                  leading={
                    <span className="inline-block w-8 text-right text-tiny font-mono text-neutral-500">
                      {t.position}
                    </span>
                  }
                  title={t.title}
                  titleText={t.title}
                  subtitle={[t.artist, t.album].filter(Boolean).join(' \u00b7 ')}
                  tone={t.status === 'missing' ? 'attention' : t.status === 'ignored' ? 'dim' : 'default'}
                  chips={chips}
                  trailing={
                    t.status === 'matched' ? (
                      <Check className="h-3.5 w-3.5 text-neutral-500" aria-label="Matched" />
                    ) : undefined
                  }
                  actions={actions}
                />
              );
            })}
          </ul>
        )}
      </div>
      )}
      <ConfirmDialog
        isOpen={confirmIgnore !== null && confirmTrack !== null}
        title="Mark unmatchable?"
        confirmLabel="Mark unmatchable"
        busy={ignoring}
        onConfirm={() => {
          if (confirmTrack) void markUnmatchable(confirmTrack);
        }}
        onCancel={() => setConfirmIgnore(null)}
      >
        {confirmTrack && (
          <p>
            Mark <strong className="text-white">{confirmTrack.title}</strong>
            {confirmTrack.artist ? ` by ${confirmTrack.artist}` : ''} as unmatchable? It will be ignored on future syncs.
          </p>
        )}
      </ConfirmDialog>
    </ObsidianModal>
  );
};
