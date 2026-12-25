import React from 'react';
import type { TrackItem } from '@/types/models';
import { formatBytes, formatDateTime, orDash, type FlatListColumn } from '@/components/lists';
import { formatDuration } from '@/components/system/formatters';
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
  render: (track: TrackItem, deps: TrackColumnDeps) => React.ReactNode;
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

function formatTrackNumber(track: TrackItem): string {
  if (track.track_number == null) return '—';
  if (track.disc_number != null && track.disc_number > 1) {
    return `${track.disc_number}-${String(track.track_number).padStart(2, '0')}`;
  }
  return String(track.track_number);
}

function formatBitrate(file: TrackItem['file']): string {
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

export const TRACK_COLUMN_DEFS: ReadonlyArray<TrackColumnDef> = [
  {
    key: 'art',
    label: '',
    width: '32px',
    render: (t) => (
      <CoverImage
        src={t.album_cover_url ? sizedArtUrl(t.album_cover_url, 250) : null}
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
    key: 'track',
    label: '#',
    width: '44px',
    align: 'right',
    render: (t) => <span className="tabular-nums text-neutral-500">{formatTrackNumber(t)}</span>,
  },
  {
    key: 'title',
    label: 'Title',
    sortKey: 'title',
    width: 'minmax(0,1.4fr)',
    render: (t, deps) => linkCell(t.title, t.album_id, 'album', deps.onOpenAlbum, 'text-white font-semibold'),
  },
  {
    key: 'time',
    label: 'Time',
    sortKey: 'duration',
    width: '64px',
    align: 'right',
    render: (t) => (
      <span className="tabular-nums text-neutral-400">
        {t.duration_seconds != null && t.duration_seconds > 0 ? formatDuration(t.duration_seconds * 1000) : '—'}
      </span>
    ),
  },
  {
    key: 'artist',
    label: 'Artist',
    sortKey: 'artist',
    width: 'minmax(0,1fr)',
    render: (t, deps) => linkCell(t.artist_name, t.artist_id, 'artist', deps.onOpenArtist, 'text-neutral-400'),
  },
  {
    key: 'album',
    label: 'Album',
    sortKey: 'album',
    width: 'minmax(0,1fr)',
    render: (t, deps) => linkCell(t.album_title, t.album_id, 'album', deps.onOpenAlbum, 'text-neutral-400'),
  },
  {
    key: 'year',
    label: 'Year',
    sortKey: 'year',
    width: '64px',
    render: (t) => <span className="tabular-nums text-neutral-400">{t.year || '—'}</span>,
  },
  {
    key: 'genre',
    label: 'Genre',
    width: '120px',
    render: (t) => <span className="text-neutral-400">{t.genre || '—'}</span>,
  },
  {
    key: 'format',
    label: 'Format',
    width: '130px',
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
    width: '90px',
    align: 'right',
    render: (t) => <span className="tabular-nums text-neutral-400">{formatBitrate(t.file)}</span>,
  },
  {
    key: 'sample',
    label: 'Sample',
    width: '110px',
    render: (t) => <span className="tabular-nums text-neutral-400">{formatSample(t.file)}</span>,
  },
  {
    key: 'size',
    label: 'Size',
    sortKey: 'size_bytes',
    width: '90px',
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
    width: '90px',
    align: 'right',
    render: () => <span className="tabular-nums text-neutral-500">—</span>,
  },
  {
    key: 'added',
    label: 'Added',
    sortKey: 'added_at',
    width: '150px',
    render: (t) => (
      <span className="tabular-nums text-neutral-400">{t.created_at ? formatDateTime(t.created_at) : '—'}</span>
    ),
  },
];

/** Builds desktop `FlatListColumn<TrackItem>[]` in registry order for the given visible column keys. */
export function buildTrackColumns(
  visible: ReadonlyArray<string>,
  deps: TrackColumnDeps
): FlatListColumn<TrackItem>[] {
  const visibleSet = new Set(visible);
  const cols: FlatListColumn<TrackItem>[] = [];
  for (const def of TRACK_COLUMN_DEFS) {
    if (def.key === 'art') {
      if (!deps.art) continue;
    } else if (def.key !== 'title' && !visibleSet.has(def.key)) {
      continue;
    }
    cols.push({
      key: def.sortKey ?? def.key,
      label: def.label,
      sortable: Boolean(def.sortKey),
      width: def.width,
      align: def.align,
      truncate: def.key !== 'art' && def.key !== 'format',
      render: (t) => def.render(t, deps),
    });
  }
  return cols;
}
