// The R2 bucket's CORS policy (r2/cors.json): pages on topotrout.com, www.topotrout.com and dev.topotrout.com (the development copy)
// may read the archives with byte ranges, and no other site may. The "Tiles CORS policy" workflow runs this before it sets the policy.
//   node --test r2/cors.test.mjs (outside test/, so changing it doesn't start a tiles build)
import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';

const read = f => readFileSync(new URL(`../${f}`, import.meta.url), 'utf8');
const policy = JSON.parse(read('r2/cors.json'));

test('topotrout.com, www and dev.topotrout.com may read the archives with byte ranges', () => {
  assert.equal(policy.rules.length, 1);
  const [r] = policy.rules;
  assert.deepEqual([...r.allowed.origins].sort(), ['https://dev.topotrout.com', 'https://topotrout.com', 'https://www.topotrout.com']);
  assert.deepEqual(r.allowed.methods, ['GET', 'HEAD']);
  assert.deepEqual(r.allowed.headers, ['Range']);
  // the page's reader checks these on every range it reads
  for (const h of ['Content-Range', 'Content-Length', 'Content-Encoding', 'Accept-Ranges', 'ETag']) assert.ok(r.exposeHeaders.includes(h), h);
  assert.ok(r.maxAgeSeconds > 0);
});

test('every origin is https on topotrout.com: no wildcard, no other site', () => {
  for (const o of policy.rules.flatMap(r => r.allowed.origins)) assert.match(o, /^https:\/\/([a-z0-9-]+\.)?topotrout\.com$/);
});

test('both workflows set the policy from this file, and the CORS workflow checks from both sites', () => {
  const cors = read('.github/workflows/cors.yml'), tiles = read('.github/workflows/tiles.yml');
  for (const wf of [cors, tiles]) assert.match(wf, /wrangler r2 bucket cors set "\$BUCKET" --file r2\/cors\.json --force/);
  assert.match(cors, /paths: \['r2\/\*\*'/);
  assert.match(cors, /for from in https:\/\/topotrout\.com\/ https:\/\/dev\.topotrout\.com\/; do/);
  assert.match(cors, /node build\/check\.mjs https:\/\/tiles\.topotrout\.com\/ --from "\$from"/);
});
