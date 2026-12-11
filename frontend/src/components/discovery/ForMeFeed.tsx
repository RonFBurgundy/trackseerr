import React, { useCallback, useMemo, useRef, useState } from 'react';
import { FastForward, RefreshCw, Rewind, SlidersHorizontal } from 'lucide-react';
import type { AudioPreviewTrack, DiscoveryItem, DiscoveryStatus, ForMeRow } from '@/types/models';
import { CassetteLoader, MachinedCard, TapeDeckButton } from '@/components/ui';
import { useFocusedRow, useRowPager } from '@/hooks';
import { ShowsRow, SetCityPrompt } from '@/components/concerts';
import type { ConcertShow } from '@/types/concerts';
import { relativeTime } from '@/components/issues/issueFormat';
import { CustomizeRowsModal } from './CustomizeRowsModal';
import { DiscoveryCard } from './DiscoveryCard';
import { ViewMoreCard } from './ViewMoreCard';
import { effectiveStatus } from './profileItems';

export interface ForMeFeedProps {
  rows: ForMeRow[];
  isLoading: boolean;
  error: string | null;
  builtAt: string | null;
  onRefresh: () => void;
  onReload?: () => void;
  onViewMore: (rowKey: string) => void;
  onLoadMore?: (rowKey: string) => void;
  loadingMoreByRow?: Record<string, boolean>;
  requestedIds: ReadonlyMap<string, DiscoveryStatus>;
  requestingId: string | null;
  currentPreviewTrackId?: string;
  isPreviewPlaying?: boolean;
  onOpenItem: (item: DiscoveryItem) => void;
  onRequestClick: (e: React.MouseEvent, item: DiscoveryItem) => void;
  onPlayTrack: (track: AudioPreviewTrack) => void;
  onOpenArtist: (discoveryId: string) => void;
  footer?: React.ReactNode;
  /** "Upcoming shows near you" row content, rendered where the layout places the `shows` row. Omit to hide it. */
  shows?: {
    items: ConcertShow[];
    locationSet: boolean;
    radiusKm?: number | null;
    locationLabel?: string | null;
    lastCheckedAt?: string | null;
  };
  onToggleShow?: (show: ConcertShow) => void;
  onToast?: (message: string, tone?: 'ok' | 'error') => void;
  onOpenAccount?: () => void;
  /** Admins only: jumps to Settings, Tasks (shown in the empty shows row). */
  onOpenTasks?: () => void;
}

interface ForMeRowSectionProps {
  row: ForMeRow;
  isFocused: boolean;
  registerRowRef: (key: string, el: HTMLElement | null) => void;
  onViewMore: (rowKey: string) => void;
  onLoadMore?: (rowKey: string) => void;
  isLoadingMore: boolean;
  requestedIds: ReadonlyMap<string, DiscoveryStatus>;
  requestingId: string | null;
  currentPreviewTrackId?: string;
  isPreviewPlaying: boolean;
  onOpenItem: (item: DiscoveryItem) => void;
  onRequestClick: (e: React.MouseEvent, item: DiscoveryItem) => void;
  onPlayTrack: (track: AudioPreviewTrack) => void;
  onOpenArtist: (discoveryId: string) => void;
  footer?: React.ReactNode;
}

