"""The report: larimer\\report\\report.md with before/after pictures.  python -m aerial.report"""
import argparse
import io
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from . import common, cut, pack, serve, store as st, tilemath as tm

SPOTS = [('Poudre Park', 40.6905, -105.2975), ('Big South trailhead', 40.62808, -105.80445), ('Chambers Lake', 40.6047, -105.8492),
         ('Joe Wright Reservoir', 40.540, -105.885), ('Moraine Park', 40.358, -105.598), ('Lawn Lake', 40.461, -105.625),
         ('Red Feather Lakes', 40.805, -105.585), ('Horsetooth Reservoir', 40.565, -105.165), ('Carter Lake', 40.3528, -105.2170),
         ('Fort Collins (the Poudre)', 40.598, -105.075)]
USGS = 'https://basemap.nationalmap.gov/arcgis/rest/services/USGSImageryOnly/MapServer/tile/{z}/{y}/{x}'
STATE = {19: 9_500_000, 18: 2_900_000, 17: 4_790_000}  # the most comprehensive 100 m rule, all of Colorado
SIZE = 800  # zoom 19 pixels on a side: about 180 m


def patch(get, z, left, top, size, scale):
    """size x size pixels from (left, top), both in zoom 19 pixels, put together from zoom z tiles enlarged `scale` times.
    get(z, x, y) gives an image or None. Returns (RGB image, mask of the pixels that had a tile)."""
    from PIL import Image
    a, b = left // scale, top // scale
    n = size // scale + 2
    out, ok = np.zeros((n, n, 3), np.uint8), np.zeros((n, n), bool)
    for y in range(b // 256, (b + n - 1) // 256 + 1):
        for x in range(a // 256, (a + n - 1) // 256 + 1):
            im = get(z, x, y)
            if im is None:
                continue
            r0, c0 = y * 256 - b, x * 256 - a
            r, c, r1, c1 = max(r0, 0), max(c0, 0), min(r0 + 256, n), min(c0 + 256, n)
            out[r:r1, c:c1] = np.asarray(im.convert('RGB'))[r - r0:r1 - r0, c - c0:c1 - c0]
            ok[r:r1, c:c1] = True
    dx, dy = left - a * scale, top - b * scale
    if scale == 1:
        return out[dy:dy + size, dx:dx + size], ok[dy:dy + size, dx:dx + size]
    grow = lambda a: np.asarray(Image.fromarray(a).resize((n * scale, n * scale), Image.Resampling.BILINEAR), np.float32)
    # dividing by the share that had a tile keeps the black of missing tiles out of the pixels beside them
    big = (grow(out) / np.maximum(grow(ok.astype(np.uint8) * 255) / 255, 0.01)[..., None]).clip(0, 255).round().astype(np.uint8)
    return big[dy:dy + size, dx:dx + size], ok.repeat(scale, 0).repeat(scale, 1)[dy:dy + size, dx:dx + size]


def picture(name, lat, lon, archives, path):
    """Today's USGS imagery (zoom 16, enlarged 8 times) beside the new tiles at the same place. Returns the share that is real zoom 19."""
    from PIL import Image, ImageDraw, ImageFont
    x, y = tm.lonlat_to_tile(lon, lat, 19)
    left, top = int(x * 256) - SIZE // 2, int(y * 256) - SIZE // 2

    def usgs(z, a, b):
        return Image.open(io.BytesIO(common.cached(common.SOURCES / 'usgs' / f'{z}-{a}-{b}.jpg',
                                                   lambda: common.request('GET', USGS.format(z=z, x=a, y=b)).content)))

    def ours(z, a, b):
        data = archives[z, common.QUALITIES[0]].get(z, a, b)
        return Image.open(io.BytesIO(data)) if data else None
    before, _ = patch(usgs, 16, left, top, SIZE, 8)
    after, _ = patch(ours, 17, left, top, SIZE, 4)
    after = after.copy()
    for z, scale in ((18, 2), (19, 1)):
        px, ok = patch(ours, z, left, top, SIZE, scale)
        after[ok] = px[ok]
    share = float(ok.mean())
    head = 34
    im = Image.new('RGB', (SIZE * 2 + 8, SIZE + head), 'white')
    im.paste(Image.fromarray(before), (0, head))
    im.paste(Image.fromarray(after), (SIZE + 8, head))
    d, font = ImageDraw.Draw(im), ImageFont.load_default(18)
    d.text((8, 7), f'{name}: today (USGS zoom 16, enlarged)', 'black', font)
    d.text((SIZE + 16, 7), 'New: zoom 19' + ('' if share > 0.999 else f' ({100 * share:.0f}% of the picture; the rest is zoom 17 or 18)'), 'black', font)
    im.save(path, optimize=True)
    return share


def hours(s):
    return f'{s / 3600:.1f} h' if s >= 5400 else f'{s / 60:.0f} min' if s >= 90 else f'{s:.0f} s'


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    common.quality_option(ap)
    common.use_quality(ap.parse_args(argv).quality)
    log = common.get_log('report')
    counts, pilot = common.read_json(common.LIST / 'counts.json'), common.read_json(common.REPORT / 'pilot.json')
    made, all_scenes = common.read_json(common.REPORT / 'archives.json'), common.read_json(common.LIST / 'scenes.json')
    store = st.Store(common.WORK)
    runs = store.progress.execute('SELECT SUM(seconds), SUM(bytes), SUM(tiles), SUM(reads), SUM(retries), SUM(failed), COUNT(*), MAX(workers) FROM runs').fetchone()
    seconds, received, _, reads, retries, failed, n_runs, workers = runs
    used = dict(store.progress.execute('SELECT scene, COUNT(*) FROM used GROUP BY scene'))
    empty = store.progress.execute('SELECT z, x, y, empty FROM used WHERE empty > 0 ORDER BY empty DESC').fetchall()
    filled = store.progress.execute('SELECT COUNT(*) FROM used WHERE filled > 0').fetchone()[0]
    store.close()

    blocks = Counter()
    for u in cut.plan(cut.load_lists(), all_scenes):
        blocks[u['z']] += u['blocks']
    total = sum(blocks.values())
    state_blocks = blocks[18] / counts['z18'] * STATE[18] + blocks[17] / counts['z17'] * STATE[17]
    state_seconds, state_bytes = state_blocks / total * seconds, state_blocks / total * received
    kb = {(z, q): made[pack.archive_name(z, q)]['mean_KB'] for z in common.ZOOMS for q in common.QUALITIES}
    size = {(z, q): made[pack.archive_name(z, q)]['bytes'] / 1e9 for z in common.ZOOMS for q in common.QUALITIES}

    archives = serve.open_archives(common.ARCHIVES)
    path = common.REPORT / 'notes.txt'  # what a person found by looking, one line each
    notes = [f'- {n.strip()}' for n in path.read_text(encoding='utf-8').splitlines() if n.strip()] if path.exists() else []
    slug = lambda n: ''.join(c if c.isalnum() else '-' for c in n.lower()).strip('-').replace('--', '-')
    with ThreadPoolExecutor(4) as pool:
        shares = list(pool.map(lambda s: picture(*s, archives, common.REPORT / f'{slug(s[0])}.png'), SPOTS))

    dates = Counter()
    by_id = {s['id']: s for s in all_scenes}
    for k, n in used.items():
        dates[by_id[k]['date']] += 1
    base, add = counts['without_cpw'], counts['cpw_adds']
    dark = {n: r['dark'] for n, r in made.items() if r['dark']}
    out = ['# Aerial test, Larimer County', '', '## Tiles', '', '| Zoom | Tiles | Without CPW lakes and spots | CPW adds |', '|---|---|---|---|',
           f'| 17 | {counts["z17"]:,} | same | |',
           *(f'| {z} | {counts[f"z{z}"]:,} | {base[f"z{z}"]:,} | {add[f"z{z}"]:,} ({100 * add[f"z{z}"] / base[f"z{z}"]:.1f}%) |' for z in (18, 19)), '',
           '## Archives', '', '| File | Tiles | Size | Mean tile | Read back |', '|---|---|---|---|---|',
           *(f'| {n} | {r["tiles"]:,} | {r["bytes"] / 1e9:.2f} GB | {r["mean_KB"]:.1f} KB | {"every tile OK" if r["checked"] else "; ".join(r["problems"])} |'
             for n, r in sorted(made.items())), '',
           'All three zooms: ' + ', '.join(f'{sum(size[z, q] for z in common.ZOOMS):.2f} GB at quality {q}' for q in common.QUALITIES) + '.', '',
           '## Time and download', '', '| Phase | Time |', '|---|---|', f'| Tile list | {hours(counts["seconds"])} |',
           f'| Pilot ({len(pilot["tests"])} worker counts) | {hours(sum(t["seconds"] for t in pilot["tests"]))} |',
           f'| Cutting the county, {workers} workers | {hours(seconds)} |',
           f'| Packing | {hours(sum(r.get("pack_seconds", 0) for r in made.values()))} |',
           f'| Reading every tile back | {hours(sum(r["check_seconds"] for r in made.values()))} |', '',
           f'Downloaded while cutting: {received / 1e9:.0f} GB, counted at the network adapter, so it includes anything else the PC downloaded. '
           f'{reads:,} reads, {retries:,} retried, {failed:,} failed after retries, in {n_runs} run{"s" if n_runs > 1 else ""}.', '',
           '## Photos', '', f'{len(used)} scenes used. Flight dates: ' + ', '.join(f'{d} ({n})' for d, n in sorted(dates.items())) + '.', '',
           '## Problems', '',
           f'- Tiles with pixels that are empty (0 in every band) in every photo: {len(empty)}' + (f', {sum(e[3] for e in empty):,} pixels in all: ' + ', '.join(f'{z}/{x}/{y}' for z, x, y, _ in empty[:20]) if empty else '') + '.',
           f'- Tiles whose gaps were filled from another photo: {filled:,}.',
           f'- Tiles with more than 1% black pixels (often deep shadow or dark water): '
           + (', '.join(f'{len(v):,} in {n}' for n, v in sorted(dark.items())) if dark else 'none') + '. The list is in `archives.json`.', *notes, '',
           '## Statewide projection', '',
           f'For {STATE[19] / 1e6:.1f}M zoom 19, {STATE[18] / 1e6:.1f}M zoom 18 and {STATE[17] / 1e6:.2f}M zoom 17 tiles, at the rates measured here:', '',
           f'- Time on this PC: {state_seconds / 86400:.1f} days of non-stop cutting ({state_seconds / 3600:.0f} h), plus packing.',
           f'- Download: {state_bytes / 1e12:.1f} TB.',
           *(f'- Archives at quality {q}: {sum(STATE[z] * kb[z, q] for z in common.ZOOMS) / 1e6:.0f} GB '
             f'(' + ', '.join(f'zoom {z} {STATE[z] * kb[z, q] / 1e6:.0f}' for z in common.ZOOMS) + ').' for q in common.QUALITIES), '',
           '## Before and after', '']
    for (name, *_), share in zip(SPOTS, shares):
        out += [f'### {name}', '', f'![{name}]({slug(name)}.png)', '']
    (common.REPORT / 'report.md').write_text('\n'.join(out), encoding='utf-8')
    log.info('Wrote %s', common.REPORT / 'report.md')
    log.info('Zoom 19 share of each picture: %s', ', '.join(f'{s[0]} {100 * v:.0f}%' for s, v in zip(SPOTS, shares)))
    return 0


if __name__ == '__main__':
    sys.exit(main())
