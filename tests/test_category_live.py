"""Offline integration of scheduled category discovery and real alert rules."""
import copy
import json
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from emag_monitor.__main__ import AccessFailure, database, scan
from emag_monitor.categories import scan_category
from test_categories import CATEGORY, PAGE2, detail, listing

ROOT = Path(__file__).resolve().parents[1]


class LiveCategoryTests(unittest.TestCase):
    def setUp(self):
        self.config = json.loads((ROOT / 'watchlist.example.json').read_text())
        watch = copy.deepcopy(next(w for w in self.config['watches'] if w['id']=='mini-home-server'))
        watch.update(enabled=True, category_urls=[CATEGORY], max_category_pages=3, max_product_details=40,
                     detail_refresh_seconds=0, event_detail_refresh_seconds=0, request_delay_seconds=0)
        self.config['watches'] = [watch]
        self.args = SimpleNamespace(watch_id=None, html=None, limit=1, notify=True, backend='handoff')

    def fast_category(self, *args, **kwargs):
        return scan_category(*args, **kwargs, sleeper=lambda _:None)

    def test_live_pagination_history_and_notification_dedup_price_drop(self):
        docs = [listing(next_url=PAGE2), listing(), detail(2000)]
        with closing(database(':memory:')) as db, patch('emag_monitor.categories.scan_category', side_effect=self.fast_category), patch('emag_monitor.__main__.fetch', side_effect=docs+docs+[listing(next_url=PAGE2),listing(),detail(1900)]) as fetch, patch('emag_monitor.__main__.notify') as send, patch('builtins.print'):
            for _ in range(3):
                self.assertEqual(scan(self.config, db, self.args), 0)
            self.assertEqual(send.call_count, 2)
            self.assertEqual(fetch.call_count, 9)
            self.assertFalse(any('/search/' in c.args[0] for c in fetch.call_args_list))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM price_history WHERE source='product'").fetchone()[0], 3)
            self.assertEqual(db.execute('SELECT price FROM alerts').fetchone()[0], 1900)

    def test_baseline_discount_is_enforced_by_category_live_handler(self):
        self.config['defaults']['minimum_drop_percent_from_observed_baseline'] = 10
        with closing(database(':memory:')) as db, patch('emag_monitor.categories.scan_category', side_effect=self.fast_category), patch('emag_monitor.__main__.fetch', side_effect=[listing(),detail(2000),listing(),detail(1700)]), patch('emag_monitor.__main__.notify') as send, patch('builtins.print'):
            self.assertEqual(scan(self.config, db, self.args), 0)
            send.assert_not_called()
            self.assertEqual(scan(self.config, db, self.args), 0)
            send.assert_called_once()

    def test_mid_category_access_block_propagates_to_hourly_pause(self):
        with closing(database(':memory:')) as db, patch('emag_monitor.categories.scan_category', side_effect=self.fast_category), patch('emag_monitor.__main__.fetch', side_effect=[listing(),AccessFailure('Synthetic CAPTCHA')]) as fetch, patch('builtins.print'):
            with self.assertRaises(AccessFailure):
                scan(self.config, db, self.args, stop_on_access_failure=True)
            self.assertEqual(fetch.call_count, 2)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM price_history').fetchone()[0], 1)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM alerts').fetchone()[0], 0)

    def test_incomplete_category_is_reported_as_failure_without_search_fallback(self):
        self.config['watches'][0]['max_category_pages'] = 1
        with closing(database(':memory:')) as db, patch('emag_monitor.categories.scan_category', side_effect=self.fast_category), patch('emag_monitor.__main__.fetch', side_effect=[listing(next_url=PAGE2),detail()]) as fetch, patch('emag_monitor.__main__.notify'), patch('builtins.print'):
            self.assertEqual(scan(self.config, db, self.args), 1)
            self.assertEqual(fetch.call_count, 2)

    def test_configured_categories_are_active_without_search_fallback(self):
        config=json.loads((ROOT/'watchlist.example.json').read_text())
        active=[w for w in config['watches'] if w['enabled']]
        self.assertEqual([w['id'] for w in active], ['mini-home-server', 'dyson-upright'])
        for watch in active:
            self.assertEqual(len(watch['category_urls']), 1)
            self.assertNotIn('search_terms', watch)
