import React, { useEffect, useId, useState } from 'react';
import { AlertTriangle, Check, Download, Loader2, RefreshCw, X } from 'lucide-react';
import { useManualSearch } from '@/hooks/useManualSearch';
import type { ManualSearchFilter, ManualSearchSort, ManualSearchTarget, SearchRelease } from '@/types/manualSearch';
import { CassetteLoader, ConfirmDialog, ListRow, ObsidianModal, StatusChip, TabStrip, TapeDeckButton, type ListRowAction } from '@/components/ui';
import { ItemHistoryTimeline } from '@/components/library/ItemHistoryTimeline';
import { RejectCurrentButton } from '@/components/library/RejectCurrentButton';
import { historyRelativeTime } from '@/components/library/itemHistoryFormat';
import { formatBytes } from '@/components/lists';
import { checkExclusion } from '@/services/exclusionsService';

export interface ManualSearchModalProps {
  /** Null closes the modal. Pass a stable object (state); a new object restarts the search. */
  target: ManualSearchTarget | null;
  onClose: () => void;
  onToast: (msg: string, tone?: 'ok' | 'error') => void;
  /** Fires after a release was sent to a download client. */
  onGrabbed?: () => void;
  /** Fires after the current release was rejected (blocklist + replacement search). */
  onRejected?: () => void;
}

const FILTERS: ReadonlyArray<{ value: ManualSearchFilter; label: string }> = [
  { value: 'all', label: 'All' },
  { value: 'accepted', label: 'Accepted' },
  { value: 'rejected', label: 'Rejected' },
];

const SORTS: ReadonlyArray<{ value: ManualSearchSort; label: string }> = [
  { value: 'default', label: 'Best match' },
  { value: 'score', label: 'Score' },
  { value: 'size', label: 'Size' },
  { value: 'seeders', label: 'Seeders' },
  { value: 'speed', label: 'Speed' },
  { value: 'age', label: 'Newest' },
];

/** Compact age such as `3d`, `5mo`, `2y`; `-` when the indexer gave no (or an unparsable) publish date. */
function formatAge(value: string | null | undefined): string {
  if (!value) return '-';
  const t = Date.parse(value);
  if (Number.isNaN(t)) return '-';
  const days = Math.max(0, Math.floor((Date.now() - t) / 86_400_000));
  if (days < 1) return '<1d';
  if (days < 60) return `${days}d`;
  if (days < 730) return `${Math.floor(days / 30)}mo`;
  return `${Math.floor(days / 365)}y`;
}

/** Local date-time for a server timestamp; the raw text when it does not parse. */
function formatWhen(value: string): string {
  const t = Date.parse(value);
  return Number.isNaN(t) ? value : new Date(t).toLocaleString();
}

/** Blocklist match carried on a release: reason/date as one line for the badge tooltip, or null when not blocklisted. */
function blocklistNote(release: SearchRelease): string | null {
  const b = release.blocklist;
  if (!b) return null;
  const reason = typeof b.reason === 'string' && b.reason !== '' ? b.reason : 'Blocklisted';
  const indexer = typeof b.indexer === 'string' && b.indexer !== '' ? ` on ${b.indexer}` : '';
  const when = typeof b.created_at === 'string' && b.created_at !== '' ? ` (${formatWhen(b.created_at)})` : '';
  return `${reason}${indexer}${when}`;
}

interface ReleasePackMeta {
  pack_title: string;
  pack_file_count: number;
  file_paths: string[];
}

function parsePackMeta(extra: unknown): ReleasePackMeta | null {
  if (!extra || typeof extra !== 'object') return null;
  const obj = extra as Record<string, unknown>;
  if (typeof obj.pack_title !== 'string' || !obj.pack_title.trim()) return null;
  const pack_title = obj.pack_title;
  const count = typeof obj.pack_file_count === 'number' ? obj.pack_file_count : 1;
  const file_paths = Array.isArray(obj.file_paths)
    ? obj.file_paths.filter((p): p is string => typeof p === 'string')
    : [];
  return {
    pack_title,
    pack_file_count: count,
    file_paths,
  };
}

interface PeerMeta {
  has_free_slot: boolean;
  queue_length: number;
  upload_speed: number;
}

