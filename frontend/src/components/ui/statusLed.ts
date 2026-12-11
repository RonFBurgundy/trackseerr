import type { MonitorLedState } from './MonitorLed';

export interface StatusLedInput {
  monitored: boolean | null;
  excluded?: boolean;
  total?: number | null;
  files?: number | null;
  missing?: number | null;
  cutoffUnmet?: number | null;
  inProgress?: boolean;
  /** The album is marked "Getting it myself" (admin will buy or rip it). */
  collecting?: boolean;
  /** Artist-level aggregate: missing tracks that sit on collecting albums. */
  collectingMissing?: number | null;
}

/**
 * True while a collecting item still lacks files, or when its tracklist is not loaded yet.
 * A `missing` count of 0 with no known total (unknown or 0) counts as a gap, so a just-marked
 * album with no stored tracks stays violet instead of showing done/monitored.
 */
function isCollectingGap(i: StatusLedInput): boolean {
  if (typeof i.missing === 'number') {
    if (i.missing > 0) return true;
    return !(typeof i.total === 'number' && i.total > 0);
  }
  if (typeof i.total === 'number' && i.total > 0 && typeof i.files === 'number') return i.files < i.total;
  return true;
}

/**
 * Derives the seven-state (plus unknown-count `monitored` fallback) LED state for a row or item:
 * 1. `excluded` -> `'excluded'`
 * 2. `inProgress` -> `'active'`
 * 3. `collecting` (steady violet, never pulses) -> `'collecting'` while files are missing or counts are unknown;
 *    an artist-level `collectingMissing > 0` gives `'missing'` when `missing - collectingMissing > 0` on a monitored
 *    item (amber wins), else `'collecting'`
 * 4. `monitored === false` -> `'unmonitored'`
 * 5. When `missing` is a number:
 *    - `missing > 0` -> `'missing'`
 *    - else `files > 0` -> `'upgrade'` when `cutoffUnmet > 0`, else `'done'`
 *    - else -> `'monitored'`
 * 6. Otherwise (legacy `total`/`files` comparison):
 *    - Counts known (`total > 0` and `files` a number) and `files >= total` -> `'upgrade'` when `cutoffUnmet > 0`, else `'done'`
 *    - Counts known and `files < total` -> `'missing'`
 *    - Otherwise -> `'monitored'`
 */
export function deriveStatusLed(i: StatusLedInput): MonitorLedState {
  if (i.excluded) return 'excluded';
  if (i.inProgress) return 'active';
  if (i.collecting && isCollectingGap(i)) return 'collecting';
  if (typeof i.collectingMissing === 'number' && i.collectingMissing > 0) {
    const other = typeof i.missing === 'number' ? i.missing - i.collectingMissing : 0;
    if (other > 0 && i.monitored !== false) return 'missing';
    if (other <= 0) return 'collecting';
  }
  if (i.monitored === false) return 'unmonitored';
  if (typeof i.missing === 'number') {
    if (i.missing > 0) {
      return 'missing';
    }
    if (typeof i.files === 'number' && i.files > 0) {
      return typeof i.cutoffUnmet === 'number' && i.cutoffUnmet > 0 ? 'upgrade' : 'done';
    }
    return 'monitored';
  }
  if (typeof i.total === 'number' && i.total > 0 && typeof i.files === 'number') {
    if (i.files >= i.total) {
      return typeof i.cutoffUnmet === 'number' && i.cutoffUnmet > 0 ? 'upgrade' : 'done';
    }
    return 'missing';
  }
  return 'monitored';
}
