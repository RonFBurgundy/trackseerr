// Prints what the browser parser makes of a YouTube Music Takeout file, to compare with the server parser.
// Usage: node scripts/check-ytmusic-parse.mjs <path to watch-history.json or the Takeout ZIP>
import { mkdirSync, readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { buildSync } from 'esbuild';

const file = process.argv[2];
if (!file) {
  console.error('Usage: node scripts/check-ytmusic-parse.mjs <watch-history.json or ZIP>');
  process.exit(2);
}
const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const outDir = path.join(root, 'node_modules', '.cache', 'ytmusic-parse-check');
mkdirSync(outDir, { recursive: true });
const target = path.join(outDir, 'spotifyHistoryParse.mjs');
buildSync({ entryPoints: [path.join(root, 'src/lib/spotifyHistoryParse.ts')], outfile: target, bundle: true, packages: 'external', format: 'esm', logLevel: 'error' });
const lib = await import(pathToFileURL(target).href);

const parsed = await lib.parseHistoryFile(new File([readFileSync(file)], path.basename(file)));
console.log(`service: ${parsed.service}`);
console.log(`plays: ${parsed.plays.length}`);
console.log(`rows seen: ${parsed.rowsSeen}, skipped: ${parsed.skippedOther}`);
for (const play of parsed.plays.slice(0, 20)) console.log(`${play.a}\t${play.t}`);
