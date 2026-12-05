import React, { useState } from 'react';
import { ExternalLink, History } from 'lucide-react';
import type { TrackItem } from '@/types/models';
import { TactileSwitch, CassetteLoader, ListRow, StatusChip, type ListRowAction } from '@/components/ui';
import { ItemHistoryModal } from './ItemHistoryModal';
import { formatTrackDuration, getQualityBadge, trackSeconds } from './trackFormat';

export interface AlbumTrackListProps {
  tracks: TrackItem[];
  loading: boolean;
  error: string | null;
  isAdmin: boolean;
  /** False in Lidarr mode: Lidarr has no per-track monitoring (the route is 409). */
  canMonitorTracks?: boolean;
  onToggleMonitored: (trackId: number | string, currentMonitored: boolean) => void;
  /** Extra per-row actions placed in the row overflow menu. */
  rowActions?: (track: TrackItem) => ListRowAction[];
  /** Extra chips rendered after the quality chip. */
  rowChips?: (track: TrackItem) => React.ReactNode;
  /** Tailwind max-height class that makes the list scroll internally. */
  scrollClass?: string;
  /** Default true: a track's title is a text link that opens that track's history. */
  trackHistory?: boolean;
  /** The album's monitored flag; file-less tracks on an unmonitored album read "Unmonitored". */
  albumMonitored?: boolean;
  /** Shows "Reject current release" in a track's history (admin, native mode). Needs `onToast`. */
  canReject?: boolean;
  onToast?: (msg: string, tone?: 'ok' | 'error') => void;
  /** Opens the specified album detail view when clicking an "On <album>" badge. */
  onOpenAlbum?: (albumId: string) => void;
  /** True when the parent artist (or album) is excluded. */
  artistExcluded?: boolean;
  /** Callback to refresh tracks/record after an exclusion changes. */
  onRefresh?: () => void;
}

