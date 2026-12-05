import { useCallback, useEffect, useLayoutEffect, useRef, useState, type RefObject } from 'react';

export interface UseFoldOnScrollOptions {
  /** Cumulative downward scroll (px) before folding. Defaults to 48. */
  hideAfterPx?: number;
  /** Cumulative upward scroll (px) before revealing. Defaults to 24. */
  revealAfterPx?: number;
}

export interface UseFoldOnScrollResult {
  folded: boolean;
  reveal: () => void;
}

/** Scroll events within this window after a toggle are layout fallout, not user intent. */
const SETTLE_MS = 250;

/**
 * Tracks a scrollable container and folds header chrome away on downward scroll,
 * revealing it again on upward scroll or near the top.
 */
export function useFoldOnScroll(
  scrollRef: RefObject<HTMLElement | null>,
  opts?: UseFoldOnScrollOptions
): UseFoldOnScrollResult {
  const hideAfterPx = opts?.hideAfterPx ?? 48;
  const revealAfterPx = opts?.revealAfterPx ?? 24;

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
    let down = 0;
    let up = 0;

    const onScroll = (): void => {
      const top = el.scrollTop;
      const delta = top - lastTop;
      lastTop = top;

      if (performance.now() < settleUntil.current) return;
      if (delta === 0) return;

      if (top <= 4) {
        down = 0;
        up = 0;
        apply(false);
        return;
      }

      if (delta > 0) {
        down += delta;
        up = 0;
        if (down > hideAfterPx && top > 24) {
          apply(true);
        }
      } else {
        up -= delta;
        down = 0;
        if (up > revealAfterPx) {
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
