import React from 'react';
import { RefreshCw } from 'lucide-react';
import type { AudioPreviewTrack, DiscoveryItem, ForMeRow } from '@/types/models';
import { CassetteLoader, TapeDeckButton } from '@/components/ui';
import { relativeTime } from '@/components/issues/issueFormat';
import { DiscoveryCard } from './DiscoveryCard';

export interface ForMeFeedProps {
  rows: ForMeRow[];
  isLoading: boolean;
  error: string | null;
  builtAt: string | null;
  onRefresh: () => void;
  onViewMore: (rowKey: string) => void;
  requestedIds: Set<string>;
  requestingId: string | null;
  currentPreviewTrackId?: string;
  isPreviewPlaying?: boolean;
  onOpenItem: (item: DiscoveryItem) => void;
  onRequestClick: (e: React.MouseEvent, item: DiscoveryItem) => void;
  onPlayTrack: (track: AudioPreviewTrack) => void;
  onOpenArtist: (discoveryId: string) => void;
}

export const ForMeFeed: React.FC<ForMeFeedProps> = ({
  rows,
  isLoading,
  error,
  builtAt,
  onRefresh,
  onViewMore,
  requestedIds,
  requestingId,
  currentPreviewTrackId,
  isPreviewPlaying = false,
  onOpenItem,
  onRequestClick,
  onPlayTrack,
  onOpenArtist,
}) => {
  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between gap-3">
        <span className="text-xs font-mono text-neutral-400">
          {builtAt ? `Updated ${relativeTime(builtAt)}` : ''}
        </span>
        <TapeDeckButton
          size="sm"
          onClick={onRefresh}
          disabled={isLoading}
          aria-label="Refresh For Me"
          icon={<RefreshCw className={`h-3.5 w-3.5 ${isLoading ? 'animate-spin' : ''}`} />}
        />
      </div>

      {isLoading && (
        <div className="py-20">
          <CassetteLoader size="md" />
        </div>
      )}

      {error && !isLoading && (
        <div className="p-4 bg-red-950/40 border border-red-800/50 rounded-[4px] text-xs text-red-300 font-mono">
          {error}
        </div>
      )}

      {!isLoading && !error && rows.length === 0 && (
        <div className="text-center py-16 text-neutral-500 font-mono text-sm">
          Nothing to suggest yet. Listen to some music, or link Last.fm or ListenBrainz in Settings &gt; Scrobbling.
        </div>
      )}

      {!isLoading && rows.length > 0 && (
        <div className="space-y-6">
          {rows.map((row) => (
            <section key={row.key} className="space-y-3 min-w-0">
              <div className="flex items-center justify-between gap-3">
                <h2 className="text-sm sm:text-base font-bold text-white truncate">
                  {row.title}
                </h2>
                {row.total > row.items.length && (
                  <TapeDeckButton
                    size="sm"
                    onClick={() => onViewMore(row.key)}
                    className="shrink-0"
                  >
                    View more
                  </TapeDeckButton>
                )}
              </div>

              <div className="tab-strip !gap-4 snap-x snap-mandatory pb-1">
                {row.items.map((item) => {
                  const isRequested = Boolean(
                    requestedIds.has(item.id) || item.status === 'requested' || item.status === 'pending'
                  );
                  const isProcessing = Boolean(requestingId === item.id || item.status === 'processing');
                  const isPlayingThis = currentPreviewTrackId === item.id && isPreviewPlaying;

                  return (
                    <DiscoveryCard
                      key={item.id}
                      item={item}
                      isRequested={isRequested}
                      isProcessing={isProcessing}
                      isPlayingThis={isPlayingThis}
                      onOpen={onOpenItem}
                      onRequest={onRequestClick}
                      onPlay={onPlayTrack}
                      onOpenArtist={onOpenArtist}
                      className="snap-start shrink-0 w-36 sm:w-40 lg:w-44"
                    />
                  );
                })}
              </div>
            </section>
          ))}
        </div>
      )}
    </div>
  );
};
