"""Put the Larimer test on tiles.topotrout.com: the three quality 75 archives and three small files, all under aerial/ in the R2 bucket.

  python -m aerial.upload --check       only see that the saved key works
  python -m aerial.upload               upload what isn't there yet, compare it with the files here, then read it as a browser would
  python -m aerial.upload --cleanup     list old weekly archives that could go; nothing is deleted
  python -m aerial.upload --cleanup --delete CODE     delete exactly the list that CODE stands for

It writes only under aerial/ and never touches tiles.json, index.html or the weekly archives; only --cleanup --delete removes anything.
The key comes from the AWS profile "topotrout-r2" in this user's folder (r2-key.ps1 saves it) and is taken out of everything logged."""
import argparse
import hashlib
import json
import random
import re
import sys
import threading
import time
from datetime import datetime, timedelta, timezone

from . import common, pack

BUCKET, PROFILE, FOLDER = 'reel-estate-tiles', 'topotrout-r2', 'aerial/'
SITE = 'https://tiles.topotrout.com/'
ORIGINS = 'https://dev.topotrout.com', 'https://topotrout.com'
QUALITY = 75
MB = 2 ** 20
FOREVER, SHORT = 'public, max-age=31536000, immutable', 'public, max-age=300'
ARCHIVE, GEOJSON, JSON = 'application/octet-stream', 'application/geo+json', 'application/json'
WEEKLY = re.compile(r'^[a-z]+-\d{8}-\d{4}\.pmtiles$')  # as the weekly build names its archives: streams-20261205-1725.pmtiles
KEEP_DAYS = 7
CREDIT = 'USDA NAIP 2023 imagery (public domain), via Microsoft Planetary Computer'


class Stop(Exception):
    """A check failed: say why and go no further."""


# --- the key ---

def connect(profile=PROFILE):
    """(client, the values to keep out of the log)"""
    import boto3
    from botocore.config import Config
    from botocore.exceptions import BotoCoreError
    try:
        session = boto3.Session(profile_name=profile)
        key = session.get_credentials()
        # R2 answers the newer SDK checksums differently from Amazon, so they are only used where S3 requires them
        client = session.client('s3', config=Config(retries={'max_attempts': 12, 'mode': 'standard'}, connect_timeout=20, read_timeout=120,
                                                    request_checksum_calculation='when_required', response_checksum_validation='when_required'))
    except BotoCoreError as e:
        raise Stop(f'the profile {profile} could not be read ({type(e).__name__}). Run r2-key.ps1 first.') from None
    if key is None:
        raise Stop(f'the profile {profile} has no key. Run r2-key.ps1 first.')
    endpoint = client.meta.endpoint_url
    if not re.match(r'https://[^/]+\.r2\.cloudflarestorage\.com/?$', endpoint):
        raise Stop(f'the profile {profile} has no R2 endpoint. Run r2-key.ps1 again.')
    return client, [key.access_key, key.secret_key, endpoint.split('//')[1].split('.')[0]]


def hide(text, secrets):
    for s in secrets:
        if s:
            text = str(text).replace(s, '...')
    return common.redact(text)


class Hide:
    """A log filter: whatever is logged, the key's values are not in it."""
    def __init__(self, secrets):
        self.secrets = secrets

    def filter(self, record):
        record.msg, record.args = hide(record.getMessage(), self.secrets), ()
        record.exc_info = record.exc_text = record.stack_info = None
        return True


# --- what goes up ---

def stamp(when):
    return f'{when:%Y%m%d-%H%M}'


def built(paths):
    """When the archives were finished (the last one), in UTC."""
    return datetime.fromtimestamp(max(p.stat().st_mtime for p in paths), timezone.utc).replace(microsecond=0)


def rounded(coordinates, n=5):
    if isinstance(coordinates[0], (int, float)):
        return [round(v, n) for v in coordinates[:2]]
    return [rounded(c, n) for c in coordinates]


def tidy(points):
    """Without points that rounding made equal to the one before."""
    return [p for i, p in enumerate(points) if not i or p != points[i - 1]]


