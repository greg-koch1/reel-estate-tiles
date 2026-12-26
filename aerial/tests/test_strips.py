import numpy as np
import pytest
from shapely.geometry import LineString, Point, Polygon, box

from aerial import strips as s, streams, tilemath as tm

FT = 0.3048


@pytest.fixture
def grid():
    """60 x 60 cells near Poudre Park; a cell is about 58 m."""
    x, y = tm.lonlat_to_tile(-105.2975, 40.6905, 19)
    return s.Grid(int(x) - 30, int(y) - 30, 60, 60)


def none(g):
    return np.zeros((g.h, g.w), bool)


def flat(g):
    return np.full((g.h, g.w), 1500, np.float32)


# --- filters ---

@pytest.mark.parametrize('props,want', [
    ({'fcode': 46006, 'gnis_name': 'Elkhorn Creek', 'streamorde': 1}, (True, False)),
    ({'fcode': 46006, 'streamorde': 1}, (False, False)),
    ({'fcode': 46006, 'gnis_name': ' ', 'streamorde': 1}, (False, False)),
    ({'fcode': 46006, 'gnis_name': None, 'streamorde': 2}, (True, False)),
    ({'fcode': 55800, 'streamorde': 3}, (True, True)),
    ({'fcode': 46003, 'gnis_name': 'Dry Creek', 'streamorde': 4}, (False, False)),
    ({'fcode': 46007, 'gnis_name': 'Wash', 'streamorde': 3}, (False, False)),
    ({'fcode': 33600, 'gnis_name': 'Big Canal', 'streamorde': 3}, (False, False)),
    ({'fcode': 42801, 'gnis_name': 'Pipe', 'streamorde': 3}, (False, False)),
    ({}, (False, False)),
])
def test_stream_filter(props, want):
    assert s.stream_kind(props) == want


@pytest.mark.parametrize('ftype,km2,feet,want', [
    (390, 0.004, 7000, True), (436, 0.004, 7000, True), (390, 0.004, 6999, False), (390, 5.0, 5400, False),
    (390, 0.0039, 8999, False), (390, 0.0039, 9000, True), (436, 0.001, 9000, True), (390, 0.0009, 11000, False),
    (466, 0.01, 7000, True), (466, 0.0099, 11000, False), (466, 0.01, 6999, False),
    (460, 0.0001, 5000, True), (361, 1.0, 9000, False), (378, 1.0, 12000, False),
])
def test_lake_filter(ftype, km2, feet, want):
    assert s.keep_lake(ftype, km2, feet * FT) is want


def test_lake_without_elevation_is_dropped():
    assert not s.keep_lake(390, 1.0, float('nan'))


def test_lake_elevation_is_the_lowest_on_the_shore(grid):
    e = flat(grid)
    e[20, 10] = 1400
    e[15, 15] = 100  # in the middle of the lake, not on its outline
    assert s.lake_elevation(Polygon([(10.5, 10.5), (20.5, 10.5), (20.5, 20.5), (10.5, 20.5)]), grid, e) == 1400


def test_esri_polygon_hole():
    outer, hole = [[0, 0], [0, 4], [4, 4], [4, 0], [0, 0]], [[1, 1], [2, 1], [2, 2], [1, 2], [1, 1]]
    assert s.esri_polygon({'rings': [outer, hole]}).area == 15
    assert s.esri_polygon({'rings': []}) is None and s.esri_polygon(None) is None


# --- cells ---

def test_line_marks_every_cell_it_passes(grid):
    got = grid.lines([LineString([(5.5, 5.5), (8.5, 6.4)])])
    want = set()
    for t in np.linspace(0, 1, 5001):
        want.add((int(5.5 + 0.9 * t), int(5.5 + 3 * t)))
    assert want <= set(zip(*map(lambda a: a.tolist(), np.nonzero(got)))) and got.sum() == len(want)


def test_grid_lonlat_to_cells(grid):
    lon, lat = tm.tile_to_lonlat(grid.x0 + 7.25, grid.y0 + 3.5, 19)
    p = grid.to_cells(Point(lon, lat))
    assert (p.x, p.y) == pytest.approx((7.25, 3.5), abs=1e-5)


def test_polygon_fill_and_outline(grid):
    # its outline clips the cells around it, whose centers are outside
    got = grid.polygons([box(10.8, 10.8, 14.2, 14.2)])
    want = none(grid)
    want[10:15, 10:15] = True
    assert (got == want).all()
    tiny = grid.polygons([box(30.1, 30.1, 30.2, 30.2)])  # smaller than a cell and away from its center
    assert tiny.sum() == 1 and tiny[30, 30]


def test_line_band_is_100_m(grid):
    line = none(grid)
    line[30, :] = True
    got = s.strip_mask(grid, flat(grid), line, none(grid), none(grid), none(grid), none(grid))
    # 101.5 m + half a cell (29 m) reaches centers 58 and 116 m away, not 174 m
    assert sorted(set(np.nonzero(got)[0])) == [28, 29, 30, 31, 32]
    assert set(np.unique(got)) == {0, s.STREAM}


def test_band_takes_two_over_and_one_down(grid):
    dot = none(grid)
    dot[30, 30] = True
    got = s.strip_mask(grid, flat(grid), dot, none(grid), none(grid), none(grid), none(grid))
    assert got[31, 32] and got[28, 29] and not got[32, 32] and got.sum() == 21


