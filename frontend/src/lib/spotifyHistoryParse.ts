/**
 * Reads a Spotify listening-history download on the device. Mirrors the server parser in
 * `trackseerr/spotify_history.py` (same field names, 30 s minimum, podcasts skipped, play start = end minus ms played).
 * `fflate` is loaded on demand so it never lands in the main bundle.
 */

import { addTakeoutRows, isTakeoutHistory } from './ytmusicHistoryParse';

export const MIN_PLAY_MS = 30_000;
/** A single history file larger than this is refused (a real one is a few tens of MB at most). */
export const MAX_MEMBER_BYTES = 48 * 1024 * 1024;
/** Same limits the server applies to a batch row. */
export const MAX_MS_PLAYED = 86_400_000;
const MIN_PLAYED_AT_MS = Date.UTC(2006, 0, 1);
const DAY_MS = 86_400_000;
const INTEGER_TEXT = /^\s*[+-]?\d+\s*$/;
const READ_CHUNK_BYTES = 1024 * 1024;

/** One play on the wire: artist, title, album, start time (ISO, UTC) and milliseconds played (YouTube Music has none). */
export interface CompactPlay {
  a: string;
  t: string;
  l: string | null;
  p: string;
  ms?: number;
  /** YouTube Music video id. */
  v?: string;
}

export type HistoryService = 'spotify' | 'ytmusic';

export interface ParsedHistory {
  service: HistoryService;
  plays: CompactPlay[];
  rowsSeen: number;
  skippedShort: number;
  skippedOther: number;
  filesRead: number;
}

export interface ParseProgress {
  filesRead: number;
  playsFound: number;
  service: HistoryService;
}

export class HistoryParseError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'HistoryParseError';
  }
}

const MEMBER_NAME = /^(streaminghistory[^/]*|streaming_history_audio[^/]*|endsong[^/]*|watch-history)\.json$/i;
const VIDEO_NAME = /video/i;
const HTML_START = /^[\s\uFEFF]*</;
const HTML_MESSAGE =
  "That's the HTML version of your Google Takeout history. Export it again and choose JSON as the format for YouTube history.";
const NOT_HISTORY_MESSAGE = "That doesn't look like a Spotify or YouTube Music history file.";
const MIXED_MESSAGE = 'Pick Spotify files or YouTube Music files, not both at once.';
const HAS_ZONE = /(z|[+-]\d{2}:?\d{2})$/i;

/** True for a ZIP member holding streaming music history (any folder depth; video history is ignored). */
export function isHistoryMember(name: string): boolean {
  const base = name.replace(/\\/g, '/').split('/').pop() ?? '';
  return MEMBER_NAME.test(base) && !VIDEO_NAME.test(base);
}

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

export function clean(value: unknown): string {
  return typeof value === 'string' ? value.trim() : '';
}

/** Like the server: numbers are truncated, strings count only when they are plain whole numbers ("1e5" is not). */
function toMs(value: unknown): number {
  if (typeof value === 'string' && !INTEGER_TEXT.test(value)) return 0;
  const n = typeof value === 'string' ? Number(value) : value;
  if (typeof n !== 'number' || !Number.isFinite(n)) return 0;
  return Math.max(0, Math.trunc(n));
}

/** Epoch milliseconds for a Spotify timestamp ("2024-03-01 12:10" or ISO); no zone means UTC. Null when unreadable. */
export function parseTime(value: unknown): number | null {
  let text = typeof value === 'string' ? value.trim() : '';
  if (!text) return null;
  if (!text.includes('T')) text = text.replace(' ', 'T');
  if (!HAS_ZONE.test(text)) text += 'Z';
  const ms = Date.parse(text);
  return Number.isNaN(ms) ? null : ms;
}

/** One JSON row to a play, or `short` when it was a music play under 30 s, or neither for podcasts and junk rows. */
export function rowToPlay(row: Record<string, unknown>): { play: CompactPlay | null; short: boolean } {
  let title: string;
  let artist: string;
  let album: string | null;
  let ended: number | null;
  let ms: number;
  if ('master_metadata_track_name' in row || 'ts' in row) {
    title = clean(row.master_metadata_track_name);
    artist = clean(row.master_metadata_album_artist_name);
    album = clean(row.master_metadata_album_album_name) || null;
    ended = parseTime(row.ts);
    ms = toMs(row.ms_played);
  } else {
    title = clean(row.trackName);
    artist = clean(row.artistName);
    album = null;
    ended = parseTime(row.endTime);
    ms = toMs(row.msPlayed);
  }
  if (!title || !artist || ended === null) return { play: null, short: false };
  if (ms < MIN_PLAY_MS) return { play: null, short: true };
  if (ms > MAX_MS_PLAYED) return { play: null, short: false };
  const startedMs = ended - ms;
  if (!Number.isFinite(startedMs) || startedMs < MIN_PLAYED_AT_MS || startedMs > Date.now() + DAY_MS) {
    return { play: null, short: false };
  }
  const date = new Date(startedMs);
  if (Number.isNaN(date.getTime())) return { play: null, short: false };
  const started = date.toISOString().replace(/\.\d{3}Z$/, 'Z');
  return { play: { a: artist, t: title, l: album, p: started, ms }, short: false };
}

export function emptyParsed(): ParsedHistory {
  return { service: 'spotify', plays: [], rowsSeen: 0, skippedShort: 0, skippedOther: 0, filesRead: 0 };
}

