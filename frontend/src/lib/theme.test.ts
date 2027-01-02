import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import {
  isBrightnessChoice,
  isContrastChoice,
  themeOverrides,
  type BrightnessChoice,
  type ContrastChoice,
} from './theme';

function parseTriplet(value: string): [number, number, number] {
  const parts = value.split(' ').map(Number);
  assert.equal(parts.length, 3);
  return [parts[0], parts[1], parts[2]];
}

describe('themeOverrides', () => {
  it('default/default returns no overrides', () => {
    assert.deepEqual(themeOverrides('default', 'default'), {});
  });

  it('brighter lifts ink-0a and leaves amber c-e5a00d untouched', () => {
    const overrides = themeOverrides('brighter', 'default');
    assert.ok('--ink-0a' in overrides);
    const [r, g, b] = parseTriplet(overrides['--ink-0a']);
    assert.ok(r > 10 && g > 10 && b > 10);
    assert.equal('--c-e5a00d' in overrides, false);
  });

  it('lower contrast darkens white ink-ff below 255 and lifts ink-0a', () => {
    const overrides = themeOverrides('default', 'lower');
    assert.ok('--ink-ff' in overrides);
    const [wr, wg, wb] = parseTriplet(overrides['--ink-ff']);
    assert.ok(wr < 255 && wg < 255 && wb < 255);
    assert.ok('--ink-0a' in overrides);
    const [dr, dg, db] = parseTriplet(overrides['--ink-0a']);
    assert.ok(dr > 10 && dg > 10 && db > 10);
  });

  it('higher contrast never produces channels outside 0-255', () => {
    const brightnesses: BrightnessChoice[] = ['default', 'brighter', 'brightest'];
    for (const brightness of brightnesses) {
      const overrides = themeOverrides(brightness, 'higher');
      for (const value of Object.values(overrides)) {
        const channels = parseTriplet(value);
        for (const ch of channels) {
          assert.ok(ch >= 0 && ch <= 255);
        }
      }
    }
  });

  it('every override value is three space-separated integers', () => {
    const brightnesses: BrightnessChoice[] = ['default', 'brighter', 'brightest'];
    const contrasts: ContrastChoice[] = ['lower', 'default', 'higher'];
    const pattern = /^\d+ \d+ \d+$/;
    for (const brightness of brightnesses) {
      for (const contrast of contrasts) {
        const overrides = themeOverrides(brightness, contrast);
        for (const value of Object.values(overrides)) {
          assert.match(value, pattern);
        }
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
