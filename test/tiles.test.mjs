// Offline tests of the tiles build: stand-in ArcGIS services and tiles site (test/fixtures.mjs), the real tippecanoe (TIPPECANOE, or on
// the PATH), and every archive read back with build/pmtiles-read.mjs. The browser check (build/check.mjs) runs against a local server
// too when Playwright and a Chromium are installed.
//   TIPPECANOE=/path/to/tippecanoe node --test test/tiles.test.mjs
import {test, before, after} from 'node:test';
import assert from 'node:assert/strict';
import {mkdtempSync, readFileSync, existsSync, readdirSync, statSync, rmSync, writeFileSync} from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import http from 'node:http';
import zlib from 'node:zlib';
import {execFileSync} from 'node:child_process';
import {run, ringsToPolygons, squareMeters, trailProps, ARCHIVES, WILD} from '../build/tiles.mjs';
import {Archive, fileReader, decodeTile, tileAt, distance, covers, zxyToTileId, tileIdToZxy} from '../build/pmtiles-read.mjs';
import {layers, usgsTrail, mvumRoad, arcgis, site, both, SPOT} from './fixtures.mjs';

const TC = process.env.TIPPECANOE || 'tippecanoe';
const BASE = 'https://tiles.test/reel-estate-tiles/';
const NO_DEER = "ACTIVITYCO IS NULL OR ACTIVITYCO NOT LIKE 'MD%'";
const tmp = mkdtempSync(path.join(os.tmpdir(), 'tiles-test-'));
const dir = n => path.join(tmp, n);
const quiet = () => {};
const DAY = (d, h = 11) => Date.UTC(2026, 11, d, h, 17);
const build = (name, o) => run({out: dir(name), site: BASE, tippecanoe: TC, log: quiet, retryMs: 1, busyMs: 1, quiet: true, ...o});
const open = (where, m, name) => new Archive(fileReader(path.join(where, m.archives[name].file)));
async function tileAtSpot(ar, z, ll = SPOT) {
  const t = tileAt(ll[0], ll[1], z), raw = await ar.tile(z, t.x, t.y);
  return raw ? decodeTile(raw) : null;
}
const near = (L, z, ll = SPOT) => L.features.map(f => ({f, m: distance(f, ...pt(z, L.extent, ll)) * tileAt(ll[0], ll[1], z, L.extent).metersPerUnit})).sort((a, b) => a.m - b.m);
const pt = (z, extent, ll = SPOT) => { const t = tileAt(ll[0], ll[1], z, extent); return [t.px, t.py]; };

let m1, svc1;
before(async () => {
  svc1 = arcgis(layers());
  m1 = await build('one', {fetchFn: both(BASE, svc1, site(BASE, null)), now: DAY(7)});
});
after(() => rmSync(tmp, {recursive: true, force: true}));

test('tile ids follow the PMTiles Hilbert order', () => {
  assert.deepEqual([[0, 0, 0], [1, 0, 0], [1, 0, 1], [1, 1, 1], [1, 1, 0], [2, 0, 0]].map(a => zxyToTileId(...a)), [0, 1, 2, 3, 4, 5]);
  for (const z of [3, 9, 14, 20]) for (let i = 0; i < 50; i++) {
    const n = 2 ** z, x = Math.floor(Math.random() * n), y = Math.floor(Math.random() * n);
    assert.deepEqual(tileIdToZxy(zxyToTileId(z, x, y)), [z, x, y]);
  }
});

test('first build: eight dated archives, tiles.json and the page', () => {
  assert.deepEqual(Object.keys(m1.archives), ['streams', 'temps', 'trails', 'land', 'fedland', 'cpw', 'wildlife', 'roads']);
  assert.equal(m1.built, '2026-12-07T11:17:00.000Z');
  const files = readdirSync(dir('one')).sort();
  assert.deepEqual(files, ['.nojekyll', 'cpw-20261207-1117.pmtiles', 'fedland-20261207-1117.pmtiles', 'index.html', 'land-20261207-1117.pmtiles', 'roads-20261207-1117.pmtiles', 'streams-20261207-1117.pmtiles',
    'temps-20261207-1117.pmtiles', 'tiles.json', 'trails-20261207-1117.pmtiles', 'wildlife-20261207-1117.pmtiles']);
  assert.deepEqual(JSON.parse(readFileSync(dir('one') + '/tiles.json', 'utf8')), m1);
  const zooms = {streams: [9, 14], temps: [8, 13], trails: [9, 14], land: [5, 13], fedland: [13, 13], cpw: [6, 14], wildlife: [5, 12], roads: [7, 14]};
  for (const [n, a] of Object.entries(m1.archives)) {
    assert.equal(m1.status[n].state, 'built', n);
    assert.equal(a.bytes, statSync(path.join(dir('one'), a.file)).size, n);
    assert.deepEqual([a.minzoom, a.maxzoom], zooms[n], n);
    assert.ok(a.bounds[0] > -109.2 && a.bounds[2] < -101.9 && a.bounds[1] > 36.9 && a.bounds[3] < 41.1, `${n} bounds ${a.bounds}`);
    assert.equal(a.built, m1.built);
    assert.ok(!('state' in a) && !('why' in a) && !('seconds' in a), n);
  }
  const count = Object.fromEntries(Object.entries(m1.archives).map(([n, a]) => [n, Object.fromEntries(Object.entries(a.layers).map(([k, v]) => [k, v.count]))]));
  assert.deepEqual(count, {streams: {flowlines: 5}, temps: {temps: 2}, trails: {usfs: 1, nps: 3, tnm: 19, mvum: 1}, land: {sma: 2}, fedland: {fedland: 6},
    cpw: {cutthroat: 1, native: 1, cpw_land: 1, regs_streams: 1, regs_lakes: 1, regs_properties: 1, regs_ends: 2}, wildlife: {wildlife: 33}, roads: {highways: 8, roads: 3}});
  assert.deepEqual(m1.archives.land.layers.sma.fields, ['ADMIN_AGENCY_CODE', 'ADMIN_UNIT_NAME']);
  assert.deepEqual(m1.archives.cpw.layers.cutthroat.fields, []);
  assert.deepEqual(m1.archives.cpw.layers.regs_streams.fields, ['REGULATION', 'WATERNAME']);
  assert.deepEqual(m1.archives.wildlife.layers.wildlife.fields, ['lid']);
  assert.equal(m1.archives.wildlife.layers.wildlife.parts, 33);
  assert.equal(m1.archives.wildlife.layers.wildlife.source, 'https://services5.arcgis.com/ttNGmDvKQA7oeDQ3/ArcGIS/rest/services/CPWSpeciesData/FeatureServer');
  assert.equal(m1.archives.wildlife.layers.wildlife.edited, '2026-11-30T00:00:00.000Z');
  assert.equal(m1.archives.streams.layers.flowlines.edited, undefined);
  assert.match(m1.archives.cpw.note, /product and property of Colorado Parks and Wildlife/);
  const html = readFileSync(dir('one') + '/index.html', 'utf8');
  for (const a of Object.values(m1.archives)) assert.ok(html.includes(`href="${a.file}"`), a.file);
  assert.match(html, /neither legal documents nor land surveys/);
  assert.match(html, /Protected Areas Database of the United States \(PAD-US\) 4\.1: U\.S\. Geological Survey data release, https:\/\/doi\.org\/10\.5066\/P96WBCHS/);
  assert.deepEqual(m1.archives.fedland.layers.fedland.fields, ['Des_Tp', 'FeatClass', 'Mang_Name', 'Unit_Nm']);
  assert.doesNotMatch(html, /Not available this week/);
});

