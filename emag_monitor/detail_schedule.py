"""Persistent scheduling of product reads; cached offers never authorize alerts."""
import hashlib
import json
import time

from .history import product_identity


def initialize(db):
    db.execute('''CREATE TABLE IF NOT EXISTS detail_checks (
        watch TEXT NOT NULL, product_id TEXT NOT NULL, signature TEXT NOT NULL,
        attempted REAL NOT NULL, outcome TEXT NOT NULL, next_check REAL NOT NULL,
        PRIMARY KEY(watch, product_id))''')
    if 'matches' not in {row[1] for row in db.execute('PRAGMA table_info(detail_checks)')}:
        db.execute('ALTER TABLE detail_checks ADD COLUMN matches INTEGER')


class DetailSchedule:
    def __init__(self, db, watch, *, refresh_seconds, unreadable_retry_seconds, clock=time.time, context=None):
        if refresh_seconds < 0 or unreadable_retry_seconds < 0:
            raise ValueError('Detail refresh and retry intervals must be nonnegative')
        self.db, self.watch, self.clock = db, watch, clock
        self.refresh_seconds = refresh_seconds
        self.unreadable_retry_seconds = unreadable_retry_seconds
        self.context = context

    def signature(self, card):
        return hashlib.sha256(json.dumps([card['name'], card['listed_price_ron'], self.context], ensure_ascii=False, sort_keys=True).encode()).hexdigest()

    def decision(self, card):
        row = self.db.execute('SELECT signature,attempted,outcome,next_check,matches FROM detail_checks WHERE watch=? AND product_id=?',
                              (self.watch, product_identity(card['url']))).fetchone()
        known_unreadable = bool(row and row[2] == 'unreadable')
        if not row or row[0] != self.signature(card):
            return None, known_unreadable
        if card['listed_price_ron'] is None and not known_unreadable:
            return None, known_unreadable
        # Recompute successful expiry from the current interval: event day must
        # not inherit a six-hour pre-event cache expiry.
        due = row[1] + self.refresh_seconds if row[2] == 'readable' else min(row[3], row[1] + self.unreadable_retry_seconds)
        if self.clock() >= due:
            return None, known_unreadable
        return {'reason': 'unreadable cooldown' if known_unreadable else 'unchanged listing; periodic check not due',
                'next_check_utc': due, 'matches': None if row[4] is None else bool(row[4])}, known_unreadable

    def save(self, card, outcome, matches=None):
        now = self.clock()
        interval = self.unreadable_retry_seconds if outcome == 'unreadable' else self.refresh_seconds
        self.db.execute('INSERT OR REPLACE INTO detail_checks (watch,product_id,signature,attempted,outcome,next_check,matches) VALUES (?,?,?,?,?,?,?)',
                        (self.watch, product_identity(card['url']), self.signature(card), now, outcome, now + interval, matches))
        self.db.commit()

    def readable(self, card, matches=None):
        self.save(card, 'readable', matches)

    def unreadable(self, card):
        self.save(card, 'unreadable')
