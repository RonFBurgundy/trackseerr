import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Check, X, Trash2, Clock, CheckCircle2, AlertTriangle, Info, RotateCw, Search, Flag, Loader2 } from 'lucide-react';
import type { UseRequestsReturn, RequestFilter } from '@/hooks/useRequests';
import type { RequestItem } from '@/types/models';
import { MEDIA_ISSUE_TYPES, REQUEST_ISSUE_TYPES } from '@/types/models';
import {
  ConfirmDangerButton,
  ConfirmDialog,
  StatusChip,
  TabStrip,
  TapeDeckButton,
  MachinedCard,
  QuotaBadge,
  ToastBanner,
  type OverflowMenuItem,
} from '@/components/ui';
import { PageFrame } from '@/components/layout';
import { FlatList, ScrubberRail, type FlatListColumn } from '@/components/lists';
import { AdminIssuesPanel, IssueDetailModal, IssueStatusChip, MyIssuesList, ReportIssueModal, untilTime } from '@/components/issues';
import { ManualSearchModal } from '@/components/manualSearch';
import { formatRequestSourceBadge, formatSourceLabel } from '@/components/requests';
import { useToast } from '@/hooks/useToast';
import { useListSelection } from '@/hooks/useListSelection';
import { formatDate, formatTimestamp } from '@/lib';
import type { UseIssuesReturn } from '@/hooks/useIssues';
import type { AccountInfo } from '@/types/account';
import type { ManualSearchTarget } from '@/types/manualSearch';
import { QuotaBars } from '@/components/account';
import type { Navigate, RequestsSub, NavigateOptions } from '@/hooks/useAppRoute';

const noop = (): void => undefined;
const isInfoNote = (r: RequestItem): boolean =>
  r.status_reason === 'whole_release' || r.status_reason === 'unreleased' || r.status_reason === 'files_deleted';

export interface RequestsViewProps {
  /** Route sub-page: a request filter, or 'issues'. */
  sub: RequestsSub;
  onSubChange: (sub: RequestsSub, options?: NavigateOptions) => void;
  requestsHook: UseRequestsReturn;
  isAdmin?: boolean;
  canManageRequests?: boolean;
  issuesHook: UseIssuesReturn;
  /** Album modal tools opened from the admin issue queue. */
  onToggleTrackMonitored: (trackId: number | string, monitored: boolean) => Promise<void>;
  onNavigate: Navigate;
  /** Open + in-progress issue count, shown on the Issues key for admins. */
  issuesOpenCount?: number;
  /** Own issues with unseen admin activity; badge on the My issues key for non-admins. */
  issuesUnreadCount?: number;
  /** Issue open on top of the queue (`#/requests/issues/<id>`). */
  issueId?: string;
  onOpenIssue?: (id: string) => void;
  onCloseIssue?: () => void;
  currentUserId?: string;
  /** From GET /api/account; drives the per-type remaining-quota panel. */
  account?: AccountInfo | null;
}

