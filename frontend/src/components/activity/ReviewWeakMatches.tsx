import React from 'react';
import { ArrowRight, EyeOff, RefreshCw } from 'lucide-react';
import { ListRow, StatusChip, type ListRowAction } from '@/components/ui';
import { DIFF_MARK_CLASS, DiffMark, diffPaths } from '@/components/library';
import type { LibraryHealthFinding } from '@/types/libraryHealth';
import {
  causeLabel,
  fileName,
  parentDir,
  weakMatchCompare,
  weakMatchExplanation,
  weakMatchInfo,
  weakMatchShortLabel,
} from './reviewCauses';

export interface ReviewWeakMatchesProps {
  findings: readonly LibraryHealthFinding[];
  busy: boolean;
  onRematch: (finding: LibraryHealthFinding) => void;
  onDismiss: (path: string, scope: 'file' | 'folder') => Promise<void>;
}

interface WeakMatchRowProps {
  finding: LibraryHealthFinding;
  busy: boolean;
  onRematch: (finding: LibraryHealthFinding) => void;
  onDismiss: (path: string, scope: 'file' | 'folder') => Promise<void>;
}

const WeakMatchRow: React.FC<WeakMatchRowProps> = React.memo(({ finding, busy, onRematch, onDismiss }) => {
  const info = weakMatchInfo(finding);
  const compare = weakMatchCompare(info);
  const explanation = weakMatchExplanation(info);
  const shortLabel = weakMatchShortLabel(info.reason);

  let titleNode: React.ReactNode;
  let titleText: string;
  let albumNumberNode: React.ReactNode = null;
  let albumTitleNode: React.ReactNode = null;
  let albumLengthNode: React.ReactNode = null;

  if (compare) {
    const [fileRow, albumRow] = compare.rows;
    titleText = `${albumRow.number} · ${albumRow.title}`;
    albumNumberNode = compare.differs.number
      ? <span className={DIFF_MARK_CLASS}>{albumRow.number}</span>
      : albumRow.number;
    albumTitleNode = compare.differs.title
      ? <DiffMark diff={diffPaths(fileRow.title, albumRow.title)} />
      : albumRow.title;
    albumLengthNode = compare.differs.length
      ? <span className={DIFF_MARK_CLASS}>{albumRow.length}</span>
      : albumRow.length;
    titleNode = (
      <>
        {albumNumberNode} · {albumTitleNode}
      </>
    );
  } else {
    titleText = info.title ?? fileName(finding.path);
    titleNode = titleText;
  }

  const chips = compare ? (
    <>
      {shortLabel && (
        <StatusChip tone="attention" title={explanation ?? undefined}>
          {shortLabel}
        </StatusChip>
      )}
      {compare.differs.number && (
        <StatusChip tone="neutral">Track number</StatusChip>
      )}
    </>
  ) : (
    <StatusChip tone="neutral">Weak match</StatusChip>
  );

  const sourceAndPath = (
    <div className="space-y-1 font-mono text-tiny leading-tight">
      {info.sourceName && (
        <div className="flex items-start gap-1.5 text-neutral-400">
          <span className="shrink-0 text-micro uppercase text-neutral-500 font-bold">From:</span>
          <span className="break-all whitespace-normal">{info.sourceName}</span>
        </div>
      )}
      <div className="break-all whitespace-normal text-neutral-400">{finding.path}</div>
    </div>
  );

  const details = compare ? (
    <div className="space-y-2">
      <div className="space-y-1 font-mono text-tiny leading-tight">
        <div className="flex items-start gap-1.5 text-neutral-400">
          <span className="shrink-0 text-micro uppercase text-neutral-500 font-bold">File:</span>
          <span className="min-w-0 break-words whitespace-normal">
            {compare.rows[0].number} · {compare.rows[0].title}, {compare.rows[0].length}
          </span>
        </div>
        <div className="flex items-start gap-1.5 text-[#e5a00d]/80">
          <ArrowRight className="mt-0.5 h-3 w-3 shrink-0 text-[#e5a00d]/70" />
          <span className="shrink-0 text-micro uppercase text-[#e5a00d]/80 font-bold">Album:</span>
          <span className="min-w-0 break-words whitespace-normal">
            {albumNumberNode} · {albumTitleNode}, {albumLengthNode}
          </span>
        </div>
      </div>
      {explanation && (
        <p className="text-xs text-[var(--text-secondary)]">{explanation}</p>
      )}
      {sourceAndPath}
    </div>
  ) : sourceAndPath;

  const actions: ListRowAction[] = [
    {
      key: 'rematch',
      label: 'Re-match',
      icon: <RefreshCw className="h-3 w-3" />,
      variant: 'amber',
      disabled: busy,
      onSelect: () => onRematch(finding),
    },
    {
      key: 'dismiss',
      label: 'Dismiss',
      icon: <EyeOff className="h-3 w-3" />,
      disabled: busy,
      onSelect: () => void onDismiss(finding.path, 'file'),
    },
  ];

  return (
    <ListRow
      as="div"
      title={titleNode}
      titleText={titleText}
      subtitle={parentDir(finding.path)}
      chips={chips}
      actions={actions}
      primaryActionKey="rematch"
      details={details}
    />
  );
});

WeakMatchRow.displayName = 'WeakMatchRow';

export const ReviewWeakMatches: React.FC<ReviewWeakMatchesProps> = React.memo(({ findings, busy, onRematch, onDismiss }) => {
  return (
    <section aria-label={causeLabel('weak_tag_match')} className="space-y-2">
      <h5 className="text-tiny font-bold uppercase tracking-widest font-mono text-[var(--text-secondary)]">
        {causeLabel('weak_tag_match')}
        <span className="ml-2 font-normal text-[var(--text-muted)]">{findings.length}</span>
      </h5>
      <div className="space-y-1">
        {findings.map((f) => (
          <WeakMatchRow
            key={f.id}
            finding={f}
            busy={busy}
            onRematch={onRematch}
            onDismiss={onDismiss}
          />
        ))}
      </div>
    </section>
  );
});
ReviewWeakMatches.displayName = 'ReviewWeakMatches';
