"""Step 3c: pack the work files into PMTiles archives and read every tile back.  python -m aerial.pack [--check-only]

An archive that is already finished is skipped, so running it again carries on. Delete an archive to make it again."""
import argparse
import hashlib
import io
import mmap
import os
import sys
import time
from collections import deque
from concurrent.futures import ProcessPoolExecutor

import numpy as np
from pmtiles.reader import all_tiles
from pmtiles.tile import Compression, TileType, deserialize_header, zxy_to_tileid
from pmtiles.writer import Writer

from . import common, cut, store as st

NAME = 'TopoTrout Aerial test (NAIP 2023), Larimer County'
CREDIT = 'USDA NAIP 2023 imagery (public domain), via Microsoft Planetary Computer'
BLACK = 3  # a pixel is black when red, green and blue are all this or less; WebP turns pure black into 0 to 3


def archive_name(z, q):
    return f'aerial-larimer-z{z}-q{q}.pmtiles'


def pack(db, z, q, bounds, path, batch=20000):
    """One work file into one archive, in tile-ID order. Returns (tiles, a digest of all their bytes in that order)."""
    rows = sorted((zxy_to_tileid(z, x, y), rowid) for rowid, x, y in db.execute('SELECT rowid, x, y FROM tiles WHERE z = ?', (z,)))
    digest, part = hashlib.sha256(), f'{path}.part'
    with open(part, 'wb') as f:
        w = Writer(f)
        for a in range(0, len(rows), batch):
            some = rows[a:a + batch]
            data = {}
            for r in sorted(r for _, r in some):  # in the order they lie on the disk, which is much faster on a hard drive
                data[r] = db.execute('SELECT data FROM tiles WHERE rowid = ?', (r,)).fetchone()[0]
            for tid, r in some:
                w.write_tile(tid, data[r])
                digest.update(data[r])
        west, south, east, north = bounds
        e7 = lambda v: int(round(v * 1e7))
        w.finalize({'tile_type': TileType.WEBP, 'tile_compression': Compression.NONE, 'min_lon_e7': e7(west), 'min_lat_e7': e7(south),
                    'max_lon_e7': e7(east), 'max_lat_e7': e7(north), 'center_zoom': z, 'center_lon_e7': e7((west + east) / 2),
                    'center_lat_e7': e7((south + north) / 2)},
                   {'name': NAME, 'attribution': CREDIT, 'format': 'webp', 'type': 'baselayer', 'description': f'Zoom {z}, WebP quality {q}'})
    os.replace(part, path)
    return len(rows), digest.hexdigest()


def look(tiles):
    """[(z, x, y, problem or None, share of black pixels)] for some tiles. Runs in a worker process."""
    from PIL import Image
    out = []
    for (z, x, y), data in tiles:
        try:
            im = Image.open(io.BytesIO(data))
            im.load()
            bad = None if (im.format, im.size, im.mode) == ('WEBP', (256, 256), 'RGB') else f'{im.format} {im.size} {im.mode}'
            black = float((np.asarray(im.convert('RGB')).max(2) <= BLACK).mean())
        except Exception as e:
            bad, black = f'does not decode: {e}', 0.0
        out.append((z, x, y, bad, black))
    return out


def check(path, z, want, pool, chunk=400):
    """Read every tile back. want is the set of (x, y) that must be there."""
    seen, bad, dark, digest, waiting = set(), [], [], hashlib.sha256(), deque()

    def take(result):
        for a, x, y, problem, black in result:
            if problem:
                bad.append([a, x, y, problem])
            if black > 0.01:
                dark.append([a, x, y, round(100 * black, 1)])
    with open(path, 'rb') as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
        get = lambda o, n: m[o:o + n]
        head, some, n = deserialize_header(get(0, 127)), [], 0
        for zxy, data in all_tiles(get):
            digest.update(data)
            seen.add(zxy)
            n += 1
            some.append((zxy, data))
            if len(some) == chunk:
                waiting.append(pool.submit(look, some))
                some = []
                if len(waiting) > 24:
                    take(waiting.popleft().result())
        waiting.append(pool.submit(look, some))
        while waiting:
            take(waiting.popleft().result())
    want = {(z, x, y) for x, y in want}
    return {'file': path.name, 'bytes': path.stat().st_size, 'tiles': n, 'expected': len(want), 'missing': len(want - seen), 'extra': len(seen - want),
            'repeated': n - len(seen), 'bad': bad, 'dark': sorted(dark, key=lambda t: -t[3]), 'digest': digest.hexdigest(),
            'header': {k: (v.name if hasattr(v, 'name') else v) for k, v in head.items()}}


