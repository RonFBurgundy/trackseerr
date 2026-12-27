import React, { useState } from 'react';
import { ExternalLink, Loader2, Trash2 } from 'lucide-react';
import { ConfirmDialog, FormField, inputClass, TapeDeckButton } from '@/components/ui';
import { routeToHash } from '@/hooks/useAppRoute';
import { useTrackAliasForIssue } from '@/hooks/useTrackAliasForIssue';
import type { Issue, IssueAction, IssueStatus } from '@/types/models';
import { ISSUE_ACTION_LABELS, ISSUE_STATUS_LABELS } from '@/types/models';

const STATUSES: readonly IssueStatus[] = ['open', 'in_progress', 'resolved', 'wont_fix'];
/** Display order of the fix actions. */
const ACTION_ORDER: readonly IssueAction[] = ['retry_request', 'research', 'blocklist_and_research', 'rematch'];

export interface AdminIssueControlsProps {
  issue: Issue;
  busy: boolean;
  /** The action currently running, if any. */
  runningAction: string | null;
  onStatus: (status: IssueStatus) => void;
  onAction: (action: IssueAction) => void;
  onDelete: () => void;
  /** Fired after a playlist track match was approved or rejected, so the issue and thread reload. */
  onAliasDecided?: () => void;
  /** When given, the library album link opens the album on top of the queue instead of navigating away. */
  onOpenAlbum?: (albumId: string) => void;
}

/** Admin-only panel: status control, the fix actions the server offers for this issue, library/request links, delete. */
export const AdminIssueControls: React.FC<AdminIssueControlsProps> = ({ issue, busy, runningAction, onStatus, onAction, onDelete, onAliasDecided, onOpenAlbum }) => {
  const [confirmAction, setConfirmAction] = useState<IssueAction | null>(null);
  const [confirmDelete, setConfirmDelete] = useState<boolean>(false);
  const offered = issue.available_actions ?? [];
  const actions = ACTION_ORDER.filter((a) => offered.includes(a));
  const acting = runningAction !== null;
  const aliasState = useTrackAliasForIssue(issue.id, issue.issue_type === 'playlist_match');
  const { alias } = aliasState;

  const request = (action: IssueAction): void => {
    if (action === 'blocklist_and_research') setConfirmAction(action);
    else onAction(action);
  };

  return (
    <section aria-label="Admin controls" className="space-y-3 p-3 rounded-[4px] border border-[var(--border-default)] bg-[var(--bg-surface-elevated)]">
      <FormField label="Status" name="issue-status">
        <select
          value={issue.status}
          disabled={busy || acting}
          onChange={(e) => {
            const next = STATUSES.find((s) => s === e.target.value);
            if (next && next !== issue.status) onStatus(next);
          }}
          className={inputClass}
        >
          {STATUSES.map((s) => (
            <option key={s} value={s}>
              {ISSUE_STATUS_LABELS[s]}
            </option>
          ))}
        </select>
      </FormField>

      {alias && (
        <div className="space-y-2 p-2.5 rounded-[3px] border border-amber/40 bg-amber/10" role="group" aria-label="Suggested track match">
          <p className="text-xs font-mono text-[var(--text-primary)] break-words">
            Spotify: {alias.source_artist} - {alias.source_title}
            {' \u2192 '}
            Library: {alias.target_artist ?? ''} - {alias.target_title ?? ''}
          </p>
          <div className="flex flex-wrap gap-2">
            <TapeDeckButton
              size="sm"
              variant="amber"
              disabled={busy || acting || aliasState.busy}
              onClick={() => void aliasState.decide('approve').then((ok) => ok && onAliasDecided?.())}
            >
              Approve match
            </TapeDeckButton>
            <TapeDeckButton
              size="sm"
              disabled={busy || acting || aliasState.busy}
              onClick={() => void aliasState.decide('reject').then((ok) => ok && onAliasDecided?.())}
            >
              Reject
            </TapeDeckButton>
          </div>
        </div>
      )}
      {aliasState.error && (
        <p role="alert" className="text-xs font-mono text-[var(--status-error)]">
          {aliasState.error}
        </p>
      )}

      {actions.length > 0 && (
        <div className="flex flex-wrap gap-2" role="group" aria-label="Fix actions">
          {actions.map((a) => (
            <TapeDeckButton
              key={a}
              size="sm"
              variant={a === 'blocklist_and_research' ? 'danger' : 'default'}
              disabled={busy || acting}
              onClick={() => request(a)}
              icon={runningAction === a ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : undefined}
            >
              {ISSUE_ACTION_LABELS[a]}
            </TapeDeckButton>
          ))}
        </div>
      )}

      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap gap-3 text-xs font-mono">
          {issue.request_id && (
            <a href={routeToHash({ tab: 'requests', sub: 'all' })} className="inline-flex items-center gap-1 text-[var(--accent-amber)] hover:underline">
              <ExternalLink className="h-3 w-3" aria-hidden="true" /> Request #{issue.request_id}
            </a>
          )}
          {issue.album_id && onOpenAlbum && (
            <button
              type="button"
              onClick={() => onOpenAlbum(issue.album_id ?? '')}
              className="inline-flex items-center gap-1 text-[var(--accent-amber)] hover:underline"
            >
              <ExternalLink className="h-3 w-3" aria-hidden="true" /> Library album
            </button>
          )}
          {issue.album_id && !onOpenAlbum && (
            <a
              href={routeToHash({ tab: 'library', sub: 'albums', detail: { albumId: issue.album_id } })}
              className="inline-flex items-center gap-1 text-[var(--accent-amber)] hover:underline"
            >
              <ExternalLink className="h-3 w-3" aria-hidden="true" /> Library album
            </a>
          )}
        </div>
        <TapeDeckButton size="sm" variant="danger" disabled={busy || acting} onClick={() => setConfirmDelete(true)} icon={<Trash2 className="h-3.5 w-3.5" />}>
          Delete
        </TapeDeckButton>
      </div>

      <ConfirmDialog
        isOpen={confirmAction !== null}
        title="Blocklist and search again"
        confirmLabel="Blocklist & search"
        onCancel={() => setConfirmAction(null)}
        onConfirm={() => {
          const action = confirmAction;
          setConfirmAction(null);
          if (action) onAction(action);
        }}
      >
        This blocklists the release currently imported for this album so it is not grabbed again, then searches for a replacement. The existing files stay until a replacement is imported.
      </ConfirmDialog>
      <ConfirmDialog
        isOpen={confirmDelete}
        title="Delete issue"
        confirmLabel="Delete"
        onCancel={() => setConfirmDelete(false)}
        onConfirm={() => {
          setConfirmDelete(false);
          onDelete();
        }}
      >
        Permanently delete this issue and its comments? This cannot be undone.
      </ConfirmDialog>
    </section>
  );
};