test('roads: route shields, names and Forest Service numbers, segments joined, nothing to label left out', async () => {
  const R = m1.archives.roads.layers;
  // highways: I-25's two segments and CO 14's three become one line each, so 8 segments make 5 lines; the unnamed local road is left out
  assert.deepEqual([R.highways.count, R.highways.lines, R.roads.count, R.roads.lines, R.roads.skipped, R.highways.skipped], [8, 5, 3, 3, 1, undefined]);
  assert.deepEqual(R.highways.fields, ['k', 'n', 'ref']);
  assert.deepEqual(R.roads.fields, ['fs', 'n']);
  assert.equal(R.highways.parts, 3);
  assert.equal(R.highways.source, 'https://carto.nationalmap.gov/arcgis/rest/services/transportation/MapServer');
  const ar = open(dir('one'), m1, 'roads');
  // CO 14 past the spot is one line, its three segments joined in order
  const hw = (await tileAtSpot(ar, 13)).highways;
  const co14 = hw.features.filter(f => f.properties.ref === '14');
  assert.equal(co14.length, 1);
  assert.deepEqual({...co14[0].properties}, {k: 'st', ref: '14', n: 'Poudre Canyon Hwy'});
  assert.deepEqual({...hw.features.find(f => f.properties.n === 'Long Draw Rd').properties}, {n: 'Long Draw Rd'});
  // local and 4WD roads only from zoom 12: an all-capitals name in title case and a Forest Service number, no unnamed road
  assert.ok(!('roads' in (await tileAtSpot(ar, 11))));
  const loc = (await tileAtSpot(ar, 12)).roads;
  assert.deepEqual(loc.features.map(f => ({...f.properties})).sort((a, b) => JSON.stringify(a).localeCompare(JSON.stringify(b))), [{fs: '156'}, {n: 'Rabbit Gulch'}]);
  // the interstate is one line with its shield and no name; the business route has a name and no shield; US 287 is a shield only
  const i25 = (await tileAtSpot(ar, 9, [-104.99, 40.55])).highways.features.filter(f => f.properties.ref === '25');
  assert.deepEqual(i25.map(f => ({...f.properties})), [{k: 'i', ref: '25'}]);
  const bus = (await tileAtSpot(ar, 12, [-104.80, 39.92])).highways.features;
  assert.deepEqual(bus.map(f => ({...f.properties})), [{n: 'Business 25'}]);
  const us = (await tileAtSpot(ar, 9, [-105.08, 40.57])).highways.features.filter(f => f.properties.ref === '287');
  assert.deepEqual(us.map(f => ({...f.properties})), [{k: 'us', ref: '287'}]);
  // state routes and unnumbered roads from zoom 9
  const z8 = (await tileAtSpot(ar, 8)) || {};
  assert.ok(!(z8.highways && z8.highways.features.some(f => f.properties.ref === '14')));
});

test('streams: every flowline, small unnamed ones from zoom 13, listed cell by cell', async () => {
  const ar = open(dir('one'), m1, 'streams'), meta = await ar.metadata();
  assert.equal(meta.name, 'Reel Estate: Streams');
  assert.equal(meta.attribution, 'USGS NHDPlus High Resolution');
  const z14 = (await tileAtSpot(ar, 14)).flowlines, best = near(z14, 14)[0];
  assert.equal(best.f.properties.gnis_name, 'Cache la Poudre River');
  assert.ok(best.m < 60, `${best.m} m`);
  assert.deepEqual(Object.keys(best.f.properties).sort(), ['fcode', 'gnis_name', 'qama', 'slope', 'streamorde']);
  assert.equal(best.f.properties.qama, 120.5);
  const small = L => L.features.filter(f => f.properties.streamorde === 1).length;
  assert.equal(small(z14), 1);
  assert.equal(small((await tileAtSpot(ar, 13)).flowlines), 1);
  const z12 = (await tileAtSpot(ar, 12)).flowlines;
  assert.equal(small(z12), 0);
  assert.ok(z12.features.some(f => f.properties.gnis_name === 'Cache la Poudre River'));
  assert.equal((await tileAtSpot(ar, 9)).flowlines.features.filter(f => f.properties.streamorde === 1).length, 0);
  const listed = svc1.log.filter(r => r.key === 'flowlines' && r.idsOnly);
  assert.equal(listed.length, 135);
  assert.equal(await ar.tile(15, 0, 0), null);
});

test('temperatures: only modeled segments', async () => {
  assert.ok(svc1.log.some(r => r.key === 'temps' && r.idsOnly && r.where === 's1_93_11 > -50'));
  const L = (await tileAtSpot(open(dir('one'), m1, 'temps'), 13)).temps;
  assert.equal(near(L, 13)[0].f.properties.s1_93_11, 11.8);
});

