import { useCallback, useState } from 'react';

const PROWLARR_GUIDE_OPEN_KEY = 'trackseerr.indexers.prowlarrGuideOpen';

function readGuideOpen(): boolean | null {
  try {
    const raw = localStorage.getItem(PROWLARR_GUIDE_OPEN_KEY);
    if (raw === '1') return true;
    if (raw === '0') return false;
    return null;
  } catch (err) {
    if (err instanceof DOMException) {
      return null;
    }
    throw err;
  }
}

function writeGuideOpen(value: boolean): void {
  try {
    localStorage.setItem(PROWLARR_GUIDE_OPEN_KEY, value ? '1' : '0');
  } catch (err) {
    if (err instanceof DOMException) {
      // Storage can be blocked (private window); the choice then lasts only for this session.
      return;
    }
    throw err;
  }
}

/** Open/collapsed state for the Prowlarr setup guide, persisted per browser. */
export function useProwlarrGuideOpen(defaultOpen: boolean): [boolean, (open: boolean) => void] {
  const [stored, setStored] = useState<boolean | null>(() => readGuideOpen());
  const setGuideOpen = useCallback((open: boolean): void => {
    setStored(open);
    writeGuideOpen(open);
  }, []);
  return [stored ?? defaultOpen, setGuideOpen];
}
