import React, { useCallback, useEffect, useRef } from 'react';
import { Disc, ExternalLink, Headphones, Loader2, MoreHorizontal, ShoppingBag, User } from 'lucide-react';
import type { AlbumItem } from '@/types/models';
import { MEDIA_ISSUE_TYPES } from '@/types/models';
import { useAlbumTracks } from '@/hooks/useAlbumTracks';
import { useLibraryInProgressView } from '@/hooks/useLibraryInProgress';
import { useMbSubmit } from '@/hooks/useMbSubmit';
import { useServerLinks } from '@/hooks/useServerLinks';
import { useStoreLinks } from '@/hooks/useStoreLinks';
import { errorMessage } from '@/services/apiClient';
import { getAlbumDetail } from '@/services/libraryService';
import { ExternalLinkKey, ObsidianModal, StatusChip, OverflowMenu, TapeDeckButton, type OverflowMenuItem } from '@/components/ui';
import { IssueReportButton, IssueStatusChip } from '@/components/issues';
import { CoverImage } from './CoverImage';
import type { UseIssuesReturn } from '@/hooks/useIssues';
import { AlbumTrackList } from './AlbumTrackList';
import { ItemOriginCaption } from './ItemOriginCaption';
import { Toolbox, type AlbumToolboxHost, type TrackToolboxHost } from './toolbox';
import { sourceChip } from './physical';
import { genreNames } from './genres';

export interface AlbumDetailModalProps {
  album: AlbumItem | null;
  isAdmin: boolean;
  /** Admin-only report keys (album and track rows) submit through this. */
  issuesHook: UseIssuesReturn;
  canCollect: boolean;
  lidarrMode: boolean;
  onClose: () => void;
  onGoToArtist: (artistId: number | string) => void;
  /** Opens Manual Import scoped to this album (native mode, admin). */
  onImportFiles: (album: AlbumItem) => void;
  /** Opens Batch Rename scoped to this album (native mode, admin). */
  onRenameFiles?: (album: AlbumItem) => void;
  /** Opens Bulk Retag scoped to this album (native mode, admin). */
  onRetagFiles?: (album: AlbumItem) => void;
  onToggleTrackMonitored: (trackId: number | string, monitored: boolean) => Promise<void>;
  onAlbumUpdated?: (album: AlbumItem) => void;
  onToast: (msg: string, tone?: 'ok' | 'error') => void;
  onOpenAlbum?: (albumId: string) => void;
}

