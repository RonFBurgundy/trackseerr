import React from 'react';
import { ArrowLeft } from 'lucide-react';
import type { AudioPreviewTrack, DiscoveryItem, DiscoveryStatus } from '@/types/models';
import { useForMeRow } from '@/hooks/useForMe';
import { CassetteLoader, TapeDeckButton } from '@/components/ui';
import { DiscoveryCard } from './DiscoveryCard';
import { effectiveStatus, isActiveStatus } from './profileItems';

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
}) => {
  const { row, items, isLoading, error, hasMore, loadMore } = useForMeRow(rowKey);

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
            const status = effectiveStatus(item.status, item.id, requestedIds);
            const isProcessing = requestingId === item.id || status === 'processing';
            const isRequested = isActiveStatus(status) && !isProcessing;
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
              />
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
