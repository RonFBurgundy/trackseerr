import type { MonitorLedState } from './MonitorLed';

export interface StatusLedInput {
  monitored: boolean | null;
  excluded?: boolean;
  total?: number | null;
  files?: number | null;
  missing?: number | null;
  cutoffUnmet?: number | null;
  inProgress?: boolean;
}

/**
 * Derives the six-state (plus unknown-count `monitored` fallback) LED state for a row or item:
 * 1. `excluded` -> `'excluded'`
 * 2. `inProgress` -> `'active'`
 * 3. When `missing` is a number:
 *    - `missing > 0` -> `'unmonitored'` when `monitored === false`, else `'missing'`
 *    - else `files > 0` -> `'upgrade'` when `cutoffUnmet > 0`, else `'done'`
 *    - else -> `'unmonitored'` when `monitored === false`, else `'monitored'`
 * 4. Otherwise (legacy `total`/`files` comparison):
 *    - Counts known (`total > 0` and `files` a number) and `files >= total` -> `'upgrade'` when `cutoffUnmet > 0`, else `'done'`
 *    - `monitored === false` -> `'unmonitored'`
 *    - Counts known and `files < total` -> `'missing'`
 *    - Otherwise -> `'monitored'`
 */
export function deriveStatusLed(i: StatusLedInput): MonitorLedState {
  if (i.excluded) return 'excluded';
  if (i.inProgress) return 'active';
  if (typeof i.missing === 'number') {
    if (i.missing > 0) {
      return i.monitored === false ? 'unmonitored' : 'missing';
    }
    if (typeof i.files === 'number' && i.files > 0) {
      return typeof i.cutoffUnmet === 'number' && i.cutoffUnmet > 0 ? 'upgrade' : 'done';
    }
    return i.monitored === false ? 'unmonitored' : 'monitored';
  }
  if (typeof i.total === 'number' && i.total > 0 && typeof i.files === 'number') {
    if (i.files >= i.total) {
      return typeof i.cutoffUnmet === 'number' && i.cutoffUnmet > 0 ? 'upgrade' : 'done';
    }
    if (i.monitored === false) return 'unmonitored';
    return 'missing';
  }
  if (i.monitored === false) return 'unmonitored';
  return 'monitored';
}
