// Stand-ins for the agencies' ArcGIS services and for the published tiles site, for the offline tests. The features are a handful per
// layer around Big South trailhead (40.62808, -105.80445) plus a few far away, with the fields the real services return.
import {readFileSync, existsSync} from 'node:fs';
import path from 'node:path';
import {ARCHIVES, WILD, PADUS_SPOT, MVUMWHERE} from '../build/tiles.mjs';

export const SPOT = [-105.80445, 40.62808];
const box = ([x, y], r, props) => ({props, geometry: {type: 'Polygon', coordinates: [[[x - r, y - r], [x + r, y - r], [x + r, y + r], [x - r, y + r], [x - r, y - r]]]}});
const line = (coords, props) => ({props, geometry: {type: 'LineString', coordinates: coords}});
const point = (c, props) => ({props, geometry: {type: 'Point', coordinates: c}});
const shape = {Shape_Length: 0.0123};
// a road as USGS's transportation service stores it: every route and name field, most of them empty
const road = p => ({permanent_identifier: '{ABC}', interstate: null, us_route: null, state_route: null, interstate_a: null, us_route_a: null, state_route_a: null,
  county_route: null, federal_lands_route: null, name: null, mtfcc_code: 'S1400', ...p});
// a trail as USGS's transportation service stores it. Who maintains it isn't who sent it in: the build must go by the second
export const usgsTrail = p => ({name: null, trailnumber: null, trailtype: 'Terra Trail', hikerpedestrian: 'Y', packsaddle: 'N', bicycle: 'Y', motorcycle: 'N', ohvover50inches: 'N', lengthmiles: 1.2,
  primarytrailmaintainer: 'USFS', sourceoriginator: 'Bureau of Land Management', ...p});

// a road as the Forest Service's Motor Vehicle Use Map service stores it
const LONGDRAW = [[-105.805, 40.627], [-105.81, 40.63]];
export const mvumRoad = p => ({name: 'LONG DRAW', id: '156.0', symbol: '4', mvum_symbol_name: 'Roads open to highway legal vehicles only, Seasonal', seasonal: 'seasonal',
  passengervehicle: 'open', passengervehicle_datesopen: '07/01-11/30', highclearancevehicle: 'open', highclearancevehicle_datesopen: '07/01-11/30', atv: null, atv_datesopen: null,
  motorcycle: null, motorcycle_datesopen: null, operationalmaintlevel: '3 - SUITABLE FOR PASSENGER CARS', surfacetype: 'AGG - CRUSHED AGGREGATE OR GRAVEL',
  sbs_symbol_name: 'Gravel Road, Suitable for Passenger Car', districtname: 'Canyon Lakes Ranger District', forestname: 'Arapaho and Roosevelt National Forests', securityid: '0210', ...p});

