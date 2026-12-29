import React, { useState } from 'react';
import { CalendarCheck, Info, Ticket } from 'lucide-react';
import type { ConcertShow } from '@/types/concerts';
import { MachinedCard, StatusChip, TapeDeckButton } from '@/components/ui';
import { formatSpineDate } from '@/components/discovery/spineDate';
import { ShowDetailModal } from './ShowDetailModal';
import { OUT_LINK_CLASS, formatShowDate, showHeadliner, showLinkLabel, showPlace } from './showFormat';

export interface ShowCardProps {
  show: ConcertShow;
  onToggleSaved: (show: ConcertShow) => void | Promise<void>;
  onToast?: (message: string, tone?: 'ok' | 'error') => void;
  className?: string;
}

export const ShowCard: React.FC<ShowCardProps> = React.memo(({ show, onToggleSaved, onToast, className = '' }) => {
  const [open, setOpen] = useState(false);
  const headliner = showHeadliner(show);
  const place = showPlace(show);
  const acts = show.support_acts ?? [];
  const supportLine =
    acts.length === 0 ? '' : `With ${acts.slice(0, 2).join(', ')}${acts.length > 2 ? ` +${acts.length - 2}` : ''}`;
  const supportFull = acts.length === 0 ? '' : `With ${acts.join(', ')}`;

  return (
    <>
      <MachinedCard
        interactive
        className={`flex flex-col overflow-hidden ${className}`}
      >
        <button
          type="button"
          onClick={() => setOpen(true)}
          aria-label={`Show details for ${headliner}`}
          className="flex flex-1 flex-col text-left cursor-pointer focus:outline-none focus-visible:ring-1 focus-visible:ring-[#e5a00d]"
        >
          <div className="relative aspect-square w-full bg-[#1c1c1c] overflow-hidden flex">
          <StatusChip
            tone="neutral"
            solid
            title={formatShowDate(show.local_date)}
            className="w-[13px] sm:w-[14px] !h-full !gap-0 shrink-0 rounded-none border-0 border-r border-black/35 !px-0 !py-0 justify-center overflow-hidden [&>span]:p-0 [&>span]:w-full [&>span]:h-full [&>span]:items-center [&>span]:justify-center [&>span]:gap-0"
          >
            <span className="[writing-mode:vertical-rl] rotate-180 uppercase font-mono font-bold text-[11px] sm:text-[12px] tracking-wider whitespace-nowrap leading-none overflow-hidden text-ellipsis max-h-full">
              {formatSpineDate(show.local_date) ?? formatShowDate(show.local_date)}
            </span>
          </StatusChip>
          <div className="relative flex-1 min-w-0 h-full overflow-hidden">
          {show.image_url ? (
            <img
              src={show.image_url}
              alt={headliner}
              width={240}
              height={240}
              loading="lazy"
              decoding="async"
              className="h-full w-full object-cover"
            />
          ) : (
            <div className="flex h-full w-full items-center justify-center bg-[#151515]">
              <Ticket className="h-10 w-10 text-neutral-600" />
            </div>
          )}
          {show.saved && (
            <span
              className="absolute right-2 top-2 rounded-[2px] bg-black/80 p-1 text-white"
              aria-label="On your calendar"
              role="img"
            >
              <CalendarCheck className="h-3.5 w-3.5" />
            </span>
          )}
          </div>
          </div>
          <div className="w-full min-w-0 p-3 pb-2">
            <h3 className="truncate text-xs font-bold text-white sm:text-sm" title={headliner}>
              {headliner}
            </h3>
            {place && (
              <p className="truncate text-tiny text-neutral-400 sm:text-xs" title={place}>
                {place}
              </p>
            )}
            {show.reason && (
              <p className="line-clamp-2 min-w-0 break-words text-micro text-neutral-500 sm:text-tiny" title={show.reason}>
                {show.reason}
              </p>
            )}
            {supportLine && (
              <p className="line-clamp-2 min-w-0 break-words text-micro text-neutral-400 sm:text-tiny" title={supportFull}>
                {supportLine}
              </p>
            )}
          </div>
        </button>

        <div className="px-3 pb-3">
          {show.ticket_url ? (
            <a
              href={show.ticket_url}
              target="_blank"
              rel="noopener noreferrer"
              className={`${OUT_LINK_CLASS} w-full min-w-0 !px-2 whitespace-nowrap tracking-normal`}
            >
              <Ticket className="h-3.5 w-3.5 shrink-0" />
              {showLinkLabel(show)}
            </a>
          ) : (
            <TapeDeckButton
              type="button"
              size="sm"
              className="w-full"
              onClick={() => setOpen(true)}
              icon={<Info className="h-3.5 w-3.5" />}
            >
              Details
            </TapeDeckButton>
          )}
        </div>
      </MachinedCard>
      <ShowDetailModal
        show={open ? show : null}
        onClose={() => setOpen(false)}
        onToggleSaved={onToggleSaved}
        onToast={onToast}
      />
    </>
  );
});

ShowCard.displayName = 'ShowCard';
