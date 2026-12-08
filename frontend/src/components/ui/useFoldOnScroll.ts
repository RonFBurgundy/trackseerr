import { useCallback, useEffect, useLayoutEffect, useRef, useState, type RefObject } from 'react';

export interface UseFoldOnScrollOptions {
  /** Cumulative downward scroll (px) before folding. Defaults to 48. */
  hideAfterPx?: number;
  /**
   * Cumulative upward scroll (px) before revealing.
   * Defaults to `Math.max(360, Math.round(el.clientHeight * 0.7))`.
   */
  revealAfterPx?: number;
}

export interface UseFoldOnScrollResult {
  folded: boolean;
  reveal: () => void;
}

/** Scroll events within this window after a toggle are layout fallout, not user intent. */
const SETTLE_MS = 250;

/** Gap between scroll events after which accumulated gesture distance resets. */
const GESTURE_GAP_MS = 700;

/** Upward scrolling must continue this long (across chained flicks) before revealing. */
const REVEAL_SUSTAIN_MS = 1500;

function isBottomBounce(top: number, prevTop: number, maxTop: number): boolean {
  if (top > maxTop - 2) return true;
  const delta = top - prevTop;
  return prevTop > maxTop - 2 && delta < 0 && -delta < 80;
}

/**
 * Tracks a scrollable container and folds header chrome away on downward scroll,
 * revealing it again after sustained upward scrolling (distance + ~1.5s) or immediately near the top.
 */
export function useFoldOnScroll(
  scrollRef: RefObject<HTMLElement | null>,
  opts?: UseFoldOnScrollOptions
): UseFoldOnScrollResult {
  const hideAfterPx = opts?.hideAfterPx ?? 48;
  const revealAfterPx = opts?.revealAfterPx;

  const [el, setEl] = useState<HTMLElement | null>(null);
  const [folded, setFolded] = useState<boolean>(false);
  const foldedRef = useRef<boolean>(false);
  const settleUntil = useRef<number>(0);

  // Sync the attached DOM node after commit so conditional scrollers (loading/empty states) re-attach cleanly.
  useLayoutEffect(() => {
    const current = scrollRef.current;
    if (current !== el) setEl(current);
  });

  const apply = useCallback((next: boolean): void => {
    if (foldedRef.current === next) return;
    foldedRef.current = next;
    settleUntil.current = performance.now() + SETTLE_MS;
    setFolded(next);
  }, []);

  const reveal = useCallback((): void => {
    apply(false);
  }, [apply]);

  useEffect(() => {
    if (!el) {
      apply(false);
      return undefined;
    }

    let lastTop = el.scrollTop;
    let lastEventAt = 0;
    let down = 0;
    let up = 0;
    let upStartedAt = 0;

    const onScroll = (): void => {
      const top = el.scrollTop;
      const prevTop = lastTop;
      const delta = top - prevTop;
      lastTop = top;

      const now = performance.now();
      if (now < settleUntil.current) return;
      if (delta === 0) return;

      const maxTop = el.scrollHeight - el.clientHeight;
      if (isBottomBounce(top, prevTop, maxTop)) return;

      if (now - lastEventAt > GESTURE_GAP_MS) {
        down = 0;
        up = 0;
        upStartedAt = 0;
      }
      lastEventAt = now;

      if (top <= 4) {
        down = 0;
        up = 0;
        upStartedAt = 0;
        apply(false);
        return;
      }

      if (delta > 0) {
        down += delta;
        if (delta > 8) {
          up = 0;
          upStartedAt = 0;
        }
        if (down > hideAfterPx && top > 24) {
          apply(true);
        }
      } else {
        const revealThreshold = revealAfterPx ?? Math.max(360, Math.round(el.clientHeight * 0.7));
        if (up === 0) upStartedAt = now;
        up -= delta;
        down = 0;
        if (up > revealThreshold && now - upStartedAt >= REVEAL_SUSTAIN_MS) {
          apply(false);
        }
      }
    };

    el.addEventListener('scroll', onScroll, { passive: true });
    return () => {
      el.removeEventListener('scroll', onScroll);
    };
  }, [el, hideAfterPx, revealAfterPx, apply]);

  return { folded, reveal };
}
