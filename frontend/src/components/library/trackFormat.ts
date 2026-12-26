import type { StatusTone } from '@/components/ui';
import type { TrackItem } from '@/types/models';

export interface QualityBadge {
  label: string;
  tone: StatusTone;
  title?: string;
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

function ownedBadge(track: TrackItem, label: string): QualityBadge {
  if (track.file?.cutoff_met === false) {
    return {
      label,
      tone: 'attention',
      title: `Below quality cutoff (${label}), upgrade wanted`,
    };
  }
  return { label, tone: 'success' };
}

const LOSSLESS_CODECS = new Set(['FLAC', 'ALAC', 'WAV', 'AIFF', 'APE', 'WV']);
const LOSSY_CODECS = new Set(['MP3', 'AAC', 'M4A', 'OGG', 'OPUS', 'WMA']);

function resolveCodec(codec?: string | null, filePath?: string | null): string | null {
  const fromCodec = codec?.trim().toUpperCase();
  if (fromCodec) return fromCodec;
  if (!filePath) return null;
  const lastDot = filePath.lastIndexOf('.');
  if (lastDot === -1 || lastDot === filePath.length - 1) return null;
  return filePath.slice(lastDot + 1).trim().toUpperCase() || null;
}

function formatFileLabel(file: NonNullable<TrackItem['file']>): string {
  const codec = resolveCodec(file.codec, file.file_path);
  if (codec && LOSSLESS_CODECS.has(codec)) {
    return file.bits_per_sample ? `${codec} ${file.bits_per_sample}bit` : codec;
  }
  if (codec && LOSSY_CODECS.has(codec)) {
    const kbps = file.bitrate ? Math.round(file.bitrate / 1000) : 0;
    return kbps > 0 ? `${codec} ${kbps}` : codec;
  }
  return 'Available';
}

/**
 * Badge for a track's file state. A file-less track reads "Missing" only when it is wanted:
 * explicitly unmonitored tracks, or tracks on an unmonitored album (Lidarr tracks carry
 * `monitored: null`, so the album's flag decides), read "Unmonitored" instead.
 * When the artist owns the track on another release, it reads "On <album>" instead.
 * A file-less track on a "Getting it myself" album reads violet "Getting it" instead.
 * Owned files are green (`success`) when they meet the quality profile cutoff (or when
 * `cutoff_met` is null/undefined), and amber (`attention`) when `cutoff_met === false`.
 */
export function getQualityBadge(track: TrackItem, albumMonitored?: boolean, collecting: boolean = false): QualityBadge {
  const file = track.file;
  const wanted = track.monitored === true || (track.monitored == null && albumMonitored !== false);
  if (!file && !track.has_file) {
    if (track.owned_elsewhere) {
      return { label: `On ${track.owned_elsewhere.album_title ?? 'another release'}`, tone: 'success' };
    }
    if (collecting) {
      return { label: 'Getting it', tone: 'collecting', title: "Getting it myself: you're buying or ripping this" };
    }
    if (!wanted) return { label: 'Unmonitored', tone: 'neutral' };
    return { label: 'Missing', tone: 'attention' };
  }
  const qualityLabel = [file?.quality, file?.quality_name]
    .map((q) => q?.trim())
    .find((q) => q && q !== 'Unknown');
  if (qualityLabel) {
    return ownedBadge(track, qualityLabel);
  }
  if (file) {
    return ownedBadge(track, formatFileLabel(file));
  }
  if (track.has_file) return ownedBadge(track, 'Available');
  if (!wanted) return { label: 'Unmonitored', tone: 'neutral' };
  return { label: 'Missing', tone: 'attention' };
}

/**
 * Compact badge for the desktop Tracks outline: owned-elsewhere tracks show a short
 * "Elsewhere" chip so they fit the narrow Format column without overflowing.
 */
export function getOutlineQualityBadge(
  track: TrackItem,
  albumMonitored?: boolean,
  collecting: boolean = false
): QualityBadge {
  if (!track.file && !track.has_file && track.owned_elsewhere) {
    return {
      label: 'Elsewhere',
      tone: 'success',
      title: `Owned on ${track.owned_elsewhere.album_title ?? 'another release'}`,
    };
  }
  return getQualityBadge(track, albumMonitored, collecting);
}

const QUALITY_LOSSY_RE = /(\d+)\s*k?bps|\b(MP3|AAC|OGG|OPUS|M4A|WMA)\s+(\d+)/i;

/** Numeric rank matching `getQualityBadge` order: lossless hi-res > lossless > lossy by bitrate > missing (-1). */
export function qualityRank(track: TrackItem): number {
  const file = track.file;
  if (!file && !track.has_file) return -1;
  if (!file) return 1;

  const codec = resolveCodec(file.codec, file.file_path);
  const label = [file.quality, file.quality_name].find((q) => q && q.trim() && q.trim() !== 'Unknown')?.toUpperCase() ?? '';
  const isLossless =
    (codec !== null && LOSSLESS_CODECS.has(codec)) ||
    /\b(FLAC|ALAC|WAV|AIFF|APE|WV|LOSSLESS)\b/.test(label);

  if (isLossless) {
    const bits = file.bits_per_sample ?? 16;
    const rate = file.sample_rate ?? 44100;
    const isHiRes = bits > 16 || rate > 48000 || /\b24\s*-?\s*BIT\b|\bHI-?RES\b/.test(label);
    return (isHiRes ? 3_000_000 : 2_000_000) + bits * 1000 + Math.round(rate / 100);
  }

  let bitrate = file.bitrate && file.bitrate > 0 ? file.bitrate : 0;
  if (bitrate === 0 && label) {
    const match = QUALITY_LOSSY_RE.exec(label);
    const kbps = match ? Number(match[1] ?? match[3]) : 0;
    if (Number.isFinite(kbps) && kbps > 0) bitrate = kbps * 1000;
  }
  return 1_000_000 + bitrate;
}
