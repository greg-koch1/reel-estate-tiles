"""Step 2: which tiles to make.  python -m aerial.strips

Zoom 17 covers the county. Zooms 18 and 19 cover strips around fishing water: about 100 m around streams, lakes, CPW's lakes and
fishing spots, and the valley floors beside bigger streams. The grid is one cell per zoom 19 tile, about 58 m here."""
import argparse
import io
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np
from rasterio import features
from rasterio.transform import Affine
from scipy.ndimage import distance_transform_edt
from shapely import make_valid, transform as move_points
from shapely.geometry import LineString, MultiPolygon, Point, Polygon, mapping, shape
from shapely.ops import unary_union

from . import common, streams, tilemath as tm

TIGER = 'https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/State_County/MapServer/1/query'
NHD = 'https://hydro.nationalmap.gov/arcgis/rest/services/NHDPlus_HR/MapServer'
CPW = 'https://ndismaps.nrel.colostate.edu/arcgis/rest/services/FishingAtlas2025/NonDisplay2025/MapServer'
TILES = 'https://tiles.topotrout.com/'
DEM = 'https://s3.amazonaws.com/elevation-tiles-prod/terrarium/11/{x}/{y}.png'

# 101.5, not 100: at 100 m the cells two over and one down from the water miss the limit by about a metre (Greg's choice, Dec 24;
# any width from 101.5 to 134 m gives the same cells)
STRIP_M, VALLEY_M, VALLEY_UP_M = 101.5, 1000.0, 5.0
FT = 0.3048
STREAM, LAKE, CPW_LAKE, CPW_SPOT, VALLEY = 1, 2, 4, 8, 16
REASONS = {'stream': STREAM, 'lake': LAKE, 'cpw_lake': CPW_LAKE, 'cpw_spot': CPW_SPOT, 'valley': VALLEY}
# measured on Dec 24 without the CPW lakes and spots; the last number is how far off a count may be
GATE_A = {19: (397997, 0.07), 18: (118815, 0.07), 17: (127000, 0.05)}


# --- rules ---

def stream_kind(props):
    """(is a strip stream, is a valley-source stream)"""
    if props.get('fcode') not in (46006, 55800):
        return False, False
    order = props.get('streamorde') or 0
    return bool((props.get('gnis_name') or '').strip()) or order >= 2, order >= 3


def keep_lake(ftype, km2, elev_m):
    if ftype == 460:
        return True
    high = elev_m >= 7000 * FT
    if ftype in (390, 436):
        return (km2 >= 0.004 and high) or (0.001 <= km2 < 0.004 and elev_m >= 9000 * FT)
    return ftype == 466 and km2 >= 0.01 and high


# --- the grid ---

class Grid:
    """Zoom 19 cells x0..x0+w, y0..y0+h. Row numbers grow southward, like tile numbers."""

    def __init__(self, x0, y0, w, h, z=19):
        self.x0, self.y0, self.w, self.h, self.z = x0, y0, w, h, z
        self.lat = tm.tile_to_lonlat(0, y0 + np.arange(h) + 0.5, z)[1]
        self.edge = tm.cell_edge_m(self.lat, z)[:, None]

    @classmethod
    def around(cls, west, south, east, north, extra_m=0.0, z=19):
        dlat = extra_m / 111320
        dlon = dlat / np.cos(np.radians((south + north) / 2))
        x0, y0 = tm.lonlat_to_tile(west - dlon, north + dlat, z)
        x1, y1 = tm.lonlat_to_tile(east + dlon, south - dlat, z)
        x0, y0 = int(np.floor(x0)), int(np.floor(y0))
        return cls(x0, y0, int(np.ceil(x1)) - x0, int(np.ceil(y1)) - y0, z)

    def bounds(self):
        w, n = tm.tile_to_lonlat(self.x0, self.y0, self.z)
        e, s = tm.tile_to_lonlat(self.x0 + self.w, self.y0 + self.h, self.z)
        return float(w), float(s), float(e), float(n)

    def to_cells(self, geom):
        """A lon/lat shape in cell units: x east from the west edge, y south from the north edge."""
        def f(p):
            x, y = tm.lonlat_to_tile(p[:, 0], p[:, 1], self.z)
            return np.column_stack((x - self.x0, y - self.y0))
        return move_points(geom, f)

    def burn(self, shapes, touched):
        shapes = [(s, 1) for s in shapes if not s.is_empty]
        if not shapes:
            return np.zeros((self.h, self.w), bool)
        return features.rasterize(shapes, (self.h, self.w), transform=Affine.identity(), all_touched=touched, dtype='uint8') > 0

    def lines(self, lines):
        """Every cell a line passes through."""
        return self.burn(lines, True)

    def polygons(self, polys):
        """Cells whose center is inside, plus every cell the outline passes through."""
        return self.burn(polys, False) | self.burn([p.boundary for p in polys], True)


