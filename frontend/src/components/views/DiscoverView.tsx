import React, { useCallback, useEffect, useRef, useState } from 'react';
import type { ArtistDiscographyAlbum, DiscoveryItem, DiscoveryStatus, AudioPreviewTrack, RequestItemOptions } from '@/types/models';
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
import { useDiscoverFeedback } from '@/hooks/useDiscoverFeedback';
import { useDiscoverViewMode, useTasteMap } from '@/hooks/useTasteMap';
import { useFavoriteArtists } from '@/hooks/useFavoriteArtists';
import { useNearbyShows } from '@/hooks/useConcerts';
import { useToast } from '@/hooks/useToast';
import { settingsRouteFor } from '@/hooks/useAppRoute';
import type { AppRoute, DiscoverRoute } from '@/hooks/useAppRoute';
import { errorMessage } from '@/services/apiClient';
import {
  SearchBar,
  CassetteLoader,
  SegmentedChoice,
  ToastBanner,
} from '@/components/ui';
import { PageFrame, RefreshBinding } from '@/components/layout';
import type { UseIssuesReturn } from '@/hooks/useIssues';

export interface DiscoverViewProps {
  discovery: UseDiscoveryReturn;
  /** Current discover route; `artistId` drills into an artist profile. */
  route: DiscoverRoute;
  onNavigate: (route: AppRoute) => void;
  /** Step up to `parent`: history back when the previous entry is that parent, otherwise replace with it. */
  onNavigateUp: (parent: AppRoute) => void;
  /** Library links and chips on the profile render only for admins. */
  isAdmin: boolean;
  currentUserId?: string;
  onPlayTrack: (track: AudioPreviewTrack) => void;
  currentPreviewTrackId?: string;
  isPreviewPlaying?: boolean;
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
  onPlayTrack,
  currentPreviewTrackId,
  isPreviewPlaying = false,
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
  const showMap = viewMode.mode === 'map';
  const taste = useTasteMap(showMap && discovery.category === 'feed' && !route.artistId && !route.forMeRow, showToast);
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
    if (item.id.startsWith('lastfm:') || item.id.startsWith('listenbrainz:')) {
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

  const requestWithBusy = async (item: DiscoveryItem): Promise<void> => {
    setRequestingId(item.id);
    try {
      await onRequest(item);
      if (route.artistId) {
        setProfileRefreshNonce((n) => n + 1);
      }
    } catch (err: unknown) {
      showToast(errorMessage(err, 'Request failed'), 'error');
    } finally {
      setRequestingId(null);
    }
  };

  const handleRequestClick = async (e: React.MouseEvent, item: DiscoveryItem) => {
    e.stopPropagation();
    await requestWithBusy(item);
  };

  const current = album.album;

  const albumModal = current && (
    <DiscoveryAlbumModal
      album={current}
      tracks={album.tracks}
      isLoading={album.isLoading}
      requestedIds={requestedIds}
      requestingId={requestingId}
      currentPreviewTrackId={currentPreviewTrackId}
      isPreviewPlaying={isPreviewPlaying}
      issuesHook={issuesHook}
      onClose={closeAlbum}
      onPlayTrack={onPlayTrack}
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
      currentPreviewTrackId={currentPreviewTrackId}
      isPreviewPlaying={isPreviewPlaying}
      issuesHook={issuesHook}
      onClose={closeTrack}
      onPlayTrack={onPlayTrack}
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
          onPlayTrack={onPlayTrack}
          currentPreviewTrackId={currentPreviewTrackId}
          isPreviewPlaying={isPreviewPlaying}
          onRequest={onRequest}
          onRequestDiscography={onRequestDiscography}
          requestedIds={requestedIds}
          refreshNonce={profileRefreshNonce}
          onDropOptimistic={onDropOptimistic}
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
        <div className="flex items-center gap-2">
          <div className="min-w-0 max-w-lg flex-1">
            <SearchBar
              value={discovery.query}
              onChange={(val) => {
                if (!val) discovery.clearSearch();
                else discovery.search(val);
              }}
              placeholder="Search albums, artists, or tracks..."
            />
          </div>
          {discovery.category === 'feed' && !route.forMeRow && (
            <SegmentedChoice
              options={VIEW_OPTIONS}
              value={viewMode.mode}
              onChange={(id) => viewMode.setMode(id === 'map' ? 'map' : 'feed')}
              ariaLabel="Discover view"
              name="discover-view"
              className="shrink-0 flex-nowrap"
            />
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
            currentPreviewTrackId={currentPreviewTrackId}
            isPreviewPlaying={isPreviewPlaying}
            onOpenItem={handleOpenItem}
            onRequestClick={handleRequestClick}
            onPlayTrack={onPlayTrack}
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
            onPickArtists={() => setPickerEditOpen(true)}
            showPickBanner={favorites.data !== null && !favorites.data.onboarding_done}
            onDismissPickBanner={() => void dismissPickBanner()}
            isDismissingPickBanner={dismissingPicks}
            onSetupListenBrainz={() => onNavigate(settingsRouteFor('requests', 'scrobbling'))}
            onOpenTasks={isAdmin ? () => onNavigate(settingsRouteFor('system', 'tasks')) : undefined}
            onViewMore={(key) => onNavigate({ tab: 'discover', forMeRow: key })}
            onLoadMore={(key) => void forMe.loadMore(key)}
            loadingMoreByRow={forMe.loadingMore}
            requestedIds={requestedIds}
            requestingId={requestingId}
            currentPreviewTrackId={currentPreviewTrackId}
            isPreviewPlaying={isPreviewPlaying}
            onOpenItem={handleOpenItem}
            onRequestClick={handleRequestClick}
            onPlayTrack={onPlayTrack}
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
              {discovery.items.map((item) => {
                const { status } = resolveItemStatus(item, requestedIds, requestingId === item.id);
                const isPlayingThis = currentPreviewTrackId === item.id && isPreviewPlaying;

                return (
                  <DiscoveryCard
                    key={item.id}
                    item={item}
                    status={status}
                    isPlayingThis={isPlayingThis}
                    onOpen={handleOpenItem}
                    onRequest={handleRequestClick}
                    onPlay={onPlayTrack}
                    onOpenArtist={openArtist}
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
