/**
 * Reads a YouTube Music listening history (Google Takeout `watch-history.json`) on the device. A line-for-line port of
 * the server parser in `trackseerr/ytmusic_history.py`; change the two together. The file mixes YouTube Music with
 * plain YouTube, and has no play length, so plays go out without `ms`.
 */
import { clean, isRecord, parseTime } from './spotifyHistoryParse';
import type { CompactPlay, ParsedHistory } from './spotifyHistoryParse';

const SPOTIFY_KEYS = ['ts', 'endTime', 'master_metadata_track_name'];
const MUSIC_HOST = 'music.youtube.com';
const KNOWN_PREFIXES = [
  'Watched ',
  'Has visto ',
  'Vous avez regardé ',
  'Hai guardato ',
  'Assistiu a ',
  'Je hebt ',
  'Obejrzano: ',
  'Просмотрено: ',
];
const KNOWN_SUFFIXES = [' angesehen', ' bekeken', ' をご覧になりました'];
const AFFIX_MIN_LEN = 2;
const AFFIX_MAX_LEN = 30;
const AFFIX_SHARE = 0.9;
const AFFIX_MIN_ROWS = 3;

const TAG_WORDS = [
  'official video',
  'official music video',
  'official audio',
  'official lyric video',
  'lyric video',
  'lyrics',
  'visualizer',
  'official visualizer',
  'audio',
  'hd',
  '4k',
  'mv',
  'm/v',
];
const escapeRegex = (text: string): string => text.replace(/[.*+?^${}()|[\]\\/]/g, '\\$&');
const TRAILING_TAG = new RegExp(`\\s*[(\\[]\\s*(?:${TAG_WORDS.map(escapeRegex).join('|')})\\s*[)\\]]\\s*$`, 'i');
const TOPIC_SUFFIX = ' - Topic';
const SPLIT_DASHES = [' - ', ' – ', ' — '];
const PIPE_SEPARATORS = [' || ', ' | '];
const QUOTE_PAIRS: ReadonlyArray<readonly [string, string]> = [
  ['"', '"'],
  ['\u201c', '\u201d'],
  ["'", "'"],
];
const VIDEO_ID = /^[A-Za-z0-9_-]{1,32}$/;
const LETTER_FOLD: Record<string, string> = {
  Ø: 'O', Æ: 'AE', Œ: 'OE', Đ: 'D', Ð: 'D', Ł: 'L', Þ: 'TH',
  ø: 'o', æ: 'ae', œ: 'oe', đ: 'd', ð: 'd', ł: 'l', þ: 'th', ß: 'ss',
};
const COMBINING = /^\p{M}$/u;
const BASE_SCRIPT = /^[\p{Script=Latin}\p{Script=Greek}\p{Script=Cyrillic}]$/u;

/**
 * Mirrors `clean_library_name` (storage_common.py), used only to compare a channel with one side of a title:
 * accents dropped from Latin/Greek/Cyrillic letters, letters like Ø and ß folded, lowercased, "_" as a space,
 * punctuation removed, spaces collapsed. (Vulgar fractions are not folded; they never occur in channel names.)
 */
function libraryName(text: string): string {
  let base = '';
  let folded = '';
  for (const ch of text.normalize('NFKD')) {
    if (COMBINING.test(ch)) {
      if (!BASE_SCRIPT.test(base)) folded += ch;
    } else {
      base = ch;
      folded += LETTER_FOLD[ch] ?? ch;
    }
  }
  return folded
    .normalize('NFC')
    .toLowerCase()
    .replace(/_/g, ' ')
    .replace(/[^\p{L}\p{N}\s]/gu, '')
    .replace(/\s+/g, ' ')
    .trim();
}

function sameName(a: string, b: string): boolean {
  const folded = libraryName(a);
  return folded !== '' && folded === libraryName(b);
}

