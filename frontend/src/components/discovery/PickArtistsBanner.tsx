import React from 'react';
import { Check, Heart, Radio, X } from 'lucide-react';
import { MachinedCard, TapeDeckButton } from '@/components/ui';

export interface PickArtistsBannerProps {
  onStart?: () => void;
  onDismiss: () => void;
  isDismissing?: boolean;
  artUrls: string[];
  listenBrainz?: { connected: boolean; onSetup: () => void };
  /** Replaces the default blurb under the title. */
  message?: string;
}

/** One wide hero card at the top of the feed that invites the user to pick favourite artists. */
export const PickArtistsBanner: React.FC<PickArtistsBannerProps> = ({
  onStart,
  onDismiss,
  isDismissing = false,
  artUrls,
  listenBrainz,
  message,
}) => {
  const tiles = artUrls.slice(0, 4);
  return (
    <MachinedCard className="relative overflow-hidden">
      <button
        type="button"
        onClick={onDismiss}
        disabled={isDismissing}
        aria-label="Not now"
        title="Not now"
        className="absolute right-1.5 top-1.5 z-10 p-1 text-neutral-500 hover:text-neutral-200 disabled:opacity-50"
      >
        <X className="h-4 w-4" />
      </button>
      <div className="grid grid-cols-[7rem_minmax(0,1fr)] gap-x-3 p-2 sm:grid-cols-[9rem_minmax(0,1fr)] sm:gap-x-4 sm:p-4">
        <div className="relative flex h-28 w-28 items-center justify-center overflow-hidden rounded-[4px] border-2 border-[#e5a00d]/70 bg-[#1a1a1a] shadow-xl sm:h-36 sm:w-36">
          {tiles.length >= 4 ? (
            <div className="grid h-full w-full grid-cols-2 grid-rows-2">
              {tiles.map((url) => (
                <img key={url} src={url} alt="" width={72} height={72} loading="lazy" decoding="async" className="h-full w-full object-cover" />
              ))}
            </div>
          ) : (
            <Heart className="h-10 w-10 text-[#e5a00d]" />
          )}
        </div>
        <div className="flex min-w-0 flex-col justify-between gap-2 pr-8">
          <div className="min-w-0">
            <span className="font-mono text-micro uppercase tracking-widest text-[#e5a00d]">For you</span>
            <h2 className="font-mono text-[length:calc(17px*var(--text-scale,1))] font-black leading-tight tracking-tight text-white sm:text-3xl">
              Make Discover yours
            </h2>
          </div>
          <p className="text-sm text-neutral-300">
            {message ??
              (onStart
              ? "Pick a few artists you love and we'll tune your picks and mixes."
              : 'Connect ListenBrainz and your listening will shape your picks and mixes.')}
          </p>
        </div>
        <div className="col-span-2 mt-2 grid grid-cols-2 gap-2 sm:mt-3">
          {onStart && (
            <TapeDeckButton
              size="sm"
              variant="amber"
              onClick={onStart}
              icon={<Heart className="h-3.5 w-3.5" />}
              className={listenBrainz ? 'w-full justify-center' : 'col-span-2 w-full justify-center'}
            >
              Pick artists
            </TapeDeckButton>
          )}
          {listenBrainz && (listenBrainz.connected ? (
            <TapeDeckButton
              size="sm"
              disabled
              icon={<Check className="h-3.5 w-3.5 text-emerald-400" />}
              className={onStart ? 'w-full justify-center' : 'col-span-2 w-full justify-center'}
            >
              <span className="overflow-hidden whitespace-nowrap">
                <span className="sm:hidden">Connected</span>
                <span className="hidden sm:inline">ListenBrainz connected</span>
              </span>
            </TapeDeckButton>
          ) : (
            <TapeDeckButton
              size="sm"
              onClick={listenBrainz.onSetup}
              icon={<Radio className="h-3.5 w-3.5" />}
              className={onStart ? 'w-full justify-center' : 'col-span-2 w-full justify-center'}
            >
              <span className="overflow-hidden whitespace-nowrap">
                <span className="sm:hidden">ListenBrainz</span>
                <span className="hidden sm:inline">Connect ListenBrainz</span>
              </span>
            </TapeDeckButton>
          ))}
        </div>
      </div>
    </MachinedCard>
  );
};
