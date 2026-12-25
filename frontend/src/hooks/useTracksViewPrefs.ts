import { useCallback, useState } from 'react';

const TRACKS_VIEW_KEY = 'trackseerr.tracksView.v1';

export type TracksShowMode = 'songs' | 'albums' | 'artists';

export const DEFAULT_TRACK_COLUMNS: ReadonlyArray<string> = [
  'track',
  'title',
  'time',
  'artist',
  'album',
  'year',
  'format',
  'added',
];

export const VALID_TRACK_COLUMN_KEYS: ReadonlySet<string> = new Set([
  'track',
  'title',
  'time',
  'artist',
  'album',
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
  show: TracksShowMode;
  columns: string[];
  art: boolean;
}

const DEFAULT_PREFS: TracksViewPrefs = {
  show: 'songs',
  columns: [...DEFAULT_TRACK_COLUMNS],
  art: false,
};

function isShowMode(value: unknown): value is TracksShowMode {
  return value === 'songs' || value === 'albums' || value === 'artists';
}

function normalizeColumns(raw: unknown): string[] {
  if (!Array.isArray(raw)) return [...DEFAULT_TRACK_COLUMNS];
  const seen = new Set<string>();
  const valid: string[] = [];
  for (const item of raw) {
    if (typeof item === 'string' && VALID_TRACK_COLUMN_KEYS.has(item) && !seen.has(item)) {
      seen.add(item);
      valid.push(item);
    }
  }
  if (!seen.has('title')) {
    valid.push('title');
  }
  return valid;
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
      show: isShowMode(obj.show) ? obj.show : 'songs',
      columns: normalizeColumns(obj.columns),
      art: typeof obj.art === 'boolean' ? obj.art : false,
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
  setShow: (show: TracksShowMode) => void;
  toggleColumn: (key: string) => void;
  setArt: (on: boolean) => void;
  resetColumns: () => void;
}

/** Persisted view preferences for the desktop Tracks tab (Show mode, visible columns, album art). */
export function useTracksViewPrefs(): UseTracksViewPrefsReturn {
  const [prefs, setPrefs] = useState<TracksViewPrefs>(readPrefs);

  const setShow = useCallback((show: TracksShowMode): void => {
    setPrefs((prev) => {
      if (prev.show === show) return prev;
      const next: TracksViewPrefs = { ...prev, show };
      writePrefs(next);
      return next;
    });
  }, []);

  const toggleColumn = useCallback((key: string): void => {
    if (key === 'title' || !VALID_TRACK_COLUMN_KEYS.has(key)) return;
    setPrefs((prev) => {
      const has = prev.columns.includes(key);
      const columns = has ? prev.columns.filter((c) => c !== key) : [...prev.columns, key];
      const next: TracksViewPrefs = { ...prev, columns: normalizeColumns(columns) };
      writePrefs(next);
      return next;
    });
  }, []);

  const setArt = useCallback((art: boolean): void => {
    setPrefs((prev) => {
      if (prev.art === art) return prev;
      const next: TracksViewPrefs = { ...prev, art };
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

  return { prefs, setShow, toggleColumn, setArt, resetColumns };
}
