import { useCallback, useEffect, useMemo, useRef } from 'react';
import type React from 'react';
import type { DiscoveryItem } from '@/types/models';
import { postGemEvent, type GemEventKind } from '@/services/accountService';
import { feedbackArtistName, type CardFeedbackHandler } from '@/hooks/useDiscoverFeedback';

/** The row key the Hidden gems row arrives under. */
export const GEMS_ROW_KEY = 'gems';

const VISIBLE_RATIO = 0.5;

export interface UseGemEventsReturn {
  /** Fire-and-forget: tells the server what happened to a Hidden gems card. `shown` is sent once per artist per session. */
  report: (artist: string, event: GemEventKind) => void;
}

export function useGemEvents(): UseGemEventsReturn {
  const shownThisSession = useRef<Set<string>>(new Set());

  const report = useCallback((artist: string, event: GemEventKind): void => {
    const name = artist.trim();
    if (!name) return;
    if (event === 'shown') {
      const key = name.toLowerCase();
      if (shownThisSession.current.has(key)) return;
      shownThisSession.current.add(key);
    }
    postGemEvent(name, event).catch((err: unknown) => {
      console.warn('Could not report a Hidden gems event', err);
    });
  }, []);

  return { report };
}

export interface GemRowHandlers {
  onOpenItem: (item: DiscoveryItem) => void;
  /** May return a promise that resolves true once the request succeeded; only then is `requested` reported. */
  onRequestClick: (e: React.MouseEvent, item: DiscoveryItem) => void | Promise<boolean>;
  onOpenArtist: (discoveryId: string) => void;
  onFeedback?: CardFeedbackHandler;
}

export interface UseGemRowTrackingReturn extends GemRowHandlers {
  /** Ref callback for a card's wrapper element: reports `shown` once the card is at least half visible. */
  trackCard: (item: DiscoveryItem) => (el: HTMLElement | null) => void;
}

/**
 * Wraps a row's handlers so taps on the Hidden gems row are reported, and watches its cards for views.
 * For any other row it hands the handlers back unchanged and tracks nothing.
 */
export function useGemRowTracking(
  rowKey: string,
  items: readonly DiscoveryItem[],
  handlers: GemRowHandlers,
): UseGemRowTrackingReturn {
  const enabled = rowKey === GEMS_ROW_KEY;
  const { report } = useGemEvents();
  const observer = useRef<IntersectionObserver | null>(null);
  const watched = useRef<Map<Element, string>>(new Map());
  const nodeByKey = useRef<Map<string, Element>>(new Map());

  useEffect(() => {
    const seen = watched.current;
    const nodes = nodeByKey.current;
    return () => {
      observer.current?.disconnect();
      observer.current = null;
      seen.clear();
      nodes.clear();
    };
  }, []);

  const trackCard = useCallback(
    (item: DiscoveryItem) => (el: HTMLElement | null): void => {
      const artist = feedbackArtistName(item);
      const nodeKey = item.id;
      if (!el) {
        const prev = nodeByKey.current.get(nodeKey);
        if (prev) {
          observer.current?.unobserve(prev);
          watched.current.delete(prev);
          nodeByKey.current.delete(nodeKey);
        }
        return;
      }
      if (!enabled || typeof IntersectionObserver === 'undefined') return;
      if (!artist) return;
      if (!observer.current) {
        observer.current = new IntersectionObserver(
          (entries) => {
            for (const entry of entries) {
              const name = watched.current.get(entry.target);
              if (name && entry.isIntersecting && entry.intersectionRatio >= VISIBLE_RATIO) report(name, 'shown');
            }
          },
          { threshold: [VISIBLE_RATIO] },
        );
      }
      if (!watched.current.has(el)) observer.current.observe(el);
      watched.current.set(el, artist);
      nodeByKey.current.set(nodeKey, el);
    },
    [enabled, report],
  );

  const { onOpenItem, onRequestClick, onOpenArtist, onFeedback } = handlers;

  const wrapped = useMemo<GemRowHandlers>(() => {
    if (!enabled) return { onOpenItem, onRequestClick, onOpenArtist, onFeedback };
    return {
      onOpenItem: (item) => {
        report(feedbackArtistName(item), 'opened');
        onOpenItem(item);
      },
      onRequestClick: (e, item) => {
        const outcome = onRequestClick(e, item);
        if (outcome && typeof outcome.then === 'function') {
          const artist = feedbackArtistName(item);
          return outcome.then((ok) => {
            if (ok) report(artist, 'requested');
            return ok;
          });
        }
        return outcome;
      },
      onOpenArtist: (discoveryId) => {
        const match = items.find((it) => it.artist_discovery_id === discoveryId || it.id === discoveryId);
        if (match) report(feedbackArtistName(match), 'opened');
        onOpenArtist(discoveryId);
      },
      onFeedback: onFeedback
        ? (item, kind, genre) => {
            if (kind === 'more_artist') report(feedbackArtistName(item), 'more');
            else if (kind === 'hide_artist') report(feedbackArtistName(item), 'hidden');
            onFeedback(item, kind, genre);
          }
        : undefined,
    };
  }, [enabled, items, report, onOpenItem, onRequestClick, onOpenArtist, onFeedback]);

  return { ...wrapped, trackCard };
}
