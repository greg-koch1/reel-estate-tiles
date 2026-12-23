// A small reader for PMTiles v3 archives and Mapbox vector tiles (MVT 2.1), for the build's own checks: the zooms of what tippecanoe
// made, the browser check after each deploy, and the tests. Reads through any function that returns the bytes of a range, so the same
// code reads a local file or ranges a browser fetched from the site.
import {gunzipSync} from 'node:zlib';
import {openSync, readSync, closeSync} from 'node:fs';

export const HEADER_BYTES = 127;
const TILE_TYPES = ['unknown', 'mvt', 'png', 'jpeg', 'webp', 'avif'];

// ---------- varints ----------
export function varint(buf, st) {
  let r = 0, s = 0, b;
  do {
    if (st.pos >= buf.length) throw new Error('varint runs past the end');
    b = buf[st.pos++];
    r += (b & 0x7f) * 2 ** s;
    s += 7;
  } while (b & 0x80 && s < 70);
  return r;
}
function varintBig(buf, st) {
  let r = 0n, s = 0n, b;
  do {
    if (st.pos >= buf.length) throw new Error('varint runs past the end');
    b = buf[st.pos++];
    r |= BigInt(b & 0x7f) << s;
    s += 7n;
  } while (b & 0x80 && s < 70n);
  return r;
}

// ---------- tile ids: every tile of the zooms above, then the tile's place on the zoom's Hilbert curve ----------
export function zxyToTileId(z, x, y) {
  if (!(z >= 0 && z <= 26)) throw new Error(`zoom ${z} out of range`);
  const n = 2 ** z;
  if (x < 0 || y < 0 || x >= n || y >= n) throw new Error(`tile ${z}/${x}/${y} is outside zoom ${z}`);
  let d = 0, tx = x, ty = y;
  for (let s = n / 2; s >= 1; s /= 2) {
    const rx = tx & s ? 1 : 0, ry = ty & s ? 1 : 0;
    d += s * s * ((3 * rx) ^ ry);
    if (ry === 0) {
      if (rx === 1) { tx = n - 1 - tx; ty = n - 1 - ty; }
      [tx, ty] = [ty, tx];
    }
  }
  return (4 ** z - 1) / 3 + d;
}
export function tileIdToZxy(id) {
  let acc = 0;
  for (let z = 0; z <= 26; z++) {
    const count = 4 ** z;
    if (id < acc + count) {
      let t = id - acc, x = 0, y = 0;
      for (let s = 1; s < 2 ** z; s *= 2) {
        const rx = Math.floor(t / 2) % 2, ry = (t % 2) ^ rx;
        if (ry === 0) {
          if (rx === 1) { x = s - 1 - x; y = s - 1 - y; }
          [x, y] = [y, x];
        }
        x += s * rx; y += s * ry;
        t = Math.floor(t / 4);
      }
      return [z, x, y];
    }
    acc += count;
  }
  throw new Error(`tile id ${id} is too large`);
}

// ---------- header and directories ----------
export function parseHeader(buf) {
  if (buf.length < HEADER_BYTES) throw new Error(`header is ${buf.length} bytes, not ${HEADER_BYTES}`);
  const magic = String.fromCharCode(...buf.subarray(0, 7));
  if (magic !== 'PMTiles') throw new Error(`not a PMTiles archive (starts "${magic.replace(/[^\x20-\x7e]/g, '?')}")`);
  const v = new DataView(buf.buffer, buf.byteOffset, HEADER_BYTES), u64 = o => Number(v.getBigUint64(o, true)), e7 = o => v.getInt32(o, true) / 1e7;
  const h = {
    version: buf[7], rootDirectoryOffset: u64(8), rootDirectoryLength: u64(16), metadataOffset: u64(24), metadataLength: u64(32),
    leafDirectoryOffset: u64(40), leafDirectoryLength: u64(48), tileDataOffset: u64(56), tileDataLength: u64(64),
    addressedTiles: u64(72), tileEntries: u64(80), tileContents: u64(88), clustered: buf[96] === 1, internalCompression: buf[97],
    tileCompression: buf[98], tileType: TILE_TYPES[buf[99]] || String(buf[99]), minZoom: buf[100], maxZoom: buf[101],
    bounds: [e7(102), e7(106), e7(110), e7(114)], centerZoom: buf[118], center: [e7(119), e7(123)]
  };
  if (h.version !== 3) throw new Error(`PMTiles version ${h.version}; this reader knows version 3`);
  return h;
}
export function readDirectory(buf) {
  const st = {pos: 0}, n = varint(buf, st), entries = [];
  let last = 0;
  for (let i = 0; i < n; i++) { last += varint(buf, st); entries.push({tileId: last, offset: 0, length: 0, runLength: 1}); }
  for (let i = 0; i < n; i++) entries[i].runLength = varint(buf, st);
  for (let i = 0; i < n; i++) entries[i].length = varint(buf, st);
  for (let i = 0; i < n; i++) {
    const o = varint(buf, st);
    entries[i].offset = o === 0 && i > 0 ? entries[i - 1].offset + entries[i - 1].length : o - 1;
  }
  return entries;
}
// the entry holding a tile id: a run of tiles, or a leaf directory (run length 0) to look in next
export function findEntry(entries, id) {
  let lo = 0, hi = entries.length - 1;
  while (lo <= hi) {
    const k = (lo + hi) >> 1, c = id - entries[k].tileId;
    if (c > 0) lo = k + 1; else if (c < 0) hi = k - 1; else return entries[k];
  }
  if (hi >= 0 && (entries[hi].runLength === 0 || id - entries[hi].tileId < entries[hi].runLength)) return entries[hi];
  return null;
}
function inflate(buf, how, what) {
  if (how === 1) return buf;
  if (how === 2) return new Uint8Array(gunzipSync(buf));
  throw new Error(`${what} compression ${how} is not supported here`);
}