/** Soulseek user info carried in `extra.peer`; null for torrent/usenet results. */
function parsePeerMeta(extra: unknown): PeerMeta | null {
  if (!extra || typeof extra !== 'object') return null;
  const peer = (extra as Record<string, unknown>).peer;
  if (!peer || typeof peer !== 'object') return null;
  const obj = peer as Record<string, unknown>;
  const num = (v: unknown): number => (typeof v === 'number' && Number.isFinite(v) && v > 0 ? v : 0);
  return {
    has_free_slot: obj.has_free_slot === true,
    queue_length: Math.floor(num(obj.queue_length)),
    upload_speed: num(obj.upload_speed),
  };
}

/** Upload speed in bytes per second as `850 KB/s` or `1.2 MB/s`. */
function formatSpeed(bytesPerSec: number): string {
  if (bytesPerSec >= 1_000_000) return `${(bytesPerSec / 1_000_000).toFixed(1)} MB/s`;
  if (bytesPerSec >= 1_000) return `${Math.round(bytesPerSec / 1_000)} KB/s`;
  return `${Math.round(bytesPerSec)} B/s`;
}

function pathBasename(path: string): string {
  const normalized = path.replace(/\\/g, '/');
  const parts = normalized.split('/').filter(Boolean);
  return parts.length > 0 ? parts[parts.length - 1] : path;
}

function formatValue(value: unknown): string {
  if (value === null || value === undefined) return '-';
  if (typeof value === 'string') return value;
  if (typeof value === 'number' || typeof value === 'boolean') return String(value);
  return JSON.stringify(value);
}

interface ReleaseRowProps {
  release: SearchRelease;
  expanded: boolean;
  busy: boolean;
  grabbed: boolean;
  onToggle: (id: string) => void;
  onGrab: (release: SearchRelease) => void;
  onConfirmGrab: (release: SearchRelease) => void;
}

const StatusIcon: React.FC<{ release: SearchRelease }> = ({ release }) => {
  if (!release.is_acceptable) {
    return <X className="h-4 w-4 text-[#ef4444]" aria-label="Rejected" />;
  }
  if (!release.meets_cutoff) {
    return <Check className="h-4 w-4 text-[#e5a00d]" aria-label="Accepted, below cutoff" />;
  }
  return <Check className="h-4 w-4 text-[#22c55e]" aria-label="Accepted" />;
};