/** One album's tracks (from the paged endpoint) with quality badge and monitoring switch. */
export const AlbumTrackList: React.FC<AlbumTrackListProps> = ({
  tracks,
  loading,
  error,
  isAdmin,
  canMonitorTracks = true,
  onToggleMonitored,
  rowActions,
  rowChips,
  scrollClass = '',
  trackHistory = true,
  albumMonitored,
  canReject = false,
  onToast,
  onOpenAlbum,
  artistExcluded = false,
  onRefresh,
}) => {
  const [historyTrack, setHistoryTrack] = useState<TrackItem | null>(null);
  if (loading) {
    return (
      <div className="flex justify-center py-6">
        <CassetteLoader size="sm" />
      </div>
    );
  }
  if (error) {
    return (
      <p role="alert" className="text-xs text-red-300 font-mono py-4 text-center">
        {error}
      </p>
    );
  }
  if (tracks.length === 0) {
    return <p className="text-xs text-neutral-500 font-mono py-4 text-center">No tracks registered for this album.</p>;
  }
  return (
    <>
    <div
      className={`flex flex-col gap-1 ${scrollClass ? `${scrollClass} overflow-y-auto` : ''}`}
    >
      {tracks.map((t) => {
        const badge = getQualityBadge(t, albumMonitored);
        const isExcluded = t.excluded === true;
        const isMonitored = !isExcluded && t.monitored === true;
        const ownedAlbumId = t.owned_elsewhere?.album_id;
        const mbRecordingId = t.mb_recording_id;
        const showSwitch = isAdmin && canMonitorTracks && (t.monitored !== null || isExcluded);

        const actions: ListRowAction[] = [];
        if (trackHistory) {
          actions.push({
            key: 'history',
            label: 'History',
            icon: <History className="h-3.5 w-3.5" />,
            onSelect: () => setHistoryTrack(t),
          });
        }
        if (rowActions) {
          actions.push(...rowActions(t));
        }
        if (mbRecordingId) {
          actions.push({
            key: 'mb',
            label: 'Open on MusicBrainz',
            icon: <ExternalLink className="h-3.5 w-3.5" />,
            onSelect: () =>
              window.open(`https://musicbrainz.org/recording/${mbRecordingId}`, '_blank', 'noopener,noreferrer'),
          });
        }

        const qualityChip = (
          <StatusChip
            tone={badge.tone}
            title={t.owned_elsewhere ? `Owned on ${t.owned_elsewhere.album_title ?? 'another release'}` : badge.title}
            className="max-w-[7rem] sm:max-w-[10rem]"
          >
            {badge.label}
          </StatusChip>
        );

        const chips = (
          <>
            {isExcluded ? (
              <StatusChip tone="off" title={t.exclusion_reason || 'Excluded'}>
                Excluded
              </StatusChip>
            ) : ownedAlbumId && onOpenAlbum ? (
              <button
                type="button"
                onClick={() => onOpenAlbum(ownedAlbumId)}
                title={`Open ${t.owned_elsewhere?.album_title ?? 'another release'}`}
                aria-label={`Open ${t.owned_elsewhere?.album_title ?? 'another release'}`}
                className="inline-flex focus:outline-none focus-visible:ring-1 focus-visible:ring-[var(--accent-amber)] rounded-[3px]"
              >
                {qualityChip}
              </button>
            ) : (
              qualityChip
            )}
            {rowChips?.(t)}
          </>
        );

        const trailing =
          mbRecordingId || showSwitch ? (
            <div className="flex items-center gap-2">
              {mbRecordingId && (
                <a
                  href={`https://musicbrainz.org/recording/${mbRecordingId}`}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="relative hidden sm:inline-flex h-6 w-6 shrink-0 items-center justify-center rounded-[3px] bg-[#ba478f]/20 text-[#e599cf] border border-[#ba478f]/40 hover:bg-[#ba478f]/30 transition-colors after:absolute after:-inset-1 after:content-['']"
                  title="Open recording on MusicBrainz"
                  aria-label="Open recording on MusicBrainz"
                >
                  <ExternalLink className="h-3.5 w-3.5" />
                </a>
              )}
              {showSwitch && (
                <TactileSwitch
                  checked={isMonitored}
                  disabled={isExcluded}
                  variant={isExcluded ? 'danger' : 'default'}
                  title={
                    isExcluded
                      ? `${t.exclusion_reason || 'Excluded'}. Remove the exclusion to monitor it.`
                      : undefined
                  }
                  onChange={() => onToggleMonitored(t.id, isMonitored)}
                  ariaLabel={isExcluded ? `Excluded: ${t.title}` : `Monitor ${t.title}`}
                />
              )}
            </div>
          ) : undefined;

        return (
          <ListRow
            key={t.id}
            leading={
              <span className="inline-block w-6 text-right font-mono text-xs text-neutral-500">
                {t.track_number || 1}
              </span>
            }
            title={
              trackHistory ? (
                <button
                  type="button"
                  onClick={() => setHistoryTrack(t)}
                  className="max-w-full truncate text-left hover:text-white hover:underline"
                  title={`${t.title} \u2014 view history`}
                >
                  {t.title}
                </button>
              ) : (
                t.title
              )
            }
            titleText={t.title ?? ''}
            subtitle={formatTrackDuration(trackSeconds(t))}
            chips={chips}
            actions={actions.length > 0 ? actions : undefined}
            trailing={trailing}
            tone={isExcluded ? 'dim' : 'default'}
          />
        );
      })}
    </div>
    {historyTrack && (
      <ItemHistoryModal
        isOpen
        onClose={() => setHistoryTrack(null)}
        entity="track"
        entityId={String(historyTrack.id)}
        title={historyTrack.title ?? ''}
        canReject={canReject}
        onToast={onToast}
        excluded={historyTrack.excluded === true}
        exclusionId={historyTrack.exclusion_id}
        exclusionReason={historyTrack.exclusion_reason}
        artistExcluded={artistExcluded || (historyTrack.exclusion_reason ? historyTrack.exclusion_reason.toLowerCase().startsWith('excluded artist') : false)}
        onExclusionChanged={onRefresh}
      />
    )}
    </>
  );
};
