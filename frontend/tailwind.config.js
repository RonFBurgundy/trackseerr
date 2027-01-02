import colors from 'tailwindcss/colors';
import plugin from 'tailwindcss/plugin';
import { PALETTE } from './src/theme/palette.ts';

function normalizeHex(hex) {
  const lower = hex.toLowerCase();
  if (/^#[0-9a-f]{3}$/.test(lower)) {
    return `#${lower[1]}${lower[1]}${lower[2]}${lower[2]}${lower[3]}${lower[3]}`;
  }
  return lower;
}

const hexToToken = new Map(
  Object.entries(PALETTE).map(([token, hex]) => [normalizeHex(hex), token]),
);

function tok(hex) {
  const normalized = normalizeHex(hex);
  const name = hexToToken.get(normalized);
  if (!name) {
    throw new Error(`Missing palette token for hex: ${hex}`);
  }
  return `rgb(var(--${name}) / <alpha-value>)`;
}

function scaleFrom(palette, overrides = {}) {
  return Object.fromEntries(
    Object.entries(palette).map(([shade, hex]) => [shade, tok(overrides[shade] ?? hex)]),
  );
}

const ink = {};
const c = {};
const rootVars = {};

for (const [name, hex] of Object.entries(PALETTE)) {
  const normalized = normalizeHex(hex);
  const r = parseInt(normalized.slice(1, 3), 16);
  const g = parseInt(normalized.slice(3, 5), 16);
  const b = parseInt(normalized.slice(5, 7), 16);
  rootVars[`--${name}`] = `${r} ${g} ${b}`;

  if (name.startsWith('ink-')) {
    ink[name.slice(4)] = `rgb(var(--${name}) / <alpha-value>)`;
  } else if (name.startsWith('c-')) {
    c[name.slice(2)] = `rgb(var(--${name}) / <alpha-value>)`;
  }
}

/** @type {import('tailwindcss').Config} */
export default {
  content: [
    "./index.html",
    "./src/**/*.{js,ts,jsx,tsx}",
  ],
  theme: {
    extend: {
      colors: {
        ink,
        c,
        white: tok('#ffffff'),
        neutral: scaleFrom(colors.neutral, {
          500: '#8f8f8f',
          600: '#7a7a7a',
        }),
        obsidian: {
          canvas: tok('#0a0a0a'),
          surface: tok('#121212'),
          elevated: tok('#181818'),
          card: tok('#141414'),
          cardHover: tok('#1c1c1c'),
          borderSubtle: tok('#222222'),
          borderDefault: tok('#2a2a2a'),
        },
        amber: {
          ...scaleFrom(colors.amber),
          DEFAULT: tok('#e5a00d'),
          led: tok('#e5a00d'),
          ledGlow: 'rgb(var(--c-e5a00d) / 0.25)',
        },
        red: scaleFrom(colors.red),
        emerald: scaleFrom(colors.emerald),
        green: scaleFrom(colors.green),
        status: {
          success: tok('#22c55e'),
          error: tok('#ef4444'),
          info: tok('#60a5fa'),
          collecting: tok('#a78bfa'),
        },
        // In-progress / informational status colour. Restyle here, never with raw blue/sky classes.
        info: {
          300: tok('#93c5fd'),
          400: tok('#60a5fa'),
          500: tok('#3b82f6'),
          800: tok('#1e40af'),
          950: tok('#172554'),
        },
      },
      borderRadius: {
        fillet: "4px",
        btn: "3px",
      },
      boxShadow: {
        'transport-bay': 'inset 0 2px 4px rgba(0, 0, 0, 0.8), 0 1px 0 rgb(var(--ink-ff) / 0.04)',
        'deck-btn': '0 2px 0 rgb(var(--ink-05)), inset 0 1px 0 rgb(var(--ink-ff) / 0.08)',
        'deck-btn-engaged': 'inset 0 2px 5px rgba(0, 0, 0, 0.9), inset 0 0 0 1px rgb(var(--ink-ff) / 0.04)',
        'amber-jewel': '0 0 6px rgb(var(--c-e5a00d) / 0.8)',
      },
      fontSize: {
        micro:   'calc(10px * var(--text-scale, 1))',
        tiny:    'calc(11px * var(--text-scale, 1))',
        compact: 'calc(13px * var(--text-scale, 1))',
        xs:   ['calc(0.75rem * var(--text-scale, 1))',  { lineHeight: '1.3333' }],
        sm:   ['calc(0.875rem * var(--text-scale, 1))', { lineHeight: '1.4286' }],
        base: ['calc(1rem * var(--text-scale, 1))',     { lineHeight: '1.5' }],
        lg:   ['calc(1.125rem * var(--text-scale, 1))', { lineHeight: '1.5556' }],
        xl:   ['calc(1.25rem * var(--text-scale, 1))',  { lineHeight: '1.4' }],
        '2xl':['calc(1.5rem * var(--text-scale, 1))',   { lineHeight: '1.3333' }],
        '3xl':['calc(1.875rem * var(--text-scale, 1))', { lineHeight: '1.2' }],
      },
    },
  },
  plugins: [
    plugin(({ addBase }) => {
      addBase({
        ':root': rootVars,
      });
    }),
  ],
}
