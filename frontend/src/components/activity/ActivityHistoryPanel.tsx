import React, { useCallback, useMemo, useState } from 'react';
import { AlertOctagon, AlertTriangle, ArrowUpCircle, CheckCircle2, Download, PlayCircle, Trash2, XCircle } from 'lucide-react';
import type { ActivityHistoryEvent, ActivityHistoryRecord, ListSortDir } from '@/types/activity';
import { getActivityHistory, getActivityHistoryIndex, markHistoryFailed } from '@/services/activityService';
import { errorMessage } from '@/services/apiClient';
import { openInMediaServer } from '@/lib/openInMediaServer';
import { pagedFetcher, useVirtualPagedList } from '@/hooks/useVirtualPagedList';
import { useGroupIndex } from '@/hooks/useGroupIndex';
import { ConfirmDialog, EjectIcon, StatusChip, TapeDeckButton, TabStrip, type OverflowMenuItem, type StatusTone } from '@/components/ui';
import { FlatList, ListPanel, ScrubberRail, formatDateTime, orDash, type FlatListColumn } from '@/components/lists';
import type { ActivityPanelProps } from './ActivityQueuePanel';
import { LibraryLink } from './LibraryLink';

const fetchHistory = pagedFetcher(getActivityHistory);
const getKey = (r: ActivityHistoryRecord): string | number => r.id;

const EVENTS: Array<{ id: ActivityHistoryEvent; label: string }> = [
  { id: 'grabbed', label: 'Grabbed' },
  { id: 'imported', label: 'Imported' },
  { id: 'failed', label: 'Failed' },
  { id: 'held', label: 'Needs import' },
  { id: 'deleted', label: 'Deleted' },
  { id: 'blocklisted', label: 'Blocklisted' },
  { id: 'upgraded', label: 'Upgraded' },
];

const EVENT_STYLE: Readonly<Record<string, { tone: StatusTone; icon: React.ReactNode }>> = {
  grabbed: { tone: 'info', icon: <Download className="h-3 w-3" /> },
  imported: { tone: 'success', icon: <CheckCircle2 className="h-3 w-3" /> },
  failed: { tone: 'error', icon: <XCircle className="h-3 w-3" /> },
  held: { tone: 'attention', icon: <AlertTriangle className="h-3 w-3" /> },
  deleted: { tone: 'off', icon: <Trash2 className="h-3 w-3" /> },
  blocklisted: { tone: 'error', icon: <EjectIcon className="h-3 w-3" /> },
  upgraded: { tone: 'success', icon: <ArrowUpCircle className="h-3 w-3" /> },
};

const EventBadge: React.FC<{ event: string | null | undefined; message: string | null | undefined }> = ({ event, message }) => {
  const style = (event ? EVENT_STYLE[event] : undefined) ?? EVENT_STYLE.deleted;
  const label = EVENTS.find((e) => e.id === event)?.label ?? event;
  return (
    <StatusChip tone={style.tone} title={message ?? undefined}>
      <span className="inline-flex items-center gap-1">
        {style.icon}
        {label}
      </span>
    </StatusChip>
  );
};

