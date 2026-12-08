import { useCallback, useState } from 'react';

const SHOW_ADVANCED_KEY = 'trackseerr.settings.showAdvanced';

function readShowAdvanced(): boolean {
  try {
    // Default off: only an explicit "1" turns it on.
    return localStorage.getItem(SHOW_ADVANCED_KEY) === '1';
  } catch {
    return false;
  }
}

function writeShowAdvanced(value: boolean): void {
  try {
    localStorage.setItem(SHOW_ADVANCED_KEY, value ? '1' : '0');
  } catch {
    // Storage can be blocked (private window); the choice then lasts only for this session.
  }
}

export interface UseShowAdvancedSettingsReturn {
  showAdvanced: boolean;
  setShowAdvanced: (value: boolean) => void;
}

/** "Show advanced" choice for Settings panels, persisted per browser (default off). */
export function useShowAdvancedSettings(): UseShowAdvancedSettingsReturn {
  const [showAdvanced, setShowAdvancedState] = useState<boolean>(readShowAdvanced);
  const setShowAdvanced = useCallback((value: boolean): void => {
    setShowAdvancedState(value);
    writeShowAdvanced(value);
  }, []);
  return { showAdvanced, setShowAdvanced };
}
