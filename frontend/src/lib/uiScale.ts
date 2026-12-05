export type UiScaleChoice = 'auto' | '100' | '115' | '130';

const STORAGE_KEY = 'trackseerr.uiScale';

export function isUiScaleChoice(value: string): value is UiScaleChoice {
  return value === 'auto' || value === '100' || value === '115' || value === '130';
}

export function readUiScaleChoice(): UiScaleChoice {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (raw !== null && isUiScaleChoice(raw)) {
      return raw;
    }
  } catch (err: unknown) {
    // Storage may be unavailable in restricted/private contexts.
    if (!(err instanceof DOMException)) {
      throw err;
    }
  }
  return 'auto';
}

export function writeUiScaleChoice(choice: UiScaleChoice): void {
  try {
    window.localStorage.setItem(STORAGE_KEY, choice);
  } catch (err: unknown) {
    // Ignore quota or storage-access failures when persisting UI scale.
    if (!(err instanceof DOMException)) {
      throw err;
    }
  }
}

export function resolveUiScale(choice: UiScaleChoice): number {
  switch (choice) {
    case '100':
      return 1;
    case '115':
      return 1.15;
    case '130':
      return 1.3;
    case 'auto':
      return typeof window !== 'undefined' && window.screen.width >= 2560 ? 1.15 : 1;
  }
}

export function applyUiScale(choice?: UiScaleChoice): void {
  if (typeof document === 'undefined' || typeof window === 'undefined') return;
  const resolvedChoice = choice ?? readUiScaleChoice();
  const scale = resolveUiScale(resolvedChoice);
  if (scale === 1) {
    document.documentElement.style.removeProperty('zoom');
  } else {
    document.documentElement.style.zoom = String(scale);
  }
  window.dispatchEvent(new Event('resize'));
}

export function getUiScale(): number {
  if (typeof document === 'undefined') return 1;
  return parseFloat(document.documentElement.style.zoom) || 1;
}
