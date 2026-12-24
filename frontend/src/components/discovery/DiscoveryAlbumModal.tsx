import React, { useEffect, useState } from 'react';
import { ExternalLink, Headphones, Pause, Play, ShoppingBag } from 'lucide-react';
import { CassetteLoader, ExternalLinkKey, MonitorLed, ObsidianModal, OverflowMenu, TapeDeckButton, type OverflowMenuItem } from '@/components/ui';
import { useStoreLinks } from '@/hooks/useStoreLinks';
import { useServerLinks } from '@/hooks/useServerLinks';
import { formatCalendarDate } from '@/components/lists';
import { IssueReportButton } from '@/components/issues';
import type { UseIssuesReturn } from '@/hooks/useIssues';
import type { DiscoveryAlbumTrack } from '@/hooks/useDiscoveryAlbum';
import type { AudioPreviewTrack, DiscoveryItem, DiscoveryStatus } from '@/types/models';
import { MEDIA_ISSUE_TYPES } from '@/types/models';
import { ArtistNameLink } from './ArtistNameLink';
import { ProfileRequestButton } from './ProfileRequestButton';
import { ProfileStatusBadge } from './ProfileStatusBadge';
import { effectiveStatus, isActiveStatus, isLiveRequest, isOwnedStatus, libraryAlbumIdOf } from './profileItems';

export interface DiscoveryAlbumModalProps {
  album: DiscoveryItem;
  tracks: DiscoveryAlbumTrack[];
  isLoading: boolean;
  requestedIds: ReadonlyMap<string, DiscoveryStatus>;
  requestingId: string | null;
  currentPreviewTrackId?: string;
  isPreviewPlaying: boolean;
  issuesHook: UseIssuesReturn;
  onClose: () => void;
  onPlayTrack: (track: AudioPreviewTrack) => void;
  onRequestAlbum: () => void;
  onRequestTrack: (item: DiscoveryItem) => void;
  /** Open the track detail modal for a tracklist row. */
  onOpenTrack: (item: DiscoveryItem) => void;
  /** Open the album artist's profile (only offered when the album carries `artist_discovery_id`). */
  onOpenArtist: (discoveryId: string) => void;
  /** Admin in native mode: offer the "Getting it myself" toggle in the Where to buy menu. */
  canCollect?: boolean;
  /** A collecting change is in flight. */
  collectingBusy?: boolean;
  /** Turn "Getting it myself" on or off; resolves true when the change went through. */
  onSetCollecting?: (collecting: boolean) => Promise<boolean>;
  isAdmin?: boolean;
}

