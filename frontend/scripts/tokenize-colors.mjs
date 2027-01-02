// Codemod and lint script for replacing hardcoded colour literals with palette tokens.
//   node scripts/tokenize-colors.mjs --write   # rewrite literals and append missing tokens to palette.ts
//   node scripts/tokenize-colors.mjs --check   # report remaining literals (path:line: literal), exit 1 if any
import { readdirSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, join, relative, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const SKIP_FILES = new Set([
  'src/theme/palette.ts',
  'src/components/discovery/tasteMapRender.ts',
]);

const SKIP_LINE_MARKERS = [
  'color-literal-ok:',
  '<meta name="theme-color"',
  'fillStyle',
  'strokeStyle',
];

const UTILITIES = [
  'border-t',
  'border-b',
  'border-l',
  'border-r',
  'border-x',
  'border-y',
  'border',
  'ring-offset',
  'ring',
  'bg',
  'text',
  'from',
  'via',
  'to',
  'fill',
  'stroke',
  'outline',
  'decoration',
  'divide',
  'placeholder',
  'caret',
  'accent',
  'shadow',
].join('|');

const WHOLE_BRACKET_RE = new RegExp(
  `(^|[\\s'"\`])((?:(?:\\[[^\\]]+\\]|[a-z0-9_-]+(?:\\/[a-z0-9_-]+)?(?:\\[[^\\]]+\\])?):)*)(${UTILITIES})-\\[(#[0-9a-fA-F]{3,8})\\](\\/(?:\\d+(?:\\.\\d+)?|\\[[^\\]]+\\]))?(?=[\\s'"\`]|$)`,
  'g',
);

const ARBITRARY_VALUE_RE =
  /(^|[\s'"`])((?:[a-z0-9_-]+:)*(?:[a-z0-9-]+-\[[^\]\n'"]+\]|\[[a-z-]+:[^\]\n'"]+\]))(?=['"`\s]|$)/g;

const HEX_RE = /(?<![&\w])#(?!0{3}(?![0-9a-fA-F])|0{6}(?![0-9a-fA-F]))([0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{3})(?![0-9a-fA-F])(?=[_%)\]/,'";}\s]|$)/g;

const RGB_RE =
  /(?<![a-zA-Z0-9-])rgba?\(\s*(\d{1,3})\s*[, ]\s*(\d{1,3})\s*[, ]\s*(\d{1,3})(?:\s*[,/]\s*([\d.]+%?))?\s*\)/g;

const SVG_ATTR_RE = /\s+\b(fill|stroke|stopColor)=["'](#[0-9a-fA-F]{3,8})["']/g;
const JSX_TAG_RE = /<([A-Za-z][A-Za-z0-9.]*)((?:\s+(?:[^<>]|=>)*?)?)\s*(\/?)>/g;

function walkSrcFiles(dir, frontendDir) {
  let files = [];
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const fullPath = join(dir, entry.name);
    if (entry.isDirectory()) {
      files = files.concat(walkSrcFiles(fullPath, frontendDir));
    } else if (entry.isFile()) {
      if (/\.(test|spec)\.(ts|tsx)$/.test(entry.name)) continue;
      if (!/\.(ts|tsx|css)$/.test(entry.name)) continue;
      const rel = relative(frontendDir, fullPath).replace(/\\/g, '/');
      if (SKIP_FILES.has(rel)) continue;
      files.push({ fullPath, rel });
    }
  }
  return files;
}

function parseHex(raw) {
  const lower = raw.toLowerCase();
  if (lower.length === 4) {
    const hex6 = `#${lower[1]}${lower[1]}${lower[2]}${lower[2]}${lower[3]}${lower[3]}`;
    return { hex6, alpha: null };
  }
  if (lower.length === 7) {
    return { hex6: lower, alpha: null };
  }
  if (lower.length === 9) {
    const hex6 = lower.slice(0, 7);
    const aa = parseInt(lower.slice(7, 9), 16);
    const alpha = aa === 255 ? null : String(parseFloat((aa / 255).toFixed(3)));
    return { hex6, alpha };
  }
  return null;
}

function isBlackHex6(hex6) {
  return hex6 === '#000000';
}

function toHex2(n) {
  return Math.max(0, Math.min(255, n)).toString(16).padStart(2, '0');
}

function parsePalette(palettePath) {
  const text = readFileSync(palettePath, 'utf8');
  const hexToToken = new Map();
  const entryRe = /'([^']+)':\s*'(#[0-9a-fA-F]{6})'/g;
  let m;
  while ((m = entryRe.exec(text)) !== null) {
    hexToToken.set(m[2].toLowerCase(), m[1]);
  }
  return { text, hexToToken };
}

function resolveToken(hex6, hexToToken, addedEntries) {
  const existing = hexToToken.get(hex6);
  if (existing) return existing;
  const r = hex6.slice(1, 3);
  const g = hex6.slice(3, 5);
  const b = hex6.slice(5, 7);
  const token = r === g && g === b ? `ink-${r}` : `c-${hex6.slice(1)}`;
  hexToToken.set(hex6, token);
  if (addedEntries) {
    addedEntries.push([token, hex6]);
  }
  return token;
}

function tailwindColorName(hex6, token) {
  if (hex6 === '#e5a00d') return 'amber';
  if (hex6 === '#ffffff') return 'white';
  return token;
}

function formatCssRgb(token, alpha, compact) {
  if (alpha === null || alpha === undefined) {
    return `rgb(var(--${token}))`;
  }
  return compact ? `rgb(var(--${token})/${alpha})` : `rgb(var(--${token}) / ${alpha})`;
}

function normalizeAlpha(rawAlpha) {
  if (!rawAlpha) return null;
  if (rawAlpha.endsWith('%')) {
    const num = parseFloat(rawAlpha.slice(0, -1));
    if (num >= 100) return null;
    return String(parseFloat((num / 100).toFixed(3)));
  }
  const num = parseFloat(rawAlpha);
  if (num >= 1) return null;
  return rawAlpha.startsWith('.') ? `0${rawAlpha}` : String(num);
}

function shouldSkipLine(line) {
  return SKIP_LINE_MARKERS.some((marker) => line.includes(marker));
}

function replaceRgbAndHexInText(text, hexToToken, addedEntries, compact) {
  let out = text.replace(HEX_RE, (match) => {
    const parsed = parseHex(match);
    if (!parsed || isBlackHex6(parsed.hex6)) return match;
    const token = resolveToken(parsed.hex6, hexToToken, addedEntries);
    return formatCssRgb(token, parsed.alpha, compact);
  });

  out = out.replace(RGB_RE, (match, rStr, gStr, bStr, aStr) => {
    const r = Number(rStr);
    const g = Number(gStr);
    const b = Number(bStr);
    if (r === 0 && g === 0 && b === 0) return match;
    const hex6 = `#${toHex2(r)}${toHex2(g)}${toHex2(b)}`;
    const token = resolveToken(hex6, hexToToken, addedEntries);
    const alpha = normalizeAlpha(aStr);
    return formatCssRgb(token, alpha, compact);
  });

  return out;
}

function rewriteSvgAttributes(content, hexToToken, addedEntries) {
  return content.replace(JSX_TAG_RE, (fullTag, tagName, attrs, selfClosing) => {
    if (!attrs || !/\b(?:fill|stroke|stopColor)=["']#[0-9a-fA-F]{3,8}["']/.test(attrs)) {
      return fullTag;
    }

    const styleEntries = [];
    let firstAttrPos = -1;
    let firstAttrIndent = ' ';

    const strippedAttrs = attrs.replace(SVG_ATTR_RE, (match, attrName, hexRaw, offset) => {
      const parsed = parseHex(hexRaw);
      if (!parsed || isBlackHex6(parsed.hex6)) return match;
      const token = resolveToken(parsed.hex6, hexToToken, addedEntries);
      const cssVal = formatCssRgb(token, parsed.alpha, false);
      styleEntries.push(`${attrName}: '${cssVal}'`);
      if (firstAttrPos === -1) {
        firstAttrPos = offset;
        const wsMatch = match.match(/^\s+/);
        firstAttrIndent = wsMatch ? wsMatch[0] : ' ';
      }
      return '';
    });

    if (styleEntries.length === 0) return fullTag;

    const existingStyleRe = /\bstyle=\{\{([\s\S]*?)\}\}/;
    let finalAttrs;
    if (existingStyleRe.test(strippedAttrs)) {
      finalAttrs = strippedAttrs.replace(existingStyleRe, (_, inner) => {
        const trimmed = inner.trim().replace(/,\s*$/, '');
        const joined = trimmed ? `${trimmed}, ${styleEntries.join(', ')}` : styleEntries.join(', ');
        return `style={{ ${joined} }}`;
      });
    } else {
      const styleProp = `${firstAttrIndent}style={{ ${styleEntries.join(', ')} }}`;
      // Insert at original position of first removed attribute (clamped to strippedAttrs length)
      const insertAt = Math.min(firstAttrPos, strippedAttrs.length);
      finalAttrs = strippedAttrs.slice(0, insertAt) + styleProp + strippedAttrs.slice(insertAt);
    }

    const closing = selfClosing ? (finalAttrs.endsWith('\n') ? '/>' : ' />') : '>';
    return `<${tagName}${finalAttrs}${closing}`;
  });
}

function rewriteLine(line, hexToToken, addedEntries) {
  if (shouldSkipLine(line)) return line;

  // Rule 1: Whole-bracket colour classes
  let out = line.replace(
    WHOLE_BRACKET_RE,
    (match, lead, variants, utility, hexRaw, opacity = '') => {
      const parsed = parseHex(hexRaw);
      if (!parsed || isBlackHex6(parsed.hex6)) return match;
      const token = resolveToken(parsed.hex6, hexToToken, addedEntries);
      const name = tailwindColorName(parsed.hex6, token);
      const op = opacity || (parsed.alpha ? `/[${parsed.alpha}]` : '');
      return `${lead}${variants}${utility}-${name}${op}`;
    },
  );

  // Rule 2: Colours inside other arbitrary values (no spaces)
  out = out.replace(ARBITRARY_VALUE_RE, (match, lead, tokenStr) => {
    if (tokenStr.includes('data:image/svg+xml')) return match;
    return `${lead}${replaceRgbAndHexInText(tokenStr, hexToToken, addedEntries, true)}`;
  });

  // Rule 3: Plain string literals / style objects / CSS
  if (out.includes('data:image/svg+xml')) {
    // Only rewrite outside the data URI string
    return out;
  }
  out = replaceRgbAndHexInText(out, hexToToken, addedEntries, false);

  return out;
}

/**
 * Scan `srcDir` for remaining non-black colour literals.
 * Returns an array of `{ path, line, literal }`, where `path` is relative to `dirname(srcDir)`.
 */
export function findColorLiterals(srcDir) {
  const frontendDir = dirname(srcDir);
  const files = walkSrcFiles(srcDir, frontendDir);
  const hits = [];

  for (const { fullPath, rel } of files) {
    const content = readFileSync(fullPath, 'utf8');
    const lines = content.split('\n');
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i];
      if (shouldSkipLine(line)) continue;

      // Mask out data:image/svg+xml(...) URLs if present
      const scanLine = line.replace(/data:image\/svg\+xml[^)'"`]*/g, '');

      for (const m of scanLine.matchAll(HEX_RE)) {
        const parsed = parseHex(m[0]);
        if (parsed && !isBlackHex6(parsed.hex6)) {
          hits.push({ path: rel, line: i + 1, literal: m[0] });
        }
      }

      for (const m of scanLine.matchAll(RGB_RE)) {
        const r = Number(m[1]);
        const g = Number(m[2]);
        const b = Number(m[3]);
        if (!(r === 0 && g === 0 && b === 0)) {
          hits.push({ path: rel, line: i + 1, literal: m[0] });
        }
      }
    }
  }

  return hits;
}

function appendPaletteEntries(palettePath, paletteText, addedEntries) {
  if (addedEntries.length === 0) return;
  const marker = '} as const satisfies Record<string, string>;';
  const idx = paletteText.lastIndexOf(marker);
  if (idx === -1) {
    throw new Error(`Could not find palette end marker in ${palettePath}`);
  }
  const hasGroupComment = paletteText.includes('// added by tokenize-colors');
  const lines = addedEntries.map(([tok, hex]) => `  '${tok}': '${hex}',`).join('\n');
  const block = hasGroupComment ? `${lines}\n` : `\n  // added by tokenize-colors\n${lines}\n`;
  const updated = paletteText.slice(0, idx) + block + paletteText.slice(idx);
  writeFileSync(palettePath, updated, 'utf8');
}

function runWrite(srcDir) {
  const frontendDir = dirname(srcDir);
  const palettePath = join(srcDir, 'theme/palette.ts');
  const { text: paletteText, hexToToken } = parsePalette(palettePath);
  const addedEntries = [];
  const files = walkSrcFiles(srcDir, frontendDir);
  let changedFiles = 0;

  for (const { fullPath } of files) {
    const original = readFileSync(fullPath, 'utf8');
    let updated = fullPath.endsWith('.tsx')
      ? rewriteSvgAttributes(original, hexToToken, addedEntries)
      : original;

    const lines = updated.split('\n');
    const newLines = lines.map((line) => rewriteLine(line, hexToToken, addedEntries));
    updated = newLines.join('\n');

    if (updated !== original) {
      writeFileSync(fullPath, updated, 'utf8');
      changedFiles++;
    }
  }

  appendPaletteEntries(palettePath, paletteText, addedEntries);
  console.log(
    `tokenize-colors: updated ${changedFiles} file(s), added ${addedEntries.length} palette token(s)`,
  );
}

function main() {
  const args = process.argv.slice(2);
  const isWrite = args.includes('--write');
  const isCheck = args.includes('--check');

  if (!isWrite && !isCheck) {
    console.error('Usage: node scripts/tokenize-colors.mjs --write | --check');
    process.exit(2);
  }

  const frontendDir = resolve(dirname(fileURLToPath(import.meta.url)), '..');
  const srcDir = join(frontendDir, 'src');

  if (isWrite) {
    runWrite(srcDir);
  }

  if (isCheck) {
    const hits = findColorLiterals(srcDir);
    for (const hit of hits) {
      console.log(`${hit.path}:${hit.line}: ${hit.literal}`);
    }
    process.exit(hits.length > 0 ? 1 : 0);
  }
}

const isMain = process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url);
if (isMain) {
  main();
}
