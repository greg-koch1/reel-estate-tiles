import json
import threading
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer

import numpy as np
import pytest

from aerial import cut, pack, serve, store as st


@pytest.fixture
def server(tmp_path):
    store = st.Store(tmp_path / 'work')
    made = {(27000 + i, 49000 + j): cut.webp(np.full((3, 256, 256), 20 + i * 9 + j, np.uint8), 75) for i in range(20) for j in range(5)}
    store.put([(17, x, y, 75, d) for (x, y), d in made.items()], [])
    store.commit()
    pack.pack(store.db[17, 75], 17, 75, (-106.2, 40.2, -104.9, 41), tmp_path / pack.archive_name(17, 75))
    store.close()
    (tmp_path / 'county.geojson').write_text('{"a": 1}')
    archives = serve.open_archives(tmp_path)
    s = ThreadingHTTPServer(('127.0.0.1', 0), serve.handler(archives, {'/county.geojson': (tmp_path / 'county.geojson', 'application/json')}))
    threading.Thread(target=s.serve_forever, daemon=True).start()

    def get(path):
        c = HTTPConnection('127.0.0.1', s.server_port, timeout=10)
        c.request('GET', path)
        r = c.getresponse()
        return r.status, r.getheader('Content-Type'), r.read()
    yield get, made
    s.shutdown()
    s.server_close()
    [a.close() for a in archives.values()]


def test_tiles(server):
    get, made = server
    for (x, y), d in list(made.items())[::17]:
        assert get(f'/tiles/17-75/17/{x}/{y}.webp') == (200, 'image/webp', d)


def test_missing_tiles_answer_204(server):
    get, _ = server
    for p in ('/tiles/17-75/17/1/1.webp', '/tiles/17-85/17/27000/49000.webp', '/tiles/19-75/19/5/5.webp', '/tiles/17-75/18/27000/49000.webp',
              '/tiles/17-75/17/999999999/3.webp'):
        assert get(p)[0] == 204 and get(p)[2] == b''


def test_says_which_qualities_there_are(server):
    get, _ = server
    assert json.loads(get('/qualities.json')[2]) == [75]


def test_files_and_nothing_else(server):
    get, _ = server
    assert json.loads(get('/county.geojson?v=1')[2]) == {'a': 1}
    for p in ('/../secret', '/county.geojson/..', '/tiles/17-75/17/1/1.png', '/C:/Windows/win.ini'):
        assert get(p)[0] == 404
