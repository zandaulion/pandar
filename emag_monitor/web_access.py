"""Device invitations for the dashboard; all state lives outside price history."""
import hashlib
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

COOKIE = '__Host-price_watch'
MAX_AGE = 400 * 24 * 3600
TTL_DAYS = 7
REBIND_SECONDS = 3600
ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def normalize(raw):
    code = ''.join(c for c in raw.upper() if c in ALPHABET)
    return '-'.join(code[i:i+4] for i in range(0, 12, 4)) if len(code) == 12 else ''


class AccessError(ValueError):
    pass


class Access:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path.touch(mode=0o600, exist_ok=True)
        self.path.chmod(0o600)
        self.lock = threading.Lock()
        self.attempts = {}
        with self.db() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS devices (
                    id INTEGER PRIMARY KEY, token_hash TEXT UNIQUE NOT NULL, label TEXT,
                    created_at TEXT NOT NULL, last_seen TEXT, expires_at TEXT NOT NULL,
                    revoked INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS invites (
                    id INTEGER PRIMARY KEY, code_hash TEXT UNIQUE NOT NULL, code_plain TEXT,
                    label TEXT, created_at TEXT NOT NULL, expires_at TEXT NOT NULL,
                    used_at TEXT, revoked INTEGER NOT NULL DEFAULT 0,
                    device_id INTEGER REFERENCES devices(id) ON DELETE SET NULL);
                CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            ''')

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        try:
            with db:
                yield db
        finally:
            db.close()

    def throttle(self, key):
        with self.lock:
            now = time.monotonic()
            self.attempts = {k: [t for t in values if now-t < 60] for k, values in self.attempts.items()}
            self.attempts = {k: v for k, v in self.attempts.items() if v}
            if len(self.attempts.get(key, [])) >= 5 or sum(map(len, self.attempts.values())) >= 120:
                return True
            self.attempts.setdefault(key, []).append(now)
            return False

    def device(self, token):
        if not token:
            return None
        now = datetime.now(timezone.utc).isoformat()
        with self.db() as db:
            row = db.execute('SELECT id,label FROM devices WHERE token_hash=? AND revoked=0 AND expires_at>?', (digest(token), now)).fetchone()
            if row:
                db.execute('UPDATE devices SET last_seen=? WHERE id=?', (now, row['id']))
                return dict(row)
        return None

    def create_invite(self, label):
        code = '-'.join(''.join(secrets.choice(ALPHABET) for _ in range(4)) for _ in range(3))
        now = datetime.now(timezone.utc)
        with self.db() as db:
            db.execute('INSERT INTO invites(code_hash,code_plain,label,created_at,expires_at) VALUES(?,?,?,?,?)',
                       (digest(code), code, label, now.isoformat(), (now+timedelta(days=TTL_DAYS)).isoformat()))
        return code

    def redeem(self, raw):
        code = normalize(raw)
        now = datetime.now(timezone.utc)
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            invite = db.execute('SELECT * FROM invites WHERE code_hash=?', (digest(code),)).fetchone()
            if not invite or invite['revoked'] or datetime.fromisoformat(invite['expires_at']) <= now:
                raise AccessError('This invitation is invalid, expired, or cancelled. Ask for a new invitation.')
            token = secrets.token_urlsafe(32)
            expiry = (now+timedelta(seconds=MAX_AGE)).isoformat()
            if invite['used_at']:
                device = db.execute('SELECT id,revoked FROM devices WHERE id=?', (invite['device_id'],)).fetchone()
                if not device or device['revoked'] or (now-datetime.fromisoformat(invite['used_at'])).total_seconds() > REBIND_SECONDS:
                    raise AccessError('This invitation has already been used. Ask for a new invitation.')
                device_id = device['id']
                db.execute('UPDATE devices SET token_hash=?,expires_at=? WHERE id=?', (digest(token), expiry, device_id))
            else:
                cursor = db.execute('INSERT INTO devices(token_hash,label,created_at,expires_at) VALUES(?,?,?,?)',
                                    (digest(token), invite['label'], now.isoformat(), expiry))
                device_id = cursor.lastrowid
            db.execute('UPDATE invites SET used_at=COALESCE(used_at,?),code_plain=NULL,device_id=? WHERE id=?',
                       (now.isoformat(), device_id, invite['id']))
        return device_id, token

    def devices(self):
        with self.db() as db:
            return [dict(r) for r in db.execute('SELECT id,label,created_at,last_seen,expires_at,revoked,0 AS has_push FROM devices ORDER BY id DESC')]

    def invites(self, base):
        with self.db() as db:
            rows = [dict(r) for r in db.execute('SELECT id,label,created_at,expires_at,used_at,revoked,device_id,code_plain FROM invites ORDER BY id DESC')]
        now = datetime.now(timezone.utc).isoformat()
        for row in rows:
            code = row.pop('code_plain')
            row['code'] = code if not row['revoked'] and row['expires_at'] > now else None
            row['url'] = f'{base}/?code={code}' if row['code'] and base else None
        return rows

    def change(self, kind, ident, action, value=None):
        with self.db() as db:
            if kind == 'invites' and action == 'revoke':
                cursor = db.execute('UPDATE invites SET revoked=1,code_plain=NULL WHERE id=? AND revoked=0', (ident,))
            elif kind == 'devices' and action == 'revoke':
                cursor = db.execute('UPDATE devices SET revoked=? WHERE id=?', (int(value), ident))
            elif kind == 'devices' and action == 'label':
                cursor = db.execute('UPDATE devices SET label=? WHERE id=?', (value, ident))
            elif kind == 'devices' and action == 'delete':
                cursor = db.execute('DELETE FROM devices WHERE id=?', (ident,))
            else:
                return False
            return bool(cursor.rowcount)

    def public_url(self, value=None):
        with self.db() as db:
            if value:
                db.execute("INSERT OR REPLACE INTO settings VALUES('public_url',?)", (value,))
            row = db.execute("SELECT value FROM settings WHERE key='public_url'").fetchone()
            return row[0] if row else ''
