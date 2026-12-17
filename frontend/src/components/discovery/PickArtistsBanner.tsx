import React from 'react';
import { Heart, X } from 'lucide-react';
import { MachinedCard, TapeDeckButton } from '@/components/ui';

export interface PickArtistsBannerProps {
  onStart: () => void;
  onDismiss: () => void;
  isDismissing?: boolean;
}

/** One wide promo card that sits in the feed like a row and invites the user to pick favourite artists. */
export const PickArtistsBanner: React.FC<PickArtistsBannerProps> = ({ onStart, onDismiss, isDismissing = false }) => (
  <MachinedCard className="relative border-l-2 border-l-[var(--accent-amber)] p-4 sm:p-5 sm:min-h-[9rem]">
    <div className="absolute right-2 top-2">
      <TapeDeckButton
        type="button"
        size="sm"
        onClick={onDismiss}
        disabled={isDismissing}
        aria-label="Not now"
        title="Not now"
        icon={<X className="h-3.5 w-3.5" />}
      />
    </div>
    <div className="flex h-full flex-col gap-4 pr-10 sm:flex-row sm:items-center sm:justify-between sm:gap-6">
      <div className="flex min-w-0 items-start gap-4">
        <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-[4px] border border-[var(--accent-amber)]/40 bg-[var(--accent-amber)]/10 text-[var(--accent-amber)]">
          <Heart className="h-5 w-5" />
        </div>
        <div className="min-w-0 space-y-1">
          <h3 className="text-base font-semibold text-neutral-100 sm:text-lg">Make Discover yours</h3>
          <p className="text-sm text-neutral-400">
            Pick a few artists you love and we'll tune your recommendations and mixes to your taste. Takes about a
            minute.
          </p>
        </div>
      </div>
      <TapeDeckButton type="button" size="sm" active onClick={onStart} className="w-full shrink-0 sm:w-auto">
        Pick artists
      </TapeDeckButton>
    </div>
  </MachinedCard>
);
