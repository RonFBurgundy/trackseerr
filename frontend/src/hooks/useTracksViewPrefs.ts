import { useCallback, useState } from 'react';

const TRACKS_VIEW_KEY = 'trackseerr.tracksView.v4';

export const DEFAULT_TRACK_COLUMNS: ReadonlyArray<string> = [
  'artist',
  'album',
  'track',
  'title',
  'time',
  'year',
  'format',
];

export type PhoneDetailKey =
  | 'time'
  | 'format'
  | 'year'
  | 'genre'
  | 'popularity'
  | 'track'
  | 'sample'
  | 'size'
  | 'bitrate'
  | 'added';

export const DEFAULT_PHONE_DETAILS: ReadonlyArray<PhoneDetailKey> = ['time', 'format'];

export const PHONE_DETAIL_OPTIONS: ReadonlyArray<{ key: PhoneDetailKey; label: string }> = [
  { key: 'time', label: 'Time' },
  { key: 'format', label: 'Format' },
  { key: 'year', label: 'Year' },
  { key: 'genre', label: 'Genre' },
  { key: 'popularity', label: 'Popularity' },
  { key: 'track', label: 'Track #' },
  { key: 'sample', label: 'Sample rate' },
  { key: 'size', label: 'Size' },
  { key: 'bitrate', label: 'Bitrate' },
  { key: 'added', label: 'Added' },
];

const VALID_PHONE_DETAIL_KEYS: ReadonlySet<string> = new Set(PHONE_DETAIL_OPTIONS.map((o) => o.key));

function isPhoneDetailKey(key: string): key is PhoneDetailKey {
  return VALID_PHONE_DETAIL_KEYS.has(key);
}

export const LOCKED_TRACK_COLUMNS: ReadonlySet<string> = new Set(['artist', 'album', 'title']);

export const VALID_TRACK_COLUMN_KEYS: ReadonlySet<string> = new Set([
  'artist',
  'album',
  'track',
  'title',
  'time',
  'year',
  'genre',
  'format',
  'bitrate',
  'sample',
  'size',
  'popularity',
  'added',
]);

export interface TracksViewPrefs {
  columns: string[];
  phoneDetails: PhoneDetailKey[];
  artistArt: boolean;
  albumArt: boolean;
}

const DEFAULT_PREFS: TracksViewPrefs = {
  columns: [...DEFAULT_TRACK_COLUMNS],
  phoneDetails: [...DEFAULT_PHONE_DETAILS],
  artistArt: true,
  albumArt: true,
};

function normalizeColumns(raw: unknown): string[] {
  if (!Array.isArray(raw)) return [...DEFAULT_TRACK_COLUMNS];
  const seen = new Set<string>();
  const rest: string[] = [];
  for (const item of raw) {
    if (typeof item === 'string' && VALID_TRACK_COLUMN_KEYS.has(item) && !seen.has(item)) {
      seen.add(item);
      if (item !== 'artist' && item !== 'album') {
        rest.push(item);
      }
    }
  }
  if (!seen.has('title')) {
    rest.unshift('title');
  }
  // Artist and album always lead the outline spine.
  return ['artist', 'album', ...rest];
}

function normalizePhoneDetails(raw: unknown): PhoneDetailKey[] {
  if (!Array.isArray(raw)) return [...DEFAULT_PHONE_DETAILS];
  const selected = new Set<PhoneDetailKey>();
  for (const item of raw) {
    if (typeof item === 'string' && isPhoneDetailKey(item)) {
      selected.add(item);
    }
  }
  return PHONE_DETAIL_OPTIONS.filter((o) => selected.has(o.key)).map((o) => o.key);
}

