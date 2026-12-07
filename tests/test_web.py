"""Synthetic fixtures for the read-only PWA API and local HTTP boundary."""
import hashlib
import http.client
import json
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from emag_monitor import detail_schedule, history, listing_state
from emag_monitor.web import Handler, ThreadingHTTPServer, catalog, connect, health, build_version
from emag_monitor.web_access import Access, COOKIE
from emag_monitor.web import history as web_history
from emag_monitor.configuration import CategoryStore, load_config

URL = 'https://www.emag.ro/synthetic-product/pd/SYNTHETIC/'
NOW = datetime(2026, 10, 28, 12, tzinfo=timezone.utc)
CONFIG = {
    'timezone': 'Europe/Bucharest', 'monitoring': {'event_date': '2026-11-06'},
    'defaults': {'max_price_ron': 3000},
    'watches': [{'id': 'synthetic', 'label': 'Synthetic watch', 'enabled': True,
                 'filters': {}, 'category_urls': ['https://www.emag.ro/synthetic/c'],
                 'detail_refresh_seconds': 21600, 'event_detail_refresh_seconds': 180}]
}
OFFER = dict(url=URL, name='Synthetic device', seller='Synthetic seller', price=2000,
             currency='RON', stock='InStock', condition='NewCondition')


class WebDataTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.db.row_factory = sqlite3.Row
        history.initialize(self.db)
        detail_schedule.initialize(self.db)
        listing_state.initialize(self.db)

    def tearDown(self):
        self.db.close()

    def record(self, **changes):
        history.record(self.db, [{**OFFER, **changes}], observed='2026-10-28T11:00:00+00:00')

    def test_baseline_separates_seller_currency_condition_and_source(self):
        self.record(price=2200)
        self.record(price=1000, seller='Other synthetic seller')
        self.record(price=10, currency='EUR')
        self.record(price=300, condition='UsedCondition')
        history.record(self.db, [dict(OFFER, price=100)], source='listing', observed='2026-10-28T11:30:00+00:00')
        history.record(self.db, [OFFER], observed=NOW.isoformat())
        result = catalog(self.db, CONFIG, NOW)['products'][0]
        self.assertEqual(result['baseline'], 2200)
        self.assertEqual(result['drop_percent'], 9.09)
        self.assertNotIn('signature', result)

    def test_verified_classification_expires_and_changed_listing_invalidates_it(self):
        card = dict(url=URL, name=OFFER['name'], listed_price_ron=2000.0)
        context = dict(filters={}, defaults=CONFIG['defaults'], max_price_ron=None)
        policy = detail_schedule.DetailSchedule(self.db, 'synthetic', refresh_seconds=21600,
                    unreadable_retry_seconds=21600, clock=lambda: NOW.timestamp(), context=context)
        history.record(self.db, [dict(OFFER, seller=None, stock=None, condition=None)], source='listing', observed=NOW.isoformat())
        policy.readable(card, matches=True)
        self.assertEqual(catalog(self.db, CONFIG, NOW)['products'][0]['verified_watches'], ['synthetic'])
        later = datetime(2026, 10, 28, 19, tzinfo=timezone.utc)
        self.assertEqual(catalog(self.db, CONFIG, later)['products'][0]['verified_watches'], [])
        history.record(self.db, [dict(OFFER, price=1900, seller=None, stock=None, condition=None)], source='listing', observed='2026-10-28T12:01:00+00:00')
        self.assertEqual(catalog(self.db, CONFIG, NOW)['products'][0]['verified_watches'], [])

    def test_eligibility_context_change_and_event_day_refresh_invalidate_cache(self):
        card = dict(url=URL, name=OFFER['name'], listed_price_ron=2000.0)
        event = datetime(2026, 11, 6, 0, 10, tzinfo=timezone.utc)
        history.record(self.db, [OFFER], source='listing', observed=event.isoformat())
        policy = detail_schedule.DetailSchedule(self.db, 'synthetic', refresh_seconds=21600,
            unreadable_retry_seconds=21600, clock=lambda: event.timestamp()-300,
            context=dict(filters={}, defaults=CONFIG['defaults'], max_price_ron=None))
        policy.readable(card, matches=True)
        self.assertEqual(catalog(self.db, CONFIG, event)['products'][0]['verified_watches'], [])
        changed = json.loads(json.dumps(CONFIG))
        changed['defaults']['max_price_ron'] = 1000
        self.assertEqual(catalog(self.db, changed, NOW)['products'][0]['verified_watches'], [])

    def test_read_only_connection_and_apis_preserve_database_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'synthetic.sqlite3'
            disk = sqlite3.connect(path)
            history.initialize(disk)
            history.record(disk, [OFFER])
            disk.close()
            before = hashlib.sha256(path.read_bytes()).digest()
            with closing(connect(path)) as db:
                catalog(db, CONFIG, NOW)
                self.assertEqual(len(web_history(db, 'SYNTHETIC')['observations']), 1)
                with self.assertRaises(sqlite3.OperationalError):
                    db.execute('DELETE FROM price_history')
            self.assertEqual(hashlib.sha256(path.read_bytes()).digest(), before)
            missing = Path(directory) / 'missing.sqlite3'
            with self.assertRaises(sqlite3.OperationalError):
                connect(missing)
            self.assertFalse(missing.exists())

    def test_empty_database_and_unknown_history(self):
        self.assertEqual(catalog(self.db, CONFIG, NOW)['products'], [])
        self.assertEqual(web_history(self.db, "' OR 1=1 --")['observations'], [])

    def test_unavailable_health_stays_unknown_and_filters_private_fields(self):
        report = dict(watch='synthetic', category_url=CONFIG['watches'][0]['category_urls'][0],
                      finished_utc=NOW.isoformat(), unique_products_discovered=5,
                      error='Synthetic private diagnostic', last_requested_url='https://example.invalid/private')
        with patch('emag_monitor.statistics.unit_active', side_effect=ValueError), \
             patch('emag_monitor.statistics.browser_mode', side_effect=OSError), \
             patch('emag_monitor.statistics.journal_reports', return_value=[report]):
            result = health(CONFIG, 'synthetic.json', NOW)
        self.assertIsNone(result['services']['connection'])
        self.assertEqual(result['browser'], 'unknown')
        self.assertNotIn('error', result['categories'][0])
        self.assertNotIn('last_requested_url', result['categories'][0])
        self.assertNotIn('filter_matches', result['categories'][0])


class WebHTTPTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name) / 'synthetic.sqlite3'
        with closing(sqlite3.connect(self.path)) as db:
            history.initialize(db)
            history.record(db, [OFFER])
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.database, self.server.config = self.path, CONFIG
        self.server.handoff_path = 'synthetic.json'
        self.server.unit_status_path = ''
        self.server.access = Access(Path(self.directory.name) / 'access.sqlite3')
        self.server.admin_token = 'synthetic-admin-secret-with-enough-characters'
        self.server.build_version = build_version()
        self.device_id, token = self.server.access.redeem(self.server.access.create_invite('Synthetic device'))
        self.cookie = f'{COOKIE}={token}'
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.directory.cleanup()

    def get(self, path, headers=None):
        headers = {'Cookie': self.cookie, **(headers or {})}
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=5)
        conn.request('GET', path, headers=headers or {})
        response = conn.getresponse()
        result = response.status, dict(response.getheaders()), response.read()
        conn.close()
        return result

    def test_only_app_assets_and_whitelisted_data_are_exposed(self):
        for path in ('/', '/app.js', '/style.css', '/sw.js', '/manifest.webmanifest', '/icons/192.png', '/icons/512.png'):
            self.assertEqual(self.get(path)[0], 200)
        for path in ('/watchlist.json', '/README.md', '/emag_monitor/web.py', '/../watchlist.json', '/api/unknown'):
            self.assertEqual(self.get(path)[0], 404)
        status, headers, body = self.get('/api/catalog')
        self.assertEqual(status, 200)
        self.assertEqual(headers['Cache-Control'], 'no-store')
        self.assertEqual(json.loads(body)['products'][0]['product_id'], 'SYNTHETIC')
        self.assertNotIn('deployment', body.decode())

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=5)
        data = json.dumps(body) if body is not None else None
        conn.request(method, path, body=data, headers={'Content-Type': 'application/json', **(headers or {})})
        response = conn.getresponse()
        result = response.status, dict(response.getheaders()), response.read()
        conn.close()
        return result

    def configure_categories(self):
        config = json.loads(json.dumps(CONFIG))
        config['monitoring']['category_overrides_file'] = str(Path(self.directory.name) / 'categories.json')
        self.server.config_path = Path(self.directory.name) / 'config.json'
        self.server.config_path.write_text(json.dumps(config))
        self.server.categories = CategoryStore(self.server.config_path)
        return config

    def category_write(self, method, path, changes=None, revision=None, headers=None):
        revision = revision or self.server.categories.read()['revision']
        return self.request(method, path, {'revision': revision, **(changes or {})},
                            {'Cookie': self.cookie, 'X-Price-Watch': '1', **(headers or {})})

    def test_categories_edit_pause_remove_and_collector_reload_preserve_history(self):
        self.configure_categories()
        before = self.path.read_bytes()
        self.assertEqual(self.get('/api/categories')[0], 200)
        self.assertEqual(self.category_write('POST', '/api/categories/synthetic', {'label': 'Renamed', 'max_price_ron': 1500})[0], 200)
        self.assertEqual(load_config(self.server.config_path)['watches'][0]['max_price_ron'], 1500)
        status, _, body = self.get('/api/catalog')
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)['watches'][0]['label'], 'Renamed')
        self.assertEqual(self.category_write('POST', '/api/categories/synthetic', {'enabled': False})[0], 200)
        self.assertFalse(json.loads(self.get('/api/catalog')[2])['watches'][0]['enabled'])
        self.assertEqual(self.category_write('DELETE', '/api/categories/synthetic')[0], 200)
        catalog_data = json.loads(self.get('/api/catalog')[2])
        self.assertEqual(len(catalog_data['products']), 1)
        self.assertEqual(catalog_data['watches'], [])
        self.assertEqual(self.path.read_bytes(), before)

    def test_category_mutations_require_device_access_and_csrf_header(self):
        self.configure_categories()
        revision = self.server.categories.read()['revision']
        self.assertEqual(self.get('/api/categories', {'Cookie': ''})[0], 401)
        for method in ('POST', 'DELETE'):
            self.assertEqual(self.category_write(method, '/api/categories/synthetic', headers={'Cookie': ''})[0], 401)
            self.assertEqual(self.category_write(method, '/api/categories/synthetic', headers={'X-Price-Watch': ''})[0], 403)
            self.assertEqual(self.category_write(method, '/api/categories/synthetic', headers={'Origin': 'https://example.invalid'})[0], 403)
        self.server.access.change('devices', self.device_id, 'revoke', True)
        self.assertEqual(self.category_write('POST', '/api/categories/synthetic', {'enabled': False}, revision)[0], 401)

    def test_category_api_rejects_unsafe_urls_and_stale_edits(self):
        self.configure_categories()
        revision = self.server.categories.read()['revision']
        status, _, body = self.category_write('POST', '/api/categories', {'label': 'Synthetic category', 'category_urls': ['https://example.invalid/private/c']})
        self.assertEqual(status, 400)
        self.assertNotIn('example.invalid', body.decode())
        self.assertEqual(self.category_write('POST', '/api/categories/synthetic', {'enabled': False})[0], 200)
        self.assertEqual(self.category_write('POST', '/api/categories/synthetic', {'enabled': True}, revision)[0], 409)
        status, _, body = self.category_write('POST', '/api/categories', {'label': 'New synthetic category', 'category_urls': ['https://www.emag.ro/synthetic-other/c'], 'max_price_ron': None})
        self.assertEqual(status, 201)
        self.assertEqual(len(json.loads(body)['categories']), 2)
        self.assertNotIn('category_overrides_file', body.decode())
        self.assertNotIn('defaults', body.decode())

    def test_authentication_is_required_and_admin_headers_are_not_device_access(self):
        self.assertEqual(self.get('/api/catalog', {'Cookie': ''})[0], 401)
        self.assertEqual(self.get('/api/history', {'Cookie': ''})[0], 401)
        self.assertEqual(self.get('/api/health', {'Cookie': ''})[0], 401)
        self.assertEqual(self.get('/api/admin/devices')[0], 404)
        self.assertEqual(self.get('/api/admin/devices', {'X-Admin': '1'})[0], 404)
        status, _, body = self.get('/api/admin/devices', {'X-Admin-Token': self.server.admin_token})
        self.assertEqual(status, 200)
        self.assertNotIn('token_hash', body.decode())
        self.assertEqual(self.get('/api/catalog', {'Cookie': '', 'X-Admin-Token': self.server.admin_token})[0], 401)

    def test_console_create_redeem_rotate_revoke_rename_and_delete(self):
        admin = {'X-Admin-Token': self.server.admin_token}
        status, _, body = self.request('POST', '/api/admin/invites', {'label': 'Synthetic second device'}, admin)
        self.assertEqual(status, 201)
        code = json.loads(body)['code']
        status, headers, body = self.request('POST', '/api/invites/redeem', {'code': code})
        self.assertEqual(status, 200)
        cookie = headers['Set-Cookie'].split(';')[0]
        self.assertIn('Secure', headers['Set-Cookie'])
        self.assertIn('HttpOnly', headers['Set-Cookie'])
        ident = json.loads(body)['device_id']
        self.assertEqual(self.get('/api/catalog', {'Cookie': cookie})[0], 200)
        _, second_headers, _ = self.request('POST', '/api/invites/redeem', {'code': code})
        self.assertEqual(self.get('/api/catalog', {'Cookie': cookie})[0], 401)
        cookie = second_headers['Set-Cookie'].split(';')[0]
        self.assertEqual(self.request('POST', f'/api/admin/devices/{ident}/label', {'label': 'Renamed synthetic'}, admin)[0], 200)
        self.assertEqual(self.request('POST', f'/api/admin/devices/{ident}/revoke', {'revoked': True}, admin)[0], 200)
        self.assertEqual(self.get('/api/catalog', {'Cookie': cookie})[0], 401)
        self.assertEqual(self.request('POST', '/api/invites/redeem', {'code': code})[0], 400)
        self.assertEqual(self.request('DELETE', f'/api/admin/devices/{ident}', headers=admin)[0], 200)
        self.assertEqual(self.request('POST', '/api/invites/redeem', {'code': code})[0], 400)
        self.assertEqual(self.request('POST', '/api/invites/redeem', {'code': code})[0], 400)
        self.assertEqual(self.request('POST', '/api/invites/redeem', {'code': code})[0], 429)

    def test_pwa_kit_version_and_escape_hatch(self):
        _, _, body = self.get('/sw.js')
        self.assertNotIn(b'__BUILD_VERSION__', body)
        self.assertIn(self.server.build_version.encode(), body)
        self.assertIn(b'announceUpdate()', body)
        status, headers, body = self.get('/bust')
        self.assertEqual(status, 200)
        self.assertEqual(headers['Clear-Site-Data'], '"cache"')
        self.assertEqual(headers['Cache-Control'], 'no-store')
        self.assertNotIn(b'<script>', body)
        self.assertEqual(self.get('/pwa-update.js')[0], 200)

    def test_origin_check_and_console_revoke_without_a_json_body(self):
        self.assertEqual(self.request('POST', '/api/invites/redeem', {'code': 'synthetic'}, {'Origin': 'https://example.invalid'})[0], 403)
        access = self.server.access
        code = access.create_invite('Synthetic pending')
        ident = next(i['id'] for i in access.invites('') if i['code'] == code)
        self.assertEqual(self.request('POST', f'/api/admin/invites/{ident}/revoke', headers={'X-Admin-Token': self.server.admin_token})[0], 200)
        self.assertEqual(self.request('POST', '/api/invites/redeem', {'code': code})[0], 400)

    def test_public_url_learning_rejects_untrusted_hostnames(self):
        self.server.public_hostname = 'dashboard.example.invalid'
        self.get('/', {'X-Forwarded-Host': 'attacker.example.invalid', 'X-Forwarded-Proto': 'https'})
        self.assertEqual(self.server.access.public_url(), '')
        self.get('/', {'X-Forwarded-Host': 'dashboard.example.invalid:8448', 'X-Forwarded-Proto': 'https'})
        self.assertEqual(self.server.access.public_url(), 'https://dashboard.example.invalid:8448')

    def test_dns_rebinding_and_cross_site_requests_are_rejected(self):
        self.assertEqual(self.get('/api/catalog', {'Host': 'example.invalid'})[0], 403)
        self.assertEqual(self.get('/api/catalog', {'Sec-Fetch-Site': 'cross-site'})[0], 403)
        self.assertEqual(self.get('/', {'Sec-Fetch-Site': 'cross-site', 'Sec-Fetch-Mode': 'navigate'})[0], 200)
        self.server.allowed_hosts = {'dashboard.example.invalid'}
        self.assertEqual(self.get('/api/catalog', {'Host': 'dashboard.example.invalid'})[0], 200)

    def test_missing_database_returns_safe_retryable_error(self):
        self.server.database = Path(self.directory.name) / 'absent.sqlite3'
        status, _, body = self.get('/api/catalog')
        self.assertEqual(status, 503)
        self.assertNotIn(self.directory.name, body.decode())


if __name__ == '__main__':
    unittest.main()
