import io
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import numpy as np
import pytest
import rasterio
from PIL import Image
from pmtiles.reader import MmapSource, Reader as PmReader
from pmtiles.tile import Compression, TileType
from rasterio.warp import transform

from aerial import common, cut, pack, pilot, reading, scenes as sc, store as st, tilemath as tm

UTM = 'EPSG:26913'
X18, Y18 = (int(v) for v in tm.lonlat_to_tile(-105.2975, 40.6905, 18))


def photo(path, west, north, w, h, paint):
    """A small photo like NAIP's: 4 bands, 30 cm, UTM 13N, 512-pixel blocks, with a half-size copy. paint(east, north) gives the bands."""
    e, n = np.meshgrid(west + 0.3 * (np.arange(w) + 0.5), north - 0.3 * (np.arange(h) + 0.5))
    px = np.stack([np.broadcast_to(np.asarray(b, np.uint8), (h, w)) for b in paint(e, n)])
    with rasterio.open(path, 'w', driver='GTiff', width=w, height=h, count=4, dtype='uint8', crs=UTM, tiled=True, blockxsize=512, blockysize=512,
                       compress='deflate', transform=rasterio.Affine(0.3, 0, west, 0, -0.3, north)) as d:
        d.write(px)
        d.build_overviews([2], rasterio.enums.Resampling.average)
    return {'id': path.stem, 'url': str(path), 'epsg': 26913, 'box': [west, north - 0.3 * h, west + 0.3 * w, north], 'shape': [h, w], 'date': '2023-09-25'}


def flat(r, g, b, nir=50):
    return lambda e, n: (np.full(e.shape, r), np.full(e.shape, g), np.full(e.shape, b), np.full(e.shape, nir))


@pytest.fixture
def middle():
    """The center of zoom 18 tile X18, Y18 in UTM."""
    w, s, e, n = sc.tile_boxes([X18], [Y18], 18, 26913)[0]
    return (w + e) / 2, (s + n) / 2


def lists_for(x18s, y18s, kids=lambda x, y: True, z17=True):
    z19 = [c for x, y in zip(x18s, y18s) for c in tm.children(x, y) if kids(*c)]
    z17s = sorted({(x >> 1, y >> 1) for x, y in zip(x18s, y18s)}) if z17 else []
    arr = lambda ps: tuple(np.array(v, np.int32) for v in (zip(*ps) if ps else ([], [])))
    return {17: arr(z17s), 18: arr(list(zip(x18s, y18s))), 19: arr(z19)}


def one(lists, scenes, z=18):
    return next(u for u in cut.plan(lists, scenes) if u['z'] == z)


# --- which photo ---

def test_rank_prefers_whole_tiles_then_nearest_center():
    tile = np.array([[100, 100, 200, 200]], float)
    box = lambda *b: {'box': b}
    far, near, part, away = box(0, 0, 1000, 1000), box(50, 50, 400, 400), box(150, 100, 260, 200), box(900, 900, 990, 990)
    assert sc.rank(tile, [far, near, part, away]).tolist() == [[1, 0, 2, -1, -1, -1]]
    # nearest of the partial ones when none holds the whole tile
    assert sc.rank(tile, [box(190, 100, 900, 200), part]).tolist()[0][:3] == [1, 0, -1]


def test_tile_boxes_hold_the_tile():
    b = sc.tile_boxes([X18], [Y18], 18, 26913)[0]
    w, s, e, n = tm.bounds_lonlat(X18, Y18, 18)
    x, y = transform('EPSG:4326', UTM, [w, e, w, e], [s, s, n, n])
    assert b == pytest.approx((min(x), min(y), max(x), max(y)), abs=0.01)
    assert 114 < b[2] - b[0] < 119


# --- reading ---

def test_rectangles_cover_exactly_the_marked_cells():
    rng = np.random.default_rng(1)
    for share in (0.2, 0.6, 1.0):
        g = rng.random((9, 13)) < share
        got = np.zeros(g.shape, int)
        for r, c, h, w in reading.rectangles(g):
            got[r:r + h, c:c + w] += 1
        assert (got == g).all()
    assert reading.rectangles(np.ones((9, 13), bool)) == [(0, 0, 9, 13)]