def outline(county, metres=10):
    """The county as one feature, simplified to about 10 m."""
    from pyproj import Transformer
    from shapely import transform
    from shapely.geometry import mapping, shape
    there, back = (Transformer.from_crs(a, b, always_xy=True).transform for a, b in ((4326, 26913), (26913, 4326)))
    g = transform(shape(county['features'][0]['geometry']), there, interleaved=False).simplify(metres, preserve_topology=True)
    g = transform(g, back, interleaved=False)
    parts = [mapping(p)['coordinates'] for p in (g.geoms if g.geom_type == 'MultiPolygon' else [g])]
    parts = [[tidy(rounded(ring)) for ring in p] for p in parts]
    geometry = {'type': 'Polygon', 'coordinates': parts[0]} if len(parts) == 1 else {'type': 'MultiPolygon', 'coordinates': parts}
    return {'type': 'FeatureCollection', 'features': [{'type': 'Feature', 'properties': {'name': 'Larimer County'}, 'geometry': geometry}]}


def footprints(scenes, used):
    """The photos the tiles were cut from: outline, id and flight date."""
    return {'type': 'FeatureCollection', 'features': [
        {'type': 'Feature', 'properties': {'id': s['id'], 'date': s['date']}, 'geometry': {'type': 'Polygon', 'coordinates': rounded(s['footprint']['coordinates'])}}
        for s in scenes if s['id'] in used]}


def manifest(when, photos, bounds, archives):
    """archives: {zoom: (file name, bytes, tiles)}"""
    dates = sorted(f['properties']['date'] for f in photos['features'])
    return {'built': f'{when:%Y-%m-%dT%H:%M:%SZ}', 'area': 'Larimer County', 'imagery': 'USDA NAIP 2023', 'resolution_m': 0.3,
            'flown': [dates[0], dates[-1]], 'credit': CREDIT, 'bounds': [round(v, 6) for v in bounds],
            'archives': {str(z): dict(zip(('file', 'bytes', 'tiles'), a)) for z, a in sorted(archives.items())},
            'outline': 'larimer.geojson', 'photos': 'photos-larimer.geojson'}


def plan():
    """[(object name, a file's path or the bytes, content type, cache header)], in the order they go up; the manifest is last."""
    paths = {z: common.ARCHIVES / pack.archive_name(z, QUALITY) for z in common.ZOOMS}
    notes = common.read_json(common.REPORT / 'archives.json', {})
    for p in paths.values():
        n = notes.get(p.name, {})
        if not p.exists() or not n.get('checked') or n['bytes'] != p.stat().st_size:
            raise Stop(f'{p.name} is missing or was not checked. Run aerial.pack.')
    when, bounds = built(paths.values()), common.read_json(common.LIST / 'counts.json')['county_bounds']
    names = {z: f'{p.stem}-{stamp(when)}.pmtiles' for z, p in paths.items()}
    photos = footprints(common.read_json(common.LIST / 'scenes.json'), used_scenes())
    small = lambda d: json.dumps(d, separators=(',', ':'), ensure_ascii=False).encode()
    return [*((FOLDER + names[z], p, ARCHIVE, FOREVER) for z, p in sorted(paths.items())),
            (FOLDER + 'larimer.geojson', small(outline(common.read_json(common.LIST / 'county.geojson'))), GEOJSON, SHORT),
            (FOLDER + 'photos-larimer.geojson', small(photos), GEOJSON, SHORT),
            (FOLDER + 'aerial.json', small(manifest(when, photos, bounds, {z: (names[z], p.stat().st_size, notes[p.name]['tiles']) for z, p in paths.items()})), JSON, SHORT)]


def used_scenes():
    import sqlite3
    db = sqlite3.connect(f'{(common.WORK / "progress.sqlite").as_uri()}?mode=ro', uri=True)
    try:
        return {r[0] for r in db.execute('SELECT DISTINCT scene FROM used')}
    finally:
        db.close()


# --- uploading ---

def size_of(body):
    return len(body) if isinstance(body, bytes) else body.stat().st_size


def there(client, key):
    """The size of an object, or None when there is none."""
    from botocore.exceptions import ClientError
    try:
        return client.head_object(Bucket=BUCKET, Key=key)['ContentLength']
    except ClientError as e:
        if e.response.get('ResponseMetadata', {}).get('HTTPStatusCode') == 404 or e.response.get('Error', {}).get('Code') in ('404', 'NoSuchKey', 'NotFound'):
            return None
        raise