test('trails: four layers with the fields the app reads', async () => {
  const t = await tileAtSpot(open(dir('one'), m1, 'trails'), 14);
  // the spot has a second copy of the Forest Service trail, one of a Park Service trail and two snow routes in the sources, all left out
  assert.deepEqual(Object.keys(t).sort(), ['mvum', 'usfs']);
  assert.deepEqual(t.usfs.features.map(f => f.properties.trail_name), ['BIG SOUTH']);
  assert.equal(near(t.usfs, 14)[0].f.properties.trail_name, 'BIG SOUTH');
  const road = t.mvum.features[0].properties;
  assert.equal(road.operationalmaintlevel, '3 - SUITABLE FOR PASSENGER CARS');
  assert.equal(road.passengervehicle_datesopen, '07/01-11/30');
  assert.ok(!('atv' in road), 'empty fields are left out');
  const tnm = svc1.log.find(r => r.key === 'tnm' && r.ids);
  assert.equal(tnm.outFields, 'name,trailnumber');
  assert.deepEqual(m1.archives.trails.layers.tnm.fields, ['name', 'trailnumber']);
});

test('forest roads: the old copy of a district is left out, and the fields for the class and the card are in', async () => {
  const asked = svc1.log.filter(r => r.key === 'mvum' && r.idsOnly);
  assert.ok(asked.length && asked.every(r => r.where === "securityid IS NULL OR securityid <> 'clrd'"), JSON.stringify(asked.map(r => r.where)));
  // three records of Long Draw Road lie here; only the current one is in the tile
  const roads = (await tileAtSpot(open(dir('one'), m1, 'trails'), 14)).mvum.features.map(f => f.properties);
  assert.deepEqual(roads.map(p => [p.id, p.securityid, p.passengervehicle_datesopen]), [['156.0', '0210', '07/01-11/30']]);
  assert.deepEqual([roads[0].sbs_symbol_name, roads[0].districtname, roads[0].forestname],
    ['Gravel Road, Suitable for Passenger Car', 'Canyon Lakes Ranger District', 'Arapaho and Roosevelt National Forests']);
  assert.equal(m1.archives.trails.layers.mvum.twice, undefined, 'nothing to warn about');
});

test('forest roads: a road drawn over itself with different dates is a warning, and the build goes on', async () => {
  const at = (x, y) => [SPOT[0] + x / 1000, SPOT[1] + y / 1000], data = layers();
  const add = (coords, p) => data.mvum.push({id: 100 + data.mvum.length, props: mvumRoad(p), geometry: {type: 'LineString', coordinates: coords}});
  const winter = {passengervehicle_datesopen: '12/01-06/15'};
  // an old copy under another mark, drawn the other way round and a few meters off: road 300
  add([at(20, 0), at(30, 0)], {id: '300.0', securityid: '0210'});
  add([at(30, 0.05), at(20, 0.05)], {id: '300.0', securityid: 'old', ...winter});
  // no warning: a copy with the same dates (301), stretches that only meet (302), another district's road of the same number (303),
  // one with no number, and a 30 m end lying on the longer stretch it finishes (304)
  add([at(20, 25), at(30, 25)], {id: '304'}); add([at(30, 25), at(29.65, 25)], {id: '304', ...winter});
  add([at(20, 5), at(30, 5)], {id: '301'}); add([at(20, 5), at(30, 5)], {id: '301'});
  add([at(20, 10), at(30, 10)], {id: '302'}); add([at(30, 10), at(40, 10)], {id: '302', ...winter});
  add([at(20, 15), at(30, 15)], {id: '303'}); add([at(20, 15), at(30, 15)], {id: '303', districtname: 'Sulphur Ranger District', ...winter});
  add([at(20, 20), at(30, 20)], {id: null}); add([at(20, 20), at(30, 20)], {id: null, ...winter});
  const lines = [], m = await build('twice', {fetchFn: both(BASE, arcgis(data), site(BASE, null)), now: DAY(7), only: ['trails'], log: l => lines.push(l)});
  assert.equal(m.status.trails.state, 'built');
  assert.equal(m.archives.trails.layers.mvum.twice, 1);
  const told = lines.filter(l => /WARNING/.test(l));
  assert.equal(told.length, 1);
  assert.match(told[0], /1 road drawn twice with different dates.*Arapaho and Roosevelt National Forests, Canyon Lakes Ranger District: 1 \(300\.0\)/);
});

test('trails: USGS names cleaned, whole values only', () => {
  const name = v => trailProps({name: v}).name;
  for (const v of [null, undefined, '', '  ', 'Unknown', 'UNKNOWN', 'Unnamed', ' no  name ', 'No Name']) assert.equal(name(v), undefined, String(v));
  for (const v of ['No Name Ridge', 'Unnamed Creek Trail', 'No Name Trail', 'BLM T6172A', '037A', '18 Road']) assert.equal(name(v), v);
  assert.equal(name('030'), '#030');
  assert.equal(name(' Poudre  River Trail '), 'Poudre River Trail');
  assert.deepEqual(trailProps({name: 'Unknown', trailnumber: ' 8390L ', bicycle: 'Y'}), {trailnumber: '8390L'});
  assert.deepEqual(trailProps({name: null, trailnumber: null}), {}, 'kept, to draw without a label');
});

test('trails: the short pieces USGS cuts a trail into are joined, and an unnamed trail is kept', async () => {
  const at = (x, y) => [SPOT[0] + x / 1000, SPOT[1] + y / 1000], data = layers();
  const add = (coords, p) => data.tnm.push({id: 100 + data.tnm.length, props: usgsTrail(p), geometry: {type: 'LineString', coordinates: coords}});
  // four pieces end to end, the third stored backwards, with lengths and uses of their own; then one of the same name that doesn't touch them
  [[0, 1], [1, 2], [3, 2], [3, 4]].forEach(([a, b], i) => add([at(a, 1), at(b, 1)], {name: 'Poudre River Trail', lengthmiles: i, bicycle: i % 2 ? 'Y' : 'N', sourceoriginator: 'Colorado Parks and Wildlife'}));
  add([at(0, 3), at(2, 3)], {name: 'Poudre River Trail'});
  // it meets a trail with another name, a numbered one and one without a name
  add([at(4, 1), at(4, 2)], {name: '030'});
  add([at(4, 1), at(4, 0)], {name: 'Unknown'});
  const m = await build('joined', {fetchFn: both(BASE, arcgis(data), site(BASE, null)), now: DAY(7), only: ['trails']}), L = m.archives.trails.layers.tnm;
  // the count stays the source's, so the next build's half-size check compares like with like
  assert.deepEqual([L.count, L.lines], [26, 23]);
  const t = (await tileAtSpot(open(dir('joined'), m, 'trails'), 12)).tnm;
  assert.deepEqual(t.features.map(f => ({...f.properties})).sort((a, b) => JSON.stringify(a).localeCompare(JSON.stringify(b))), [{name: '#030'}, {name: 'Poudre River Trail'}, {name: 'Poudre River Trail'}, {}]);
  const wide = f => { const x = f.parts.flat().map(p => p[0]); return Math.max(...x) - Math.min(...x); };
  const [long, short] = t.features.filter(f => f.properties.name === 'Poudre River Trail').map(wide).sort((a, b) => b - a);
  assert.ok(Math.abs(long / short - 2) < 0.05, `${long} and ${short}: four pieces of 1 against one of 2`);
});

