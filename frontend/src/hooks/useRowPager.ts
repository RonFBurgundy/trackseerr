import { useCallback, useEffect, useState, type RefObject } from 'react';

export type RowPagerDirection = 'left' | 'right';

export interface RowPagerState {
  canLeft: boolean;
  canRight: boolean;
  overflows: boolean;
  page: (dir: RowPagerDirection) => void;
}

const EDGE_TOLERANCE_PX = 2;

export function useRowPager(ref: RefObject<HTMLElement | null>): RowPagerState {
  const [state, setState] = useState<{
    canLeft: boolean;
    canRight: boolean;
    overflows: boolean;
  }>({
    canLeft: false,
    canRight: false,
    overflows: false,
  });

  useEffect(() => {
    const el = ref.current;
    if (!el) return;

    const update = () => {
      const { scrollLeft, scrollWidth, clientWidth } = el;
      const overflows = scrollWidth > clientWidth + EDGE_TOLERANCE_PX;
      const canLeft = overflows && scrollLeft > EDGE_TOLERANCE_PX;
      const canRight = overflows && scrollLeft + clientWidth < scrollWidth - EDGE_TOLERANCE_PX;

      setState((prev) =>
        prev.canLeft === canLeft && prev.canRight === canRight && prev.overflows === overflows
          ? prev
          : { canLeft, canRight, overflows }
      );
    };

    update();
    el.addEventListener('scroll', update, { passive: true });
    const ro = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(update) : null;
    ro?.observe(el);

    return () => {
      el.removeEventListener('scroll', update);
      ro?.disconnect();
    };
  }, [ref]);

  const page = useCallback(
    (dir: RowPagerDirection) => {
      const el = ref.current;
      if (!el) return;
      const delta = dir === 'left' ? -el.clientWidth : el.clientWidth;
      el.scrollBy({ left: delta, behavior: 'smooth' });
    },
    [ref]
  );

  return {
    canLeft: state.canLeft,
    canRight: state.canRight,
    overflows: state.overflows,
    page,
  };
}
