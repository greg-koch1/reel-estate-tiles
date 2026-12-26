import numpy as np
import pytest

from aerial import tilemath as tm


def test_known_tiles():
    assert [int(v) for v in tm.lonlat_to_tile(0, 0, 1)] == [1, 1]
    # OpenStreetMap's own formula, worked out for Poudre Park
    x, y = tm.lonlat_to_tile(-105.2975, 40.6905, 17)
    assert (int(x), int(y)) == (27198, 49291)


def test_round_trip():
    lon, lat = np.array([-106.2, -105.0, 12.5]), np.array([41.0, 40.2, -33.0])
    back = tm.tile_to_lonlat(*tm.lonlat_to_tile(lon, lat, 19), 19)
    np.testing.assert_allclose(back, (lon, lat), atol=1e-9)


def test_bounds_agree_with_pyproj():
    from pyproj import Transformer
    w, s, e, n = tm.bounds_lonlat(27198, 49291, 17)
    assert w <= -105.2975 < e and s < 40.6905 <= n
    f = Transformer.from_crs(4326, 3857, always_xy=True).transform
    np.testing.assert_allclose((*f(w, s), *f(e, n)), tm.bounds_mercator(27198, 49291, 17), atol=1e-6)


def test_block_bounds():
    one, two = tm.bounds_mercator(10, 20, 18), tm.bounds_mercator(11, 21, 18)
    assert tm.bounds_mercator(10, 20, 18, 2, 2) == pytest.approx((one[0], two[1], two[2], one[3]))


def test_cell_edge():
    assert tm.cell_edge_m(0) == pytest.approx(76.437, abs=0.001)
    assert tm.cell_edge_m(40.6) == pytest.approx(76.437 * np.cos(np.radians(40.6)), abs=0.001)
    assert 57 < tm.cell_edge_m(40.6) < 59


def test_parents_and_children():
    kids = tm.children(5, 9)
    assert kids == [(10, 18), (11, 18), (10, 19), (11, 19)]
    assert all(tm.parent(*k) == (5, 9) for k in kids)
    assert tm.parent(43, 77, 2) == (10, 19)


def test_pairs_unique():
    x, y = tm.pairs_unique(np.array([3, 1, 3, 1]), np.array([7, 8, 7, 2]))
    assert list(zip(x.tolist(), y.tolist())) == [(1, 2), (3, 7), (1, 8)]