test('trails: leaving out the second copies does not look like a source that shrank by half', async () => {
  // about the real sizes' ratio: 81,917 USGS trails in last week's archive, 60,435 with the filter
  const prev = path.join(dir('one'), 'tiles.json'), old = JSON.parse(readFileSync(prev, 'utf8'));
  old.archives.trails.layers.tnm.count = 26;
  const fetchFn = both(BASE, arcgis(layers()), async u => (/tiles\.json/.test(u) ? Response.json(old) : site(BASE, dir('one'))(u)));
  const m = await build('fewer', {fetchFn, now: DAY(14), only: ['trails']});
  assert.equal(m.status.trails.state, 'built');
  assert.equal(m.archives.trails.layers.tnm.count, 19);
});

test('land: the agency under the spot, holes respected, one feature per request', async () => {
  const ar = open(dir('one'), m1, 'land'), L = (await tileAtSpot(ar, 13)).sma, [px, py] = pt(13, L.extent);
  const hit = L.features.filter(f => covers(f, px, py));
  assert.equal(hit.length, 1);
  assert.deepEqual(hit[0].properties, {ADMIN_AGENCY_CODE: 'USFS', ADMIN_UNIT_NAME: 'Canyon Lakes Ranger District'});
  const hole = [-105.775, 40.65], H = (await tileAtSpot(ar, 13, hole)).sma, [hx, hy] = pt(13, H.extent, hole);
  assert.equal(H.features.filter(f => covers(f, hx, hy)).length, 0);
  const posts = svc1.log.filter(r => r.key === 'sma' && r.ids);
  assert.equal(posts.length, 2);
  assert.ok(posts.every(r => !r.ids.includes(',')));
});

