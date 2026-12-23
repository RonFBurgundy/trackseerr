import type { EditionMismatchDetail, LibraryHealthFinding, LibraryHealthGroup } from '@/types/libraryHealth';

/** Human labels for the known finding causes; order here is the display order. */
export const CAUSE_LABELS: Readonly<Record<string, string>> = {
  folder_not_in_server: 'Folder not in the server library',
  not_scanned_yet: 'Not scanned yet',
  unsupported_format: 'Unsupported format',
  name_too_long: 'Names too long',
  corrupt: 'Corrupt or unplayable files',
  missing_tags: 'Missing tags',
  unreadable_permissions: 'Unreadable (permissions)',
  ignored_by_rule: 'Ignored by a server rule',
  unknown: 'Unknown cause',
  stale_entry: 'Stale server entries',
  weak_tag_match: 'Weak tag matches',
  edition_mismatch: "Files don't match the album's edition",
};

const CAUSE_ORDER: readonly string[] = Object.keys(CAUSE_LABELS);

export function causeLabel(cause: string): string {
  const known = CAUSE_LABELS[cause];
  if (known) return known;
  const words = cause.replace(/[_-]+/g, ' ').trim();
  return words ? words.charAt(0).toUpperCase() + words.slice(1) : 'Other';
}

export interface CauseSection {
  cause: string;
  label: string;
  groups: LibraryHealthGroup[];
}

/** Buckets groups by cause in the canonical order; unknown causes follow alphabetically. */
export function sectionsByCause(groups: readonly LibraryHealthGroup[]): CauseSection[] {
  const byCause = new Map<string, LibraryHealthGroup[]>();
  for (const g of groups) byCause.set(g.cause, [...(byCause.get(g.cause) ?? []), g]);
  const rank = (cause: string): number => {
    const i = CAUSE_ORDER.indexOf(cause);
    return i === -1 ? CAUSE_ORDER.length : i;
  };
  return Array.from(byCause.entries())
    .sort(([a], [b]) => rank(a) - rank(b) || a.localeCompare(b))
    .map(([cause, list]) => ({ cause, label: causeLabel(cause), groups: list }));
}

/** Parent directory of a path (POSIX or Windows separators); the path itself when it has no separator. */
export function parentDir(path: string): string {
  const idx = Math.max(path.lastIndexOf('/'), path.lastIndexOf('\\'));
  if (idx <= 0) return path;
  return path.slice(0, idx);
}

export function findingsOfGroup(findings: readonly LibraryHealthFinding[], group: LibraryHealthGroup): LibraryHealthFinding[] {
  return findings.filter((f) => f.group_key === group.group_key && f.kind === group.kind && f.cause === group.cause);
}

function str(value: unknown): string | null {
  return typeof value === 'string' && value.length > 0 ? value : null;
}

