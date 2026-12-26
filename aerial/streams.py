"""Reads TopoTrout's streams archive: PMTiles directories and tiles by byte range, and the lines inside its vector tiles."""
import gzip
from concurrent.futures import ThreadPoolExecutor

from pmtiles.tile import deserialize_directory, deserialize_header, find_tile, zxy_to_tileid

from . import common


# --- vector tiles (protocol buffers), only what a line layer needs ---

def _varint(b, i):
    v = s = 0
    while True:
        c = b[i]
        i += 1
        v |= (c & 127) << s
        if c < 128:
            return v, i
        s += 7


def _fields(b):
    """(field number, value) pairs of one message; length-delimited values are bytes."""
    i = 0
    while i < len(b):
        key, i = _varint(b, i)
        kind = key & 7
        if kind == 0:
            v, i = _varint(b, i)
        elif kind == 2:
            n, i = _varint(b, i)
            v, i = b[i:i + n], i + n
        else:
            n = 8 if kind == 1 else 4
            v, i = (kind, b[i:i + n]), i + n
        yield key >> 3, v


def _packed(b):
    out, i = [], 0
    while i < len(b):
        v, i = _varint(b, i)
        out.append(v)
    return out


def _value(b):
    import struct
    for n, v in _fields(b):
        if n == 1:
            return v.decode('utf-8')
        if n in (2, 3):
            return struct.unpack('<d' if v[0] == 1 else '<f', v[1])[0]
        if n in (4, 5):
            return v
        if n == 6:
            return (v >> 1) ^ -(v & 1)
        if n == 7:
            return bool(v)
    return None


def _lines(geom):
    out, x, y, i, line = [], 0, 0, 0, []
    while i < len(geom):
        cmd, n = geom[i] & 7, geom[i] >> 3
        i += 1
        if cmd == 7:
            continue
        for _ in range(n):
            dx, dy = geom[i], geom[i + 1]
            i += 2
            x += (dx >> 1) ^ -(dx & 1)
            y += (dy >> 1) ^ -(dy & 1)
            if cmd == 1:
                line = []
                out.append(line)
            line.append((x, y))
    return [ln for ln in out if len(ln) > 1]


def decode_lines(tile, layer):
    """[(properties, [line, ...])] with line points in 0..1 of the tile (a little outside it in the tile's margin)."""
    out = []
    for n, body in _fields(tile):
        if n != 3:
            continue
        name, feats, keys, vals, extent = None, [], [], [], 4096
        for m, v in _fields(body):
            if m == 1:
                name = v.decode('utf-8')
            elif m == 2:
                feats.append(v)
            elif m == 3:
                keys.append(v.decode('utf-8'))
            elif m == 4:
                vals.append(_value(v))
            elif m == 5:
                extent = v
        if name != layer:
            continue
        for f in feats:
            tags, geom, kind = [], [], 0
            for m, v in _fields(f):
                if m == 2:
                    tags = _packed(v)
                elif m == 3:
                    kind = v
                elif m == 4:
                    geom = _packed(v)
            if kind == 2:
                props = {keys[a]: vals[b] for a, b in zip(tags[::2], tags[1::2])}
                out.append((props, [[(x / extent, y / extent) for x, y in ln] for ln in _lines(geom)]))
    return out


# --- the archive ---

def fetch_tiles(url, z, tiles, cache, log=print, workers=8):
    """{(x, y): tile bytes} for the tiles that exist. Each byte range is saved under cache."""
    def get(offset, length):
        def make():
            r = common.request('GET', url, headers={'Range': f'bytes={offset}-{offset + length - 1}'})
            if r.status_code != 206 or len(r.content) != length:
                raise RuntimeError(f'{url}: asked for {length} bytes at {offset}, got HTTP {r.status_code} and {len(r.content)}')
            return r.content
        return common.cached(cache / f'{offset}-{length}.bin', make)

    head = deserialize_header(get(0, 127))
    root = deserialize_directory(get(head['root_offset'], head['root_length']))
    want, found, leaves = {zxy_to_tileid(z, x, y): (x, y) for x, y in tiles}, {}, {}
    for tid in want:
        e = find_tile(root, tid)
        while e is not None and e.run_length == 0:
            if e.offset not in leaves:
                leaves[e.offset] = deserialize_directory(get(head['leaf_directory_offset'] + e.offset, e.length))
            e = find_tile(leaves[e.offset], tid)
        if e is not None:
            found[tid] = (e.offset, e.length)
    # neighbouring tiles share a request when the gap between them is small
    groups = []
    for off, n in sorted(set(found.values())):
        if groups and off - groups[-1][1] < 65536 and off + n - groups[-1][0] < 4 << 20:
            groups[-1][1] = max(groups[-1][1], off + n)
        else:
            groups.append([off, off + n])
    log(f'streams: {len(found)} of {len(want)} tiles, {sum(b - a for a, b in groups) / 1e6:.1f} MB in {len(groups)} requests')
    base = head['tile_data_offset']
    with ThreadPoolExecutor(workers) as pool:
        blobs = list(pool.map(lambda g: get(base + g[0], g[1] - g[0]), groups))
    where = {}
    for (a, b), blob in zip(groups, blobs):
        where[a] = (b, blob)
    starts = sorted(where)
    from bisect import bisect_right
    out = {}
    for tid, (off, n) in found.items():
        a = starts[bisect_right(starts, off) - 1]
        raw = where[a][1][off - a:off - a + n]
        out[want[tid]] = gzip.decompress(raw) if raw[:2] == b'\x1f\x8b' else raw
    return out
