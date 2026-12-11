import React from 'react';
import type { LibraryStats } from '@/types/models';
import { SourceBadge, formatBytes } from '@/components/lists';
import { LedJewel, type ArtistLedKind } from './ArtistStatusBadge';

export type LibraryStatsTab = 'artists' | 'albums' | 'tracks' | 'collections';

export interface LibraryStatsBarProps {
  stats: LibraryStats | null;
  tab?: LibraryStatsTab;
}

interface Stat {
  key: string;
  label: string;
  value: string;
  accent?: boolean;
}

const fmt = (n: number): string => n.toLocaleString();

function buildArtistsStats(s: LibraryStats): Stat[] {
  const out: Stat[] = [{ key: 'artists', label: 'Artists', value: fmt(s.artist_count) }];
  if (typeof s.monitored_artist_count === 'number') {
    out.push({ key: 'mon', label: 'Monitored', value: fmt(s.monitored_artist_count), accent: true });
  }
  if (typeof s.unmonitored_artist_count === 'number') {
    out.push({ key: 'unmon', label: 'Unmonitored', value: fmt(s.unmonitored_artist_count) });
  }
  if (typeof s.continuing_artist_count === 'number') {
    out.push({ key: 'cont', label: 'Continuing', value: fmt(s.continuing_artist_count) });
  }
  if (typeof s.ended_artist_count === 'number') {
    out.push({ key: 'ended', label: 'Ended', value: fmt(s.ended_artist_count) });
  }
  out.push({ key: 'albums', label: 'Albums', value: fmt(s.album_count) });
  out.push({ key: 'tracks', label: 'Tracks', value: fmt(s.track_count) });
  if (typeof s.total_track_count === 'number' && s.total_track_count !== s.track_count) {
    out.push({ key: 'alltracks', label: 'All editions', value: fmt(s.total_track_count) });
  }
  const files = s.track_file_count ?? s.file_count;
  if (typeof files === 'number') out.push({ key: 'files', label: 'Track files', value: fmt(files) });
  if (typeof s.missing_track_count === 'number') {
    out.push({ key: 'missing', label: 'Missing', value: fmt(s.missing_track_count), accent: s.missing_track_count > 0 });
  }
  if (typeof s.cutoff_unmet_track_count === 'number') {
    out.push({ key: 'cutoff', label: 'Below cutoff', value: fmt(s.cutoff_unmet_track_count), accent: s.cutoff_unmet_track_count > 0 });
  }
  if (typeof s.total_size_bytes === 'number') out.push({ key: 'size', label: 'On disk', value: formatBytes(s.total_size_bytes) });
  return out;
}

function buildAlbumsStats(s: LibraryStats): Stat[] {
  const out: Stat[] = [{ key: 'albums', label: 'Albums', value: fmt(s.album_count) }];
  if (typeof s.complete_album_count === 'number') {
    out.push({ key: 'complete', label: 'Complete', value: fmt(s.complete_album_count) });
  }
  if (typeof s.partial_album_count === 'number') {
    out.push({ key: 'partial', label: 'Partly owned', value: fmt(s.partial_album_count) });
  }
  if (typeof s.complete_album_count === 'number' && typeof s.partial_album_count === 'number') {
    const notOwned = Math.max(0, s.album_count - s.complete_album_count - s.partial_album_count);
    out.push({ key: 'notowned', label: 'Not owned', value: fmt(notOwned) });
  }
  if (typeof s.cutoff_unmet_album_count === 'number') {
    out.push({ key: 'cutoff', label: 'Below cutoff', value: fmt(s.cutoff_unmet_album_count), accent: s.cutoff_unmet_album_count > 0 });
  }
  if (typeof s.total_size_bytes === 'number') out.push({ key: 'size', label: 'On disk', value: formatBytes(s.total_size_bytes) });
  return out;
}

function buildTracksStats(s: LibraryStats): Stat[] {
  const out: Stat[] = [{ key: 'tracks', label: 'Tracks', value: fmt(s.track_count) }];
  if (typeof s.total_track_count === 'number' && s.total_track_count !== s.track_count) {
    out.push({ key: 'alltracks', label: 'All editions', value: fmt(s.total_track_count) });
  }
  const files = s.track_file_count ?? s.file_count;
  if (typeof files === 'number') out.push({ key: 'files', label: 'Track files', value: fmt(files) });
  if (typeof s.missing_track_count === 'number') {
    out.push({ key: 'missing', label: 'Missing', value: fmt(s.missing_track_count), accent: s.missing_track_count > 0 });
  }
  if (typeof s.cutoff_unmet_track_count === 'number') {
    out.push({ key: 'cutoff', label: 'Below cutoff', value: fmt(s.cutoff_unmet_track_count), accent: s.cutoff_unmet_track_count > 0 });
  }
  if (typeof s.total_size_bytes === 'number') out.push({ key: 'size', label: 'On disk', value: formatBytes(s.total_size_bytes) });
  return out;
}

/** Builds only the stats the payload carries; every field of LibraryStats beyond the three counts is optional. */
function buildStats(s: LibraryStats, tab: LibraryStatsTab): Stat[] {
  switch (tab) {
    case 'albums':
      return buildAlbumsStats(s);
    case 'tracks':
      return buildTracksStats(s);
    case 'artists':
    case 'collections':
      return buildArtistsStats(s);
  }
}

const LEGEND: ReadonlyArray<{ key: string; kind: ArtistLedKind; ended: boolean; text: string }> = [
  { key: 'c', kind: 'complete', ended: false, text: 'done' },
  { key: 'g', kind: 'upgrade', ended: false, text: 'upgrade wanted' },
  { key: 'm', kind: 'missing', ended: false, text: 'missing, monitored' },
  { key: 'v', kind: 'collecting', ended: false, text: 'getting it myself' },
  { key: 'a', kind: 'active', ended: false, text: 'downloading' },
  { key: 'u', kind: 'unmonitored', ended: false, text: 'unmonitored' },
  { key: 'e', kind: 'complete', ended: true, text: 'square = ended' },
];

/** Library totals as a compact readout; rendered at the bottom of the scrolled list. */
export const LibraryStatsBar: React.FC<LibraryStatsBarProps> = ({ stats, tab = 'artists' }) => {
  if (!stats) return null;
  const items = buildStats(stats, tab);
  const showLegend = tab === 'artists' || tab === 'albums' || tab === 'tracks';
  const legendItems = tab === 'artists' ? LEGEND : LEGEND.filter((l) => l.key !== 'e');
  return (
    <footer
      aria-label="Library statistics"
      className="mx-3 mb-3 mt-1 rounded-[4px] border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 py-2 font-mono"
    >
      <dl className="flex flex-wrap items-baseline gap-x-4 gap-y-1">
        {items.map((it) => (
          <div key={it.key} className="flex items-baseline gap-1.5">
            <dt className="text-micro uppercase tracking-widest text-[var(--text-muted)]">{it.label}</dt>
            <dd
              className={`text-xs font-bold tabular-nums ${it.accent ? 'text-[var(--accent-amber)]' : 'text-[var(--text-primary)]'}`}
            >
              {it.value}
            </dd>
          </div>
        ))}
        <SourceBadge mode={stats.source ?? null} />
      </dl>
      {showLegend && (
        <p className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-micro uppercase tracking-wider text-[var(--text-muted)]">
          <span>Status</span>
          {legendItems.map((l) => (
            <span key={l.key} className="inline-flex items-center gap-1">
              <LedJewel kind={l.kind} ended={l.ended} />
              {l.text}
            </span>
          ))}
        </p>
      )}
    </footer>
  );
};
