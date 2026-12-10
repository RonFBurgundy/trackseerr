import React, { useCallback, useState } from 'react';
import { Disc, Music, Heart } from 'lucide-react';
import type { ArtistDiscographyAlbum, DiscoveryItem, AudioPreviewTrack } from '@/types/models';
import {
  ArtistProfileView,
  DiscoveryAlbumModal,
  DiscoveryCard,
  DiscoveryTrackModal,
  ForMeFeed,
  ForMeRowView,
} from '@/components/discovery';
import type { UseDiscoveryReturn } from '@/hooks/useDiscovery';
import { useDiscoveryAlbum } from '@/hooks/useDiscoveryAlbum';
import { useDiscoveryTrack } from '@/hooks/useDiscoveryTrack';
import { useForMe } from '@/hooks/useForMe';
import type { AppRoute, DiscoverRoute } from '@/hooks/useAppRoute';
import {
  TabStrip,
  TapeDeckButton,
  SearchBar,
  CassetteLoader,
} from '@/components/ui';
import { PageFrame } from '@/components/layout';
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
  onPlayTrack: (track: AudioPreviewTrack) => void;
  currentPreviewTrackId?: string;
  isPreviewPlaying?: boolean;
  onRequest: (item: DiscoveryItem) => Promise<void>;
  /** POST /api/requests/batch with kind=discography. Throws the server's quota/duplicate message. */
  onRequestDiscography: (artist: string, albums: ArtistDiscographyAlbum[]) => Promise<void>;
  requestedIds: Set<string>;
  issuesHook: UseIssuesReturn;
}

const DISCOVER_HOME: DiscoverRoute = { tab: 'discover' };

export const DiscoverView: React.FC<DiscoverViewProps> = ({
  discovery,
  route,
  onNavigate,
  onNavigateUp,
  isAdmin,
  onPlayTrack,
  currentPreviewTrackId,
  isPreviewPlaying = false,
  onRequest,
  onRequestDiscography,
  requestedIds,
  issuesHook,
}) => {
  const album = useDiscoveryAlbum();
  const { open: openAlbum, close: closeAlbum } = album;
  const trackDetail = useDiscoveryTrack();
  const { open: openTrack, close: closeTrack } = trackDetail;
  const [requestingId, setRequestingId] = useState<string | null>(null);
  const forMe = useForMe(discovery.category === 'for_me' && !route.artistId && !route.forMeRow);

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
    if (item.id.startsWith('library:album:')) {
      void openAlbum(item);
      return;
    }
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

  const requestWithBusy = async (item: DiscoveryItem): Promise<void> => {
    setRequestingId(item.id);
    try {
      await onRequest(item);
    } finally {
      setRequestingId(null);
    }
  };

  const handleRequestClick = async (e: React.MouseEvent, item: DiscoveryItem) => {
    e.stopPropagation();
    await requestWithBusy(item);
  };

  const current = album.album;
  const libraryAlbumId =
    isAdmin && current?.id.startsWith('library:album:')
      ? current.id.slice('library:album:'.length)
      : '';
  const handleViewInLibrary = libraryAlbumId
    ? (): void => {
        closeAlbum();
        onNavigate({ tab: 'library', sub: 'albums', detail: { albumId: libraryAlbumId } });
      }
    : undefined;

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
      onViewInLibrary={handleViewInLibrary}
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
    />
  );

  if (route.artistId) {
    return (
      <>
        <ArtistProfileView
          key={route.artistId}
          discoveryId={route.artistId}
          isAdmin={isAdmin}
          onBack={() => onNavigateUp(DISCOVER_HOME)}
          onNavigate={onNavigate}
          onOpenAlbum={handleOpenItem}
          onOpenTrack={(item) => void openTrack(item)}
          onPlayTrack={onPlayTrack}
          currentPreviewTrackId={currentPreviewTrackId}
          isPreviewPlaying={isPreviewPlaying}
          onRequest={onRequest}
          onRequestDiscography={onRequestDiscography}
          requestedIds={requestedIds}
        />
        {albumModal}
        {trackModal}
      </>
    );
  }

  return (
    <PageFrame
      bodyClassName="space-y-6"
      ariaLabel="Discover results"
      nav={
        <TabStrip fill>
          <TapeDeckButton
            size="sm"
            active={discovery.category === 'for_me'}
            onClick={() => {
              discovery.clearSearch();
              discovery.setCategory('for_me');
              if (route.forMeRow) onNavigateUp(DISCOVER_HOME);
            }}
            icon={<Heart className="h-3.5 w-3.5" />}
          >
            For Me
          </TapeDeckButton>
          <TapeDeckButton
            size="sm"
            active={discovery.category === 'trending'}
            onClick={() => {
              discovery.clearSearch();
              discovery.setCategory('trending');
              if (route.forMeRow) onNavigate(DISCOVER_HOME);
            }}
            icon={<Disc className="h-3.5 w-3.5" />}
          >
            Trending
          </TapeDeckButton>
          <TapeDeckButton
            size="sm"
            active={discovery.category === 'new_releases'}
            onClick={() => {
              discovery.clearSearch();
              discovery.setCategory('new_releases');
              if (route.forMeRow) onNavigate(DISCOVER_HOME);
            }}
            icon={<Music className="h-3.5 w-3.5" />}
          >
            New Releases
          </TapeDeckButton>
        </TabStrip>
      }
      actions={
        <div className="max-w-lg">
          <SearchBar
            value={discovery.query}
            onChange={(val) => {
              if (!val) discovery.clearSearch();
              else discovery.search(val);
            }}
            placeholder="Search albums, artists, or tracks..."
          />
        </div>
      }
    >
      {discovery.category === 'for_me' ? (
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
          />
        ) : (
          <ForMeFeed
            rows={forMe.rows}
            isLoading={forMe.isLoading}
            error={forMe.error}
            builtAt={forMe.builtAt}
            onRefresh={() => void forMe.refresh()}
            onViewMore={(key) => onNavigate({ tab: 'discover', forMeRow: key })}
            requestedIds={requestedIds}
            requestingId={requestingId}
            currentPreviewTrackId={currentPreviewTrackId}
            isPreviewPlaying={isPreviewPlaying}
            onOpenItem={handleOpenItem}
            onRequestClick={handleRequestClick}
            onPlayTrack={onPlayTrack}
            onOpenArtist={openArtist}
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
                const isRequested = Boolean(requestedIds.has(item.id) || item.status === 'requested' || item.status === 'pending');
                const isProcessing = Boolean(requestingId === item.id || item.status === 'processing');
                const isPlayingThis = currentPreviewTrackId === item.id && isPreviewPlaying;

                return (
                  <DiscoveryCard
                    key={item.id}
                    item={item}
                    isRequested={isRequested}
                    isProcessing={isProcessing}
                    isPlayingThis={isPlayingThis}
                    onOpen={handleOpenItem}
                    onRequest={handleRequestClick}
                    onPlay={onPlayTrack}
                    onOpenArtist={openArtist}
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
