"""Private category settings, preserved rules, and collector configuration reads."""
import copy
import json
import tempfile
import unittest
from pathlib import Path

from emag_monitor.configuration import CategoryStore, CategoryError, CategoryConflict, category_url, load_config


CONFIG = {
    'timezone': 'Europe/Bucharest', 'monitoring': {'enabled': True, 'schedule': 'hourly', 'event_date': '2026-11-06'},
    'defaults': {'condition': 'new', 'max_price_ron': 5000},
    'watches': [{'id': 'synthetic', 'label': 'Synthetic mini PCs', 'enabled': True,
                 'filters': {'product_type': 'computer', 'minimum_installed_ram_gb': 32, 'allow_barebones': False},
                 'preferred_model_families': ['Synthetic'],
                 'category_urls': ['https://www.emag.ro/synthetic/c'], 'max_price_ron': 3000,
                 'max_category_pages': 10, 'detail_refresh_seconds': 21600},
                {'id': 'legacy', 'label': 'Synthetic legacy', 'enabled': False, 'filters': {}, 'search_terms': ['synthetic']}]
}


class ConfigurationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'base.json'
        self.overrides = Path(self.tmp.name) / 'private/categories.json'
        self.base = copy.deepcopy(CONFIG)
        self.base['monitoring']['category_overrides_file'] = str(self.overrides)
        self.path.write_text(json.dumps(self.base))
        self.store = CategoryStore(self.path)

    def change(self, ident, changes, **kwargs):
        return self.store.change(ident, changes, self.store.read()['revision'], **kwargs)

    def test_edit_preserves_internal_rules_ids_and_readonly_base(self):
        before = self.path.read_bytes()
        result = self.change('synthetic', {'label': 'Renamed category', 'max_price_ron': 2500})
        self.assertEqual(result['categories'][0]['label'], 'Renamed category')
        merged = load_config(self.path)
        self.assertEqual(merged['watches'][0]['filters']['minimum_installed_ram_gb'], 32)
        self.assertEqual(merged['watches'][0]['preferred_model_families'], ['Synthetic'])
        self.assertEqual(merged['watches'][0]['id'], 'synthetic')
        self.assertEqual(merged['defaults'], self.base['defaults'])
        self.assertEqual(merged['watches'][1], self.base['watches'][1])
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.overrides.stat().st_mode & 0o777, 0o600)

    def test_add_pause_resume_remove_and_reload_without_losing_existing_watches(self):
        result = self.change(None, {'label': 'Synthetic coffee machines', 'category_urls': ['https://emag.ro/coffee/c?ref=tracking#top']})
        added = result['categories'][1]
        self.assertTrue(added['enabled'])
        self.assertEqual(added['category_urls'], ['https://www.emag.ro/coffee/c'])
        self.assertEqual(self.change(added['id'], {'enabled': False})['categories'][1]['enabled'], False)
        self.assertEqual(self.change(added['id'], {'enabled': True})['categories'][1]['enabled'], True)
        self.change('synthetic', {}, delete=True)
        self.assertEqual([w['id'] for w in load_config(self.path)['watches']], ['legacy', added['id']])
        self.assertEqual(len(CategoryStore(self.path).read()['categories']), 1)

    def test_stale_device_cannot_overwrite_an_edit_or_resurrect_removed_category(self):
        revision = self.store.read()['revision']
        self.change('synthetic', {'enabled': False})
        with self.assertRaises(CategoryConflict):
            self.store.change('synthetic', {'enabled': True}, revision)
        revision = self.store.read()['revision']
        self.change('synthetic', {}, delete=True)
        with self.assertRaises(CategoryConflict):
            self.store.change('synthetic', {'label': 'Stale'}, revision)

    def test_noncategory_watch_and_internal_settings_cannot_be_changed(self):
        for ident, changes in [('legacy', {'enabled': True}), ('synthetic', {'id': 'other'}),
                               ('synthetic', {'request_delay_seconds': 0}), ('synthetic', {'filters': {}})]:
            with self.subTest(changes=changes), self.assertRaises(CategoryError):
                self.change(ident, changes)
        self.assertFalse(self.overrides.exists())

    def test_only_https_emag_category_urls_are_accepted(self):
        for url in ['http://www.emag.ro/test/c', 'https://example.invalid/test/c',
                    'https://emag.ro.example.invalid/test/c', 'https://www.emag.ro:8117/test/c',
                    'https://user:secret@www.emag.ro/test/c', 'https://www.emag.ro/product/pd/SYNTHETIC/',
                    'https://www.emag.ro/search/synthetic', 'https://www.emag.ro/test/\\c', '', None]:
            with self.subTest(url=url), self.assertRaises(ValueError):
                category_url(url)
        self.assertEqual(category_url(' https://emag.ro/test/c/?ref=synthetic '), 'https://www.emag.ro/test/c')

    def test_invalid_budgets_types_and_flags_do_not_replace_saved_settings(self):
        self.change('synthetic', {'max_price_ron': 2000})
        before = self.overrides.read_bytes()
        invalid = [{'max_price_ron': price} for price in (-1, 0, True, '100', float('nan'), float('inf'))]
        invalid += [{'enabled': 'false'}, {'label': ''}, {'category_urls': []}, {'brand': 42},
                    {'minimum_installed_ram_gb': 32.5}, {'foldable': True},
                    {'product_type': 'vacuum_cleaner'}]
        for changes in invalid:
            with self.subTest(changes=changes), self.assertRaises(CategoryError):
                self.change('synthetic', changes)
            self.assertEqual(self.overrides.read_bytes(), before)

    def test_filter_changes_invalidate_detail_check_signatures(self):
        import sqlite3
        from emag_monitor.detail_schedule import DetailSchedule, initialize
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        initialize(db)
        def policy():
            config = load_config(self.path)
            watch = config['watches'][0]
            return DetailSchedule(db, 'synthetic', refresh_seconds=21600, unreadable_retry_seconds=21600,
                                  context={'filters': watch['filters'], 'defaults': config['defaults'], 'max_price_ron': watch['max_price_ron']})
        card = {'url': 'https://www.emag.ro/synthetic/pd/SYNTHETIC/', 'name': 'Synthetic', 'listed_price_ron': 2000}
        policy().readable(card, matches=True)
        self.assertIsNotNone(policy().decision(card)[0])
        self.change('synthetic', {'minimum_installed_ram_gb': 64})
        self.assertIsNone(policy().decision(card)[0])

    def test_invalid_runtime_settings_fail_closed(self):
        self.overrides.parent.mkdir()
        self.overrides.write_text('{broken')
        with self.assertRaises(ValueError):
            load_config(self.path)

    def test_existing_configs_without_overrides_remain_usable(self):
        self.path.write_text(json.dumps(CONFIG))
        self.assertEqual(load_config(self.path), CONFIG)
        with self.assertRaises(CategoryError):
            self.change('synthetic', {'enabled': False})
