import React from 'react';
import type { TrackItem } from '@/types/models';
import { formatBytes, formatDateTime, orDash, type FlatListColumn } from '@/components/lists';
import { StatusChip } from '@/components/ui';
import { CoverImage } from './CoverImage';
import { sizedArtUrl } from './artSrc';
import { getQualityBadge } from './trackFormat';

export interface TrackColumnDeps {
  art: boolean;
  onOpenArtist: (id: string) => void;
  onOpenAlbum: (id: string) => void;
}

export interface TrackColumnDef {
  key: string;
  label: string;
  sortKey?: string;
  width: string;
  align?: 'left' | 'right';
  render?: (track: TrackItem, deps: TrackColumnDeps) => React.ReactNode;
}

/** A table cell that opens an artist or album; plain text when the track carries no id. */
export function linkCell(
  text: string | null | undefined,
  id: string | null | undefined,
  kind: 'artist' | 'album',
  onOpen: (id: string) => void,
  className = ''
): React.ReactNode {
  const label = orDash(text);
  if (!id || !text) {
    return className ? <span className={className}>{label}</span> : label;
  }
  return (
    <button
      type="button"
      onClick={(e) => {
        e.stopPropagation();
        onOpen(id);
      }}
      className={`min-w-0 max-w-full truncate text-left hover:text-white hover:underline ${className}`}
      title={`Open ${kind}: ${text}`}
      aria-label={`Open ${kind} ${text}`}
    >
      {label}
    </button>
  );
}

export function formatTrackNumber(track: TrackItem): string {
  if (track.track_number == null) return '—';
  if (track.disc_number != null && track.disc_number > 1) {
    return `${track.disc_number}-${String(track.track_number).padStart(2, '0')}`;
  }
  return String(track.track_number);
}

export function formatBitrate(file: TrackItem['file']): string {
  if (!file?.bitrate || file.bitrate <= 0) return '—';
  return `${Math.round(file.bitrate / 1000).toLocaleString()} kbps`;
}

function formatSample(file: TrackItem['file']): string {
  if (!file) return '—';
  const parts: string[] = [];
  if (file.bits_per_sample != null && file.bits_per_sample > 0) {
    parts.push(`${file.bits_per_sample}-bit`);
  }
  if (file.sample_rate != null && file.sample_rate > 0) {
    const khz = Number((file.sample_rate / 1000).toFixed(1));
    parts.push(`${khz} kHz`);
  }
  return parts.length > 0 ? parts.join(' / ') : '—';
}

