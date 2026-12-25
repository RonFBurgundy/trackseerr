/**
 * Yields until the browser is idle (or after a short fallback timeout when
 * `requestIdleCallback` is unavailable, such as in Safari) so primary list
 * requests can go out first.
 */
export function waitForIdle(fallbackMs = 300): Promise<void> {
  return new Promise<void>((resolve) => {
    const scheduleIdle =
      typeof window !== 'undefined' && typeof window.requestIdleCallback === 'function'
        ? (cb: () => void): number => window.requestIdleCallback(() => cb())
        : (cb: () => void): number => window.setTimeout(cb, fallbackMs);
    scheduleIdle(() => resolve());
  });
}
