"""The demo builds only synthetic data and the invite flag prints a usable code."""
import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from emag_monitor import autobuy, web
from emag_monitor.demo import build
from emag_monitor.web_access import Access


class DemoTests(unittest.TestCase):
    def test_demo_has_history_categories_and_buy_targets(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = build(tmp)
            config = json.loads(paths['config'].read_text())
            with closing(sqlite3.connect(paths['database'])) as db:
                db.row_factory = sqlite3.Row
                payload = web.catalog(db, config)
            self.assertEqual(len(payload['products']), 6)
            self.assertTrue(all(p['watches'] for p in payload['products']))
            self.assertTrue(all(p['url'].startswith('https://www.emag.ro/example-product/pd/DEMO') for p in payload['products']))
            targets = autobuy.load_targets(config, include_paused=True)
            self.assertEqual(len(targets), 4)
            self.assertEqual(Path(config['buy']['targets_file']).parent, Path(tmp))
            self.assertEqual(Path(config['monitoring']['hidden_products_file']).parent, Path(tmp))

    def test_invite_flag_prints_a_code_that_redeems(self):
        with tempfile.TemporaryDirectory() as tmp:
            database = Path(tmp) / 'access.sqlite3'
            output = io.StringIO()
            with patch('sys.argv', ['pandar-web', '--invite', 'Laptop', '--access-database', str(database)]), redirect_stdout(output):
                web.main()
            code = output.getvalue().split(': ')[1].split()[0]
            ident, token = Access(database).redeem(code)
            self.assertTrue(ident and token)
