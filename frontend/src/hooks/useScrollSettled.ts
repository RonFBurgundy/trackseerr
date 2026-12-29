import { useEffect, useSyncExternalStore } from 'react';

const FAST_WINDOW_MS = 100;
const FAST_VIEWPORT_MULTIPLIER = 1.5;
const SETTLE_DELAY_MS = 150;

let fastScrolling = false;
let settleTimer: ReturnType<typeof setTimeout> | null = null;
const listeners = new Set<() => void>();

function notify(): void {
  for (const listener of listeners) {
    listener();
  }
}

function setFastScrolling(next: boolean): void {
  if (fastScrolling === next) return;
  fastScrolling = next;
  notify();
}

function markFastScroll(): void {
  setFastScrolling(true);
  if (settleTimer !== null) {
    clearTimeout(settleTimer);
  }
  settleTimer = setTimeout(() => {
    settleTimer = null;
    setFastScrolling(false);
  }, SETTLE_DELAY_MS);
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

function getSnapshot(): boolean {
  return !fastScrolling;
}

function getServerSnapshot(): boolean {
  return true;
}

/**
 * Returns `true` when list scrolling is settled (normal speed or idle), and `false` while any
 * tracked virtualized list is scrolling faster than ~1.5 viewport heights within 100 ms.
 * Transitions back to `true` 150 ms after the last fast scroll move.
 */
export function useScrollSettled(): boolean {
  return useSyncExternalStore(subscribe, getSnapshot, getServerSnapshot);
}

interface ScrollSample {
  t: number;
  top: number;
}

/**
 * Attaches a passive scroll listener to `scrollEl` that updates the shared `useScrollSettled`
 * store whenever scroll displacement exceeds ~1.5 viewport heights within a 100 ms window.
 */
export function useTrackScrollSpeed(scrollEl: HTMLElement | null): void {
  useEffect(() => {
    if (!scrollEl) return undefined;

    let lastTop = scrollEl.scrollTop;
    const samples: ScrollSample[] = [];

    const onScroll = (): void => {
      const now = performance.now();
      const top = scrollEl.scrollTop;
      const viewportH = scrollEl.clientHeight || window.innerHeight || 800;
      const threshold = viewportH * FAST_VIEWPORT_MULTIPLIER;

      const instantDelta = Math.abs(top - lastTop);
      lastTop = top;

      while (samples.length > 0 && now - samples[0].t > FAST_WINDOW_MS) {
        samples.shift();
      }
      samples.push({ t: now, top });

      const windowDelta = samples.length > 1 ? Math.abs(top - samples[0].top) : 0;
      if (instantDelta > threshold || windowDelta > threshold) {
        markFastScroll();
      }
    };

    scrollEl.addEventListener('scroll', onScroll, { passive: true });
    return () => {
      scrollEl.removeEventListener('scroll', onScroll);
    };
  }, [scrollEl]);
}