// an archive read through read(offset, length) → Uint8Array
export class Archive {
  constructor(read) { this.read = read; this.dirs = new Map(); }
  async header() {
    if (!this.h) this.h = parseHeader(await this.read(0, HEADER_BYTES));
    return this.h;
  }
  async metadata() {
    const h = await this.header();
    return JSON.parse(new TextDecoder().decode(inflate(await this.read(h.metadataOffset, h.metadataLength), h.internalCompression, 'metadata')));
  }
  async directory(offset, length) {
    const key = `${offset}:${length}`;
    if (!this.dirs.has(key)) {
      const h = await this.header();
      this.dirs.set(key, readDirectory(inflate(await this.read(offset, length), h.internalCompression, 'directory')));
    }
    return this.dirs.get(key);
  }
  // the tile's bytes, uncompressed, or null if the archive has no such tile
  async tile(z, x, y) {
    const h = await this.header();
    if (z < h.minZoom || z > h.maxZoom) return null;
    const id = zxyToTileId(z, x, y);
    let off = h.rootDirectoryOffset, len = h.rootDirectoryLength;
    for (let depth = 0; depth < 4; depth++) {
      const e = findEntry(await this.directory(off, len), id);
      if (!e) return null;
      if (e.runLength > 0) return inflate(await this.read(h.tileDataOffset + e.offset, e.length), h.tileCompression, 'tile');
      off = h.leafDirectoryOffset + e.offset; len = e.length;
    }
    throw new Error('directories are nested too deep');
  }
  // every different tile of one zoom, uncompressed (a run of equal tiles, such as the middle of a forest, comes once)
  async *tiles(z) {
    const h = await this.header(), dirs = [[h.rootDirectoryOffset, h.rootDirectoryLength]];
    while (dirs.length) for (const e of await this.directory(...dirs.pop())) {
      if (e.runLength === 0) dirs.push([h.leafDirectoryOffset + e.offset, e.length]);
      else if (tileIdToZxy(e.tileId)[0] === z) yield inflate(await this.read(h.tileDataOffset + e.offset, e.length), h.tileCompression, 'tile');
    }
  }
}
// a local archive file
export function fileReader(file) {
  return async (offset, length) => {
    const fd = openSync(file, 'r'), b = Buffer.alloc(length);
    try { readSync(fd, b, 0, length, offset); } finally { closeSync(fd); }
    return new Uint8Array(b.buffer, b.byteOffset, length);
  };
}
export async function fileHeader(file) { return parseHeader(await fileReader(file)(0, HEADER_BYTES)); }