def test_reads_only_the_blocks_it_needs(tmp_path, middle):
    s = photo(tmp_path / 'a.tif', middle[0] - 450, middle[1] + 450, 3000, 3000, flat(9, 9, 9))
    r = reading.Reader()
    px, tf = r.area(s, None, [[middle[0] - 5, middle[1] - 5, middle[0] + 5, middle[1] + 5]])
    assert px.shape == (4, 512, 512) and (tf.c, tf.f) == pytest.approx((middle[0] - 450 + 512 * 2 * 0.3, middle[1] + 450 - 512 * 2 * 0.3))
    assert r.area(s, None, [[0, 0, 10, 10]]) is None


def test_read_retries_waits_and_hides_the_token(tmp_path, middle):
    s = photo(tmp_path / 'a.tif', middle[0], middle[1], 600, 600, flat(9, 9, 9))
    waits, fresh = [], []

    class T:
        get = lambda self: 'x'
        refresh = lambda self: fresh.append(1)
    r = reading.Reader(T(), waits.append, tries=4)
    left = [2]

    def flaky(d):
        if left[0]:
            left[0] -= 1
            raise RuntimeError('HTTP response code: 403 https://h/a.tif?sv=1&sig=SECRET')
        return d.count
    assert r.use(s, None, flaky) == 4 and len(waits) == 2 and waits[1] > waits[0] and len(fresh) == 2
    assert (r.reads, r.retries, r.failed) == (1, 2, 0)

    def dead(d):
        raise RuntimeError('503 for /vsicurl/https://h/a.tif?sv=1&sig=SECRET%2F: busy')
    with pytest.raises(reading.ReadFailed) as e:
        r.use(s, None, dead)
    assert 'SECRET' not in str(e.value) and 'sv=1' not in str(e.value) and '503' in str(e.value) and r.failed == 1


def test_redact():
    t = common.redact("open /vsicurl/https://h/m.tif?st=2026&se=2027&sig=ab%2Bc failed; sig=zzz&sp=rl")
    assert 'ab%2B' not in t and 'zzz' not in t and '2027' not in t and 'm.tif?...' in t


# --- cutting ---