// features per layer id (url's last part identifies the layer); props as the service stores them
export function layers() {
  const L = {
    flowlines: [
      line([[-105.86, 40.58], [-105.8044, 40.6285], [-105.75, 40.66]], {gnis_name: 'Cache la Poudre River', fcode: 46006, slope: 0.0121, qama: 120.5, streamorde: 5}),
      line([[-105.8050, 40.6300], [-105.8100, 40.6350]], {gnis_name: null, fcode: 46003, slope: 0.08, qama: 0.4, streamorde: 1}),
      // crosses the listing grid's line at -105.6, so two cells list it
      line([[-105.7, 40.60], [-105.5, 40.62]], {gnis_name: 'Grid Creek', fcode: 46006, slope: 0.02, qama: 6.1, streamorde: 3}),
      line([[-108.5, 39.1], [-108.4, 39.15]], {gnis_name: 'Colorado River', fcode: 46006, slope: 0.001, qama: 4000, streamorde: 7}),
      line([[-106.9, 38.9], [-106.85, 38.95]], {gnis_name: null, fcode: 46006, slope: 0.01, qama: 30, streamorde: 4})
    ],
    temps: [
      line([[-105.83, 40.61], [-105.8044, 40.6285], [-105.78, 40.64]], {s1_93_11: 11.8, gnis_name: 'Cache la Poudre River'}),
      line([[-106.9, 38.9], [-106.85, 38.95]], {s1_93_11: 9.4, gnis_name: null}),
      line([[-107.0, 39.0], [-107.1, 39.1]], {s1_93_11: -9999, gnis_name: 'No Model Creek'})
    ],
    // a trail and a snow route
    usfs: [line([[-105.8046, 40.6281], [-105.81, 40.62], [-105.83, 40.60]], {trail_name: 'BIG SOUTH', trail_no: '944', trail_type: 'TERRA', trail_class: '3', allowed_terra_use: '1', gis_miles: 6.8}),
      line([[-105.8046, 40.6281], [-105.80, 40.62]], {trail_name: 'BIG SOUTH WINTER', trail_no: '944S', trail_type: 'SNOW', trail_class: '2', allowed_terra_use: null, gis_miles: 1})],
    nps: [line([[-105.68, 40.34], [-105.66, 40.35]], {TRLNAME: 'Bear Lake Trail', TRLCLASS: 'Class 4', TRLUSE: 'Hiker', UNITNAME: 'Rocky Mountain National Park', SEASONAL: 'No', SEASDESC: null}),
      line([[-105.64, 40.31], [-105.62, 40.30]], {TRLNAME: 'Glacier Gorge Trail', TRLCLASS: 'Class 4', TRLUSE: 'Hiker', UNITNAME: 'Rocky Mountain National Park', SEASONAL: 'No', SEASDESC: null}),
      line([[-108.49, 37.18], [-108.48, 37.17]], {TRLNAME: 'Petroglyph Point Trail', TRLCLASS: 'Class 3', TRLUSE: 'Hiker', UNITNAME: 'Mesa Verde National Park', SEASONAL: 'Yes', SEASDESC: 'Closed in winter'})],
    // BLM trails, one with no shape; then what the build leaves out: second copies of the Forest Service's and Park Service's trails, and a snow route
    tnm: [...Array.from({length: 20}, (_, i) => i === 7 ? {props: usgsTrail({name: 'Lost Line'}), geometry: null}
      : line([[-105.5 + i * 0.01, 40.2], [-105.49 + i * 0.01, 40.21]], usgsTrail({name: `Trail ${i}`, trailnumber: String(100 + i)}))),
      line([[-105.8046, 40.6281], [-105.81, 40.62]], usgsTrail({name: 'Big South', trailnumber: '944', sourceoriginator: 'U.S. Forest Service'})),
      line([[-105.8046, 40.6282], [-105.81, 40.63]], usgsTrail({name: 'Bear Lake Trail', sourceoriginator: 'National Park Service'})),
      line([[-105.8046, 40.6283], [-105.80, 40.63]], usgsTrail({name: 'Cameron Pass Ski Trail', trailtype: 'Snow Trail', sourceoriginator: 'Colorado Parks and Wildlife'}))],
    // Long Draw Road, and the old copy of it the Forest Service's service held in December 2026, open all year and there twice
    mvum: [line(LONGDRAW, mvumRoad({})), ...[1, 2].map(() => line(LONGDRAW, mvumRoad({securityid: 'clrd', passengervehicle_datesopen: '01/01-12/31', highclearancevehicle_datesopen: '01/01-12/31'})))],
    sma: [
      // national forest around the spot, with a hole (an inholding) to the north-east
      {props: {ADMIN_AGENCY_CODE: 'USFS', ADMIN_UNIT_NAME: 'Canyon Lakes Ranger District'}, geometry: {type: 'Polygon', coordinates: [
        [[-105.95, 40.50], [-105.65, 40.50], [-105.65, 40.75], [-105.95, 40.75], [-105.95, 40.50]],
        [[-105.79, 40.64], [-105.76, 40.64], [-105.76, 40.66], [-105.79, 40.66], [-105.79, 40.64]]]}},
      box([-108.6, 39.0], 0.2, {ADMIN_AGENCY_CODE: 'BLM', ADMIN_UNIT_NAME: 'Grand Junction Field Office'})
    ],
    // PAD-US: a wilderness over part of the forest around the spot; the forest has an inholding (a hole), an island of forest inside it and a
    // second part to the south-west. Two records of one hatchery, a field office reaching past the state line, and a one-acre unit
    fedland: [
      {props: {FeatClass: 'Fee', Mang_Name: 'USFS', Des_Tp: 'NF', Unit_Nm: 'Roosevelt National Forest'}, geometry: {type: 'MultiPolygon', coordinates: [
        [[[-105.95, 40.50], [-105.65, 40.50], [-105.65, 40.75], [-105.95, 40.75], [-105.95, 40.50]], [[-105.79, 40.64], [-105.79, 40.66], [-105.76, 40.66], [-105.76, 40.64], [-105.79, 40.64]]],
        [[[-105.777, 40.648], [-105.773, 40.648], [-105.773, 40.652], [-105.777, 40.652], [-105.777, 40.648]]],
        [[[-106.10, 40.40], [-106.05, 40.40], [-106.05, 40.45], [-106.10, 40.45], [-106.10, 40.40]]]]}},
      box([-105.8044, 40.6285], 0.02, {FeatClass: 'Designation', Mang_Name: 'USFS', Des_Tp: 'WA', Unit_Nm: 'Comanche Peak  Wilderness Area'}),
      box([-106.42, 39.215], 0.004, {FeatClass: 'Fee', Mang_Name: 'FWS', Des_Tp: 'FOTH', Unit_Nm: 'Leadville National Fish Hatchery'}),
      box([-106.42, 39.215], 0.004, {FeatClass: 'Fee', Mang_Name: 'FWS', Des_Tp: 'FOTH', Unit_Nm: 'Leadville National Fish Hatchery'}),
      box([-107.2, 41.2], 0.4, {FeatClass: 'Fee', Mang_Name: 'BLM', Des_Tp: 'PUB', Unit_Nm: 'Rawlins Field Office'}),
      box([-107.14, 39.83], 0.0003, {FeatClass: 'Designation', Mang_Name: 'BLM', Des_Tp: 'WSA', Unit_Nm: 'Hack Lake Wilderness Study Area'})
    ],
    cutthroat: [box([-105.8044, 40.6285], 0.003, {OBJECTID: 11})],
    native: [box([-106.9, 38.9], 0.01, {OBJECTID: 12})],
    cpw_land: [box([-105.183, 40.633], 0.01, {PropName: 'Watson Lake SWA', PropType: 'SWA', CPW_URL: 'https://cpw.state.co.us/swa/watson-lake'})],
    regs_streams: [line([[-105.83, 40.61], [-105.8044, 40.6286]], {OBJECTID: 1, WATERNAME: 'Cache la Poudre River', REGULATION: 'Artificial flies and lures only', ...shape})],
    regs_lakes: [box([-105.9, 40.55], 0.01, {OBJECTID: 2, WATERNAME: 'Chambers Lake', REGULATION: 'Bag limit 2', Shape_Area: 0.0001, ...shape})],
    regs_properties: [box([-105.183, 40.633], 0.005, {OBJECTID: 3, PROP_NAME: 'Watson Lake', REGULATION: 'No boats'})],
    regs_ends: [point([-105.83, 40.61], {OBJECTID: 4, ORIG_FID: 40, LOC_ID: 'P12', ANGLE: 35}), point([-105.8044, 40.6286], {OBJECTID: 5, ORIG_FID: 41, LOC_ID: 'P12', ANGLE: 210})],
    // USGS transportation: an interstate in two segments, a business route, a US highway named only by its number
    tnm29: [line([[-104.99, 40.50], [-104.99, 40.55]], road({name: 'I- 25', interstate: '25', interstate_a: '25'})),
      line([[-104.99, 40.55], [-104.99, 40.60]], road({name: 'I- 25', interstate: '25', interstate_a: '25'}))],
    tnm30: [line([[-104.80, 39.90], [-104.80, 39.95]], road({name: 'Business 25', interstate: 'Bus,25', interstate_a: 'Bus,25'})),
      line([[-105.08, 40.55], [-105.08, 40.60]], road({name: 'US Hwy 287', us_route: '287,34', us_route_a: '287'}))],
    // CO 14 up the canyon past the spot, in three segments (the middle one stored backwards), and an unnumbered connecting road
    tnm31: [line([[-105.83, 40.62], [-105.81, 40.625]], road({name: 'Poudre Canyon Hwy', state_route: '14', state_route_a: '14'})),
      line([[-105.80, 40.632], [-105.81, 40.625]], road({name: 'Poudre Canyon Hwy', state_route: '14', state_route_a: '14'})),
      line([[-105.80, 40.632], [-105.78, 40.64]], road({name: 'Poudre Canyon Hwy', state_route: '14', state_route_a: '14'})),
      line([[-105.81, 40.62], [-105.80, 40.61]], road({name: 'Long Draw Rd'}))],
    // a county road crossing the listing grid's line at -105.5 (listed by two cells), a road with no name, an all-capitals name
    tnm32: [line([[-105.52, 40.62], [-105.48, 40.63]], road({name: 'Co Rd 63E'})), line([[-105.805, 40.629], [-105.806, 40.631]], road({name: null})),
      line([[-105.803, 40.627], [-105.801, 40.626]], road({name: 'RABBIT GULCH'}))],
    // a Forest Service road with only its number
    tnm35: [line([[-105.807, 40.628], [-105.81, 40.632]], road({name: null, federal_lands_route: '156.0'}))]
  };
  WILD.forEach((lid, k) => {
    const at = lid === 33 ? SPOT : [-108.5 + (k % 11) * 0.5, 37.5 + Math.floor(k / 11)];
    L[`wild${lid}`] = [box(at, lid === 33 ? 0.05 : 0.02, {FID: k + 1, ACTIVITYCO: lid === 34 || lid === 40 ? 'EHC' : null})];
    if (lid === 34 || lid === 40) L[`wild${lid}`].push(box([at[0] + 0.1, at[1]], 0.02, {FID: 99, ACTIVITYCO: 'MDHC'}));
  });
  // the GeoPlatform copy of the Park Service trails: the same trails, numbered its own way
  L.nps_backup = L.nps.map(f => ({...f}));
  for (const k in L) L[k].forEach((f, i) => { f.id = i + 1; });
  L.nps_backup.forEach((f, i) => { f.id = 101 + i; });
  return L;
}

