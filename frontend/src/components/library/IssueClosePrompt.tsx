import React from 'react';
import { ConfirmDialog, FormField, inputClass } from '@/components/ui';
import { ISSUE_TYPE_LABELS, type Issue } from '@/types/models';

export interface IssueClosePromptProps {
  pending: Issue[];
  comment: string;
  onCommentChange: (value: string) => void;
  busy: boolean;
  onConfirm: () => void;
  onDismiss: () => void;
}

export const IssueClosePrompt: React.FC<IssueClosePromptProps> = ({
  pending,
  comment,
  onCommentChange,
  busy,
  onConfirm,
  onDismiss,
}) => {
  const count = pending.length;
  const isPlural = count !== 1;
  const title = isPlural ? `Close ${count} open issues?` : 'Close the open issue?';
  const confirmLabel = isPlural ? 'Close issues' : 'Close issue';

  return (
    <ConfirmDialog
      isOpen={count > 0}
      title={title}
      confirmLabel={confirmLabel}
      cancelLabel="Leave open"
      onConfirm={onConfirm}
      onCancel={onDismiss}
      busy={busy}
    >
      <div className="space-y-3">
        <ul className="space-y-1.5 text-xs text-[var(--text-secondary)]">
          {pending.map((issue) => (
            <li key={issue.id} className="flex items-baseline justify-between gap-2 border-b border-[var(--border-subtle)] pb-1 last:border-b-0 last:pb-0">
              <span className="truncate font-medium text-[var(--text-primary)]">{issue.media_title}</span>
              <span className="shrink-0 font-mono text-tiny text-[var(--text-muted)]">
                {ISSUE_TYPE_LABELS[issue.issue_type]}
              </span>
            </li>
          ))}
        </ul>
        <FormField label="Comment (optional)" name="comment">
          <textarea
            id="issue-close-comment"
            name="comment"
            value={comment}
            onChange={(e) => onCommentChange(e.target.value)}
            disabled={busy}
            rows={3}
            className={`${inputClass} resize-y`}
          />
        </FormField>
      </div>
    </ConfirmDialog>
  );
};
