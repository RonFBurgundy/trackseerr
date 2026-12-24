import { useCallback, useState } from 'react';
import type { DiscoveryItem, ForMeRow } from '@/types/models';
import { addTasteFeedback, type TasteFeedbackEffect } from '@/services/accountService';
import { errorMessage } from '@/services/apiClient';

export type CardFeedbackKind = 'more_artist' | 'hide_artist' | 'hide_genre';

/** Handler a card calls; `genre` is only passed with `hide_genre`. */
export type CardFeedbackHandler = (item: DiscoveryItem, kind: CardFeedbackKind, genre?: string) => void;

/** Genre names for display only: first letter of each word upper-cased. The raw name is what gets sent. */
export function capitalizeGenre(genre: string): string {
  return genre.replace(/(^|[\s/-])(\p{L})/gu, (_m, sep: string, ch: string) => `${sep}${ch.toUpperCase()}`);
}

/** The artist a card stands for: an artist card is the artist itself, anything else uses its credited artist. */
export function feedbackArtistName(item: DiscoveryItem): string {
  const name = item.type === 'artist' ? item.title || item.artist : item.artist;
  return (name ?? '').trim();
}

/**
 * True when the card belongs to an artist the user just hid, or to an artist card carrying a genre they just hid
 * (all compared case-insensitively). Only artist cards carry genres, so albums are matched by artist alone.
 */
export function isHiddenByFeedback(
  item: DiscoveryItem,
  hidden: ReadonlySet<string>,
  hiddenGenres?: ReadonlySet<string>,
): boolean {
  if (hidden.size > 0 && hidden.has(feedbackArtistName(item).toLowerCase())) return true;
  if (hiddenGenres && hiddenGenres.size > 0 && item.genres) {
    return item.genres.some((g) => hiddenGenres.has(g.trim().toLowerCase()));
  }
  return false;
}

/** Rows without the cards of hidden artists and genres; returns the same array when nothing is hidden. */
export function withoutHiddenArtists(
  rows: ForMeRow[],
  hidden: ReadonlySet<string>,
  hiddenGenres?: ReadonlySet<string>,
): ForMeRow[] {
  if (hidden.size === 0 && (!hiddenGenres || hiddenGenres.size === 0)) return rows;
  return rows.map((row) => {
    const items = row.items.filter((item) => !isHiddenByFeedback(item, hidden, hiddenGenres));
    return items.length === row.items.length ? row : { ...row, items };
  });
}

function plural(n: number, noun: string): string {
  return `${n} ${noun}${n === 1 ? '' : 's'}`;
}

/** The toast text for an artist tap, built from what the server says it changed (parts are skipped when zero or false). */
export function feedbackToastMessage(kind: 'more_artist' | 'hide_artist', name: string, effect: TasteFeedbackEffect): string {
  if (kind === 'hide_artist') {
    const parts = [`Not for me: ${name}`];
    if (effect.hidden > 0) parts.push(`${plural(effect.hidden, 'similar artist')} lowered`);
    parts.push('Undo in Customize rows');
    return parts.join(' · ');
  }
  const parts = [`More like ${name}`];
  if (effect.lifted > 0) parts.push(`${plural(effect.lifted, 'similar artist')} lifted`);
  if (effect.favourite_added) parts.push('added to favourites');
  else if (effect.favourites_full) parts.push('favourites full');
  if (effect.rating_sent_to.length > 0) parts.push(`rating sent to ${effect.rating_sent_to.join(', ')}`);
  return parts.join(' · ');
}

export interface UseDiscoverFeedbackReturn {
  /** Lowercased names of artists hidden in this session; their cards are filtered out at once. */
  hiddenArtists: ReadonlySet<string>;
  /** Lowercased genres hidden in this session; artist cards carrying one are filtered out at once. */
  hiddenGenres: ReadonlySet<string>;
  sendFeedback: (item: DiscoveryItem, kind: CardFeedbackKind, genre?: string) => Promise<void>;
  /** Stops filtering a name the user undid in Customize rows. */
  unhide: (kind: 'hide_artist' | 'hide_genre', name: string) => void;
}

/** One-tap "More like this" / "Not for me" on Discover cards. Hiding is optimistic and restored on failure. */
export function useDiscoverFeedback(
  onToast: (message: string, tone?: 'ok' | 'error') => void,
): UseDiscoverFeedbackReturn {
  const [hiddenArtists, setHiddenArtists] = useState<ReadonlySet<string>>(() => new Set());
  const [hiddenGenres, setHiddenGenres] = useState<ReadonlySet<string>>(() => new Set());

  const sendFeedback = useCallback(
    async (item: DiscoveryItem, kind: CardFeedbackKind, genre?: string): Promise<void> => {
      if (kind === 'hide_genre') {
        const genreName = (genre ?? '').trim();
        if (!genreName) return;
        const key = genreName.toLowerCase();
        setHiddenGenres((prev) => new Set(prev).add(key));
        try {
          await addTasteFeedback('hide_genre', genreName);
          onToast(`Hidden ${capitalizeGenre(genreName)}. Undo in Customize rows.`, 'ok');
        } catch (err: unknown) {
          setHiddenGenres((prev) => {
            const next = new Set(prev);
            next.delete(key);
            return next;
          });
          onToast(errorMessage(err, 'Could not save that'), 'error');
        }
        return;
      }
      const name = feedbackArtistName(item);
      if (!name) return;
      const lower = name.toLowerCase();
      if (kind === 'hide_artist') {
        setHiddenArtists((prev) => new Set(prev).add(lower));
      }
      try {
        const result = await addTasteFeedback(kind, name);
        onToast(feedbackToastMessage(kind, name, result.effect), 'ok');
      } catch (err: unknown) {
        if (kind === 'hide_artist') {
          setHiddenArtists((prev) => {
            const next = new Set(prev);
            next.delete(lower);
            return next;
          });
        }
        onToast(errorMessage(err, 'Could not save that'), 'error');
      }
    },
    [onToast],
  );

  const unhide = useCallback((kind: 'hide_artist' | 'hide_genre', name: string): void => {
    const lower = name.trim().toLowerCase();
    const setter = kind === 'hide_genre' ? setHiddenGenres : setHiddenArtists;
    setter((prev) => {
      if (!prev.has(lower)) return prev;
      const next = new Set(prev);
      next.delete(lower);
      return next;
    });
  }, []);

  return { hiddenArtists, hiddenGenres, sendFeedback, unhide };
}