export const AlbumDetailModal: React.FC<AlbumDetailModalProps> = ({
  album,
  isAdmin,
  issuesHook,
  canCollect,
  lidarrMode,
  onClose,
  onGoToArtist,
  onImportFiles,
  onRenameFiles,
  onRetagFiles,
  onToggleTrackMonitored,
  onAlbumUpdated,
  onToast,
  onOpenAlbum,
}) => {
  const { tracks, loading, error, patchMonitored, patchAllMonitored, reload } = useAlbumTracks(album ? album.id : null);
  const { settledVersion } = useLibraryInProgressView();
  const lastSettledRef = useRef<number>(settledVersion);
  useEffect(() => {
    if (settledVersion > lastSettledRef.current) {
      lastSettledRef.current = settledVersion;
      if (album !== null) {
        void reload();
      }
    }
  }, [settledVersion, album, reload]);
  const prevAlbumIdRef = useRef<string | number | null>(null);
  const prevAlbumMonitoredRef = useRef<boolean | undefined | null>(null);
  useEffect(() => {
    const albumId = album ? album.id : null;
    if (prevAlbumIdRef.current !== albumId) {
      prevAlbumIdRef.current = albumId;
      prevAlbumMonitoredRef.current = album?.monitored ?? null;
      return;
    }
    if (prevAlbumMonitoredRef.current === null) {
      prevAlbumMonitoredRef.current = album?.monitored ?? null;
      return;
    }
    if (prevAlbumMonitoredRef.current !== album?.monitored) {
      prevAlbumMonitoredRef.current = album?.monitored;
      if (album && typeof album.monitored === 'boolean') {
        patchAllMonitored(album.monitored);
        void reload();
      }
    }
  }, [album, patchAllMonitored, reload]);
  const mbSubmit = useMbSubmit();
  const { links: serverLinks } = useServerLinks(
    'album',
    album ? String(album.id) : null,
    album !== null && (album.track_file_count ?? 0) > 0
  );
  const { links: storeLinks, loading: storeLinksLoading } = useStoreLinks(
    {
      releaseGroupMbid: album?.mb_release_group_id,
      artist: album?.artist_name,
      album: album?.title,
    },
    album !== null
  );

  /** Re-reads the album and its tracks after a tool changed them. */
  const refreshAlbum = useCallback(async (): Promise<void> => {
    if (!album) return;
    void reload();
    try {
      onAlbumUpdated?.(await getAlbumDetail(album.id));
    } catch (err: unknown) {
      onToast(errorMessage(err, 'Could not refresh the album'), 'error');
    }
  }, [album, reload, onAlbumUpdated, onToast]);

  const handleToggle = useCallback(
    async (trackId: number | string, current: boolean): Promise<void> => {
      try {
        await onToggleTrackMonitored(trackId, !current);
        patchMonitored(trackId, !current);
        void refreshAlbum();
      } catch (err: unknown) {
        onToast(errorMessage(err, 'Failed to update track monitoring'), 'error');
      }
    },
    [onToggleTrackMonitored, patchMonitored, refreshAlbum, onToast]
  );

  const goToArtist = (): void => {
    if (!album || !album.artist_id) return;
    // The drill-down hook swaps the album entry for the artist, so the modal is not closed separately.
    onGoToArtist(album.artist_id);
  };

  const mbAlbumUrl = album?.mb_release_id
    ? `https://musicbrainz.org/release/${album.mb_release_id}`
    : album?.mb_release_group_id
      ? `https://musicbrainz.org/release-group/${album.mb_release_group_id}`
      : null;

  const openInItems: OverflowMenuItem[] = serverLinks.map((link) => ({
    key: `open-in-${link.server_name}-${link.url}`,
    label: `Open in ${link.server_name}`,
    icon: <ExternalLink className="h-3.5 w-3.5 text-[#e599cf]" />,
    onSelect: () => {
      window.open(link.url, '_blank', 'noopener,noreferrer');
    },
  }));

  const buyMenuItems: OverflowMenuItem[] = [];
  if (storeLinksLoading) {
    buyMenuItems.push({
      key: 'loading-stores',
      label: 'Loading stores…',
      disabled: true,
      onSelect: () => {},
    });
  } else {
    for (const link of storeLinks) {
      buyMenuItems.push({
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

  const toolboxHost: AlbumToolboxHost = {
    isAdmin,
    lidarrMode,
    canCollect,
    onToast,
    onChanged: (updated) => {
      if (updated) {
        onAlbumUpdated?.(updated);
        void reload();
      } else {
        void refreshAlbum();
      }
    },
    onImport: onImportFiles,
    onRename: onRenameFiles,
    onRetag: onRetagFiles,
  };

  const artistExcluded = Boolean(album?.exclusion_reason?.toLowerCase().startsWith('excluded artist'));
  const albumExcluded = Boolean(album?.excluded && !artistExcluded);
  const trackHost: TrackToolboxHost | null = album
    ? {
        isAdmin,
        lidarrMode,
        canCollect,
        artistExcluded,
        albumExcluded,
        onToast,
        onChanged: () => void refreshAlbum(),
        parent: { albumId: album.id, albumTitle: album.title, artistName: album.artist_name || 'Unknown Artist' },
        issues: issuesHook,
      }
    : null;

  const source = album ? sourceChip(album) : null;
  const genres = album ? genreNames(album.genres).join(', ') || null : null;

  return (
    <ObsidianModal
      isOpen={album !== null}
      onClose={onClose}
      historyBacked={false}
      title="Album Details"
      subtitle={album ? `${album.title}${album.artist_name ? ` • ${album.artist_name}` : ''}` : undefined}
      headerActions={
        album ? (
          <Toolbox
            key={album.id}
            entity="album"
            item={album}
            context="album-window"
            host={toolboxHost}
            label="Tools"
            triggerIcon={<MoreHorizontal className="h-5 w-5" />}
          />
        ) : undefined
      }
      footer={
        <>
          <>
            {album && serverLinks.length === 1 && (
              <ExternalLinkKey
                href={serverLinks[0].url}
                label={`Open in ${serverLinks[0].server_name}`}
                icon={<ExternalLink className="h-3.5 w-3.5" />}
              />
            )}
            {album && serverLinks.length > 1 && (
              <OverflowMenu
                label="Open in…"
                triggerLabel="Open in…"
                triggerTone="external"
                triggerIcon={<ExternalLink className="h-3.5 w-3.5" />}
                items={openInItems}
                className="w-full sm:w-auto"
              />
            )}
            {mbAlbumUrl && (
              <ExternalLinkKey
                href={mbAlbumUrl}
                label="View on MusicBrainz"
                icon={<ExternalLink className="h-3.5 w-3.5" />}
              />
            )}
            {album && buyMenuItems.length > 0 && (
              <OverflowMenu
                label="Where to buy"
                triggerLabel="Where to buy"
                triggerTone="external"
                triggerIcon={<ShoppingBag className="h-3.5 w-3.5" />}
                items={buyMenuItems}
                className="w-full sm:w-auto"
              />
            )}
            {isAdmin && !lidarrMode && album && !mbAlbumUrl && (
              <TapeDeckButton
                size="sm"
                disabled={mbSubmit.isSubmitting}
                onClick={async () => {
                  try {
                    await mbSubmit.submit(album.id);
                  } catch (err: unknown) {
                    onToast(errorMessage(err, 'Failed to submit to MusicBrainz'), 'error');
                  }
                }}
                icon={
                  mbSubmit.isSubmitting ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <ExternalLink className="h-3.5 w-3.5" />
                  )
                }
                title="Opens MusicBrainz with this album prefilled"
              >
                Submit to MusicBrainz
              </TapeDeckButton>
            )}
            {isAdmin && album && (
              <IssueReportButton
                mediaTitle={album.title ?? ''}
                artist={album.artist_name || 'Unknown Artist'}
                types={MEDIA_ISSUE_TYPES}
                reference={{ albumId: String(album.id) }}
                isAdmin
                issuesHook={issuesHook}
              />
            )}
            <TapeDeckButton size="sm" onClick={goToArtist} icon={<User className="h-3.5 w-3.5" />}>
              Go to Artist
            </TapeDeckButton>
          </>
          <TapeDeckButton size="sm" onClick={onClose}>
            Close
          </TapeDeckButton>
        </>
      }
    >
      {album && trackHost && (
        <div className="space-y-4">
          <div className="flex items-center gap-4 p-3 bg-[#181818] border border-[#262626] rounded-[4px]">
            <div className="h-16 w-16 sm:h-20 sm:w-20 rounded-[3px] bg-[#1a1a1a] border border-[#2a2a2a] overflow-hidden flex-shrink-0 flex items-center justify-center shadow-md">
              <CoverImage
                src={album.cover_url}
                alt=""
                className="w-full h-full object-cover"
                loading="lazy"
                fallback={<Disc className="h-8 w-8 text-neutral-600" />}
              />
            </div>
            <div className="min-w-0 flex-1">
              <h3 className="text-sm sm:text-lg font-bold text-white truncate font-mono" title={album.title ?? undefined}>
                {album.title}
              </h3>
              {!lidarrMode && (
                <ItemOriginCaption
                  entity="album"
                  entityId={album.id}
                  title={album.title ?? ''}
                  canReject={isAdmin && (album.track_file_count ?? 0) > 0}
                  onToast={onToast}
                  onRejected={() => void refreshAlbum()}
                />
              )}
              <button
                type="button"
                onClick={goToArtist}
                className="text-sm text-[#e5a00d] hover:underline truncate block max-w-full min-h-[36px] sm:min-h-0 font-mono text-left"
                title="View Artist Discography"
              >
                {album.artist_name || 'Unknown Artist'}
              </button>
              <div className="flex flex-wrap items-center gap-2 pt-1 text-xs font-mono text-neutral-400">
                <span>{album.release_date ? album.release_date.slice(0, 4) : 'Unknown Year'}</span>
                {genres && (
                  <>
                    <span>&bull;</span>
                    <span className="px-1.5 py-0.5 rounded-[2px] text-micro bg-[#e5a00d]/10 text-[#e5a00d] border border-[#e5a00d]/30">
                      {genres}
                    </span>
                  </>
                )}
                <span>&bull;</span>
                <span>{loading ? (album.track_count ?? 0) : tracks.length} Tracks</span>
                {source && (
                  <StatusChip tone="neutral" title={source.title}>
                    {source.label}
                  </StatusChip>
                )}
              </div>
            </div>
          </div>
          <AlbumTrackList
            tracks={tracks}
            loading={loading}
            error={error}
            isAdmin={isAdmin}
            canMonitorTracks={!lidarrMode}
            toolbox={trackHost}
            albumMonitored={album.monitored === true}
            albumCollecting={!!album.collecting_since}
            onOpenAlbum={onOpenAlbum}
            rowChips={(t) => {
              const ex = issuesHook.findActive(t.title ?? '', album.artist_name || 'Unknown Artist');
              return ex ? <IssueStatusChip status={ex.status} /> : null;
            }}
            onToggleMonitored={(id, cur) => void handleToggle(id, cur)}
          />
        </div>
      )}
    </ObsidianModal>
  );
};
