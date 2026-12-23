// Builds Reel Estate's static map tiles: PMTiles archives of Colorado's streams, stream temperatures, trails and forest roads, BLM land
// status, federal land names, CPW waters and properties, and CPW wildlife, from the agencies' map services,
// for https://greg-koch1.github.io/Reel-Estate/.
//
//   node build/tiles.mjs [--out _site] [--site <published tiles site>] [--only streams,land,...]
//
// Each layer is downloaded by object id in batches (big layers are listed one grid cell at a time, since one listing of a million streams
// times out) and written as line-delimited GeoJSON; tippecanoe then makes each archive, named with the build time so a browser never
// mixes two builds. If a layer fails, comes back empty or shrinks by more than half since last time, the archive published last time is
// copied from the site and kept. The streams, road names and federal land names are rebuilt every 28 days and copied in between.
// --only rebuilds just the named archives (even the streams) and copies the rest. Writes tiles.json (what the app reads) and index.html
// (for people).
import {createWriteStream, createReadStream, mkdirSync, mkdtempSync, openSync, writeSync, closeSync, writeFileSync, appendFileSync, statSync, rmSync, renameSync, realpathSync} from 'node:fs';
import readline from 'node:readline';
import os from 'node:os';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {execFile} from 'node:child_process';
import {promisify} from 'node:util';
import {Readable} from 'node:stream';
import {pipeline} from 'node:stream/promises';
import {fileHeader, fileReader, decodeTile, Archive} from './pmtiles-read.mjs';

export const SITE = 'https://greg-koch1.github.io/reel-estate-tiles/';
export const V = 1;
// Colorado's box, the same as the app's CO_BBOX
export const BBOX = [-109.1, 36.95, -102.0, 41.05];
const UA = 'ReelEstate-tiles-build (+https://github.com/greg-koch1/reel-estate-tiles)';
const FS = 'https://apps.fs.usda.gov/arcx/rest/services/EDW';
const AGOL = 'https://services5.arcgis.com/ttNGmDvKQA7oeDQ3/ArcGIS/rest/services';
const FA = 'https://ndismaps.nrel.colostate.edu/arcgis/rest/services/FishingAtlas2025';
const TNM = 'https://carto.nationalmap.gov/arcgis/rest/services/transportation/MapServer';
const ROADF = 'name,interstate,us_route,state_route,interstate_a,us_route_a,state_route_a,federal_lands_route';
const MVUM = 'name,id,symbol,mvum_symbol_name,seasonal,passengervehicle,passengervehicle_datesopen,highclearancevehicle,highclearancevehicle_datesopen,' +
  'atv,atv_datesopen,motorcycle,motorcycle_datesopen,operationalmaintlevel,surfacetype,sbs_symbol_name,districtname,forestname,securityid';
// The roads without the old set. In December 2026 the Forest Service's service also held an earlier copy of Canyon Lakes Ranger District's roads
// (829 records over Colorado, some of them twice), marked 'clrd' where every other record has its region and forest number, with other open
// dates: Long Draw Road open all year, under a current record that closes it in winter. The same filter is RD.MVUMWHERE in the app's page: change
// them together
export const MVUMWHERE = "securityid IS NULL OR securityid <> 'clrd'";
// the app's 33 CPW wildlife layers; elk highway crossings (34) and migration corridors (40) also hold mule deer features the app leaves out
export const WILD = [80, 81, 82, 83, 84, 85, 33, 34, 35, 36, 37, 38, 39, 40, 41, 42, 43, 44, 19, 20, 21, 22, 93, 94, 95, 199, 200, 201, 202, 203, 147, 148, 160];
const NO_DEER = "ACTIVITYCO IS NULL OR ACTIVITYCO NOT LIKE 'MD%'";
const CPW_NOTE = 'These maps are a product and property of Colorado Parks and Wildlife. Interpret them with care; they do not replace field studies.';
// tippecanoe settings measured in the scoping runs: lines drop the densest features where a tile is too full, areas merge them and
// keep shared borders; both add zooms rather than drop anything at the deepest zoom
const LINES = ['--drop-densest-as-needed', '--extend-zooms-if-still-dropping'];
// for looking up what is at a point, not for drawing: every feature whole in every tile it touches, however full the tile, with nothing
// dropped, merged, thinned or simplified again. Cut to Colorado's box, since a field office can reach far into the next state
const POINTS = ['--no-tile-size-limit', '--no-feature-limit', '--no-tiny-polygon-reduction', '--no-line-simplification', `--clip-bounding-box=${BBOX.join()}`];
const AREAS = ['--coalesce-densest-as-needed', '--detect-shared-borders', '--extend-zooms-if-still-dropping'];

