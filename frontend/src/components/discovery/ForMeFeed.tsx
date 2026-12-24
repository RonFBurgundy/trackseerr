import React, { useCallback, useMemo, useRef, useState } from 'react';
import { RefreshCw, SlidersHorizontal } from 'lucide-react';
import type { AudioPreviewTrack, DiscoveryItem, DiscoveryStatus, ForMeRow, ForMeSetup } from '@/types/models';
import { CassetteLoader, MachinedCard, TapeDeckButton } from '@/components/ui';
import { useFocusedRow, useGemRowTracking, withoutHiddenArtists, type CardFeedbackHandler } from '@/hooks';
import { ShowCard, ShowsEmptyLine, SetCityLine } from '@/components/concerts';
import type { ConcertShow } from '@/types/concerts';
import { relativeTime } from '@/components/issues/issueFormat';
import { CustomizeRowsModal } from './CustomizeRowsModal';
import { DiscoveryCard } from './DiscoveryCard';
import { FeedRowFrame } from './FeedRowFrame';
import { PickArtistsBanner } from './PickArtistsBanner';
import { LISTENBRAINZ_HISTORY_NUDGE, tasteSetupNeeds } from './TasteSetupLine';
import { ViewMoreCard } from './ViewMoreCard';
import { resolveItemStatus } from './itemStatus';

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
  onFeedback?: CardFeedbackHandler;
  /** Lowercased names of artists hidden this session; their cards are removed at once. */
  hiddenArtists?: ReadonlySet<string>;
  hiddenGenres?: ReadonlySet<string>;
  footer?: React.ReactNode;
  /** "Upcoming shows near you" row content, rendered where the layout places the `shows` row. Omit to hide it. */
  shows?: {
    items: ConcertShow[];
    locationSet: boolean;
    radiusKm?: number | null;
    locationLabel?: string | null;
    lastCheckedAt?: string | null;
  };
  onToggleShow?: (show: ConcertShow) => void | Promise<void>;
  onToast?: (message: string, tone?: 'ok' | 'error') => void;
  onOpenAccount?: () => void;
  /** Which taste inputs the user has set up; drives the "Make Discover yours" row. */
  setup?: ForMeSetup | null;
  onPickArtists?: () => void;
  showPickBanner?: boolean;
  onDismissPickBanner?: () => void;
  isDismissingPickBanner?: boolean;
  onSetupListenBrainz?: () => void;
  /** Admins only: jumps to Settings, Tasks (shown in the empty shows row). */
  onOpenTasks?: () => void;
  isAdmin?: boolean;
  /** Scopes the remembered ListenBrainz nudge dismissal to this user. */
  currentUserId?: string;
  /** Called after the user undoes a hide in Customize rows, so the card stops being filtered out. */
  onUndoHidden?: (kind: 'hide_artist' | 'hide_genre', name: string) => void;
}

const LB_PROMPT_DISMISSED_KEY = 'trackseerr.discover.lbPromptDismissed';