class Progress:
    def __init__(self, log, name, size, every=30):
        self.log, self.name, self.size, self.every = log, name, size, every
        self.sent, self.t0, self.told, self.lock = 0, time.time(), time.time(), threading.Lock()

    def __call__(self, n):
        with self.lock:
            self.sent += n
            now = time.time()
            if now - self.told > self.every:
                self.told = now
                rate = self.sent / (now - self.t0)
                self.log.info('%s: %.0f of %.0f MB, %.1f MB/s, %.0f min left', self.name, self.sent / 1e6, self.size / 1e6, rate / 1e6, (self.size - self.sent) / max(rate, 1) / 60)


def put(client, key, body, kind, cache, log):
    if not key.startswith(FOLDER) or '..' in key:
        raise Stop(f'{key} is outside {FOLDER}')
    if isinstance(body, bytes):
        client.put_object(Bucket=BUCKET, Key=key, Body=body, ContentType=kind, CacheControl=cache)
    else:
        from boto3.s3.transfer import TransferConfig
        client.upload_file(str(body), BUCKET, key, ExtraArgs={'ContentType': kind, 'CacheControl': cache}, Callback=Progress(log, key, size_of(body)),
                           Config=TransferConfig(multipart_threshold=64 * MB, multipart_chunksize=64 * MB, max_concurrency=4))


def spots(size, n=10, rng=random):
    """The ranges to compare: the first 127 bytes and n random ones."""
    out = [(0, min(127, size))]
    for _ in range(n):
        length = min(65536, size)
        out.append((rng.randrange(size - length + 1), length))
    return out


def differs(client, key, body, rng=random):
    """What is wrong with an uploaded object, or None."""
    size, got = size_of(body), there(client, key)
    if got != size:
        return f'{got} bytes there, {size} here'
    for off, n in spots(size, rng=rng):
        if isinstance(body, bytes):
            want = body[off:off + n]
        else:
            with open(body, 'rb') as f:
                f.seek(off)
                want = f.read(n)
        if client.get_object(Bucket=BUCKET, Key=key, Range=f'bytes={off}-{off + n - 1}')['Body'].read() != want:
            return f'the bytes from {off} differ'
    return None


def upload(client, items, log):
    """Everything in order. The manifest goes up only when all it names is there and right, so the page never reads about a missing file."""
    if [k for k, *_ in items][-1] != FOLDER + 'aerial.json':
        raise Stop('the manifest must be last')
    for key, body, kind, cache in items:
        # an archive's name has its build time, so one of the right size is the same file from an earlier run
        if not isinstance(body, bytes) and there(client, key) == size_of(body):
            log.info('%s: already there', key)
        else:
            t = time.time()
            put(client, key, body, kind, cache, log)
            log.info('%s: uploaded %s bytes in %.0f s', key, f'{size_of(body):,}', time.time() - t)
        wrong = differs(client, key, body)
        if wrong:
            raise Stop(f'{key}: {wrong}')
        log.info('%s: same size and bytes (the first 127 and 10 random ranges)', key)


# --- as a browser reads it ---

def web_problems(status, headers, length, size, origin, part=True):
    """What is wrong with an answer from the public address, in words."""
    h, out = {k.lower(): v for k, v in headers.items()}, []
    if status != (206 if part else 200):
        out.append(f'HTTP {status}')
    if part and h.get('content-range') != f'bytes 0-16383/{size}':
        out.append(f'Content-Range {h.get("content-range")}')
    if part and length != 16384:
        out.append(f'{length} bytes')
    if part and h.get('content-encoding'):
        out.append(f'Content-Encoding {h["content-encoding"]}')
    if h.get('access-control-allow-origin') not in ('*', origin):
        out.append(f'Access-Control-Allow-Origin {h.get("access-control-allow-origin")}')
    return out


def check_web(items, log, get=None):
    import requests
    get = get or requests.get
    bad = 0
    for key, body, kind, _ in items:
        for origin in ORIGINS:
            part = kind == ARCHIVE
            r = get(SITE + key, headers={'Origin': origin, 'Accept-Encoding': 'gzip, deflate, br', **({'Range': 'bytes=0-16383'} if part else {})}, stream=True, timeout=60)
            data = r.raw.read(20000, decode_content=False) if part else b''
            wrong = web_problems(r.status_code, r.headers, len(data), size_of(body), origin, part)
            r.close()
            bad += bool(wrong)
            log.info('%s from %s: %s', SITE + key, origin, '; '.join(wrong) if wrong else f'OK ({r.status_code})')
    if bad:
        raise Stop('the public address does not answer as the page needs (see above). Nothing was changed.')


# --- the whole bucket, and clearing old weekly archives ---

