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

interface BrightnessParams {
  b: number;
  g: number;
  pText: number;
}

interface ContrastParams {
  top: number;
  p: number;
  boost: number;
  surfaceLift: number;
  knee: number;
}

const BRIGHTNESS_PARAMS: Record<BrightnessChoice, BrightnessParams> = {
  default: { b: 0, g: 1, pText: 1 },
  brighter: { b: 0.035, g: 1.2, pText: 0.8 },
  brightest: { b: 0.07, g: 1.35, pText: 0.65 },
};

const CONTRAST_PARAMS: Record<ContrastChoice, ContrastParams> = {
  lower: { top: 0.85, p: 1, boost: 1, surfaceLift: 0.03, knee: 0.75 },
  default: { top: 1, p: 1, boost: 1, surfaceLift: 0, knee: 1 },
  higher: { top: 1, p: 0.6, boost: 1.35, surfaceLift: 0, knee: 1 },
};

/** Map a token's HSL lightness through a continuous, strictly increasing curve. */
export function mapLightness(
  lightness: number,
  brightness: BrightnessChoice,
  contrast: ContrastChoice,
): number {
  const { b, g, pText } = BRIGHTNESS_PARAMS[brightness];
  const { top, p, boost, surfaceLift, knee } = CONTRAST_PARAMS[contrast];
  const effectiveB = b + surfaceLift;
  const surfaceSlope = g * boost;
  if (lightness < 0.3) {
    return clamp01(effectiveB + lightness * surfaceSlope);
  }
  const s = effectiveB + 0.3 * surfaceSlope;
  const u = (lightness - 0.3) / 0.7;
  const r = s + (1 - s) * Math.pow(u, pText * p);
  if (r > knee) {
    return clamp01(knee + ((r - knee) * (top - knee)) / (1 - knee));
  }
  return clamp01(r);
}

export function themeOverrides(
  brightness: BrightnessChoice,
  contrast: ContrastChoice,
): Record<string, string> {
  if (brightness === 'default' && contrast === 'default') {
    return {};
  }
  const overrides: Record<string, string> = {};

  for (const [token, hex] of Object.entries(PALETTE)) {
    const [r, g, bChan] = hexToRgb(hex);
    const [h, s, l] = rgbToHsl(r, g, bChan);
    // Keep vivid accents/status colours untouched; only adjust grays and dark tinted surfaces.
    if (s >= 0.25 && l >= 0.2) {
      continue;
    }
    const l2 = mapLightness(l, brightness, contrast);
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