/** Dismissal is remembered per user, so a second account on the same browser still sees the nudge. */
const lbPromptKey = (userId: string | undefined): string => `${LB_PROMPT_DISMISSED_KEY}.${userId ?? 'anon'}`;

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
  onFeedback?: CardFeedbackHandler;
  isAdmin?: boolean;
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
  onFeedback,
  isAdmin = false,
}) => {
  const hasMore = row.total > row.items.length;
  const tracked = useGemRowTracking(row.key, row.items, { onOpenItem, onRequestClick, onOpenArtist, onFeedback });

  const handleNearEnd = useCallback(() => {
    if (hasMore && !isLoadingMore) {
      onLoadMore?.(row.key);
    }
  }, [hasMore, isLoadingMore, onLoadMore, row.key]);

  return (
    <FeedRowFrame
      rowKey={row.key}
      title={row.title}
      isFocused={isFocused}
      registerRowRef={registerRowRef}
      onNearEnd={handleNearEnd}
    >
      {row.items.map((item) => {
        const { status } = resolveItemStatus(item, requestedIds, requestingId === item.id);
        const isPlayingThis = currentPreviewTrackId === item.id && isPreviewPlaying;

        return (
          <div key={item.id} ref={tracked.trackCard(item)} className="snap-start min-w-0">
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
          <ViewMoreCard onClick={() => onViewMore(row.key)} label="See all" />
        </div>
      )}
    </FeedRowFrame>
  );
});

ForMeRowSection.displayName = 'ForMeRowSection';

export const ForMeFeed: React.FC<ForMeFeedProps> = ({
  rows: allRows,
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
  onFeedback,
  hiddenArtists,
  hiddenGenres,
  footer,
  shows,
  onToggleShow,
  onToast,
  onOpenAccount,
  setup,
  onPickArtists,
  showPickBanner,
  onDismissPickBanner,
  isDismissingPickBanner,
  onSetupListenBrainz,
  onOpenTasks,
  isAdmin = false,
  currentUserId,
  onUndoHidden,
}) => {
  const [isCustomizeOpen, setIsCustomizeOpen] = useState(false);
  const readLbDismissed = (userId: string | undefined): boolean => {
    try {
      return window.localStorage.getItem(lbPromptKey(userId)) === '1';
    } catch (err) {
      console.warn('Could not read the ListenBrainz prompt dismissal', err);
      return false;
    }
  };
  const [lbPromptDismissed, setLbPromptDismissed] = useState<boolean>(() => readLbDismissed(currentUserId));
  const [lbPromptUser, setLbPromptUser] = useState<string | undefined>(currentUserId);
  if (lbPromptUser !== currentUserId) {
    setLbPromptUser(currentUserId);
    setLbPromptDismissed(readLbDismissed(currentUserId));
  }
  const dismissLbPrompt = useCallback(() => {
    setLbPromptDismissed(true);
    try {
      window.localStorage.setItem(lbPromptKey(currentUserId), '1');
    } catch (err) {
      console.warn('Could not remember the ListenBrainz prompt dismissal', err);
    }
  }, [currentUserId]);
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

  const rows = useMemo(
    () => (hiddenArtists ? withoutHiddenArtists(allRows, hiddenArtists, hiddenGenres) : allRows),
    [allRows, hiddenArtists, hiddenGenres],
  );
  const rowKeys = useMemo(() => rows.map((r) => r.key), [rows]);
  const { focusedKey, mode } = useFocusedRow(containerRef, rowRefs, rowKeys);

  const renderShowsRow = (row: ForMeRow): React.ReactNode => {
    if (!shows || !onToggleShow) return null;
    const title = row.title || 'Upcoming shows near you';
    if (!shows.locationSet) {
      if (!onOpenAccount) return null;
      return (
        <FeedRowFrame rowKey={row.key} title={title} isFocused={focusedKey === row.key} registerRowRef={registerRowRef} fullWidth>
          <SetCityLine onOpenAccount={onOpenAccount} />
        </FeedRowFrame>
      );
    }
    if (shows.items.length === 0) {
      return (
        <FeedRowFrame rowKey={row.key} title={title} isFocused={focusedKey === row.key} registerRowRef={registerRowRef} fullWidth>
          <ShowsEmptyLine
            info={{
              radiusKm: shows.radiusKm ?? null,
              locationLabel: shows.locationLabel ?? null,
              lastCheckedAt: shows.lastCheckedAt ?? null,
              onOpenTasks,
            }}
          />
        </FeedRowFrame>
      );
    }
    return (
      <FeedRowFrame rowKey={row.key} title={title} isFocused={focusedKey === row.key} registerRowRef={registerRowRef}>
        {shows.items.map((show) => (
          <div key={show.id} className="snap-start min-w-0">
            <ShowCard show={show} onToggleSaved={onToggleShow} onToast={onToast} className="h-full" />
          </div>
        ))}
      </FeedRowFrame>
    );
  };

  const needs = tasteSetupNeeds(setup);
  const showTasteSetup = needs.listenbrainz && Boolean(onSetupListenBrainz);
  const bannerShown = Boolean(showPickBanner && onPickArtists && onDismissPickBanner);
  const bannerArtUrls = useMemo(() => {
    const seen = new Set<string>();
    const urls: string[] = [];
    const collect = (artistsOnly: boolean): void => {
      for (const row of rows) {
        for (const item of row.items) {
          if (urls.length >= 4) return;
          if (artistsOnly && item.type !== 'artist') continue;
          const url = item.cover_url;
          if (url && !seen.has(url)) {
            seen.add(url);
            urls.push(url);
          }
        }
      }
    };
    collect(true);
    collect(false);
    return urls;
  }, [rows]);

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
        onUndoHidden={onUndoHidden}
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
          {showPickBanner && onPickArtists && onDismissPickBanner && (
            <PickArtistsBanner
              onStart={onPickArtists}
              onDismiss={onDismissPickBanner}
              isDismissing={isDismissingPickBanner}
              artUrls={bannerArtUrls}
              listenBrainz={onSetupListenBrainz && setup ? { connected: setup.listenbrainz_connected, onSetup: onSetupListenBrainz } : undefined}
            />
          )}
          {showTasteSetup && !bannerShown && !lbPromptDismissed && (
            <PickArtistsBanner
              onDismiss={dismissLbPrompt}
              artUrls={bannerArtUrls}
              message={needs.listenbrainzHasListens ? LISTENBRAINZ_HISTORY_NUDGE : undefined}
              listenBrainz={{ connected: false, onSetup: () => onSetupListenBrainz?.() }}
            />
          )}
          {rows.map((row) => row.kind === 'shows' ? (
            <React.Fragment key={row.key}>{renderShowsRow(row)}</React.Fragment>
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
              onFeedback={onFeedback}
              isAdmin={isAdmin}
            />
          ))}
        </div>
      )}

      {footer ?? null}
    </div>
  );
};
