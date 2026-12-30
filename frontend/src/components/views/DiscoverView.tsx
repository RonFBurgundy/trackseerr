import React, { useCallback, useEffect, useRef, useState } from 'react';
import type { NavigateOptions } from '@/hooks';
import type { ArtistDiscographyAlbum, DiscoveryItem, DiscoveryStatus, RequestItemOptions } from '@/types/models';
import {
  ArtistProfileView,
  DiscoveryAlbumModal,
  DiscoveryCard,
  DiscoveryTrackModal,
  ForMeFeed,
  ForMeRowView,
  PickArtistsModal,
  TasteMapPanel,
  resolveItemStatus,
} from '@/components/discovery';
import type { UseDiscoveryReturn } from '@/hooks/useDiscovery';
import { useAlbumCollecting } from '@/hooks/useAlbumCollecting';
import { useDiscoveryAlbum } from '@/hooks/useDiscoveryAlbum';
import { useLibraryManager } from '@/hooks/useLibraryManager';
import { useDiscoveryTrack } from '@/hooks/useDiscoveryTrack';
import { useForMe } from '@/hooks/useForMe';
import { isHiddenByFeedback, useDiscoverFeedback } from '@/hooks/useDiscoverFeedback';
import { useDiscoverViewMode, useTasteMap } from '@/hooks/useTasteMap';
import { useTasteMapTimeline } from '@/hooks/useTasteMapTimeline';
import { useFavoriteArtists } from '@/hooks/useFavoriteArtists';
import { useNearbyShows } from '@/hooks/useConcerts';
import { useToast } from '@/hooks/useToast';
import { settingsRouteFor } from '@/hooks/useAppRoute';
import type { AppRoute, DiscoverRoute } from '@/hooks/useAppRoute';
import { errorMessage } from '@/services/apiClient';
import {
  SearchBar,
  CassetteLoader,
  TabStrip,
  TapeDeckButton,
  ToastBanner,
} from '@/components/ui';
import { PageFrame, RefreshBinding } from '@/components/layout';
import type { UseIssuesReturn } from '@/hooks/useIssues';

export interface DiscoverViewProps {
  discovery: UseDiscoveryReturn;
  /** Current discover route; `artistId` drills into an artist profile. */
  route: DiscoverRoute;
  onNavigate: (route: AppRoute, options?: NavigateOptions) => void;
  /** Step up to `parent`: history back when the previous entry is that parent, otherwise replace with it. */
  onNavigateUp: (parent: AppRoute) => void;
  /** Library links and chips on the profile render only for admins. */
  isAdmin: boolean;
  currentUserId?: string;
  onRequest: (item: DiscoveryItem, options?: RequestItemOptions) => Promise<void>;
  /** POST /api/requests/batch with kind=discography. Throws the server's quota/duplicate message. */
  onRequestDiscography: (artist: string, albums: ArtistDiscographyAlbum[]) => Promise<void>;
  requestedIds: ReadonlyMap<string, DiscoveryStatus>;
  onDropOptimistic?: (ids: readonly string[]) => void;
  issuesHook: UseIssuesReturn;
}

const DISCOVER_HOME: DiscoverRoute = { tab: 'discover' };

const VIEW_OPTIONS = [
  { id: 'feed', label: 'Feed' },
  { id: 'map', label: 'Map' },
] as const;