function num(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

const EDITION_FIELD_WORDS: Readonly<Record<string, string>> = {
  tracknumber: 'track numbers',
  totaltracks: 'total tracks',
  discnumber: 'disc numbers',
  totaldiscs: 'total discs',
  musicbrainz_trackid: 'recording IDs',
  musicbrainz_albumid: 'release ID',
  musicbrainz_releasegroupid: 'release group',
  date: 'year',
};

/** One-line summary of an edition_mismatch finding: Artist — Album · N files · differs: ... */
export function editionMismatchLine(d: EditionMismatchDetail): string {
  const head = [d.artist_name, d.album_title].filter((p): p is string => !!p).join(' — ') || 'Album';
  const parts = [head];
  if (d.file_count !== undefined) parts.push(`${d.file_count} ${d.file_count === 1 ? 'file' : 'files'}`);
  const words = (d.fields ?? []).map((f) => EDITION_FIELD_WORDS[f] ?? f.replace(/_/g, ' '));
  if (words.length > 0) parts.push(`differs: ${words.join(', ')}`);
  return parts.join(' · ');
}

export interface WeakMatchInfo {
  title: string | null;
  sourceName: string | null;
  strength: string | null;
  reason: string | null;
  fileTitle: string | null;
  fileTrack: number | null;
  fileDisc: number | null;
  fileDuration: number | null;
  trackNumber: number | null;
  discNumber: number | null;
  trackDuration: number | null;
}

/** Narrows a weak_match finding's free-form `detail` to the fields the panel shows. */
export function weakMatchInfo(finding: LibraryHealthFinding): WeakMatchInfo {
  const d = finding.detail;
  return {
    title: str(d?.title),
    sourceName: str(d?.source_name),
    strength: str(d?.strength),
    reason: str(d?.reason),
    fileTitle: str(d?.file_title),
    fileTrack: num(d?.file_track_number),
    fileDisc: num(d?.file_disc_number),
    fileDuration: num(d?.file_duration),
    trackNumber: num(d?.track_number),
    discNumber: num(d?.disc_number),
    trackDuration: num(d?.track_duration),
  };
}

const WEAK_MATCH_REASONS: Readonly<Record<string, string>> = {
  title_close: 'Matched on a close title, not an exact one.',
  title_close_tie_duration: 'Several songs had a close title, so it picked the one closest in length.',
  title_close_tie_first: 'Several songs had a close title, so it picked the first.',
  title_duplicate: 'The album has more than one song with this title.',
  title_tie_duration: 'Several songs share this title, so it picked the one closest in length.',
  title_tie_first: 'Several songs share this title, so it picked the first.',
  number_tie_duration: 'Several songs share this track number, so it picked the one closest in length.',
  number_tie_first: 'Several songs share this track number, so it picked the first.',
  wanted_preferred: 'It picked the song you asked for over the closest tag match.',
};

export function weakMatchShortLabel(reason: string | null): string | null {
  if (reason === null) return null;
  if (reason.startsWith('title_close')) return 'Close title';
  if (reason === 'title_duplicate' || reason.startsWith('title_tie_')) return 'Same title twice';
  if (reason.startsWith('number_tie_')) return 'Same track number';
  if (reason === 'wanted_preferred') return 'Picked your request';
  return 'Weak match';
}

/** Plain-English explanation of why a weak match was flagged, or null for old findings lacking `reason`. */
export function weakMatchExplanation(info: WeakMatchInfo): string | null {
  if (info.reason === null) return null;
  let fact = '';
  if (info.fileTrack !== null && info.trackNumber !== null && info.fileTrack !== info.trackNumber) {
    fact = `Track number differs: the file says ${info.fileTrack}, the album has ${info.trackNumber}. `;
  } else if (info.fileDisc !== null && info.discNumber !== null && info.fileDisc !== info.discNumber) {
    fact = `Disc differs: the file says ${info.fileDisc}, the album has ${info.discNumber}. `;
  }
  const reasonText = WEAK_MATCH_REASONS[info.reason] ?? "The tags didn't match one song exactly.";
  return `${fact}${reasonText}`;
}

export interface WeakMatchCompareRow {
  label: 'File' | 'Album';
  number: string;
  title: string;
  length: string;
}

export interface WeakMatchCompare {
  rows: [WeakMatchCompareRow, WeakMatchCompareRow];
  differs: { number: boolean; title: boolean; length: boolean };
}

function formatTrackNumber(disc: number | null, track: number | null, showDisc: boolean): string {
  if (track === null) return '—';
  return showDisc && disc !== null ? `${disc}-${track}` : String(track);
}

function formatDuration(seconds: number | null): string {
  if (seconds === null || seconds < 0) return '—';
  const total = Math.round(seconds);
  const mins = Math.floor(total / 60);
  const secs = total % 60;
  return `${mins}:${secs.toString().padStart(2, '0')}`;
}

/** Builds a File-vs-Album comparison for a weak match, or null for old findings lacking `reason`. */
export function weakMatchCompare(info: WeakMatchInfo): WeakMatchCompare | null {
  if (info.reason === null) return null;
  const showDisc = (info.fileDisc !== null && info.fileDisc > 1) || (info.discNumber !== null && info.discNumber > 1);
  const trackDiffers = info.fileTrack !== null && info.trackNumber !== null && info.fileTrack !== info.trackNumber;
  const discDiffers = info.fileDisc !== null && info.discNumber !== null && info.fileDisc !== info.discNumber;
  return {
    rows: [
      {
        label: 'File',
        number: formatTrackNumber(info.fileDisc, info.fileTrack, showDisc),
        title: info.fileTitle ?? '—',
        length: formatDuration(info.fileDuration),
      },
      {
        label: 'Album',
        number: formatTrackNumber(info.discNumber, info.trackNumber, showDisc),
        title: info.title ?? '—',
        length: formatDuration(info.trackDuration),
      },
    ],
    differs: {
      number: trackDiffers || discDiffers,
      title: info.fileTitle !== null && info.title !== null && info.fileTitle.trim() !== info.title.trim(),
      length: info.fileDuration !== null && info.trackDuration !== null && Math.abs(info.fileDuration - info.trackDuration) > 5,
    },
  };
}

export function fileName(path: string): string {
  const idx = Math.max(path.lastIndexOf('/'), path.lastIndexOf('\\'));
  return idx === -1 ? path : path.slice(idx + 1);
}
