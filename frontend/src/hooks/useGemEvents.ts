import { useCallback, useEffect, useMemo, useRef } from 'react';
import type React from 'react';
import type { DiscoveryItem } from '@/types/models';
import { postDiscoverEvent, type DiscoverEventKind } from '@/services/accountService';
import { feedbackArtistName, type CardFeedbackHandler } from '@/hooks/useDiscoverFeedback';

const VISIBLE_RATIO = 0.5;

export interface UseGemEventsReturn {
  /** Fire-and-forget: tells the server what happened to an artist card in this row. `shown` is sent once per artist per session. */
  report: (artist: string, event: DiscoverEventKind) => void;
}

export function useGemEvents(rowKey: string): UseGemEventsReturn {
  const shownThisSession = useRef<Set<string>>(new Set());

  const report = useCallback((artist: string, event: DiscoverEventKind): void => {
    const name = artist.trim();
    if (!name) return;
    if (event === 'shown') {
      const key = `${rowKey}:${name.toLowerCase()}`;
      if (shownThisSession.current.has(key)) return;
      shownThisSession.current.add(key);
    }
    postDiscoverEvent(rowKey, name, event).catch((err: unknown) => {
      console.warn('Could not report a Discover event', err);
    });
  }, [rowKey]);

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

/** Only artist cards are reported; track and album cards in a row are ignored. */
function isArtistCard(item: DiscoveryItem): boolean {
  return item.type === 'artist';
}

/**
 * Wraps a row's handlers so views and taps on its artist cards are reported (row key included), and watches the cards for views.
 */
export function useGemRowTracking(
  rowKey: string,
  items: readonly DiscoveryItem[],
  handlers: GemRowHandlers,
): UseGemRowTrackingReturn {
  const { report } = useGemEvents(rowKey);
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

  const cardRefs = useRef<Map<string, (el: HTMLElement | null) => void>>(new Map());

  const makeCardRef = useCallback(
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
      if (typeof IntersectionObserver === 'undefined' || !isArtistCard(item)) return;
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
    [report],
  );

  /** One stable ref callback per card, so a re-render does not unobserve and re-observe every card. */
  const trackCard = useCallback(
    (item: DiscoveryItem): ((el: HTMLElement | null) => void) => {
      let cb = cardRefs.current.get(item.id);
      if (!cb) {
        cb = makeCardRef(item);
        cardRefs.current.set(item.id, cb);
      }
      return cb;
    },
    [makeCardRef],
  );

  const { onOpenItem, onRequestClick, onOpenArtist, onFeedback } = handlers;

  const wrapped = useMemo<GemRowHandlers>(() => {
    return {
      onOpenItem: (item) => {
        if (isArtistCard(item)) report(feedbackArtistName(item), 'opened');
        onOpenItem(item);
      },
      onRequestClick: (e, item) => {
        const outcome = onRequestClick(e, item);
        if (isArtistCard(item) && outcome && typeof outcome.then === 'function') {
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
        if (match && isArtistCard(match)) report(feedbackArtistName(match), 'opened');
        onOpenArtist(discoveryId);
      },
      onFeedback: onFeedback
        ? (item, kind, genre) => {
            if (isArtistCard(item) && kind === 'more_artist') report(feedbackArtistName(item), 'more');
            else if (isArtistCard(item) && kind === 'hide_artist') report(feedbackArtistName(item), 'hidden');
            onFeedback(item, kind, genre);
          }
        : undefined,
    };
  }, [items, report, onOpenItem, onRequestClick, onOpenArtist, onFeedback]);

  return { ...wrapped, trackCard };
}
