import { useCallback, useEffect, useState } from 'react';
import {
  addTasteFeedback,
  getTasteSettings,
  removeTasteFeedback,
  saveTasteGenres,
  type TasteFeedbackKind,
  type TasteSettings,
} from '@/services/accountService';
import { errorMessage } from '@/services/apiClient';

export interface UseTasteSettingsReturn {
  /** Last server state; null until the first load finishes. */
  data: TasteSettings | null;
  isLoading: boolean;
  isSaving: boolean;
  /** Message for the last failed load or save. */
  error: string | null;
  reload: () => Promise<void>;
  /** Resolves true when the genre choices were stored. */
  saveGenres: (liked: string[], hidden: string[]) => Promise<boolean>;
  /** Resolves true when the feedback was stored; `data` follows the response. */
  addFeedback: (kind: TasteFeedbackKind, name: string) => Promise<boolean>;
  /** Resolves true when the feedback was removed; `data` follows the response. */
  removeFeedback: (kind: TasteFeedbackKind, key: string) => Promise<boolean>;
}

/** The signed-in user's liked and hidden genres, plus the genres suggested from their listening. */
export function useTasteSettings(enabled: boolean = true): UseTasteSettingsReturn {
  const [data, setData] = useState<TasteSettings | null>(null);
  const [isLoading, setIsLoading] = useState<boolean>(enabled);
  const [isSaving, setIsSaving] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);

  const reload = useCallback(async () => {
    setIsLoading(true);
    setError(null);
    try {
      setData(await getTasteSettings());
    } catch (err: unknown) {
      setError(errorMessage(err, 'Could not load your genre choices'));
    } finally {
      setIsLoading(false);
    }
  }, []);

  useEffect(() => {
    if (enabled) void reload();
  }, [enabled, reload]);

  const saveGenres = useCallback(async (liked: string[], hidden: string[]): Promise<boolean> => {
    setIsSaving(true);
    setError(null);
    try {
      setData(await saveTasteGenres(liked, hidden));
      return true;
    } catch (err: unknown) {
      setError(errorMessage(err, 'Could not save your genres'));
      return false;
    } finally {
      setIsSaving(false);
    }
  }, []);

  const addFeedback = useCallback(async (kind: TasteFeedbackKind, name: string): Promise<boolean> => {
    setError(null);
    try {
      setData(await addTasteFeedback(kind, name));
      return true;
    } catch (err: unknown) {
      setError(errorMessage(err, 'Could not save your feedback'));
      return false;
    }
  }, []);

  const removeFeedback = useCallback(async (kind: TasteFeedbackKind, key: string): Promise<boolean> => {
    setIsSaving(true);
    setError(null);
    try {
      setData(await removeTasteFeedback(kind, key));
      return true;
    } catch (err: unknown) {
      setError(errorMessage(err, 'Could not undo that'));
      return false;
    } finally {
      setIsSaving(false);
    }
  }, []);

  return { data, isLoading, isSaving, error, reload, saveGenres, addFeedback, removeFeedback };
}
