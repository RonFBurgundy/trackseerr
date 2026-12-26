import { useCallback, useState } from 'react';

const TRACKS_VIEW_KEY = 'trackseerr.tracksView.v2';

export const DEFAULT_TRACK_COLUMNS: ReadonlyArray<string> = [
  'artist',
  'album',
  'track',
  'title',
  'time',
  'year',
  'genre',
  'format',
  'added',
];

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
  artistArt: boolean;
  albumArt: boolean;
}

const DEFAULT_PREFS: TracksViewPrefs = {
  columns: [...DEFAULT_TRACK_COLUMNS],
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

function readPrefs(): TracksViewPrefs {
  try {
    const raw = localStorage.getItem(TRACKS_VIEW_KEY);
    if (!raw) return { ...DEFAULT_PREFS, columns: [...DEFAULT_TRACK_COLUMNS] };
    const parsed: unknown = JSON.parse(raw);
    if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) {
      return { ...DEFAULT_PREFS, columns: [...DEFAULT_TRACK_COLUMNS] };
    }
    const obj = parsed as Record<string, unknown>;
    return {
      columns: normalizeColumns(obj.columns),
      artistArt: typeof obj.artistArt === 'boolean' ? obj.artistArt : true,
      albumArt: typeof obj.albumArt === 'boolean' ? obj.albumArt : true,
    };
  } catch {
    return { ...DEFAULT_PREFS, columns: [...DEFAULT_TRACK_COLUMNS] };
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
  setArtistArt: (on: boolean) => void;
  setAlbumArt: (on: boolean) => void;
  resetColumns: () => void;
}

/** Persisted view preferences for the desktop Tracks outline (visible columns, artist art, album art). */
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

  return { prefs, toggleColumn, setArtistArt, setAlbumArt, resetColumns };
}
