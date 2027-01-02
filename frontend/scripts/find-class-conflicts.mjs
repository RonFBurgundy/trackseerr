// Scan .tsx files for conditional className expressions where two parts emit colour utilities
// for the same variant|property group (whose winner depends on Tailwind CSS emission order).
//   node scripts/find-class-conflicts.mjs [srcDir]
import { readdirSync, readFileSync } from 'node:fs';
import { dirname, join, relative, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const COLOR_REGEX =
  /^(bg|text|border(?:-[trblxy])?|from|via|to|ring|fill|stroke|outline|decoration|divide|placeholder|caret|accent)-(ink-[0-9a-f]{2}|c-[0-9a-f]{6}|amber(?:-\d+)?|white|black|neutral-\d+|red-\d+|emerald-\d+|green-\d+|status-[a-z]+|info-\d+|obsidian-[a-zA-Z]+|transparent|current|\[var\(--[a-z-]+\)\])(\/\d+)?$/;

function walkTsx(dir) {
  const files = [];
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const fullPath = join(dir, entry.name);
    if (entry.isDirectory()) {
      files.push(...walkTsx(fullPath));
    } else if (entry.isFile() && fullPath.endsWith('.tsx')) {
      files.push(fullPath);
    }
  }
  return files;
}

function groupsOf(text) {
  const groups = new Map();
  for (const raw of text.match(/[!A-Za-z0-9_\-\[\]\/.:%()#,]+/g) || []) {
    const parts = raw.split(':');
    const util = parts.pop().replace(/^!/, '');
    const variant = parts.join(':');
    const match = util.match(COLOR_REGEX);
    if (!match) continue;
    const key = `${variant}|${match[1]}`;
    if (!groups.has(key)) groups.set(key, new Set());
    groups.get(key).add(util);
  }
  return groups;
}

/**
 * Scan all .tsx files under `srcDir` for conditional `className={...}` expressions
 * that emit colour utilities for the same `variant|property` group across two or more parts.
 * @param {string} srcDir
 * @returns {Array<{ file: string, line: number, group: string, classes: string }>}
 */
export function findClassConflicts(srcDir) {
  const files = walkTsx(srcDir);
  const hits = [];
  const classNameRegex = /className=(\{`[\s\S]*?`\}|\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\})/g;

  for (const file of files) {
    const src = readFileSync(file, 'utf8');
    let match;
    while ((match = classNameRegex.exec(src))) {
      const expr = match[1];
      if (!expr.includes('?')) continue;

      const body = expr.slice(1, -1);
      const chunks = [];
      let staticText = '';

      if (body.startsWith('`')) {
        let i = 1;
        while (i < body.length - 1) {
          if (body[i] === '$' && body[i + 1] === '{') {
            let depth = 1;
            let j = i + 2;
            while (j < body.length && depth) {
              if (body[j] === '{') depth++;
              else if (body[j] === '}') depth--;
              j++;
            }
            chunks.push(body.slice(i + 2, j - 1));
            i = j;
          } else {
            staticText += body[i];
            i++;
          }
        }
      } else {
        chunks.push(body);
      }

      const sources = [groupsOf(staticText), ...chunks.map(groupsOf)];
      const found = new Map();
      const count = new Map();

      for (const groupMap of sources) {
        for (const [key, set] of groupMap) {
          count.set(key, (count.get(key) || 0) + 1);
          if (!found.has(key)) found.set(key, new Set());
          for (const util of set) found.get(key).add(util);
        }
      }

      for (const key of [...found.keys()]) {
        if ((count.get(key) || 0) < 2) found.delete(key);
      }

      const line = src.slice(0, match.index).split('\n').length;
      const relFile = relative(srcDir, file).replace(/\\/g, '/');

      for (const [group, classes] of found) {
        if (classes.size > 1) {
          hits.push({
            file: relFile,
            line,
            group,
            classes: [...classes].join(' '),
          });
        }
      }
    }
  }

  return hits;
}

const isMain =
  process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url);

if (isMain) {
  const defaultSrcDir = resolve(dirname(fileURLToPath(import.meta.url)), '..', 'src');
  const targetDir = process.argv[2] ? resolve(process.argv[2]) : defaultSrcDir;
  const hits = findClassConflicts(targetDir);
  for (const hit of hits) {
    console.log(`${hit.file}:${hit.line} ${hit.group} ${hit.classes}`);
  }
  process.exit(hits.length > 0 ? 1 : 0);
}
