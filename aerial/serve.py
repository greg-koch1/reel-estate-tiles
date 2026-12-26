"""The viewer: a small web server for this PC only.  python -m aerial.serve [--port 8765]

It listens on 127.0.0.1, so no other computer can reach it. Tiles are read straight from the archives; nothing is unpacked."""
import argparse
import json
import mmap
import re
import shutil
import sys
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from pmtiles.tile import deserialize_directory, deserialize_header, find_tile, zxy_to_tileid

from . import common

TILE = re.compile(r'^/tiles/(z?)(17|18|19)-(q?)(\d{1,3})/(\d+)/(\d+)/(\d+)\.webp$')
ARCHIVE = re.compile(r'^aerial-larimer-z(\d+)-q(\d+)\.pmtiles$')


class Archive:
    def __init__(self, path):
        self._file = open(path, 'rb')
        self._map = mmap.mmap(self._file.fileno(), 0, access=mmap.ACCESS_READ)
        self.header = h = deserialize_header(self._map[:127])
        self._directory = lru_cache(512)(lambda o, n: deserialize_directory(self._map[o:o + n]))
        self._root = h['root_offset'], h['root_length']

    def get(self, z, x, y):
        h = self.header
        if not h['min_zoom'] <= z <= h['max_zoom'] or not (0 <= x < 2 ** z and 0 <= y < 2 ** z):
            return None
        tid, at = zxy_to_tileid(z, x, y), self._root
        for _ in range(4):
            e = find_tile(self._directory(*at), tid)
            if e is None:
                return None
            if e.run_length:
                o = h['tile_data_offset'] + e.offset
                return self._map[o:o + e.length]
            at = h['leaf_directory_offset'] + e.offset, e.length

    def close(self):
        self._map.close()
        self._file.close()


def handler(archives, files):
    """archives: {(zoom, quality): Archive}. files: {address: (path, type)}."""
    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def do_GET(self):
            path = self.path.split('?')[0]
            m = TILE.match(path)
            if m:
                archive = archives.get((int(m[2]), int(m[4])))
                data = archive and archive.get(*(int(v) for v in m.groups()[4:]))
                return self.reply(200, data, 'image/webp') if data else self.reply(204, b'', None)
            if path == '/qualities.json':
                return self.reply(200, json.dumps(sorted({q for _, q in archives})).encode(), 'application/json')
            if path in files and files[path][0].exists():
                return self.reply(200, files[path][0].read_bytes(), files[path][1])
            self.reply(404, b'Not found', 'text/plain')

        def reply(self, code, body, kind):
            self.send_response(code)
            if kind:
                self.send_header('Content-Type', kind)
            if code != 204:
                self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-cache')
            try:
                self.end_headers()
                self.wfile.write(body)
            except ConnectionError:  # the browser moved on and no longer wants it
                self.close_connection = True

        def log_message(self, *_):
            pass
    return Handler


def open_archives(folder):
    """{(zoom, quality): Archive} for every archive in the folder, whatever its quality."""
    found = [(ARCHIVE.match(p.name), p) for p in sorted(Path(folder).glob('*.pmtiles'))]
    return {(int(m[1]), int(m[2])): Archive(p) for m, p in found if m}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--port', type=int, default=8765)
    ap.add_argument('--archives', type=Path, default=common.ARCHIVES, help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    page = Path(__file__).resolve().parent / 'viewer' / 'index.html'
    common.VIEWER.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(page, common.VIEWER / 'index.html')
    archives = open_archives(a.archives)
    if not archives:
        raise SystemExit(f'No archives in {a.archives} yet. Run aerial.pack first.')
    files = {'/': (common.VIEWER / 'index.html', 'text/html; charset=utf-8')}
    for name in ('strips.geojson', 'county.geojson', 'scenes.json'):
        files[f'/{name}'] = (common.LIST / name, 'application/json')
    server = ThreadingHTTPServer(('127.0.0.1', a.port), handler(archives, files))
    print(f'{len(archives)} archives. Open  http://127.0.0.1:{a.port}/  (Ctrl+C stops it)', flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == '__main__':
    sys.exit(main())
