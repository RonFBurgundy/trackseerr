import React from 'react';
import { PageActionsPortal } from '@/components/layout';
import { SourceBadge } from './SourceBadge';

export interface ListPanelProps {
  title: string;
  description?: string;
  mode: string | null;
  total: number;
  /** Left-aligned filters, search, and sorts in the page frame's actions row. */
  filters?: React.ReactNode;
  /** Right-aligned action buttons in the page frame's actions row. */
  actions?: React.ReactNode;
  children: React.ReactNode;
}

/** Header strip shared by the Activity and Wanted lists: title, count, source indicator, toolbar. */
export const ListPanel: React.FC<ListPanelProps> = ({
  title,
  description,
  mode,
  total,
  filters,
  actions,
  children,
}) => (
  <section className="space-y-3">
    {(filters || actions) && (
      <PageActionsPortal>
        <div className="flex items-center gap-2 min-w-0 w-full">
          <div className="flex min-w-0 flex-1 items-center gap-2">{filters}</div>
          {actions && <div className="ml-auto flex shrink-0 items-center gap-2">{actions}</div>}
        </div>
      </PageActionsPortal>
    )}
    <div className="min-w-0">
      <div className="min-w-0">
        <h4 className="text-sm font-bold uppercase font-mono text-white">
          {title}
          <span className="ml-2 text-neutral-500 font-normal">{total}</span>
        </h4>
        {description && <p className="text-xs text-neutral-400 font-mono mt-0.5">{description}</p>}
        <div className="mt-1">
          <SourceBadge mode={mode} />
        </div>
      </div>
    </div>
    {children}
  </section>
);
