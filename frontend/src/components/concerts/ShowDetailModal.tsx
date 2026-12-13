import React, { useCallback, useState } from 'react';
import { CalendarCheck, CalendarPlus, Download, Loader2, Ticket } from 'lucide-react';
import type { ConcertShow } from '@/types/concerts';
import { ObsidianModal, TapeDeckButton } from '@/components/ui';
import { downloadShowCalendar } from '@/services/concertService';
import { errorMessage } from '@/services/apiClient';
import {
  OUT_LINK_CLASS,
  formatDistance,
  formatShowDate,
  providerLabel,
  showHeadliner,
  showLinkLabel,
  showStartTime,
} from './showFormat';

export interface ShowDetailModalProps {
  show: ConcertShow | null;
  onClose: () => void;
  onToggleSaved: (show: ConcertShow) => void | Promise<void>;
  onToast?: (message: string, tone?: 'ok' | 'error') => void;
}

export const ShowDetailModal: React.FC<ShowDetailModalProps> = ({ show, onClose, onToggleSaved, onToast }) => {
  const showId = show?.id ?? null;
  const [downloading, setDownloading] = useState<boolean>(false);
  const [saving, setSaving] = useState<boolean>(false);

  const handleDownload = useCallback(async (): Promise<void> => {
    if (showId === null || downloading) return;
    setDownloading(true);
    try {
      await downloadShowCalendar(showId);
    } catch (err: unknown) {
      onToast?.(errorMessage(err, 'Could not download the calendar file'), 'error');
    } finally {
      setDownloading(false);
    }
  }, [showId, downloading, onToast]);

  const handleToggleSaved = useCallback(async (): Promise<void> => {
    if (!show || saving) return;
    setSaving(true);
    try {
      await Promise.resolve(onToggleSaved(show));
    } finally {
      setSaving(false);
    }
  }, [show, saving, onToggleSaved]);

  if (!show) return null;

  const headliner = showHeadliner(show);
  const time = showStartTime(show);
  const dateLine = [formatShowDate(show.local_date), time].filter(Boolean).join(' · ');
  const place = [show.city, show.region, show.country_code].filter((p): p is string => Boolean(p)).join(', ');
  const meta = [formatDistance(show.distance_km), providerLabel(show.provider)].filter(Boolean).join(' · ');
  const lineup = show.artists.length > 1
    ? [
        ...show.artists.filter((a) => a.role === 'headliner'),
        ...show.artists.filter((a) => a.role !== 'headliner'),
      ]
    : [];

  return (
    <ObsidianModal
      isOpen
      onClose={onClose}
      title="Show"
      subtitle={headliner}
      footer={
        <div className="flex w-full flex-col items-stretch justify-end gap-2 sm:flex-row sm:flex-wrap sm:items-center">
          <TapeDeckButton
            type="button"
            size="md"
            className="whitespace-nowrap shrink-0"
            disabled={downloading}
            onClick={() => void handleDownload()}
            icon={downloading ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Download className="h-3.5 w-3.5" />}
          >
            Download .ics
          </TapeDeckButton>
          <TapeDeckButton
            type="button"
            size="md"
            className="whitespace-nowrap shrink-0"
            variant={show.saved ? 'default' : 'amber'}
            aria-pressed={show.saved}
            disabled={saving}
            onClick={() => void handleToggleSaved()}
            icon={
              saving ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : show.saved ? (
                <CalendarCheck className="h-3.5 w-3.5" />
              ) : (
                <CalendarPlus className="h-3.5 w-3.5" />
              )
            }
          >
            {show.saved ? 'Saved to calendar' : 'Add to calendar'}
          </TapeDeckButton>
          {show.ticket_url && (
            <a
              href={show.ticket_url}
              target="_blank"
              rel="noopener noreferrer"
              className={`${OUT_LINK_CLASS} !h-10 whitespace-nowrap shrink-0 sm:!h-9`}
            >
              <Ticket className="h-3.5 w-3.5 shrink-0" />
              {showLinkLabel(show)}
            </a>
          )}
        </div>
      }
    >
      <div className="space-y-4">
        <div className="flex items-start gap-3 sm:gap-4">
          {show.image_url ? (
            <img
              src={show.image_url}
              alt=""
              width={112}
              height={112}
              decoding="async"
              className="aspect-square h-28 w-28 sm:h-56 sm:w-56 md:h-64 md:w-64 shrink-0 rounded-[3px] border border-[#222222] object-cover"
            />
          ) : (
            <div className="flex aspect-square h-28 w-28 sm:h-56 sm:w-56 md:h-64 md:w-64 shrink-0 items-center justify-center rounded-[3px] border border-[#222222] bg-[#151515]">
              <Ticket className="h-10 w-10 sm:h-16 sm:w-16 text-neutral-600" />
            </div>
          )}
          <div className="min-w-0 flex-1 space-y-1">
            <h4 className="break-words text-sm font-bold text-white sm:text-base">{headliner}</h4>
            {show.name !== headliner && <p className="break-words text-sm text-neutral-300">{show.name}</p>}
            <p className="break-words text-xs font-semibold text-neutral-200">{dateLine}</p>
            {show.venue_name && <p className="break-words text-xs text-neutral-300">{show.venue_name}</p>}
            {place && <p className="break-words text-xs text-neutral-400">{place}</p>}
            {meta && <p className="break-words font-mono text-micro text-neutral-500">{meta}</p>}
          {lineup.length > 0 && (
            <div className="pt-2">
              <h5 className="mb-1 font-mono text-micro font-bold uppercase tracking-wider text-neutral-500">Lineup</h5>
              <ul className="space-y-0.5">
                {lineup.map((a, i) => (
                  <li key={`${a.artist_name}-${i}`} className="break-words text-xs text-neutral-300">
                    {a.artist_name}
                  </li>
                ))}
              </ul>
            </div>
          )}
          </div>
        </div>
      </div>
    </ObsidianModal>
  );
};