// Road labels for the app: the route number and shield kind (interstate, US or state highway; a business route gets no shield), the
// road's name when it says more than the route number (all-capital names in title case), and the Forest Service road number. A road with
// none of these has nothing to label and is left out
const routeNo = v => { const s = String(v == null ? '' : v); return /bus/i.test(s) ? null : s.split(',').map(x => x.trim()).find(x => /^\d{1,3}[A-Z]?$/.test(x)) || null; };
const ROUTE_NAME = /^(I-? ?\d+[A-Z]?|U ?S (Hwy|Highway|Route) \d+[A-Z]?|(State|Co|Colorado) (Hwy|Highway) \d+[A-Z]?|Hwy \d+[A-Z]?)$/i;
export function roadProps(p) {
  const o = {};
  for (const [k, a, b] of [['i', 'interstate_a', 'interstate'], ['us', 'us_route_a', 'us_route'], ['st', 'state_route_a', 'state_route']]) {
    const r = routeNo(p[a]) || routeNo(p[b]);
    if (r) { o.k = k; o.ref = r; break; }
  }
  let n = String(p.name == null ? '' : p.name).replace(/\s+/g, ' ').trim();
  if (n === n.toUpperCase() && /[A-Z]{2}/.test(n)) n = n.toLowerCase().replace(/(^|[\s\-/(])([a-z])/g, (m, a, c) => a + c.toUpperCase());
  if (n && !(o.ref && ROUTE_NAME.test(n))) o.n = n;
  const fs = String(p.federal_lands_route == null ? '' : p.federal_lands_route).trim().replace(/\.0+$/, '');
  if (fs && !/^0*$/.test(fs)) o.fs = fs;
  return o.ref || o.n || o.fs ? o : null;
}

// Trail labels for the app: a USGS trail's name and number, and nothing else, so the short pieces USGS cuts a trail into are alike and join
// end to end. A name that only says there isn't one is dropped (matched whole: No Name Ridge and Unnamed Creek Trail are real), and one
// that is only digits is a BLM route number. A trail with neither is kept: it is drawn without a label
export function trailProps(p) {
  const text = v => String(v == null ? '' : v).replace(/\s+/g, ' ').trim(), o = {};
  const n = text(p.name), no = text(p.trailnumber);
  if (n && !/^(unknown|unnamed|no name)$/i.test(n)) o.name = /^\d+$/.test(n) ? `#${n}` : n;
  if (no) o.trailnumber = no;
  return o;
}

// The federal units the app's spot card can name: the same question as RD.PADUS_SPOT in the app's page (keep the two in step). They are
// the national parks, forests, grasslands and refuges, wilderness and study areas, conservation areas, monuments, recreation areas and wild
// and scenic rivers search finds, plus BLM field offices (PUB), fish hatcheries (FOTH) and military bases (MIL)
export const PADUS_SPOT = "(State_Nm='CO' AND ((FeatClass='Fee' AND ((Mang_Name='NPS' AND Des_Tp IN ('NP','NM','HCA','NCA','NRA')) OR (Mang_Name='USFS' AND Des_Tp IN ('NF','NG')) OR (Mang_Name='FWS' AND Des_Tp='NWR')))" +
  " OR (FeatClass='Designation' AND (Des_Tp='WA' OR (Mang_Name='BLM' AND Des_Tp IN ('WSA','NCA')) OR (Mang_Name IN ('BLM','USFS') AND Des_Tp='NM') OR (Mang_Name='USFS' AND Des_Tp='NRA')" +
  " OR (Des_Tp='WSR' AND Loc_Ds NOT LIKE 'Suitable%' AND Loc_Ds NOT LIKE 'Eligible%')))))" +
  " OR (FeatClass='Fee' AND ((Mang_Name='BLM' AND Des_Tp='PUB') OR (Mang_Name='FWS' AND Des_Tp='FOTH'))) OR (FeatClass='Proclamation' AND Mang_Name='DOD' AND Des_Tp='MIL')";

// Each archive: zooms, tippecanoe settings and layers. A layer: url (or parts, each with a url, where and extra properties), the fields
// the app reads (in their original case), simplification in degrees (off; 0.00001 is about 1 m), where, a grid in degrees for listing
// ids cell by cell, a per-feature minimum zoom (number, or function of the properties), batch size and request time limit (ms), map
// (a function from a feature's properties to the ones kept, or null to leave it out), merge (join lines end to end; see mergeLines), twice
// (warn when a road is drawn over itself with different dates; see roadsTwice) and
// backup (a copy of the same layer, used when the source fails or comes back with under half of last time's features) and exact (polygons
// only: as many records as the source counts, or the layer fails; holes read from Esri's rings; and every one found again in the finished
// archive, but for slivers under SLIVER square meters, which PAD-US has a few of along its units' edges; its batches go one
// at a time). everyDays: rebuilt less often than weekly. need: when it was asked for or is published now, and there is nothing to publish
// for it, new or kept, the whole build fails.
export const ARCHIVES = {
  // NHDPlus HR is static (USGS refreshed it in October 2022) and its service struggles with the million-feature download, so the
  // streams are rebuilt every 28 days and copied from the site in between
  streams: {z: [9, 14], opts: LINES, title: 'Streams', attribution: 'USGS NHDPlus High Resolution', everyDays: 28,
    about: 'Every NHDPlus HR flowline: name, type, slope, modeled flow and stream order. Small unnamed streams (order 1–2) start at zoom 13.', layers: [
      {id: 'flowlines', url: 'https://hydro.nationalmap.gov/arcgis/rest/services/NHDPlus_HR/MapServer/3', fields: 'gnis_name,fcode,slope,qama,streamorde', off: 0.00001,
        grid: 0.5, minzoom: p => (p.gnis_name || Number(p.streamorde) >= 3 ? null : 13)}]},
  temps: {z: [8, 13], opts: LINES, title: 'Stream temperatures', attribution: 'USDA Forest Service NorWeST',
    about: 'NorWeST modeled August stream temperatures (1993–2011 scenario).', layers: [
      {id: 'temps', url: `${FS}/EDW_NorWeST_StreamTemperatures_01/MapServer/2`, where: 's1_93_11 > -50', fields: 's1_93_11,gnis_name', off: 0.00002}]},
  trails: {z: [9, 14], opts: LINES, title: 'Trails and forest roads', attribution: 'USDA Forest Service, National Park Service, USGS',
    about: 'National Forest trails, National Park trails, other trails (BLM, state and local) from the USGS National Digital Trails, and Motor Vehicle Use Map roads. Winter-only routes are left out.', layers: [
      // not the snow routes (SNOW)
      {id: 'usfs', url: `${FS}/EDW_TrailNFSPublish_01/MapServer/0`, where: "trail_type='TERRA'", fields: 'trail_name,trail_no,trail_class,allowed_terra_use,gis_miles', off: 0.00001},
      // the GeoPlatform copy (September 2026) is the backup: in December the Park Service service dropped about two thirds of the
      // country's trails, Rocky Mountain National Park's among them
      {id: 'nps', url: 'https://mapservices.nps.gov/arcgis/rest/services/NationalDatasets/NPS_Public_Trails/MapServer/0', fields: 'TRLNAME,TRLCLASS,TRLUSE,UNITNAME,SEASONAL,SEASDESC', off: 0.00001,
        backup: 'https://services2.arcgis.com/FiaPA4ga0iQKduv3/arcgis/rest/services/National_Park_Service_Trails/FeatureServer/0'},
      // USGS also carries the Forest Service's and Park Service's trails, which would be second copies of the two layers above. They are told
      // by who sent them in, not by primarytrailmaintainer, which would also drop 32 miles of the Continental Divide Trail
      {id: 'tnm', url: `${TNM}/37`, where: "sourceoriginator NOT IN ('U.S. Forest Service','National Park Service') AND trailtype <> 'Snow Trail'", off: 0.00001,
        fields: 'name,trailnumber', map: trailProps, merge: true},
      {id: 'mvum', url: `${FS}/EDW_MVUM_01/MapServer/1`, where: MVUMWHERE, fields: MVUM, off: 0.00001, twice: true}]},
  land: {z: [5, 13], opts: AREAS, title: 'BLM land status', attribution: 'Bureau of Land Management (boundaries simplified to about 2 m)',
    about: 'Surface management agency and unit (federal and state land; private land is left out). Neither legal documents nor land surveys.', layers: [
      // 39 statewide multipolygons, so one per request with a long time limit
      {id: 'sma', url: 'https://gis.blm.gov/arcgis/rest/services/lands/BLM_Natl_SMA_Cached_without_PriUnk/MapServer/1', fields: 'ADMIN_AGENCY_CODE,ADMIN_UNIT_NAME',
        off: 0.00002, batch: 1, ms: 600000}]},
  // one zoom, read a point at a time by the app's spot card. PAD-US changes about once a year and its service is often over its limit
  fedland: {z: [13, 13], opts: POINTS, title: 'Federal land names', everyDays: 28, need: true,
    attribution: 'U.S. Geological Survey (USGS) Gap Analysis Project (GAP), 2025, Protected Areas Database of the United States (PAD-US) 4.1: U.S. Geological Survey data release, https://doi.org/10.5066/P96WBCHS (boundaries simplified to about 2 m)',
    about: 'National forests, parks, refuges, wilderness and other federal units, BLM field offices and military bases by name, for looking up what is at a point. Units overlap.', layers: [
      {id: 'fedland', url: 'https://services.arcgis.com/v01gqwM5QqNysAAi/ArcGIS/rest/services/Manager_Name_PADUS/FeatureServer/0', where: PADUS_SPOT, fields: 'FeatClass,Mang_Name,Des_Tp,Unit_Nm',
        off: 0.00002, batch: 5, exact: true}]},
  cpw: {z: [6, 14], opts: AREAS, title: 'CPW waters and properties', attribution: 'Colorado Parks and Wildlife', note: CPW_NOTE,
    about: 'Cutthroat and native species habitat, special fishing regulations (stretches, lakes, properties and end points) and CPW public access properties.', layers: [
      {id: 'cutthroat', url: `${AGOL}/CPWHPHAquaticData/FeatureServer/0`, fields: 'OBJECTID', off: 0.00002, minzoom: 7},
      {id: 'native', url: `${AGOL}/CPWHPHAquaticData/FeatureServer/2`, fields: 'OBJECTID', off: 0.00002, minzoom: 7},
      {id: 'cpw_land', url: `${FA}/LandAccess2025/MapServer/0`, fields: 'PropName,PropType,CPW_URL', off: 0.000005},
      {id: 'regs_streams', url: `${FA}/FishingInfo2025/MapServer/11`, fields: '*', off: 0.00001, minzoom: 7},
      {id: 'regs_lakes', url: `${FA}/FishingInfo2025/MapServer/12`, fields: '*', off: 0.00001, minzoom: 7},
      {id: 'regs_properties', url: `${FA}/FishingInfo2025/MapServer/13`, fields: '*', off: 0.00001, minzoom: 7},
      {id: 'regs_ends', url: `${FA}/FishingInfo2025/MapServer/19`, fields: '*', minzoom: 7}]},
  wildlife: {z: [5, 12], opts: AREAS, title: 'CPW wildlife', attribution: 'Colorado Parks and Wildlife', note: CPW_NOTE,
    about: "The app's 33 CPW species layers in one tile layer; lid is the CPW layer id.", layers: [
      {id: 'wildlife', fields: 'FID', off: 0.00005,
        parts: WILD.map(lid => ({url: `${AGOL}/CPWSpeciesData/FeatureServer/${lid}`, where: lid === 34 || lid === 40 ? NO_DEER : undefined, props: {lid}}))}]},
  // road labels for Satellite: USGS's own label service repeats a name or shield on every segment between intersections. Roads change
  // slowly and the 613,000 local roads are a heavy download, so like the streams they are rebuilt every 28 days
  roads: {z: [7, 14], opts: LINES, title: 'Road names', attribution: 'USGS National Transportation Dataset', everyDays: 28,
    about: "Route numbers, road names and Forest Service road numbers for the app's labels on Satellite, each road's segments joined end to end. Local and 4WD roads start at zoom 12.", layers: [
      // controlled-access and secondary highways, and local connecting roads (which hold canyon highways such as CO 14)
      {id: 'highways', fields: ROADF, off: 0.00005, merge: true, map: roadProps, minzoom: p => (p.k === 'i' || p.k === 'us' ? null : 9),
        parts: [29, 30, 31].map(l => ({url: `${TNM}/${l}`}))},
      // local and 4WD roads
      {id: 'roads', fields: ROADF, off: 0.00005, merge: true, map: roadProps, minzoom: 12, grid: 0.5, parts: [32, 35].map(l => ({url: `${TNM}/${l}`}))}]}
};
const SLIVER = 500;
// fields ArcGIS adds that the tiles don't need
const noise = k => /^(objectid|fid|orig_fid|globalid)$/i.test(k) || /^shape/i.test(k) || /^st_(length|area)\(/i.test(k);

const sleep = ms => new Promise(r => setTimeout(r, ms));
const envelope = ([w, s, e, n]) => `geometry=${encodeURIComponent(`${w},${s},${e},${n}`)}&geometryType=esriGeometryEnvelope&inSR=4326&spatialRel=esriSpatialRelIntersects`;
// file names carry the build's UTC date and time, so even two builds on one day never share a name (a browser could mix their ranges)
const stampOf = iso => `${iso.slice(0, 10).replace(/-/g, '')}-${iso.slice(11, 16).replace(':', '')}`;
// fn over items, n at a time; after a failure the others finish what they hold and stop, then the failure is thrown
async function each(items, n, fn) {
  let i = 0, err = null;
  await Promise.all(Array.from({length: n}, async () => {
    while (!err && i < items.length) {
      const it = items[i++];
      try { await fn(it); } catch (e) { err = err || e; }
    }
  }));
  if (err) throw err;
}

export async function run(opt) {
  const {out, site = SITE, fetchFn = fetch, log = console.log, tippecanoe = process.env.TIPPECANOE || 'tippecanoe', retryMs = 4000, busyMs = 65000, busyTries = 15, busyFor = 60 * 60e3, perHost = 4, minBatch = 50} = opt;
  const built = new Date(opt.now || Date.now()).toISOString(), stamp = stampOf(built);
  const only = opt.only ? new Set(opt.only) : null;
  for (const n of only || []) if (!ARCHIVES[n]) throw new Error(`no archive named ${n}; the archives are ${Object.keys(ARCHIVES).join(', ')}`);
  mkdirSync(out, {recursive: true});
  const work = mkdtempSync(path.join(opt.work || os.tmpdir(), 'reel-tiles-')), t0 = Date.now();

  // at most a few requests at a time to each host
  const hosts = new Map();
  async function slot(host, fn) {
    const h = hosts.get(host) || hosts.set(host, {n: 0, q: []}).get(host);
    if (h.n >= perHost) await new Promise(r => h.q.push(r)); else h.n++;
    try { return await fn(); } finally { const next = h.q.shift(); if (next) next(); else h.n--; }
  }
  // a request read whole within its time limit; tried again after 4, 12, 36 and 108 s (not after a 404). A GET is retried at a
  // slightly different address, since gateways can answer a repeat of a failed request from their cache at once. A service over its limit
  // (429, as ArcGIS Online answers past 60 big-shape calls a minute) is a matter of waiting: over a minute each time, up to 15 times, on
  // top of the other tries, but not past the build's first hour, so the job (two hours at most) still has time to publish the rest
  async function get(url, how, {ms = 120000, method = 'GET', body, tries = 5, what} = {}) {
    for (let a = 1, busy = 0; ; a++) {
      try {
        return await slot(new URL(url).host, async () => {
          const c = new AbortController(), t = setTimeout(() => c.abort(new Error(`no answer in ${ms / 1000} s`)), ms);
          try {
            const u = a > 1 && method === 'GET' ? `${url}${url.includes('?') ? '&' : '?'}try=${a}` : url;
            const r = await fetchFn(u, {method, body, signal: c.signal, headers: {'User-Agent': UA, ...(body ? {'Content-Type': 'application/x-www-form-urlencoded'} : {})}});
            if (!r.ok) throw Object.assign(new Error(`HTTP ${r.status}`), {status: r.status});
            return await how(r);
          } finally { clearTimeout(t); }
        });
      } catch (e) {
        if (e.status === 429) {
          if (++busy > busyTries || Date.now() - t0 > busyFor) throw e;
          a--;
          log(`  ${what || url.split('?')[0]}: busy (429); waiting ${Math.round(busyMs / 1000)} s`);
          await sleep(busyMs * (1 + Math.random() / 4));
          continue;
        }
        if (a >= tries || e.status === 404) throw e;
        const wait = retryMs * 3 ** (a - 1);
        log(`  ${what || url.split('?')[0]}: ${e.message}; trying again in ${Math.round(wait / 1000)} s`);
        await sleep(wait);
      }
    }
  }
  async function arc(url, o) {
    // ArcGIS sends its 429 inside an ordinary answer
    const j = await get(url, async r => {
      const a = await r.json();
      if (a && a.error && a.error.code === 429) throw Object.assign(new Error('busy (429)'), {status: 429});
      return a;
    }, o);
    if (j && j.error) throw new Error(`ArcGIS error ${j.error.code}: ${j.error.message}`);
    return j;
  }

  // ---------- one layer to line-delimited GeoJSON ----------
  const areas = new Map(); // an exact layer's records by id: square meters in Colorado's box
  async function download(L, fd) {
    let count = 0, listed = 0, edited = 0, skipped = 0, empty = 0;
    const keys = new Set();
    for (const P of L.parts || [L]) {
      const where = encodeURIComponent(P.where || L.where || '1=1');
      for (const k in P.props || {}) keys.add(k);
      const meta = await arc(`${P.url}?f=json`);
      const e = meta.editingInfo || {};
      edited = Math.max(edited, Number(e.dataLastEditDate || e.lastEditDate) || 0);
      // the object ids over Colorado, one grid cell at a time for the big layers
      const cells = [];
      if (L.grid) for (let x = BBOX[0]; x < BBOX[2] - 1e-9; x += L.grid) for (let y = BBOX[1]; y < BBOX[3] - 1e-9; y += L.grid) cells.push([x, y, Math.min(x + L.grid, BBOX[2]), Math.min(y + L.grid, BBOX[3])].map(v => +v.toFixed(6)));
      else cells.push(BBOX);
      const seen = new Set(), t0 = Date.now(), name = `${L.id}${L.parts ? ` (${P.url.split('/').pop()})` : ''}`;
      // a cell that keeps failing is listed as four smaller ones (twice at most)
      const list = async (cell, depth) => {
        try {
          const j = await arc(`${P.url}/query?where=${where}&${envelope(cell)}&returnIdsOnly=true&f=json`, {ms: 300000, tries: 3, what: `${name} ids`});
          for (const id of j.objectIds || []) seen.add(id);
        } catch (e) {
          if (depth >= 2 || e.status === 404 || e.status === 429) throw e;
          log(`  ${name}: listing ${cell.join(',')} in quarters (${e.message})`);
          const [w, s, e2, n] = cell, mx = +((w + e2) / 2).toFixed(6), my = +((s + n) / 2).toFixed(6);
          for (const c of [[w, s, mx, my], [mx, s, e2, my], [w, my, mx, n], [mx, my, e2, n]]) await list(c, depth + 1);
        }
      };
      await each(cells, 3, cell => list(cell, 0));
      const ids = [...seen].sort((a, b) => a - b), size = L.batch || Math.max(1, Math.min(meta.maxRecordCount || 1000, 500));
      if (L.grid) log(`${name}: ${ids.length} ids listed from ${cells.length} cells in ${Math.round((Date.now() - t0) / 1000)} s`);
      listed += ids.length;
      if (L.exact) {
        const n = (await arc(`${P.url}/query?where=${where}&${envelope(BBOX)}&returnCountOnly=true&f=json`, {what: `${name} count`})).count;
        if (n !== ids.length) throw new Error(`the source counts ${n} records and listed ${ids.length}`);
      }
      const batches = [];
      for (let i = 0; i < ids.length; i += size) batches.push(ids.slice(i, i + size));
      // a batch that keeps failing is asked for in halves, down to 50 features (minBatch)
      const oid = meta.objectIdField || 'OBJECTID', least = L.exact ? 1 : minBatch;
      const features = async (b, whole) => {
        const body = `objectIds=${b.join(',')}&outFields=${encodeURIComponent(L.exact ? `${oid},${L.fields}` : L.fields || '*')}&returnGeometry=true&outSR=4326` +
          `${whole ? '' : `${L.off ? `&maxAllowableOffset=${L.off}` : ''}&geometryPrecision=6`}&f=${L.exact ? 'json' : 'geojson'}`;
        try {
          const j = await arc(`${P.url}/query`, {method: 'POST', body, ms: L.ms || 180000, tries: b.length > least ? 3 : 5, what: `${name} features`});
          if (!Array.isArray(j.features)) throw new Error('a batch came back without features');
          if (!L.exact) return j.features;
          if (j.features.length !== b.length) throw new Error(`${j.features.length} of ${b.length} records came back`);
          return j.features.map(f => ({id: f.attributes[oid], properties: f.attributes, geometry: ringsToPolygons((f.geometry || {}).rings)}));
        } catch (e) {
          if (b.length <= least || e.status === 404 || e.status === 429) throw e;
          log(`  ${name}: asking for ${b.length} features in halves (${e.message})`);
          const h = Math.ceil(b.length / 2);
          return [...await features(b.slice(0, h), whole), ...await features(b.slice(h), whole)];
        }
      };
      let done = 0, told = 0;
      await each(batches, L.exact ? 1 : 3, async b => {
        let got = await features(b);
        // a sliver can simplify away to nothing: it is asked for again at full detail, and left out only if it has no area there either
        const gone = L.exact ? got.filter(f => !f.geometry).map(f => f.id) : [];
        if (gone.length) { const again = await features(gone, true); got = got.filter(f => f.geometry).concat(again.filter(f => f.geometry)); empty += again.filter(f => !f.geometry).length; }
        let s = '';
        for (const f of got) {
          if (!f.geometry) continue;
          if (L.exact) areas.set(f.id, squareMeters(f.geometry));
          let p = {};
          for (const [k, v] of Object.entries(f.properties || {})) if (!noise(k) && v !== null && v !== '') p[k] = v;
          Object.assign(p, P.props || {});
          if (L.map && !(p = L.map(p))) { skipped++; continue; }
          for (const k in p) keys.add(k);
          const feat = {type: 'Feature', ...(L.exact ? {id: f.id} : {}), properties: p, geometry: f.geometry};
          const mz = typeof L.minzoom === 'function' ? L.minzoom(p) : L.minzoom;
          if (mz != null) feat.tippecanoe = {minzoom: mz};
          s += JSON.stringify(feat) + '\n';
          count++;
        }
        writeSync(fd, s);
        // progress for the big layers, every quarter
        done++;
        while (L.grid && done / batches.length >= (told + 1) / 4) log(`${name}: ${++told * 25}% downloaded after ${Math.round((Date.now() - t0) / 1000)} s`);
      });
    }
    if (!count) throw new Error('no features came back');
    if (count + skipped + empty < listed * (L.exact ? 1 : 0.9)) throw new Error(`only ${count + skipped} of ${listed} features came back`);
    const source = L.parts ? L.parts[0].url.replace(/\/\d+$/, '') : L.url;
    return {count, ...(skipped ? {skipped} : {}), ...(empty ? {empty} : {}), fields: [...keys].sort().slice(0, 60), source, ...(L.parts ? {parts: L.parts.length} : {}), ...(edited ? {edited: new Date(edited).toISOString()} : {})};
  }

  // ---------- what the site has published now ----------
  let prev = null;
  try {
    const j = await get(new URL('tiles.json', site).href, r => r.json(), {tries: 2, ms: 30000, what: 'the published tiles.json'});
    if (j && j.v === V && j.archives) prev = j;
  } catch (e) { log(`no published tiles.json (${e.message}); building from scratch`); }
  // copy the published archive into this build, keeping its manifest entry
  async function keep(name, why) {
    const p = prev && prev.archives[name];
    if (!p) return {state: 'missing', why};
    try {
      await get(new URL(p.file, site).href, async r => pipeline(Readable.fromWeb(r.body), createWriteStream(path.join(out, p.file))), {ms: 20 * 60e3, what: `the published ${p.file}`});
      if (statSync(path.join(out, p.file)).size !== p.bytes) throw new Error('the copy came back the wrong size');
      return {...p, state: 'kept', why};
    } catch (e) {
      rmSync(path.join(out, p.file), {force: true});
      return {state: 'missing', why: `${why}; the published copy did not download (${e.message})`};
    }
  }

  // ---------- each archive ----------
  const archives = {}, warnings = [];
  await Promise.all(Object.entries(ARCHIVES).map(async ([name, A]) => {
    // an archive rebuilt less often than weekly is copied until it is due (asking for it with --only rebuilds it anyway)
    const pub = prev && prev.archives[name], next = pub && A.everyDays ? Date.parse(pub.built) + A.everyDays * 864e5 : 0;
    const why = only && !only.has(name) ? 'not rebuilt this run'
      : !only && next && Date.parse(built) < next - 432e5 ? `rebuilt every ${A.everyDays} days; next after ${new Date(next).toISOString().slice(0, 10)}` : null;
    if (why) {
      archives[name] = await keep(name, why);
      if (archives[name].state === 'kept') archives[name].state = 'current';
      return;
    }
    const started = Date.now(), layers = {}, files = [], before = pub && pub.layers;
    try {
      for (const L of A.layers) {
        const file = path.join(work, `${name}-${L.id}.ndjson`);
        // errors name the layer when the archive has several
        const which = A.layers.length > 1 ? `${L.id}: ` : '';
        const was = before && before[L.id] && before[L.id].count;
        const fetchLayer = async url => {
          const fd = openSync(file, 'w');
          try { return await download(url === L.url ? L : {...L, url}, fd); } finally { closeSync(fd); }
        };
        const check = got => { if (was && got.count < was / 2) throw new Error(`${got.count} features, down from ${was} last time`); return got; };
        try { layers[L.id] = check(await fetchLayer(L.url)); } catch (e) {
          if (!L.backup) throw new Error(`${which}${e.message}`);
          log(`${name}/${L.id}: ${e.message}; using the backup copy`);
          try { layers[L.id] = {...check(await fetchLayer(L.backup)), backup: e.message}; }
          catch (e2) { throw new Error(`${which}${e.message}; the backup copy: ${e2.message}`); }
          warnings.push([`${name}/${L.id} from its backup`, `the source: ${e.message}`]);
        }
        files.push([L.id, file]);
        if (L.twice) {
          const roads = await roadsTwice(file);
          if (roads.length) {
            layers[L.id].twice = roads.length;
            const by = new Map();
            for (const r of roads) (by.get(r.district) || by.set(r.district, []).get(r.district)).push(r.id);
            const what = [...by].map(([d, ids]) => `${d}: ${ids.length} (${ids.slice(0, 5).join(', ')}${ids.length > 5 ? ', …' : ''})`).join('; ');
            warnings.push([`${name}/${L.id}: ${roads.length} ${roads.length === 1 ? 'road' : 'roads'} drawn twice with different dates`, `the source may hold an old copy of a district's roads again. ${what}`]);
            log(`WARNING: ${warnings.at(-1).join(': ')}`);
          }
        }
        if (L.merge) layers[L.id].lines = await mergeLines(file);
        log(`${name}/${L.id}: ${layers[L.id].count} features`);
      }
      const file = `${name}-${stamp}.pmtiles`, dest = path.join(out, file);
      const args = ['-o', dest, '--force', '-q', '-Z', String(A.z[0]), '-z', String(A.z[1]), ...A.opts, '-n', `Reel Estate: ${A.title}`, '-A', A.attribution];
      for (const [id, f] of files) args.push('-L', `${id}:${f}`);
      try { await promisify(execFile)(tippecanoe, args, {timeout: 40 * 60e3, maxBuffer: 1 << 26}); }
      catch (e) { rmSync(dest, {force: true}); throw new Error(`tippecanoe: ${String(e.stderr || e.message).trim().slice(0, 400)}`); }
      for (const L of A.layers) if (L.exact) {
        const has = await idsIn(dest, L.id), lost = [...areas.keys()].filter(id => !has.has(id)), real = lost.filter(id => areas.get(id) >= SLIVER);
        if (real.length) { rmSync(dest, {force: true}); throw new Error(`${L.id}: records ${real.slice(0, 5).join(', ')} are not in the finished archive`); }
        if (lost.length) layers[L.id].slivers = lost.length;
        log(`${name}/${L.id}: ${has.size} records in the archive, ${lost.length} slivers under ${SLIVER} square meters too thin to draw, ${layers[L.id].empty || 0} with no shape at the source`);
      }
      const h = await fileHeader(dest);
      archives[name] = {file, bytes: statSync(dest).size, minzoom: h.minZoom, maxzoom: h.maxZoom, bounds: h.bounds, title: A.title, about: A.about,
        attribution: A.attribution, ...(A.note ? {note: A.note} : {}), built, layers, state: 'built', seconds: Math.round((Date.now() - started) / 1000)};
      log(`${name}: ${file}, ${(archives[name].bytes / 1e6).toFixed(1)} MB, zooms ${h.minZoom}–${h.maxZoom}`);
    } catch (e) {
      archives[name] = await keep(name, e.message);
      log(`${name}: ${archives[name].state} (${e.message})`);
    } finally { for (const [, f] of files) rmSync(f, {force: true}); }
  }));
  rmSync(work, {recursive: true, force: true});

  // an archive the app can't do without: stop here, so what is published now stays
  const lost = Object.keys(ARCHIVES).filter(n => ARCHIVES[n].need && !archives[n].file && (!only || only.has(n) || (prev && prev.archives[n])));
  if (lost.length) throw new Error(`nothing published: ${lost.map(n => `${n} could not be built or kept (${archives[n].why})`).join('; ')}`);

  // ---------- tiles.json, for the app: only archives that exist ----------
  const strip = ({state, why, seconds, ...a}) => a;
  const manifest = {v: V, built, archives: {}, status: {}};
  for (const n of Object.keys(ARCHIVES)) {
    const a = archives[n];
    if (a.file) manifest.archives[n] = strip(a);
    manifest.status[n] = {state: a.state, ...(a.why ? {why: a.why} : {}), ...(a.seconds != null ? {seconds: a.seconds} : {})};
  }
  writeFileSync(path.join(out, 'tiles.json'), JSON.stringify(manifest, null, 1) + '\n');
  writeFileSync(path.join(out, 'index.html'), page(manifest));
  writeFileSync(path.join(out, '.nojekyll'), '');

  const rows = Object.keys(ARCHIVES).map(n => {
    const a = archives[n];
    return [n, a.state, a.bytes ? (a.bytes / 1e6).toFixed(1) : '', a.layers ? Object.values(a.layers).reduce((s, l) => s + l.count, 0) : '',
      a.built ? a.built.slice(0, 10) : '', a.state === 'built' ? `${a.seconds} s` : a.why || ''];
  });
  for (const r of rows) log(`${r[0].padEnd(9)} ${r[1].padEnd(8)} ${String(r[2]).padStart(6)} MB ${String(r[3]).padStart(9)} features  ${r[4]}  ${r[5]}`);
  log(`done in ${Math.round((Date.now() - t0) / 1000)} s`);
  if (process.env.GITHUB_STEP_SUMMARY && !opt.quiet) appendFileSync(process.env.GITHUB_STEP_SUMMARY, `### Tiles built ${built}\n\n| Archive | State | MB | Features | Data from | Note |\n|---|---|---|---|---|---|\n` +
    rows.map(r => `| ${r.join(' | ')} |`).join('\n') + '\n');
  if (process.env.GITHUB_ACTIONS === 'true' && !opt.quiet) {
    const esc = s => String(s).replace(/%/g, '%25').replace(/\r/g, '%0D').replace(/\n/g, '%0A');
    log(`::notice title=Tiles::${esc(rows.map(r => `${r[0]} ${r[1]}${r[2] ? ` (${r[2]} MB)` : ''}`).join(', '))}`);
    for (const r of rows) if (r[1] === 'kept' || r[1] === 'missing') log(`::warning title=${r[0]} ${r[1]}::${esc(r[5] || 'see the log')}`);
    for (const [t, m] of warnings) log(`::warning title=${esc(t)}::${esc(m)}`);
  }
  return manifest;
}

// Esri's rings to GeoJSON polygons. An outer ring runs clockwise and a hole counter-clockwise, in any order, so each hole goes with the
// smallest outer ring around it. (Asked for GeoJSON, ArcGIS sends simplified shapes' holes as polygons of their own, which would fill a
// forest's private inholdings in.) null when nothing is left of the shape
export function ringsToPolygons(rings) {
  const area = r => { let a = 0; for (let i = 1; i < r.length; i++) a += (r[i - 1][0] - r[0][0]) * (r[i][1] - r[0][1]) - (r[i][0] - r[0][0]) * (r[i - 1][1] - r[0][1]); return a / 2; };
  const box = r => { let w = Infinity, s = Infinity, e = -Infinity, n = -Infinity; for (const [x, y] of r) { if (x < w) w = x; if (x > e) e = x; if (y < s) s = y; if (y > n) n = y; } return [w, s, e, n]; };
  const inRing = ([x, y], r) => { let c = false; for (let i = 0, j = r.length - 1; i < r.length; j = i++) if ((r[i][1] > y) !== (r[j][1] > y) && x < (r[j][0] - r[i][0]) * (y - r[i][1]) / (r[j][1] - r[i][1]) + r[i][0]) c = !c; return c; };
  const all = (rings || []).map(r => ({r, a: area(r), b: box(r)})).filter(x => x.r.length > 3 && x.a);
  const outer = all.filter(x => x.a < 0).sort((p, q) => q.a - p.a).map(x => ({...x, holes: []}));
  for (const h of all) if (h.a > 0) {
    // a hole can touch the ring around it, so most of the middles of its sides decide
    const mid = h.r.slice(1).map((p, i) => [(p[0] + h.r[i][0]) / 2, (p[1] + h.r[i][1]) / 2]);
    const o = outer.find(x => -x.a >= h.a && x.b[0] <= h.b[0] && x.b[1] <= h.b[1] && x.b[2] >= h.b[2] && x.b[3] >= h.b[3] && mid.filter(p => inRing(p, x.r)).length * 2 > mid.length);
    if (o) o.holes.push(h.r);
  }
  return outer.length ? {type: 'MultiPolygon', coordinates: outer.map(o => [o.r, ...o.holes].map(r => r.slice().reverse()))} : null;
}

// a ring cut to the box, one side at a time
function inBox(ring) {
  let r = ring;
  for (const [i, at, sign] of [[0, BBOX[0], 1], [1, BBOX[1], 1], [0, BBOX[2], -1], [1, BBOX[3], -1]]) {
    const out = [], ok = p => (p[i] - at) * sign >= 0;
    for (let k = 1; k < r.length; k++) {
      const a = r[k - 1], b = r[k], t = (at - a[i]) / (b[i] - a[i]);
      if (ok(a)) out.push(a);
      if (ok(a) !== ok(b)) out.push(i ? [a[0] + t * (b[0] - a[0]), at] : [at, a[1] + t * (b[1] - a[1])]);
    }
    if (out.length) out.push(out[0]);
    r = out;
  }
  return r;
}
// a polygon's area inside Colorado's box (the archive holds no more of it) in square meters, near enough to tell a sliver from land
export function squareMeters(g) {
  let a = 0;
  for (const p of g.coordinates) p.map(inBox).forEach((r, i) => {
    if (!r.length) return;
    let s = 0;
    for (let k = 1; k < r.length; k++) s += (r[k - 1][0] - r[0][0]) * (r[k][1] - r[0][1]) - (r[k][0] - r[0][0]) * (r[k - 1][1] - r[0][1]);
    a += (i ? -1 : 1) * Math.abs(s) / 2 * 111320 ** 2 * Math.cos(r[0][1] * Math.PI / 180);
  });
  return a;
}
// the records (by id) a layer has in a finished archive's deepest zoom
export async function idsIn(file, layer) {
  const ar = new Archive(fileReader(file)), h = await ar.header(), ids = new Set();
  for await (const raw of ar.tiles(h.maxZoom)) { const L = decodeTile(raw)[layer]; if (L) for (const f of L.features) ids.add(f.id); }
  return ids;
}

// Joins a layer's lines end to end where they share an end point and every property (and minimum zoom), so a road is one line the app can
// label once per stretch instead of once per segment between intersections. At a junction it carries on along any one matching segment.
// Reads and rewrites the line-delimited file; returns how many lines are left.
export async function mergeLines(file) {
  const groups = new Map();
  for await (const s of readline.createInterface({input: createReadStream(file), crlfDelay: Infinity})) {
    if (!s) continue;
    const f = JSON.parse(s), g = f.geometry;
    const parts = g.type === 'LineString' ? [g.coordinates] : g.type === 'MultiLineString' ? g.coordinates : [];
    const key = JSON.stringify([f.properties, f.tippecanoe || null]);
    let grp = groups.get(key);
    if (!grp) groups.set(key, grp = {props: f.properties, tc: f.tippecanoe, lines: []});
    for (const c of parts) if (c.length > 1) grp.lines.push(c);
  }
  const tmp = `${file}.merged`, fd = openSync(tmp, 'w');
  let n = 0, buf = '';
  for (const {props, tc, lines} of groups.values()) {
    for (const c of chainLines(lines)) {
      buf += JSON.stringify({type: 'Feature', properties: props, ...(tc ? {tippecanoe: tc} : {}), geometry: {type: 'LineString', coordinates: c}}) + '\n';
      n++;
      if (buf.length > 1 << 20) { writeSync(fd, buf); buf = ''; }
    }
  }
  writeSync(fd, buf);
  closeSync(fd);
  renameSync(tmp, file);
  return n;
}
export function chainLines(lines) {
  const at = new Map(), used = new Uint8Array(lines.length), k = c => `${c[0]},${c[1]}`;
  lines.forEach((c, i) => { for (const e of [k(c[0]), k(c[c.length - 1])]) (at.get(e) || at.set(e, []).get(e)).push(i); });
  const next = e => { for (const j of at.get(e) || []) if (!used[j]) return j; return -1; };
  const out = [];
  for (let i = 0; i < lines.length; i++) {
    if (used[i]) continue;
    used[i] = 1;
    let cur = lines[i].slice();
    for (const fwd of [true, false]) {
      for (;;) {
        const end = fwd ? cur[cur.length - 1] : cur[0], j = next(k(end));
        if (j < 0) break;
        used[j] = 1;
        let c = lines[j];
        if (fwd) { if (k(c[0]) !== k(end)) c = c.slice().reverse(); cur = cur.concat(c.slice(1)); }
        else { if (k(c[c.length - 1]) !== k(end)) c = c.slice().reverse(); cur = c.slice(0, -1).concat(cur); }
      }
    }
    out.push(cur);
  }
  return out;
}

// Roads the source holds twice with different dates: two records of one road number in one ranger district, at least TWICE meters of each lying
// along the other (within 12 m), that don't open to the same vehicles on the same days. That is what an old copy of a district's roads left in the
// service looks like (see MVUMWHERE); one road's separate stretches only meet end to end. Reads the line-delimited file; returns [{district, id}].
const TWICE = 50;
export async function roadsTwice(file) {
  const groups = new Map(), text = v => String(v == null ? '' : v).trim();
  for await (const s of readline.createInterface({input: createReadStream(file), crlfDelay: Infinity})) {
    if (!s) continue;
    const {properties: p, geometry: g} = JSON.parse(s), id = text(p.id);
    const lines = g.type === 'LineString' ? [g.coordinates] : g.type === 'MultiLineString' ? g.coordinates : [];
    if (!id || !lines.length) continue;
    const district = [text(p.forestname), text(p.districtname)].filter(Boolean).join(', ') || 'no district', key = JSON.stringify([district, id]);
    const dates = JSON.stringify(['passengervehicle', 'highclearancevehicle', 'atv', 'motorcycle'].map(v => [text(p[v]), text(p[`${v}_datesopen`])]));
    (groups.get(key) || groups.set(key, {district, id, roads: []}).get(key)).roads.push({dates, lines});
  }
  return [...groups.values()].filter(({roads}) => roads.some((a, i) => roads.slice(i + 1).some(b => a.dates !== b.dates && Math.min(metersAlong(a.lines, b.lines), metersAlong(b.lines, a.lines)) >= TWICE)))
    .map(({district, id}) => ({district, id}));
}
// how many meters of the first lines lie within 12 m of the second, measured every 20 m or so
function metersAlong(A, B) {
  const kx = 111320 * Math.cos(A[0][0][1] * Math.PI / 180), ky = 111320;
  const sides = lines => lines.flatMap(c => c.slice(1).map((p, i) => [c[i][0] * kx, c[i][1] * ky, p[0] * kx, p[1] * ky])), other = sides(B);
  const near = (x, y) => other.some(([x0, y0, x1, y1]) => {
    const dx = x1 - x0, dy = y1 - y0, n = dx * dx + dy * dy, t = n ? Math.max(0, Math.min(1, ((x - x0) * dx + (y - y0) * dy) / n)) : 0;
    return Math.hypot(x - x0 - t * dx, y - y0 - t * dy) < 12;
  });
  let m = 0;
  for (const [x0, y0, x1, y1] of sides(A)) {
    const len = Math.hypot(x1 - x0, y1 - y0), n = Math.max(1, Math.ceil(len / 20));
    for (let i = 0; i < n; i++) if (near(x0 + (x1 - x0) * (i + 0.5) / n, y0 + (y1 - y0) * (i + 0.5) / n)) m += len / n;
  }
  return m;
}

// the page at the site's address: what each archive holds, where it comes from, and the terms
function page(m) {
  const esc = s => String(s).replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'})[c]);
  const rows = Object.values(m.archives).map(a => `<tr><td><a href="${esc(a.file)}">${esc(a.file)}</a></td><td><b>${esc(a.title)}</b><br>${esc(a.about)}</td>` +
    `<td>${(a.bytes / 1e6).toFixed(1)} MB</td><td>${a.minzoom}–${a.maxzoom}</td><td>${Object.entries(a.layers).map(([l, v]) => `${esc(l)}&nbsp;(${v.count.toLocaleString('en-US')})`).join(', ')}</td>` +
    `<td>${esc(a.attribution)}</td><td>${esc(a.built.slice(0, 10))}</td></tr>`).join('\n');
  const gone = Object.entries(m.status).filter(([, s]) => s.state === 'missing').map(([n, s]) => `<li>${esc(n)}: ${esc(s.why || 'not built')}</li>`).join('');
  return `<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Reel Estate map tiles</title>
<style>body{font:15px/1.5 system-ui,sans-serif;margin:2rem auto;max-width:76rem;padding:0 1rem;color:#1f2933}table{border-collapse:collapse;width:100%}
td,th{border-bottom:1px solid #d9e2ec;padding:.45rem .6rem;text-align:left;vertical-align:top}th{background:#f0f4f8}code{background:#f0f4f8;padding:0 .25rem}</style></head>
<body><h1>Reel Estate map tiles</h1>
<p>PMTiles archives of Colorado's static map layers for <a href="https://greg-koch1.github.io/Reel-Estate/">Reel Estate</a>, rebuilt every Monday from the agencies' public map services.
Built ${esc(m.built)}. The app reads <a href="tiles.json"><code>tiles.json</code></a>; archive names carry their build date and time (UTC).</p>
<table><thead><tr><th>File</th><th>Contents</th><th>Size</th><th>Zooms</th><th>Layers (features)</th><th>Source</th><th>Data from</th></tr></thead><tbody>
${rows}
</tbody></table>${gone ? `<p>Not available this week:</p><ul>${gone}</ul>` : ''}
<h2>Sources and terms</h2>
<ul><li>Streams: USGS NHDPlus High Resolution, public domain. Stream temperatures: USDA Forest Service NorWeST.</li>
<li>Trails and roads: USDA Forest Service trails and Motor Vehicle Use Map, National Park Service trails, USGS National Digital Trails.</li>
<li>Land status: Bureau of Land Management Surface Management Agency data, public domain. Boundaries here are simplified to about 2 m. BLM: these data are neither legal documents nor land surveys.</li>
<li>Federal land names: ${esc(ARCHIVES.fedland.attribution)}. Public domain.</li>
<li>Habitat, special regulations, public access properties and wildlife: Colorado Parks and Wildlife. ${esc(CPW_NOTE)}</li>
<li>Road names and route numbers: USGS National Transportation Dataset, public domain.</li></ul>
<p>Built by <a href="https://github.com/greg-koch1/reel-estate-tiles">github.com/greg-koch1/reel-estate-tiles</a>.</p>
</body></html>
`;
}

if (process.argv[1] && fileURLToPath(import.meta.url) === realpathSync(path.resolve(process.argv[1]))) {
  const arg = k => { const i = process.argv.indexOf(k); return i > 0 ? process.argv[i + 1] : undefined; };
  const m = await run({out: arg('--out') || '_site', site: arg('--site') || SITE, only: arg('--only') ? arg('--only').split(',').map(s => s.trim()).filter(Boolean) : null});
  if (!Object.keys(m.archives).length) process.exitCode = 1;
}
