// Lint script against stray blue / indigo / sky Tailwind classes, unauthorized raw native inputs,
// raw colour literals, and conflicting conditional colour classes.
//   node scripts/check-ui-guard.mjs
// Walks frontend/src (*.ts, *.tsx, *.css) and fails if:
// (a) any Tailwind colour class matching blue/indigo/sky is found
// (b) type="checkbox", type="radio", or type="range" is in a .tsx file outside src/components/ui/
// (c) any raw colour literal (#hex, rgb/rgba) is found outside palette.ts / tasteMapRender.ts
// (d) any conditional className emits conflicting colour classes for the same variant|property group
import { readdirSync, readFileSync } from 'node:fs';
import { dirname, join, relative, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { findClassConflicts } from './find-class-conflicts.mjs';
import { findColorLiterals } from './tokenize-colors.mjs';

const frontendDir = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const srcDir = join(frontendDir, 'src');

const COLOR_REGEX = /\b(?:[a-z]+:)*(?:bg|text|border|ring|from|via|to|fill|stroke|accent|outline|decoration|shadow|divide|placeholder|caret)-(?:blue|indigo|sky)-\d{2,3}\b/;
const INPUT_REGEX = /type=["'](checkbox|radio|range)["']/;

function walkDir(dir) {
  let files = [];
  const entries = readdirSync(dir, { withFileTypes: true });
  for (const entry of entries) {
    const fullPath = join(dir, entry.name);
    if (entry.isDirectory()) {
      files = files.concat(walkDir(fullPath));
    } else if (entry.isFile()) {
      const ext = entry.name.slice(entry.name.lastIndexOf('.'));
      if (['.ts', '.tsx', '.css'].includes(ext)) {
        files.push(fullPath);
      }
    }
  }
  return files;
}

const allFiles = walkDir(srcDir);
const errors = [];

for (const file of allFiles) {
  const relPath = relative(frontendDir, file).replace(/\\/g, '/');
  const isTsx = file.endsWith('.tsx');
  const isInsideUi = relPath.startsWith('src/components/ui/');

  const content = readFileSync(file, 'utf8');
  const lines = content.split('\n');

  for (let i = 0; i < lines.length; i++) {
    const lineNum = i + 1;
    const line = lines[i];

    // Check (a): Tailwind colour classes
    const colorMatch = line.match(COLOR_REGEX);
    if (colorMatch) {
      errors.push(`${relPath}:${lineNum}: stray color class "${colorMatch[0]}" (use info-* scale or house palette instead)`);
    }

    // Check (b): native controls in .tsx files outside src/components/ui/
    if (isTsx && !isInsideUi) {
      const inputMatch = line.match(INPUT_REGEX);
      if (inputMatch) {
        errors.push(`${relPath}:${lineNum}: unauthorized raw native control "${inputMatch[0]}" outside components/ui (use SelectionCheckbox / TactileSwitch / the ui slider)`);
      }
    }
  }
}

// Check (c): raw colour literals
for (const hit of findColorLiterals(srcDir)) {
  errors.push(`Raw colour literal ${hit.literal} in ${hit.path}:${hit.line} — use a palette token (src/theme/palette.ts)`);
}

// Check (d): conflicting colour classes in conditional className expressions
for (const hit of findClassConflicts(srcDir)) {
  errors.push(
    `Conflicting colour classes ${hit.classes} (${hit.group}) in ${hit.file}:${hit.line} — pick one class per state in a single ternary`,
  );
}

if (errors.length > 0) {
  for (const err of errors) {
    console.error(err);
  }
  process.exit(1);
}

console.log('ui-guard: ok');
process.exit(0);
