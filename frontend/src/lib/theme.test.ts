import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { PALETTE, type PaletteToken } from '../theme/palette';
import {
  isBrightnessChoice,
  isContrastChoice,
  mapLightness,
  themeOverrides,
  type BrightnessChoice,
  type ContrastChoice,
} from './theme';

const BRIGHTNESSES: BrightnessChoice[] = ['default', 'brighter', 'brightest'];
const CONTRASTS: ContrastChoice[] = ['lower', 'default', 'higher'];

function parseTriplet(value: string): [number, number, number] {
  const parts = value.split(' ').map(Number);
  assert.equal(parts.length, 3);
  return [parts[0], parts[1], parts[2]];
}

function hexToRgb(hex: string): [number, number, number] {
  return [
    Number.parseInt(hex.slice(1, 3), 16),
    Number.parseInt(hex.slice(3, 5), 16),
    Number.parseInt(hex.slice(5, 7), 16),
  ];
}

function resolveTokenRgb(
  token: PaletteToken,
  overrides: Record<string, string>,
): [number, number, number] {
  const override = overrides[`--${token}`];
  if (override !== undefined) {
    return parseTriplet(override);
  }
  return hexToRgb(PALETTE[token]);
}

function srgbToLinear(channel: number): number {
  const c = channel / 255;
  return c <= 0.04045 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4);
}

function relativeLuminance([r, g, b]: [number, number, number]): number {
  return 0.2126 * srgbToLinear(r) + 0.7152 * srgbToLinear(g) + 0.0722 * srgbToLinear(b);
}

function contrastRatio(
  rgb1: [number, number, number],
  rgb2: [number, number, number],
): number {
  const l1 = relativeLuminance(rgb1);
  const l2 = relativeLuminance(rgb2);
  const lighter = Math.max(l1, l2);
  const darker = Math.min(l1, l2);
  return (lighter + 0.05) / (darker + 0.05);
}

