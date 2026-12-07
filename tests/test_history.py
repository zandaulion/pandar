import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from emag_monitor.__main__ import database, main, scan
from emag_monitor.categories import dry_category_scan
from emag_monitor.history import read, record
from test_categories import CATEGORY, URL, detail, listing

ROOT = Path(__file__).resolve().parents[1]


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.config = json.loads((ROOT / 'watchlist.example.json').read_text())
        self.watch = next(w for w in self.config['watches'] if w['id'] == 'mini-home-server')
        self.watch.pop('category_urls', None)

    def test_migration_preserves_legacy_baselines_and_alerts(self):
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / 'history.sqlite3')
            with closing(sqlite3.connect(path)) as db:
                db.execute('CREATE TABLE observations (key TEXT, price REAL, observed TEXT)')
                db.execute('INSERT INTO observations VALUES (?,?,?)', ('legacy', 500, '2026-10-01'))
                db.execute('CREATE TABLE alerts (watch TEXT, key TEXT, price REAL, PRIMARY KEY(watch,key))')
                db.execute('INSERT INTO alerts VALUES (?,?,?)', ('synthetic', 'legacy', 500))
                db.commit()
            with closing(database(path)) as db:
                self.assertEqual(db.execute('SELECT * FROM observations').fetchall(), [('legacy', 500, '2026-10-01')])
                self.assertEqual(db.execute('SELECT * FROM alerts').fetchall(), [('synthetic', 'legacy', 500)])
                self.assertEqual(read(db), [])

    def test_timeline_retains_repeats_sellers_and_stock_without_fabricating_prices(self):
        offer = dict(url=URL, name='Synthetic mini PC', seller='Seller A', price=6000, currency='RON', stock='OutOfStock', condition='UsedCondition')
        with closing(database(':memory:')) as db:
            record(db, [offer, offer], observed='2026-10-23T10:00:00+00:00')
            record(db, [offer, {**offer, 'seller':'Seller B', 'price':5900}], observed='2026-10-23T11:00:00+00:00')
            record(db, [{**offer, 'price':None}, {**offer, 'price':float('nan')}])
            rows = read(db, url=URL.replace('mini-pc-synthetic-32gb-ram', 'renamed-product')+'?ref=test')
            self.assertEqual(len(rows), 3)
            self.assertEqual(rows[0]['seller'], 'Seller B')
            self.assertEqual(rows[1]['stock'], 'OutOfStock')
            self.assertEqual(db.execute('SELECT COUNT(*) FROM observations').fetchone()[0], 0)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM alerts').fetchone()[0], 0)

    def test_read_is_recorded_before_later_page_failure_and_shared_cache_is_not_duplicated(self):
        watch = {**self.watch, 'search_terms':[], 'product_urls':[URL, URL.replace('TEST32','FAIL')]}
        config = {**self.config, 'watches':[watch]}
        args = SimpleNamespace(watch_id=None, html=None, limit=3, notify=False, backend='http')
        with closing(database(':memory:')) as db, patch('emag_monitor.__main__.fetch', side_effect=[detail(stock='OutOfStock'), ValueError('Synthetic failure')]), patch('emag_monitor.__main__.time.sleep'), patch('builtins.print'):
            self.assertEqual(scan(config, db, args), 1)
            self.assertEqual(len(read(db)), 1)
            self.assertEqual(read(db)[0]['stock'], 'OutOfStock')
            self.assertEqual(db.execute('SELECT COUNT(*) FROM observations').fetchone()[0], 0)
        watch['product_urls'] = [URL]
        config['watches'] = [watch, {**watch, 'id':'second-watch'}]
        with closing(database(':memory:')) as db, patch('emag_monitor.__main__.fetch', return_value=detail()), patch('builtins.print'):
            self.assertEqual(scan(config, db, args), 0)
            self.assertEqual(len(read(db)), 1)

    def test_category_records_skipped_listing_cards_and_rejected_product_offers(self):
        documents = iter([listing()+listing(url=URL.replace('TEST32','LOWRAM'), title='Mini PC 8GB RAM'), detail(price=6000)])
        with closing(database(':memory:')) as db:
            result = dry_category_scan(CATEGORY, self.watch, self.config, lambda _:next(documents), sleeper=lambda _:None,
                                       recorder=lambda offers, source:record(db, offers, source=source))
            rows = read(db)
            self.assertEqual(result['eligible_offers'], 0)
            self.assertEqual(len(rows), 3)
            self.assertEqual([row['source'] for row in rows].count('listing'), 2)
            self.assertIsNone(next(row for row in rows if row['source']=='listing')['seller'])
            self.assertEqual(db.execute('SELECT COUNT(*) FROM alerts').fetchone()[0], 0)

    def test_history_cli_filters_and_formats_bucharest_time(self):
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / 'history.sqlite3')
            with closing(database(path)) as db:
                record(db, [dict(url=URL, price=100, currency='RON')], observed='2026-10-23T10:00:00+00:00')
            output = io.StringIO()
            with patch('sys.argv', ['emag_monitor','history','--config',str(Path(__file__).resolve().parents[1]/'watchlist.example.json'),'--database',path,'--product-url',URL]), redirect_stdout(output):
                self.assertEqual(main(), 0)
            self.assertEqual(json.loads(output.getvalue())['observed_local'], '2026-10-23T13:00:00+03:00')