// ---------- Mapbox vector tiles ----------
function skip(buf, st, wire) {
  if (wire === 0) varint(buf, st);
  else if (wire === 1) st.pos += 8;
  else if (wire === 2) st.pos += varint(buf, st);
  else if (wire === 5) st.pos += 4;
  else throw new Error(`unknown protobuf wire type ${wire}`);
}
function sub(buf, st) { const n = varint(buf, st), b = buf.subarray(st.pos, st.pos + n); st.pos += n; return b; }
function packed(buf, st) { const b = sub(buf, st), s = {pos: 0}, out = []; while (s.pos < b.length) out.push(varint(b, s)); return out; }
const text = b => new TextDecoder().decode(b);
function fields(buf, each) {
  const st = {pos: 0};
  while (st.pos < buf.length) {
    const tag = varint(buf, st), f = Math.floor(tag / 8), wire = tag & 7;
    if (!each(f, wire, st)) skip(buf, st, wire);
  }
}
function value(buf) {
  let v = null;
  fields(buf, (f, wire, st) => {
    const view = n => new DataView(buf.buffer, buf.byteOffset + st.pos, n);
    if (f === 1 && wire === 2) v = text(sub(buf, st));
    else if (f === 2 && wire === 5) { v = view(4).getFloat32(0, true); st.pos += 4; }
    else if (f === 3 && wire === 1) { v = view(8).getFloat64(0, true); st.pos += 8; }
    else if (f === 4 && wire === 0) v = Number(BigInt.asIntN(64, varintBig(buf, st)));
    else if (f === 5 && wire === 0) v = varint(buf, st);
    else if (f === 6 && wire === 0) { const u = varint(buf, st); v = u % 2 ? -(u + 1) / 2 : u / 2; }
    else if (f === 7 && wire === 0) v = varint(buf, st) !== 0;
    else return false;
    return true;
  });
  return v;
}
const zigzag = n => (n % 2 ? -(n + 1) / 2 : n / 2);
// geometry commands to parts: points (each its own part), lines, or polygon rings (closed)
export function geometry(cmds) {
  const parts = [];
  let x = 0, y = 0, cur = null;
  for (let i = 0; i < cmds.length;) {
    const c = cmds[i++], id = c & 7, count = Math.floor(c / 8);
    if (id === 1 || id === 2) {
      for (let k = 0; k < count; k++) {
        x += zigzag(cmds[i++]); y += zigzag(cmds[i++]);
        if (id === 1) parts.push(cur = [[x, y]]); else cur.push([x, y]);
      }
    } else if (id === 7) { if (cur) cur.push([cur[0][0], cur[0][1]]); }
    else throw new Error(`unknown geometry command ${id}`);
  }
  return parts;
}
// {layer name: {name, extent, features: [{id, type (1 point, 2 line, 3 polygon), properties, parts}]}}
export function decodeTile(buf) {
  const layers = {};
  fields(buf, (f, wire, st) => {
    if (f !== 3 || wire !== 2) return false;
    const lb = sub(buf, st), L = {name: '', extent: 4096, version: 1, features: []}, keys = [], vals = [], raw = [];
    fields(lb, (g, w, s) => {
      if (g === 1 && w === 2) L.name = text(sub(lb, s));
      else if (g === 2 && w === 2) raw.push(sub(lb, s));
      else if (g === 3 && w === 2) keys.push(text(sub(lb, s)));
      else if (g === 4 && w === 2) vals.push(value(sub(lb, s)));
      else if (g === 5 && w === 0) L.extent = varint(lb, s);
      else if (g === 15 && w === 0) L.version = varint(lb, s);
      else return false;
      return true;
    });
    for (const fb of raw) {
      const ft = {id: undefined, type: 0, properties: {}, parts: []};
      let tags = [], cmds = [];
      fields(fb, (g, w, s) => {
        if (g === 1 && w === 0) ft.id = varint(fb, s);
        else if (g === 2 && w === 2) tags = packed(fb, s);
        else if (g === 3 && w === 0) ft.type = varint(fb, s);
        else if (g === 4 && w === 2) cmds = packed(fb, s);
        else return false;
        return true;
      });
      for (let i = 0; i + 1 < tags.length; i += 2) ft.properties[keys[tags[i]]] = vals[tags[i + 1]];
      ft.parts = geometry(cmds);
      L.features.push(ft);
    }
    layers[L.name] = L;
    return true;
  });
  return layers;
}

// ---------- places on tiles ----------
// the tile holding a point, and the point in that tile's units
export function tileAt(lon, lat, z, extent = 4096) {
  const n = 2 ** z, s = Math.sin(lat * Math.PI / 180);
  const fx = (lon + 180) / 360 * n, fy = (0.5 - Math.log((1 + s) / (1 - s)) / (4 * Math.PI)) * n;
  const x = Math.min(n - 1, Math.floor(fx)), y = Math.min(n - 1, Math.floor(fy));
  return {z, x, y, px: (fx - x) * extent, py: (fy - y) * extent, metersPerUnit: 40075016.686 * Math.cos(lat * Math.PI / 180) / n / extent};
}
function segDist(px, py, [ax, ay], [bx, by]) {
  const dx = bx - ax, dy = by - ay, l = dx * dx + dy * dy;
  const t = l ? Math.max(0, Math.min(1, ((px - ax) * dx + (py - ay) * dy) / l)) : 0;
  return Math.hypot(px - ax - t * dx, py - ay - t * dy);
}
// distance in tile units from a point to a feature's lines (or points)
export function distance(ft, px, py) {
  let best = Infinity;
  for (const p of ft.parts) {
    if (p.length === 1) best = Math.min(best, Math.hypot(px - p[0][0], py - p[0][1]));
    for (let i = 1; i < p.length; i++) best = Math.min(best, segDist(px, py, p[i - 1], p[i]));
  }
  return best;
}
// whether a polygon feature covers a point (even-odd over all its rings, so holes count)
export function covers(ft, px, py) {
  if (ft.type !== 3) return false;
  let inside = false;
  for (const ring of ft.parts) {
    for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
      const [xi, yi] = ring[i], [xj, yj] = ring[j];
      if ((yi > py) !== (yj > py) && px < (xj - xi) * (py - yi) / (yj - yi) + xi) inside = !inside;
    }
  }
  return inside;
}
