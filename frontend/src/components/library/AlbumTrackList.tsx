import React, { useMemo } from 'react';
import { ExternalLink } from 'lucide-react';
import type { TrackItem } from '@/types/models';
import { useLibraryInProgressView } from '@/hooks/useLibraryInProgress';
import { useMediaQuery } from '@/hooks/useMediaQuery';
import { CassetteLoader, ListRow, StatusChip, deriveStatusLed, type ListRowMonitor } from '@/components/ui';
import { formatTrackDuration, getQualityBadge, trackSeconds } from './trackFormat';
import { ToolboxDialogs, toRowActions, useToolbox, type TrackToolboxHost } from './toolbox';

export interface AlbumTrackListProps {
  tracks: TrackItem[];
  loading: boolean;
  error: string | null;
  isAdmin: boolean;
  /** False in Lidarr mode: Lidarr has no per-track monitoring (the route is 409). */
  canMonitorTracks?: boolean;
  onToggleMonitored: (trackId: number | string, currentMonitored: boolean) => void;
  /** Wires the song ⋮ toolbox (manual search, history, report, exclude). */
  toolbox: TrackToolboxHost;
  /** Extra chips rendered after the quality chip. */
  rowChips?: (track: TrackItem) => React.ReactNode;
  /** Tailwind max-height class that makes the list scroll internally. */
  scrollClass?: string;
  /** The album's monitored flag; file-less tracks on an unmonitored album read "Unmonitored". */
  albumMonitored?: boolean;
  /** The album is marked "Getting it myself": its file-less tracks show the violet light. */
  albumCollecting?: boolean;
  /** Opens the specified album detail view when clicking an "On <album>" badge. */
  onOpenAlbum?: (albumId: string) => void;
}

interface TrackRowProps {
  track: TrackItem;
  isAdmin: boolean;
  canMonitorTracks: boolean;
  onToggleMonitored: (trackId: number | string, currentMonitored: boolean) => void;
  toolbox: TrackToolboxHost;
  rowChips?: (track: TrackItem) => React.ReactNode;
  albumMonitored?: boolean;
  albumCollecting?: boolean;
  onOpenAlbum?: (albumId: string) => void;
}

/** One song: its quality, monitoring and the ⋮ toolbox (the same grouped menu as everywhere else). */
const TrackRow: React.FC<TrackRowProps> = ({
  track: t,
  isAdmin,
  canMonitorTracks,
  onToggleMonitored,
  toolbox: host,
  rowChips,
  albumMonitored,
  albumCollecting,
  onOpenAlbum,
}) => {
  const { isTrackActive } = useLibraryInProgressView();
  const tools = useToolbox('track', t, 'tracklist', host);
  const badge = getQualityBadge(t, albumMonitored, albumCollecting);
  const isExcluded = t.excluded === true;
  const isMonitored = !isExcluded && t.monitored === true;
  const ownedAlbumId = t.owned_elsewhere?.album_id;
  const mbRecordingId = t.mb_recording_id;
  const showSwitch = isAdmin && canMonitorTracks && (t.monitored !== null || isExcluded);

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

  const trailing = mbRecordingId ? (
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
  ) : undefined;

  const monitor: ListRowMonitor | undefined = showSwitch
    ? {
        state: deriveStatusLed({
          monitored: isMonitored,
          excluded: isExcluded,
          total: 1,
          files: t.has_file || t.file ? 1 : 0,
          cutoffUnmet: t.file?.cutoff_met === false ? 1 : 0,
          inProgress: isTrackActive(t),
          collecting: albumCollecting === true,
        }),
        checked: isMonitored,
        onToggle: () => onToggleMonitored(t.id, isMonitored),
        disabledReason: isExcluded ? `${t.exclusion_reason || 'Excluded'}. Remove the exclusion to monitor it.` : undefined,
        label: isExcluded ? `Excluded: ${t.title}` : `Monitor ${t.title}`,
      }
    : undefined;

  const actions = toRowActions(tools.items);

  return (
    <>
      <ListRow
        leading={
          <span className="inline-block w-6 text-right font-mono text-xs text-neutral-500">{t.track_number || 1}</span>
        }
        title={t.title}
        titleText={t.title ?? ''}
        subtitle={formatTrackDuration(trackSeconds(t))}
        chips={chips}
        actions={actions.length > 0 ? actions : undefined}
        monitor={monitor}
        trailing={trailing}
        tone={isExcluded ? 'dim' : 'default'}
      />
      <ToolboxDialogs entity="track" item={t} host={host} toolbox={tools} />
    </>
  );
};

/** One album's tracks (from the paged endpoint) with quality badge and monitoring switch. */
export const AlbumTrackList: React.FC<AlbumTrackListProps> = ({
  tracks,
  loading,
  error,
  isAdmin,
  canMonitorTracks = true,
  onToggleMonitored,
  toolbox,
  rowChips,
  scrollClass = '',
  albumMonitored,
  albumCollecting,
  onOpenAlbum,
}) => {
  const phone = useMediaQuery('(max-width: 639px)');
  const trackToolbox = useMemo<TrackToolboxHost>(() => ({ ...toolbox, phone }), [toolbox, phone]);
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
    <div className={`flex flex-col gap-1 ${scrollClass ? `${scrollClass} overflow-y-auto` : ''}`}>
      {tracks.map((t) => (
        <TrackRow
          key={t.id}
          track={t}
          isAdmin={isAdmin}
          canMonitorTracks={canMonitorTracks}
          onToggleMonitored={onToggleMonitored}
          toolbox={trackToolbox}
          rowChips={rowChips}
          albumMonitored={albumMonitored}
          albumCollecting={albumCollecting}
          onOpenAlbum={onOpenAlbum}
        />
      ))}
    </div>
  );
};
