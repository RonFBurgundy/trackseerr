import React from 'react';
import { ArrowLeft } from 'lucide-react';
import type { AudioPreviewTrack, DiscoveryItem, DiscoveryStatus } from '@/types/models';
import { useForMeRow } from '@/hooks/useForMe';
import { useGemRowTracking } from '@/hooks/useGemEvents';
import { isHiddenByFeedback, type CardFeedbackHandler } from '@/hooks/useDiscoverFeedback';
import { CassetteLoader, TapeDeckButton } from '@/components/ui';
import { DiscoveryCard } from './DiscoveryCard';
import { resolveItemStatus } from './itemStatus';

export interface ForMeRowViewProps {
  rowKey: string;
  onBack: () => void;
  requestedIds: ReadonlyMap<string, DiscoveryStatus>;
  requestingId: string | null;
  currentPreviewTrackId?: string;
  isPreviewPlaying?: boolean;
  onOpenItem: (item: DiscoveryItem) => void;
  onRequestClick: (e: React.MouseEvent, item: DiscoveryItem) => void;
  onPlayTrack: (track: AudioPreviewTrack) => void;
  onOpenArtist: (discoveryId: string) => void;
  onFeedback?: CardFeedbackHandler;
  /** Lowercased names of artists hidden this session; their cards are not shown. */
  hiddenArtists?: ReadonlySet<string>;
  hiddenGenres?: ReadonlySet<string>;
  onDropOptimistic?: (ids: readonly string[]) => void;
  refreshNonce?: number;
  isAdmin?: boolean;
}

export const ForMeRowView: React.FC<ForMeRowViewProps> = ({
  rowKey,
  onBack,
  requestedIds,
  requestingId,
  currentPreviewTrackId,
  isPreviewPlaying = false,
  onOpenItem,
  onRequestClick,
  onPlayTrack,
  onOpenArtist,
  onFeedback,
  hiddenArtists,
  hiddenGenres,
  onDropOptimistic,
  refreshNonce = 0,
  isAdmin = false,
}) => {
  const { row, items: allItems, isLoading, error, hasMore, loadMore } = useForMeRow(rowKey, onDropOptimistic, refreshNonce);
  const items = hiddenArtists ? allItems.filter((it) => !isHiddenByFeedback(it, hiddenArtists, hiddenGenres)) : allItems;
  const tracked = useGemRowTracking(rowKey, items, { onOpenItem, onRequestClick, onOpenArtist, onFeedback });

  return (
    <div className="space-y-6">
      <div className="flex items-center gap-3">
        <TapeDeckButton
          size="sm"
          onClick={onBack}
          aria-label="Back to For Me"
          icon={<ArrowLeft className="h-3.5 w-3.5" />}
        >
          Back
        </TapeDeckButton>
        <h2 className="text-base sm:text-lg font-bold text-white truncate">
          {row?.title ?? rowKey}
        </h2>
      </div>

      {isLoading && items.length === 0 && (
        <div className="py-20">
          <CassetteLoader size="md" />
        </div>
      )}

      {error && !isLoading && (
        <div className="p-4 bg-red-950/40 border border-red-800/50 rounded-[4px] text-xs text-red-300 font-mono">
          {error}
        </div>
      )}

      {items.length > 0 && (
        <div className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5 xl:grid-cols-6 gap-4">
          {items.map((item) => {
            const { status } = resolveItemStatus(item, requestedIds, requestingId === item.id);
            const isPlayingThis = currentPreviewTrackId === item.id && isPreviewPlaying;

            return (
              <div key={item.id} ref={tracked.trackCard(item)} className="min-w-0">
                <DiscoveryCard
                  item={item}
                  status={status}
                  isPlayingThis={isPlayingThis}
                  onOpen={tracked.onOpenItem}
                  onRequest={tracked.onRequestClick}
                  onPlay={onPlayTrack}
                  onOpenArtist={tracked.onOpenArtist}
                  onFeedback={tracked.onFeedback}
                  isAdmin={isAdmin}
                  className="h-full"
                />
              </div>
            );
          })}
        </div>
      )}

      {hasMore && (
        <div className="flex justify-center pt-2">
          <TapeDeckButton
            size="sm"
            onClick={() => void loadMore()}
            disabled={isLoading}
          >
            Load more
          </TapeDeckButton>
        </div>
      )}
    </div>
  );
};