/** Album tracklist modal: header, full-album request in the footer and per-track preview/request rows. */
export const DiscoveryAlbumModal: React.FC<DiscoveryAlbumModalProps> = ({
  album,
  tracks,
  isLoading,
  requestedIds,
  requestingId,
  currentPreviewTrackId,
  isPreviewPlaying,
  issuesHook,
  onClose,
  onPlayTrack,
  onRequestAlbum,
  onRequestTrack,
  onOpenTrack,
  onOpenArtist,
  canCollect = false,
  collectingBusy = false,
  onSetCollecting,
  isAdmin = false,
}) => {
  const serverStatus = effectiveStatus(album.status, album.id, requestedIds, album.request_id, album.request_status);
  // The toggle answers at once; the server status catches up the next time the album opens.
  const [collectingOverride, setCollectingOverride] = useState<boolean | null>(null);
  // Once the server status (or library id) changes, it wins over the optimistic answer.
  const libraryAlbumId = libraryAlbumIdOf(album);
  useEffect(() => {
    setCollectingOverride(null);
  }, [album.id, album.status, libraryAlbumId]);
  const albumStatus: DiscoveryStatus =
    collectingOverride === null ? serverStatus : collectingOverride ? 'collecting' : serverStatus === 'collecting' ? 'monitored' : serverStatus;
  const isCollecting = albumStatus === 'collecting';
  const { links: storeLinks, loading: storeLinksLoading } = useStoreLinks(
    { releaseGroupMbid: null, artist: album.artist, album: album.title },
    true
  );

  const buyItems: OverflowMenuItem[] = [];
  if (canCollect && onSetCollecting) {
    // An album added from the catalog has no library id here yet, so it can only be switched off from the library.
    const cannotUndo = isCollecting && libraryAlbumIdOf(album) === null;
    buyItems.push({
      key: 'collecting',
      label: 'Getting it myself',
      icon: <MonitorLed state="collecting" />,
      checked: isCollecting,
      disabled: collectingBusy || cannotUndo,
      title: cannotUndo
        ? 'Turn this off from the album in your library'
        : 'Add it to your library without automatic downloads while you buy or rip it',
      onSelect: () => {
        void onSetCollecting(!isCollecting).then((ok) => {
          if (ok) setCollectingOverride(!isCollecting);
        });
      },
    });
  }
  if (storeLinksLoading) {
    buyItems.push({ key: 'loading-stores', label: 'Loading stores…', disabled: true, onSelect: () => {} });
  } else {
    for (const link of storeLinks) {
      buyItems.push({
        key: `store-${link.store}-${link.url}`,
        label: link.label,
        icon: link.listen ? (
          <Headphones className="h-3.5 w-3.5 text-[#e599cf]" />
        ) : (
          <ExternalLink className="h-3.5 w-3.5 text-[#e599cf]" />
        ),
        title: link.listen ? 'Has previews' : undefined,
        onSelect: () => {
          window.open(link.url, '_blank', 'noopener,noreferrer');
        },
      });
    }
  }
  const isInLibrary = isOwnedStatus(albumStatus);
  const { links: serverLinks } = useServerLinks('album', isInLibrary ? libraryAlbumId : null, isInLibrary && libraryAlbumId !== null);
  const openInItems: OverflowMenuItem[] = serverLinks.map((link) => ({
    key: `open-in-${link.server_name}-${link.url}`,
    label: `Open in ${link.server_name}`,
    icon: <ExternalLink className="h-3.5 w-3.5 text-[#e599cf]" />,
    onSelect: () => {
      window.open(link.url, '_blank', 'noopener,noreferrer');
    },
  }));
  // Reports are about media we have, so only for items that are (partly) in the library.
  const canReport = isInLibrary || albumStatus === 'partial' || album.status === 'partial';

  return (
    <ObsidianModal
      isOpen
      onClose={onClose}
      title={album.title}
      subtitle={
        <>
          By <ArtistNameLink name={album.artist} discoveryId={album.artist_discovery_id} onOpen={onOpenArtist} className="inline-block align-bottom" />
        </>
      }
      footer={
        <div className="flex w-full flex-col items-stretch justify-between gap-2 sm:flex-row sm:items-center">
          <span className="text-center font-mono text-xs text-neutral-400 sm:text-left">{tracks.length} Tracks</span>
          <div className="flex flex-col items-stretch gap-2 sm:flex-row sm:items-center">
            {serverLinks.length === 1 && (
              <ExternalLinkKey
                href={serverLinks[0].url}
                label={`Open in ${serverLinks[0].server_name}`}
                icon={<ExternalLink className="h-3.5 w-3.5" />}
              />
            )}
            {serverLinks.length > 1 && (
              <OverflowMenu
                label="Open in…"
                triggerLabel="Open in…"
                triggerTone="external"
                triggerIcon={<ExternalLink className="h-3.5 w-3.5" />}
                items={openInItems}
                className="w-full sm:w-auto"
              />
            )}
            <OverflowMenu
              label="Where to buy"
              triggerLabel="Where to buy"
              triggerTone="external"
              triggerIcon={<ShoppingBag className="h-3.5 w-3.5" />}
              items={buyItems}
              className="w-full sm:w-auto"
            />
            <ProfileRequestButton
              size="md"
              status={albumStatus}
              requestStatus={album.request_status}
              isAdmin={isAdmin}
              busy={requestingId === album.id}
              label="Request Full Album"
              onRequest={onRequestAlbum}
            />
          </div>
        </div>
      }
    >
      <div className="space-y-4">
        <div className="flex items-center gap-4">
          <img
            src={album.cover_url || '/placeholder.svg'}
            alt=""
            width={80}
            height={80}
            decoding="async"
            className="h-20 w-20 rounded-[3px] border border-[#222222] object-cover"
          />
          <div className="min-w-0 space-y-1">
            <h4 className="text-sm font-bold text-white sm:text-base">{album.title}</h4>
            <p className="flex min-w-0 text-sm text-neutral-400">
              <ArtistNameLink name={album.artist} discoveryId={album.artist_discovery_id} onOpen={onOpenArtist} />
            </p>
            {album.release_date && (
              <p className="font-mono text-xs text-neutral-500">Released: {formatCalendarDate(album.release_date)}</p>
            )}
            <ProfileStatusBadge status={albumStatus} requestStatus={album.request_status} isAdmin={isAdmin} />
            {canReport && (
              <div>
                <IssueReportButton
                  mediaTitle={album.title}
                  artist={album.artist ?? ''}
                  types={MEDIA_ISSUE_TYPES}
                  reference={{ discoveryId: album.id, itemType: 'album' }}
                  issuesHook={issuesHook}
                />
              </div>
            )}
          </div>
        </div>

        {isLoading ? (
          <div className="flex justify-center py-8">
            <CassetteLoader size="sm" />
          </div>
        ) : tracks.length > 0 ? (
          <div className="divide-y divide-[#1f1f1f] overflow-hidden rounded-[4px] border border-[#1f1f1f]">
            {tracks.map((t, idx) => {
              const isPlaying = currentPreviewTrackId === t.id && isPreviewPlaying;
              const trackItem: DiscoveryItem = {
                id: t.id,
                title: t.title,
                artist: album.artist,
                album: album.title,
                cover_url: album.cover_url,
                preview_url: t.preview_url,
                release_date: album.release_date,
                type: 'track',
                status: t.status,
                request_id: t.request_id,
                request_status: t.request_status,
                artist_discovery_id: album.artist_discovery_id,
                album_discovery_id: t.album_discovery_id ?? album.id,
              };
              return (
                <div key={t.id || idx} className="flex items-center justify-between gap-2 p-2.5 transition-colors hover:bg-[#181818]">
                  <button
                    type="button"
                    onClick={() => onOpenTrack(trackItem)}
                    className="flex min-w-0 flex-1 items-center gap-3 text-left focus:outline-none focus-visible:text-[#e5a00d]"
                    aria-label={`Track details for ${t.title}`}
                  >
                    <span className="w-5 shrink-0 font-mono text-xs text-neutral-500">{t.track_number ?? idx + 1}</span>
                    <span className="truncate text-sm text-neutral-200 hover:text-white">{t.title}</span>
                  </button>
                  <div className="flex flex-shrink-0 items-center gap-2">
                    {t.preview_url && (
                      <TapeDeckButton
                        size="sm"
                        aria-label={isPlaying ? `Pause preview of ${t.title}` : `Play preview of ${t.title}`}
                        onClick={() =>
                          onPlayTrack({ id: t.id, title: t.title, artist: album.artist ?? '', cover_url: album.cover_url ?? undefined, preview_url: t.preview_url ?? '' })
                        }
                        icon={isPlaying ? <Pause className="h-3 w-3 text-[#e5a00d]" /> : <Play className="h-3 w-3 fill-current" />}
                      />
                    )}
                    {(() => {
                      const rawTrackStatus = effectiveStatus(t.status, t.id, requestedIds, t.request_id, t.request_status);
                      const trackStatus: DiscoveryStatus =
                        !isOwnedStatus(rawTrackStatus) && !isActiveStatus(rawTrackStatus) && isActiveStatus(albumStatus)
                          ? albumStatus
                          : rawTrackStatus;
                      const trackRequestStatus = isLiveRequest(t.request_id, t.request_status)
                        ? t.request_status
                        : trackStatus === albumStatus
                          ? album.request_status
                          : undefined;
                      return (
                        <ProfileRequestButton
                          status={trackStatus}
                          requestStatus={trackRequestStatus}
                          isAdmin={isAdmin}
                          busy={requestingId === t.id}
                          label="Request"
                          onRequest={() => onRequestTrack(trackItem)}
                        />
                      );
                    })()}
                  </div>
                </div>
              );
            })}
          </div>
        ) : (
          <p className="py-4 font-mono text-xs text-neutral-500">Track list not available yet.</p>
        )}
      </div>
    </ObsidianModal>
  );
};
