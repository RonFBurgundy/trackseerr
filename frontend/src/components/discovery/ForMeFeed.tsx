import React from 'react';
import { RefreshCw } from 'lucide-react';
import type { AudioPreviewTrack, DiscoveryItem, ForMeRow } from '@/types/models';
import { CassetteLoader, TapeDeckButton } from '@/components/ui';
import { relativeTime } from '@/components/issues/issueFormat';
import { DiscoveryCard } from './DiscoveryCard';
import { ViewMoreCard } from './ViewMoreCard';

const RESERVED_COLUMN_CLASSES = [
  '',
  '',
  'hidden sm:block',
  'hidden md:block',
  'hidden lg:block',
  'hidden xl:block',
  'hidden 2xl:block',
] as const;

const FULL_COLUMN_CLASSES = [
  '',
  '',
  '',
  'hidden sm:block',
  'hidden md:block',
  'hidden lg:block',
  'hidden xl:block',
  'hidden 2xl:block',
] as const;

function columnVisibility(index: number, reserveLast: boolean): string {
  const table = reserveLast ? RESERVED_COLUMN_CLASSES : FULL_COLUMN_CLASSES;
  return table[index] ?? 'hidden';
}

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
        <div className="space-y-8">
          {rows.map((row) => {
            const hasMore = row.total > row.items.length;
            const remaining = hasMore ? row.total - row.items.length : undefined;

            return (
              <section key={row.key} className="min-w-0">
                <h2 className="text-4xl sm:text-5xl lg:text-6xl font-black uppercase tracking-tight leading-none text-white/10 select-none truncate">
                  {row.title}
                </h2>

                <div className="grid grid-cols-3 sm:grid-cols-4 md:grid-cols-5 lg:grid-cols-6 xl:grid-cols-7 2xl:grid-cols-8 gap-3 sm:gap-4 -mt-5 sm:-mt-7 lg:-mt-8 relative z-10">
                  {row.items.map((item, idx) => {
                    const isRequested = Boolean(
                      requestedIds.has(item.id) || item.status === 'requested' || item.status === 'pending'
                    );
                    const isProcessing = Boolean(requestingId === item.id || item.status === 'processing');
                    const isPlayingThis = currentPreviewTrackId === item.id && isPreviewPlaying;

                    return (
                      <div key={item.id} className={`${columnVisibility(idx, hasMore)} min-w-0`}>
                        <DiscoveryCard
                          item={item}
                          isRequested={isRequested}
                          isProcessing={isProcessing}
                          isPlayingThis={isPlayingThis}
                          onOpen={onOpenItem}
                          onRequest={onRequestClick}
                          onPlay={onPlayTrack}
                          onOpenArtist={onOpenArtist}
                          className="h-full"
                        />
                      </div>
                    );
                  })}
                  {hasMore && (
                    <ViewMoreCard
                      onClick={() => onViewMore(row.key)}
                      remaining={remaining}
                      label={row.title}
                    />
                  )}
                </div>
              </section>
            );
          })}
        </div>
      )}
    </div>
  );
};
