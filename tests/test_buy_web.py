"""Auto-buy dashboard tests: synthetic targets, a temporary private file and the local HTTP boundary."""
import json
import sqlite3
import unittest
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from emag_monitor import autobuy
from emag_monitor.buy_store import BuyStore
import test_web

URL = 'https://www.emag.ro/synthetic-vacuum/pd/SYNTH01/'
TARGET = {'label': 'Synthetic vacuum', 'product_url': URL + '?ref=x#resigilate', 'mode': 'confirm', 'max_price_ron': 1999,
          'emag_only': True, 'resealed': True, 'resealed_max_price_ron': 1500, 'armed_from': '2027-01-15T09:00',
          'armed_until': '2027-01-20T23:59', 'enabled': True}


class BuyWebTests(test_web.WebHTTPTests):
    def setUp(self):
        super().setUp()
        config = json.loads(json.dumps(test_web.CONFIG))
        self.targets = Path(self.directory.name) / 'buy-targets.json'
        config['buy'] = {'targets_file': str(self.targets)}
        self.server.config_path = Path(self.directory.name) / 'config.json'
        self.server.config_path.write_text(json.dumps(config))
        with closing(sqlite3.connect(self.path)) as db:
            autobuy.initialize(db)
            db.execute("INSERT INTO buy_events (target_id,arm_key,product_id,price,seller,action,detail,created) "
                       "VALUES ('t','k','SYNTH01',1899.99,'eMAG','carted','in cart','2027-01-16T10:00:00+00:00')")
            db.commit()
        self.server.buying = BuyStore(self.server.config_path, self.path)

    def write(self, method, path, changes=None, revision=None, headers=None):
        revision = revision or json.loads(self.get('/api/buy')[2])['revision']
        return self.request(method, path, {'revision': revision, **(changes or {})},
                            {'Cookie': self.cookie, 'X-Price-Watch': '1', **(headers or {})})

    def test_add_edit_pause_remove_round_trip_through_the_private_file(self):
        status, _, body = self.write('POST', '/api/buy/targets', TARGET)
        self.assertEqual(status, 201, body)
        stored = json.loads(self.targets.read_text())['targets'][0]
        self.assertEqual((stored['product_url'], stored['allowed_sellers'], stored['armed_from']), (URL, ['eMAG'], '2027-01-15T09:00'))
        self.assertEqual(self.targets.stat().st_mode & 0o777, 0o600)
        # The monitor reads exactly what the dashboard wrote.
        loaded = autobuy.load_targets(json.loads(self.server.config_path.read_text()))[0]
        self.assertEqual((loaded['mode'], loaded['resealed_max_price_ron'], loaded['armed_from'].utcoffset().total_seconds()),
                         ('confirm', 1500.0, 7200))
        ident = stored['id']
        data = json.loads(body)
        self.assertEqual(data['targets'][0]['phase'], 'scheduled')
        self.assertEqual(data['events'][0]['action'], 'carted')
        self.assertEqual(self.write('POST', f'/api/buy/targets/{ident}', {'max_price_ron': 1799, 'emag_only': False, 'armed_from': ''})[0], 200)
        stored = json.loads(self.targets.read_text())['targets'][0]
        self.assertEqual((stored['max_price_ron'], stored['allowed_sellers'], 'armed_from' in stored), (1799, [], False))
        self.assertEqual(self.write('POST', f'/api/buy/targets/{ident}', {'enabled': False})[0], 200)
        self.assertFalse(json.loads(self.targets.read_text())['targets'][0]['enabled'])
        self.assertEqual(self.write('DELETE', f'/api/buy/targets/{ident}')[0], 200)
        self.assertEqual(json.loads(self.targets.read_text())['targets'], [])

    def test_invalid_settings_are_rejected_and_nothing_is_written(self):
        for change in [{'product_url': 'https://www.emag.ro/search/x'}, {'max_price_ron': -5}, {'mode': 'auto'},
                       {'armed_from': 'tomorrow'}, {'enabled': 'yes'}, {'surprise': 1}]:
            with self.subTest(change=change):
                status, _, body = self.write('POST', '/api/buy/targets', {**TARGET, **change})
                self.assertEqual(status, 400, body)
        self.assertFalse(self.targets.exists())

    def test_pause_all_stops_the_monitor_and_checkout_expectations_are_validated(self):
        self.write('POST', '/api/buy/targets', {**TARGET, 'armed_from': '', 'armed_until': ''})
        config = json.loads(self.server.config_path.read_text())
        self.assertEqual(len(autobuy.load_targets(config)), 1)
        self.assertEqual(self.write('POST', '/api/buy/settings', {'paused': True})[0], 200)
        self.assertEqual(autobuy.load_targets(config), [])
        self.assertTrue(json.loads(self.get('/api/buy')[2])['paused'])
        good = {'shipping_method': 'personal', 'pickup_point': 'easybox Example Street', 'payment_method': 'card',
                'card_last4': '1111', 'max_extra_ron': 20}
        self.assertEqual(self.write('POST', '/api/buy/settings', {'checkout': good})[0], 200)
        self.assertEqual(autobuy.checkout_expectations(config)['card_last4'], '1111')
        self.assertEqual(self.write('POST', '/api/buy/settings', {'checkout': {**good, 'shipping_method': ''}})[0], 200)
        self.assertNotIn('shipping_method', autobuy.checkout_expectations(config))
        for bad in [{'card_last4': '12'}, {'payment_method': 'crypto'}, {'max_extra_ron': 999}, {'surprise': 1}]:
            with self.subTest(bad=bad):
                self.assertEqual(self.write('POST', '/api/buy/settings', {'checkout': {**good, **bad}})[0], 400)

    def test_device_header_and_revision_are_required(self):
        self.assertEqual(self.request('GET', '/api/buy')[0], 401)
        self.assertEqual(self.write('POST', '/api/buy/targets', TARGET, headers={'X-Price-Watch': ''})[0], 403)
        self.assertEqual(self.write('POST', '/api/buy/targets', TARGET, revision='stale')[0], 409)
        self.assertEqual(self.write('POST', '/api/buy/settings', {'paused': True}, headers={'Origin': 'https://attacker.example'})[0], 403)
        self.assertFalse(self.targets.exists())

    def test_status_file_from_the_checker_is_shown(self):
        status_file = self.targets.with_name('sprint-status.json')
        status_file.write_text(json.dumps({'updated': datetime.now(timezone.utc).isoformat(), 'armed': 1,
                                           'results': [{'target': 'x', 'outcome': 'above limit', 'price': 2100}]}))
        self.assertEqual(json.loads(self.get('/api/buy')[2])['status']['results'][0]['price'], 2100)

    def test_buy_script_theme_and_fonts_are_served(self):
        for path in ('/buy.js', '/theme.js', '/fonts/inter-latin.woff2', '/fonts/inter-latin-ext.woff2'):
            self.assertEqual(self.get(path)[0], 200, path)
        self.assertEqual(self.get('/fonts/inter-latin.woff2')[1]['Content-Type'], 'font/woff2')
        self.assertEqual(self.get('/fonts/OFL.txt')[0], 404)






