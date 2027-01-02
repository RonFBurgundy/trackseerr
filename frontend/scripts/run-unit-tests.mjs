import { execFileSync, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

function findFiles(dir, suffix) {
  const results = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const fullPath = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      results.push(...findFiles(fullPath, suffix));
    } else if (entry.isFile() && entry.name.endsWith(suffix)) {
      results.push(fullPath);
    }
  }
  return results;
}

const testFiles = findFiles('src', '.test.ts');
if (testFiles.length === 0) {
  console.error('No *.test.ts files found under src/');
  process.exit(1);
}

const outDir = path.join(os.tmpdir(), `trackseerr-unit-${process.pid}`);
const tscBin = path.join('node_modules', '.bin', 'tsc');

try {
  execFileSync(
    tscBin,
    [
      '--module',
      'commonjs',
      '--moduleResolution',
      'node',
      '--target',
      'es2022',
      '--esModuleInterop',
      '--strict',
      '--skipLibCheck',
      '--types',
      'node',
      '--rootDir',
      'src',
      '--outDir',
      outDir,
      ...testFiles,
    ],
    { stdio: 'inherit' },
  );

  const compiledTests = findFiles(outDir, '.test.js');
  const result = spawnSync(process.execPath, ['--test', ...compiledTests], {
    stdio: 'inherit',
  });
  process.exitCode = result.status ?? 1;
} finally {
  fs.rmSync(outDir, { recursive: true, force: true });
}