function readPrefs(): TracksViewPrefs {
  try {
    const raw = localStorage.getItem(TRACKS_VIEW_KEY);
    if (!raw) {
      return {
        ...DEFAULT_PREFS,
        columns: [...DEFAULT_TRACK_COLUMNS],
        phoneDetails: [...DEFAULT_PHONE_DETAILS],
      };
    }
    const parsed: unknown = JSON.parse(raw);
    if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) {
      return {
        ...DEFAULT_PREFS,
        columns: [...DEFAULT_TRACK_COLUMNS],
        phoneDetails: [...DEFAULT_PHONE_DETAILS],
      };
    }
    const obj = parsed as Record<string, unknown>;
    return {
      columns: normalizeColumns(obj.columns),
      phoneDetails: normalizePhoneDetails(obj.phoneDetails),
      artistArt: typeof obj.artistArt === 'boolean' ? obj.artistArt : true,
      albumArt: typeof obj.albumArt === 'boolean' ? obj.albumArt : true,
    };
  } catch {
    return {
      ...DEFAULT_PREFS,
      columns: [...DEFAULT_TRACK_COLUMNS],
      phoneDetails: [...DEFAULT_PHONE_DETAILS],
    };
  }
}

function writePrefs(prefs: TracksViewPrefs): void {
  try {
    localStorage.setItem(TRACKS_VIEW_KEY, JSON.stringify(prefs));
  } catch {
    // Storage can be blocked (private window); the choice then lasts only for this session.
  }
}

export interface UseTracksViewPrefsReturn {
  prefs: TracksViewPrefs;
  toggleColumn: (key: string) => void;
  togglePhoneDetail: (key: PhoneDetailKey) => void;
  setArtistArt: (on: boolean) => void;
  setAlbumArt: (on: boolean) => void;
  resetColumns: () => void;
  resetPhoneDetails: () => void;
}

/** Persisted view preferences for the Tracks outline (visible columns, phone row details, artist art, album art). */
export function useTracksViewPrefs(): UseTracksViewPrefsReturn {
  const [prefs, setPrefs] = useState<TracksViewPrefs>(readPrefs);

  const toggleColumn = useCallback((key: string): void => {
    if (LOCKED_TRACK_COLUMNS.has(key) || !VALID_TRACK_COLUMN_KEYS.has(key)) return;
    setPrefs((prev) => {
      const has = prev.columns.includes(key);
      const columns = has ? prev.columns.filter((c) => c !== key) : [...prev.columns, key];
      const next: TracksViewPrefs = { ...prev, columns: normalizeColumns(columns) };
      writePrefs(next);
      return next;
    });
  }, []);

  const togglePhoneDetail = useCallback((key: PhoneDetailKey): void => {
    if (!isPhoneDetailKey(key)) return;
    setPrefs((prev) => {
      const has = prev.phoneDetails.includes(key);
      const raw = has ? prev.phoneDetails.filter((d) => d !== key) : [...prev.phoneDetails, key];
      const next: TracksViewPrefs = { ...prev, phoneDetails: normalizePhoneDetails(raw) };
      writePrefs(next);
      return next;
    });
  }, []);

  const setArtistArt = useCallback((artistArt: boolean): void => {
    setPrefs((prev) => {
      if (prev.artistArt === artistArt) return prev;
      const next: TracksViewPrefs = { ...prev, artistArt };
      writePrefs(next);
      return next;
    });
  }, []);

  const setAlbumArt = useCallback((albumArt: boolean): void => {
    setPrefs((prev) => {
      if (prev.albumArt === albumArt) return prev;
      const next: TracksViewPrefs = { ...prev, albumArt };
      writePrefs(next);
      return next;
    });
  }, []);

  const resetColumns = useCallback((): void => {
    setPrefs((prev) => {
      const next: TracksViewPrefs = { ...prev, columns: [...DEFAULT_TRACK_COLUMNS] };
      writePrefs(next);
      return next;
    });
  }, []);

  const resetPhoneDetails = useCallback((): void => {
    setPrefs((prev) => {
      const next: TracksViewPrefs = { ...prev, phoneDetails: [...DEFAULT_PHONE_DETAILS] };
      writePrefs(next);
      return next;
    });
  }, []);

  return { prefs, toggleColumn, togglePhoneDetail, setArtistArt, setAlbumArt, resetColumns, resetPhoneDetails };
}
