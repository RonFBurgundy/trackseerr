import React, { useCallback, useEffect, useRef, useState } from 'react';
import { BookmarkPlus, Disc, ExternalLink, FileText, Flag, FolderInput, House, ListFilter, Loader2, Search, ShoppingBag, Tag, Trash2, User } from 'lucide-react';
import type { AlbumItem, TrackItem } from '@/types/models';
import { useAlbumDeleteFiles } from '@/hooks/useAlbumDeleteFiles';
import { useAlbumTracks } from '@/hooks/useAlbumTracks';
import { useLibraryInProgressView } from '@/hooks/useLibraryInProgress';
import { useLidarrSearch } from '@/hooks/useLidarrSearch';
import { useMbSubmit } from '@/hooks/useMbSubmit';
import { useStoreLinks } from '@/hooks/useStoreLinks';
import { errorMessage } from '@/services/apiClient';
import { getAlbumDetail, setAlbumCollecting } from '@/services/libraryService';
import { ConfirmDialog, ExternalLinkKey, MonitorLed, ObsidianModal, StatusChip, OverflowMenu, TapeDeckButton, type ListRowAction, type OverflowMenuItem } from '@/components/ui';
import { IssueDetailModal, IssueReportButton, IssueStatusChip, ReportIssueModal } from '@/components/issues';
import { CoverImage } from './CoverImage';
import type { UseIssuesReturn } from '@/hooks/useIssues';
import { MEDIA_ISSUE_TYPES } from '@/types/models';
import { ManualSearchModal } from '@/components/manualSearch';
import type { ManualSearchTarget } from '@/types/manualSearch';
import { AlbumTrackList } from './AlbumTrackList';
import { ItemOriginCaption } from './ItemOriginCaption';
import { AtHomeModal } from './AtHomeModal';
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
  onCollect: (album: AlbumItem) => void;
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
  onCollect,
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
  const { busy: deleteBusy, deleteFiles } = useAlbumDeleteFiles({ onToast });
  const [deleteOpen, setDeleteOpen] = useState<boolean>(false);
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
  const prevAlbumMonitoredRef = useRef<boolean | undefined | null>(null);
  useEffect(() => {
    if (prevAlbumMonitoredRef.current === null) {
      prevAlbumMonitoredRef.current = album?.monitored;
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
  const lidarrSearch = useLidarrSearch(onToast);
  const { links: storeLinks, loading: storeLinksLoading } = useStoreLinks(
    {
      releaseGroupMbid: album?.mb_release_group_id,
      artist: album?.artist_name,
      album: album?.title,
    },
    album !== null
  );
  const [searchTarget, setSearchTarget] = useState<ManualSearchTarget | null>(null);
  const [atHomeOpen, setAtHomeOpen] = useState<boolean>(false);
  const [reportTrack, setReportTrack] = useState<TrackItem | null>(null);
  const [viewIssueId, setViewIssueId] = useState<string | null>(null);
  const searching = album !== null && lidarrSearch.busyKey === `album:${album.id}`;

  const handleToggle = useCallback(
    async (trackId: number | string, current: boolean): Promise<void> => {
      try {
        await onToggleTrackMonitored(trackId, !current);
        patchMonitored(trackId, !current);
      } catch (err: unknown) {
        onToast(errorMessage(err, 'Failed to update track monitoring'), 'error');
      }
    },
    [onToggleTrackMonitored, patchMonitored, onToast]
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

  const handleDeleteFiles = async (): Promise<void> => {
    if (!album) return;
    const ok = await deleteFiles(album.id);
    setDeleteOpen(false);
    if (ok) {
      void reload();
      try {
        onAlbumUpdated?.(await getAlbumDetail(album.id));
      } catch (err: unknown) {
        onToast(errorMessage(err, 'Could not refresh the album'), 'error');
      }
    }
  };

  const handleToggleCollecting = async (): Promise<void> => {
    if (!album) return;
    const next = !album.collecting_since;
    try {
      const updated = await setAlbumCollecting(album.id, next);
      onToast(
        next
          ? 'Getting it myself: automatic downloads are off for this album'
          : 'Automatic downloads are back on for this album',
        'ok'
      );
      onAlbumUpdated?.(updated);
      void reload();
    } catch (err: unknown) {
      onToast(errorMessage(err, 'Failed to update album status'), 'error');
    }
  };

  const buyMenuItems: OverflowMenuItem[] = [];
  if (isAdmin && !lidarrMode && album) {
    buyMenuItems.push({
      key: 'collecting',
      label: 'Getting it myself',
      icon: <MonitorLed state="collecting" />,
      checked: !!album.collecting_since,
      title: 'Stop automatic downloads for this album while you buy or rip it',
      onSelect: () => void handleToggleCollecting(),
    });
  }
  if (isAdmin && !lidarrMode && album) {
    buyMenuItems.push({
      key: 'at-home',
      label: 'At home…',
      icon: <House className="h-3.5 w-3.5" />,
      title: 'Record the CD, vinyl or cassette you own',
      onSelect: () => setAtHomeOpen(true),
    });
  }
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
        icon: <ExternalLink className="h-3.5 w-3.5 text-[#e599cf]" />,
        onSelect: () => {
          window.open(link.url, '_blank', 'noopener,noreferrer');
        },
      });
    }
  }

  const source = album ? sourceChip(album) : null;
  const genres = album ? genreNames(album.genres).join(', ') || null : null;

  return (
    <ObsidianModal
      isOpen={album !== null}
      onClose={onClose}
      historyBacked={false}
      title="Album Details"
      subtitle={album ? `${album.title}${album.artist_name ? ` • ${album.artist_name}` : ''}` : undefined}
      footer={
        <>
          <>
            {isAdmin && lidarrMode && (
              <TapeDeckButton
                size="sm"
                disabled={searching || album === null}
                onClick={() => album && void lidarrSearch.searchAlbum(album.id)}
                icon={searching ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Search className="h-3.5 w-3.5" />}
                title="Ask Lidarr to search for this album"
              >
                Search
              </TapeDeckButton>
            )}
            {isAdmin && !lidarrMode && (
              <TapeDeckButton
                size="sm"
                disabled={album === null}
                onClick={() =>
                  album &&
                  setSearchTarget({
                    artist: album.artist_name || 'Unknown Artist',
                    album: album.title,
                    itemType: 'album',
                    albumId: album.id,
                  })
                }
                icon={<ListFilter className="h-3.5 w-3.5" />}
                title="Search indexers and pick a release"
              >
                Manual search
              </TapeDeckButton>
            )}
            {isAdmin && !lidarrMode && (
              <TapeDeckButton
                size="sm"
                disabled={album === null}
                onClick={() => album && onImportFiles(album)}
                icon={<FolderInput className="h-3.5 w-3.5" />}
              >
                Import files&hellip;
              </TapeDeckButton>
            )}
            {isAdmin && !lidarrMode && onRenameFiles && (
              <TapeDeckButton
                size="sm"
                disabled={album === null}
                onClick={() => album && onRenameFiles(album)}
                icon={<FileText className="h-3.5 w-3.5" />}
                title="Rename files for this album based on naming pattern"
              >
                Rename files&hellip;
              </TapeDeckButton>
            )}
            {isAdmin && !lidarrMode && onRetagFiles && (
              <TapeDeckButton
                size="sm"
                disabled={album === null}
                onClick={() => album && onRetagFiles(album)}
                icon={<Tag className="h-3.5 w-3.5" />}
                title="Retag files for this album"
              >
                Retag files&hellip;
              </TapeDeckButton>
            )}
            {isAdmin && !lidarrMode && (
              <TapeDeckButton
                size="sm"
                variant="danger"
                disabled={album === null || (album.track_file_count ?? 0) === 0}
                onClick={() => setDeleteOpen(true)}
                icon={<Trash2 className="h-3.5 w-3.5" />}
                title="Move this album's files to the recycle bin"
              >
                Delete files&hellip;
              </TapeDeckButton>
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
            {canCollect && (
              <TapeDeckButton
                size="sm"
                onClick={() => album && onCollect(album)}
                icon={<BookmarkPlus className="h-3.5 w-3.5 text-[#e5a00d]" />}
              >
                Collect
              </TapeDeckButton>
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
      {album && (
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
              <ItemOriginCaption entity="album" entityId={album.id} title={album.title ?? ""} canReject={isAdmin && !lidarrMode} onToast={onToast} />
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
            canReject={isAdmin && !lidarrMode}
            onToast={onToast}
            albumMonitored={album.monitored === true}
            albumCollecting={!!album.collecting_since}
            artistExcluded={album?.excluded === true || (album?.exclusion_reason ? album.exclusion_reason.toLowerCase().startsWith('excluded artist') : false)}
            onRefresh={reload}
            onOpenAlbum={onOpenAlbum}
            rowActions={
              isAdmin
                ? (t) => {
                    const artist = album.artist_name || 'Unknown Artist';
                    const actions: ListRowAction[] = [];
                    if (!lidarrMode) {
                      actions.push({
                        key: 'search',
                        label: 'Manual search',
                        icon: <ListFilter className="h-3.5 w-3.5" />,
                        onSelect: () =>
                          setSearchTarget({
                            artist,
                            album: album.title,
                            title: t.title,
                            itemType: 'track',
                            albumId: album.id,
                            trackId: t.id,
                          }),
                      });
                    }
                    const existing = issuesHook.findActive(t.title ?? '', artist);
                    if (existing) {
                      actions.push({
                        key: 'report',
                        label: 'View your report',
                        icon: <Flag className="h-3.5 w-3.5" />,
                        onSelect: () => setViewIssueId(existing.id),
                      });
                    } else {
                      actions.push({
                        key: 'report',
                        label: 'Report issue',
                        icon: <Flag className="h-3.5 w-3.5" />,
                        onSelect: () => setReportTrack(t),
                      });
                    }
                    return actions;
                  }
                : undefined
            }
            rowChips={(t) => {
              const ex = issuesHook.findActive(t.title ?? '', album.artist_name || 'Unknown Artist');
              return ex ? <IssueStatusChip status={ex.status} /> : null;
            }}
            onToggleMonitored={(id, cur) => void handleToggle(id, cur)}
          />
        </div>
      )}
      <AtHomeModal
        album={atHomeOpen ? album : null}
        onClose={() => setAtHomeOpen(false)}
        onSaved={(updated) => onAlbumUpdated?.(updated)}
        onToast={onToast}
      />
      <ConfirmDialog
        isOpen={deleteOpen}
        title="Delete this album's files?"
        confirmLabel="Delete files"
        onConfirm={() => void handleDeleteFiles()}
        onCancel={() => setDeleteOpen(false)}
        busy={deleteBusy}
      >
        <p>
          The files go to the recycle bin. The album stays in your library, and if it&apos;s monitored TrackSeerr will
          look for it again. Files a download client is still seeding are kept.
        </p>
      </ConfirmDialog>
      <ManualSearchModal target={searchTarget} onClose={() => setSearchTarget(null)} onToast={onToast} />
      <ReportIssueModal
        isOpen={reportTrack !== null}
        onClose={() => setReportTrack(null)}
        mediaTitle={reportTrack?.title ?? ''}
        artist={album?.artist_name || 'Unknown Artist'}
        reference={album && reportTrack ? { albumId: String(album.id), trackId: String(reportTrack.id) } : undefined}
        types={MEDIA_ISSUE_TYPES}
        isAdmin
        onSubmit={issuesHook.submit}
      />
      <IssueDetailModal
        issueId={viewIssueId}
        isAdmin={false}
        onClose={() => setViewIssueId(null)}
        onChanged={(c) => {
          if (c) issuesHook.patch(c);
          else void issuesHook.refresh();
        }}
      />
    </ObsidianModal>
  );
};
