import React from 'react';
import { Heart, Radio } from 'lucide-react';
import { MachinedCard, TapeDeckButton } from '@/components/ui';
import type { ForMeSetup } from '@/types/models';

/** Text of the ListenBrainz nudge for a user who already has listens but has not connected ListenBrainz. */
export const LISTENBRAINZ_HISTORY_NUDGE = 'Connect ListenBrainz for picks from your full history';

/** Shown beside the feed and the taste map while they stand on the shared library instead of the user's own taste. */
export const LIBRARY_TASTE_NOTE = 'Based on the shared library until TrackSeerr learns your taste.';

/**
 * Which setup lines apply. Picks are offered only while the user has no listening history. ListenBrainz is offered
 * whenever it is not connected; `listenbrainzHasListens` selects the "full history" wording.
 */
export function tasteSetupNeeds(setup: ForMeSetup | null | undefined): {
  picks: boolean;
  listenbrainz: boolean;
  listenbrainzHasListens: boolean;
} {
  if (!setup) return { picks: false, listenbrainz: false, listenbrainzHasListens: false };
  return {
    picks: !setup.has_picks && !setup.has_listens,
    listenbrainz: !setup.listenbrainz_connected,
    listenbrainzHasListens: setup.has_listens,
  };
}

export interface TasteSetupLineProps {
  /** Used by the Mixes page; Discover shows the pick-artists banner instead. */
  showPicks?: boolean;
  showListenBrainz: boolean;
  onPickArtists?: () => void;
  onSetupListenBrainz: () => void;
}

/** Up to two full-width lines that point the user at the inputs Discover and mixes are built from. */
export const TasteSetupLine: React.FC<TasteSetupLineProps> = ({
  showPicks = false,
  showListenBrainz,
  onPickArtists,
  onSetupListenBrainz,
}) => {
  if (!showPicks && !showListenBrainz) return null;
  return (
    <MachinedCard className="space-y-3 p-3">
      {showPicks && onPickArtists && (
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex min-w-0 items-center gap-2 text-sm text-neutral-300">
            <Heart className="h-4 w-4 shrink-0 text-neutral-500" />
            <span>Pick a few artists you love to tailor Discover and your mixes</span>
          </div>
          <TapeDeckButton type="button" size="sm" onClick={onPickArtists}>
            Pick artists
          </TapeDeckButton>
        </div>
      )}
      {showListenBrainz && (
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex min-w-0 items-center gap-2 text-sm text-neutral-300">
            <Radio className="h-4 w-4 shrink-0 text-neutral-500" />
            <span>Connect ListenBrainz so your listening shapes Discover</span>
          </div>
          <TapeDeckButton type="button" size="sm" onClick={onSetupListenBrainz}>
            Set up
          </TapeDeckButton>
        </div>
      )}
    </MachinedCard>
  );
};
