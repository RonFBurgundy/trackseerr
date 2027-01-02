import { PALETTE } from '../theme/palette';

export type BrightnessChoice = 'default' | 'brighter' | 'brightest';
export type ContrastChoice = 'lower' | 'default' | 'higher';

const BRIGHTNESS_KEY = 'trackseerr.themeBrightness';
const CONTRAST_KEY = 'trackseerr.themeContrast';

export function isBrightnessChoice(value: string): value is BrightnessChoice {
  return value === 'default' || value === 'brighter' || value === 'brightest';
}

export function isContrastChoice(value: string): value is ContrastChoice {
  return value === 'lower' || value === 'default' || value === 'higher';
}

function readChoice<T extends string>(
  key: string,
  guard: (value: string) => value is T,
  fallback: T,
): T {
  try {
    const raw = window.localStorage.getItem(key);
    if (raw !== null && guard(raw)) {
      return raw;
    }
  } catch (err: unknown) {
    // Storage may be unavailable in restricted/private contexts.
    if (!(err instanceof DOMException)) {
      throw err;
    }
  }
  return fallback;
}

function writeChoice(key: string, value: string): void {
  try {
    window.localStorage.setItem(key, value);
  } catch (err: unknown) {
    // Ignore quota or storage-access failures when persisting theme settings.
    if (!(err instanceof DOMException)) {
      throw err;
    }
  }
}

export function readBrightnessChoice(): BrightnessChoice {
  return readChoice(BRIGHTNESS_KEY, isBrightnessChoice, 'default');
}

export function readContrastChoice(): ContrastChoice {
  return readChoice(CONTRAST_KEY, isContrastChoice, 'default');
}

export function writeBrightnessChoice(choice: BrightnessChoice): void {
  writeChoice(BRIGHTNESS_KEY, choice);
}

export function writeContrastChoice(choice: ContrastChoice): void {
  writeChoice(CONTRAST_KEY, choice);
}

function clamp01(value: number): number {
  return Math.min(1, Math.max(0, value));
}

function clampByte(value: number): number {
  return Math.min(255, Math.max(0, Math.round(value)));
}

function hexToRgb(hex: string): [number, number, number] {
  const r = Number.parseInt(hex.slice(1, 3), 16);
  const g = Number.parseInt(hex.slice(3, 5), 16);
  const b = Number.parseInt(hex.slice(5, 7), 16);
  return [r, g, b];
}

function rgbToHsl(r: number, g: number, b: number): [number, number, number] {
  const rn = r / 255;
  const gn = g / 255;
  const bn = b / 255;
  const max = Math.max(rn, gn, bn);
  const min = Math.min(rn, gn, bn);
  const l = (max + min) / 2;
  const d = max - min;
  if (d === 0) {
    return [0, 0, l];
  }
  const s = l > 0.5 ? d / (2 - max - min) : d / (max + min);
  let h = 0;
  if (max === rn) {
    h = (gn - bn) / d + (gn < bn ? 6 : 0);
  } else if (max === gn) {
    h = (bn - rn) / d + 2;
  } else {
    h = (rn - gn) / d + 4;
  }
  return [h / 6, s, l];
}

function hueToRgb(p: number, q: number, t: number): number {
  let wrapped = t;
  if (wrapped < 0) wrapped += 1;
  if (wrapped > 1) wrapped -= 1;
  if (wrapped < 1 / 6) return p + (q - p) * 6 * wrapped;
  if (wrapped < 1 / 2) return q;
  if (wrapped < 2 / 3) return p + (q - p) * (2 / 3 - wrapped) * 6;
  return p;
}

function hslToRgb(h: number, s: number, l: number): [number, number, number] {
  if (s === 0) {
    const channel = clampByte(l * 255);
    return [channel, channel, channel];
  }
  const q = l < 0.5 ? l * (1 + s) : l + s - l * s;
  const p = 2 * l - q;
  return [
    clampByte(hueToRgb(p, q, h + 1 / 3) * 255),
    clampByte(hueToRgb(p, q, h) * 255),
    clampByte(hueToRgb(p, q, h - 1 / 3) * 255),
  ];
}

function brightnessLift(choice: BrightnessChoice): number {
  switch (choice) {
    case 'brighter':
      return 0.05;
    case 'brightest':
      return 0.1;
    case 'default':
      return 0;
  }
}

function contrastFactor(choice: ContrastChoice): number {
  switch (choice) {
    case 'lower':
      return 0.88;
    case 'higher':
      return 1.12;
    case 'default':
      return 1;
  }
}

export function themeOverrides(
  brightness: BrightnessChoice,
  contrast: ContrastChoice,
): Record<string, string> {
  if (brightness === 'default' && contrast === 'default') {
    return {};
  }
  const b = brightnessLift(brightness);
  const c = contrastFactor(contrast);
  const overrides: Record<string, string> = {};

  for (const [token, hex] of Object.entries(PALETTE)) {
    const [r, g, bChan] = hexToRgb(hex);
    const [h, s, l] = rgbToHsl(r, g, bChan);
    // Keep vivid accents/status colours untouched; only adjust grays and dark tinted surfaces.
    if (s >= 0.25 && l >= 0.2) {
      continue;
    }
    const l1 = l + b * (1 - l);
    const l2 = clamp01(0.5 + (l1 - 0.5) * c);
    const [r2, g2, b2] = hslToRgb(h, s, l2);
    if (r2 !== r || g2 !== g || b2 !== bChan) {
      overrides[`--${token}`] = `${r2} ${g2} ${b2}`;
    }
  }

  return overrides;
}

export function applyTheme(
  brightness?: BrightnessChoice,
  contrast?: ContrastChoice,
): void {
  if (typeof document === 'undefined') return;
  const resolvedBrightness = brightness ?? readBrightnessChoice();
  const resolvedContrast = contrast ?? readContrastChoice();
  const { style } = document.documentElement;

  for (const token of Object.keys(PALETTE)) {
    style.removeProperty(`--${token}`);
  }

  const overrides = themeOverrides(resolvedBrightness, resolvedContrast);
  for (const [prop, value] of Object.entries(overrides)) {
    style.setProperty(prop, value);
  }
}