/** True when the rows look like a Takeout watch history (and not a Spotify streaming history). */
export function isTakeoutHistory(rows: unknown[]): boolean {
  let sawTakeout = false;
  for (const row of rows) {
    if (!isRecord(row)) continue;
    if (SPOTIFY_KEYS.some((key) => key in row)) return false;
    if ('titleUrl' in row && 'time' in row) sawTakeout = true;
  }
  return sawTakeout;
}

function urlOf(row: Record<string, unknown>): URL | null {
  const url = row.titleUrl;
  if (typeof url !== 'string') return null;
  try {
    return new URL(url);
  } catch {
    return null;
  }
}

function isMusicRow(row: Record<string, unknown>): boolean {
  if (row.header === 'YouTube Music') return true;
  return (urlOf(row)?.hostname.toLowerCase() ?? '') === MUSIC_HOST;
}

function channelName(row: Record<string, unknown>): string {
  const subtitles = row.subtitles;
  if (!Array.isArray(subtitles) || subtitles.length === 0 || !isRecord(subtitles[0])) return '';
  return clean(subtitles[0].name);
}

/** The `v` query value when it is a valid video id; anything else is left off, as the server would. */
function videoId(row: Record<string, unknown>): string | undefined {
  const first = urlOf(row)?.searchParams.getAll('v').find((value) => value !== '');
  return first !== undefined && VIDEO_ID.test(first) ? first : undefined;
}

function commonPrefix(titles: string[]): string {
  const sorted = [...titles].sort();
  const first = sorted[0] ?? '';
  const last = sorted[sorted.length - 1] ?? '';
  let n = 0;
  while (n < first.length && n < last.length && first[n] === last[n]) n += 1;
  return first.slice(0, n);
}

const reverse = (text: string): string => Array.from(text).reverse().join('');

function share(titles: string[], test: (title: string) => boolean): number {
  return titles.filter(test).length / titles.length;
}

function detectPrefix(titles: string[]): string {
  const common = commonPrefix(titles);
  const cut = common.lastIndexOf(' ');
  if (cut < 0) return '';
  const prefix = common.slice(0, cut + 1);
  if (prefix.length < AFFIX_MIN_LEN || prefix.length > AFFIX_MAX_LEN) return '';
  return share(titles, (t) => t.startsWith(prefix)) >= AFFIX_SHARE ? prefix : '';
}

function detectSuffix(titles: string[]): string {
  const common = reverse(commonPrefix(titles.map(reverse)));
  const cut = common.indexOf(' ');
  if (cut < 0) return '';
  const suffix = common.slice(cut);
  if (suffix.length < AFFIX_MIN_LEN || suffix.length > AFFIX_MAX_LEN) return '';
  return share(titles, (t) => t.endsWith(suffix)) >= AFFIX_SHARE ? suffix : '';
}

function bestKnown(titles: string[], options: string[], atStart: boolean): string {
  let best = '';
  let bestCount = 0;
  for (const option of options) {
    const count = titles.filter((t) => (atStart ? t.startsWith(option) : t.endsWith(option))).length;
    if (count > bestCount) {
      best = option;
      bestCount = count;
    }
  }
  return best;
}

/** The `[prefix, suffix]` wording around video titles in this file ("Watched ", " angesehen", ...). */
function affixStrippers(titles: string[]): [string, string] {
  const prefix = bestKnown(titles, KNOWN_PREFIXES, true);
  const suffix = bestKnown(titles, KNOWN_SUFFIXES, false);
  if (prefix || suffix || titles.length < AFFIX_MIN_ROWS) return [prefix, suffix];
  return [detectPrefix(titles), detectSuffix(titles)];
}

function stripAffixes(title: string, prefix: string, suffix: string): string {
  let out = title;
  if (prefix && out.startsWith(prefix)) out = out.slice(prefix.length);
  if (suffix && out.endsWith(suffix)) out = out.slice(0, out.length - suffix.length);
  return out.trim();
}

function stripTags(title: string): string {
  let current = title;
  for (;;) {
    const stripped = current.replace(TRAILING_TAG, '');
    if (stripped === current) return current.trim();
    current = stripped;
  }
}