const ReleaseRow = React.memo<ReleaseRowProps>(({ release: r, expanded, busy, grabbed, onToggle, onGrab, onConfirmGrab }) => {
  const packMeta = parsePackMeta(r.extra);
  const peer = parsePeerMeta(r.extra);
  const note = blocklistNote(r);
  const breakdown = r.breakdown ? Object.entries(r.breakdown) : [];
  const packTooltip = packMeta
    ? `${packMeta.pack_title} — ${pathBasename(packMeta.file_paths[0] || '')}, 1 of ${packMeta.pack_file_count} files`
    : undefined;

  const statusChip = grabbed ? (
    <StatusChip tone="success">Grabbed</StatusChip>
  ) : note ? (
    <StatusChip tone="error" title={note}>
      Blocklisted
    </StatusChip>
  ) : r.in_queue ? (
    <StatusChip tone="info" title="This release is already in the download queue">
      Downloading
    </StatusChip>
  ) : r.pending_until ? (
    <StatusChip tone="info" title={`Held until ${formatWhen(r.pending_until)}`}>
      Held
    </StatusChip>
  ) : !r.is_acceptable ? (
    <StatusChip tone="error">Rejected</StatusChip>
  ) : null;

  const chips = (
    <>
      <StatusChip
        tone={!r.is_acceptable ? 'neutral' : r.meets_cutoff ? 'success' : 'attention'}
        title={r.meets_cutoff ? undefined : 'Below quality cutoff'}
      >
        {r.parsed_quality || '?'}
      </StatusChip>
      {r.protocol === 'torrent' && r.seeders != null && (
        <StatusChip tone="neutral">{r.seeders} seeds</StatusChip>
      )}
      {peer && peer.upload_speed > 0 && (
        <StatusChip tone="neutral" className="!hidden sm:!inline-flex" title="This user's upload speed">
          {formatSpeed(peer.upload_speed)}
        </StatusChip>
      )}
      {peer &&
        (peer.has_free_slot ? (
          <StatusChip tone="success" title="This user can start sending right away">
            Free slot
          </StatusChip>
        ) : (
          <StatusChip tone="attention" title="Files waiting ahead of you in this user's queue">
            Queue {peer.queue_length}
          </StatusChip>
        ))}
      {statusChip}
    </>
  );

  const actions: ListRowAction[] | undefined = grabbed
    ? undefined
    : [
        r.is_acceptable
          ? {
              key: 'grab',
              label: 'Download',
              variant: 'amber',
              disabled: busy,
              icon: busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Download className="h-3.5 w-3.5" />,
              onSelect: () => onGrab(r),
            }
          : {
              key: 'grab',
              label: 'Grab anyway…',
              variant: 'danger',
              disabled: busy,
              onSelect: () => onConfirmGrab(r),
            },
      ];

  const hasDetailChips = Boolean(packMeta || note || r.in_queue || r.pending_until);

  const details = (
    <div className="text-xs font-mono space-y-2">
      <p className="text-neutral-400">
        Protocol {r.protocol} · Score {r.score}
        {r.format_score !== 0 ? ` (format ${r.format_score})` : ''}
        {r.indexer_priority != null ? ` · Indexer priority ${r.indexer_priority}` : ''}
      </p>
      {peer && (
        <p className="text-neutral-400">
          Soulseek user: {peer.upload_speed > 0 ? `${formatSpeed(peer.upload_speed)}, ` : ''}
          {peer.has_free_slot ? 'free slot' : `${peer.queue_length} files in queue`}
        </p>
      )}
      {hasDetailChips && (
        <div className="flex flex-wrap gap-1">
          {packMeta && (
            <StatusChip tone="neutral" title={packTooltip}>
              In pack
            </StatusChip>
          )}
          {note && (
            <StatusChip tone="error" title={note}>
              Blocklisted
            </StatusChip>
          )}
          {r.in_queue && (
            <StatusChip tone="info" title="This release is already in the download queue">
              Downloading
            </StatusChip>
          )}
          {r.pending_until && (
            <StatusChip tone="info" title={`Held by the delay profile until ${formatWhen(r.pending_until)}`}>
              Held until {formatWhen(r.pending_until)}
            </StatusChip>
          )}
        </div>
      )}
      {packMeta && (
        <p className="text-neutral-300">
          Pack: {packMeta.pack_title} ({packMeta.pack_file_count} files). Only this song is downloaded.
        </p>
      )}
      {note && <p className="text-[#ef4444]/90 break-words">{note}</p>}
      <div>
        <div className="text-neutral-500 uppercase tracking-wider text-micro mb-1">Rejection reasons</div>
        {r.rejection_reasons.length > 0 ? (
          <ul className="list-disc pl-4 text-[#ef4444]/90 space-y-0.5">
            {r.rejection_reasons.map((reason) => (
              <li key={reason}>{reason}</li>
            ))}
          </ul>
        ) : (
          <p className="text-neutral-400">None</p>
        )}
      </div>
      {breakdown.length > 0 && (
        <div>
          <div className="text-neutral-500 uppercase tracking-wider text-micro mb-1">Score breakdown</div>
          <dl className="grid grid-cols-[minmax(0,auto)_minmax(0,1fr)] gap-x-3 gap-y-0.5">
            {breakdown.map(([k, v]) => (
              <React.Fragment key={k}>
                <dt className="text-neutral-500">{k}</dt>
                <dd className="text-neutral-300 break-words">{formatValue(v)}</dd>
              </React.Fragment>
            ))}
          </dl>
        </div>
      )}
    </div>
  );

  return (
    <ListRow
      as="li"
      leading={<StatusIcon release={r} />}
      title={r.title}
      titleText={r.title}
      subtitle={[r.indexer_name, formatBytes(r.size_bytes), formatAge(r.publish_date)].filter(Boolean).join(' · ')}
      chips={chips}
      tone={r.is_acceptable ? 'default' : 'dim'}
      actions={actions}
      primaryActionKey="grab"
      expanded={expanded}
      onExpandedChange={() => onToggle(r.id)}
      details={details}
    />
  );
});
ReleaseRow.displayName = 'ReleaseRow';

