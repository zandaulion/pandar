"""Synthetic examples only: no live catalog or private notification data."""
import copy
import io
import json
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError

from emag_monitor.__main__ import AccessFailure, check_access, database, evaluate, http_fetch, notify, scan

ROOT = Path(__file__).resolve().parents[1]


class Regressions(unittest.TestCase):
    def setUp(self):
        self.config = json.loads((ROOT / 'watchlist.example.json').read_text())
        for watch in self.config['watches']:
            watch['enabled'] = True
            watch.pop('category_urls', None)
        self.offer = dict(name='', price=3000, currency='RON', url='https://www.emag.ro/synthetic/pd/TEST/',
                          seller='Synthetic seller', brand='', stock='InStock', condition='NewCondition', specs='')

    def reason(self, watch_id, name, **fields):
        offer = {**self.offer, 'name': name, **fields}
        watch = next(w for w in self.config['watches'] if w['id'] == watch_id)
        return evaluate(offer, watch, self.config)

    def test_phone_models_and_styles(self):
        for watch, title in [('s25-ultra', 'Telefon Samsung Galaxy S25 Ultra'),
                             ('s26-ultra', 'Smartphone Samsung Galaxy S26 Ultra'),
                             ('foldable-phones', 'Telefon Samsung Galaxy Z Fold7'),
                             ('foldable-phones', 'Telefon Samsung Galaxy Z Flip 7'),
                             ('foldable-phones', 'Telefon Motorola Razr 60'),
                             ('foldable-phones', 'Telefon Honor Magic V3'),
                             ('foldable-phones', 'Telefon Google Pixel 9 Pro Fold')]:
            with self.subTest(title=title):
                self.assertIsNone(self.reason(watch, title))
        for title in ['Telefon Samsung Galaxy S25', 'Telefon Samsung Galaxy S25 UltraCase',
                      'Husa telefon Samsung Galaxy S25 Ultra']:
            self.assertIsNotNone(self.reason('s25-ultra', title))
        self.assertIsNotNone(self.reason('foldable-phones', 'Telefon cu suport pliabil'))
        watch = self.config['watches'][3]
        watch['filters']['fold_styles'] = ['book']
        self.assertIsNotNone(self.reason('foldable-phones', 'Telefon Motorola Razr 60'))

    def test_hinged_feature_phones_are_not_foldable_smartphones(self):
        for name in ['Telefon mobil HMD 2660 Flip 4G', 'Telefon Nokia 2660 Flip', 'Telefon mobil Motorola Razr V3', 'Telefon pliabil generic Flip']:
            with self.subTest(name=name):
                self.assertIsNotNone(self.reason('foldable-phones', name))
        self.assertIsNone(self.reason('foldable-phones', 'Telefon Oppo Find N3 Flip'))
        self.config['watches'][3]['filters']['fold_styles']=['book']
        self.assertIsNotNone(self.reason('foldable-phones', 'Telefon Oppo Find N3 Flip'))
        self.assertIsNone(self.reason('foldable-phones', 'Telefon OnePlus Open'))

    def test_mini_pc_installed_capacity(self):
        for title, specs, allowed in [
            ('Mini PC 32GB RAM', '', True),
            ('Mini PC AMD Ryzen 5 pana la 4.3GHz, 32GB RAM, 512GB SSD', '', True),
            ('Mini PC supports up to 64GB RAM', '', False),
            ('Mini PC 64GB RAM maximum', '', False),
            ('Mini PC 32GB RAM', 'Suporta pana la 4 monitoare', True),
            ('Mini PC RAM 64 GB', '', True),
            ('Mini PC', 'Memorie RAM 32 GB', True),
            ('Mini PC 16GB RAM', '', False),
            ('Mini PC barebones 64GB RAM', '', False),
            ('Mini PC', 'Suporta memorie RAM 64 GB', False),
            ('Mini PC supports 64GB RAM', 'Installed RAM: 8 GB', False),
            ('Mini PC supports 64GB RAM', 'Installed RAM: 32 GB', True),
            ('Laptop 64GB RAM', '', False),
        ]:
            with self.subTest(title=title, specs=specs):
                self.assertEqual(self.reason('mini-home-server', title, specs=specs) is None, allowed)

    def test_structured_installed_ram_is_independent_of_other_supported_features(self):
        from emag_monitor.__main__ import parse
        product={'@type':'Product','name':'Mini PC Synthetic',
                 'additionalProperty':[{'name':'Memorie RAM','value':'32 GB'},{'name':'Display','value':'Suporta pana la 4 monitoare'}],
                 'offers':{'price':2000,'priceCurrency':'RON','availability':'https://schema.org/InStock','itemCondition':'https://schema.org/NewCondition'}}
        html='<script type="application/ld+json">'+json.dumps(product)+'</script>'
        offer=parse(html,'https://www.emag.ro/synthetic/pd/TEST/')[0][0]
        watch=next(w for w in self.config['watches'] if w['id']=='mini-home-server')
        self.assertEqual(offer['installed_ram_gb'],32)
        self.assertIsNone(evaluate(offer,watch,self.config))
        product['additionalProperty'][0]['value']='suporta pana la 64 GB'
        html='<script type="application/ld+json">'+json.dumps(product)+'</script>'
        offer=parse(html,'https://www.emag.ro/synthetic/pd/TEST/')[0][0]
        self.assertIsNone(offer['installed_ram_gb'])
        self.assertIsNotNone(evaluate(offer,watch,self.config))

    def test_category_budget_override_and_new_condition(self):
        self.assertIsNone(self.reason('dyson-other', 'Aspirator Dyson V15'))
        self.assertIsNotNone(self.reason('dyson-other', 'Aspirator Dyson Gen5'))
        self.assertIsNotNone(self.reason('s26-ultra', 'Telefon Samsung Galaxy S26 Ultra', price=5001))
        next(w for w in self.config['watches'] if w['id']=='s26-ultra')['max_price_ron'] = 6000
        self.assertIsNone(self.reason('s26-ultra', 'Telefon Samsung Galaxy S26 Ultra', price=5500))
        self.assertIsNotNone(self.reason('s26-ultra', 'Telefon Samsung Galaxy S26 Ultra', condition='UsedCondition'))

    def test_challenge_classification_even_with_status_200(self):
        for status in [200, 511]:
            with self.assertRaisesRegex(AccessFailure, 'CAPTCHA'):
                check_access('<title>eMAG Captcha</title><script src="captcha-sdk.awswaf.com">', status, 'http')
        with self.assertRaisesRegex(AccessFailure, 'HTTP 410'):
            check_access('<html></html>', 410, 'browser')

    def test_http_error_body_is_classified_without_leaking(self):
        error = HTTPError('https://www.emag.ro/', 511, 'blocked', {}, io.BytesIO(b'<title>eMAG Captcha</title> SECRET'))
        with patch('emag_monitor.__main__.urlopen', side_effect=error):
            with self.assertRaises(AccessFailure) as result:
                http_fetch('https://www.emag.ro/')
        self.assertNotIn('SECRET', str(result.exception))

    def test_access_block_stops_remaining_watches(self):
        args = SimpleNamespace(watch_id=None, html=None, limit=3, notify=False, backend='http')
        with closing(database(':memory:')) as db, patch('emag_monitor.__main__.fetch', side_effect=AccessFailure('HTTP 511')) as fetch, patch('sys.stderr', new=io.StringIO()):
            self.assertEqual(scan(self.config, db, args), 1)
            self.assertEqual(fetch.call_count, 1)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM observations').fetchone()[0], 0)

    def test_discovery_prioritizes_full_model_and_avoids_accessory_urls(self):
        from emag_monitor.__main__ import rank_discovered_links
        plain = 'https://www.emag.ro/telefon-samsung-galaxy-s25/pd/PLAIN/'
        ultra = 'https://www.emag.ro/telefon-samsung-galaxy-s25-ultra/pd/ULTRA/'
        cover = 'https://www.emag.ro/husa-samsung-galaxy-s25-ultra/pd/COVER/'
        watch = next(w for w in self.config['watches'] if w['id'] == 's25-ultra')
        self.assertEqual(rank_discovered_links([plain,cover,ultra],watch),[ultra,plain,cover])

    def test_discovery_prefers_mini_pcs_and_folding_smartphone_families(self):
        from emag_monitor.__main__ import rank_discovered_links
        mini='https://www.emag.ro/mini-pc-synthetic-32gb-ram/pd/MINI/'
        aio='https://www.emag.ro/all-in-one-pc-synthetic-32gb-ram/pd/AIO/'
        bare='https://www.emag.ro/mini-pc-barebones/pd/BARE/'
        watch=next(w for w in self.config['watches'] if w['id']=='mini-home-server')
        self.assertEqual(rank_discovered_links([aio,bare,mini],watch),[mini,aio,bare])
        feature='https://www.emag.ro/telefon-hmd-2660-flip/pd/FEATURE/'
        fold='https://www.emag.ro/telefon-samsung-galaxy-z-fold7/pd/FOLD/'
        watch=next(w for w in self.config['watches'] if w['id']=='foldable-phones')
        self.assertEqual(rank_discovered_links([feature,fold],watch),[fold,feature])

    def test_searches_all_terms_with_bounded_product_visits(self):
        self.config['watches'] = [copy.deepcopy(self.config['watches'][3])]
        args = SimpleNamespace(watch_id=None, html=None, limit=3, notify=False, backend='http')
        links = ['https://www.emag.ro/synthetic/pd/TEST/']
        offer = {**self.offer, 'name': 'Telefon Samsung Galaxy Z Fold7'}
        with closing(database(':memory:')) as db, patch('emag_monitor.__main__.fetch', return_value='synthetic') as fetch, patch('emag_monitor.__main__.parse', return_value=([offer], links)), patch('emag_monitor.__main__.time.sleep'), patch('builtins.print'):
            self.assertEqual(scan(self.config, db, args), 0)
            self.assertEqual(fetch.call_count, len(self.config['watches'][0]['search_terms']) + 1)

    def test_ntfy_requires_message_receipt_and_uses_bearer(self):
        env = {'EMAG_NTFY_TOPIC': 'synthetic-test', 'EMAG_NTFY_TOKEN': 'synthetic-token', 'EMAG_NTFY_SERVER': 'https://ntfy.example.test'}
        for receipt, success in [({'event':'message', 'topic':'synthetic-test', 'id':'synthetic-id'}, True), ({'healthy':True}, False)]:
            response = io.BytesIO(json.dumps(receipt).encode())
            response.status = 200
            with patch.dict('os.environ', env), patch('emag_monitor.__main__.urlopen', return_value=response) as request:
                if success:
                    self.assertEqual(notify(self.config, 'Synthetic test', 'Synthetic body'), 'synthetic-id')
                    self.assertEqual(request.call_args.args[0].get_header('Authorization'), 'Bearer synthetic-token')
                    self.assertEqual(request.call_args.args[0].get_header('User-agent'), 'pandar/0.1')
                    self.assertEqual(request.call_args.args[0].get_header('Accept'), 'application/json')
                else:
                    with self.assertRaises(ValueError):
                        notify(self.config, 'Synthetic test', 'Synthetic body')
        # Public topics need no token: the request carries no Authorization header.
        response = io.BytesIO(json.dumps({'event':'message', 'topic':'synthetic-test', 'id':'public-id'}).encode())
        response.status = 200
        with patch.dict('os.environ', {**env, 'EMAG_NTFY_TOKEN': ''}), patch('emag_monitor.__main__.urlopen', return_value=response) as request:
            self.assertEqual(notify(self.config, 'Synthetic test', 'Synthetic body'), 'public-id')
            self.assertIsNone(request.call_args.args[0].get_header('Authorization'))
