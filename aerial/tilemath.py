"""Web map tiles: Web Mercator, XYZ numbering (y grows southward)."""
import math

import numpy as np

R = 6378137.0
HALF = math.pi * R  # the edge of the Web Mercator square, in its metres
MAX_LAT = 85.0511287798066


def lonlat_to_tile(lon, lat, z):
    """Fractional tile coordinates; the floor is the tile."""
    n = 2 ** z
    lat = np.radians(np.clip(lat, -MAX_LAT, MAX_LAT))
    return (np.asarray(lon) + 180) / 360 * n, (1 - np.arcsinh(np.tan(lat)) / math.pi) / 2 * n


def tile_to_lonlat(x, y, z):
    """The north-west corner of tile (x, y); fractions are points inside it."""
    n = 2 ** z
    return np.asarray(x) / n * 360 - 180, np.degrees(np.arctan(np.sinh(math.pi * (1 - 2 * np.asarray(y) / n))))


def bounds_lonlat(x, y, z):
    w, n = tile_to_lonlat(x, y, z)
    e, s = tile_to_lonlat(x + 1, y + 1, z)
    return float(w), float(s), float(e), float(n)


def bounds_mercator(x, y, z, nx=1, ny=1):
    """West, south, east, north in EPSG:3857 metres of a block of nx by ny tiles."""
    s = 2 * HALF / 2 ** z
    return -HALF + x * s, HALF - (y + ny) * s, -HALF + (x + nx) * s, HALF - y * s


def cell_edge_m(lat, z=19):
    """Length on the ground of a tile's edge: 76.437 m x cos(latitude) at zoom 19."""
    return 2 * HALF / 2 ** z * np.cos(np.radians(lat))


def parent(x, y, levels=1):
    return x >> levels, y >> levels


def children(x, y):
    """The four tiles one zoom deeper, in reading order: NW, NE, SW, SE."""
    return [(2 * x + i, 2 * y + j) for j in (0, 1) for i in (0, 1)]


def pairs_unique(x, y):
    """Unique (x, y) pairs, sorted by y then x."""
    key = np.unique((np.asarray(y, np.int64) << 32) | np.asarray(x, np.int64))
    return (key & 0xFFFFFFFF).astype(np.int32), (key >> 32).astype(np.int32)
