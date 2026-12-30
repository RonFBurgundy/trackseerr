import { useCallback, useState } from 'react';
import { errorMessage } from '@/services/apiClient';
import { addIssueComment, getIssues, updateIssue } from '@/services/issueService';
import type { Issue } from '@/types/models';

export interface CloseIssuesScope {
  trackId?: string;
  albumId?: string;
}

export interface UseCloseIssuesPromptReturn {
  check: (scope: CloseIssuesScope) => Promise<void>;
  pending: Issue[];
  comment: string;
  setComment: (comment: string) => void;
  busy: boolean;
  closeAll: () => Promise<void>;
  dismiss: () => void;
}

export function useCloseIssuesPrompt(
  isAdmin: boolean,
  onToast: (msg: string, tone?: 'ok' | 'error') => void
): UseCloseIssuesPromptReturn {
  const [pending, setPending] = useState<Issue[]>([]);
  const [comment, setComment] = useState<string>('');
  const [busy, setBusy] = useState<boolean>(false);

  const check = useCallback(
    async (scope: CloseIssuesScope): Promise<void> => {
      if (!isAdmin) return;
      const track_id = scope.trackId;
      const album_id = scope.albumId;
      if (!track_id && !album_id) return;
      try {
        const [openIssues, inProgressIssues] = await Promise.all([
          getIssues({ status: 'open', track_id, album_id }),
          getIssues({ status: 'in_progress', track_id, album_id }),
        ]);
        const byId = new Map<string, Issue>();
        for (const issue of [...openIssues, ...inProgressIssues]) {
          byId.set(issue.id, issue);
        }
        setPending(Array.from(byId.values()));
        setComment('');
      } catch {
        // Silent: the fix itself succeeded.
      }
    },
    [isAdmin]
  );

  const dismiss = useCallback((): void => {
    setPending([]);
    setComment('');
  }, []);

  const closeAll = useCallback(async (): Promise<void> => {
    if (pending.length === 0 || busy) return;
    setBusy(true);
    const trimmed = comment.trim();
    try {
      for (const issue of pending) {
        if (trimmed) {
          await addIssueComment(issue.id, trimmed);
        }
        await updateIssue(issue.id, { status: 'resolved' });
      }
      const count = pending.length;
      onToast(`Closed ${count} ${count === 1 ? 'issue' : 'issues'}`, 'ok');
      setPending([]);
      setComment('');
    } catch (err: unknown) {
      onToast(errorMessage(err, 'Failed to close issues'), 'error');
    } finally {
      setBusy(false);
    }
  }, [pending, busy, comment, onToast]);

  return { check, pending, comment, setComment, busy, closeAll, dismiss };
}