const ForMeRowSection: React.FC<ForMeRowSectionProps> = React.memo(({
  row,
  isFocused,
  registerRowRef,
  onViewMore,
  onLoadMore,
  isLoadingMore,
  requestedIds,
  requestingId,
  currentPreviewTrackId,
  isPreviewPlaying,
  onOpenItem,
  onRequestClick,
  onPlayTrack,
  onOpenArtist,
}) => {
  const trackRef = useRef<HTMLDivElement | null>(null);
  const hasMore = row.total > row.items.length;

  const handleNearEnd = useCallback(() => {
    if (hasMore && !isLoadingMore) {
      onLoadMore?.(row.key);
    }
  }, [hasMore, isLoadingMore, onLoadMore, row.key]);

  const { canLeft, canRight, page } = useRowPager(trackRef, handleNearEnd);

  const titleFontSize = `clamp(1.25rem, calc(100cqi / ${Math.max(row.title.length, 8) * 0.62}), 3.75rem)`;

  return (
    <section
      ref={(el) => registerRowRef(row.key, el)}
      className="min-w-0 [container-type:inline-size]"
    >
      <h2
        style={{ fontSize: titleFontSize }}
        className={`font-black uppercase tracking-tight leading-none select-none whitespace-nowrap overflow-hidden relative transition-[opacity,color,filter] duration-300 ease-out motion-reduce:transition-none ${
          isFocused
            ? 'z-0 text-white/10'
            : 'z-20 text-white/80 [text-shadow:0_2px_12px_rgba(0,0,0,0.85)] pointer-events-none'
        }`}
      >
        {row.title}
      </h2>

      <div
        style={{ marginTop: `calc(-0.45 * ${titleFontSize})` }}
        className={`flex items-stretch gap-1 min-w-0 max-w-full relative z-10 transition-[opacity,color,filter] duration-300 ease-out motion-reduce:transition-none ${
          isFocused ? 'opacity-100' : 'opacity-40 saturate-50'
        }`}
      >
        <TapeDeckButton
          size="sm"
          type="button"
          tabIndex={-1}
          aria-hidden="true"
          title={`Scroll ${row.title} left`}
          disabled={!canLeft}
          onClick={() => page('left')}
          icon={<Rewind className="h-4 w-4 fill-current" />}
          className="hidden sm:inline-flex shrink-0 px-2 self-center"
        />
        <div className="relative min-w-0 flex-1">
          <div
            ref={trackRef}
            className="grid grid-flow-col gap-3 sm:gap-4 auto-cols-[calc((100%-2*0.75rem)/3)] sm:auto-cols-[calc((100%-3*1rem)/4)] md:auto-cols-[calc((100%-4*1rem)/5)] lg:auto-cols-[calc((100%-5*1rem)/6)] xl:auto-cols-[calc((100%-6*1rem)/7)] 2xl:auto-cols-[calc((100%-7*1rem)/8)] overflow-x-auto overscroll-x-contain snap-x snap-mandatory scroll-smooth motion-reduce:scroll-auto [scrollbar-width:none] [&::-webkit-scrollbar]:hidden"
          >
            {row.items.map((item) => {
              const resolved = effectiveStatus(item.status, item.id, requestedIds);
              const status: DiscoveryStatus = requestingId === item.id ? 'processing' : resolved;
              const isPlayingThis = currentPreviewTrackId === item.id && isPreviewPlaying;

              return (
                <div key={item.id} className="snap-start min-w-0">
                  <DiscoveryCard
                    item={item}
                    status={status}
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
            {isLoadingMore && (
              <div className="snap-start min-w-0">
                <MachinedCard className="flex flex-col overflow-hidden h-full">
                  <div className="relative aspect-square w-full bg-[#151515] overflow-hidden flex items-center justify-center">
                    <CassetteLoader size="sm" />
                  </div>
                  <div className="p-3 flex flex-col flex-1 justify-between gap-2" />
                </MachinedCard>
              </div>
            )}
            {row.total > 10 && (
              <div className="snap-start min-w-0">
                <ViewMoreCard
                  onClick={() => onViewMore(row.key)}
                  label="See all"
                />
              </div>
            )}
          </div>
          {canLeft && (
            <div className="pointer-events-none absolute inset-y-0 left-0 w-8 bg-gradient-to-r from-[#0a0a0a] to-transparent" />
          )}
          {canRight && (
            <div className="pointer-events-none absolute inset-y-0 right-0 w-8 bg-gradient-to-l from-[#0a0a0a] to-transparent" />
          )}
        </div>
        <TapeDeckButton
          size="sm"
          type="button"
          tabIndex={-1}
          aria-hidden="true"
          title={`Scroll ${row.title} right`}
          disabled={!canRight}
          onClick={() => page('right')}
          icon={<FastForward className="h-4 w-4 fill-current" />}
          className="hidden sm:inline-flex shrink-0 px-2 self-center"
        />
      </div>
    </section>
  );
});

ForMeRowSection.displayName = 'ForMeRowSection';

export const ForMeFeed: React.FC<ForMeFeedProps> = ({
  rows,
  isLoading,
  error,
  builtAt,
  onRefresh,
  onReload,
  onViewMore,
  onLoadMore,
  loadingMoreByRow,
  requestedIds,
  requestingId,
  currentPreviewTrackId,
  isPreviewPlaying = false,
  onOpenItem,
  onRequestClick,
  onPlayTrack,
  onOpenArtist,
  footer,
  shows,
  onToggleShow,
  onToast,
  onOpenAccount,
  onOpenTasks,
}) => {
  const [isCustomizeOpen, setIsCustomizeOpen] = useState(false);
  const containerRef = useRef<HTMLElement | null>(null);
  const rowRefs = useRef<Map<string, HTMLElement>>(new Map());

  const setFeedEl = useCallback((el: HTMLDivElement | null) => {
    containerRef.current = el?.closest<HTMLElement>('[data-page-body]') ?? null;
  }, []);

  const registerRowRef = useCallback((key: string, el: HTMLElement | null) => {
    if (el) {
      rowRefs.current.set(key, el);
    } else {
      rowRefs.current.delete(key);
    }
  }, []);

  // The shows row has no scroller of its own to focus-dim, so it stays out of the focus system.
  const rowKeys = useMemo(() => rows.filter((r) => r.kind !== 'shows').map((r) => r.key), [rows]);
  const { focusedKey, mode } = useFocusedRow(containerRef, rowRefs, rowKeys);

  const showsRow = shows && onToggleShow
    ? shows.locationSet
      ? <ShowsRow key="__shows" title="Upcoming shows near you" shows={shows.items} onToggleSaved={onToggleShow}
          onToast={onToast}
          empty={{
            radiusKm: shows.radiusKm ?? null,
            locationLabel: shows.locationLabel ?? null,
            lastCheckedAt: shows.lastCheckedAt ?? null,
            onOpenTasks,
          }}
        />
      : onOpenAccount
        ? <SetCityPrompt key="__shows" onOpenAccount={onOpenAccount} />
        : null
    : null;

  return (
    <div ref={setFeedEl} className={`space-y-6 ${mode === 'scroll' ? 'pb-[45vh]' : 'pb-6'}`}>
      <div className="flex items-center justify-between gap-3">
        <span className="text-xs font-mono text-neutral-400">
          {builtAt ? `Updated ${relativeTime(builtAt)}` : ''}
        </span>
        <div className="flex items-center gap-1.5">
          <TapeDeckButton
            size="sm"
            onClick={() => setIsCustomizeOpen(true)}
            aria-label="Customize rows"
            title="Customize rows"
            icon={<SlidersHorizontal className="h-3.5 w-3.5" />}
          />
          <TapeDeckButton
            size="sm"
            onClick={onRefresh}
            disabled={isLoading}
            aria-label="Refresh For Me"
            icon={<RefreshCw className={`h-3.5 w-3.5 ${isLoading ? 'animate-spin' : ''}`} />}
          />
        </div>
      </div>

      <CustomizeRowsModal
        isOpen={isCustomizeOpen}
        onClose={() => setIsCustomizeOpen(false)}
        onSaved={() => onReload?.()}
      />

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
          Nothing to show yet.
        </div>
      )}

      {!isLoading && rows.length > 0 && (
        <div className="space-y-8">
          {rows.map((row) => row.kind === 'shows' ? (
            <React.Fragment key={row.key}>{showsRow}</React.Fragment>
          ) : (
            <ForMeRowSection
              key={row.key}
              row={row}
              isFocused={focusedKey === row.key}
              registerRowRef={registerRowRef}
              onViewMore={onViewMore}
              onLoadMore={onLoadMore}
              isLoadingMore={Boolean(loadingMoreByRow?.[row.key])}
              requestedIds={requestedIds}
              requestingId={requestingId}
              currentPreviewTrackId={currentPreviewTrackId}
              isPreviewPlaying={isPreviewPlaying}
              onOpenItem={onOpenItem}
              onRequestClick={onRequestClick}
              onPlayTrack={onPlayTrack}
              onOpenArtist={onOpenArtist}
            />
          ))}
        </div>
      )}

      {footer ?? null}
    </div>
  );
};
