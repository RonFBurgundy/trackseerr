import React from 'react';
import { MapPin } from 'lucide-react';
import type { ConcertShow } from '@/types/concerts';
import { MachinedCard, TapeDeckButton } from '@/components/ui';
import { relativeTime } from '@/components/issues/issueFormat';
import { ShowCard } from './ShowCard';

const TRACK_CLASS =
  'grid grid-flow-col gap-3 sm:gap-4 auto-cols-[calc((100%-0.75rem)/2)] sm:auto-cols-[calc((100%-2*1rem)/3)] md:auto-cols-[calc((100%-3*1rem)/4)] lg:auto-cols-[calc((100%-4*1rem)/5)] xl:auto-cols-[calc((100%-5*1rem)/6)] overflow-x-auto overscroll-x-contain snap-x snap-mandatory [scrollbar-width:none] [&::-webkit-scrollbar]:hidden';

export interface ShowsRowProps {
  title: string;
  shows: ConcertShow[];
  onToggleSaved: (show: ConcertShow) => void;
  onToast?: (message: string, tone?: 'ok' | 'error') => void;
  /** Cap on cards shown (artist pages show 6). */
  limit?: number;
  /** Shown instead of nothing when `shows` is empty (Discover row with a saved city). Omit to render nothing. */
  empty?: ShowsEmptyInfo;
}

export interface ShowsEmptyInfo {
  radiusKm: number | null;
  locationLabel: string | null;
  lastCheckedAt: string | null;
  /** Admins get a link to the Tasks page to run Concert Refresh. */
  onOpenTasks?: () => void;
}

/** A horizontal strip of show cards. With no shows it renders nothing, or the `empty` line when given. */
export const ShowsRow: React.FC<ShowsRowProps> = ({ title, shows, onToggleSaved, onToast, limit, empty }) => {
  const visible = limit ? shows.slice(0, limit) : shows;
  if (visible.length === 0) return empty ? <ShowsEmptyLine title={title} info={empty} /> : null;
  return (
    <section aria-label={title} className="min-w-0">
      <h2 className="mb-2 flex items-baseline gap-2 text-sm font-bold uppercase tracking-wider text-white">
        {title}
        <span className="font-mono text-xs font-normal text-neutral-500">{visible.length}</span>
      </h2>
      <div className={TRACK_CLASS}>
        {visible.map((show) => (
          <div key={show.id} className="snap-start min-w-0">
            <ShowCard show={show} onToggleSaved={onToggleSaved} onToast={onToast} className="h-full" />
          </div>
        ))}
      </div>
    </section>
  );
};

const ShowsEmptyLine: React.FC<{ title: string; info: ShowsEmptyInfo }> = ({ title, info }) => {
  const where = info.locationLabel ? ` of ${info.locationLabel}` : '';
  const within = info.radiusKm ? ` within ${info.radiusKm} km${where}` : where;
  return (
    <section aria-label={title} className="min-w-0">
      <h2 className="mb-2 text-sm font-bold uppercase tracking-wider text-white">{title}</h2>
      <MachinedCard className="flex flex-wrap items-center justify-between gap-x-3 gap-y-2 p-3">
        <div className="flex min-w-0 items-center gap-2 text-sm text-neutral-300">
          <MapPin className="h-4 w-4 shrink-0 text-neutral-500" />
          <span>
            No upcoming shows by your artists{within} yet.{' '}
            <span className="text-neutral-500">
              {info.lastCheckedAt ? `Checked ${relativeTime(info.lastCheckedAt)}` : 'Not checked yet'}
            </span>
          </span>
        </div>
        {info.onOpenTasks && (
          <button
            type="button"
            onClick={info.onOpenTasks}
            className="text-xs text-neutral-400 underline underline-offset-2 hover:text-white"
          >
            Run Concert Refresh
          </button>
        )}
      </MachinedCard>
    </section>
  );
};

export interface SetCityPromptProps {
  onOpenAccount: () => void;
}

/** Compact card shown in the Discover shows row until the user sets a city. */
export const SetCityPrompt: React.FC<SetCityPromptProps> = ({ onOpenAccount }) => (
  <section aria-label="Upcoming shows near you">
    <MachinedCard className="flex flex-wrap items-center justify-between gap-3 p-3">
      <div className="flex min-w-0 items-center gap-2 text-sm text-neutral-300">
        <MapPin className="h-4 w-4 shrink-0 text-neutral-500" />
        <span>Set your city in Account to see shows near you</span>
      </div>
      <TapeDeckButton type="button" size="sm" onClick={onOpenAccount}>
        Open Account
      </TapeDeckButton>
    </MachinedCard>
  </section>
);
