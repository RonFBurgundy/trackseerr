import React from 'react';
import { ObsidianModal, ListRow, TapeDeckButton } from '@/components/ui';
import type { TaskLastResult } from '@/types/models';

export interface TaskResultsModalProps {
  isOpen: boolean;
  onClose: () => void;
  taskId: string;
  taskName: string;
  result: TaskLastResult;
}

const fmt = (n: number): string => n.toLocaleString();

/** What the thing counted is called in the summary line. */
function nounFor(taskId: string): string {
  return taskId === 'artist_genre_rebuild' ? 'artists' : 'ids';
}

/** One plain line built from the counts of the last run. */
export function resultSummary(taskId: string, result: TaskLastResult): string {
  const noun = nounFor(taskId);
  const head = result.dry_run
    ? `Dry run: ${fmt(result.changed)} ${noun} would change`
    : `Ran: ${fmt(result.changed)} ${noun} changed`;
  const parts = [head, `${fmt(result.unchanged)} unchanged`, `${fmt(result.unresolved)} ${result.unresolved_label}`];
  if (result.not_looked_up > 0) {
    parts.push(`${fmt(result.not_looked_up)} not looked up yet (run again to continue)`);
  }
  const sources: Array<[number | undefined, string]> = [
    [result.from_albums, 'filled from album genres'],
    [result.from_files, 'from file tags'],
    [result.from_lastfm, 'from Last.fm'],
  ];
  for (const [count, label] of sources) {
    if (count) parts.push(`${fmt(count)} ${label}`);
  }
  return parts.join(', ');
}

/** Results of the last run of a dry-run-capable task: counts, before/after examples, affected smart collections. */
export const TaskResultsModal: React.FC<TaskResultsModalProps> = ({ isOpen, onClose, taskId, taskName, result }) => {
  const examples = result.examples ?? [];
  const collections = result.collections ?? [];

  return (
    <ObsidianModal
      isOpen={isOpen}
      onClose={onClose}
      title={taskName}
      subtitle={result.dry_run ? 'Last run was a dry run. Nothing was changed.' : 'Last run'}
      footer={
        <TapeDeckButton size="sm" onClick={onClose}>
          Close
        </TapeDeckButton>
      }
    >
      <div className="space-y-4 min-w-0">
        <p className="text-compact font-mono text-neutral-200 break-words">{resultSummary(taskId, result)}</p>

        {result.has_collections && (
          <p className="text-xs font-mono text-neutral-400 break-words">
            {collections.length > 0
              ? `These smart collections use a genre no artist will have: ${collections.join(', ')}`
              : 'No smart collections are affected.'}
          </p>
        )}

        {examples.length > 0 ? (
          <ul className="space-y-2">
            {examples.map((ex, i) => (
              <ListRow
                key={`${ex.name}-${i}`}
                as="li"
                title={ex.name}
                titleText={ex.name}
                subtitle={`Before: ${ex.before || '(none)'} / After: ${ex.after}`}
              />
            ))}
          </ul>
        ) : (
          <p className="text-xs font-mono text-neutral-500">No examples to show.</p>
        )}
      </div>
    </ObsidianModal>
  );
};