def near(cells, edge, metres):
    """Cells whose center is within metres + half a cell edge of a marked cell's center."""
    if not cells.any():
        return np.zeros(cells.shape, bool)
    return distance_transform_edt(~cells) * edge <= metres + edge / 2


def valley(source, elev, edge, metres=VALLEY_M, up=VALLEY_UP_M):
    """Cells within metres + half a cell of a stream cell, and no more than `up` metres above that nearest stream cell."""
    if not source.any():
        return np.zeros(source.shape, bool)
    d, (r, c) = distance_transform_edt(~source, return_indices=True)
    return (d * edge <= metres + edge / 2) & (elev - elev[r, c] <= up)


def strip_mask(grid, elev, strip, source, lakes, cpw_lakes, cpw_spots):
    """The reason bits of each cell; 0 is outside the strips."""
    out = np.zeros((grid.h, grid.w), np.uint8)
    for bit, cells in ((STREAM, strip), (LAKE, lakes), (CPW_LAKE, cpw_lakes), (CPW_SPOT, cpw_spots)):
        out[near(cells, grid.edge, STRIP_M)] |= bit
    out[valley(source, elev, grid.edge)] |= VALLEY
    return out


def tiles_in(mask, grid, county_cells):
    """Zoom 19 tiles in the strips with their center in the county, and their zoom 18 parents."""
    r, c = np.nonzero(mask & county_cells)
    z19 = (c + grid.x0).astype(np.int32), (r + grid.y0).astype(np.int32)
    return z19, tm.pairs_unique(*tm.parent(*z19))


def tiles_touching(county, z=17):
    """Every tile that touches the county, not only those with their center inside."""
    g = Grid.around(*county.bounds, 0, z)
    polys = [g.to_cells(county)]
    r, c = np.nonzero(g.burn(polys, True) | g.polygons(polys))
    return (c + g.x0).astype(np.int32), (r + g.y0).astype(np.int32)


# --- inputs (every download is kept in larimer\sources) ---

def arcgis(url, params, path):
    def make():
        r = common.request('POST', url, data={**params, 'f': 'json'}, timeout=180).json()
        if 'error' in r:
            raise RuntimeError(f'{url}: {r["error"]}')
        return json.dumps(r).encode()
    # an ArcGIS server answers "error" with HTTP 200, often when it is busy
    for n in range(5):
        try:
            return json.loads(common.cached(path, make))
        except RuntimeError:
            if n == 4:
                raise
            time.sleep(3 * 2 ** n)


def arcgis_box(url, name, box, oid, offset, extra=None, workers=4):
    """Every feature that touches the box, in pages of 1,000."""
    base = {'where': '1=1', 'outFields': '*', 'geometry': ','.join(f'{v:.6f}' for v in box), 'geometryType': 'esriGeometryEnvelope',
            'inSR': 4326, 'spatialRel': 'esriSpatialRelIntersects', **(extra or {})}
    folder = common.SOURCES / name
    total = arcgis(url, {**base, 'returnCountOnly': 'true'}, folder / 'count.json')['count']
    page = {**base, 'outSR': 4326, 'orderByFields': oid, 'resultRecordCount': 1000, 'returnGeometry': 'true'}
    if offset:
        page['maxAllowableOffset'] = offset
    with ThreadPoolExecutor(workers) as pool:
        pages = pool.map(lambda o: arcgis(url, {**page, 'resultOffset': o}, folder / f'{o}.json'), range(0, max(total, 1), 1000))
        feats = [f for p in pages for f in p['features']]
    if len(feats) != total or len({f['attributes'][oid] for f in feats}) != total:
        raise RuntimeError(f'{name}: the server counted {total} features but sent {len(feats)}')
    return feats


