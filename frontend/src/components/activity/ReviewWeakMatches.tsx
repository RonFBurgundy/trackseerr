import React, { useState } from 'react';
import { EyeOff, RefreshCw } from 'lucide-react';
import type { OverflowMenuItem } from '@/components/ui';
import { ItemCard, type FlatListColumn } from '@/components/lists';
import type { LibraryHealthFinding } from '@/types/libraryHealth';
import { causeLabel, fileName, weakMatchCompare, weakMatchExplanation, weakMatchInfo } from './reviewCauses';

export interface ReviewWeakMatchesProps {
  findings: readonly LibraryHealthFinding[];
  busy: boolean;
  onRematch: (finding: LibraryHealthFinding) => void;
  onDismiss: (path: string, scope: 'file' | 'folder') => Promise<void>;
}

export const ReviewWeakMatches: React.FC<ReviewWeakMatchesProps> = React.memo(({ findings, busy, onRematch, onDismiss }) => {
  const [expandedIds, setExpandedIds] = useState<ReadonlySet<string>>(() => new Set());

  const toggleExpand = (id: string): void => {
    setExpandedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) {
        next.delete(id);
      } else {
        next.add(id);
      }
      return next;
    });
  };

  return (
    <section aria-label={causeLabel('weak_tag_match')} className="space-y-2">
      <h5 className="text-tiny font-bold uppercase tracking-widest font-mono text-[var(--text-secondary)]">
        {causeLabel('weak_tag_match')}
        <span className="ml-2 font-normal text-[var(--text-muted)]">{findings.length}</span>
      </h5>
      <div className="rounded-[4px] border border-[#222222] overflow-hidden">
        {findings.map((f) => {
          const info = weakMatchInfo(f);
          const titleText = info.title ?? fileName(f.path);

          const titleCol: FlatListColumn<LibraryHealthFinding> = {
            key: 'title',
            label: 'Title',
            render: () => titleText,
          };

          const subCols: FlatListColumn<LibraryHealthFinding>[] = info.sourceName
            ? [
                {
                  key: 'source',
                  label: 'Source',
                  render: () => `From: ${info.sourceName}`,
                },
              ]
            : [];

          const explanation = weakMatchExplanation(info);
          const metaCols: FlatListColumn<LibraryHealthFinding>[] = explanation
            ? [
                {
                  key: 'explanation',
                  label: 'Reason',
                  render: () => explanation,
                },
              ]
            : info.strength
              ? [
                  {
                    key: 'strength',
                    label: 'Strength',
                    render: () => `(${info.strength})`,
                  },
                ]
              : [];

          const compare = weakMatchCompare(info);
          const detailsContent = compare ? (
            <div className="space-y-1.5">
              <div className="grid grid-cols-[auto_auto_minmax(0,1fr)_auto] gap-x-3 gap-y-0.5 font-mono text-tiny">
                {compare.rows.map((row) => (
                  <React.Fragment key={row.label}>
                    <span className="text-[var(--text-muted)]">{row.label}</span>
                    <span className={compare.differs.number ? 'text-[var(--accent-amber)]' : 'text-neutral-300'}>
                      {row.number}
                    </span>
                    <span
                      className={`truncate ${compare.differs.title ? 'text-[var(--accent-amber)]' : 'text-neutral-300'}`}
                      title={row.title}
                    >
                      {row.title}
                    </span>
                    <span
                      className={`text-right tabular-nums ${compare.differs.length ? 'text-[var(--accent-amber)]' : 'text-neutral-300'}`}
                    >
                      {row.length}
                    </span>
                  </React.Fragment>
                ))}
              </div>
              <div className="break-all">{f.path}</div>
            </div>
          ) : (
            <span className="break-all">{f.path}</span>
          );

          const menu: OverflowMenuItem[] = [
            {
              key: 'rematch',
              label: 'Re-match',
              icon: <RefreshCw className="h-3.5 w-3.5" />,
              highlight: true,
              disabled: busy,
              onSelect: () => onRematch(f),
            },
            {
              key: 'dismiss',
              label: 'Dismiss',
              icon: <EyeOff className="h-3.5 w-3.5" />,
              disabled: busy,
              onSelect: () => void onDismiss(f.path, 'file'),
            },
          ];

          return (
            <ItemCard
              key={f.id}
              item={f}
              title={titleCol}
              sub={subCols}
              meta={metaCols}
              details={detailsContent}
              expanded={expandedIds.has(f.id)}
              onToggleExpand={() => toggleExpand(f.id)}
              menu={menu}
              menuLabel={`Actions for ${titleText}`}
            />
          );
        })}
      </div>
    </section>
  );
});
ReviewWeakMatches.displayName = 'ReviewWeakMatches';

