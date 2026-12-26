import { useCallback, useState } from 'react';

const NAV_DECK_PREF_KEY = 'trackseerr.navDeck.v1';

interface StoredNavDeckPref {
  collapsed: boolean;
}

function readCollapsed(): boolean {
  try {
    const raw = localStorage.getItem(NAV_DECK_PREF_KEY);
    if (!raw) return false;
    const parsed: unknown = JSON.parse(raw);
    if (typeof parsed === 'object' && parsed !== null && !Array.isArray(parsed)) {
      const obj = parsed as Record<string, unknown>;
      if (typeof obj.collapsed === 'boolean') return obj.collapsed;
    }
    return false;
  } catch {
    return false;
  }
}

function writeCollapsed(collapsed: boolean): void {
  try {
    const payload: StoredNavDeckPref = { collapsed };
    localStorage.setItem(NAV_DECK_PREF_KEY, JSON.stringify(payload));
  } catch {
    // Storage can be blocked (private window); the choice then lasts only for this session.
  }
}

export interface UseNavDeckPrefReturn {
  collapsed: boolean;
  setCollapsed: (collapsed: boolean) => void;
  toggleCollapsed: () => void;
}

/** Persisted collapsed/expanded state for the pinned desktop navigation deck (`xl`+). */
export function useNavDeckPref(): UseNavDeckPrefReturn {
  const [collapsed, setCollapsedState] = useState<boolean>(readCollapsed);

  const setCollapsed = useCallback((next: boolean): void => {
    setCollapsedState(next);
    writeCollapsed(next);
  }, []);

  const toggleCollapsed = useCallback((): void => {
    setCollapsedState((prev) => {
      const next = !prev;
      writeCollapsed(next);
      return next;
    });
  }, []);

  return { collapsed, setCollapsed, toggleCollapsed };
}
