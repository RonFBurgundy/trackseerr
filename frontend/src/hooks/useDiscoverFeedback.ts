import { useCallback, useState } from 'react';
import type { DiscoveryItem, ForMeRow } from '@/types/models';
import { addTasteFeedback } from '@/services/accountService';
import { errorMessage } from '@/services/apiClient';

export type CardFeedbackKind = 'more_artist' | 'hide_artist';

/** The artist a card stands for: an artist card is the artist itself, anything else uses its credited artist. */
export function feedbackArtistName(item: DiscoveryItem): string {
  const name = item.type === 'artist' ? item.title || item.artist : item.artist;
  return (name ?? '').trim();
}

/** True when the card belongs to an artist the user just hid (names compared case-insensitively). */
export function isHiddenByFeedback(item: DiscoveryItem, hidden: ReadonlySet<string>): boolean {
  if (hidden.size === 0) return false;
  return hidden.has(feedbackArtistName(item).toLowerCase());
}

/** Rows without the cards of hidden artists; returns the same array when nothing is hidden. */
export function withoutHiddenArtists(rows: ForMeRow[], hidden: ReadonlySet<string>): ForMeRow[] {
  if (hidden.size === 0) return rows;
  return rows.map((row) => {
    const items = row.items.filter((item) => !isHiddenByFeedback(item, hidden));
    return items.length === row.items.length ? row : { ...row, items };
  });
}

export interface UseDiscoverFeedbackReturn {
  /** Lowercased names of artists hidden in this session; their cards are filtered out at once. */
  hiddenArtists: ReadonlySet<string>;
  sendFeedback: (item: DiscoveryItem, kind: CardFeedbackKind) => Promise<void>;
}

/** One-tap "More like this" / "Not for me" on Discover cards. Hiding is optimistic and restored on failure. */
export function useDiscoverFeedback(
  onToast: (message: string, tone?: 'ok' | 'error') => void,
): UseDiscoverFeedbackReturn {
  const [hiddenArtists, setHiddenArtists] = useState<ReadonlySet<string>>(() => new Set());

  const sendFeedback = useCallback(
    async (item: DiscoveryItem, kind: CardFeedbackKind): Promise<void> => {
      const name = feedbackArtistName(item);
      if (!name) return;
      const lower = name.toLowerCase();
      if (kind === 'hide_artist') {
        setHiddenArtists((prev) => new Set(prev).add(lower));
      }
      try {
        await addTasteFeedback(kind, name);
        onToast(
          kind === 'hide_artist' ? `Hidden ${name}. Undo in Customize rows.` : `Discover will lean toward ${name}`,
          'ok',
        );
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

  return { hiddenArtists, sendFeedback };
}