// the records at a point, by name
const unitsAt = async (ar, ll) => {
  const t = await tileAtSpot(ar, 13, ll);
  if (!t) return [];
  const [x, y] = pt(13, t.fedland.extent, ll);
  return t.fedland.features.filter(f => covers(f, x, y)).map(f => f.properties.Unit_Nm).sort();
};
test('fedland: every overlapping unit, holes and islands respected, names as PAD-US writes them', async () => {
  const ar = open(dir('one'), m1, 'fedland'), WILDERNESS = 'Comanche Peak  Wilderness Area', FOREST = 'Roosevelt National Forest';
  assert.deepEqual(await unitsAt(ar, SPOT), [WILDERNESS, FOREST]);
  const at = await tileAtSpot(ar, 13), wild = at.fedland.features.find(f => f.properties.Des_Tp === 'WA');
  assert.deepEqual(wild.properties, {FeatClass: 'Designation', Mang_Name: 'USFS', Des_Tp: 'WA', Unit_Nm: WILDERNESS});
  assert.deepEqual(await unitsAt(ar, [-105.783, 40.6415]), [], 'the inholding, outside the wilderness');
  assert.deepEqual(await unitsAt(ar, [-105.775, 40.65]), [FOREST], 'the island of forest inside it');
  assert.deepEqual(await unitsAt(ar, [-106.07, 40.42]), [FOREST], 'its second part');
  assert.deepEqual(await unitsAt(ar, [-106.42, 39.215]), Array(2).fill('Leadville National Fish Hatchery'), 'both records');
  assert.deepEqual(await unitsAt(ar, [-107.14, 39.83]), ['Hack Lake Wilderness Study Area'], 'a tiny unit keeps its shape');
  assert.deepEqual(await unitsAt(ar, [-107.1405, 39.83]), [], 'just outside it');
  assert.deepEqual(await unitsAt(ar, [-104.5, 39.5]), [], 'nothing on the plains');
});
test('fedland: a tile wholly inside a unit still has it, and nothing is kept far past the state line', async () => {
  const ar = open(dir('one'), m1, 'fedland'), ll = [-105.90, 40.55], t = tileAt(...ll, 13);
  // the forest's own edges are more than a tile away on every side
  const lon = x => x / 2 ** 13 * 360 - 180;
  assert.ok(lon(t.x) > -105.95 && lon(t.x + 1) < -105.65);
  const L = (await tileAtSpot(ar, 13, ll)).fedland;
  assert.equal(L.features.length, 1);
  assert.deepEqual(L.features[0].parts.map(r => r.every(([x, y]) => x <= 0 || y <= 0 || x >= L.extent || y >= L.extent)), [true], 'its outline is the tile edge');
  assert.deepEqual(await unitsAt(ar, ll), ['Roosevelt National Forest']);
  assert.deepEqual(await unitsAt(ar, [-107.2, 41.0]), ['Rawlins Field Office']);
  assert.equal(await tileAtSpot(ar, 13, [-107.2, 41.4]), null);
});
test('fedland: many units crowded into one tile are all kept', async () => {
  const data = layers(), n = 400;
  data.fedland = Array.from({length: n}, (_, i) => {
    const a = i / n * Math.PI * 2, c = [SPOT[0] + Math.cos(a) * 0.002, SPOT[1] + Math.sin(a) * 0.002], ring = Array.from({length: 900}, (_, k) => [c[0] + Math.cos(-k / 450 * Math.PI) * 0.006, c[1] + Math.sin(-k / 450 * Math.PI) * (0.005 + (k % 2) * 0.0008)]);
    return {id: i + 1, props: {FeatClass: 'Fee', Mang_Name: 'USFS', Des_Tp: 'NF', Unit_Nm: `Forest ${i}`}, geometry: {type: 'Polygon', coordinates: [[...ring, ring[0]]]}};
  });
  const m = await build('crowded', {fetchFn: both(BASE, arcgis(data), site(BASE, null)), now: DAY(7), only: ['fedland']});
  const ar = open(dir('crowded'), m, 'fedland'), t = tileAt(...SPOT, 13);
  assert.ok((await ar.tile(13, t.x, t.y)).length > 500000, 'past the size a drawing tile is held to');
  assert.equal(new Set(await unitsAt(ar, SPOT)).size, n);
});
test('Esri rings: each hole goes in the smallest ring around it, and a shape with nothing left is none', () => {
  const sq = (x, y, r, hole) => { const a = [[x - r, y - r], [x - r, y + r], [x + r, y + r], [x + r, y - r], [x - r, y - r]]; return hole ? a.reverse() : a; };
  const g = ringsToPolygons([sq(0, 0, 1, true), sq(0, 0, 4, true), sq(20, 0, 5), sq(0, 0, 10), sq(0, 0, 2)]);
  const size = r => Math.abs(r[0][0] - r[2][0]);
  assert.deepEqual(g.coordinates.map(p => p.map(size)), [[4, 2], [10], [20, 8]]);
  assert.equal(ringsToPolygons([]), null);
  assert.equal(ringsToPolygons(undefined), null);
  assert.equal(ringsToPolygons([[[0, 0], [1, 1], [0, 0]]]), null);
});
test('fedland: a sliver with no area is counted and left out, but real land that goes missing fails the build', async () => {
  const data = layers(), rec = (id, geometry) => ({id, props: {FeatClass: 'Fee', Mang_Name: 'BLM', Des_Tp: 'PUB', Unit_Nm: 'Moab Field Office'}, geometry});
  const strip = (x, y, w, h) => ({type: 'Polygon', coordinates: [[[x, y], [x + w, y], [x + w, y + h], [x, y + h], [x, y]]]});
  // no shape at all; a hair 10 cm wide; a strip 20 m wide that only simplifying takes away
  data.fedland.push(rec(7, {type: 'Polygon', coordinates: [[]]}), rec(8, strip(-106.6, 39.0, 0.000001, 0.0005)), rec(9, strip(-106.7, 39.0, 0.0002, 0.002)));
  const svc = arcgis(data, {vanish: {fedland: [9]}});
  const m = await build('slivers', {fetchFn: both(BASE, svc, site(BASE, null)), now: DAY(7), only: ['fedland']}), L = m.archives.fedland.layers.fedland;
  assert.deepEqual([L.count, L.empty, L.slivers], [8, 1, 1]);
  assert.deepEqual(await unitsAt(open(dir('slivers'), m, 'fedland'), [-106.6999, 39.001]), ['Moab Field Office'], 'asked for again at full detail');
  assert.deepEqual(svc.log.filter(r => r.key === 'fedland' && r.ids && r.whole).map(r => r.ids), ['7,9']);
  // a Utah unit that only grazes the box: its land inside the box is what counts
  const sq = (e, n) => ({type: 'MultiPolygon', coordinates: [[[[-110, 38], [e, 38], [e, n], [-110, n], [-110, 38]]]]});
  assert.equal(squareMeters(sq(-109.1, 39)), 0);
  assert.equal(Math.round(squareMeters(sq(-109.09, 38.01)) / 1e4), 98);
  const wide = layers();
  wide.fedland.push(rec(7, strip(-110, 38, 0.900001, 0.01)));
  const w = await build('grazes', {fetchFn: both(BASE, arcgis(wide), site(BASE, null)), now: DAY(7), only: ['fedland']});
  assert.deepEqual([w.archives.fedland.layers.fedland.count, w.archives.fedland.layers.fedland.slivers], [7, 1]);
  // tippecanoe writing an archive without one of the records
  const tc = path.join(tmp, 'lossy.sh');
  writeFileSync(tc, `#!/bin/bash\nf="\${!#}"; f="\${f#fedland:}"; sed -i 1d "$f"; exec "${TC}" "$@"\n`, {mode: 0o755});
  await assert.rejects(build('lossy', {fetchFn: both(BASE, arcgis(layers()), site(BASE, null)), now: DAY(7), only: ['fedland'], tippecanoe: tc}), /records 1 are not in the finished archive/);
});
test('fedland: a busy service (429) is waited out, asked in small batches, and every record is counted', async () => {
  const lines = [], svc = arcgis(layers(), {busy: {fedland: 9}});
  const m = await build('busy', {fetchFn: both(BASE, svc, site(BASE, null)), now: DAY(7), only: ['fedland'], log: l => lines.push(l)});
  assert.equal(m.status.fedland.state, 'built');
  assert.equal(m.archives.fedland.layers.fedland.count, 6);
  assert.equal(lines.filter(l => /busy \(429\); waiting \d+ s$/.test(l)).length, 9);
  const asked = svc.log.filter(r => r.key === 'fedland' && r.ids).map(r => r.ids.split(',').length);
  assert.ok(asked.every(n => n <= 5), asked.join());
  // over a minute between tries when it is for real
  const waits = [], real = globalThis.setTimeout;
  globalThis.setTimeout = (fn, ms, ...a) => { waits.push(ms); return real(fn, ms >= 60000 && ms < 90000 ? 1 : ms, ...a); };
  try { await build('busy2', {fetchFn: both(BASE, arcgis(layers(), {busy: {fedland: 2}}), site(BASE, null)), now: DAY(7), only: ['fedland'], busyMs: undefined}); }
  finally { globalThis.setTimeout = real; }
  assert.equal(waits.filter(w => w >= 65000 && w < 82000).length, 2);
});
test('fedland: a short or failed download keeps the archive published last time, and a first build fails instead of publishing without it', async () => {
  const at = (name, opt, pub) => build(name, {fetchFn: both(BASE, arcgis(layers(), opt), site(BASE, pub ? dir('one') : null)), now: DAY(14), only: ['fedland'], busyTries: 3});
  for (const [name, opt, why] of [['always-busy', {busy: {fedland: 1e6}}, /429/], ['down', {fail: {fedland: 500}}, /HTTP 500/], ['miscount', {short: {fedland: 1}}, /the source counts 7 records and listed 6/], ['cut', {cut: {fedland: true}}, /0 of 1 records came back/]]) {
    const m = await at(`fed-${name}`, opt, true);
    assert.equal(m.status.fedland.state, 'kept', name);
    assert.match(m.status.fedland.why, why);
    assert.deepEqual(m.archives.fedland, m1.archives.fedland);
    assert.ok(readFileSync(path.join(dir(`fed-${name}`), m.archives.fedland.file)).equals(readFileSync(path.join(dir('one'), m1.archives.fedland.file))), name);
    await assert.rejects(at(`first-${name}`, opt, false), e => /^nothing published: fedland could not be built or kept/.test(e.message) && why.test(e.message), name);
    assert.ok(!existsSync(dir(`first-${name}`) + '/tiles.json'), name);
  }
  // the build's first hour is the longest it waits, and another archive's rebuild never drops a published fedland it couldn't copy
  const lines = [], late = await build('fed-late', {fetchFn: both(BASE, arcgis(layers(), {busy: {fedland: 1e6}}), site(BASE, dir('one'))), now: DAY(14), only: ['fedland'], busyFor: -1, log: l => lines.push(l)});
  assert.equal(late.status.fedland.state, 'kept');
  assert.equal(lines.filter(l => /busy \(429\); waiting/.test(l)).length, 0);
  const noCopy = async u => (/fedland-/.test(u) ? new Response('gone', {status: 404}) : site(BASE, dir('one'))(u));
  await assert.rejects(build('fed-lost', {fetchFn: both(BASE, arcgis(layers()), noCopy), now: DAY(14), only: ['land']}), /nothing published: fedland could not be built or kept \(not rebuilt this run; the published copy did not download/);
});

test('cpw: habitat and regulations from zoom 7, ArcGIS fields cleaned out', async () => {
  const ar = open(dir('one'), m1, 'cpw');
  const z6 = await tileAtSpot(ar, 6);
  assert.deepEqual(Object.keys(z6), ['cpw_land']);
  assert.equal(z6.cpw_land.features[0].properties.PropName, 'Watson Lake SWA');
  const z14 = await tileAtSpot(ar, 14), [px, py] = pt(14, z14.cutthroat.extent);
  assert.ok(z14.cutthroat.features.some(f => covers(f, px, py)));
  assert.deepEqual(z14.cutthroat.features[0].properties, {});
  assert.deepEqual(Object.keys(z14.regs_streams.features[0].properties).sort(), ['REGULATION', 'WATERNAME']);
  assert.equal(z14.regs_ends.features[0].type, 1);
  assert.deepEqual(m1.archives.cpw.layers.regs_ends.fields, ['ANGLE', 'LOC_ID']);
  assert.ok((await tileAtSpot(ar, 7)).regs_streams);
});

test('wildlife: one layer tagged with the CPW layer id, mule deer left out', async () => {
  for (const lid of WILD) {
    const r = svc1.log.find(x => x.key === `wild${lid}` && x.idsOnly);
    assert.equal(r.where, lid === 34 || lid === 40 ? NO_DEER : '1=1', String(lid));
  }
  const ar = open(dir('one'), m1, 'wildlife'), lids = [];
  const a = tileAt(-109.1, 41.05, 5), b = tileAt(-102.0, 36.95, 5);
  for (let x = a.x; x <= b.x; x++) for (let y = a.y; y <= b.y; y++) {
    const raw = await ar.tile(5, x, y);
    if (raw) for (const f of decodeTile(raw).wildlife.features) { assert.deepEqual(Object.keys(f.properties), ['lid']); lids.push(f.properties.lid); }
  }
  assert.deepEqual([...new Set(lids)].sort((p, q) => p - q), [...WILD].sort((p, q) => p - q));
  assert.equal(lids.filter(l => l === 34).length, 1);
  const z12 = (await tileAtSpot(ar, 12)).wildlife, [px, py] = pt(12, z12.extent);
  assert.deepEqual(z12.features.filter(f => covers(f, px, py)).map(f => f.properties.lid), [33]);
});

test('the decoder agrees with tippecanoe-decode', {skip: !existsSync(path.join(path.dirname(TC), 'tippecanoe-decode')) && 'no tippecanoe-decode'}, async () => {
  for (const [name, z] of [['streams', 14], ['trails', 14], ['land', 13], ['fedland', 13], ['cpw', 14], ['wildlife', 12]]) {
    const t = tileAt(SPOT[0], SPOT[1], z), file = path.join(dir('one'), m1.archives[name].file);
    const theirs = JSON.parse(execFileSync(path.join(path.dirname(TC), 'tippecanoe-decode'), [file, String(z), String(t.x), String(t.y)], {encoding: 'utf8'}));
    const ours = decodeTile(await new Archive(fileReader(file)).tile(z, t.x, t.y));
    for (const L of theirs.features) {
      const mine = ours[L.properties.layer];
      assert.ok(mine, `${name}/${L.properties.layer}`);
      assert.deepEqual(mine.features.map(f => f.properties), L.features.map(f => f.properties), `${name}/${L.properties.layer}`);
      assert.deepEqual(mine.features.map(f => f.type), L.features.map(f => ({Point: 1, MultiPoint: 1, LineString: 2, MultiLineString: 2, Polygon: 3, MultiPolygon: 3})[f.geometry.type]));
    }
    assert.equal(Object.keys(ours).length, theirs.features.length, name);
  }
});

let m2;
test('a failing or shrunken source keeps the archive published last time; the streams wait for their 28 days', async () => {
  const svc = arcgis(layers(), {fail: {temps: 500, sma: 'Unable to complete operation.'}, only: {tnm: [1, 2, 3, 4, 5]}});
  m2 = await build('two', {fetchFn: both(BASE, svc, site(BASE, dir('one'))), now: DAY(14)});
  assert.deepEqual(Object.fromEntries(Object.entries(m2.status).map(([n, s]) => [n, s.state])),
    {streams: 'current', temps: 'kept', trails: 'kept', land: 'kept', fedland: 'current', cpw: 'built', wildlife: 'built', roads: 'current'});
  assert.equal(m2.status.streams.why, 'rebuilt every 28 days; next after 2027-01-04');
  assert.equal(m2.status.roads.why, 'rebuilt every 28 days; next after 2027-01-04');
  assert.equal(m2.status.fedland.why, 'rebuilt every 28 days; next after 2027-01-04');
  assert.equal(m2.status.temps.why, 'HTTP 500');
  assert.equal(m2.status.trails.why, 'tnm: 5 features, down from 19 last time');
  assert.equal(m2.status.land.why, 'ArcGIS error 400: Unable to complete operation.');
  for (const n of ['streams', 'temps', 'trails', 'land', 'fedland', 'roads']) {
    assert.deepEqual(m2.archives[n], m1.archives[n], n);
    assert.ok(readFileSync(path.join(dir('two'), m2.archives[n].file)).equals(readFileSync(path.join(dir('one'), m1.archives[n].file))), n);
  }
  assert.equal(m2.archives.cpw.file, 'cpw-20261214-1117.pmtiles');
  assert.equal(svc.log.filter(r => r.key === 'flowlines' || r.key === 'fedland' || /^tnm\d/.test(r.key || '')).length, 0, 'the streams, roads and PAD-US services are not asked');
  const tempTries = svc.log.filter(r => r.key === 'temps');
  assert.equal(tempTries.length, 5, 'tried five times');
  assert.deepEqual(tempTries.map(r => new URL(r.url).searchParams.get('try')), [null, '2', '3', '4', '5']);
  assert.equal(readdirSync(dir('two')).filter(f => f.endsWith('.pmtiles')).length, 8);
  const html = readFileSync(dir('two') + '/index.html', 'utf8');
  assert.match(html, /streams-20261207-1117\.pmtiles/);
  assert.match(html, /cpw-20261214-1117\.pmtiles/);
});

test('the Park Service trails come from the backup copy when the service fails or shrinks; the archive is kept when both do', async () => {
  const run2 = (name, opt) => {
    const svc = arcgis(layers(), opt);
    return build(name, {fetchFn: both(BASE, svc, site(BASE, dir('one'))), now: DAY(14), only: ['trails']}).then(m => ({m, svc}));
  };
  const trailNames = async (d, m) => {
    const a = open(d, m, 'trails'), names = [];
    for (const [x, y] of [[-105.67, 40.345], [-105.63, 40.305], [-108.485, 37.175]]) {
      const t = await tileAtSpot(a, 12, [x, y]);
      names.push(...((t && t.nps && t.nps.features) || []).map(f => f.properties.TRLNAME));
    }
    return [...new Set(names)].sort();
  };
  // December 2026: the service lists one of the three trails
  const short = await run2('backup-short', {only: {nps: [1]}});
  assert.equal(short.m.status.trails.state, 'built');
  const nps = short.m.archives.trails.layers.nps;
  assert.equal(nps.count, 3);
  assert.equal(nps.backup, '1 features, down from 3 last time');
  assert.equal(nps.source, ARCHIVES.trails.layers[1].backup);
  assert.deepEqual(await trailNames(dir('backup-short'), short.m), ['Bear Lake Trail', 'Glacier Gorge Trail', 'Petroglyph Point Trail']);
  assert.ok(short.svc.log.some(r => r.key === 'nps_backup' && r.ids === '101,102,103'), 'the backup is asked for its own ids');
  assert.equal(short.m.archives.trails.layers.usfs.backup, undefined);
  // the service down
  const down = await run2('backup-down', {fail: {nps: 500}});
  assert.equal(down.m.status.trails.state, 'built');
  assert.equal(down.m.archives.trails.layers.nps.backup, 'HTTP 500');
  // both short: last week's archive stays, and the reason names both
  const both2 = await run2('backup-both', {only: {nps: [1], nps_backup: [101]}});
  assert.equal(both2.m.status.trails.state, 'kept');
  assert.equal(both2.m.status.trails.why, 'nps: 1 features, down from 3 last time; the backup copy: 1 features, down from 3 last time');
  assert.deepEqual(both2.m.archives.trails, m1.archives.trails);
  // the service healthy: the backup is never asked
  const fine = await run2('backup-unused', {});
  assert.equal(fine.m.archives.trails.layers.nps.backup, undefined);
  assert.equal(fine.m.archives.trails.layers.nps.source, ARCHIVES.trails.layers[1].url);
  assert.equal(fine.svc.log.filter(r => r.key === 'nps_backup').length, 0);
});

test('the streams are rebuilt once 28 days have passed, or when asked for', async () => {
  const at = (name, now, only) => build(name, {fetchFn: both(BASE, arcgis(layers()), site(BASE, dir('one'))), now, only});
  const early = await at('seven', Date.UTC(2027, 0, 3, 11, 17));
  assert.equal(early.status.streams.state, 'current');
  assert.equal(early.archives.streams.file, m1.archives.streams.file);
  const due = await at('eight', Date.UTC(2027, 0, 4, 11, 10), ['streams', 'temps']);
  assert.equal(due.status.streams.state, 'built');
  const due2 = await at('nine', Date.UTC(2027, 0, 4, 11, 10));
  assert.equal(due2.status.streams.state, 'built', 'a few minutes early still counts');
  assert.equal(due2.archives.streams.file, 'streams-20270104-1110.pmtiles');
  const asked = await at('ten', DAY(20), ['streams']);
  assert.equal(asked.status.streams.state, 'built');
  assert.equal(asked.status.temps.state, 'current');
});

test('--only rebuilds one archive and copies the rest as they are', async () => {
  const m3 = await build('three', {fetchFn: both(BASE, arcgis(layers()), site(BASE, dir('two'))), now: DAY(15), only: ['land']});
  assert.equal(m3.status.land.state, 'built');
  assert.equal(m3.archives.land.file, 'land-20261215-1117.pmtiles');
  for (const n of ['streams', 'temps', 'trails', 'cpw', 'wildlife']) {
    assert.equal(m3.status[n].state, 'current', n);
    assert.deepEqual(m3.archives[n], m2.archives[n], n);
    assert.ok(existsSync(path.join(dir('three'), m2.archives[n].file)), n);
  }
  await assert.rejects(build('bad', {fetchFn: arcgis(layers()), only: ['rivers']}), /no archive named rivers/);
});

test('a first build with a broken source leaves that archive out', async () => {
  const m = await build('four', {fetchFn: both(BASE, arcgis(layers(), {fail: {wild147: 500}}), site(BASE, null)), now: DAY(7)});
  assert.equal(m.status.wildlife.state, 'missing');
  assert.equal(m.status.wildlife.why, 'HTTP 500');
  assert.ok(!m.archives.wildlife);
  assert.equal(Object.keys(m.archives).length, 7);
  assert.match(readFileSync(dir('four') + '/index.html', 'utf8'), /Not available this week:<\/p><ul><li>wildlife: /);
});

test('a busy service is tried again', async () => {
  const lines = [], svc = arcgis(layers(), {fail: {usfs: {times: 2, status: 503}}});
  const m = await build('five', {fetchFn: both(BASE, svc, site(BASE, null)), now: DAY(7), only: ['trails'], log: l => lines.push(l)});
  assert.equal(m.status.trails.state, 'built');
  assert.equal(m.archives.trails.layers.usfs.count, 1);
  assert.equal(svc.log.filter(r => r.key === 'usfs').length, 5, 'two failures, then the layer info, ids and features');
  assert.ok(lines.some(l => /^  https:\/\/apps\.fs\.usda\.gov\/.*\/MapServer\/0: HTTP 503; trying again in 0 s$/.test(l)), lines.join('\n'));
});

test('cells and batches too heavy for a service are asked for in smaller pieces', async () => {
  const lines = [], svc = arcgis(layers(), {heavy: {flowlines: {width: 0.3}, tnm: {ids: 6}}});
  const m = await build('six', {fetchFn: both(BASE, svc, site(BASE, null)), now: DAY(7), only: ['streams', 'trails'], minBatch: 5, log: l => lines.push(l)});
  assert.equal(m.status.streams.state, 'built');
  assert.equal(m.archives.streams.layers.flowlines.count, 5);
  const widths = new Set(svc.log.filter(r => r.key === 'flowlines' && r.idsOnly).map(r => { const g = new URL(r.url).searchParams.get('geometry').split(',').map(Number); return +(g[2] - g[0]).toFixed(3); }));
  assert.ok(widths.has(0.25) && widths.has(0.5), [...widths].join());
  assert.ok(lines.some(l => /flowlines: listing .* in quarters \(HTTP 504\)/.test(l)));
  assert.ok(lines.some(l => /^flowlines: 5 ids listed from 135 cells in \d+ s$/.test(l)));
  assert.ok(lines.includes('flowlines: 100% downloaded after 0 s') || lines.some(l => /^flowlines: 100% downloaded after \d+ s$/.test(l)));
  assert.equal(m.status.trails.state, 'built');
  assert.equal(m.archives.trails.layers.tnm.count, 19);
  const asked = svc.log.filter(r => r.key === 'tnm' && r.ids).map(r => r.ids.split(',').length);
  assert.ok(asked.includes(20) && asked.includes(10) && asked.includes(5) && asked.every(n => n === 20 || n === 10 || n === 5), asked.join());
  assert.ok(lines.some(l => /tnm: asking for 20 features in halves \(HTTP 504\)/.test(l)));
});

// ---------- the browser check, against a local server ----------
function serve(root, mode) {
  const srv = http.createServer((req, res) => {
    const rel = decodeURIComponent(new URL(req.url, 'http://x').pathname.replace(/^\/reel-estate-tiles\//, '')) || 'index.html', file = path.join(root, rel);
    if (!existsSync(file) || statSync(file).isDirectory()) { res.writeHead(404); res.end(); return; }
    const buf = readFileSync(file), type = /\.json$/.test(file) ? 'application/json' : /\.html$/.test(file) ? 'text/html' : 'application/octet-stream';
    const r = /^bytes=(\d+)-(\d+)$/.exec(req.headers.range || '');
    if (!r || mode === 'no ranges') { res.writeHead(200, {'Content-Type': type, 'Content-Length': buf.length}); res.end(buf); return; }
    const a = +r[1], b = Math.min(+r[2], buf.length - 1), part = buf.subarray(a, b + 1);
    const body = mode === 'gzip' ? zlib.gzipSync(part) : part;
    res.writeHead(206, {'Content-Type': type, 'Content-Range': `bytes ${a}-${b}/${buf.length}`, 'Content-Length': body.length, ...(mode === 'gzip' ? {'Content-Encoding': 'gzip'} : {})});
    res.end(body);
  });
  return new Promise(ok => srv.listen(0, '127.0.0.1', () => ok(srv)));
}
let chromium = null;
try { ({chromium} = await import('playwright')); } catch { /* not installed */ }
test('the browser check reads every archive through byte ranges', {skip: !chromium && 'Playwright is not installed'}, async t => {
  const {check} = await import('../build/check.mjs');
  let browser;
  try { browser = await chromium.launch(); } catch (e) { t.skip(`no Chromium: ${e.message.split('\n')[0]}`); return; }
  try {
    for (const mode of ['ok', 'no ranges', 'gzip']) {
      const srv = await serve(dir('one'), mode), res = await check({site: `http://127.0.0.1:${srv.address().port}/reel-estate-tiles/`, browser, log: quiet});
      srv.close();
      if (mode === 'ok') {
        assert.deepEqual(res.failures, []);
        assert.deepEqual(res.warnings, []);
        assert.equal(res.built, m1.built);
        assert.match(res.archives.streams.spot[0], /^nearest flowlines \d+ m \(Cache la Poudre River\)$/);
        assert.ok(res.archives.land.spot.includes('inside sma (USFS)'));
        assert.ok(res.archives.fedland.spot.some(s => /^inside fedland \(.*Roosevelt National Forest/.test(s)), res.archives.fedland.spot.join());
        assert.ok(res.archives.wildlife.spot.includes('inside wildlife (33)'));
        assert.ok(res.archives.cpw.spot.includes('inside cutthroat (unnamed)'));
        assert.deepEqual(res.acceptEncoding, ['identity']);
      } else {
        assert.equal(res.failures.length, Object.keys(m1.archives).length, mode);
        // Chromium refuses a compressed range outright; either way the check fails it
        assert.match(res.failures[0], mode === 'gzip' ? /came back gzip-encoded|the browser could not read it/ : /HTTP 200, not 206/);
      }
    }
  } finally { await browser.close(); }
});