export const DiscoverView: React.FC<DiscoverViewProps> = ({
  discovery,
  route,
  onNavigate,
  onNavigateUp,
  isAdmin,
  currentUserId,
  onRequest,
  onRequestDiscography,
  requestedIds,
  onDropOptimistic,
  issuesHook,
}) => {
  const album = useDiscoveryAlbum(onDropOptimistic);
  const { open: openAlbum, close: closeAlbum } = album;
  const trackDetail = useDiscoveryTrack();
  const { open: openTrack, close: closeTrack } = trackDetail;
  const [requestingId, setRequestingId] = useState<string | null>(null);
  const [profileRefreshNonce, setProfileRefreshNonce] = useState<number>(0);
  const [forMeRowRefreshNonce, setForMeRowRefreshNonce] = useState<number>(0);
  const { toast, showToast } = useToast();
  const manager = useLibraryManager(isAdmin);
  const afterCollectingRef = useRef<() => Promise<void>>(async () => {});
  const collecting = useAlbumCollecting({
    onRequest,
    onToast: showToast,
    onDone: () => afterCollectingRef.current(),
  });
  const favorites = useFavoriteArtists();
  const [pickerEditOpen, setPickerEditOpen] = useState<boolean>(false);
  const [dismissingPicks, setDismissingPicks] = useState<boolean>(false);
  const { skip: skipFavorites } = favorites;
  const dismissPickBanner = useCallback(async (): Promise<void> => {
    setDismissingPicks(true);
    try {
      if (!(await skipFavorites())) showToast(favorites.error ?? 'Could not hide this', 'error');
    } finally {
      setDismissingPicks(false);
    }
  }, [skipFavorites, showToast, favorites.error]);
  const { hiddenArtists, hiddenGenres, sendFeedback, unhide } = useDiscoverFeedback(showToast);
  const viewMode = useDiscoverViewMode(currentUserId);
  const { mode: rememberedMode, setMode: setRememberedMode } = viewMode;
  useEffect(() => {
    if (route.sub && route.sub !== rememberedMode) setRememberedMode(route.sub);
  }, [route.sub, rememberedMode, setRememberedMode]);
  const activeMode = route.sub ?? rememberedMode;
  const showMap = activeMode === 'map';
  const tasteMapActive = showMap && discovery.category === 'feed' && !route.artistId && !route.forMeRow;
  const taste = useTasteMap(tasteMapActive, showToast);
  const timeline = useTasteMapTimeline(tasteMapActive && taste.window === 'time', currentUserId);
  const forMe = useForMe(discovery.category === 'feed' && !route.artistId && !route.forMeRow, onDropOptimistic);

  const { category, query, refresh: refreshDiscovery } = discovery;
  const { reload: reloadForMe } = forMe;
  const nearbyShows = useNearbyShows(discovery.category === 'feed' && !route.artistId && !route.forMeRow, showToast);
  const { reload: reloadShows } = nearbyShows;
  const { refresh: refreshAlbum } = album;
  const isFeedHome = category === 'feed' && !route.artistId && !route.forMeRow;
  const hasArtistRoute = Boolean(route.artistId);
  // After "Getting it myself" changes: reload the open album (library id + status) and the feed/search/row behind it.
  afterCollectingRef.current = async (): Promise<void> => {
    if (hasArtistRoute) setProfileRefreshNonce((n) => n + 1);
    if (route.forMeRow) setForMeRowRefreshNonce((n) => n + 1);
    await refreshAlbum();
    if (isFeedHome) await reloadForMe();
    else if (!hasArtistRoute && !route.forMeRow && category === 'search') await refreshDiscovery();
  };

  // Re-fetch active search when returning to the Discover tab (useDiscovery lives in App.tsx).
  const initialSearchRef = useRef(category === 'search' && Boolean(query.trim()));
  useEffect(() => {
    if (initialSearchRef.current) {
      initialSearchRef.current = false;
      void refreshDiscovery();
    }
  }, [refreshDiscovery]);

  // Re-fetch active search or For Me feed when stepping back from an artist profile or row view.
  const isSubView = Boolean(route.artistId || route.forMeRow);
  const wasSubViewRef = useRef(isSubView);
  useEffect(() => {
    if (wasSubViewRef.current && !isSubView) {
      if (category === 'feed') {
        void reloadForMe();
      } else if (query.trim()) {
        void refreshDiscovery();
      }
    }
    wasSubViewRef.current = isSubView;
  }, [isSubView, category, query, reloadForMe, refreshDiscovery]);

  const openArtist = useCallback(
    (discoveryId: string): void => {
      closeTrack();
      closeAlbum();
      onNavigate({ tab: 'discover', artistId: discoveryId });
    },
    [closeAlbum, closeTrack, onNavigate]
  );

  /** The server resolved this artist to its canonical id: swap the URL in place so back/forward see one page. */
  const followCanonicalArtist = useCallback(
    (canonicalId: string): void => onNavigate({ tab: 'discover', artistId: canonicalId }, { replace: true }),
    [onNavigate]
  );

  const currentAlbumId = album.album?.id;
  const openedTrack = trackDetail.track;
  /** From the track modal: show the track's album, reusing the album modal when it is already open on it. */
  const openAlbumOfTrack = useCallback(
    (albumDiscoveryId: string): void => {
      const source = openedTrack;
      closeTrack();
      if (source && currentAlbumId !== albumDiscoveryId) {
        void openAlbum({ ...source, album_discovery_id: albumDiscoveryId });
      }
    },
    [openedTrack, currentAlbumId, closeTrack, openAlbum]
  );

  const handleOpenItem = (item: DiscoveryItem): void => {
    if (item.id.startsWith('lastfm:') || item.id.startsWith('listenbrainz:') || item.id.startsWith('apple:')) {
      void openTrack(item);
      return;
    }
    if (item.type === 'artist') {
      openArtist(item.id);
      return;
    }
    if (item.type === 'track') {
      void openTrack(item);
      return;
    }
    void openAlbum(item);
  };

  // Drop stale optimistic statuses when fresh server data arrives for the Track modal.
  useEffect(() => {
    if (!onDropOptimistic || trackDetail.isLoading || !trackDetail.detail) return;
    const ids = [trackDetail.detail.id];
    if (trackDetail.detail.album_discovery_id) ids.push(trackDetail.detail.album_discovery_id);
    onDropOptimistic(ids);
  }, [trackDetail.isLoading, trackDetail.detail, onDropOptimistic]);

  /** Resolves true when the request went through, false when it failed (the failure is toasted). */
  const requestWithBusy = async (item: DiscoveryItem): Promise<boolean> => {
    setRequestingId(item.id);
    try {
      await onRequest(item);
      if (route.artistId) {
        setProfileRefreshNonce((n) => n + 1);
      }
      return true;
    } catch (err: unknown) {
      showToast(errorMessage(err, 'Request failed'), 'error');
      return false;
    } finally {
      setRequestingId(null);
    }
  };

  const handleRequestClick = async (e: React.MouseEvent, item: DiscoveryItem): Promise<boolean> => {
    e.stopPropagation();
    return requestWithBusy(item);
  };

  const current = album.album;

  const albumModal = current && (
    <DiscoveryAlbumModal
      album={current}
      tracks={album.tracks}
      isLoading={album.isLoading}
      requestedIds={requestedIds}
      requestingId={requestingId}
      issuesHook={issuesHook}
      onClose={closeAlbum}
      onRequestAlbum={() => void requestWithBusy(current)}
      onRequestTrack={(item) => void requestWithBusy(item)}
      onOpenTrack={(item) => void openTrack(item)}
      onOpenArtist={openArtist}
      canCollect={isAdmin && manager.state?.mode === 'native'}
      collectingBusy={collecting.busy}
      onSetCollecting={(next) => collecting.setCollecting(current, next)}
      isAdmin={isAdmin}
    />
  );

  const trackItem = trackDetail.track;
  const trackModal = trackItem && (
    <DiscoveryTrackModal
      track={trackItem}
      detail={trackDetail.detail}
      isLoading={trackDetail.isLoading}
      error={trackDetail.error}
      requestedIds={requestedIds}
      requestingId={requestingId}
      issuesHook={issuesHook}
      onClose={closeTrack}
      onRequestTrack={(item) => void requestWithBusy(item)}
      onRequestAlbum={(item) => void requestWithBusy(item)}
      onOpenArtist={openArtist}
      onOpenAlbum={openAlbumOfTrack}
      isAdmin={isAdmin}
    />
  );

  const toastBanner = toast && <ToastBanner message={toast.message} tone={toast.tone} />;

  if (route.artistId) {
    return (
      <>
        <ArtistProfileView
          key={route.artistId}
          discoveryId={route.artistId}
          isAdmin={isAdmin}
          nativeMode={manager.state?.mode === 'native'}
          onBack={() => onNavigateUp(DISCOVER_HOME)}
          onNavigate={onNavigate}
          onToast={showToast}
          onOpenAlbum={handleOpenItem}
          onOpenTrack={(item) => void openTrack(item)}
          onRequest={onRequest}
          onRequestDiscography={onRequestDiscography}
          requestedIds={requestedIds}
          refreshNonce={profileRefreshNonce}
          onDropOptimistic={onDropOptimistic}
          onCanonicalId={followCanonicalArtist}
        />
        {albumModal}
        {trackModal}
        {toastBanner}
      </>
    );
  }

  const mapActive = showMap && discovery.category === 'feed' && !route.forMeRow;

  return (
    <PageFrame
      bodyClassName={mapActive ? 'gap-2' : 'space-y-6'}
      scroll={!mapActive}
      ariaLabel="Discover results"
      actions={
        <div className="flex min-w-0 items-stretch gap-1.5">
          <SearchBar
            value={discovery.query}
            onChange={(val) => {
              if (!val) discovery.clearSearch();
              else discovery.search(val);
            }}
            placeholder="Search albums, artists, or tracks..."
            className="flex-1 min-w-0"
          />
          {discovery.category === 'feed' && !route.forMeRow && (
            <TabStrip aria-label="Discover view" className="shrink-0">
              {VIEW_OPTIONS.map((opt) => (
                <TapeDeckButton
                  key={opt.id}
                  size="sm"
                  active={activeMode === opt.id}
                  aria-pressed={activeMode === opt.id}
                  onClick={() => {
                    const next = opt.id === 'map' ? 'map' : 'feed';
                    setRememberedMode(next);
                    onNavigate({ tab: 'discover', sub: next }, { replace: true });
                  }}
                >
                  {opt.label}
                </TapeDeckButton>
              ))}
            </TabStrip>
          )}
        </div>
      }
    >
      {discovery.category === 'feed' && !route.forMeRow && !showMap && <RefreshBinding onRefresh={async () => { await Promise.all([forMe.reload(), reloadShows()]); }} />}
      {toastBanner}
      <PickArtistsModal
        isOpen={pickerEditOpen}
        onClose={() => {
          setPickerEditOpen(false);
          void reloadForMe();
          void favorites.reload();
        }}
        favorites={favorites}
        mode={favorites.data?.onboarding_done ? 'edit' : 'onboarding'}
        onToast={showToast}
      />
      {discovery.category === 'feed' ? (
        route.forMeRow ? (
          <ForMeRowView
            rowKey={route.forMeRow}
            onBack={() => onNavigateUp(DISCOVER_HOME)}
            requestedIds={requestedIds}
            requestingId={requestingId}
            onOpenItem={handleOpenItem}
            onRequestClick={handleRequestClick}
            onOpenArtist={openArtist}
            onFeedback={(item, kind, genre) => void sendFeedback(item, kind, genre)}
            hiddenArtists={hiddenArtists}
            hiddenGenres={hiddenGenres}
            onDropOptimistic={onDropOptimistic}
            refreshNonce={forMeRowRefreshNonce}
            isAdmin={isAdmin}
          />
        ) : showMap ? (
          <TasteMapPanel
            taste={taste}
            timeline={timeline}
            hiddenArtists={hiddenArtists}
            hiddenGenres={hiddenGenres}
            isAdmin={isAdmin}
            onOpenLibrary={(artistId) => onNavigate({ tab: 'library', sub: 'artists', detail: { artistId } })}
            onOpenArtist={openArtist}
            onFeedback={(item, kind, genre) => void sendFeedback(item, kind, genre)}
          />
        ) : (
          <ForMeFeed
            rows={forMe.rows}
            isLoading={forMe.isLoading}
            error={forMe.error}
            builtAt={forMe.builtAt}
            onRefresh={() => {
              void forMe.refresh();
              void reloadShows();
            }}
            onReload={() => {
              void forMe.reload();
              void reloadShows();
            }}
            shows={{
              items: nearbyShows.items,
              locationSet: nearbyShows.locationSet,
              radiusKm: nearbyShows.radiusKm,
              locationLabel: nearbyShows.locationLabel,
              lastCheckedAt: nearbyShows.lastCheckedAt,
            }}
            onToggleShow={async (show) => { await nearbyShows.toggleSaved(show); }}
            onToast={showToast}
            onOpenAccount={() => onNavigate({ tab: 'settings', sub: 'account' })}
            setup={forMe.setup}
            profileSource={forMe.profileSource}
            onPickArtists={() => setPickerEditOpen(true)}
            showPickBanner={favorites.data !== null && !favorites.data.onboarding_done}
            onDismissPickBanner={() => void dismissPickBanner()}
            isDismissingPickBanner={dismissingPicks}
            onSetupListenBrainz={() => onNavigate(settingsRouteFor('account'))}
            onOpenTasks={isAdmin ? () => onNavigate(settingsRouteFor('system', 'tasks')) : undefined}
            onViewMore={(key) => onNavigate({ tab: 'discover', forMeRow: key })}
            onLoadMore={(key) => void forMe.loadMore(key)}
            loadingMoreByRow={forMe.loadingMore}
            requestedIds={requestedIds}
            requestingId={requestingId}
            onOpenItem={handleOpenItem}
            onRequestClick={handleRequestClick}
            onOpenArtist={openArtist}
            onFeedback={(item, kind, genre) => void sendFeedback(item, kind, genre)}
            hiddenArtists={hiddenArtists}
            hiddenGenres={hiddenGenres}
            isAdmin={isAdmin}
            currentUserId={currentUserId}
            onUndoHidden={(kind, name) => {
              unhide(kind, name);
              taste.clearCache();
            }}
          />
        )
      ) : (
        <>
          {/* Loading state */}
          {discovery.isLoading && (
            <div className="py-20">
              <CassetteLoader size="md" />
            </div>
          )}

          {/* Error state */}
          {discovery.error && !discovery.isLoading && (
            <div className="p-4 bg-red-950/40 border border-red-800/50 rounded-[4px] text-xs text-red-300 font-mono">
              {discovery.error}
            </div>
          )}

          {/* Items Grid */}
          {!discovery.isLoading && discovery.items.length === 0 && !discovery.error && (
            <div className="text-center py-16 text-neutral-500 font-mono text-sm">
              No releases found for this query.
            </div>
          )}

          {!discovery.isLoading && discovery.items.length > 0 && (
            <div className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5 xl:grid-cols-6 gap-4">
              {discovery.items
                .filter((item) => !isHiddenByFeedback(item, hiddenArtists, hiddenGenres))
                .map((item) => {
                  const { status } = resolveItemStatus(item, requestedIds, requestingId === item.id);

                  return (
                    <DiscoveryCard
                      key={item.id}
                      item={item}
                      status={status}
                      onOpen={handleOpenItem}
                      onRequest={handleRequestClick}
                      onOpenArtist={openArtist}
                      onFeedback={(cardItem, kind, genre) => void sendFeedback(cardItem, kind, genre)}
                      isAdmin={isAdmin}
                    />
                  );
                })}
            </div>
          )}
        </>
      )}

      {albumModal}
      {trackModal}
    </PageFrame>
  );
};