def esri_polygon(geom):
    """An ArcGIS polygon as a valid shape: outer rings run clockwise, holes counter-clockwise."""
    rings = [r for r in (geom or {}).get('rings', []) if len(r) >= 4]
    if not rings:
        return None
    outer = [Polygon(r) for r in rings if _area2(r) < 0]
    holes = [Polygon(r) for r in rings if _area2(r) >= 0]
    fix = lambda ps: unary_union([p if p.is_valid else make_valid(p) for p in ps])
    g = fix(outer) if outer else fix(holes)
    if outer and holes:
        g = g.difference(fix(holes))
    parts = [p for p in getattr(g, 'geoms', [g]) if p.geom_type in ('Polygon', 'MultiPolygon')]
    g = unary_union(parts)
    return None if g.is_empty else g


def _area2(r):
    a = np.asarray(r, float)[:, :2]
    a = a - a[0]
    return float(np.sum(a[:-1, 0] * a[1:, 1] - a[1:, 0] * a[:-1, 1]))


def load_county():
    d = arcgis(TIGER, {'where': "STATE='08' AND COUNTY='069'", 'outFields': '*', 'outSR': 4326, 'returnGeometry': 'true'},
               common.SOURCES / 'county.json')
    f, = d['features']
    return esri_polygon(f['geometry']), float(f['attributes']['AREALAND']) / 1e6, float(f['attributes']['AREAWATER']) / 1e6