describe('themeOverrides', () => {
  it('default/default returns no overrides', () => {
    assert.deepEqual(themeOverrides('default', 'default'), {});
  });

  it('mapLightness is strictly increasing across all 9 combinations', () => {
    for (const brightness of BRIGHTNESSES) {
      for (const contrast of CONTRASTS) {
        let prev = mapLightness(0, brightness, contrast);
        for (let i = 1; i <= 100; i += 1) {
          const l = i / 100;
          const next = mapLightness(l, brightness, contrast);
          assert.ok(
            next > prev,
            `${brightness}/${contrast} not strictly increasing at L=${l}: ${prev} -> ${next}`,
          );
          prev = next;
        }
      }
    }
  });

  it('surface gaps never shrink across all 9 combinations', () => {
    const surfaceGrays = (Object.keys(PALETTE) as PaletteToken[])
      .filter((token) => token.startsWith('ink-'))
      .map((token) => {
        const [r] = hexToRgb(PALETTE[token]);
        return { token, l: r / 255 };
      })
      .filter((entry) => entry.l < 0.3)
      .sort((a, b) => a.l - b.l);

    for (const brightness of BRIGHTNESSES) {
      for (const contrast of CONTRASTS) {
        const overrides = themeOverrides(brightness, contrast);
        for (let i = 0; i < surfaceGrays.length; i += 1) {
          for (let j = i + 1; j < surfaceGrays.length; j += 1) {
            const low = surfaceGrays[i];
            const high = surfaceGrays[j];
            const origGap = high.l - low.l;
            const [lowR] = resolveTokenRgb(low.token, overrides);
            const [highR] = resolveTokenRgb(high.token, overrides);
            const newGap = (highR - lowR) / 255;
            assert.ok(
              newGap >= origGap - 1 / 255 - 1e-12,
              `${brightness}/${contrast} shrank gap ${low.token}->${high.token}: ${origGap} -> ${newGap}`,
            );
          }
        }
      }
    }
  });

  it('muted text stays readable (>= 4.5) against ink-14 and ink-0a across all 9 combinations', () => {
    for (const brightness of BRIGHTNESSES) {
      for (const contrast of CONTRASTS) {
        const overrides = themeOverrides(brightness, contrast);
        const muted = resolveTokenRgb('ink-8f', overrides);
        const card = resolveTokenRgb('ink-14', overrides);
        const bg = resolveTokenRgb('ink-0a', overrides);
        const ratioCard = contrastRatio(muted, card);
        const ratioBg = contrastRatio(muted, bg);
        assert.ok(
          ratioCard >= 4.5,
          `${brightness}/${contrast} ink-8f vs ink-14 ratio ${ratioCard.toFixed(2)} < 4.5`,
        );
        assert.ok(
          ratioBg >= 4.5,
          `${brightness}/${contrast} ink-8f vs ink-0a ratio ${ratioBg.toFixed(2)} < 4.5`,
        );
      }
    }
  });

  it('white text stays readable (>= 7) against ink-0a across all 9 combinations', () => {
    for (const brightness of BRIGHTNESSES) {
      for (const contrast of CONTRASTS) {
        const overrides = themeOverrides(brightness, contrast);
        const white = resolveTokenRgb('ink-ff', overrides);
        const bg = resolveTokenRgb('ink-0a', overrides);
        const ratio = contrastRatio(white, bg);
        assert.ok(
          ratio >= 7,
          `${brightness}/${contrast} ink-ff vs ink-0a ratio ${ratio.toFixed(2)} < 7`,
        );
      }
    }
  });

  it('brighter lifts ink-0a and leaves amber c-e5a00d untouched', () => {
    const overrides = themeOverrides('brighter', 'default');
    assert.ok('--ink-0a' in overrides);
    const [r, g, b] = parseTriplet(overrides['--ink-0a']);
    assert.ok(r > 10 && g > 10 && b > 10);
    assert.equal('--c-e5a00d' in overrides, false);
  });

  it('lower contrast softens white (ink-ff 205..220), lifts ink-0a (>= 16), and does not dim ink-8f/ink-a3; higher contrast lifts ink-8f (>= 180) and widens surface gap (>= 1.3x)', () => {
    const lowerOverrides = themeOverrides('default', 'lower');
    assert.ok('--ink-ff' in lowerOverrides);
    const [wr, wg, wb] = parseTriplet(lowerOverrides['--ink-ff']);
    assert.ok(wr >= 205 && wr <= 220 && wg >= 205 && wg <= 220 && wb >= 205 && wb <= 220);

    const [bgR, bgG, bgB] = resolveTokenRgb('ink-0a', lowerOverrides);
    assert.ok(bgR >= 16 && bgG >= 16 && bgB >= 16, `ink-0a was ${bgR} ${bgG} ${bgB}`);

    const [defMutedR] = hexToRgb(PALETTE['ink-8f']);
    const [lowMutedR] = resolveTokenRgb('ink-8f', lowerOverrides);
    assert.ok(lowMutedR >= defMutedR);

    const [defSecR] = hexToRgb(PALETTE['ink-a3']);
    const [lowSecR] = resolveTokenRgb('ink-a3', lowerOverrides);
    assert.ok(lowSecR >= defSecR);

    const higherOverrides = themeOverrides('default', 'higher');
    const [mr, mg, mb] = resolveTokenRgb('ink-8f', higherOverrides);
    assert.ok(mr >= 180 && mg >= 180 && mb >= 180, `ink-8f was ${mr} ${mg} ${mb}`);

    const [defBgR] = hexToRgb(PALETTE['ink-0a']);
    const [defCardR] = hexToRgb(PALETTE['ink-14']);
    const [highBgR] = resolveTokenRgb('ink-0a', higherOverrides);
    const [highCardR] = resolveTokenRgb('ink-14', higherOverrides);
    const defGap = defCardR - defBgR;
    const highGap = highCardR - highBgR;
    assert.ok(
      highGap >= 1.3 * defGap,
      `higher surface gap ${highGap} < 1.3 * default gap ${defGap}`,
    );
  });

  it('higher contrast does not darken the background (ink-0a absent or >= 10 per channel)', () => {
    for (const brightness of BRIGHTNESSES) {
      const overrides = themeOverrides(brightness, 'higher');
      const [r, g, b] = resolveTokenRgb('ink-0a', overrides);
      assert.ok(r >= 10 && g >= 10 && b >= 10);
    }
  });

  it('higher contrast never produces channels outside 0-255', () => {
    for (const brightness of BRIGHTNESSES) {
      const overrides = themeOverrides(brightness, 'higher');
      for (const value of Object.values(overrides)) {
        const channels = parseTriplet(value);
        for (const ch of channels) {
          assert.ok(ch >= 0 && ch <= 255);
        }
      }
    }
  });

  it('no text grey at or below the 0.75 knee gets darker than Default across all 9 combinations', () => {
    const textGrays = (Object.keys(PALETTE) as PaletteToken[]).filter((token) => {
      if (!token.startsWith('ink-') || token === 'ink-ff') {
        return false;
      }
      const [r] = hexToRgb(PALETTE[token]);
      return r / 255 >= 0.3;
    });

    for (const brightness of BRIGHTNESSES) {
      const defaultOverrides = themeOverrides(brightness, 'default');
      for (const contrast of CONTRASTS) {
        const overrides = themeOverrides(brightness, contrast);
        for (const token of textGrays) {
          const [defR] = resolveTokenRgb(token, defaultOverrides);
          if (defR / 255 > 0.75) {
            continue;
          }
          const [curR] = resolveTokenRgb(token, overrides);
          assert.ok(
            curR >= defR,
            `${brightness}/${contrast} darkened ${token}: ${defR} -> ${curR}`,
          );
        }
      }
    }
  });

  it('lower contrast keeps ink-8f at or above 143 with default brightness', () => {
    const overrides = themeOverrides('default', 'lower');
    const [r, g, b] = resolveTokenRgb('ink-8f', overrides);
    assert.ok(r >= 143 && g >= 143 && b >= 143, `ink-8f was ${r} ${g} ${b}`);
  });

  it('every override value is three space-separated integers', () => {
    const pattern = /^\d+ \d+ \d+$/;
    for (const brightness of BRIGHTNESSES) {
      for (const contrast of CONTRASTS) {
        const overrides = themeOverrides(brightness, contrast);
        for (const value of Object.values(overrides)) {
          assert.match(value, pattern);
        }
      }
    }
  });

  it('brightness never lowers text contrast below what it had (capped at 7:1)', () => {
    const textGrays = (Object.keys(PALETTE) as PaletteToken[]).filter((token) => {
      if (!token.startsWith('ink-') || token === 'ink-ff') {
        return false;
      }
      const [r] = hexToRgb(PALETTE[token]);
      return r / 255 >= 0.3;
    });

    for (const contrast of CONTRASTS) {
      const def = themeOverrides('default', contrast);
      const bri = themeOverrides('brighter', contrast);
      const brt = themeOverrides('brightest', contrast);

      for (const token of textGrays) {
        for (const bgToken of ['ink-0a', 'ink-14'] as const) {
          const defRatio = contrastRatio(resolveTokenRgb(token, def), resolveTokenRgb(bgToken, def));
          const briRatio = contrastRatio(resolveTokenRgb(token, bri), resolveTokenRgb(bgToken, bri));
          const brtRatio = contrastRatio(resolveTokenRgb(token, brt), resolveTokenRgb(bgToken, brt));
          assert.ok(
            briRatio >= Math.min(defRatio, 7),
            `${contrast} ${token} vs ${bgToken}: brighter ${briRatio.toFixed(2)} < min(default ${defRatio.toFixed(2)}, 7)`,
          );
          assert.ok(
            brtRatio >= Math.min(briRatio, 7),
            `${contrast} ${token} vs ${bgToken}: brightest ${brtRatio.toFixed(2)} < min(brighter ${briRatio.toFixed(2)}, 7)`,
          );
        }
      }
    }
  });

  it('text gets brighter with brightness', () => {
    for (const contrast of CONTRASTS) {
      const def = themeOverrides('default', contrast);
      const bri = themeOverrides('brighter', contrast);
      const brt = themeOverrides('brightest', contrast);

      for (const token of ['ink-8f', 'ink-a3'] as const) {
        const [defR] = resolveTokenRgb(token, def);
        const [briR] = resolveTokenRgb(token, bri);
        const [brtR] = resolveTokenRgb(token, brt);
        assert.ok(
          defR < briR && briR < brtR,
          `${contrast} ${token} did not strictly increase: ${defR} -> ${briR} -> ${brtR}`,
        );
      }
    }
  });
});

describe('choice guards', () => {
  it('isBrightnessChoice and isContrastChoice reject unknown strings', () => {
    assert.equal(isBrightnessChoice('default'), true);
    assert.equal(isBrightnessChoice('brighter'), true);
    assert.equal(isBrightnessChoice('brightest'), true);
    assert.equal(isBrightnessChoice('darker'), false);
    assert.equal(isBrightnessChoice(''), false);

    assert.equal(isContrastChoice('lower'), true);
    assert.equal(isContrastChoice('default'), true);
    assert.equal(isContrastChoice('higher'), true);
    assert.equal(isContrastChoice('max'), false);
    assert.equal(isContrastChoice(''), false);
  });
});
