import React from 'react';
import { Heart, Radio } from 'lucide-react';
import { MachinedCard, TapeDeckButton } from '@/components/ui';
import type { ForMeSetup } from '@/types/models';

/** Which setup lines apply: picks and ListenBrainz are each offered only while the user has no listening history. */
export function tasteSetupNeeds(setup: ForMeSetup | null | undefined): { picks: boolean; listenbrainz: boolean } {
  if (!setup) return { picks: false, listenbrainz: false };
  return {
    picks: !setup.has_picks && !setup.has_listens,
    listenbrainz: !setup.listenbrainz_connected && !setup.has_listens,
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
