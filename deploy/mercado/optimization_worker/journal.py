"""One process per private SQLite journal. Commit before every network effect."""
import fcntl
import json
import os
from pathlib import Path
import sqlite3


# Match the partial index in both the worker and the read-only lease fences.
ACTIVE_RUNS = "SELECT record FROM runs WHERE json_extract(record, '$.done') IS NOT 1"


def sqlite_contention(exc):
    return (isinstance(exc, sqlite3.OperationalError)
            and (getattr(exc, 'sqlite_errorcode', 0) & 0xff) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED))


class Journal:
    def __init__(self, path, identity=None):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.lock = os.open(str(path) + '.lock', os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(self.lock)
            raise RuntimeError('Worker journal is already in use') from None
        self.db = None
        try:
            self._open(path, identity)
        except BaseException:
            # A failed schema check must not hold the process lock across retries.
            self.close()
            raise

    def _open(self, path, identity):
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(fd)
        os.chmod(path, 0o600)
        self.db = sqlite3.connect(path)
        self.db.execute('PRAGMA synchronous=FULL')
        self.db.execute('CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, record TEXT NOT NULL)')
        self.db.execute('CREATE TABLE IF NOT EXISTS identity (value TEXT NOT NULL)')
        stored = self.db.execute('SELECT value FROM identity').fetchone()
        if identity is not None:
            if stored and stored[0] != identity:
                raise ValueError('Journal identity differs from configured API origin or credentials')
            if not stored:
                self.db.execute('INSERT INTO identity VALUES (?)', (identity,))
        self.db.execute("CREATE INDEX IF NOT EXISTS runs_active ON runs(id) "
                        "WHERE json_extract(record, '$.done') IS NOT 1")
        self.db.commit()

    def save(self, record):
        self.db.execute('INSERT OR REPLACE INTO runs VALUES (?,?)',
                        (':'.join(str(record['claim'].get(k, '')) for k in ('id', 'input_hash', 'lease_epoch')), json.dumps(record, allow_nan=False)))
        self.db.commit()

    def replace_claim(self, record, claim):
        old = ':'.join(str(record['claim'].get(k, '')) for k in ('id', 'input_hash', 'lease_epoch'))
        updated = dict(record, claim=claim)
        new = ':'.join(str(claim.get(k, '')) for k in ('id', 'input_hash', 'lease_epoch'))
        with self.db:
            cursor = self.db.execute('DELETE FROM runs WHERE id=?', (old,))
            if cursor.rowcount != 1 or old == new:
                raise ValueError('Original lease journal entry required')
            self.db.execute('INSERT INTO runs VALUES (?,?)', (new, json.dumps(updated, allow_nan=False)))
        record['claim'] = claim

    def active(self):
        return [value for (raw,) in self.db.execute(ACTIVE_RUNS + ' ORDER BY id')
                if not (value := json.loads(raw)).get('done')]

    def close(self):
        try:
            if self.db is not None:
                self.db.close()
        finally:
            os.close(self.lock)
