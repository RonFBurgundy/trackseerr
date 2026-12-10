import { useEffect, useState, type RefObject } from 'react';

export function useFocusedRow(
  containerRef: RefObject<HTMLElement | null>,
  rowRefs: RefObject<Map<string, HTMLElement>>,
  rowKeys: readonly string[] = []
): string | null {
  const keysSignature = rowKeys.join('\0');
  const firstKey = rowKeys[0] ?? null;
  const [focusedKey, setFocusedKey] = useState<string | null>(() => firstKey);

  useEffect(() => {
    const validKeys = rowKeys.length > 0 ? rowKeys : Array.from(rowRefs.current?.keys() ?? []);
    const fallbackKey = validKeys[0] ?? null;

    setFocusedKey((prev) => {
      if (prev && validKeys.includes(prev)) return prev;
      return fallbackKey;
    });

    const container = containerRef.current;
    const rows = rowRefs.current;
    if (!rows || rows.size === 0) return;

    const computeClosest = () => {
      if (container) {
        const { scrollTop, clientHeight, scrollHeight } = container;
        if (scrollTop <= 2) {
          const first = validKeys[0] ?? null;
          if (first !== null) {
            setFocusedKey((prev) => (prev === first ? prev : first));
            return;
          }
        }
        if (scrollTop + clientHeight >= scrollHeight - 2) {
          const last = validKeys[validKeys.length - 1] ?? null;
          if (last !== null) {
            setFocusedKey((prev) => (prev === last ? prev : last));
            return;
          }
        }
      }

      const containerCenter = container
        ? (() => {
            const rect = container.getBoundingClientRect();
            return rect.top + rect.height / 2;
          })()
        : window.innerHeight / 2;

      let bestKey: string | null = null;
      let bestDist = Infinity;

      for (const [key, el] of rows.entries()) {
        const rect = el.getBoundingClientRect();
        const rowCenter = rect.top + rect.height / 2;
        const dist = Math.abs(rowCenter - containerCenter);
        if (dist < bestDist) {
          bestDist = dist;
          bestKey = key;
        }
      }

      if (bestKey !== null) {
        setFocusedKey((prev) => (prev === bestKey ? prev : bestKey));
      }
    };

    let rafId: number | null = null;
    const scheduleCompute = () => {
      if (rafId !== null) return;
      rafId = window.requestAnimationFrame(() => {
        rafId = null;
        computeClosest();
      });
    };

    const scrollTarget: HTMLElement | Window = container ?? window;
    scrollTarget.addEventListener('scroll', scheduleCompute, { passive: true });
    window.addEventListener('resize', scheduleCompute, { passive: true });

    const ro =
      container && typeof ResizeObserver !== 'undefined'
        ? new ResizeObserver(scheduleCompute)
        : null;
    if (container && ro) {
      ro.observe(container);
    }

    const rowCleanups: Array<() => void> = [];
    for (const [key, el] of rows.entries()) {
      const focusNow = () => {
        setFocusedKey((prev) => (prev === key ? prev : key));
      };
      el.addEventListener('pointerenter', focusNow);
      el.addEventListener('scroll', focusNow, { capture: true, passive: true });
      el.addEventListener('click', focusNow, { capture: true });
      rowCleanups.push(() => {
        el.removeEventListener('pointerenter', focusNow);
        el.removeEventListener('scroll', focusNow, { capture: true });
        el.removeEventListener('click', focusNow, { capture: true });
      });
    }

    return () => {
      if (rafId !== null) {
        window.cancelAnimationFrame(rafId);
      }
      scrollTarget.removeEventListener('scroll', scheduleCompute);
      window.removeEventListener('resize', scheduleCompute);
      ro?.disconnect();
      for (const cleanup of rowCleanups) {
        cleanup();
      }
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- keysSignature tracks rowKeys identity stably
  }, [containerRef, rowRefs, keysSignature]);

  if (focusedKey && (rowKeys.length === 0 || rowKeys.includes(focusedKey))) {
    return focusedKey;
  }
  return firstKey;
}
