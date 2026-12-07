"""Hiding products from Explore: per product, shared through the server, display only."""
import json
from pathlib import Path

import test_web
from emag_monitor import hidden


class HiddenTests(test_web.WebHTTPTests):
    def setUp(self):
        super().setUp()
        config = json.loads(json.dumps(test_web.CONFIG))
        self.file = Path(self.directory.name) / 'hidden.json'
        config['monitoring']['hidden_products_file'] = str(self.file)
        self.server.config_path = Path(self.directory.name) / 'config.json'
        self.server.config_path.write_text(json.dumps(config))

    def hide(self, product_id, value, headers=None):
        return self.request('POST', '/api/hidden', {'product_id': product_id, 'hidden': value, 'name': 'Synthetic device'},
                            {'Cookie': self.cookie, 'X-Price-Watch': '1', **(headers or {})})

    def test_hide_and_show_round_trip_through_the_catalog(self):
        status, _, body = self.hide('SYNTHETIC', True)
        self.assertEqual((status, json.loads(body)['hidden']), (200, ['SYNTHETIC']))
        self.assertEqual(json.loads(self.get('/api/catalog')[2])['hidden'], ['SYNTHETIC'])
        self.assertEqual(self.file.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(self.file.read_text())['products']['SYNTHETIC']['name'], 'Synthetic device')
        # Hiding is display only: the product is still in the catalog for the app to filter.
        self.assertEqual(json.loads(self.get('/api/catalog')[2])['products'][0]['product_id'], 'SYNTHETIC')
        self.assertEqual(json.loads(self.hide('SYNTHETIC', False)[2])['hidden'], [])

    def test_requires_a_device_the_app_header_and_valid_input(self):
        self.assertEqual(self.request('POST', '/api/hidden', {'product_id': 'X', 'hidden': True}, {'X-Price-Watch': '1'})[0], 401)
        self.assertEqual(self.hide('SYNTHETIC', True, {'X-Price-Watch': ''})[0], 403)
        self.assertEqual(self.hide('SYNTHETIC', True, {'Origin': 'https://attacker.example'})[0], 403)
        for product_id, value in [('', True), ('X\n', True), ('SYNTHETIC', 'yes')]:
            with self.subTest(product_id=product_id, value=value):
                self.assertEqual(self.hide(product_id, value)[0], 400)
        self.assertFalse(self.file.exists())

    def test_missing_file_means_nothing_hidden(self):
        self.assertEqual(hidden.read({'monitoring': {'hidden_products_file': str(self.file)}}), {})
        self.assertEqual(json.loads(self.get('/api/catalog')[2])['hidden'], [])