def test_near_uses_each_rows_own_cell_edge():
    cells = np.zeros((3, 9), bool)
    cells[:, 4] = True
    edge = np.array([[58.0], [80.0], [250.0]])  # reaches 129 / 140 / 225 m
    assert s.near(cells, edge, 100).sum(1).tolist() == [5, 3, 1]


def test_lake_fill_and_ring(grid):
    lake = grid.polygons([box(20, 20, 30, 30).buffer(-0.01)])
    got = s.strip_mask(grid, flat(grid), none(grid), none(grid), lake, none(grid), none(grid))
    assert got[25, 25] == s.LAKE and got[25, 18] == s.LAKE and got[25, 17] == 0 and got[25, 31] == s.LAKE and got[25, 32] == 0
    assert got[18, 18] == 0  # the corner is 2 cells away both ways: 164 m


def test_cpw_lake_counts_at_low_elevation(grid):
    pond = grid.polygons([box(20.4, 20.4, 20.6, 20.6)])
    got = s.strip_mask(grid, flat(grid), none(grid), none(grid), none(grid), pond, none(grid))
    assert not s.keep_lake(390, 0.0005, 1500)
    assert got[20, 20] == s.CPW_LAKE and got[20, 22] == s.CPW_LAKE and got[20, 23] == 0


def test_valley_by_distance_and_height(grid):
    src, e = none(grid), flat(grid)
    src[30, :] = True
    e[31, 5], e[31, 6] = 1505, 1505.1
    e[40, :] = 1400  # lower ground across the river still counts
    got = s.valley(src, e, grid.edge)
    assert got[31, 5] and not got[31, 6] and got[40, 20]
    reach = int((1000 + grid.edge[30, 0] / 2) // grid.edge[30, 0])
    assert got[30 + reach, 20] and not got[30 + reach + 1, 20]


def test_valley_height_is_from_the_nearest_stream_cell(grid):
    src, e = none(grid), flat(grid)
    src[10, :], src[20, :] = True, True
    e[10, :], e[20, :] = 1500, 1600
    e[12, :], e[18, :] = 1510, 1604
    got = s.valley(src, e, grid.edge)
    assert not got[12, 30] and got[18, 30]


def test_nothing_in_nothing_out(grid):
    z = none(grid)
    assert not s.strip_mask(grid, flat(grid), z, z, z, z, z).any()


# --- tiles ---

def test_county_clip_and_zoom_18(grid):
    county = grid.burn([box(0, 0, 10.6, 60)], False)  # the center of column 10 is inside
    mask = none(grid)
    mask[31, 8:14] = True
    (x, y), (px, py) = s.tiles_in(mask, grid, county)
    assert x.tolist() == [grid.x0 + c for c in (8, 9, 10)] and set(y) == {grid.y0 + 31}
    assert sorted(zip(px.tolist(), py.tolist())) == sorted({(a // 2, (grid.y0 + 31) // 2) for a in x.tolist()})


def test_zoom_17_touches():
    # from just inside one tile to just inside the tile 2 east and 1 south: 6 tiles, though most centers are outside
    w, n = tm.tile_to_lonlat(1000.9, 2000.9, 17)
    e, so = tm.tile_to_lonlat(1002.1, 2001.1, 17)
    x, y = s.tiles_touching(box(w, so, e, n))
    assert sorted(zip(x.tolist(), y.tolist())) == [(a, b) for a in (1000, 1001, 1002) for b in (2000, 2001)]


def test_gate_a():
    ok = lambda a, b, c: [g[4] for g in s.check_gate({'z19': a, 'z18': b}, c)]
    assert ok(397997, 118815, 127000) == [True, True, True]
    assert ok(397997 * 1.08, 118815 * 0.92, 127000 * 1.06) == [False, False, False]


# --- the vector tile reader ---

def _v(n):
    out = b''
    while True:
        out += bytes([n & 127 | (128 if n > 127 else 0)])
        n >>= 7
        if not n:
            return out


def _msg(n, b):
    return _v(n << 3 | 2) + _v(len(b)) + b


def test_decode_lines():
    zz = lambda n: _v(n << 1 if n >= 0 else -n * 2 - 1)
    geom = _v(1 | 1 << 3) + zz(1024) + zz(2048) + _v(2 | 2 << 3) + zz(1024) + zz(0) + zz(-2048) + zz(-2048)
    feat = _msg(2, _v(0) + _v(0) + _v(1) + _v(1)) + _v(3 << 3) + _v(2) + _msg(4, geom)
    layer = _msg(1, b'flowlines') + _msg(2, feat) + _msg(3, b'gnis_name') + _msg(3, b'fcode')
    layer += _msg(4, _msg(1, b'Joe Wright Creek')) + _msg(4, _v(5 << 3) + _v(46006)) + _v(5 << 3) + _v(4096)
    tile = _msg(3, layer)
    assert streams.decode_lines(tile, 'flowlines') == [
        ({'gnis_name': 'Joe Wright Creek', 'fcode': 46006}, [[(0.25, 0.5), (0.5, 0.5), (0.0, 0.0)]])]
    assert streams.decode_lines(tile, 'other') == []