function splitArtistTitle(title: string): [string, string] | null {
  let at = -1;
  let dash = '';
  for (const d of SPLIT_DASHES) {
    const pos = title.indexOf(d);
    if (pos >= 0 && (at < 0 || pos < at)) {
      at = pos;
      dash = d;
    }
  }
  if (at < 0) return null;
  const left = title.slice(0, at).trim();
  const right = title.slice(at + dash.length).trim();
  return left && right ? [left, right] : null;
}

/** The channel name with a trailing "VEVO" removed. */
function channelArtist(channel: string): string {
  if (channel.toUpperCase().endsWith('VEVO') && channel.length > 4) return channel.slice(0, -4).trim();
  return channel;
}

/** Splits "Channel || Title" only when the left side is the channel (pipes also appear inside real titles). */
function pipeSplit(channel: string, title: string): [string, string] | null {
  for (const sep of PIPE_SEPARATORS) {
    const at = title.indexOf(sep);
    if (at < 0) continue;
    const left = title.slice(0, at);
    const right = title.slice(at + sep.length);
    if (right.trim() && sameName(left, channel)) return [left.trim(), right.trim()];
  }
  return null;
}

function unquote(title: string): string {
  for (const [opening, closing] of QUOTE_PAIRS) {
    if (title.length > 2 && title.startsWith(opening) && title.endsWith(closing)) return title.slice(1, -1).trim();
  }
  return title;
}

function splitForChannel(channel: string, title: string): [string, string] | null {
  const base = channelArtist(channel);
  const piped = pipeSplit(base, title);
  if (piped) return piped;
  const split = splitArtistTitle(title);
  if (!split) return null;
  const [left, right] = split;
  if (sameName(right, base) && !sameName(left, base)) return [right, left];
  return split;
}

function artistAndTitle(channel: string, title: string): [string, string] {
  if (channel.endsWith(TOPIC_SUFFIX)) return [channel.slice(0, -TOPIC_SUFFIX.length).trim(), title];
  const split = splitForChannel(channel, title);
  if (split) return [split[0], unquote(split[1])];
  return [channelArtist(channel), unquote(title)];
}

interface Candidate {
  row: Record<string, unknown>;
  channel: string;
  rawTitle: string;
}

/** Rows that are YouTube Music watches with a channel and a usable time. */
function candidateRows(rows: unknown[], out: ParsedHistory): Candidate[] {
  const kept: Candidate[] = [];
  for (const row of rows) {
    if (!isRecord(row)) {
      out.skippedOther += 1;
      continue;
    }
    out.rowsSeen += 1;
    const channel = channelName(row);
    const rawTitle = clean(row.title);
    if (!isMusicRow(row) || !channel || !rawTitle || parseTime(row.time) === null) {
      out.skippedOther += 1;
      continue;
    }
    kept.push({ row, channel, rawTitle });
  }
  return kept;
}

/** Adds the YouTube Music watches in `rows` to `out` as plays (length unknown, so no `ms`). */
export function addTakeoutRows(rows: unknown[], out: ParsedHistory): void {
  const kept = candidateRows(rows, out);
  const [prefix, suffix] = affixStrippers(kept.map((c) => c.rawTitle));
  const seen = new Set<string>();
  for (const { row, channel, rawTitle } of kept) {
    const [artist, rawSong] = artistAndTitle(channel, stripTags(stripAffixes(rawTitle, prefix, suffix)));
    const title = rawSong.trim();
    const played = parseTime(row.time);
    if (!artist || !title || played === null || Number.isNaN(new Date(played).getTime())) {
      out.skippedOther += 1;
      continue;
    }
    const key = JSON.stringify([artist, title, played]);
    if (seen.has(key)) {
      out.skippedOther += 1;
      continue;
    }
    seen.add(key);
    const play: CompactPlay = {
      a: artist,
      t: title,
      l: null,
      p: new Date(played).toISOString().replace(/\.\d{3}Z$/, 'Z'),
    };
    const v = videoId(row);
    if (v !== undefined) play.v = v;
    out.plays.push(play);
  }
}
