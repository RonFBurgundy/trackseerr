// Runs the pure Spotify history parser against both export formats and a real ZIP. Usage: node scripts/test-spotify-parse.mjs
import assert from 'node:assert/strict';
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import ts from 'typescript';
import { zipSync, strToU8 } from 'fflate';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const outDir = path.join(root, 'node_modules', '.cache', 'spotify-parse-test');
mkdirSync(outDir, { recursive: true });
const src = readFileSync(path.join(root, 'src/lib/spotifyHistoryParse.ts'), 'utf8');
const js = ts.transpileModule(src, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText;
const target = path.join(outDir, 'spotifyHistoryParse.mjs');
writeFileSync(target, js);
const lib = await import(pathToFileURL(target).href);

const account = [
  { endTime: '2024-03-01 12:10', artistName: 'Alpha', trackName: 'Song One', msPlayed: 200000 },
  { endTime: '2024-03-01 12:12', artistName: 'Alpha', trackName: 'Skipped', msPlayed: 12000 },
  { endTime: '2024-03-01 12:20', artistName: '', trackName: 'No Artist', msPlayed: 200000 },
];
const extended = [
  { ts: '2024-03-02T10:00:00Z', ms_played: 180000, master_metadata_track_name: 'Song Two', master_metadata_album_artist_name: 'Beta', master_metadata_album_album_name: 'Album B' },
  { ts: '2024-03-02T11:00:00Z', ms_played: 900000, master_metadata_track_name: null, master_metadata_album_artist_name: null, episode_name: 'Ep' },
  { ts: '2024-03-02T11:05:00Z', ms_played: 29999, master_metadata_track_name: 'Short', master_metadata_album_artist_name: 'Beta' },
];
const asFile = (name, bytes) => new File([bytes], name);

// account format: end time minus ms played, UTC
let out = await lib.parseHistoryFile(asFile('StreamingHistory_music_0.json', JSON.stringify(account)));
assert.deepEqual(out.plays, [{ a: 'Alpha', t: 'Song One', l: null, p: '2024-03-01T12:06:40Z', ms: 200000 }]);
assert.equal(out.skippedShort, 1);
assert.equal(out.skippedOther, 1);

// extended format: podcasts and short plays skipped
out = await lib.parseHistoryFile(asFile('Streaming_History_Audio_2024.json', JSON.stringify(extended)));
assert.deepEqual(out.plays.map((p) => [p.a, p.t, p.l, p.p]), [['Beta', 'Song Two', 'Album B', '2024-03-02T09:57:00Z']]);
assert.equal(out.skippedShort, 1);
assert.equal(out.skippedOther, 1);

// zip: only history members are read; video, podcasts files and other files ignored
const zip = zipSync({
  'Spotify Extended Streaming History/Streaming_History_Audio_2024.json': strToU8(JSON.stringify(extended)),
  'Spotify Extended Streaming History/Streaming_History_Video_2024.json': strToU8(JSON.stringify(extended)),
  'Spotify Account Data/StreamingHistory_music_0.json': strToU8(JSON.stringify(account)),
  'Spotify Account Data/Playlist1.json': strToU8('{"not":"history"}'),
  'ReadMeFirst.pdf': strToU8('%PDF'),
});
const seen = [];
out = await lib.parseHistoryFile(asFile('my_spotify_data.zip', zip), (p) => seen.push(p.filesRead));
assert.equal(out.filesRead, 2);
assert.deepEqual(out.plays.map((p) => p.t).sort(), ['Song One', 'Song Two']);
assert.equal(seen.at(-1), 2);

// zip detected by magic bytes without the extension
out = await lib.parseHistoryFile(asFile('download', zip));
assert.equal(out.plays.length, 2);

// failures
await assert.rejects(lib.parseHistoryFile(asFile('x.json', 'nope')), /not valid JSON/);
await assert.rejects(lib.parseHistoryFile(asFile('x.json', '{"a":1}')), /does not look like/);
await assert.rejects(lib.parseHistoryFile(asFile('x.zip', zipSync({ 'a.txt': strToU8('hi') }))), /No Spotify streaming history/);

// helpers
assert.equal(lib.isHistoryMember('a/b/endsong_0.json'), true);
assert.equal(lib.isHistoryMember('Streaming_History_Video_1.json'), false);
assert.equal(lib.isHistoryMember('Playlist1.json'), false);

// parity with the server: huge ms, pre-2006, future, exponent strings and bad dates are dropped
const odd = [
  { endTime: '2024-03-01 12:10', artistName: 'A', trackName: 'TooLong', msPlayed: 86400001 },
  { endTime: '2005-03-01 12:10', artistName: 'A', trackName: 'Old', msPlayed: 200000 },
  { endTime: '2999-03-01 12:10', artistName: 'A', trackName: 'Future', msPlayed: 200000 },
  { endTime: '2024-03-01 12:10', artistName: 'A', trackName: 'Exp', msPlayed: '2e5' },
  { endTime: '+275760-09-13T00:00:00Z', artistName: 'A', trackName: 'Edge', msPlayed: 200000 },
  { endTime: 'garbage', artistName: 'A', trackName: 'Bad', msPlayed: 200000 },
  { endTime: '2024-03-01 12:10', artistName: 'A', trackName: 'Text', msPlayed: '200000' },
];
out = await lib.parseHistoryFile(asFile('StreamingHistory_music_1.json', JSON.stringify(odd)));
assert.deepEqual(out.plays.map((p) => p.t), ['Text']);

// batching stays under the byte and row limits
const many = Array.from({ length: 12000 }, (_, i) => ({ a: 'Artist ' + i, t: 'Title '.repeat(20) + i, l: 'Album', p: '2024-03-01T12:06:40Z', ms: 200000 }));
const batches = lib.batchPlays(many);
assert.equal(batches.flat().length, 12000);
for (const b of batches) {
  assert.ok(b.length <= 5000);
  assert.ok(new Blob([JSON.stringify({ plays: b })]).size < 800 * 1024);
}
console.log(`spotifyHistoryParse: all checks passed (${batches.length} batches for 12000 plays)`);