class WishlistWebTests(BuyWebTests):
    def test_new_products_default_to_wishlist_checks_and_arm_all_flips_every_product(self):
        self.write('POST', '/api/buy/targets', {**TARGET, 'enabled': False})
        self.write('POST', '/api/buy/targets', {**TARGET, 'label': 'Second', 'enabled': False, 'slow_check': False})
        stored = json.loads(self.targets.read_text())['targets']
        self.assertEqual([t['slow_check'] for t in stored], [True, False])
        data = json.loads(self.get('/api/buy')[2])
        self.assertIsNotNone(data['targets'][0]['next_slow_check'])
        self.assertIsNone(data['targets'][1]['next_slow_check'])
        self.assertEqual(self.write('POST', '/api/buy/settings', {'all_enabled': True})[0], 200)
        self.assertEqual([t['enabled'] for t in json.loads(self.targets.read_text())['targets']], [True, True])
        self.assertEqual(self.write('POST', '/api/buy/settings', {'all_enabled': False})[0], 200)
        stored = json.loads(self.targets.read_text())['targets']
        self.assertEqual([t['enabled'] for t in stored], [False, False])
        # "Wishlist all" also turns on the 6-hourly checks of a product that had them off.
        self.assertEqual([t['slow_check'] for t in stored], [True, True])
        self.assertEqual(self.write('POST', '/api/buy/settings', {'all_enabled': 'yes'})[0], 400)


