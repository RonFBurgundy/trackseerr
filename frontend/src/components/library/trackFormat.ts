import type { StatusTone } from '@/components/ui';
import type { TrackItem } from '@/types/models';

export interface QualityBadge {
  label: string;
  tone: StatusTone;
}

/** Track length in seconds from `duration_seconds`, the only duration field the backend sends. */
export function trackSeconds(track: TrackItem): number | undefined {
  if (typeof track.duration_seconds === 'number' && track.duration_seconds > 0) return track.duration_seconds;
  return undefined;
}

export function formatTrackDuration(seconds?: number): string {
  if (!seconds || seconds <= 0) return '--:--';
  const totalSeconds = Math.floor(seconds);
  const m = Math.floor(totalSeconds / 60);
  const s = totalSeconds % 60;
  return `${m}:${s < 10 ? '0' : ''}${s}`;
}

/**
 * Badge for a track's file state. A file-less track reads "Missing" only when it is wanted:
 * explicitly unmonitored tracks, or tracks on an unmonitored album (Lidarr tracks carry
 * `monitored: null`, so the album's flag decides), read "Unmonitored" instead.
 * When the artist owns the track on another release, it reads "On <album>" instead.
 */
export function getQualityBadge(track: TrackItem, albumMonitored?: boolean): QualityBadge {
  const file = track.file;
  const wanted = track.monitored === true || (track.monitored == null && albumMonitored !== false);
  if (!file && !track.has_file) {
    if (track.owned_elsewhere) {
      return { label: `On ${track.owned_elsewhere.album_title ?? 'another release'}`, tone: 'success' };
    }
    if (!wanted) return { label: 'Unmonitored', tone: 'neutral' };
    return { label: 'Missing', tone: 'attention' };
  }
  if (file?.quality) {
    return { label: file.quality, tone: 'success' };
  }
  if (file) {
    // The backend sends no `format` (only `codec`), so this stays the bitrate-only path.
    const bitrate = file.bitrate;
    if (bitrate) {
      const kbps = Math.round(bitrate / 1000);
      return { label: `MP3 ${kbps}`, tone: 'success' };
    }
  }
  const path = file?.file_path ?? null;
  if (path) {
    const lower = path.toLowerCase();
    if (lower.endsWith('.flac')) return { label: 'FLAC Lossless', tone: 'success' };
    if (lower.endsWith('.mp3')) return { label: 'MP3 320', tone: 'success' };
    return { label: 'Available', tone: 'success' };
  }
  if (track.has_file) return { label: 'Available', tone: 'success' };
  if (!wanted) return { label: 'Unmonitored', tone: 'neutral' };
  return { label: 'Missing', tone: 'attention' };
}