export const ActivityHistoryPanel: React.FC<ActivityPanelProps> = ({ onToast }) => {
  const [sortKey, setSortKey] = useState<string>('date');
  const [sortDir, setSortDir] = useState<ListSortDir>('desc');
  const [event, setEvent] = useState<string>('');
  const [failingId, setFailingId] = useState<string | number | null>(null);
  const [busyId, setBusyId] = useState<string | number | null>(null);

  const filters = useMemo(() => ({ event }), [event]);
  const list = useVirtualPagedList<ActivityHistoryRecord>(fetchHistory, { sortKey, sortDir, filters, getKey });
  const { refresh } = list;
  const index = useGroupIndex(getActivityHistoryIndex, { sortKey, sortDir, filters, total: list.total });

  const onSortChange = useCallback((key: string, dir: ListSortDir) => {
    setSortKey(key);
    setSortDir(dir);
  }, []);

  const markFailed = useCallback(
    async (id: string | number) => {
      setBusyId(id);
      try {
        const res = await markHistoryFailed(id);
        if (!res.success) {
          onToast(res.message || 'Failed to mark as failed', 'error');
          return;
        }
        setFailingId(null);
        onToast(res.message || 'Marked as failed');
        void refresh();
      } catch (err: unknown) {
        onToast(errorMessage(err, 'Failed to mark as failed'), 'error');
      } finally {
        setBusyId(null);
      }
    },
    [refresh, onToast]
  );

  const columns = useMemo<FlatListColumn<ActivityHistoryRecord>[]>(
    () => [
      { key: 'date', label: 'Date', sortable: true, width: '150px', mobile: 'meta', render: (r) => formatDateTime(r.date) },
      { key: 'event', label: 'Event', width: '120px', mobile: 'end', render: (r) => <EventBadge event={r.event} message={r.message} /> },
      { key: 'artist', label: 'Artist', width: 'minmax(0,1fr)', mobile: 'title', render: (r) => <LibraryLink kind="artist" id={r.artist_id} label={r.artist} /> },
      { key: 'album', label: 'Album', width: 'minmax(0,1fr)', mobile: 'sub', render: (r) => <LibraryLink kind="album" id={r.album_id} label={r.album} /> },
      { key: 'track', label: 'Track', width: 'minmax(0,1.1fr)', mobile: 'sub', render: (r) => orDash(r.track) },
      { key: 'quality', label: 'Quality', width: '80px', mobile: 'meta', render: (r) => orDash(r.quality) },
      { key: 'indexer', label: 'Indexer', width: '100px', xlOnly: true, hideOnMobile: true, render: (r) => orDash(r.indexer) },
      { key: 'client', label: 'Client', width: '100px', xlOnly: true, hideOnMobile: true, render: (r) => orDash(r.client) },
    ],
    []
  );

  const rowMenu = useCallback(
    (r: ActivityHistoryRecord): OverflowMenuItem[] => {
      const items: OverflowMenuItem[] = [];
      if (r.event === 'grabbed' && r.can_mark_failed) {
        items.push({
          key: 'mark-failed',
          label: 'Mark as failed…',
          icon: <AlertOctagon className="h-3.5 w-3.5" />,
          disabled: busyId === r.id,
          onSelect: () => setFailingId(r.id),
        });
      }
      if (r.album_id && (r.event === 'imported' || r.event === 'upgraded')) {
        const albumId = String(r.album_id);
        items.push({
          key: 'open-in',
          label: 'Open album in media server',
          icon: <PlayCircle className="h-3.5 w-3.5" />,
          onSelect: () => {
            void openInMediaServer('album', albumId, onToast);
          },
        });
      }
      return items;
    },
    [busyId, onToast]
  );

  const rowMenuLabel = useCallback(
    (r: ActivityHistoryRecord) => `Actions for ${r.artist || r.album || r.track || 'item'}`,
    []
  );

  const rowDetails = useCallback((r: ActivityHistoryRecord): React.ReactNode | null => {
    const details: { label: string; value: string }[] = [];
    if (r.indexer) details.push({ label: 'Indexer', value: r.indexer });
    if (r.client) details.push({ label: 'Client', value: r.client });
    if (r.release_title) details.push({ label: 'Release', value: r.release_title });

    if (details.length === 0) return null;
    return (
      <div className="flex flex-col gap-0.5">
        {details.map((d) => (
          <div key={d.label}>
            <span className="text-neutral-500">{d.label}:</span> {d.value}
          </div>
        ))}
      </div>
    );
  }, []);

  const toolbar = (
    <TabStrip aria-label="Filter by event">
      <TapeDeckButton size="sm" active={event === ''} onClick={() => setEvent('')}>
        All
      </TapeDeckButton>
      {EVENTS.map((e) => (
        <TapeDeckButton key={e.id} size="sm" active={event === e.id} onClick={() => setEvent(e.id)}>
          {e.label}
        </TapeDeckButton>
      ))}
    </TabStrip>
  );

  return (
    <ListPanel title="History" description="Grabs, imports, failures and upgrades." mode={list.mode} total={list.total} filters={toolbar}>
      <FlatList
        ariaLabel="Download history"
        columns={columns}
        list={list}
        getKey={getKey}
        sortKey={sortKey}
        sortDir={sortDir}
        onSortChange={onSortChange}
        layout="card"
        rowMenu={rowMenu}
        rowMenuLabel={rowMenuLabel}
        rowDetails={rowDetails}
        emptyMessage={event ? `No ${event} events.` : 'No history yet.'}
        rail={<ScrubberRail groups={index.groups} pending={index.pending} ariaLabel="Jump to date" />}
      />
      <ConfirmDialog
        isOpen={failingId !== null}
        title="Mark as failed"
        confirmLabel="Mark failed"
        onConfirm={() => {
          if (failingId !== null) void markFailed(failingId);
        }}
        onCancel={() => setFailingId(null)}
        busy={failingId !== null && busyId === failingId}
      >
        <p className="text-xs font-mono text-neutral-300 py-1">
          Mark this download as failed?
        </p>
      </ConfirmDialog>
    </ListPanel>
  );
};
