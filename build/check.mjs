// After each deploy, reads the published archives the way the app will: in a real browser, with byte ranges. For every archive in
// tiles.json it fetches the 127-byte header, the metadata, the root directory, the last 64 bytes of the file and the tile at Big South
// trailhead on the Cache la Poudre, all with the browser's own fetch, and decodes them here. Fails if a range comes back wrong (not 206,
// compressed, or the wrong length), an archive won't read, its layers differ from tiles.json, or the streams tile there has no stream.
//
// With --from, the reads are made from a page on that origin instead of the site's own index.html, so a site on another host (the R2
// copy on tiles.topotrout.com, read by topotrout.com) is checked through its CORS policy too.
//
//   node build/check.mjs [site] [--built <ISO time to wait for>] [--from <origin>] [--report report.json]
import {chromium} from 'playwright';
import {writeFileSync, appendFileSync, realpathSync} from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {Archive, decodeTile, tileAt, distance, covers, HEADER_BYTES} from './pmtiles-read.mjs';
import {SITE} from './tiles.mjs';

export const SPOT = {name: 'Big South trailhead', lat: 40.62808, lon: -105.80445};
// the zoom read per archive (the app's inspector reads the same), the layers to measure distance to, the layer to test for cover;
// need: fail without a feature this close (meters)
export const AT = {
  streams: {z: 14, near: ['flowlines'], need: 300},
  temps: {z: 13, near: ['temps']},
  trails: {z: 14, near: ['usfs', 'nps', 'tnm', 'mvum']},
  land: {z: 13, cover: ['sma']},
  fedland: {z: 13, cover: ['fedland']},
  cpw: {z: 13, near: ['regs_streams', 'regs_ends'], cover: ['cutthroat', 'native', 'cpw_land', 'regs_lakes', 'regs_properties']},
  wildlife: {z: 12, cover: ['wildlife']}
};
const NAMES = ['gnis_name', 'trail_name', 'TRLNAME', 'name', 'PropName', 'Unit_Nm', 'ADMIN_AGENCY_CODE', 'LOC_ID', 's1_93_11', 'lid'];

export async function check({site = SITE, built, from, browser, log = console.log, waitMs = 5 * 60e3}) {
  const page = await browser.newPage(), sent = [];
  page.on('request', r => { if (/\.pmtiles$/.test(r.url())) r.allHeaders().then(h => sent.push(h)).catch(() => {}); });
  const res = {site, from: from || null, spot: SPOT, browser: browser.version(), archives: {}, failures: [], warnings: []};
  const fail = (m) => { res.failures.push(m); log(`FAIL ${m}`); }, warn = m => { res.warnings.push(m); log(`warn ${m}`); };
  await page.goto(from ? new URL(from).href : new URL('index.html', site).href, {waitUntil: 'domcontentloaded'});

  // tiles.json, waiting for this build's if asked
  let m = null;
  for (const t0 = Date.now(); ;) {
    m = await page.evaluate(async u => { try { const r = await fetch(u, {cache: 'no-store'}); return r.ok ? r.json() : null; } catch { return null; } }, new URL(`tiles.json?check=${Date.now()}`, site).href);
    if (m && (!built || m.built === built)) break;
    if (Date.now() - t0 > waitMs) { fail(`tiles.json ${m ? `is from ${m.built}, not ${built}` : 'did not load'}`); return res; }
    await new Promise(r => setTimeout(r, 15000));
  }
  res.built = m.built;

  // a byte range read by the browser; the checks the app's PMTiles reader depends on
  async function range(url, offset, length, total) {
    const r = await page.evaluate(async ([u, a, n]) => {
      try {
        const resp = await fetch(u, {headers: {Range: `bytes=${a}-${a + n - 1}`}, cache: 'no-store'});
        const b = new Uint8Array(await resp.arrayBuffer());
        let s = '';
        for (let i = 0; i < b.length; i += 0x8000) s += String.fromCharCode.apply(null, b.subarray(i, i + 0x8000));
        return {status: resp.status, encoding: resp.headers.get('content-encoding'), contentRange: resp.headers.get('content-range'), b64: btoa(s)};
      } catch (e) { return {error: String(e.message || e)}; }
    }, [url, offset, length]);
    if (r.error) throw new Error(`range ${offset}+${length}: the browser could not read it (${r.error})`);
    const bytes = new Uint8Array(Buffer.from(r.b64, 'base64'));
    const want = `bytes ${offset}-${offset + length - 1}/${total}`;
    if (r.status !== 206) throw new Error(`range ${offset}+${length}: HTTP ${r.status}, not 206`);
    if (r.encoding && r.encoding !== 'identity') throw new Error(`range ${offset}+${length}: came back ${r.encoding}-encoded`);
    if (bytes.length !== length) throw new Error(`range ${offset}+${length}: ${bytes.length} bytes came back`);
    if (r.contentRange !== want) throw new Error(`range ${offset}+${length}: Content-Range "${r.contentRange}", not "${want}"`);
    return bytes;
  }

  for (const [name, a] of Object.entries(m.archives)) {
    const R = res.archives[name] = {file: a.file, bytes: a.bytes, ranges: 0};
    const url = new URL(a.file, site).href, at = AT[name] || {z: a.maxzoom};
    try {
      const ar = new Archive(async (o, n) => { R.ranges++; return range(url, o, n, a.bytes); });
      const h = await ar.header();
      R.zooms = `${h.minZoom}–${h.maxZoom}`;
      if (h.minZoom !== a.minzoom || h.maxZoom !== a.maxzoom) fail(`${name}: header zooms ${R.zooms}, tiles.json says ${a.minzoom}–${a.maxzoom}`);
      const meta = await ar.metadata(), ids = (meta.vector_layers || []).map(l => l.id).sort(), want = Object.keys(a.layers).sort();
      if (ids.join() !== want.join()) fail(`${name}: archive layers ${ids.join(', ')}; tiles.json lists ${want.join(', ')}`);
      await range(url, a.bytes - 64, 64, a.bytes);
      R.ranges++;
      const z = Math.min(Math.max(at.z, h.minZoom), h.maxZoom), t = tileAt(SPOT.lon, SPOT.lat, z);  // x and y don't depend on the extent
      const raw = await ar.tile(z, t.x, t.y);
      R.tile = `${z}/${t.x}/${t.y}`;
      if (!raw) { (at.need ? fail : warn)(`${name}: no tile ${R.tile} at ${SPOT.name}`); continue; }
      R.tileKB = +(raw.length / 1024).toFixed(1);
      const layers = decodeTile(raw), label = f => (k => (k ? String(f.properties[k]) : 'unnamed'))(NAMES.find(k => f.properties[k] != null));
      R.layers = Object.fromEntries(Object.entries(layers).map(([k, L]) => [k, L.features.length]));
      R.spot = [];
      for (const id of at.near || []) {
        const L = layers[id];
        if (!L) continue;
        const p = tileAt(SPOT.lon, SPOT.lat, z, L.extent);
        let best = null;
        for (const f of L.features) { const d = distance(f, p.px, p.py) * p.metersPerUnit; if (!best || d < best.d) best = {d, f}; }
        if (best) R.spot.push(`nearest ${id} ${Math.round(best.d)} m (${label(best.f)})`);
        if (at.need && (!best || best.d > at.need)) fail(`${name}: no ${id} within ${at.need} m of ${SPOT.name} in tile ${R.tile}`);
      }
      for (const id of at.need ? at.near.filter(i => !layers[i]) : []) fail(`${name}: tile ${R.tile} has no ${id} layer`);
      for (const id of at.cover || []) {
        const L = layers[id];
        if (!L) continue;
        const p = tileAt(SPOT.lon, SPOT.lat, z, L.extent), hit = L.features.filter(f => covers(f, p.px, p.py));
        if (hit.length) R.spot.push(`inside ${id} (${hit.map(label).join(', ')})`);
      }
      if (name === 'land' && !R.spot.some(s => s.startsWith('inside sma'))) warn(`land: no land status under ${SPOT.name}, which is national forest`);
      // the app names federal land from this archive, so what it says at a known spot is part of the check
      if (name === 'fedland') for (const n of ['Comanche Peak Wilderness', 'Roosevelt National Forest']) if (!R.spot.some(s => s.replace(/  +/g, ' ').includes(n))) fail(`fedland: ${n} is not at ${SPOT.name}`);
    } catch (e) { fail(`${name}: ${e.message}`); }
  }
  for (const n of ['streams', 'temps', 'trails', 'land', 'fedland', 'cpw', 'wildlife', 'roads']) if (!m.archives[n]) warn(`${n}: not in tiles.json (${(m.status && m.status[n] && m.status[n].why) || 'no reason given'})`);
  res.acceptEncoding = [...new Set(sent.filter(h => h.range).map(h => h['accept-encoding'] || '(none)'))];
  await page.close();
  return res;
}