/** Interactive release search: every indexer is queried, results are ranked, and the admin picks one to grab. */
export const ManualSearchModal: React.FC<ManualSearchModalProps> = ({ target, onClose, onToast, onGrabbed, onRejected }) => {
  const search = useManualSearch(target, onToast, onGrabbed);
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [confirmGrab, setConfirmGrab] = useState<SearchRelease | null>(null);
  const [tab, setTab] = useState<'releases' | 'history'>('releases');
  const [historyKey, setHistoryKey] = useState<number>(0);
  const [exclusionReason, setExclusionReason] = useState<string | null>(null);
  const uid = useId();
  const sortId = `${uid}-sort`;
  const what = target ? target.title || target.album || '' : '';
  const subtitle = target
    ? `${target.artist}${what ? ` • ${what}` : ''}${search.profileName ? ` · Profile: ${search.profileName}` : ''}`
    : undefined;

  const trackId = target?.trackId != null ? String(target.trackId) : null;
  const albumId = target?.albumId != null ? String(target.albumId) : null;
  const historyEntity: 'track' | 'album' | null = trackId !== null ? 'track' : albumId !== null ? 'album' : null;
  const historyId = trackId ?? albumId;
  const activeTab = historyEntity === null ? 'releases' : tab;

  useEffect(() => {
    setTab('releases');
  }, [target]);

  useEffect(() => {
    if (!target) {
      setExclusionReason(null);
      return;
    }
    const ac = new AbortController();
    setExclusionReason(null);
    checkExclusion(
      {
        artist: target.artist,
        album: target.album ?? undefined,
        title: target.title ?? undefined,
      },
      ac.signal
    )
      .then((res) => {
        if (res.excluded) {
          setExclusionReason(res.reason || 'This item is excluded');
        } else {
          setExclusionReason(null);
        }
      })
      .catch(() => {
        // Ignored; exclusion check failures do not block manual search
      });
    return () => ac.abort();
  }, [target]);

  const toggle = (id: string): void => setExpandedId((cur) => (cur === id ? null : id));

  return (
    <ObsidianModal
      isOpen={target !== null}
      onClose={onClose}
      title="Manual Search"
      subtitle={subtitle}
      maxWidth="sm:max-w-5xl"
      footer={
        <TapeDeckButton size="sm" onClick={onClose}>
          Close
        </TapeDeckButton>
      }
    >
      <div className="space-y-3">
        <div className="flex flex-wrap items-center gap-2">
          {historyEntity !== null && (
            <TabStrip aria-label="Manual search sections">
              <TapeDeckButton size="sm" active={activeTab === 'releases'} onClick={() => setTab('releases')}>
                Releases
              </TapeDeckButton>
              <TapeDeckButton size="sm" active={activeTab === 'history'} onClick={() => setTab('history')}>
                History
              </TapeDeckButton>
            </TabStrip>
          )}
          {historyEntity !== null && historyId !== null && Boolean(target?.hasFiles) && (
            <RejectCurrentButton
              entity={historyEntity}
              entityId={historyId}
              onToast={onToast}
              onDone={() => {
                search.rerun();
                setHistoryKey((k) => k + 1);
                (onRejected ?? onGrabbed)?.();
              }}
            />
          )}
        </div>
        <p className="text-xs font-mono text-neutral-500">
          {search.lastSearch
            ? `Last automatic search: ${historyRelativeTime(search.lastSearch.at)} \u2014 ${search.lastSearch.message}`
            : 'No automatic search recorded'}
        </p>
        {exclusionReason && (
          <div
            role="status"
            className="flex items-center gap-2 p-2.5 rounded-[3px] border border-[#e5a00d]/40 bg-[#e5a00d]/10 text-xs font-mono text-[#e5a00d]"
          >
            <AlertTriangle className="h-4 w-4 flex-shrink-0" />
            <span className="break-words">
              {exclusionReason}. You can still grab a release by hand.
            </span>
          </div>
        )}
        {activeTab === 'history' && historyEntity !== null && historyId !== null ? (
          <ItemHistoryTimeline key={`${historyEntity}:${historyId}:${historyKey}`} entity={historyEntity} entityId={historyId} />
        ) : (
          <>
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-xs font-mono text-neutral-400 mr-auto" aria-live="polite">
                {search.loading ? 'Searching' : `${search.results.length} of ${search.total} releases`}
              </span>
              <div role="group" aria-label="Filter releases" className="tape-transport-bay flex items-center gap-1">
                {FILTERS.map((f) => (
                  <TapeDeckButton
                    key={f.value}
                    size="sm"
                    active={search.filter === f.value}
                    onClick={() => search.setFilter(f.value)}
                  >
                    {f.label}
                  </TapeDeckButton>
                ))}
              </div>
              <label htmlFor={sortId} className="sr-only">
                Sort releases
              </label>
              <select
                id={sortId}
                name="manual-search-sort"
                value={search.sort}
                onChange={(e) => search.setSort(e.target.value as ManualSearchSort)}
                className="h-9 sm:h-8 px-2 text-compact font-mono bg-[#0d0d0d] border border-[#2a2a2a] rounded-[3px] text-neutral-200"
              >
                {SORTS.map((s) => (
                  <option key={s.value} value={s.value}>
                    {s.label}
                  </option>
                ))}
              </select>
              <TapeDeckButton
                size="sm"
                disabled={search.loading}
                onClick={search.rerun}
                icon={<RefreshCw className={`h-3.5 w-3.5 ${search.loading ? 'animate-spin' : ''}`} />}
                aria-label="Re-run search"
                title="Re-run search"
                collapseLabel
              >
                Re-run
              </TapeDeckButton>
            </div>

            {search.indexerErrors.length > 0 && (
              <div
                role="alert"
                className="flex items-start gap-2 p-2.5 rounded-[3px] border border-[#e5a00d]/40 bg-[#e5a00d]/10 text-xs font-mono text-[#e5a00d]"
              >
                <AlertTriangle className="h-4 w-4 flex-shrink-0 mt-px" />
                <ul className="min-w-0 space-y-0.5">
                  {search.indexerErrors.map((e) => (
                    <li key={`${e.source}:${e.error}`} className="break-words">
                      {e.source}: {e.error}
                    </li>
                  ))}
                </ul>
              </div>
            )}

            {search.loading ? (
              <div className="flex flex-col items-center gap-3 py-10">
                <CassetteLoader size="sm" />
                <p className="text-xs font-mono text-neutral-400 text-center px-4">
                  Querying all indexers. This can take up to a minute.
                </p>
              </div>
            ) : search.error ? (
              <p role="alert" className="text-xs text-red-300 font-mono py-6 text-center">
                {search.error}
              </p>
            ) : search.results.length === 0 ? (
              <p className="text-xs text-neutral-500 font-mono py-6 text-center">No releases found</p>
            ) : (
              <ul className="flex flex-col gap-1">
                {search.results.map((r) => (
                  <ReleaseRow
                    key={r.id}
                    release={r}
                    expanded={expandedId === r.id}
                    busy={search.busyIds.has(r.id)}
                    grabbed={search.grabbedIds.has(r.id)}
                    onToggle={toggle}
                    onGrab={(rel) => void search.grab(rel)}
                    onConfirmGrab={setConfirmGrab}
                  />
                ))}
              </ul>
            )}
          </>
        )}
      </div>
      <ConfirmDialog
        isOpen={confirmGrab !== null}
        title="Download a rejected release?"
        confirmLabel="Grab anyway"
        onConfirm={() => {
          if (confirmGrab) void search.grab(confirmGrab);
          setConfirmGrab(null);
        }}
        onCancel={() => setConfirmGrab(null)}
      >
        {confirmGrab && confirmGrab.rejection_reasons.length > 0 ? (
          <ul className="list-disc pl-4 space-y-1 text-xs font-mono text-neutral-300">
            {confirmGrab.rejection_reasons.map((reason) => (
              <li key={reason}>{reason}</li>
            ))}
          </ul>
        ) : (
          <p className="text-xs text-neutral-300">It did not pass your profile.</p>
        )}
      </ConfirmDialog>
    </ObsidianModal>
  );
};
