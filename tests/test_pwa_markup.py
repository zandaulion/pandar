"""Static guards for the dashboard markup."""
import re
import unittest
from pathlib import Path

PWA = Path(__file__).resolve().parents[1] / 'pwa'


class MarkupTests(unittest.TestCase):
    def test_only_tab_bar_buttons_carry_data_tab(self):
        # A data-tab anywhere else turns that element into a tab switch: every click inside it reset the list,
        # which broke "Show more products".
        html = (PWA / 'index.html').read_text()
        tags = re.findall(r'<(\w+)[^>]*\bdata-tab=', html)
        self.assertTrue(tags)
        self.assertEqual(set(tags), {'button'})
        nav = re.search(r'<nav class="tabs".*?</nav>', html, re.S)[0]
        self.assertEqual(len(re.findall(r'\bdata-tab=', nav)), len(tags))
        self.assertNotIn("querySelectorAll('[data-tab]')", (PWA / 'app.js').read_text())

    def test_element_ids_are_unique(self):
        ids = re.findall(r'\bid="([^"]+)"', (PWA / 'index.html').read_text())
        self.assertEqual(len(ids), len(set(ids)), sorted({i for i in ids if ids.count(i) > 1}))