def problems(r, z, digest=None):
    """What is wrong with an archive, in words."""
    h, out = r['header'], []
    if r['tiles'] != r['expected'] or r['missing'] or r['extra'] or r['repeated']:
        out.append(f'{r["tiles"]} tiles, {r["expected"]} expected ({r["missing"]} missing, {r["extra"]} extra, {r["repeated"]} repeated)')
    if r['bad']:
        out.append(f'{len(r["bad"])} tiles are not 256 x 256 WebP')
    if (h['min_zoom'], h['max_zoom'], h['tile_type'], h['tile_compression'], h['clustered']) != (z, z, 'WEBP', 'NONE', True):
        out.append('the header is wrong')
    if digest and digest != r['digest']:
        out.append('the bytes differ from the work file')
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--check-only', action='store_true', help='only read the archives back')
    ap.add_argument('--workers', type=int, default=6)
    ap.add_argument('--background', action='store_true', help='run on its own, so this window can close')
    common.quality_option(ap)
    a = ap.parse_args(argv)
    same = common.use_quality(a.quality)
    if a.background:
        common.background('aerial.pack', [*(['--check-only'] if a.check_only else []), *same])
        print('To carry on after a stop:\n  python -m aerial.pack --background')
        return 0
    common.use_tmp()
    log = common.get_log('pack')
    lists, store = cut.load_lists(), st.Store(common.WORK)
    bounds = common.read_json(common.LIST / 'counts.json')['county_bounds']
    path = common.REPORT / 'archives.json'
    done, ok = common.read_json(path, {}), True
    with common.keep_awake(), ProcessPoolExecutor(a.workers) as pool:
        for z in common.ZOOMS:
            want = set(zip(*(v.tolist() for v in lists[z])))
            for q in common.QUALITIES:
                name, t0 = archive_name(z, q), time.time()
                target, note = common.ARCHIVES / name, done.get(name, {})
                if not a.check_only and not target.exists():
                    if store.count(z, q) != len(want):
                        raise SystemExit(f'STOP: {name}: {store.count(z, q)} tiles are cut, {len(want)} are listed. Run aerial.cut --resume.')
                    n, digest = pack(store.db[z, q], z, q, bounds, target)
                    note = {'digest_packed': digest, 'pack_seconds': round(time.time() - t0)}
                    log.info('%s: packed %d tiles, %.2f GB in %.0f s', name, n, target.stat().st_size / 1e9, time.time() - t0)
                elif note.get('checked') and not a.check_only:
                    log.info('%s: already packed and checked', name)
                    continue
                t1 = time.time()
                r = check(target, z, want, pool)
                wrong = problems(r, z, note.get('digest_packed'))
                done[name] = {**note, **r, 'checked': not wrong, 'problems': wrong, 'check_seconds': round(time.time() - t1),
                              'mean_KB': round(r['header']['tile_data_length'] / max(1, r['tiles']) / 1000, 2)}
                common.write_json(path, done)
                ok &= not wrong
                log.info('%s: read back %d tiles in %.0f s, mean %.1f KB, %d with over 1%% black pixels: %s', name, r['tiles'], time.time() - t1,
                         done[name]['mean_KB'], len(r['dark']), 'OK' if not wrong else 'FAIL: ' + '; '.join(wrong))
    store.close()
    log.info('DONE. All archives are complete.' if ok else 'Some archives have problems (see above).')
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
