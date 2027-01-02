import React from 'react';
import { Ticket } from 'lucide-react';
import type { ConcertShow } from '@/types/concerts';
import { showHeadliner, showPlace } from '@/components/concerts/showFormat';

export interface CalendarShowChipProps {
  show: ConcertShow;
  onClick: (show: ConcertShow) => void;
}

/** A saved concert on its day: same chip frame as an album, with a ticket icon and the pink out-link tone. */
export const CalendarShowChip: React.FC<CalendarShowChipProps> = ({ show, onClick }) => {
  const headliner = showHeadliner(show);
  const place = showPlace(show);
  return (
    <button
      type="button"
      onClick={() => onClick(show)}
      title={place ? `${headliner} - ${place}` : headliner}
      className="group flex w-full items-center gap-1.5 overflow-hidden rounded-[3px] border border-l-2 border-ink-22 border-l-c-ba478f bg-ink-12 px-1.5 py-1 text-left text-xs transition-colors duration-100 hover:border-[var(--border-hover)] hover:border-l-c-ba478f hover:bg-ink-1a select-none"
    >
      <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-[2px] border border-c-ba478f/40 bg-c-ba478f/20 text-c-e599cf">
        <Ticket className="h-3 w-3" />
      </span>
      <span className="min-w-0 flex-1 truncate font-semibold text-white">{headliner}</span>
    </button>
  );
};
