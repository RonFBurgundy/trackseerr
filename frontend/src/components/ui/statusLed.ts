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
 * 3. `monitored === false` -> `'unmonitored'`
 * 4. When `missing` is a number:
 *    - `missing > 0` -> `'missing'`
 *    - else `files > 0` -> `'upgrade'` when `cutoffUnmet > 0`, else `'done'`
 *    - else -> `'monitored'`
 * 5. Otherwise (legacy `total`/`files` comparison):
 *    - Counts known (`total > 0` and `files` a number) and `files >= total` -> `'upgrade'` when `cutoffUnmet > 0`, else `'done'`
 *    - Counts known and `files < total` -> `'missing'`
 *    - Otherwise -> `'monitored'`
 */
export function deriveStatusLed(i: StatusLedInput): MonitorLedState {
  if (i.excluded) return 'excluded';
  if (i.inProgress) return 'active';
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
