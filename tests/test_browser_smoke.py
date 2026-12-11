"""Clicks through the demo in a real browser and fails on any page error.

Unit tests cannot see a missing JavaScript function or a click handler that undoes another; this can.
Skipped when Playwright's Chromium is not installed (CI installs it).
"""
import json
import os
import re
import socket
import subprocess
import sys
import time
import unittest
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

try:
    from playwright.sync_api import expect, sync_playwright
    with sync_playwright() as _pw:
        _pw.chromium.launch().close()
    BROWSER = True
except Exception:
    BROWSER = False


@unittest.skipUnless(BROWSER, 'Playwright Chromium is not installed')
class BrowserSmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with socket.socket() as s:
            s.bind(('127.0.0.1', 0))
            cls.port = s.getsockname()[1]
        env = {**os.environ, 'PRICE_WATCH_ADMIN_TOKEN': 'x' * 40}
        cls.server = subprocess.Popen([sys.executable, '-u', '-m', 'emag_monitor.web', '--demo', '--port', str(cls.port)],
                                      cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        output, deadline = '', time.time() + 30
        while 'Dashboard:' not in output and time.time() < deadline:
            output += cls.server.stdout.readline()
        code = re.search(r'invitation code (\S+)', output)[1]
        request = urllib.request.Request(f'http://127.0.0.1:{cls.port}/api/invites/redeem', data=json.dumps({'code': code}).encode(),
                                         headers={'Content-Type': 'application/json', 'Host': f'localhost:{cls.port}'})
        with urllib.request.urlopen(request) as response:
            cls.cookie = response.headers['Set-Cookie'].split(';')[0]

    @classmethod
    def tearDownClass(cls):
        cls.server.terminate()
        cls.server.wait(10)
        cls.server.stdout.close()

    def setUp(self):
        self.pw = sync_playwright().start()
        self.browser = self.pw.chromium.launch()
        self.page = self.browser.new_context(viewport={'width': 390, 'height': 844},
                                             extra_http_headers={'Cookie': self.cookie}).new_page()
        self.errors = []
        self.page.on('pageerror', lambda error: self.errors.append(str(error)))
        self.page.goto(f'http://localhost:{self.port}/', wait_until='networkidle')
        self.page.evaluate("document.getElementById('update-toast')?.remove()")

    def tearDown(self):
        self.browser.close()
        self.pw.stop()
        self.assertEqual(self.errors, [])

    def test_hide_and_undo(self):
        # Locator assertions: the app's content security policy forbids string evaluation (wait_for_function).
        cards = self.page.locator('#products article')
        before = cards.count()
        self.page.locator('[data-hide]').first.click()
        expect(cards).to_have_count(before - 1)
        expect(self.page.locator('#undo-toast')).to_be_visible()
        self.page.click('#undo-action')
        expect(cards).to_have_count(before)

    def test_autobuy_button_opens_a_prefilled_form(self):
        self.page.locator('[data-autobuy]').first.click()
        self.assertTrue(self.page.locator('#buy-dialog').evaluate('dialog => dialog.open'))
        self.assertIn('/pd/', self.page.input_value('#buy-url'))
        self.assertTrue(self.page.input_value('#buy-name'))

    def test_in_autobuy_filter_shows_only_auto_buy_products(self):
        cards = self.page.locator('#products article')
        everything = cards.count()
        self.page.check('#in-autobuy')
        expect(cards).to_have_count(2)  # the demo has two Auto-buy entries among its products
        self.assertLess(2, everything)
        self.assertEqual(self.page.locator('#products [data-autobuy]').all_inner_texts(), ['✓ Auto-buy'] * 2)

    def test_starred_products_from_the_retired_shortlist_are_offered_once(self):
        device = self.page.evaluate("localStorage.getItem('price-watch-device')")
        self.page.evaluate(f"localStorage.setItem('price-watch-shortlist:{device}', JSON.stringify(['DEMO01']))")
        self.page.reload(wait_until='networkidle')
        expect(self.page.locator('#shortlist-offer')).to_be_visible()
        self.page.click('#shortlist-add')
        expect(self.page.locator('#shortlist-offer')).to_be_hidden()
        self.page.click('.tabs [data-tab="buy"]')
        expect(self.page.locator('#buy-list article', has_text='Mini PC Nova')).to_contain_text('Wishlist')
        self.page.reload(wait_until='networkidle')
        expect(self.page.locator('#shortlist-offer')).to_be_hidden()

    def test_buy_on_a_wishlist_card_opens_the_form_and_changes_nothing_until_saved(self):
        self.page.click('.tabs [data-tab="buy"]')
        card = self.page.locator('#buy-list article', has_text='air fryer')
        expect(card.locator('.badge')).to_have_text('Wishlist')
        card.locator('[data-buy-toggle]').click()
        expect(self.page.locator('#buy-title')).to_have_text('Start buying')
        self.assertEqual(self.page.input_value('#buy-run'), '60')
        self.assertTrue(self.page.locator('#buy-mode-field').is_visible())
        self.page.click('#cancel-buy')
        expect(card.locator('.badge')).to_have_text('Wishlist')
        card.locator('[data-buy-toggle]').click()
        self.page.click('#save-buy')
        expect(self.page.locator('#buy-list article', has_text='air fryer').locator('.badge')).to_have_text('Buying · passive')

    def test_tabs_switch_and_a_click_inside_does_not_switch_back(self):
        for tab, view in (('buy', '#buy-view'), ('health', '#health-view'), ('categories', '#categories-view'), ('browse', '#browse-view')):
            self.page.click(f'.tabs [data-tab="{tab}"]')
            self.assertTrue(self.page.locator(view).is_visible(), tab)
        self.page.click('.tabs [data-tab="health"]')
        self.page.click('#health-view')
        self.assertTrue(self.page.locator('#health-view').is_visible())