// layer service url → fixture key
export function urls() {
  const m = {};
  for (const A of Object.values(ARCHIVES)) for (const L of A.layers) {
    if (L.parts) for (const P of L.parts) m[P.url] = P.props && P.props.lid ? `wild${P.props.lid}` : `tnm${P.url.split('/').pop()}`;
    else m[L.url] = L.id;
    if (L.backup) m[L.backup] = `${L.id}_backup`;
  }
  return m;
}

const WHERE = {
  [PADUS_SPOT]: () => true,
  '1=1': () => true,
  's1_93_11 > -50': p => p.s1_93_11 > -50,
  // SQL's <> is never true of an empty value, which is why the filter names it
  [MVUMWHERE]: p => p.securityid == null || p.securityid !== 'clrd',
  "trail_type='TERRA'": p => p.trail_type === 'TERRA',
  "sourceoriginator NOT IN ('U.S. Forest Service','National Park Service') AND trailtype <> 'Snow Trail'": p => !['U.S. Forest Service', 'National Park Service'].includes(p.sourceoriginator) && p.trailtype !== 'Snow Trail',
  "ACTIVITYCO IS NULL OR ACTIVITYCO NOT LIKE 'MD%'": p => p.ACTIVITYCO == null || !String(p.ACTIVITYCO).startsWith('MD')
};
function bbox(g) {
  const b = [Infinity, Infinity, -Infinity, -Infinity];
  const walk = c => { if (typeof c[0] === 'number') { b[0] = Math.min(b[0], c[0]); b[1] = Math.min(b[1], c[1]); b[2] = Math.max(b[2], c[0]); b[3] = Math.max(b[3], c[1]); } else c.forEach(walk); };
  walk(g.coordinates);
  return b;
}

