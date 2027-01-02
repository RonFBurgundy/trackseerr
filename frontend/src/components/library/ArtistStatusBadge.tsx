import React from 'react';
import type { ArtistItem } from '@/types/models';

export type ArtistLedKind = 'complete' | 'upgrade' | 'active' | 'missing' | 'unmonitored' | 'monitored' | 'collecting';

export interface ArtistLedState {
  kind: ArtistLedKind;
  /** Ended artists get a square jewel, continuing (or unknown) ones a round one. */
  ended: boolean;
  label: string;
}

type StatusInput = Pick<ArtistItem, 'status' | 'end_year' | 'track_count' | 'track_file_count'>;

/**
 * Derives the status LED from fields the artist record carries plus optional queue/cutoff signals.
 * - active: inProgress is true (blue pulsing)
 * - unmonitored: not monitored (hollow grey ring; wins over complete/upgrade)
 * - complete: monitored, tracks known, files cover every track, and no cutoff-unmet files (green)
 * - upgrade: monitored, tracks known, files cover every track, and cutoffUnmet > 0 (yellow-green bi-colour lens)
 * - collecting: no missing track sits outside collecting albums (steady violet, wins over unmonitored)
 * - missing: files known and fewer than tracks, artist monitored (amber)
 * - monitored: monitored but counts unknown or no tracks yet (dim grey jewel)
 */
export function deriveArtistLed(
  artist: StatusInput,
  monitored: boolean,
  extras?: { cutoffUnmet?: number | null; inProgress?: boolean; missing?: number | null; collectingMissing?: number | null },
): ArtistLedState {
  const ended = (artist.status ?? '').toLowerCase() === 'ended' || typeof artist.end_year === 'number';
  const tracks = artist.track_count;
  const files = artist.track_file_count;
  const hasMissing = typeof extras?.missing === 'number';
  const known = typeof tracks === 'number' && typeof files === 'number' && tracks > 0;
  const complete = hasMissing
    ? typeof files === 'number' && files > 0 && extras.missing === 0
    : known && files >= tracks;
  const missingCount = hasMissing ? (extras.missing as number) : known ? tracks - files : 0;
  const lifecycle = ended ? 'ended' : 'continuing';

  if (extras?.inProgress) {
    return { kind: 'active', ended, label: `${lifecycle}, downloading now` };
  }
  const collectingMissing = extras?.collectingMissing;
  if (typeof collectingMissing === 'number' && collectingMissing > 0 && missingCount - collectingMissing <= 0) {
    return {
      kind: 'collecting',
      ended,
      label: `${lifecycle}, getting ${collectingMissing} ${collectingMissing === 1 ? 'track' : 'tracks'} yourself`,
    };
  }
  if (!monitored) {
    const detail = missingCount > 0 ? `${missingCount} missing tracks, not monitored` : 'not monitored';
    return { kind: 'unmonitored', ended, label: `${lifecycle}, ${detail}` };
  }
  if (complete) {
    const cutoffUnmet = extras?.cutoffUnmet;
    if (typeof cutoffUnmet === 'number' && cutoffUnmet > 0) {
      return { kind: 'upgrade', ended, label: `${lifecycle}, ${cutoffUnmet} below quality cutoff` };
    }
    return { kind: 'complete', ended, label: `${lifecycle}, all tracks downloaded` };
  }
  if (missingCount > 0) {
    return { kind: 'missing', ended, label: `${lifecycle}, ${missingCount} missing ${missingCount === 1 ? 'track' : 'tracks'}, monitored` };
  }
  return { kind: 'monitored', ended, label: `${lifecycle}, monitored` };
}

const JEWEL_CLASS: Record<ArtistLedKind, string> = {
  complete: 'bg-[var(--status-success)] shadow-[0_0_5px_var(--status-success)]',
  upgrade: 'bg-[radial-gradient(circle_at_35%_30%,rgb(var(--c-f7fee7))_0,rgb(var(--c-bef264))_25%,rgb(var(--c-84cc16))_70%)] shadow-[0_0_5px_rgb(var(--c-a3e635)/0.75)]',
  active: 'bg-[var(--status-info)] led-pulse',
  collecting: 'bg-[var(--status-collecting)] shadow-[0_0_5px_var(--status-collecting)]',
  missing: 'bg-[var(--accent-amber)] shadow-[0_0_5px_var(--accent-amber)]',
  monitored: 'bg-[var(--text-muted)]',
  unmonitored: 'border border-[var(--text-muted)] bg-transparent',
};

export interface LedJewelProps {
  kind: ArtistLedKind;
  ended: boolean;
  className?: string;
}

/** The bare jewel (no chip), shared by the tile corner and the stats legend. */
export const LedJewel: React.FC<LedJewelProps> = ({ kind, ended, className = '' }) => (
  <span
    aria-hidden="true"
    className={`inline-block h-[7px] w-[7px] shrink-0 ${ended ? 'rounded-[1px]' : 'rounded-full'} ${JEWEL_CLASS[kind]} ${className}`}
  />
);

export interface ArtistStatusBadgeProps {
  artist: StatusInput;
  monitored: boolean;
  cutoffUnmet?: number | null;
  inProgress?: boolean;
  missing?: number | null;
  collectingMissing?: number | null;
}

/** Recessed corner chip holding the LED jewel. Overlays the top-right of the tile art (parent must be `relative`). */
export const ArtistStatusBadge: React.FC<ArtistStatusBadgeProps> = React.memo(({ artist, monitored, cutoffUnmet, inProgress, missing, collectingMissing }) => {
  const state = deriveArtistLed(artist, monitored, { cutoffUnmet, inProgress, missing, collectingMissing });
  return (
    <span
      role="img"
      aria-label={`Status: ${state.label}`}
      title={state.label}
      className="absolute right-1 top-1 z-10 flex h-[14px] w-[14px] items-center justify-center rounded-[3px] border border-ink-1f bg-ink-0d/90 shadow-[inset_0_1px_2px_rgba(0,0,0,0.8)]"
    >
      <LedJewel kind={state.kind} ended={state.ended} />
    </span>
  );
});
ArtistStatusBadge.displayName = 'ArtistStatusBadge';