/** Adds the plays of one parsed JSON document to `out`. */
export function addRows(rows: unknown, out: ParsedHistory): void {
  if (!Array.isArray(rows)) {
    throw new HistoryParseError(NOT_HISTORY_MESSAGE);
  }
  if (isTakeoutHistory(rows)) {
    if (out.plays.length > 0 && out.service !== 'ytmusic') throw new HistoryParseError(MIXED_MESSAGE);
    out.service = 'ytmusic';
    addTakeoutRows(rows, out);
    out.filesRead += 1;
    return;
  }
  if (out.plays.length > 0 && out.service !== 'spotify') throw new HistoryParseError(MIXED_MESSAGE);
  for (const row of rows) {
    if (!isRecord(row)) {
      out.skippedOther += 1;
      continue;
    }
    out.rowsSeen += 1;
    const { play, short } = rowToPlay(row);
    if (play) out.plays.push(play);
    else if (short) out.skippedShort += 1;
    else out.skippedOther += 1;
  }
  out.filesRead += 1;
}

/** Parses the text of one history JSON file into `out`. */
export function addJsonText(text: string, out: ParsedHistory): void {
  if (HTML_START.test(text)) throw new HistoryParseError(HTML_MESSAGE);
  let rows: unknown;
  try {
    rows = JSON.parse(text);
  } catch {
    throw new HistoryParseError('That file is not valid JSON.');
  }
  addRows(rows, out);
}

function concat(chunks: Uint8Array[], total: number): Uint8Array {
  const joined = new Uint8Array(total);
  let at = 0;
  for (const chunk of chunks) {
    joined.set(chunk, at);
    at += chunk.length;
  }
  return joined;
}

async function readSlice(file: Blob, start: number, end: number): Promise<Uint8Array> {
  return new Uint8Array(await file.slice(start, end).arrayBuffer());
}

async function looksLikeZip(file: File): Promise<boolean> {
  if (file.name.toLowerCase().endsWith('.zip')) return true;
  const head = await readSlice(file, 0, 4);
  return head.length >= 2 && head[0] === 0x50 && head[1] === 0x4b;
}

async function parseZip(file: File, out: ParsedHistory, onProgress: (p: ParseProgress) => void): Promise<void> {
  const { Unzip, UnzipInflate, UnzipPassThrough } = await import('fflate');
  const decoder = new TextDecoder('utf-8');
  let failure: Error | null = null;
  let sawHtml = false;
  const unzipper = new Unzip();
  unzipper.register(UnzipInflate);
  unzipper.register(UnzipPassThrough);
  unzipper.onfile = (entry) => {
    if (/(^|[\\/])watch-history\.html$/i.test(entry.name)) sawHtml = true;
    if (!isHistoryMember(entry.name)) return;
    const chunks: Uint8Array[] = [];
    let size = 0;
    entry.ondata = (err, data, final) => {
      if (failure) return;
      if (err) {
        failure = new HistoryParseError('That ZIP could not be read. Try the individual JSON files instead.');
        return;
      }
      size += data.length;
      if (size > MAX_MEMBER_BYTES) {
        failure = new HistoryParseError('One of the files inside the ZIP is too big to read here.');
        entry.terminate();
        return;
      }
      chunks.push(data);
      if (!final) return;
      try {
        addJsonText(decoder.decode(concat(chunks, size)), out);
      } catch (e: unknown) {
        failure = e instanceof Error ? e : new HistoryParseError('A file in the ZIP could not be read.');
      }
      chunks.length = 0;
      onProgress({ filesRead: out.filesRead, playsFound: out.plays.length, service: out.service });
    };
    entry.start();
  };
  for (let at = 0; at < file.size; at += READ_CHUNK_BYTES) {
    const end = Math.min(at + READ_CHUNK_BYTES, file.size);
    try {
      unzipper.push(await readSlice(file, at, end), end >= file.size);
    } catch (e: unknown) {
      throw failure ?? new HistoryParseError(e instanceof Error ? e.message : 'That ZIP could not be read.');
    }
    if (failure) throw failure;
  }
  if (out.filesRead === 0) {
    throw new HistoryParseError(
      sawHtml ? HTML_MESSAGE : 'No Spotify or YouTube Music history files were found in that ZIP.'
    );
  }
}

/** Reads a Spotify or YouTube Music history ZIP or JSON file; the content decides which. Spotify plays under 30 s are dropped. */
export async function parseHistoryFile(
  file: File,
  onProgress: (p: ParseProgress) => void = () => undefined
): Promise<ParsedHistory> {
  const out = emptyParsed();
  if (await looksLikeZip(file)) {
    await parseZip(file, out, onProgress);
  } else {
    if (file.size > MAX_MEMBER_BYTES) throw new HistoryParseError('This file is too large to read on this device.');
    addJsonText(await file.text(), out);
    onProgress({ filesRead: out.filesRead, playsFound: out.plays.length, service: out.service });
  }
  return out;
}

/** Splits plays into batches whose JSON body stays under `maxBytes` (and `maxPlays` rows). */
export function batchPlays(plays: CompactPlay[], maxBytes = 800 * 1024, maxPlays = 5000): CompactPlay[][] {
  const batches: CompactPlay[][] = [];
  const encoder = new TextEncoder();
  let current: CompactPlay[] = [];
  let bytes = 16;
  for (const play of plays) {
    const size = encoder.encode(JSON.stringify(play)).length + 1;
    if (current.length > 0 && (bytes + size > maxBytes || current.length >= maxPlays)) {
      batches.push(current);
      current = [];
      bytes = 16;
    }
    current.push(play);
    bytes += size;
  }
  if (current.length > 0) batches.push(current);
  return batches;
}
