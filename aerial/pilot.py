"""Step 3, pilot: cut the tiles of the photo that shows Poudre Park with a few worker counts, then check Gate B.
python -m aerial.pilot [--workers 4 8 12]"""
import argparse
import sys

from . import common, cut, scenes as sc, store as st, tilemath as tm

PLACE = 40.6905, -105.2975
MAX_HOURS, MAX_KB, MAX_FAILED = 12, {75: 21, 85: 33}, 0.01


def judge(hours, kb19, empty, failed_share):
    """[(what, passes)] for Gate B."""
    return [(f'whole county in {hours:.1f} h (under {MAX_HOURS})', hours < MAX_HOURS),
            *((f'mean zoom 19 tile at quality {q}: {kb19[q]:.1f} KB (under {m})', kb19[q] < m) for q, m in MAX_KB.items() if q in kb19),
            (f'tiles with empty pixels: {empty}', empty == 0),
            (f'reads that failed after retries: {100 * failed_share:.2f}% (under 1%)', failed_share < MAX_FAILED)]


def measure(units, all_scenes, folder, workers, log):
    for f in folder.glob('*.sqlite*'):
        f.unlink()  # a pilot always starts from nothing
    store = st.Store(folder)
    r = cut.run(units, all_scenes, store, workers, log, every=20)
    kb = {f'z{z}-q{q}': round((store.db[z, q].execute('SELECT AVG(LENGTH(data)) FROM tiles').fetchone()[0] or 0) / 1000, 2)
          for z in common.ZOOMS for q in common.QUALITIES}
    empty = store.progress.execute('SELECT COUNT(*) FROM used WHERE empty > 0').fetchone()[0]
    filled = store.progress.execute('SELECT COUNT(*) FROM used WHERE filled > 0').fetchone()[0]
    store.close()
    return {'workers': workers, 'tiles': r['tiles'], 'blocks': r['blocks'], 'seconds': round(r['seconds'], 1), 'MB': round(r['bytes'] / 1e6, 1),
            'tiles_per_minute': round(r['tiles'] / r['seconds'] * 60), 'MB_per_1000_tiles': round(r['bytes'] / 1e3 / r['tiles'], 1) if r['tiles'] else None,
            'reads': r['reads'], 'retries': r['retries'], 'failed': r['failed'], 'mean_KB': kb, 'tiles_with_empty_pixels': empty,
            'tiles_filled_from_another_scene': filled, 'stopped': r['stopped']}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--workers', type=int, nargs='+', default=[4, 8, 12])
    common.quality_option(ap)
    a = ap.parse_args(argv)
    common.use_quality(a.quality)
    log = common.get_log('pilot')
    all_scenes, lists = common.read_json(common.LIST / 'scenes.json'), cut.load_lists()
    if not all_scenes:
        raise SystemExit('STOP: run aerial.scenes first.')
    x, y = (int(v) for v in tm.lonlat_to_tile(PLACE[1], PLACE[0], 18))
    scene = int(sc.rank(sc.tile_boxes([x], [y], 18, all_scenes[0]['epsg']), all_scenes)[0, 0])
    units = cut.plan(lists, all_scenes, only_scene=scene)
    everything = sum(u['blocks'] for u in cut.plan(lists, all_scenes))
    log.info('Scene %s: %d tiles in %d units, %d photo blocks; the county needs %d blocks', all_scenes[scene]['id'], cut.tile_count(units), len(units),
             sum(u['blocks'] for u in units), everything)
    tests = []
    with common.keep_awake():
        for w in a.workers:
            m = measure(units, all_scenes, common.TMP / f'pilot-w{w}', w, log)
            tests.append(m)
            log.info('%d workers: %s', w, {k: v for k, v in m.items() if k != 'workers'})
    good = [t for t in tests if not t['stopped'] and t['blocks']]
    if not good:
        raise SystemExit('STOP: no pilot run finished.')
    best = max(good, key=lambda t: t['blocks'] / t['seconds'])
    hours = everything / (best['blocks'] / best['seconds']) / 3600
    checks = judge(hours, {q: best['mean_KB'][f'z19-q{q}'] for q in common.QUALITIES}, max(t['tiles_with_empty_pixels'] for t in good),
                   sum(t['failed'] for t in tests) / max(1, sum(t['reads'] for t in tests)))
    passes = all(ok for _, ok in checks) and len(good) == len(tests)
    common.write_json(common.REPORT / 'pilot.json', {
        'scene': all_scenes[scene]['id'], 'tests': tests, 'workers': best['workers'], 'county_blocks': everything, 'projected_hours': round(hours, 2),
        'projected_GB': round(best['MB'] / best['blocks'] * everything / 1e3, 1), 'checks': [{'what': c, 'ok': bool(ok)} for c, ok in checks],
        'passes': bool(passes)})
    log.info('Best: %d workers. The county would download about %.0f GB', best['workers'], best['MB'] / best['blocks'] * everything / 1e3)
    for c, ok in checks:
        log.info('Gate B, %s: %s', c, 'pass' if ok else 'FAIL')
    log.info('Gate B passed.' if passes else 'STOP: Gate B failed. Nothing further should run.')
    return 0 if passes else 1


if __name__ == '__main__':
    sys.exit(main())
