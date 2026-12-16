import copy
import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace
from emag_monitor.__main__ import database, evaluate, parse, scan

ROOT = Path(__file__).resolve().parents[1]


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.config = json.loads((ROOT / 'watchlist.example.json').read_text())
        for watch in self.config['watches']:
            watch['enabled'] = True
            watch.pop('category_urls', None)
        self.html = (ROOT / 'tests/gen5-observed.html').read_text()
        self.offer = parse(self.html, 'https://www.emag.ro/')[0][0]
        self.watch = self.config['watches'][0]
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config['monitoring']['hidden_products_file'] = str(Path(self.tmp.name) / 'hidden.json')

    def test_observed_offer_is_out_of_stock(self):
        self.assertEqual(self.offer['price'], 6029.99)
        self.assertEqual(self.offer['seller'], 'eMAG')
        self.assertIn('stock', evaluate(self.offer, self.watch, self.config))

    def test_budget_and_stock_both_required(self):
        self.offer['stock'] = 'InStock'
        self.assertEqual(evaluate(self.offer, self.watch, self.config), 'above budget')
        self.offer['price'] = 4999.99
        self.assertIsNone(evaluate(self.offer, self.watch, self.config))

    def test_unknown_condition_and_accessory_rejected(self):
        self.offer.update(stock='InStock', price=100, condition='')
        self.assertIn('condition', evaluate(self.offer, self.watch, self.config))
        self.offer.update(condition='NewCondition', name='Suport pentru aspirator Dyson Gen5')
        self.assertEqual(evaluate(self.offer, self.watch, self.config), 'possible accessory')

    def test_ram_is_installed_not_supported(self):
        watch = self.config['watches'][2]
        self.offer.update(stock='InStock', price=2000, name='Mini PC, suporta pana la 64GB RAM, 8GB instalati')
        # A supported-capacity phrase must not qualify as installed RAM.
        self.assertIsNotNone(evaluate(self.offer, watch, self.config))
        self.offer['name'] = 'Mini PC 32GB RAM'
        self.assertIsNone(evaluate(self.offer, watch, self.config))

    def test_no_aggregate_low_price_as_purchase_offer(self):
        html = '<script type="application/ld+json">' + json.dumps({'@type': 'Product', 'name': 'x', 'offers': {'@type': 'AggregateOffer', 'lowPrice': 1}}) + '</script>'
        self.assertEqual(parse(html, 'https://www.emag.ro/')[0], [])

    def test_discount_never_overrides_budget(self):
        self.offer.update(stock='InStock', price=5500)
        self.config['defaults']['minimum_drop_percent_from_observed_baseline'] = 20
        self.assertEqual(evaluate(self.offer, self.watch, self.config, 10000), 'above budget')
        self.offer['price'] = 4000
        self.assertIn('baseline', evaluate(self.offer, self.watch, self.config, None))
        self.assertIsNone(evaluate(self.offer, self.watch, self.config, 6000))

    def test_fixture_never_sends_or_records_prices(self):
        args = SimpleNamespace(watch_id='dyson-gen5', html=str(ROOT / 'tests/gen5-observed.html'), limit=3, notify=True, backend='http')
        with closing(database(':memory:')) as db, patch('emag_monitor.__main__.notify') as send, patch('builtins.print'):
            self.assertEqual(scan(self.config, db, args), 0)
            send.assert_not_called()
            self.assertEqual(db.execute('SELECT COUNT(*) FROM observations').fetchone()[0], 0)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM price_history').fetchone()[0], 0)

    def test_access_failure_is_not_a_successful_empty_scan(self):
        args = SimpleNamespace(watch_id='dyson-gen5', html=None, limit=3, notify=False, backend='http')
        with closing(database(':memory:')) as db, patch('emag_monitor.__main__.fetch', side_effect=ValueError('access blocked')), patch('builtins.print'):
            self.assertEqual(scan(self.config, db, args), 1)

    def test_notification_deduplication_and_price_drop(self):
        offer = copy.deepcopy(self.offer)
        offer.update(stock='InStock', price=4000)
        args = SimpleNamespace(watch_id='dyson-gen5', html=None, limit=3, notify=True, backend='http')
        with closing(database(':memory:')) as db, patch('emag_monitor.__main__.fetch', return_value='html'), patch('emag_monitor.__main__.parse', return_value=([offer], [])), patch('emag_monitor.__main__.notify') as send, patch('builtins.print'):
            self.assertEqual(scan(self.config, db, args), 0)
            scan(self.config, db, args)
            self.assertEqual(send.call_count, 1)
            offer['price'] = 3900
            scan(self.config, db, args)
            self.assertEqual(send.call_count, 2)

    def test_hidden_products_are_recorded_but_not_alerted(self):
        from emag_monitor import hidden
        from emag_monitor.history import product_identity
        offer = copy.deepcopy(self.offer)
        offer.update(stock='InStock', price=4000)
        hidden.change(self.config, product_identity(offer['url']), True, 'Synthetic')
        args = SimpleNamespace(watch_id='dyson-gen5', html=None, limit=3, notify=True, backend='http')
        with closing(database(':memory:')) as db, patch('emag_monitor.__main__.fetch', return_value='html'), patch('emag_monitor.__main__.parse', return_value=([offer], [])), patch('emag_monitor.__main__.notify') as send, patch('builtins.print'):
            self.assertEqual(scan(self.config, db, args), 0)
            send.assert_not_called()
            self.assertEqual(db.execute('SELECT COUNT(*) FROM price_history').fetchone()[0], 1)
            hidden.change(self.config, product_identity(offer['url']), False)  # Show again: alerts resume
            scan(self.config, db, args)
            self.assertEqual(send.call_count, 1)

    def test_failed_delivery_remains_retryable(self):
        self.offer.update(stock='InStock', price=4000)
        args = SimpleNamespace(watch_id='dyson-gen5', html=None, limit=3, notify=True, backend='http')
        with closing(database(':memory:')) as db, patch('emag_monitor.__main__.fetch', return_value='html'), patch('emag_monitor.__main__.parse', return_value=([self.offer], [])), patch('emag_monitor.__main__.notify', side_effect=ValueError('delivery failed')), patch('builtins.print'):
            self.assertEqual(scan(self.config, db, args), 1)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM alerts').fetchone()[0], 0)


if __name__ == '__main__':
    unittest.main()
