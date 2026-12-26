"""Work files: one SQLite file per zoom and quality, keyed by z/x/y (XYZ), plus progress.sqlite with notes for the report."""
import sqlite3
from functools import reduce

import numpy as np

from . import common


def connect(path):
    db = sqlite3.connect(path, timeout=60, isolation_level=None)
    try:
        ok = db.execute('PRAGMA journal_mode=WAL').fetchone()[0].lower() == 'wal'
    except sqlite3.OperationalError:
        ok = False
    if not ok:  # some exFAT drives can't do it
        db.execute('PRAGMA journal_mode=DELETE')
    db.execute('PRAGMA synchronous=NORMAL')
    return db


def key(x, y):
    return (np.asarray(x, np.int64) << 32) | np.asarray(y, np.int64)


class Store:
    def __init__(self, folder):
        folder.mkdir(parents=True, exist_ok=True)
        self.folder, self.db, self.busy = folder, {}, False
        for z in common.ZOOMS:
            for q in common.QUALITIES:
                db = self.db[z, q] = connect(folder / f'tiles-z{z}-q{q}.sqlite')
                db.execute('CREATE TABLE IF NOT EXISTS tiles (z INTEGER, x INTEGER, y INTEGER, data BLOB NOT NULL, UNIQUE (z, x, y))')
        p = self.progress = connect(folder / 'progress.sqlite')
        p.execute('CREATE TABLE IF NOT EXISTS used (z INTEGER, x INTEGER, y INTEGER, scene TEXT, filled INTEGER, empty INTEGER, UNIQUE (z, x, y))')
        p.execute('CREATE TABLE IF NOT EXISTS runs (started TEXT, workers INTEGER, seconds REAL, bytes INTEGER, tiles INTEGER, reads INTEGER, '
                  'retries INTEGER, failed INTEGER)')

    def put(self, tiles, used):
        """tiles: (z, x, y, quality, bytes). used: (z, x, y, scene, scenes that filled gaps, empty pixels) for each zoom 17 and 18 tile."""
        if not self.busy:
            for db in (*self.db.values(), self.progress):
                db.execute('BEGIN')
            self.busy = True
        for (z, q), db in self.db.items():
            db.executemany('INSERT OR REPLACE INTO tiles VALUES (?,?,?,?)', [(a, x, y, d) for a, x, y, b, d in tiles if (a, b) == (z, q)])
        self.progress.executemany('INSERT OR REPLACE INTO used VALUES (?,?,?,?,?,?)', used)

    def commit(self):
        if self.busy:
            for db in (*self.db.values(), self.progress):  # the notes last: a tile without a note is fine, a note without a tile isn't
                db.execute('COMMIT')
            self.busy = False

    def keys(self, z, q):
        return np.array([(x << 32) | y for x, y in self.db[z, q].execute('SELECT x, y FROM tiles')], np.int64)

    def both(self, z):
        """Keys stored at every quality."""
        return reduce(np.intersect1d, [self.keys(z, q) for q in common.QUALITIES])

    def count(self, z, q):
        return self.db[z, q].execute('SELECT COUNT(*) FROM tiles').fetchone()[0]

    def start_run(self, workers):
        """A row for this run's totals. Returns the function that updates it, so a run that is cut off still counts."""
        row = self.progress.execute("INSERT INTO runs VALUES (datetime('now'), ?, 0, 0, 0, 0, 0, 0)", (workers,)).lastrowid
        return lambda n: self.progress.execute('UPDATE runs SET seconds = ?, bytes = ?, tiles = ?, reads = ?, retries = ?, failed = ? WHERE rowid = ?', (
            n['seconds'], n['bytes'], n['tiles'], n['reads'], n['retries'], n['failed'], row))

    def close(self):
        self.commit()
        for db in (*self.db.values(), self.progress):
            db.close()