if (process.argv[1] && fileURLToPath(import.meta.url) === realpathSync(path.resolve(process.argv[1]))) {
  const arg = k => { const i = process.argv.indexOf(k); return i > 0 ? process.argv[i + 1] : undefined; };
  const site = process.argv[2] && !process.argv[2].startsWith('--') ? process.argv[2] : SITE;
  let browser;
  try { browser = await chromium.launch({channel: 'chrome'}); } catch { browser = await chromium.launch(); }
  const res = await check({site, built: arg('--built'), from: arg('--from'), browser});
  await browser.close();
  console.log(JSON.stringify(res, null, 1));
  if (arg('--report')) writeFileSync(arg('--report'), JSON.stringify(res, null, 1));
  if (process.env.GITHUB_STEP_SUMMARY) {
    const row = ([n, a]) => `| ${n} | ${a.zooms || ''} | ${a.ranges} | ${a.tile || ''} | ${a.tileKB ?? ''} | ${Object.entries(a.layers || {}).map(([k, v]) => `${k} ${v}`).join(', ')} | ${(a.spot || []).join('; ')} |`;
    appendFileSync(process.env.GITHUB_STEP_SUMMARY, `### ${res.site}${res.from ? `, read from a page on ${res.from}` : ''}: read back in ${res.browser}, tiles built ${res.built || '?'}\n\nAt ${SPOT.name} (${SPOT.lat}, ${SPOT.lon}). ` +
      `Accept-Encoding sent with ranges: ${res.acceptEncoding.join('; ') || '?'}\n\n| Archive | Zooms | Ranges read | Tile | KB | Features in the tile | At the spot |\n|---|---|---|---|---|---|---|\n` +
      Object.entries(res.archives).map(row).join('\n') + `\n\n${res.failures.map(f => `- ❌ ${f}`).join('\n')}\n${res.warnings.map(f => `- ⚠️ ${f}`).join('\n')}\n`);
  }
  if (process.env.GITHUB_ACTIONS === 'true') for (const f of res.failures) console.log(`::error title=Tiles check::${f}`);
  if (res.failures.length) process.exitCode = 1;
}
