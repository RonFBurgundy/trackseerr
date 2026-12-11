import React from 'react';
import { CalendarMinus, ExternalLink } from 'lucide-react';
import type { ConcertShow } from '@/types/concerts';
import { ObsidianModal, TapeDeckButton } from '@/components/ui';
import {
  OUT_LINK_CLASS,
  formatDistance,
  formatShowDate,
  providerLabel,
  showHeadliner,
  showLinkLabel,
  showPlace,
} from '@/components/concerts/showFormat';

export interface CalendarShowDetailProps {
  show: ConcertShow | null;
  onClose: () => void;
  onRemove: (show: ConcertShow) => void;
}

export const CalendarShowDetail: React.FC<CalendarShowDetailProps> = ({ show, onClose, onRemove }) => {
  if (!show) return null;
  const place = showPlace(show);
  const distance = formatDistance(show.distance_km);
  return (
    <ObsidianModal
      isOpen
      onClose={onClose}
      title={showHeadliner(show)}
      subtitle={formatShowDate(show.local_date)}
      maxWidth="sm:max-w-md"
    >
      <div className="space-y-3 py-2">
        <div className="space-y-0.5 text-sm text-neutral-300">
          {show.name !== showHeadliner(show) && <p className="text-white">{show.name}</p>}
          {place && <p>{place}</p>}
          <p className="font-mono text-xs text-neutral-500">
            {[distance, providerLabel(show.provider)].filter(Boolean).join(' · ')}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2 [&>*]:max-w-full">
          {show.ticket_url && (
            <a href={show.ticket_url} target="_blank" rel="noopener noreferrer" className={OUT_LINK_CLASS}>
              <ExternalLink className="h-3.5 w-3.5" />
              {showLinkLabel(show)}
            </a>
          )}
          <TapeDeckButton
            type="button"
            size="sm"
            onClick={() => {
              onRemove(show);
              onClose();
            }}
            icon={<CalendarMinus className="h-3.5 w-3.5" />}
          >
            Remove from calendar
          </TapeDeckButton>
        </div>
      </div>
    </ObsidianModal>
  );
};
