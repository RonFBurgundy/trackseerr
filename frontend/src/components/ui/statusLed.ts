import type { MonitorLedState } from './MonitorLed';

export interface StatusLedInput {
  monitored: boolean | null;
  excluded?: boolean;
  total?: number | null;
  files?: number | null;
  cutoffUnmet?: number | null;
  inProgress?: boolean;
}

/**
 * Derives the six-state (plus unknown-count `monitored` fallback) LED state for a row or item:
 * 1. `excluded` -> `'excluded'`
 * 2. `inProgress` -> `'active'`
 * 3. Counts known (`total > 0` and `files` a number) and `files >= total` -> `'upgrade'` when `cutoffUnmet > 0`, else `'done'`
 * 4. `monitored === false` -> `'unmonitored'`
 * 5. Counts known and `files < total` -> `'missing'`
 * 6. Otherwise -> `'monitored'`
 */
export function deriveStatusLed(i: StatusLedInput): MonitorLedState {
  if (i.excluded) return 'excluded';
  if (i.inProgress) return 'active';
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