// a shape as Esri JSON has it: every ring in one list, outer rings clockwise and holes counter-clockwise, the holes first here
function esriRings(g) {
  const ccw = r => r.slice(1).reduce((a, p, i) => a + r[i][0] * p[1] - p[0] * r[i][1], 0) > 0, turn = (r, want) => (ccw(r) === want ? r : r.slice().reverse());
  const polys = g.type === 'MultiPolygon' ? g.coordinates : [g.coordinates];
  return [...polys.flatMap(p => p.slice(1).map(r => turn(r, true))), ...polys.map(p => turn(p[0], false))];
}

// fetch for the ArcGIS services. opt.busy: {key: n}, the next n requests to it answer 429, in turn as ArcGIS Online does (inside an ordinary
// answer) and as a plain HTTP status; opt.short: {key: n}, it counts n more records than it has; opt.cut: {key: true}, it leaves the last record out of a
// batch; opt.vanish: {key: ids}, records whose shape simplifying takes away. opt.fail: {key: HTTP status, or an ArcGIS error message, or {times, status}}; opt.only: {key: ids kept};
// opt.heavy: {key: {ids, width}}: a gateway timeout (504) for asking more features at once, or listing a wider box, than that
export function arcgis(data, opt = {}) {
  const byUrl = urls(), log = [], tries = {};
  const f = async (url, init = {}) => {
    const u = new URL(url), base = u.origin + u.pathname.replace(/\/query$/, ''), key = byUrl[base];
    const q = init.method === 'POST' ? new URLSearchParams(init.body) : u.searchParams;
    log.push({key, url, method: init.method || 'GET', where: q.get('where'), ids: q.get('objectIds'), outFields: q.get('outFields'), idsOnly: q.get('returnIdsOnly') === 'true', whole: !q.has('maxAllowableOffset')});
    if (!key) return new Response('no such layer', {status: 404});
    const fail = opt.fail && opt.fail[key];
    if (fail != null) {
      tries[key] = (tries[key] || 0) + 1;
      if (typeof fail === 'number') return new Response('service down', {status: fail});
      if (typeof fail === 'string') return Response.json({error: {code: 400, message: fail}});
      if (tries[key] <= fail.times) return new Response('busy', {status: fail.status});
    }
    if (opt.busy && opt.busy[key] > 0) return opt.busy[key]-- % 2 ? new Response('busy', {status: 429}) : Response.json({error: {code: 429, message: 'Unable to perform operation. Too many large geometry non-cacheable requests.'}});
    const heavy = opt.heavy && opt.heavy[key];
    if (heavy && heavy.ids && q.get('objectIds') && q.get('objectIds').split(',').length > heavy.ids) return new Response('gateway timeout', {status: 504});
    if (heavy && heavy.width && q.get('geometry')) { const [w, , e] = q.get('geometry').split(',').map(Number); if (e - w > heavy.width) return new Response('gateway timeout', {status: 504}); }
    if (!u.pathname.endsWith('/query')) return Response.json({name: key, maxRecordCount: 2000, ...(key === 'cpw_land' || key.startsWith('wild') ? {editingInfo: {lastEditDate: Date.UTC(2026, 10, 30)}} : {})});
    const test = WHERE[q.get('where') || '1=1'];
    if (!test) return Response.json({error: {code: 400, message: `unknown where: ${q.get('where')}`}});
    let feats = data[key].filter(x => test(x.props));
    if (opt.only && opt.only[key]) feats = feats.filter(x => opt.only[key].includes(x.id));
    if (q.get('returnCountOnly') === 'true') return Response.json({count: feats.length + ((opt.short && opt.short[key]) || 0)});
    if (q.get('returnIdsOnly') === 'true') {
      const [w, s, e, n] = q.get('geometry').split(',').map(Number);
      const hit = x => { if (!x.geometry || !x.geometry.coordinates.flat().length) return true; const b = bbox(x.geometry); return b[0] <= e && b[2] >= w && b[1] <= n && b[3] >= s; };
      return Response.json({objectIdFieldName: 'OBJECTID', objectIds: feats.filter(hit).map(x => x.id)});
    }
    const ids = new Set(q.get('objectIds').split(',').map(Number)), out = q.get('outFields');
    const pick = p => (out === '*' ? {...p} : Object.fromEntries(out.split(',').filter(k => k in p).map(k => [k, p[k]])));
    if (q.get('f') === 'json') {
      const got = feats.filter(x => ids.has(x.id));
      if (opt.cut && opt.cut[key]) got.pop();
      const gone = x => q.has('maxAllowableOffset') && opt.vanish && opt.vanish[key] && opt.vanish[key].includes(x.id);
      return Response.json({features: got.map(x => ({attributes: pick({OBJECTID: x.id, ...x.props}), geometry: {rings: gone(x) ? [] : esriRings(x.geometry).filter(r => r.length)}}))});
    }
    return Response.json({type: 'FeatureCollection', features: feats.filter(x => ids.has(x.id)).map(x => ({type: 'Feature', id: x.id, properties: pick(x.props), geometry: x.geometry}))});
  };
  f.log = log;
  return f;
}

// fetch for a published tiles site, served from a folder (or nothing)
export function site(base, dir) {
  return async url => {
    if (!dir) return new Response('not found', {status: 404});
    const file = path.join(dir, decodeURIComponent(new URL(url).pathname.slice(new URL(base).pathname.length)));
    if (!existsSync(file)) return new Response('not found', {status: 404});
    return new Response(readFileSync(file));
  };
}
export const both = (base, a, b) => (url, init) => (url.startsWith(base) ? b(url, init) : a(url, init));