def test_pixels_land_where_they_should(tmp_path, middle):
    # red grows eastward and green northward, 1 per 2 m, so a color tells the place
    s = photo(tmp_path / 'a.tif', middle[0] - 240, middle[1] + 240, 1600, 1600,
              lambda e, n: ((e - middle[0]) / 2 + 128, (n - middle[1]) / 2 + 128, np.full(e.shape, 7), np.full(e.shape, 7)))
    r = reading.Reader()
    for z, x, y, size, level in ((18, X18, Y18, 512, None), (17, X18 >> 1, Y18 >> 1, 256, 0)):
        got = cut.warp(*r.area(s, level, sc.tile_boxes([x], [y], z, 26913)), 26913, x, y, z, size)
        rows, cols = np.array([20, size // 2, size - 20]), np.array([30, size // 3, size - 9])
        w, so, e, n = tm.bounds_mercator(x, y, z)
        px = (e - w) / size
        E, N = transform('EPSG:3857', UTM, w + (cols + 0.5) * px, n - (rows + 0.5) * px)
        # colors are whole numbers cut downward: half a step is 1 m
        assert got[0][rows, cols] == pytest.approx((np.array(E) - middle[0]) / 2 + 127.5, abs=1.01)
        assert got[1][rows, cols] == pytest.approx((np.array(N) - middle[1]) / 2 + 127.5, abs=1.01)


def test_unit_makes_the_listed_tiles_only(tmp_path, middle):
    s = photo(tmp_path / 'a.tif', middle[0] - 450, middle[1] + 450, 3000, 3000, flat(200, 100, 50))
    kids = tm.children(X18, Y18)
    lists = lists_for([X18], [Y18], lambda x, y: (x, y) in (kids[1], kids[2]))
    tiles, used = cut.make_unit(reading.Reader(), one(lists, [s]), [s])
    assert sorted({t[:3] for t in tiles}) == sorted([(18, X18, Y18), (19, *kids[1]), (19, *kids[2])])
    assert [t[3] for t in tiles] == [75] * 3 and used == [(18, X18, Y18, 'a', 0, 0)]
    for *_, data in tiles:
        im = Image.open(io.BytesIO(data))
        assert (im.format, im.size, im.mode) == ('WEBP', (256, 256), 'RGB')
        assert np.abs(np.asarray(im).reshape(-1, 3).mean(0) - (200, 100, 50)).max() < 3
    tiles, _ = cut.make_unit(reading.Reader(), one(lists, [s], 17), [s])
    assert {t[:3] for t in tiles} == {(17, X18 >> 1, Y18 >> 1)}


def test_children_are_the_right_quarters(tmp_path, middle):
    # west half red, east half green; north half has blue
    s = photo(tmp_path / 'a.tif', middle[0] - 240, middle[1] + 240, 1600, 1600,
              lambda e, n: (np.where(e < middle[0], 200, 10), np.where(e < middle[0], 10, 200), np.where(n > middle[1], 200, 10), np.full(e.shape, 9)))
    tiles, _ = cut.make_unit(reading.Reader(), one(lists_for([X18], [Y18]), [s]), [s])
    mean = {t[:3]: np.asarray(Image.open(io.BytesIO(t[4]))).reshape(-1, 3).mean(0) > 100 for t in tiles}
    nw, ne, sw, se = (mean[19, *c].tolist() for c in tm.children(X18, Y18))
    assert (nw, ne, sw, se) == ([True, False, True], [False, True, True], [True, False, False], [False, True, False])


def test_gap_is_filled_from_the_next_photo(tmp_path, middle):
    # the nearest photo holds the whole tile, but its east half is empty (all zero); the next one is complete
    a = photo(tmp_path / 'a.tif', middle[0] - 240, middle[1] + 240, 1600, 1600,
              lambda e, n: [np.where(e < middle[0], v, 0) for v in (200, 100, 50, 50)])
    b = photo(tmp_path / 'b.tif', middle[0] - 100, middle[1] + 240, 1600, 1600, flat(20, 30, 40))
    tiles, used = cut.make_unit(reading.Reader(), one(lists_for([X18], [Y18]), [a, b]), [a, b])
    assert used == [(18, X18, Y18, 'a', 1, 0)]
    im = np.asarray(Image.open(io.BytesIO(next(t[4] for t in tiles if t[0] == 18)))).astype(int)
    assert np.abs(im[:, 10:100] - (200, 100, 50)).max() < 6 and np.abs(im[:, 160:250] - (20, 30, 40)).max() < 6


def test_no_photo_holds_the_whole_tile(tmp_path, middle):
    a = photo(tmp_path / 'a.tif', middle[0] - 300, middle[1] + 240, 1000, 1600, flat(200, 100, 50))  # ends at the center
    b = photo(tmp_path / 'b.tif', middle[0] - 10, middle[1] + 240, 1000, 1600, flat(20, 30, 40))
    _, used = cut.make_unit(reading.Reader(), one(lists_for([X18], [Y18]), [a, b]), [a, b])
    assert used[0][4:] == (1, 0)
    _, used = cut.make_unit(reading.Reader(), one(lists_for([X18], [Y18]), [a]), [a])
    assert used[0][4] == 0 and 0.4 < used[0][5] / 512 ** 2 < 0.6  # and what stays empty is reported


def test_dark_pixels_are_not_empty(tmp_path, middle):
    # black water: red, green and blue are 0, near-infrared isn't
    s = photo(tmp_path / 'a.tif', middle[0] - 240, middle[1] + 240, 1600, 1600, flat(0, 0, 0, 3))
    _, used = cut.make_unit(reading.Reader(), one(lists_for([X18], [Y18]), [s]), [s])
    assert used[0][4:] == (0, 0)


def test_halve():
    a = np.array([[[0, 1, 255, 255], [2, 3, 255, 255]]], np.uint8)
    assert cut.halve(a).tolist() == [[[2, 255]]]


def test_quality_75_unless_asked(tmp_path, middle, monkeypatch):
    assert common.QUALITIES == (75,) and common.use_quality(None) == []
    monkeypatch.setattr(common, 'QUALITIES', (75,))
    monkeypatch.setenv('AERIAL_QUALITY', '75')
    assert common.use_quality([85, 75, 85]) == ['--quality', '85', '75'] and common.os.environ['AERIAL_QUALITY'] == '85,75'
    s = photo(tmp_path / 'a.tif', middle[0] - 240, middle[1] + 240, 1600, 1600, flat(200, 100, 50))
    tiles, _ = cut.make_unit(reading.Reader(), one(lists_for([X18], [Y18]), [s]), [s])
    assert sorted({t[3] for t in tiles}) == [75, 85] and set(st.Store(tmp_path / 'work').db) == {(z, q) for z in (17, 18, 19) for q in (85, 75)}


def test_webp_qualities():
    y, x = np.mgrid[:256, :256]
    rgb = np.stack([(x * 7 + y * 3) % 256, (x * y) % 256, (y * 5) % 256]).astype(np.uint8)
    lo, hi = cut.webp(rgb, 75), cut.webp(rgb, 85)
    assert len(lo) < len(hi)
    for d in (lo, hi):
        im = Image.open(io.BytesIO(d))
        assert (im.format, im.size, im.mode) == ('WEBP', (256, 256), 'RGB')


# --- stopping and carrying on ---

def test_resume(tmp_path, middle, two_qualities):
    s = photo(tmp_path / 'a.tif', middle[0] - 450, middle[1] + 450, 3000, 3000, flat(90, 80, 70))
    xs, ys = zip(*[(X18 + i, Y18 + j) for i in range(-1, 2) for j in range(-1, 2)])
    lists = lists_for(xs, ys, lambda x, y: (x + y) % 3)
    log = common.logging.getLogger('test')
    store = st.Store(tmp_path / 'work')
    units = cut.plan(lists, [s], store)
    assert len(units) > 1
    first = cut.run([u for u in units if u['z'] == 18][:1], [s], store, 1, log)  # only part of the work, in a real worker process
    partway = {z: store.count(z, 75) for z in (17, 18, 19)}
    store.close()
    assert first['failed'] == 0 and 0 < sum(partway.values()) < sum(len(v[0]) for v in lists.values())

    store = st.Store(tmp_path / 'work')
    # and one tile lost at one quality: its parent is cut again
    lost = store.db[19, 85].execute('SELECT x, y FROM tiles LIMIT 1').fetchone()
    store.db[19, 85].execute('DELETE FROM tiles WHERE x = ? AND y = ?', lost)
    rest = cut.plan(lists, [s], store)
    assert any(((u['x'] == lost[0] >> 1) & (u['y'] == lost[1] >> 1)).any() for u in rest if u['z'] == 18)
    assert cut.tile_count(rest) < cut.tile_count(units)
    note = store.start_run(2)
    note(cut.run(rest, [s], store, 2, log, note=note))
    assert store.progress.execute('SELECT workers, tiles, failed, COUNT(*) FROM runs').fetchone() == (2, cut.tile_count(rest), 0, 1)
    for z in (17, 18, 19):
        for q in (75, 85):
            assert store.count(z, q) == len(lists[z][0]) == len(np.unique(store.keys(z, q)))
            assert set(store.keys(z, q).tolist()) == set(st.key(*lists[z]).tolist())
    assert cut.plan(lists, [s], store) == []
    store.close()


def test_failed_read_leaves_the_unit_for_later(tmp_path, middle):
    s = photo(tmp_path / 'a.tif', middle[0] - 450, middle[1] + 450, 3000, 3000, flat(90, 80, 70))
    unit = cut.plan(lists_for([X18], [Y18]), [s])[0]
    r = reading.Reader(sleep=lambda _: None)
    r.area = lambda *a, **k: (_ for _ in ()).throw(reading.ReadFailed('a: HTTP 503'))
    cut._reader, cut._scenes = r, [s]
    n, tiles, used, _, error = cut.work(unit)
    assert (n, tiles, used, error) == (0, [], [], 'a: HTTP 503')


def test_only_one_run_at_a_time(tmp_path):
    import os
    import subprocess
    import sys
    common.only_one(tmp_path, 'aerial.cut')
    assert (tmp_path / 'running.txt').read_text() == str(os.getpid())
    common.only_one(tmp_path, 'aerial.cut')  # the same process again
    other = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)', 'aerial.cut'])
    try:
        (tmp_path / 'running.txt').write_text(str(other.pid))
        with pytest.raises(SystemExit, match='already running'):
            common.only_one(tmp_path, 'aerial.cut')
    finally:
        other.kill()
        other.wait()
    common.only_one(tmp_path, 'aerial.cut')  # it has ended, so this one may start


# --- packing ---

def test_pack_and_read_back(tmp_path):
    rng = np.random.default_rng(3)
    store = st.Store(tmp_path / 'work')
    made = {}
    for x, y in rng.permutation([(27000 + i, 49000 + j) for i in range(9) for j in range(7)]).tolist():
        made[x, y] = cut.webp(np.full((3, 256, 256), 40 + len(made) * 3, np.uint8), 75) if (x + y) % 5 else cut.webp(np.zeros((3, 256, 256), np.uint8), 75)
        store.put([(17, x, y, 75, made[x, y])], [])
    store.commit()
    path, bounds = tmp_path / 'a.pmtiles', (-106.195438, 40.257784, -104.943052, 40.99844)
    n, digest = pack.pack(store.db[17, 75], 17, 75, bounds, path, batch=10)
    assert n == 63 and not (tmp_path / 'a.pmtiles.part').exists()
    with open(path, 'rb') as f:
        r = PmReader(MmapSource(f))
        h, meta = r.header(), r.metadata()
        assert all(r.get(17, x, y) == d for (x, y), d in made.items()) and r.get(17, 1, 1) is None
    assert (h['min_zoom'], h['max_zoom'], h['tile_type'], h['tile_compression'], h['clustered']) == (17, 17, TileType.WEBP, Compression.NONE, True)
    assert [h[k] / 1e7 for k in ('min_lon_e7', 'min_lat_e7', 'max_lon_e7', 'max_lat_e7')] == pytest.approx(bounds)
    assert meta['name'] == pack.NAME and meta['attribution'] == pack.CREDIT and h['addressed_tiles_count'] == 63
    with ThreadPoolExecutor(2) as pool:
        good = pack.check(path, 17, set(made), pool, chunk=10)
        assert pack.problems(good, 17, digest) == [] and len(good['dark']) == sum((x + y) % 5 == 0 for x, y in made)
        short = pack.check(path, 17, set(made) | {(5, 5)}, pool)
        assert short['missing'] == 1 and pack.problems(short, 17, digest) and pack.problems(good, 18, digest) and pack.problems(good, 17, 'no')
    store.close()


def test_look_finds_bad_tiles():
    small = io.BytesIO()
    Image.new('RGB', (128, 128)).save(small, 'WEBP')
    got = pack.look([((17, 1, 1), b'nonsense'), ((17, 1, 2), small.getvalue()), ((17, 1, 3), cut.webp(np.full((3, 256, 256), 99, np.uint8), 75))])
    assert [bool(t[3]) for t in got] == [True, True, False]


# --- the token ---

def test_token_refresh():
    clock, asked = [1_000_000.0], []

    def fetch():
        asked.append(clock[0])
        return {'token': f't{len(asked)}', 'msft:expiry': datetime.fromtimestamp(clock[0] + 2700, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}
    t = sc.Token(fetch, lambda: clock[0])
    assert t.get() == t.get() == 't1'
    clock[0] += 2399
    assert t.get() == 't1'
    clock[0] += 1  # five minutes before the end
    assert t.get() == t.get() == 't2' and len(asked) == 2
    clock[0] += 9999  # long after the end, as when the PC slept
    assert t.get() == 't3'
    assert t.refresh() == 't4'


def test_token_that_starts_nearly_expired_is_not_asked_for_every_time():
    clock, asked = [1_000_000.0], []

    def fetch():
        asked.append(1)
        return {'token': 'a', 'msft:expiry': datetime.fromtimestamp(clock[0] + 100, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}
    t = sc.Token(fetch, lambda: clock[0])
    for _ in range(20):
        t.get()
        clock[0] += 1
    assert len(asked) == 1


# --- Gate B ---

def test_gate_b():
    ok = lambda *a: all(p for _, p in pilot.judge(*a))
    assert ok(11.9, {75: 20.9, 85: 32.9}, 0, 0.009)
    assert not ok(12.1, {75: 11, 85: 17}, 0, 0) and not ok(5, {75: 21, 85: 17}, 0, 0) and not ok(5, {75: 11, 85: 33}, 0, 0)
    assert ok(11.9, {75: 20.9}, 0, 0.009) and not ok(5, {75: 21}, 0, 0)
    assert not ok(5, {75: 11, 85: 17}, 1, 0) and not ok(5, {75: 11, 85: 17}, 0, 0.01)
