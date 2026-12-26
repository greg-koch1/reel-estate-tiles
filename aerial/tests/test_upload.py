import io
import json
import logging
import random
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError

from aerial import common, upload

KEY, SECRET, ACCOUNT = 'ab12' * 8, 'cd34' * 16, 'ef56' * 8
NOW = datetime(2026, 12, 25, 20, 0, tzinfo=timezone.utc)
Z17, Z18, Z19 = (f'aerial/aerial-larimer-z{z}-q75-20261225-0442.pmtiles' for z in (17, 18, 19))
OUTLINE, PHOTOS, MANIFEST = 'aerial/larimer.geojson', 'aerial/photos-larimer.geojson', 'aerial/aerial.json'


class Bucket:
    """A stand-in for boto3's S3 client, in memory."""
    def __init__(self, objects=None):
        self.objects, self.calls, self.spoil = dict(objects or {}), [], None

    def _keep(self, key, data, kind, cache):
        if self.spoil == key:
            data = data[:len(data) // 2] + bytes([data[len(data) // 2] ^ 1]) * (len(data) - len(data) // 2)
        self.objects[key] = {'data': data, 'kind': kind, 'cache': cache, 'when': NOW}

    def upload_file(self, path, bucket, key, ExtraArgs, Callback, Config):
        assert (bucket, Config.multipart_threshold, Config.multipart_chunksize) == ('reel-estate-tiles', 64 * 2 ** 20, 64 * 2 ** 20) and Config.max_concurrency > 1
        assert set(ExtraArgs) == {'ContentType', 'CacheControl'}  # no Content-Encoding
        self.calls.append(('put', key))
        with open(path, 'rb') as f:
            data = f.read()
        Callback(len(data))
        self._keep(key, data, ExtraArgs['ContentType'], ExtraArgs['CacheControl'])

    def put_object(self, Bucket, Key, Body, ContentType, CacheControl):
        self.calls.append(('put', Key))
        self._keep(Key, Body, ContentType, CacheControl)

    def head_object(self, Bucket, Key):
        if Key not in self.objects:
            raise ClientError({'Error': {'Code': '404'}, 'ResponseMetadata': {'HTTPStatusCode': 404}}, 'HeadObject')
        return {'ContentLength': len(self.objects[Key]['data'])}

    def get_object(self, Bucket, Key, Range):
        a, b = (int(v) for v in Range[6:].split('-'))
        self.calls.append(('range', Key, a, b - a + 1))
        return {'Body': io.BytesIO(self.objects[Key]['data'][a:b + 1])}

    def get_paginator(self, name):
        assert name == 'list_objects_v2'
        all_ = [{'Key': k, 'Size': len(o['data']), 'LastModified': o['when']} for k, o in sorted(self.objects.items())]
        return SimpleNamespace(paginate=lambda Bucket: [{'Contents': all_[:3]}, {'Contents': all_[3:]}, {}])

    def list_objects_v2(self, Bucket, MaxKeys):
        return {'KeyCount': min(MaxKeys, len(self.objects))}

    def delete_objects(self, Bucket, Delete):
        for o in Delete['Objects']:
            self.calls.append(('delete', o['Key']))
            del self.objects[o['Key']]
        return {}

    def puts(self):
        return [c[1] for c in self.calls if c[0] == 'put']


def names(items):
    return [i[0] for i in items]


@pytest.fixture
def files(tmp_path, monkeypatch):
    """A small finished build: three archives, the lists and the notes on which photos were used."""
    for name in ('LIST', 'WORK', 'ARCHIVES', 'REPORT', 'LOGS'):
        (tmp_path / name).mkdir()
        monkeypatch.setattr(common, name, tmp_path / name)
    rng, notes = random.Random(1), {}
    for n, z in enumerate((17, 18, 19)):
        p = common.ARCHIVES / f'aerial-larimer-z{z}-q75.pmtiles'
        p.write_bytes(rng.randbytes(200_000 + n))
        when = datetime(2026, 12, 25, 4, 17 + n * 12 + (n == 2), 30, tzinfo=timezone.utc).timestamp()
        common.os.utime(p, (when, when))
        notes[p.name] = {'checked': True, 'bytes': 200_000 + n, 'tiles': 100 + n}
    common.write_json(common.REPORT / 'archives.json', notes)
    common.write_json(common.LIST / 'counts.json', {'county_bounds': [-106.1954381, 40.2577839, -104.943, 40.99844]})
    ring = [[-105.5, 40.5], [-105.4, 40.5], [-105.4, 40.6000001], [-105.45, 40.60001], [-105.5, 40.6], [-105.5, 40.5]]
    common.write_json(common.LIST / 'county.geojson', {'type': 'FeatureCollection', 'features': [{'type': 'Feature', 'properties': {}, 'geometry': {'type': 'Polygon', 'coordinates': [ring]}}]})
    box = {'type': 'Polygon', 'coordinates': [[[-105.1234567, 40.7654321], [-105, 40.7], [-105, 40.8], [-105.1234567, 40.7654321]]]}
    common.write_json(common.LIST / 'scenes.json', [{'id': i, 'date': d, 'footprint': box, 'url': 'https://x/y.tif'} for i, d in (('a', '2023-09-25'), ('b', '2023-08-21'), ('c', '2023-01-01'))])
    import sqlite3
    db = sqlite3.connect(common.WORK / 'progress.sqlite')
    db.execute('CREATE TABLE used (scene TEXT)')
    db.executemany('INSERT INTO used VALUES (?)', [('a',), ('b',), ('a',)])
    db.commit()
    db.close()
    return tmp_path


def quiet():
    return logging.getLogger('test-upload')


def test_names_types_and_cache_headers(files):
    items = upload.plan()
    assert names(items) == [Z17, Z18, Z19, OUTLINE, PHOTOS, MANIFEST]  # the stamp is when the last archive was finished, in UTC
    b = Bucket()
    upload.upload(b, items, quiet())
    kinds = {k: (o['kind'], o['cache']) for k, o in b.objects.items()}
    assert {kinds[k] for k in (Z17, Z18, Z19)} == {('application/octet-stream', 'public, max-age=31536000, immutable')}
    assert {kinds[k] for k in (OUTLINE, PHOTOS)} == {('application/geo+json', 'public, max-age=300')}
    assert kinds[MANIFEST] == ('application/json', 'public, max-age=300')
    assert b.objects[Z19]['data'] == (common.ARCHIVES / 'aerial-larimer-z19-q75.pmtiles').read_bytes()


def test_manifest_and_small_files(files):
    items = {k: body for k, body, *_ in upload.plan()}
    assert json.loads(items[MANIFEST]) == {
        'built': '2026-12-25T04:42:30Z', 'area': 'Larimer County', 'imagery': 'USDA NAIP 2023', 'resolution_m': 0.3, 'flown': ['2023-08-21', '2023-09-25'],
        'credit': 'USDA NAIP 2023 imagery (public domain), via Microsoft Planetary Computer', 'bounds': [-106.195438, 40.257784, -104.943, 40.99844],
        'archives': {str(z): {'file': f'aerial-larimer-z{z}-q75-20261225-0442.pmtiles', 'bytes': 200_000 + n, 'tiles': 100 + n} for n, z in enumerate((17, 18, 19))},
        'outline': 'larimer.geojson', 'photos': 'photos-larimer.geojson'}
    photos = json.loads(items[PHOTOS])['features']
    assert [f['properties'] for f in photos] == [{'id': 'a', 'date': '2023-09-25'}, {'id': 'b', 'date': '2023-08-21'}]  # only photos the tiles used
    assert photos[0]['geometry']['coordinates'][0][0] == [-105.12346, 40.76543] and b'url' not in items[PHOTOS]
    ring = json.loads(items[OUTLINE])['features'][0]['geometry']['coordinates'][0]
    assert ring[0] == ring[-1] and len(ring) == 5 and all(p == [round(v, 5) for v in p] for p in ring)  # the point 1 m off the line is gone


def test_manifest_is_last_and_waits_for_the_rest(files):
    b, items = Bucket(), upload.plan()
    upload.upload(b, items, quiet())
    assert b.puts() == [Z17, Z18, Z19, OUTLINE, PHOTOS, MANIFEST]
    first = b.calls.index(('put', MANIFEST))
    assert {c[1] for c in b.calls[:first] if c[0] == 'range'} == {Z17, Z18, Z19, OUTLINE, PHOTOS}  # compared before it goes up
    with pytest.raises(upload.Stop, match='last'):
        upload.upload(Bucket(), items[::-1], quiet())
    for broken in (Z18, PHOTOS):
        b = Bucket()
        b.spoil = broken
        with pytest.raises(upload.Stop, match='differ'):
            upload.upload(b, items, quiet())
        assert MANIFEST not in b.objects


def test_verification(files):
    items = upload.plan()
    b = Bucket()
    upload.upload(b, items, quiet())
    ranges = [c[2:] for c in b.calls if c[:2] == ('range', Z17)]
    assert ranges[0] == (0, 127) and len(ranges) == 11 and len({r[0] for r in ranges}) > 5
    path = items[0][1]
    assert upload.differs(b, Z17, path) is None
    b.objects[Z17]['data'] = b.objects[Z17]['data'][:-1]
    assert upload.differs(b, Z17, path) == '199999 bytes there, 200000 here'
    b.objects[Z17]['data'] = b'x' + path.read_bytes()[1:]
    assert 'from 0 differ' in upload.differs(b, Z17, path)
    del b.objects[Z17]
    assert 'None bytes there' in upload.differs(b, Z17, path)
    for n in (5, 127, 70_000):
        assert all(0 <= off and off + length <= n for off, length in upload.spots(n))


def test_running_again_only_sends_what_is_missing(files):
    b, items = Bucket(), upload.plan()
    upload.upload(b, items, quiet())
    del b.objects[Z19]
    b.calls.clear()
    upload.upload(b, items, quiet())
    assert b.puts() == [Z19, OUTLINE, PHOTOS, MANIFEST]


def test_only_under_aerial(files):
    for key in ('tiles.json', 'index.html', 'streams-20261205-1725.pmtiles', 'aerial/../tiles.json', 'aerial.json'):
        b = Bucket()
        with pytest.raises(upload.Stop):
            upload.put(b, key, b'x', 'a', 'b', quiet())
        assert not b.calls


def test_unchecked_archive_stops(files):
    notes = common.read_json(common.REPORT / 'archives.json')
    notes['aerial-larimer-z18-q75.pmtiles']['checked'] = False
    common.write_json(common.REPORT / 'archives.json', notes)
    with pytest.raises(upload.Stop, match='z18'):
        upload.plan()


def test_public_address():
    good = {'Content-Range': 'bytes 0-16383/200000', 'Access-Control-Allow-Origin': 'https://topotrout.com'}
    check = lambda status=206, length=16384, origin='https://topotrout.com', part=True, **h: upload.web_problems(status, {**good, **{k.replace('_', '-'): v for k, v in h.items()}}, length, 200000, origin, part)
    assert check() == [] and check(status=200, length=0, part=False) == []
    assert check(status=200) and check(length=16383) and check(Content_Encoding='br') and check(Content_Range='bytes 0-16383/5') and check(origin='https://dev.topotrout.com')
    assert check(status=404, part=False)


# --- the key stays out of the log ---

def test_nothing_logged_holds_the_key(files, capsys):
    class Broken(Bucket):
        def put_object(self, **_):
            raise RuntimeError(f'403 for {KEY} with {SECRET} at https://{ACCOUNT}.r2.cloudflarestorage.com/aerial/x\nmore')

        def list_objects_v2(self, **_):
            raise ClientError({'Error': {'Code': 'InvalidAccessKeyId', 'Message': f'{KEY} is not known'}}, 'ListObjectsV2')
    for args, said in (([], '403 for ... with ... at'), (['--check'], 'InvalidAccessKeyId')):
        assert upload.main(args, connect=lambda: (Broken(), [KEY, SECRET, ACCOUNT])) == 1
        text = capsys.readouterr().out + (common.LOGS / 'upload.log').read_text()
        assert said in text and not any(v in text for v in (KEY, SECRET, ACCOUNT)) and 'Traceback' not in text
    assert upload.main(['--check'], connect=lambda: (Bucket({'a': {'data': b'', 'when': NOW}}), [KEY, SECRET, ACCOUNT])) == 0


def test_connect_uses_the_saved_profile(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv('AWS_SHARED_CREDENTIALS_FILE', str(tmp_path / 'credentials'))
    monkeypatch.setenv('AWS_CONFIG_FILE', str(tmp_path / 'config'))
    with pytest.raises(upload.Stop, match='r2-key'):
        upload.connect()
    (tmp_path / 'credentials').write_text(f'[topotrout-r2]\naws_access_key_id = {KEY}\naws_secret_access_key = {SECRET}\n')
    (tmp_path / 'config').write_text('[profile topotrout-r2]\nregion = auto\n')
    with pytest.raises(upload.Stop, match='endpoint') as e:  # never Amazon's own address
        upload.connect()
    assert KEY not in str(e.value)
    (tmp_path / 'config').write_text(f'[profile topotrout-r2]\nregion = auto\nendpoint_url = https://{ACCOUNT}.r2.cloudflarestorage.com\n')
    client, secrets = upload.connect()
    assert secrets == [KEY, SECRET, ACCOUNT] and client.meta.region_name == 'auto' and client.meta.endpoint_url == f'https://{ACCOUNT}.r2.cloudflarestorage.com'
    assert capsys.readouterr().out == ''


# --- old weekly archives ---

TILES = {'built': 'x', 'archives': {'streams': {'file': 'streams-20261205-1725.pmtiles'}, 'land': {'file': 'land-20261223-2136.pmtiles'}}}


def old_bucket():
    day = lambda n, size=10: {'data': b'x' * size, 'when': NOW - timedelta(days=n)}
    return Bucket({
        'land-20261207-1117.pmtiles': day(18, 700), 'temps-20261214-1117.pmtiles': day(7.01, 30),  # these two can go
        'streams-20261205-1725.pmtiles': day(20), 'land-20261223-2136.pmtiles': day(2),  # named in tiles.json
        'temps-20261218-1117.pmtiles': day(6.99),  # not 7 days old yet
        'tiles.json': day(30), 'index.html': day(30), 'notes.pmtiles': day(30), 'land-2026-1.pmtiles': day(30), 'x/land-20261207-1117.pmtiles': day(30),
        'land-20261207-1117.pmtiles.bak': day(30), 'aerial/land-20261201-1117.pmtiles': day(30), Z17: day(30)})


def test_cleanup_candidates():
    b = old_bucket()
    got = upload.candidates(upload.everything(b), TILES, NOW)
    assert [o['Key'] for o in got] == ['land-20261207-1117.pmtiles', 'temps-20261214-1117.pmtiles']
    for bad in ({}, {'archives': {}}, None, [], {'archives': {'land': {}}}):  # a tiles.json that names nothing makes nothing old
        with pytest.raises(upload.Stop):
            upload.candidates(upload.everything(b), bad, NOW)


def test_cleanup_deletes_only_the_list_that_was_shown():
    b = old_bucket()
    before = set(b.objects)
    old = upload.cleanup(b, TILES, quiet(), now=NOW)
    assert set(b.objects) == before and not b.calls  # listing deletes nothing
    for wrong in ('', 'nonsense'):
        with pytest.raises(upload.Stop, match='Nothing was deleted'):
            upload.cleanup(b, TILES, quiet(), delete=wrong, now=NOW)
    with pytest.raises(upload.Stop):  # one more file is old by then: another list, another code
        upload.cleanup(b, TILES, quiet(), delete=upload.code(old), now=NOW + timedelta(days=1))
    assert set(b.objects) == before
    upload.cleanup(b, TILES, quiet(), delete=upload.code(old), now=NOW)
    assert before - set(b.objects) == {'land-20261207-1117.pmtiles', 'temps-20261214-1117.pmtiles'}
