"""Step 3b: read the photos and cut the tiles.  python -m aerial.cut --resume [--workers N] [--background]

Zoom 18 and 19 tiles are cut together from the 30 cm photo, zoom 17 from its half-size copy. Tiles already in larimer\\work are
skipped, so running it again carries on where it stopped."""
import argparse
import io
import signal
import sqlite3
import sys
import time
from collections import defaultdict
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from concurrent.futures.process import BrokenProcessPool

import numpy as np

from . import common, reading, scenes as sc, store as st, tilemath as tm

RESUME = r'cd $HOME\topotrout-aerial\code; ..\venv\Scripts\python.exe -m aerial.cut --resume --background'


# --- one tile ---

def warp(pixels, tf, epsg, x, y, z, size):
    """The photo's 4 bands on a web map tile. Pixels with no photo are 0 in every band; a pixel that is only dark isn't."""
    from rasterio.transform import from_bounds
    from rasterio.warp import Resampling, reproject
    out = np.zeros((4, size, size), np.uint8)
    reproject(pixels, out, src_transform=tf, src_crs=f'EPSG:{epsg}', dst_transform=from_bounds(*tm.bounds_mercator(x, y, z), size, size),
              dst_crs='EPSG:3857', resampling=Resampling.bilinear, src_nodata=0, dst_nodata=0, num_threads=1, UNIFIED_SRC_NODATA='YES')
    return out