export function formatTrackTime(seconds: number | null | undefined): string {
  if (seconds == null || seconds <= 0 || !Number.isFinite(seconds)) return '—';
  const total = Math.round(seconds);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  if (h > 0) {
    return `${h}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
  }
  return `${m}:${String(s).padStart(2, '0')}`;
}

/** Formats an ISO timestamp as a short calendar date for the Added column. */
export function formatAddedDate(iso: string | null | undefined): string {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' });
}

const UPPER_GENRE_WORDS: ReadonlySet<string> = new Set(['edm', 'uk', 'us', 'idm', 'r&b', 'dnb']);

/** Formats comma/slash-separated genre names in title case with common acronyms uppercased. */
export function formatGenre(genre: string | null | undefined): string {
  if (!genre) return '—';
  const trimmed = genre.trim();
  if (!trimmed) return '—';
  return trimmed.replace(/[^\s,/;]+/g, (word) => {
    const lower = word.toLowerCase();
    if (UPPER_GENRE_WORDS.has(lower)) return lower.toUpperCase();
    return lower.charAt(0).toUpperCase() + lower.slice(1);
  });
}

export const TRACK_COLUMN_DEFS: ReadonlyArray<TrackColumnDef> = [
  {
    key: 'art',
    label: '',
    width: '28px',
    render: (t) => (
      <CoverImage
        src={t.album_cover_url ? sizedArtUrl(t.album_cover_url, 64) : null}
        alt=""
        width={24}
        height={24}
        loading="lazy"
        decoding="async"
        className="h-6 w-6 rounded-[2px] object-cover shrink-0"
        fallback={<div className="h-6 w-6 rounded-[2px] bg-obsidian-elevated shrink-0" aria-hidden="true" />}
      />
    ),
  },
  {
    key: 'artist',
    label: 'Artist',
    sortKey: 'artist',
    width: 'minmax(184px,1.6fr)',
    render: (t, deps) => linkCell(t.artist_name, t.artist_id, 'artist', deps.onOpenArtist, 'text-neutral-400'),
  },
  {
    key: 'album',
    label: 'Album',
    sortKey: 'album',
    width: 'minmax(234px,1.8fr)',
    render: (t, deps) => linkCell(t.album_title, t.album_id, 'album', deps.onOpenAlbum, 'text-neutral-400'),
  },
  {
    key: 'track',
    label: '#',
    sortKey: 'track',
    width: '36px',
    align: 'right',
    render: (t) => <span className="tabular-nums text-neutral-500">{formatTrackNumber(t)}</span>,
  },
  {
    key: 'title',
    label: 'Title',
    sortKey: 'title',
    width: 'minmax(120px,1.6fr)',
    render: (t, deps) => linkCell(t.title, t.album_id, 'album', deps.onOpenAlbum, 'text-white font-semibold'),
  },
  {
    key: 'time',
    label: 'Time',
    sortKey: 'duration',
    width: '50px',
    align: 'right',
    render: (t) => <span className="tabular-nums text-neutral-400">{formatTrackTime(t.duration_seconds)}</span>,
  },
  {
    key: 'year',
    label: 'Year',
    sortKey: 'year',
    width: '48px',
    render: (t) => <span className="tabular-nums text-neutral-400">{t.year || '—'}</span>,
  },
  {
    key: 'genre',
    label: 'Genre',
    sortKey: 'genre',
    width: 'minmax(70px,0.8fr)',
    render: (t) => <span className="text-neutral-400">{formatGenre(t.genre)}</span>,
  },
  {
    key: 'format',
    label: 'Format',
    sortKey: 'format',
    width: '84px',
    render: (t) => {
      const badge = getQualityBadge(t, undefined, t.album_collecting === true);
      return (
        <StatusChip tone={badge.tone} title={badge.title}>
          {badge.label}
        </StatusChip>
      );
    },
  },
  {
    key: 'bitrate',
    label: 'Bitrate',
    sortKey: 'bitrate',
    width: '72px',
    align: 'right',
    render: (t) => <span className="tabular-nums text-neutral-400">{formatBitrate(t.file)}</span>,
  },
  {
    key: 'sample',
    label: 'Sample',
    sortKey: 'sample',
    width: '88px',
    render: (t) => <span className="tabular-nums text-neutral-400">{formatSample(t.file)}</span>,
  },
  {
    key: 'size',
    label: 'Size',
    sortKey: 'size_bytes',
    width: '68px',
    align: 'right',
    render: (t) => (
      <span className="tabular-nums text-neutral-400">
        {t.file?.size_bytes ? formatBytes(t.file.size_bytes) : '—'}
      </span>
    ),
  },
  {
    key: 'popularity',
    label: 'Popularity',
    sortKey: 'popularity',
    width: '88px',
    align: 'right',
  },
  {
    key: 'added',
    label: 'Added',
    sortKey: 'added_at',
    width: '92px',
    render: (t) => (
      <span className="tabular-nums text-neutral-400" title={t.created_at ? formatDateTime(t.created_at) : undefined}>
        {formatAddedDate(t.created_at)}
      </span>
    ),
  },
];

export const TRACK_COLUMN_DEF_MAP: ReadonlyMap<string, TrackColumnDef> = new Map(
  TRACK_COLUMN_DEFS.map((def) => [def.key, def])
);

/** Builds desktop `FlatListColumn<TrackItem>[]` in the caller's column order for the given visible column keys. */
export function buildTrackColumns(
  visible: ReadonlyArray<string>,
  deps: TrackColumnDeps
): FlatListColumn<TrackItem>[] {
  const seen = new Set<string>();
  const orderedKeys: string[] = [];
  if (deps.art) {
    seen.add('art');
    orderedKeys.push('art');
  }
  for (const key of ['artist', 'album']) {
    if (visible.includes(key) && !seen.has(key)) {
      seen.add(key);
      orderedKeys.push(key);
    }
  }
  for (const key of visible) {
    if (key === 'art' || seen.has(key) || !TRACK_COLUMN_DEF_MAP.has(key)) continue;
    seen.add(key);
    orderedKeys.push(key);
  }
  if (!seen.has('title')) {
    orderedKeys.push('title');
  }

  const cols: FlatListColumn<TrackItem>[] = [];
  for (const key of orderedKeys) {
    const def = TRACK_COLUMN_DEF_MAP.get(key);
    if (!def) continue;
    cols.push({
      key: def.sortKey ?? def.key,
      label: def.label,
      sortable: Boolean(def.sortKey),
      width: def.width,
      align: def.align,
      truncate: def.key !== 'art' && def.key !== 'format',
      render: (t) => (def.render ? def.render(t, deps) : null),
    });
  }
  return cols;
}