export const RequestsView: React.FC<RequestsViewProps> = ({
  sub,
  onSubChange,
  requestsHook,
  isAdmin = false,
  canManageRequests = false,
  issuesHook,
  onToggleTrackMonitored,
  onNavigate,
  issuesOpenCount = 0,
  issuesUnreadCount = 0,
  issueId,
  onOpenIssue = noop,
  onCloseIssue = noop,
  currentUserId,
  account = null,
}) => {
  const canManage = isAdmin || canManageRequests;
  const {
    list,
    quota,
    source,
    sources,
    setSource,
    setFilter,
    approve,
    approveAll,
    approveSelected,
    rejectSelected,
    reject,
    remove,
    retry,
    refresh,
  } = requestsHook;
  const { toast, showToast } = useToast();

  const [processingId, setProcessingId] = useState<string | null>(null);
  const [approvingAll, setApprovingAll] = useState<boolean>(false);
  const [bulkBusy, setBulkBusy] = useState<boolean>(false);
  const [confirmBulkReject, setConfirmBulkReject] = useState<boolean>(false);
  const bulkBarRef = useRef<HTMLElement>(null);
  const { selected, setSelected, clear: clearSelection } = useListSelection();
  const selectable = sub === 'pending' && canManage;
  const bulkBarOpen = selectable && selected.size > 0;
  const [searchTarget, setSearchTarget] = useState<ManualSearchTarget | null>(null);
  const [reportRequest, setReportRequest] = useState<RequestItem | null>(null);
  const [viewIssueId, setViewIssueId] = useState<string | null>(null);
  const section: 'requests' | 'issues' = sub === 'issues' ? 'issues' : 'requests';

  // The request list loads through the hook's filter; keep it in step with the route.
  useEffect(() => {
    if (sub !== 'issues') setFilter(sub);
  }, [sub, setFilter]);

  // Selection never outlives the view it was made in.
  useEffect(() => {
    clearSelection();
  }, [sub, source, clearSelection]);

  const filters: Array<{ id: RequestFilter; label: string }> = [
    { id: 'all', label: 'All' },
    { id: 'pending', label: 'Pending' },
    { id: 'approved', label: 'Approved' },
    { id: 'fulfilled', label: 'Fulfilled' },
    { id: 'rejected', label: 'Rejected' },
  ];

  const requestLabel = (req: RequestItem): string => req.title || req.artist || 'request';

  const handleApprove = async (req: RequestItem) => {
    setProcessingId(req.id);
    try {
      await approve(req.id);
      showToast(`Approved "${requestLabel(req)}"`);
    } catch (err: unknown) {
      showToast(err instanceof Error ? err.message : 'Approve failed', 'error');
    } finally {
      setProcessingId(null);
    }
  };

  const handleReject = async (req: RequestItem) => {
    setProcessingId(req.id);
    try {
      await reject(req.id);
      showToast(`Rejected "${requestLabel(req)}"`);
    } catch (err: unknown) {
      showToast(err instanceof Error ? err.message : 'Reject failed', 'error');
    } finally {
      setProcessingId(null);
    }
  };

  const handleApproveAll = async () => {
    setApprovingAll(true);
    try {
      const result = await approveAll();
      const noun = result.approved === 1 ? 'request' : 'requests';
      const skipped = result.skipped > 0 ? `, ${result.skipped} already handled` : '';
      showToast(`Approved ${result.approved} ${noun}${skipped}`);
    } catch (err: unknown) {
      showToast(err instanceof Error ? err.message : 'Failed to approve requests', 'error');
    } finally {
      setApprovingAll(false);
    }
  };

  const handleBulk = async (kind: 'approve' | 'reject') => {
    const ids = Array.from(selected).map(String);
    if (ids.length === 0) return;
    setBulkBusy(true);
    try {
      if (kind === 'approve') {
        const r = await approveSelected(ids);
        showToast(`Approved ${r.approved} · ${r.skipped} skipped`);
      } else {
        const r = await rejectSelected(ids);
        showToast(`Rejected ${r.rejected} · ${r.skipped} skipped`);
      }
      clearSelection();
    } catch (err: unknown) {
      showToast(err instanceof Error ? err.message : `Failed to ${kind} requests`, 'error');
    } finally {
      setBulkBusy(false);
    }
  };

  const handleRetry = async (id: string) => {
    setProcessingId(id);
    try {
      const result = await retry(id);
      showToast(result.message, result.success ? 'ok' : 'error');
    } catch (err: unknown) {
      showToast(err instanceof Error ? err.message : 'Retry failed', 'error');
    } finally {
      setProcessingId(null);
    }
  };

  const handleRemove = async (id: string) => {
    setProcessingId(id);
    try {
      await remove(id);
    } finally {
      setProcessingId(null);
    }
  };

  const getStatusBadge = (status: RequestItem['status']) => {
    switch (status) {
      case 'approved':
        return (
          <StatusChip tone="info">
            <span className="inline-flex items-center gap-1">
              <CheckCircle2 className="h-3 w-3 shrink-0" /> Approved
            </span>
          </StatusChip>
        );
      case 'processing':
        return (
          <StatusChip tone="info">
            <span className="inline-flex items-center gap-1">
              <Loader2 className="h-3 w-3 shrink-0 animate-spin" /> Processing
            </span>
          </StatusChip>
        );
      case 'fulfilled':
      case 'available':
        return (
          <StatusChip tone="success">
            <span className="inline-flex items-center gap-1">
              <Check className="h-3 w-3 shrink-0" /> Available
            </span>
          </StatusChip>
        );
      case 'rejected':
        return (
          <StatusChip tone="error">
            <span className="inline-flex items-center gap-1">
              <X className="h-3 w-3 shrink-0" /> Rejected
            </span>
          </StatusChip>
        );
      case 'pending':
      default:
        return (
          <StatusChip tone="info">
            <span className="inline-flex items-center gap-1">
              <Clock className="h-3 w-3 shrink-0" /> Pending
            </span>
          </StatusChip>
        );
    }
  };

  const columns = useMemo<FlatListColumn<RequestItem>[]>(
    () => [
      {
        key: 'title',
        label: 'Title',
        mobile: 'title',
        render: (r) => (
          <div className="flex items-center gap-2.5 min-w-0">
            <img
              src={r.cover_url || '/placeholder.svg'}
              alt=""
              loading="lazy"
              decoding="async"
              className="h-8 w-8 rounded-[3px] object-cover border border-[#222222] shrink-0"
              onError={(e) => {
                (e.currentTarget as HTMLImageElement).src = '/placeholder.svg';
              }}
            />
            <span className="font-bold text-white truncate min-w-0" title={r.title}>
              {r.title}
            </span>
          </div>
        ),
      },
      {
        key: 'artist',
        label: 'Artist',
        mobile: 'sub',
        render: (r) => (
          <span className="truncate min-w-0" title={r.artist}>
            {r.artist}
          </span>
        ),
      },
      {
        key: 'album',
        label: 'Album',
        mobile: 'sub',
        render: (r) =>
          r.album ? (
            <span className="truncate min-w-0" title={r.album}>
              {r.album}
            </span>
          ) : null,
      },
      {
        key: 'source',
        label: 'Source',
        mobile: 'end',
        render: (r) => (
          <StatusChip tone="neutral" expandable title={formatRequestSourceBadge(r)}>
            {formatRequestSourceBadge(r)}
          </StatusChip>
        ),
      },
      {
        key: 'status',
        label: 'Status',
        mobile: 'end',
        render: (r) => getStatusBadge(r.status),
      },
      {
        key: 'created_at',
        label: 'Date',
        mobile: 'meta',
        render: (r) => (
          <span className="text-micro text-neutral-500 font-mono">
            {r.created_at ? formatDate(r.created_at) : ''}
          </span>
        ),
      },
      {
        key: 'user',
        label: 'User',
        mobile: 'meta',
        render: (r) =>
          r.username ? (
            <span className="text-micro text-neutral-500 font-mono">
              By: {r.username}
            </span>
          ) : null,
      },
      {
        key: 'message',
        label: 'Status Message',
        mobile: 'meta',
        render: (r) =>
          r.status_message ? (
            <span
              className={`inline-flex items-center gap-1 text-tiny font-mono ${
                isInfoNote(r) ? 'text-neutral-400' : 'text-amber-300'
              }`}
              role="status"
              data-reason={r.status_reason ?? undefined}
            >
              {isInfoNote(r) ? (
                <Info className="h-3 w-3 shrink-0" />
              ) : (
                <AlertTriangle className="h-3 w-3 shrink-0" />
              )}
              <span>
                {r.status_message}
                {r.next_attempt_at ? ` - next retry ${untilTime(r.next_attempt_at)}` : ''}
              </span>
            </span>
          ) : null,
      },
    ],
    []
  );

  const rowMonitor = useCallback(
    (req: RequestItem) => {
      const isBusy = processingId === req.id;
      const showApprove = canManage && req.status === 'pending';
      const canReport =
        req.status !== 'rejected' &&
        currentUserId !== undefined &&
        req.user_id === String(currentUserId);
      const existingIssue = canReport ? issuesHook.findActive(req.title, req.artist) : undefined;
      if (!showApprove && !existingIssue) return null;
      return (
        <div className="flex items-center gap-1.5 shrink-0">
          {existingIssue && <IssueStatusChip status={existingIssue.status} />}
          {showApprove && (
            <TapeDeckButton
              size="xs"
              variant="amber"
              disabled={isBusy}
              onClick={(e) => {
                e.stopPropagation();
                void handleApprove(req);
              }}
              aria-label="Approve request"
            >
              Approve
            </TapeDeckButton>
          )}
        </div>
      );
    },
    [processingId, currentUserId, issuesHook, canManage]
  );

  const rowMenu = useCallback(
    (req: RequestItem): OverflowMenuItem[] => {
      const isBusy = processingId === req.id;
      const items: OverflowMenuItem[] = [];
      if (canManage && req.status === 'pending') {
        items.push({
          key: 'approve',
          label: 'Approve',
          icon: <Check className="h-3.5 w-3.5" />,
          disabled: isBusy,
          onSelect: () => void handleApprove(req),
        });
        items.push({
          key: 'reject',
          label: 'Reject',
          icon: <X className="h-3.5 w-3.5" />,
          disabled: isBusy,
          onSelect: () => void handleReject(req),
        });
      }
      if (isAdmin && (req.status === 'approved' || req.status === 'processing')) {
        items.push({
          key: 'manual-search',
          label: 'Manual search',
          icon: <Search className="h-3.5 w-3.5" />,
          disabled: isBusy,
          onSelect: () =>
            setSearchTarget({
              artist: req.artist,
              album: req.album ?? null,
              title: req.item_type === 'album' ? null : req.title,
              itemType: req.item_type === 'album' ? 'album' : 'track',
              requestId: req.id,
            }),
        });
      }
      if (isAdmin && req.status_reason && !isInfoNote(req) && req.status !== 'pending' && req.status !== 'rejected') {
        items.push({
          key: 'retry',
          label: 'Retry now',
          icon: <RotateCw className="h-3.5 w-3.5" />,
          disabled: isBusy,
          onSelect: () => void handleRetry(req.id),
        });
      }
      if (req.status !== 'rejected' && currentUserId !== undefined && req.user_id === String(currentUserId)) {
        const existing = issuesHook.findActive(req.title, req.artist);
        items.push(
          existing
            ? {
                key: 'report',
                label: 'View your report',
                icon: <Flag className="h-3.5 w-3.5" />,
                onSelect: () => setViewIssueId(existing.id),
              }
            : {
                key: 'report',
                label: 'Report issue',
                icon: <Flag className="h-3.5 w-3.5" />,
                onSelect: () => setReportRequest(req),
              }
        );
      }
      items.push({
        key: 'delete',
        label: 'Delete',
        icon: <Trash2 className="h-3.5 w-3.5" />,
        disabled: isBusy,
        onSelect: () => void handleRemove(req.id),
      });
      return items;
    },
    [processingId, canManage, isAdmin, currentUserId, issuesHook]
  );

  const rowTone = useCallback((req: RequestItem): 'warning' | 'error' | null => {
    if (req.status === 'rejected') return 'error';
    if (req.status_reason && !isInfoNote(req)) return 'warning';
    return null;
  }, []);

  const rowDetails = useCallback((r: RequestItem): React.ReactNode | null => {
    const details: { label: string; value: string }[] = [];
    if (r.album) details.push({ label: 'Album', value: r.album });
    if (r.item_type) details.push({ label: 'Type', value: r.item_type });
    if (r.username) details.push({ label: 'Requested by', value: r.username });
    if (r.created_at) details.push({ label: 'Requested at', value: formatTimestamp(r.created_at) });
    if (r.updated_at) details.push({ label: 'Updated at', value: formatTimestamp(r.updated_at) });

    return (
      <div className="flex flex-col gap-1">
        {details.map((d) => (
          <div key={d.label}>
            <span className="text-neutral-500">{d.label}:</span> {d.value}
          </div>
        ))}
        {r.status_message && (
          <p
            className={`flex items-start gap-1.5 text-tiny font-mono mt-0.5 ${
              isInfoNote(r) ? 'text-neutral-400' : 'text-amber-300'
            }`}
            role="status"
            data-reason={r.status_reason ?? undefined}
          >
            {isInfoNote(r) ? (
              <Info className="h-3.5 w-3.5 shrink-0 mt-px" />
            ) : (
              <AlertTriangle className="h-3.5 w-3.5 shrink-0 mt-px" />
            )}
            <span>
              {r.status_message}
              {r.next_attempt_at ? ` - next retry ${untilTime(r.next_attempt_at)}` : ''}
            </span>
          </p>
        )}
      </div>
    );
  }, []);

  const getKey = useCallback((r: RequestItem) => r.id, []);
  const rowMenuLabel = useCallback((r: RequestItem) => `Actions for ${r.title || r.artist || 'request'}`, []);

  useEffect(() => {
    const el = bulkBarRef.current;
    if (!bulkBarOpen || !el) return undefined;
    const root = document.documentElement;
    const publish = (): void => root.style.setProperty('--bulk-sheet-offset', `${el.offsetHeight}px`);
    publish();
    const observer = new ResizeObserver(publish);
    observer.observe(el);
    return () => {
      observer.disconnect();
      root.style.removeProperty('--bulk-sheet-offset');
    };
  }, [bulkBarOpen]);

  return (
    <PageFrame
      bodyClassName="space-y-4"
      inlineActions={section === 'requests'}
      nav={
        <TabStrip fill aria-label="Request status filters">
          {filters.map((f) => (
            <TapeDeckButton
              key={f.id}
              size="sm"
              active={sub === f.id}
              onClick={() => onSubChange(f.id)}
            >
              {f.label}
            </TapeDeckButton>
          ))}
          <TapeDeckButton
            size="sm"
            active={section === 'issues'}
            onClick={() => onSubChange('issues')}
          >
            {isAdmin ? 'Issues' : 'My issues'}
            {isAdmin
              ? issuesOpenCount > 0 && (
                  <span
                    className="ml-1.5 px-1 rounded-[3px] bg-[var(--accent-amber)] text-micro font-mono font-bold text-black"
                    aria-label={`${issuesOpenCount} open issues`}
                  >
                    {issuesOpenCount}
                  </span>
                )
              : issuesUnreadCount > 0 && (
                  <span
                    className="ml-1.5 px-1 rounded-[3px] bg-[var(--accent-amber)] text-micro font-mono font-bold text-black"
                    aria-label={`${issuesUnreadCount} with new activity`}
                  >
                    {issuesUnreadCount}
                  </span>
                )}
          </TapeDeckButton>
        </TabStrip>
      }
      actions={
        section === 'requests' ? (
          <div className="flex items-center gap-2 sm:flex-wrap">
            {sub === 'pending' && canManage && list.total > 0 && (
              <ConfirmDangerButton
                icon={<Check className="h-3.5 w-3.5" />}
                idleLabel={`Approve all (${list.total})`}
                ariaLabel="Approve all pending requests"
                confirmLabel="Approve"
                collapseLabel
                disabled={approvingAll}
                onConfirm={() => void handleApproveAll()}
              />
            )}
            {selectable && selected.size > 0 && (
              <div className="hidden sm:flex items-center gap-2">
                <TapeDeckButton
                  size="sm"
                  variant="amber"
                  disabled={bulkBusy}
                  onClick={() => void handleBulk('approve')}
                  icon={<Check className="h-3.5 w-3.5" />}
                >
                  Approve selected ({selected.size})
                </TapeDeckButton>
                <ConfirmDangerButton
                  icon={<X className="h-3.5 w-3.5" />}
                  idleLabel={`Reject selected (${selected.size})`}
                  ariaLabel="Reject selected requests"
                  confirmLabel="Reject"
                  collapseLabel={false}
                  disabled={bulkBusy}
                  onConfirm={() => void handleBulk('reject')}
                />
              </div>
            )}
            <TabStrip aria-label="Request source filters" className="min-w-0 flex-1 sm:flex-none">
              <TapeDeckButton
                size="sm"
                active={source === 'all' || !source}
                onClick={() => setSource('all')}
              >
                All sources
              </TapeDeckButton>
              {sources.map((s) => (
                <TapeDeckButton
                  key={s.source}
                  size="sm"
                  active={source === s.source}
                  onClick={() => setSource(s.source)}
                >
                  {formatSourceLabel(s.source)}{' '}
                  <span className="text-micro font-mono opacity-70">({s.count})</span>
                </TapeDeckButton>
              ))}
            </TabStrip>
          </div>
        ) : undefined
      }
    >
      {toast && <ToastBanner message={toast.message} tone={toast.tone} />}
      {!account && quota && <QuotaBadge quota={quota} />}

      {account && (
        <MachinedCard className="p-3 sm:p-4">
          <QuotaBars account={account} isAdmin={isAdmin} compact />
          <p className="mt-2 text-tiny font-mono text-[var(--text-muted)]">
            Remaining requests per type over a rolling {account.quotas.window_days} days.
          </p>
        </MachinedCard>
      )}

      {section === 'issues' &&
        (isAdmin ? (
          <AdminIssuesPanel
            issueId={issueId}
            onOpenIssue={onOpenIssue}
            onCloseIssue={onCloseIssue}
            onToast={showToast}
            issuesHook={issuesHook}
            onToggleTrackMonitored={onToggleTrackMonitored}
            onNavigate={onNavigate}
          />
        ) : (
          <MyIssuesList issuesHook={issuesHook} currentUserId={currentUserId} />
        ))}

      {section === 'requests' && (
        <div className="space-y-2">
          <div className="flex items-center justify-between text-xs font-mono text-neutral-400">
            <span>{list.total} {list.total === 1 ? 'request' : 'requests'}</span>
          </div>

          <FlatList<RequestItem>
            ariaLabel="Requests"
            columns={columns}
            list={list}
            getKey={getKey}
            selectedKeys={selectable ? selected : undefined}
            onSelectedKeysChange={selectable ? setSelected : undefined}
            sortKey="created_at"
            sortDir="desc"
            onSortChange={() => undefined}
            layout="card"
            hideMobileSortBar
            rowMenu={rowMenu}
            rowMenuLabel={rowMenuLabel}
            rowMonitor={rowMonitor}
            rowDetails={rowDetails}
            rowTone={rowTone}
            emptyMessage="No requests in this queue."
            rail={<ScrubberRail groups={requestsHook.index.groups} pending={requestsHook.index.pending} ariaLabel="Jump to date" />}
          />
        </div>
      )}
      <ManualSearchModal
        target={searchTarget}
        onClose={() => setSearchTarget(null)}
        onToast={showToast}
        onGrabbed={() => void refresh()}
      />
      <ReportIssueModal
        isOpen={reportRequest !== null}
        onClose={() => setReportRequest(null)}
        mediaTitle={reportRequest?.title ?? ''}
        artist={reportRequest?.artist ?? ''}
        reference={reportRequest ? { requestId: String(reportRequest.id) } : undefined}
        types={
          reportRequest && (reportRequest.status === 'fulfilled' || reportRequest.status === 'available')
            ? MEDIA_ISSUE_TYPES
            : REQUEST_ISSUE_TYPES
        }
        isAdmin={isAdmin}
        onSubmit={issuesHook.submit}
      />
      {bulkBarOpen && <div aria-hidden="true" className="sm:hidden" style={{ height: 'var(--bulk-sheet-offset, 0px)' }} />}
      {bulkBarOpen && (
        <section
          ref={bulkBarRef}
          aria-label="Bulk request actions"
          style={{ bottom: 'var(--player-offset, 0px)' }}
          className="fixed inset-x-0 z-30 flex items-center justify-between gap-2 border-t border-[#2a2a2a] bg-[#121212] p-2 pb-safe shadow-[0_-6px_16px_rgba(0,0,0,0.7)] sm:hidden"
        >
          <span className="min-w-0 truncate text-xs font-mono font-bold uppercase text-[#e5a00d]">
            {selected.size} selected
          </span>
          <div className="flex shrink-0 items-center gap-1.5">
            <TapeDeckButton
              size="sm"
              variant="amber"
              disabled={bulkBusy}
              onClick={() => void handleBulk('approve')}
              icon={<Check className="h-3.5 w-3.5" />}
            >
              Approve
            </TapeDeckButton>
            <TapeDeckButton
              size="sm"
              disabled={bulkBusy}
              onClick={() => setConfirmBulkReject(true)}
              icon={<X className="h-3.5 w-3.5" />}
              aria-label="Reject selected requests"
            >
              Reject
            </TapeDeckButton>
            <TapeDeckButton size="sm" disabled={bulkBusy} onClick={clearSelection}>
              Clear
            </TapeDeckButton>
          </div>
        </section>
      )}
      <ConfirmDialog
        isOpen={confirmBulkReject}
        title="Reject requests"
        confirmLabel="Reject"
        busy={bulkBusy}
        onConfirm={() => {
          setConfirmBulkReject(false);
          void handleBulk('reject');
        }}
        onCancel={() => setConfirmBulkReject(false)}
      >
        <p className="font-mono text-xs text-white">
          {`Reject ${selected.size} selected ${selected.size === 1 ? 'request' : 'requests'}?`}
        </p>
      </ConfirmDialog>
      <IssueDetailModal
        issueId={viewIssueId}
        isAdmin={isAdmin}
        onClose={() => setViewIssueId(null)}
        onChanged={(changed) => {
          if (changed) issuesHook.patch(changed);
          else void issuesHook.refresh();
        }}
      />
    </PageFrame>
  );
};