def everything(client):
    return [o for page in client.get_paginator('list_objects_v2').paginate(Bucket=BUCKET) for o in page.get('Contents', [])]


def total(objects, log):
    size = lambda some: sum(o['Size'] for o in some)
    ours = [o for o in objects if o['Key'].startswith(FOLDER)]
    log.info('The bucket holds %d objects, %.2f GB: %.2f GB under %s, %.2f GB of the rest', len(objects), size(objects) / 1e9, size(ours) / 1e9, FOLDER,
             (size(objects) - size(ours)) / 1e9)
    return size(objects)


def candidates(objects, tiles, now):
    """Old weekly archives: a dated name, not named in tiles.json, not under aerial/, last changed more than 7 days ago."""
    named = {a.get('file') for a in (tiles.get('archives') or {}).values()} if isinstance(tiles, dict) else set()
    if not named or None in named:
        raise Stop('tiles.json names no archives, so nothing can be called old')
    return sorted((o for o in objects if WEEKLY.match(o['Key']) and o['Key'] not in named and now - o['LastModified'] > timedelta(days=KEEP_DAYS)),
                  key=lambda o: o['Key'])


def code(objects):
    """A short code for one exact list, so only the list that was shown can be deleted."""
    return hashlib.sha256('\n'.join(f'{o["Key"]} {o["Size"]} {o["LastModified"].isoformat()}' for o in objects).encode()).hexdigest()[:10]


def cleanup(client, tiles, log, delete=None, now=None):
    objects = everything(client)
    old = candidates(objects, tiles, now or datetime.now(timezone.utc))
    if delete is None:
        for o in old:
            log.info('%s  %s  %.1f MB', o['Key'], f'{o["LastModified"]:%Y-%m-%d %H:%M} UTC', o['Size'] / 1e6)
        log.info('%d files, %.2f GB could go. Code: %s', len(old), sum(o['Size'] for o in old) / 1e9, code(old))
        total(objects, log)
        return old
    if not old or delete != code(old):
        raise Stop('the list has changed since it was shown. Nothing was deleted; run --cleanup again.')
    for a in range(0, len(old), 500):
        r = client.delete_objects(Bucket=BUCKET, Delete={'Objects': [{'Key': o['Key']} for o in old[a:a + 500]]})
        for e in r.get('Errors', []):
            log.error('%s was not deleted: %s', e.get('Key'), e.get('Code'))
    left = everything(client)
    log.info('Deleted %d of %d files', len({o['Key'] for o in old} - {o['Key'] for o in left}), len(old))
    total(left, log)
    return old


def main(argv=None, connect=connect):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--check', action='store_true', help='only see that the saved key works')
    ap.add_argument('--dry-run', action='store_true', help='show what would go up; needs no key')
    ap.add_argument('--cleanup', action='store_true', help='list old weekly archives')
    ap.add_argument('--delete', metavar='CODE', help='with --cleanup: delete the list this code stands for')
    ap.add_argument('--background', action='store_true', help='run on its own, so this window can close')
    a = ap.parse_args(argv)
    if a.background:
        common.background('aerial.upload', [])
        return 0
    log, secrets = common.get_log('upload'), []
    shield = Hide(secrets)
    log.addFilter(shield)
    try:
        if a.dry_run:
            for key, body, kind, cache in plan():
                log.info('%s  %s bytes  %s  %s', key, f'{size_of(body):,}', kind, cache)
            return 0
        client, found = connect()
        secrets.extend(found)
        if a.check:
            n = client.list_objects_v2(Bucket=BUCKET, MaxKeys=1).get('KeyCount', 0)
            log.info('The key works: the bucket answered with %d object%s', n, '' if n == 1 else 's')
        elif a.cleanup:
            cleanup(client, common.request('GET', SITE + 'tiles.json', headers={'Cache-Control': 'no-cache'}).json(), log, a.delete)
        else:
            items = plan()
            with common.keep_awake():
                upload(client, items, log)
            check_web(items, log)
            total(everything(client), log)
            log.info('DONE. The test is at %saerial/aerial.json', SITE)
        return 0
    except Stop as e:
        log.error('STOP: %s', e)
    except Exception as e:  # only its first line, cleaned: a traceback could hold the key
        log.error('STOP: %s: %s', type(e).__name__, (str(e).splitlines() or [''])[0][:400])
    finally:
        log.removeFilter(shield)
    return 1


if __name__ == '__main__':
    sys.exit(main())