def load_streams(grid, log):
    """(strip lines, valley-source lines) in cell units."""
    idx = json.loads(common.cached(common.SOURCES / 'tiles.json', lambda: common.request('GET', TILES + 'tiles.json').content))
    file = idx['archives']['streams']['file']
    z, k = 14, 32  # a zoom 14 tile is 32 cells wide
    tiles = [(x, y) for y in range(grid.y0 // k, (grid.y0 + grid.h - 1) // k + 1) for x in range(grid.x0 // k, (grid.x0 + grid.w - 1) // k + 1)]
    data = streams.fetch_tiles(TILES + file, z, tiles, common.SOURCES / file, log.info)
    strip, source = [], []
    for (x, y), blob in data.items():
        for props, lines in streams.decode_lines(blob, 'flowlines'):
            s, v = stream_kind(props)
            if s or v:
                shapes = [LineString([(x * k - grid.x0 + a * k, y * k - grid.y0 + b * k) for a, b in ln]) for ln in lines]
                strip += shapes if s else []
                source += shapes if v else []
    return file, strip, source


def load_elevation(grid):
    """Metres above sea level per cell: one zoom 11 terrain pixel is one zoom 19 tile."""
    from PIL import Image
    out = np.zeros((grid.h, grid.w), np.float32)
    xs, ys = (range(a // 256, (a + n - 1) // 256 + 1) for a, n in ((grid.x0, grid.w), (grid.y0, grid.h)))
    todo = [(x, y) for y in ys for x in xs]
    get = lambda t: common.cached(common.SOURCES / 'terrain' / f'11-{t[0]}-{t[1]}.png',
                                  lambda: common.request('GET', DEM.format(x=t[0], y=t[1])).content)
    with ThreadPoolExecutor(8) as pool:
        for (x, y), png in zip(todo, pool.map(get, todo)):
            a = np.asarray(Image.open(io.BytesIO(png)).convert('RGB'), np.float32)
            e = a[..., 0] * 256 + a[..., 1] + a[..., 2] / 256 - 32768
            r0, c0 = y * 256 - grid.y0, x * 256 - grid.x0
            rs, cs = max(r0, 0), max(c0, 0)
            re, ce = min(r0 + 256, grid.h), min(c0 + 256, grid.w)
            out[rs:re, cs:ce] = e[rs - r0:re - r0, cs - c0:ce - c0]
    return out


def lake_elevation(poly, grid, elev, n=20):
    """The lowest ground at up to n vertices spread along the outer ring (in cell units)."""
    ring = max(getattr(poly, 'geoms', [poly]), key=lambda p: p.area).exterior
    pts = np.asarray(ring.coords)[:-1, :2]
    pts = pts[np.unique(np.linspace(0, len(pts) - 1, min(n, len(pts))).round().astype(int))]
    c, r = np.floor(pts).astype(int).T
    ok = (r >= 0) & (r < grid.h) & (c >= 0) & (c < grid.w)
    return float(elev[r[ok], c[ok]].min()) if ok.any() else float('nan')


# --- outputs ---

COLORS = {STREAM: (56, 142, 220), LAKE: (20, 70, 170), CPW_LAKE: (240, 140, 30), CPW_SPOT: (220, 40, 60), VALLEY: (120, 190, 110)}


def preview(mask, county_cells, county_line, path):
    from PIL import Image
    h, w = mask.shape[0] // 2 * 2, mask.shape[1] // 2 * 2
    img = np.where(county_cells[:h:2, :w:2, None], 245, 225).astype(np.uint8).repeat(3, 2)
    for bit in (VALLEY, STREAM, LAKE, CPW_LAKE, CPW_SPOT):  # the last one drawn wins
        own = (mask[:h, :w] & bit > 0)
        if bit in (CPW_LAKE, CPW_SPOT):
            own &= (mask[:h, :w] & (STREAM | LAKE | VALLEY)) == 0  # only what CPW adds
        img[own.reshape(h // 2, 2, w // 2, 2).any((1, 3))] = COLORS[bit]
    img[county_line[:h, :w].reshape(h // 2, 2, w // 2, 2).any((1, 3))] = (30, 30, 30)
    Image.fromarray(img).save(path)


def outline(mask, grid):
    """The strips as one lon/lat shape, simplified to about 5 m."""
    polys = [shape(s) for s, v in features.shapes(mask.astype(np.uint8), mask=mask, connectivity=4) if v]
    tol = 5 / float(grid.edge.mean())
    back = lambda p: np.column_stack(tm.tile_to_lonlat(p[:, 0] + grid.x0, p[:, 1] + grid.y0, grid.z))
    return [move_points(p.simplify(tol), back) for p in polys]


def geojson(path, shapes, props=None):
    def rounded(c):
        return [rounded(x) for x in c] if isinstance(c[0], (list, tuple)) else [round(float(c[0]), 6), round(float(c[1]), 6)]
    feats = [{'type': 'Feature', 'properties': props or {}, 'geometry': {'type': g.geom_type, 'coordinates': rounded(mapping(g)['coordinates'])}}
             for g in shapes]
    common.write_json(path, {'type': 'FeatureCollection', 'features': feats}, indent=None)


def check_gate(baseline, z17):
    """[(zoom, count, expected, difference, passes)]"""
    out = []
    for z, n in ((19, baseline['z19']), (18, baseline['z18']), (17, z17)):
        want, within = GATE_A[z]
        out.append((z, n, want, n / want - 1, abs(n / want - 1) <= within))
    return out


def main(argv=None):
    argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter).parse_args(argv)
    log, t0 = common.get_log('strips'), time.time()
    county, land, water = load_county()
    from pyproj import Geod
    measured = abs(Geod(ellps='GRS80').geometry_area_perimeter(county)[0]) / 1e6
    log.info('County: %.0f km² land + %.0f km² water; its outline measures %.0f km²', land, water, measured)
    if abs(land - 6723) > 2 or abs(water - 99) > 2 or abs(measured - land - water) > 10:
        raise SystemExit('STOP: the county outline is not what was expected.')
    grid = Grid.around(*county.bounds, 1500)
    box = grid.bounds()
    log.info('Grid: %d x %d cells, %.1f to %.1f m', grid.w, grid.h, grid.edge.min(), grid.edge.max())

    # the servers are independent, so ask them at the same time
    with ThreadPoolExecutor(6) as pool:
        jobs = dict(
            elev=pool.submit(load_elevation, grid), streams=pool.submit(load_streams, grid, log),
            lakes=pool.submit(arcgis_box, f'{NHD}/9/query', 'nhd-waterbody', box, 'OBJECTID', 0.0001),
            areas=pool.submit(arcgis_box, f'{NHD}/8/query', 'nhd-area-460', box, 'OBJECTID', 0.0001, {'where': 'ftype=460'}),
            cpw=pool.submit(arcgis_box, f'{CPW}/11/query', 'cpw-lakes', box, 'OBJECTID', 0.00005),
            spots=pool.submit(arcgis_box, f'{CPW}/0/query', 'cpw-spots', box, 'OBJECTID_12', None))
        got = {k: j.result() for k, j in jobs.items()}
    elev, (stream_file, strip, source) = got['elev'], got['streams']
    log.info('%s: %d strip lines, %d valley-source lines', stream_file, len(strip), len(source))

    kept, tested, by_type = [], 0, {}
    for f in got['lakes'] + got['areas']:
        a, p = f['attributes'], esri_polygon(f['geometry'])
        if p is None:
            continue
        tested += 1
        cells = grid.to_cells(p)
        if keep_lake(a['ftype'], a['areasqkm'] or 0, lake_elevation(cells, grid, elev)):
            kept.append(cells)
            by_type[a['ftype']] = by_type.get(a['ftype'], 0) + 1
    log.info('Lakes: %d + %d features, %d with an outline, %d kept %s', len(got['lakes']), len(got['areas']), tested, len(kept), by_type)

    circle = lambda lon, lat: Polygon([(lon + 100 / 111320 / np.cos(np.radians(lat)) * np.cos(t), lat + 100 / 111320 * np.sin(t))
                                       for t in np.linspace(0, 2 * np.pi, 33)[:-1]])
    cpw_polys, circles = [], 0
    for f in got['cpw']:
        g = f.get('geometry') or {}
        p = esri_polygon(g)
        if p is None and 'x' in g:
            p, circles = circle(g['x'], g['y']), circles + 1
        if p is not None:
            cpw_polys.append(grid.to_cells(p))
    spots = [grid.to_cells(Point(f['geometry']['x'], f['geometry']['y'])) for f in got['spots'] if 'x' in (f.get('geometry') or {})]
    log.info('CPW: %d lakes (%d as circles), %d fishing spots', len(cpw_polys), circles, len(spots))

    spot_cells = np.zeros((grid.h, grid.w), bool)
    for p in spots:
        if 0 <= p.x < grid.w and 0 <= p.y < grid.h:
            spot_cells[int(p.y), int(p.x)] = True
    mask = strip_mask(grid, elev, grid.lines(strip), grid.lines(source), grid.polygons(kept), grid.polygons(cpw_polys), spot_cells)
    cc = grid.to_cells(county)
    inside = grid.burn([cc], False)
    z19, z18 = tiles_in(mask > 0, grid, inside)
    b19, b18 = tiles_in((mask & (STREAM | LAKE | VALLEY)) > 0, grid, inside)
    z17 = tiles_touching(county)

    np.savez_compressed(common.LIST / 'tiles.npz', x17=z17[0], y17=z17[1], x18=z18[0], y18=z18[1], x19=z19[0], y19=z19[1])
    np.savez_compressed(common.LIST / 'strips.npz', mask=mask, county=inside, x0=grid.x0, y0=grid.y0, zoom=19, bits=json.dumps(REASONS))
    base = {'z19': len(b19[0]), 'z18': len(b18[0])}
    gate = check_gate(base, len(z17[0]))
    counts = {
        'z17': len(z17[0]), 'z18': len(z18[0]), 'z19': len(z19[0]), 'without_cpw': base,
        'cpw_adds': {'z19': len(z19[0]) - base['z19'], 'z18': len(z18[0]) - base['z18']},
        'z19_cells_by_reason': {k: int(((mask & b) > 0)[inside].sum()) for k, b in REASONS.items()},
        'grid': {'w': grid.w, 'h': grid.h, 'x0': grid.x0, 'y0': grid.y0}, 'county_bounds': [round(v, 6) for v in county.bounds],
        'streams_file': stream_file, 'lakes_in_box': len(got['lakes']) + len(got['areas']), 'lakes_kept': len(kept), 'lakes_kept_by_type': by_type,
        'cpw_lakes': len(cpw_polys), 'cpw_spots': len(spots), 'gate_a': [dict(zip(('zoom', 'count', 'expected', 'off', 'ok'), g)) for g in gate],
        'seconds': round(time.time() - t0, 1)}
    common.write_json(common.LIST / 'counts.json', counts)
    preview(mask * inside, inside, grid.lines([cc.boundary]), common.LIST / 'preview.png')
    geojson(common.LIST / 'county.geojson', [county], {'name': 'Larimer County'})
    geojson(common.LIST / 'strips.geojson', outline((mask > 0) & inside, grid))

    log.info('Tiles: zoom 17 %d, zoom 18 %d, zoom 19 %d', counts['z17'], counts['z18'], counts['z19'])
    log.info('CPW lakes and spots add %d zoom 19 (%.1f%%) and %d zoom 18 (%.1f%%)', counts['cpw_adds']['z19'], 100 * counts['cpw_adds']['z19'] / base['z19'],
             counts['cpw_adds']['z18'], 100 * counts['cpw_adds']['z18'] / base['z18'])
    for z, n, want, off, ok in gate:
        log.info('Gate A, zoom %d%s: %d against %d, %+.1f%%: %s', z, '' if z == 17 else ' without CPW', n, want, 100 * off, 'pass' if ok else 'FAIL')
    if not all(g[4] for g in gate):
        log.error('STOP: Gate A failed. Nothing further should run.')
        return 1
    log.info('Gate A passed in %.0f s. Lists are in %s', time.time() - t0, common.LIST)
    return 0


if __name__ == '__main__':
    sys.exit(main())
