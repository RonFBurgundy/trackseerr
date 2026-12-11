import React, { useCallback } from 'react';
import { CalendarCheck, CalendarPlus, Download, ExternalLink, Ticket } from 'lucide-react';
import type { ConcertShow } from '@/types/concerts';
import { MachinedCard, OverflowMenu, TapeDeckButton, type OverflowMenuItem } from '@/components/ui';
import { downloadShowCalendar } from '@/services/concertService';
import { errorMessage } from '@/services/apiClient';
import {
  OUT_LINK_CLASS,
  formatDistance,
  formatShowDate,
  providerLabel,
  showHeadliner,
  showLinkLabel,
  showPlace,
} from './showFormat';

export interface ShowCardProps {
  show: ConcertShow;
  onToggleSaved: (show: ConcertShow) => void;
  onToast?: (message: string, tone?: 'ok' | 'error') => void;
  className?: string;
}

export const ShowCard: React.FC<ShowCardProps> = React.memo(({ show, onToggleSaved, onToast, className = '' }) => {
  const headliner = showHeadliner(show);
  const distance = formatDistance(show.distance_km);
  const place = showPlace(show);

  const handleDownload = useCallback(async (): Promise<void> => {
    try {
      await downloadShowCalendar(show.id);
    } catch (err: unknown) {
      onToast?.(errorMessage(err, 'Could not download the calendar file'), 'error');
    }
  }, [show.id, onToast]);

  const menuItems: OverflowMenuItem[] = [
    {
      key: 'ics',
      label: 'Download calendar file',
      icon: <Download className="h-3.5 w-3.5" />,
      onSelect: () => void handleDownload(),
    },
  ];

  return (
    <MachinedCard className={`flex flex-col overflow-hidden [container-type:inline-size] ${className}`}>
      <div className="relative aspect-square w-full bg-[#1c1c1c] overflow-hidden">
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
        <span className="absolute left-2 top-2 rounded-[2px] bg-black/80 px-2 py-0.5 font-mono text-micro font-bold uppercase tracking-wider text-white">
          {formatShowDate(show.local_date)}
        </span>
      </div>

      <div className="flex flex-1 flex-col justify-between gap-2 p-3">
        <div className="min-w-0">
          <h3 className="truncate text-xs font-bold text-white sm:text-sm" title={headliner}>
            {headliner}
          </h3>
          {place && (
            <p className="truncate text-tiny text-neutral-400 sm:text-xs" title={place}>
              {place}
            </p>
          )}
          <p className="truncate font-mono text-micro text-neutral-500">
            {[distance, providerLabel(show.provider)].filter(Boolean).join(' · ')}
          </p>
        </div>

        <div className="flex flex-col gap-1.5">
          {show.ticket_url && (
            <a href={show.ticket_url} target="_blank" rel="noopener noreferrer" className={`${OUT_LINK_CLASS} w-full min-w-0`}>
              <ExternalLink className="h-3.5 w-3.5 shrink-0" />
              <span className="min-w-0 truncate">{showLinkLabel(show)}</span>
            </a>
          )}
          <div className="flex min-w-0 items-center gap-1.5">
            <TapeDeckButton
              type="button"
              size="sm"
              variant={show.saved ? 'default' : 'amber'}
              aria-pressed={show.saved}
              onClick={() => onToggleSaved(show)}
              className="min-w-0 flex-1 overflow-hidden whitespace-nowrap !px-1"
              aria-label={show.saved ? 'Remove from calendar' : 'Add to calendar'}
              title={show.saved ? 'Remove from calendar' : 'Add to calendar'}
              icon={show.saved ? <CalendarCheck className="h-3.5 w-3.5" /> : <CalendarPlus className="h-3.5 w-3.5" />}
            >
              <span className="hidden truncate [@container(min-width:9.5rem)]:inline">
                {show.saved ? 'Saved' : 'Calendar'}
              </span>
            </TapeDeckButton>
            <OverflowMenu items={menuItems} label={`More actions for ${headliner}`} />
          </div>
        </div>
      </div>
    </MachinedCard>
  );
});

ShowCard.displayName = 'ShowCard';
