"""Reads pieces of a photo over the internet, never a whole file. Waits and tries again when the server is busy."""
import random
import time

import numpy as np
import rasterio
from rasterio.windows import Window

from . import common, scenes

GDAL = dict(
    GDAL_DISABLE_READDIR_ON_OPEN='EMPTY_DIR', CPL_VSIL_CURL_ALLOWED_EXTENSIONS='.tif', GDAL_HTTP_MULTIRANGE='YES',
    GDAL_HTTP_MERGE_CONSECUTIVE_RANGES='YES', VSI_CACHE='TRUE', GDAL_HTTP_MAX_RETRY='5', GDAL_HTTP_RETRY_DELAY='2',
    GDAL_CACHEMAX=96 * 2 ** 20,  # for each worker; a block is read once, so more would only take memory
    GDAL_HTTP_CONNECTTIMEOUT='20', GDAL_HTTP_LOW_SPEED_TIME='45', GDAL_HTTP_LOW_SPEED_LIMIT='1000',  # a stalled download fails
    CPL_VSIL_CURL_NON_CACHED='/vsicurl/https://naipeuwest.blob.core.windows.net/')  # a failed address isn't remembered as missing


class ReadFailed(Exception):
    pass


class Reader:
    """Open photos, by scene and level: None is the full 30 cm photo, 0 its half-size copy."""

    def __init__(self, token=None, sleep=time.sleep, tries=6):
        self.token, self.sleep, self.tries = token or scenes.Token(), sleep, tries
        self.open, self.reads, self.failed, self.retries = {}, 0, 0, 0
        rasterio.Env(**GDAL).__enter__()  # for the life of the process

    def _dataset(self, scene, level):
        url, key = scene['url'], (scene['id'], level)
        remote = url.startswith('http')
        token = self.token.get() if remote else ''
        have = self.open.get(key)
        if have and have[0] == token:
            return have[1]
        self.drop(key)
        while len(self.open) >= 3:  # each open photo keeps up to 25 MB
            self.drop(next(iter(self.open)))
        ds = rasterio.open(f'/vsicurl/{url}?{token}' if remote else url, **({} if level is None else {'overview_level': level}))
        self.open[key] = (token, ds)
        return ds

    def drop(self, key):
        have = self.open.pop(key, None)
        if have:
            have[1].close()

    def use(self, scene, level, what):
        """what(dataset), tried again after a wait. Each call counts as one read."""
        self.reads += 1
        for n in range(self.tries):
            try:
                return what(self._dataset(scene, level))
            except (rasterio.errors.RasterioError, rasterio._err.CPLE_BaseError, RuntimeError) as e:
                err = common.redact(f'{e} {e.__cause__ or ""}')
            self.drop((scene['id'], level))
            if n + 1 == self.tries:
                break
            self.retries += 1
            if '403' in err or '401' in err:
                self.token.refresh()
            self.sleep(min(90, 4 * 2 ** n) * random.uniform(0.7, 1.3))
        self.failed += 1
        raise ReadFailed(f'{scene["id"]}: {err.strip()[:300]}')

    def area(self, scene, level, boxes, margin=8):
        """The photo's pixels around the boxes (west, south, east, north in its coordinates). Only the blocks those boxes touch are read;
        the rest of the array stays 0. Returns (bands x rows x columns, transform), or None when no box meets the photo."""
        shape, block, tf = self.use(scene, level, lambda d: (d.shape, d.block_shapes[0], d.transform))
        need = blocks(boxes, shape, block, tf, margin)
        if not need:
            return None
        rows, cols = [r for r, _ in need], [c for _, c in need]
        r0, c0, (bh, bw) = min(rows), min(cols), block
        grid = np.zeros((max(rows) - r0 + 1, max(cols) - c0 + 1), bool)
        for r, c in need:
            grid[r - r0, c - c0] = True
        top, left = r0 * bh, c0 * bw
        out = np.zeros((4, min(grid.shape[0] * bh, shape[0] - top), min(grid.shape[1] * bw, shape[1] - left)), np.uint8)
        for r, c, h, w in rectangles(grid):
            y, x = r * bh, c * bw
            h, w = min(h * bh, out.shape[1] - y), min(w * bw, out.shape[2] - x)
            out[:, y:y + h, x:x + w] = self.use(scene, level, lambda d: d.read([1, 2, 3, 4], window=Window(left + x, top + y, w, h)))
        return out, tf @ rasterio.Affine.translation(left, top)


def blocks(boxes, shape, block, tf, margin=8):
    """The set of (row, column) blocks that the boxes touch."""
    b = np.asarray(boxes, float)
    c0, c1 = np.floor((b[:, 0] - tf.c) / tf.a) - margin, np.ceil((b[:, 2] - tf.c) / tf.a) + margin
    r0, r1 = np.floor((b[:, 3] - tf.f) / tf.e) - margin, np.ceil((b[:, 1] - tf.f) / tf.e) + margin
    out = set()
    for a, z, k, m in zip(np.maximum(c0, 0), np.minimum(c1, shape[1]), np.maximum(r0, 0), np.minimum(r1, shape[0])):
        if a < z and k < m:
            for r in range(int(k) // block[0], (int(m) - 1) // block[0] + 1):
                for c in range(int(a) // block[1], (int(z) - 1) // block[1] + 1):
                    out.add((r, c))
    return out


def rectangles(grid):
    """Cuts the marked cells into rectangles (row, column, rows, columns), so that one request brings many blocks."""
    left, out = grid.copy(), []
    for r in range(grid.shape[0]):
        c = 0
        while c < grid.shape[1]:
            if not left[r, c]:
                c += 1
                continue
            w = 1
            while c + w < grid.shape[1] and left[r, c + w]:
                w += 1
            h = 1
            while r + h < grid.shape[0] and left[r + h, c:c + w].all():
                h += 1
            left[r:r + h, c:c + w] = False
            out.append((r, c, h, w))
            c += w
    return out