def halve(rgb):
    """Average each 2 x 2 pixels."""
    a = rgb.astype(np.uint16)
    return ((a[:, ::2, ::2] + a[:, 1::2, ::2] + a[:, ::2, 1::2] + a[:, 1::2, 1::2] + 2) // 4).astype(np.uint8)


def webp(rgb, quality):
    from PIL import Image
    b = io.BytesIO()
    Image.fromarray(np.moveaxis(rgb, 0, -1)).save(b, 'WEBP', quality=quality)
    return b.getvalue()


# --- one unit of work: neighbouring tiles from one scene ---

def make_unit(reader, unit, all_scenes):
    """The tiles of one unit: [(z, x, y, quality, bytes)] and [(z, x, y, scene, scenes that filled gaps, empty pixels)]."""
    z, epsg = unit['z'], all_scenes[0]['epsg']
    size, level = (256, 0) if z == 17 else (512, None)
    boxes = sc.tile_boxes(unit['x'], unit['y'], z, epsg)
    got = reader.area(all_scenes[unit['scene']], level, boxes)
    tiles, used = [], []
    for i, (x, y) in enumerate(zip(unit['x'].tolist(), unit['y'].tolist())):
        px = warp(*got, epsg, x, y, z, size) if got else np.zeros((4, size, size), np.uint8)
        gaps, filled = ~px.any(0), 0
        for s in unit['order'][i, 1:]:
            if s < 0 or not gaps.any():
                break
            more = reader.area(all_scenes[s], level, boxes[i:i + 1])
            if more:
                extra = warp(*more, epsg, x, y, z, size)
                px[:, gaps] = extra[:, gaps]
                filled += 1
                gaps = ~px.any(0)
        rgb = px[:3]
        out = [(z, x, y, rgb if z == 17 else halve(rgb))]
        if z == 18:
            for k, (cx, cy) in enumerate(tm.children(x, y)):
                if unit['kids'][i] >> k & 1:
                    r, c = 256 * (k // 2), 256 * (k % 2)
                    out.append((19, cx, cy, rgb[:, r:r + 256, c:c + 256]))
        tiles += [(a, b, c, q, webp(p, q)) for a, b, c, p in out for q in common.QUALITIES]
        used.append((z, x, y, all_scenes[unit['scene']]['id'], filled, int(gaps.sum())))
    return tiles, used


_reader = _scenes = None


def start_worker(all_scenes):
    global _reader, _scenes
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # Ctrl+C is handled by the main process
    _scenes, _reader = all_scenes, reading.Reader()


def work(unit):
    r = _reader
    before = r.reads, r.retries, r.failed
    tiles, used, error = [], [], None
    try:
        tiles, used = make_unit(r, unit, _scenes)
    except reading.ReadFailed as e:
        error = common.redact(e)
    return unit['n'], tiles, used, tuple(a - b for a, b in zip((r.reads, r.retries, r.failed), before)), error


# --- the plan ---

def load_lists(path=None):
    d = np.load(path or common.LIST / 'tiles.npz')
    return {z: (d[f'x{z}'], d[f'y{z}']) for z in common.ZOOMS}


def kid_bits(lists):
    """For each zoom 18 tile, which of its four zoom 19 children are in the list (bit 0 NW, 1 NE, 2 SW, 3 SE)."""
    x, y = (a.astype(np.int64) for a in lists[19])
    order = np.argsort(st.key(*lists[18]))
    at = order[np.searchsorted(st.key(*lists[18])[order], st.key(x >> 1, y >> 1))]
    bits = np.zeros(len(lists[18][0]), np.uint8)
    np.bitwise_or.at(bits, at, (1 << ((y & 1) * 2 + (x & 1))).astype(np.uint8))
    return bits


def plan(lists, all_scenes, store=None, only_scene=None):
    """Units of work, scene by scene. Tiles that are already stored (at every quality, children too) are left out."""
    units, bits = [], kid_bits(lists)
    for z in (18, 17):
        x, y = lists[z]
        todo = np.ones(len(x), bool)
        if store is not None:
            todo = ~np.isin(st.key(x, y), store.both(z))
            if z == 18:
                have = store.both(19)
                kx, ky = lists[19]
                miss = ~np.isin(st.key(kx, ky), have)
                todo |= np.isin(st.key(x, y), st.key(kx[miss] >> 1, ky[miss] >> 1))
        order = sc.rank(sc.tile_boxes(x, y, z, all_scenes[0]['epsg']), all_scenes)
        if only_scene is not None:
            todo &= order[:, 0] == only_scene
        if (order[todo, 0] < 0).any():
            raise SystemExit(f'STOP: {int((order[todo, 0] < 0).sum())} zoom {z} tiles have no photo at all.')
        groups = defaultdict(list)
        for i in np.nonzero(todo)[0]:  # 16 x 16 tiles: about 1.9 km square at zoom 18, 3.7 km at zoom 17
            groups[int(order[i, 0]), int(x[i]) >> 4, int(y[i]) >> 4].append(i)
        for (s, gx, gy), idx in groups.items():
            idx = np.array(idx)
            units.append({'z': z, 'scene': s, 'at': (s, z, gy, gx), 'x': x[idx], 'y': y[idx], 'order': order[idx],
                          'kids': bits[idx] if z == 18 else np.zeros(len(idx), np.uint8)})
    units.sort(key=lambda u: u['at'])
    for n, u in enumerate(units):
        u['n'], u['blocks'] = n, count_blocks(u, all_scenes)
    return units


def count_blocks(unit, all_scenes):
    """How many 512 x 512 photo blocks the unit reads: what the download and the time depend on."""
    from rasterio.transform import from_bounds
    s = all_scenes[unit['scene']]
    k = 2 if unit['z'] == 17 else 1
    shape = s['shape'][0] // k, s['shape'][1] // k
    return len(reading.blocks(sc.tile_boxes(unit['x'], unit['y'], unit['z'], s['epsg']), shape, (512, 512), from_bounds(*s['box'], shape[1], shape[0])))


def tile_count(units):
    return sum(len(u['x']) + sum(bin(int(b)).count('1') for b in u['kids']) for u in units)


# --- the run ---

def run(units, all_scenes, store, workers, log, stop_after=None, every=30, note=lambda n: None):
    """Cut the units. Returns what was measured. Each tile is saved within about 20 seconds of being cut, and note() gets the totals then."""
    t0, received = time.time(), common.Received()
    total, done = sum(u['blocks'] for u in units), 0
    n = dict(units=0, tiles=0, reads=0, retries=0, failed=0, errors=[])
    queue, by_n = list(units), {u['n']: u for u in units}
    stopped = {'why': None}

    def stop(*_):
        stopped['why'] = 'asked to stop'
    old = signal.signal(signal.SIGINT, stop) if _main_thread() else None
    pool = ProcessPoolExecutor(workers, initializer=start_worker, initargs=(all_scenes,))
    flying, saved, told = set(), time.time(), time.time()
    try:
        while (queue or flying) and not (stopped['why'] and not flying):
            while queue and len(flying) < workers * 2 and not stopped['why']:
                flying.add(pool.submit(work, queue.pop(0)))
            ready, flying = wait(flying, timeout=5, return_when=FIRST_COMPLETED)
            for f in ready:
                i, tiles, used, (a, b, c), error = f.result()
                n['reads'], n['retries'], n['failed'] = n['reads'] + a, n['retries'] + b, n['failed'] + c
                if error:
                    n['errors'].append((i, error))
                    log.warning('Unit %d failed after retries: %s', i, error)
                    continue
                store.put(tiles, used)
                n['units'] += 1
                n['tiles'] += len(tiles) // len(common.QUALITIES)
                done += by_n[i]['blocks']
                if stop_after and n['units'] >= stop_after:
                    stopped['why'] = f'stopped after {stop_after} units'
            now = time.time()
            if now - saved > 20:
                store.commit()
                saved = now
                note({**n, 'seconds': now - t0, 'bytes': received()})
            if now - told > every:
                told = now
                rate = done / (now - t0)
                log.info('%d of %d units, %d tiles, %.1f%%; %.0f tiles a minute, %.1f MB/s; %s left; %d retries, %d failed', n['units'], len(units),
                         n['tiles'], 100 * done / max(total, 1), n['tiles'] / (now - t0) * 60, received() / 1e6 / (now - t0),
                         f'{(total - done) / rate / 3600:.1f} h' if rate else '?', n['retries'], n['failed'])
        store.commit()
    except BrokenProcessPool:
        stopped['why'] = 'a worker process died (often out of memory)'
    except (sqlite3.OperationalError, OSError) as e:
        stopped['why'] = f'could not write to {store.folder}: {common.redact(e)}'
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
        if old is not None:
            signal.signal(signal.SIGINT, old)
    n.update(seconds=time.time() - t0, bytes=received(), blocks=done, stopped=stopped['why'])
    return n


def _main_thread():
    import threading
    return threading.current_thread() is threading.main_thread()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--resume', action='store_true', help='carry on where it stopped (it always does; this is only a reminder)')
    ap.add_argument('--workers', type=int, help='worker processes (default: the number the pilot picked)')
    ap.add_argument('--background', action='store_true', help='run on its own, so this window can close')
    common.quality_option(ap)
    a = ap.parse_args(argv)
    same = common.use_quality(a.quality)
    gate = common.read_json(common.REPORT / 'pilot.json')
    if not gate or not gate['passes']:
        raise SystemExit('STOP: run aerial.pilot first; Gate B must pass.')
    workers = a.workers or gate['workers']
    if a.background:
        common.background('aerial.cut', ['--resume', '--workers', str(workers), *same])
        print(f'To carry on after a restart or a stop:\n  {RESUME}')
        return 0
    common.only_one(common.WORK, 'aerial.cut')
    log = common.get_log('cut')
    all_scenes, lists = common.read_json(common.LIST / 'scenes.json'), load_lists()
    store = st.Store(common.WORK)
    with common.keep_awake():
        for turn in range(3):  # units that failed get two more turns
            units = plan(lists, all_scenes, store)
            if not units:
                break
            log.info('%d tiles to cut in %d units (%d photo blocks) with %d workers', tile_count(units), len(units), sum(u['blocks'] for u in units), workers)
            note = store.start_run(workers)
            r = run(units, all_scenes, store, workers, log, note=note)
            note(r)
            log.info('%d tiles in %.0f minutes, %.1f GB downloaded, %d reads, %d retried, %d failed', r['tiles'], r['seconds'] / 60, r['bytes'] / 1e9,
                     r['reads'], r['retries'], r['failed'])
            if r['stopped']:
                log.error('STOPPED: %s. To carry on:  %s', r['stopped'], RESUME)
                return 1
    left = tile_count(plan(lists, all_scenes, store))
    empty = store.progress.execute('SELECT COUNT(*) FROM used WHERE empty > 0').fetchone()[0]
    log.info('Left to cut: %d. Zoom 17 and 18 tiles with empty pixels: %d', left, empty)
    store.close()
    if left:
        log.error('Some tiles could not be cut. To try them again:  %s', RESUME)
    else:
        log.info('DONE. Next:  python -m aerial.pack')
    return 1 if left else 0


if __name__ == '__main__':
    sys.exit(main())
