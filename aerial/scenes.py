"""Step 3a: which photos cover the county, and which photo each tile comes from.  python -m aerial.scenes

The photos are NAIP 2023 on Microsoft's Planetary Computer, each a cloud-optimized GeoTIFF of about 2 GB in UTM zone 13N."""
import argparse
import sys
import time
from datetime import datetime, timezone

import numpy as np

from . import common, tilemath as tm

STAC = 'https://planetarycomputer.microsoft.com/api/stac/v1/search'
TOKEN = 'https://planetarycomputer.microsoft.com/api/sas/v1/token/naipeuwest/naip'


class Token:
    """The access token, fetched again a few minutes before it runs out. It is never logged or saved."""

    def __init__(self, fetch=None, now=time.time, margin=300):
        self._fetch = fetch or (lambda: common.request('GET', TOKEN).json())
        self._now, self._margin = now, margin
        self._value, self._ends, self._got = None, 0, 0

    def get(self):
        t = self._now()
        # a new token that is already close to its end is used for half a minute before asking again
        if self._value is None or t >= self._ends or (t >= self._ends - self._margin and t - self._got >= 30):
            self.refresh()
        return self._value

    def refresh(self):
        d = self._fetch()
        self._value = d['token']
        self._ends = datetime.fromisoformat(d['msft:expiry'].replace('Z', '+00:00')).astimezone(timezone.utc).timestamp()
        self._got = self._now()
        return self._value


def search(box):
    """Every NAIP 2023 scene flown for Colorado that touches the box."""
    body = {'collections': ['naip'], 'bbox': [round(v, 6) for v in box], 'datetime': '2023-01-01T00:00:00Z/2023-12-31T23:59:59Z', 'limit': 250}
    out, url = {}, STAC
    while url:
        d = common.request('POST', url, json=body).json()
        for f in d['features']:
            if f['properties'].get('naip:state') == 'co':
                out[f['id']] = f
        nxt = next((ln for ln in d.get('links', []) if ln['rel'] == 'next'), None)
        url = nxt and nxt['href']
        body = {**body, **nxt['body']} if nxt and nxt.get('merge') else (nxt or {}).get('body')
    return [out[k] for k in sorted(out)]


def record(f):
    p = f['properties']
    return {'id': f['id'], 'date': p['datetime'][:10], 'footprint': f['geometry'], 'url': f['assets']['image']['href'], 'epsg': p['proj:epsg'],
            'box': p['proj:bbox'], 'shape': p['proj:shape']}


def tile_boxes(x, y, z, epsg):
    """West, south, east, north of each tile in the photos' own coordinates (n x 4)."""
    from rasterio.warp import transform
    s, x, y = 2 * tm.HALF / 2 ** z, np.asarray(x, float), np.asarray(y, float)
    us, vs = [], []
    # corners and edge middles: a tile's edges curve very slightly in UTM
    for i, j in ((0, 0), (0.5, 0), (1, 0), (0, 0.5), (1, 0.5), (0, 1), (0.5, 1), (1, 1)):
        u, v = transform('EPSG:3857', f'EPSG:{epsg}', -tm.HALF + (x + i) * s, tm.HALF - (y + j) * s)
        us.append(u)
        vs.append(v)
    us, vs = np.array(us), np.array(vs)
    return np.column_stack((us.min(0), vs.min(0), us.max(0), vs.max(0)))


def rank(boxes, scenes, best=6):
    """For each tile, scene numbers from best to worst (-1 where there are no more). First the scenes that hold the whole tile, nearest
    center first; then those that hold part of it, nearest center first."""
    sb = np.array([s['box'] for s in scenes], float)
    sc = np.column_stack(((sb[:, 0] + sb[:, 2]) / 2, (sb[:, 1] + sb[:, 3]) / 2))
    out = np.full((len(boxes), best), -1, np.int32)
    k = min(best, len(scenes))
    for a in range(0, len(boxes), 20000):
        b = boxes[a:a + 20000, None, :]
        holds = (b[..., 0] >= sb[:, 0]) & (b[..., 1] >= sb[:, 1]) & (b[..., 2] <= sb[:, 2]) & (b[..., 3] <= sb[:, 3])
        meets = (b[..., 0] < sb[:, 2]) & (b[..., 1] < sb[:, 3]) & (b[..., 2] > sb[:, 0]) & (b[..., 3] > sb[:, 1])
        d = np.hypot((b[..., 0] + b[..., 2]) / 2 - sc[:, 0], (b[..., 1] + b[..., 3]) / 2 - sc[:, 1])
        score = np.where(holds, d, np.where(meets, d + 1e9, np.inf))
        order = np.argsort(score, axis=1, kind='stable')[:, :k]
        out[a:a + 20000, :k] = np.where(np.isfinite(np.take_along_axis(score, order, 1)), order, -1)
    return out


def main(argv=None):
    argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter).parse_args(argv)
    from shapely.geometry import shape
    from shapely.ops import unary_union
    log = common.get_log('scenes')
    counts = common.read_json(common.LIST / 'counts.json')
    if not counts or not all(g['ok'] for g in counts['gate_a']):
        raise SystemExit('STOP: run aerial.strips first; Gate A must pass.')
    # zoom 17 tiles reach a little past the county line, so ask for a slightly larger box
    w, s, e, n = counts['county_bounds']
    found = [record(f) for f in search((w - 0.004, s - 0.004, e + 0.004, n + 0.004))]
    if len({f['epsg'] for f in found}) != 1:
        raise SystemExit(f'STOP: expected photos in one UTM zone, found {sorted({f["epsg"] for f in found})}')
    county = unary_union([shape(f['geometry']) for f in common.read_json(common.LIST / 'county.geojson')['features']])
    for f in found:
        f['touches_county'] = shape(f['footprint']).intersects(county)
    common.write_json(common.LIST / 'scenes.json', found)
    dates = sorted({f['date'] for f in found})
    log.info('%d scenes in the box, %d touch the county; flown %s to %s on %d days', len(found), sum(f['touches_county'] for f in found),
             dates[0], dates[-1], len(dates))
    return 0


if __name__ == '__main__':
    sys.exit(main())