class PaceWebTests(BuyWebTests):
    def test_interval_is_saved_validated_and_scheduled(self):
        status, _, body = self.write('POST', '/api/buy/targets', {**TARGET, 'armed_from': '', 'armed_until': '', 'interval_minutes': 60})
        self.assertEqual(status, 201, body)
        stored = json.loads(self.targets.read_text())['targets'][0]
        self.assertEqual(stored['interval_minutes'], 60)
        shown = json.loads(body)['targets'][0]
        self.assertEqual(shown['interval_minutes'], 60)
        self.assertIsNotNone(shown['next_slow_check'])
        self.assertEqual(self.write('POST', f"/api/buy/targets/{stored['id']}", {'interval_minutes': ''})[0], 200)
        self.assertNotIn('interval_minutes', json.loads(self.targets.read_text())['targets'][0])
        self.assertEqual(self.write('POST', f"/api/buy/targets/{stored['id']}", {'interval_minutes': 5})[0], 400)


class NoLimitWebTests(BuyWebTests):
    def test_wishlist_without_limit_and_buy_all_skips_it(self):
        status, _, body = self.write('POST', '/api/buy/targets', {**TARGET, 'max_price_ron': '', 'enabled': False, 'slow_check': True,
                                                                 'resealed': False, 'resealed_max_price_ron': None})
        self.assertEqual(status, 201, body)
        self.assertNotIn('max_price_ron', json.loads(self.targets.read_text())['targets'][0])
        self.assertIsNone(json.loads(body)['targets'][0]['max_price_ron'])
        # A Buy status still needs a limit.
        self.assertEqual(self.write('POST', '/api/buy/targets', {**TARGET, 'max_price_ron': ''})[0], 400)
        self.write('POST', '/api/buy/targets', {**TARGET, 'label': 'Priced', 'enabled': False})
        self.assertEqual(self.write('POST', '/api/buy/settings', {'all_enabled': True})[0], 200)
        self.assertEqual([t['enabled'] for t in json.loads(self.targets.read_text())['targets']], [False, True])


class PromotionWebTests(BuyWebTests):
    def test_unit_limit_and_voucher_setting_round_trip(self):
        status, _, body = self.write('POST', '/api/buy/targets', {**TARGET, 'max_unit_price_ron': 0.95, 'vouchers': True})
        self.assertEqual(status, 201, body)
        stored = json.loads(self.targets.read_text())['targets'][0]
        self.assertEqual((stored['max_unit_price_ron'], stored['vouchers']), (0.95, True))
        shown = json.loads(body)['targets'][0]
        self.assertEqual((shown['max_unit_price_ron'], shown['vouchers']), (0.95, True))
        self.assertEqual(self.write('POST', f"/api/buy/targets/{stored['id']}", {'max_unit_price_ron': ''})[0], 200)
        self.assertNotIn('max_unit_price_ron', json.loads(self.targets.read_text())['targets'][0])
        self.assertEqual(self.write('POST', f"/api/buy/targets/{stored['id']}", {'vouchers': 'yes'})[0], 400)

    def test_reminder_days_round_trip(self):
        status, _, body = self.write('POST', '/api/buy/targets', {**TARGET, 'repeat_after_days': 30})
        self.assertEqual(status, 201, body)
        stored = json.loads(self.targets.read_text())['targets'][0]
        self.assertEqual(stored['repeat_after_days'], 30)
        self.assertEqual(json.loads(body)['targets'][0]['repeat_after_days'], 30)
        for bad in (0, 400, 2.5, 'soon', True):
            self.assertEqual(self.write('POST', f"/api/buy/targets/{stored['id']}", {'repeat_after_days': bad})[0], 400, bad)
        self.assertEqual(self.write('POST', f"/api/buy/targets/{stored['id']}", {'repeat_after_days': ''})[0], 200)
        self.assertNotIn('repeat_after_days', json.loads(self.targets.read_text())['targets'][0])

if __name__ == '__main__':
    unittest.main()
