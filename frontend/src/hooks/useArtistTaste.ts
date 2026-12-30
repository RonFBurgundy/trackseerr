import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  addTasteFeedback,
  getTasteSettings,
  removeTasteFeedback,
  type TasteSettings,
} from '@/services/accountService';
import { errorMessage } from '@/services/apiClient';
import { feedbackToastMessage } from './useDiscoverFeedback';

export type ArtistTasteState = 'more' | 'hidden' | 'none';

export interface UseArtistTasteReturn {
  state: ArtistTasteState;
  busy: boolean;
  setMore: () => Promise<void>;
  setHidden: () => Promise<void>;
  clear: () => Promise<void>;
}

/** Per-user "More like this / Not for me" taste state for one artist. */
export function useArtistTaste(
  artistName: string | null,
  onToast?: (message: string, tone?: 'ok' | 'error') => void,
): UseArtistTasteReturn {
  const [settings, setSettings] = useState<TasteSettings | null>(null);
  const [busy, setBusy] = useState<boolean>(false);

  useEffect(() => {
    if (!artistName?.trim()) {
      setSettings(null);
      return;
    }
    let cancelled = false;
    getTasteSettings()
      .then((data) => {
        if (!cancelled) setSettings(data);
      })
      .catch((err: unknown) => {
        if (!cancelled) onToast?.(errorMessage(err, 'Could not load taste settings'), 'error');
      });
    return () => {
      cancelled = true;
    };
  }, [artistName, onToast]);

  const trimmedName = artistName?.trim() ?? '';

  const match = useMemo((): { state: ArtistTasteState; key: string | null } => {
    if (!trimmedName || !settings) return { state: 'none', key: null };
    const lower = trimmedName.toLowerCase();
    const more = settings.more_artists.find((a) => a.name.trim().toLowerCase() === lower);
    if (more) return { state: 'more', key: more.key };
    const hidden = settings.hidden_artists.find((a) => a.name.trim().toLowerCase() === lower);
    if (hidden) return { state: 'hidden', key: hidden.key };
    return { state: 'none', key: null };
  }, [trimmedName, settings]);

  const setMore = useCallback(async (): Promise<void> => {
    if (!trimmedName || busy || match.state === 'more') return;
    setBusy(true);
    try {
      if (match.state === 'hidden' && match.key) {
        await removeTasteFeedback('hide_artist', match.key);
      }
      const result = await addTasteFeedback('more_artist', trimmedName);
      setSettings(result);
      onToast?.(feedbackToastMessage('more_artist', trimmedName, result.effect), 'ok');
    } catch (err: unknown) {
      onToast?.(errorMessage(err, 'Could not save taste feedback'), 'error');
    } finally {
      setBusy(false);
    }
  }, [trimmedName, busy, match.state, match.key, onToast]);

  const setHidden = useCallback(async (): Promise<void> => {
    if (!trimmedName || busy || match.state === 'hidden') return;
    setBusy(true);
    try {
      if (match.state === 'more' && match.key) {
        await removeTasteFeedback('more_artist', match.key);
      }
      const result = await addTasteFeedback('hide_artist', trimmedName);
      setSettings(result);
      onToast?.(feedbackToastMessage('hide_artist', trimmedName, result.effect), 'ok');
    } catch (err: unknown) {
      onToast?.(errorMessage(err, 'Could not save taste feedback'), 'error');
    } finally {
      setBusy(false);
    }
  }, [trimmedName, busy, match.state, match.key, onToast]);

  const clear = useCallback(async (): Promise<void> => {
    if (!trimmedName || busy || match.state === 'none' || !match.key) return;
    setBusy(true);
    try {
      const kind = match.state === 'more' ? 'more_artist' : 'hide_artist';
      const result = await removeTasteFeedback(kind, match.key);
      setSettings(result);
      onToast?.(`Cleared taste feedback for ${trimmedName}`, 'ok');
    } catch (err: unknown) {
      onToast?.(errorMessage(err, 'Could not clear taste feedback'), 'error');
    } finally {
      setBusy(false);
    }
  }, [trimmedName, busy, match.state, match.key, onToast]);

  return { state: match.state, busy, setMore, setHidden, clear };
}
