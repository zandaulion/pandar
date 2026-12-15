"""Auto-buy tests use synthetic products, fake browsers and an in-memory database; no live eMAG requests."""
import json
import re
import sqlite3
import tempfile
import unittest
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp.test_utils import TestClient, TestServer

from emag_monitor import autobuy
from emag_monitor.errors import AccessFailure, PageCoverageFailure
from emag_monitor import checkout
from emag_monitor.checkout import displayed_price
from emag_monitor.handoff import COOKIE, Browser, Gateway, State
from emag_monitor.history import initialize as initialize_history

URL = 'https://www.emag.ro/synthetic-vacuum/pd/SYNTH01/'
NOW = datetime(2027, 1, 16, 10, 0, tzinfo=timezone.utc)


def config(**buy):
    return {'timezone': 'Europe/Bucharest', 'buy': {'max_carts_per_day': 2, **buy}, 'buy_targets': []}


def target(**changes):
    raw = {'id': 'synthetic-vacuum', 'label': 'Synthetic vacuum', 'product_url': URL, 'max_price_ron': 2000,
           'allowed_sellers': ['eMAG'], 'mode': 'cart', **changes}
    return autobuy.validate(raw, timezone.utc)


def offer(**changes):
    return {'name': 'Aspirator Synthetic V1', 'price': 1899.99, 'currency': 'RON', 'url': URL, 'seller': 'eMAG',
            'stock': 'InStock', 'condition': 'NewCondition', 'brand': 'Synthetic', 'specs': '', 'installed_ram_gb': None,
            **changes}


def memory():
    db = sqlite3.connect(':memory:')
    initialize_history(db)
    autobuy.initialize(db)
    return db


class TargetTests(unittest.TestCase):
    def test_validation_rejects_unsafe_targets(self):
        for change in [{'product_url': 'https://www.emag.ro/search/x'}, {'product_url': 'https://evil.example/pd/X/'},
                       {'max_price_ron': 0}, {'max_price_ron': True}, {'mode': 'auto'}, {'quantity': 2},
                       {'condition': 'resigilat'}, {'id': 'Bad Id'}, {'allowed_sellers': 'eMAG'},
                       {'armed_from': '2027-01-20T00:00:00', 'armed_until': '2027-01-10T00:00:00'}]:
            with self.subTest(change=change), self.assertRaises(autobuy.TargetError):
                target(**change)

    def test_arming_window_uses_configured_zone_for_naive_times(self):
        t = autobuy.validate({'id': 'w', 'product_url': URL, 'max_price_ron': 10,
                              'armed_from': '2027-01-16T12:00:00', 'armed_until': '2027-01-16T13:00:00'},
                             autobuy.ZoneInfo('Europe/Bucharest'))
        self.assertTrue(autobuy.armed(t, NOW))  # 10:00 UTC is 12:00 in Bucharest
        self.assertFalse(autobuy.armed(t, NOW + timedelta(hours=2)))
        self.assertFalse(autobuy.armed({**t, 'enabled': False}, NOW))

    def test_private_targets_file_is_merged_and_ids_must_be_unique(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'targets.json'
            path.write_text(json.dumps({'targets': [{'id': 'a', 'product_url': URL, 'max_price_ron': 5}]}))
            cfg = config(targets_file=str(path))
            self.assertEqual([t['id'] for t in autobuy.load_targets(cfg)], ['a'])
            cfg['buy_targets'] = [{'id': 'a', 'product_url': URL, 'max_price_ron': 6}]
            with self.assertRaises(autobuy.TargetError):
                autobuy.load_targets(cfg)
            self.assertEqual(autobuy.load_targets(config(targets_file=str(Path(tmp) / 'missing.json'))), [])

    def test_choose_requires_exact_product_and_every_rule(self):
        t = target()
        self.assertEqual(autobuy.choose([offer()], t)[1], None)
        cases = {'out of stock': offer(stock='OutOfStock'), 'above limit': offer(price=2000.01),
                 'seller not allowed': offer(seller='Marketplace Seller'), 'new condition unconfirmed': offer(condition='UsedCondition'),
                 'currency unconfirmed or not RON': offer(currency='EUR'),
                 'product offer not found on page': offer(url='https://www.emag.ro/other/pd/OTHER/')}
        for reason, candidate in cases.items():
            with self.subTest(reason=reason):
                self.assertEqual(autobuy.choose([candidate], t), (None, reason))
        self.assertEqual(autobuy.choose([offer(), offer(seller='eMAG', price=1)], t)[1], 'several offers on page; refusing to guess')
        self.assertIsNone(autobuy.choose([offer(seller='Anyone')], target(allowed_sellers=[]))[1])


class ActionTests(unittest.TestCase):
    def setUp(self):
        self.db = memory()
        self.sent = []
        self.cart = MagicMock(return_value={'ok': True, 'detail': 'in cart'})

    def notify(self, cfg, title, body, link=None, *, priority=None):
        self.sent.append((title, link, priority))

    def act(self, t, o, cfg=None, now=NOW):
        return autobuy.act(cfg or config(), self.db, t, o, cart=self.cart, notify=self.notify, now=now)

    def test_cart_mode_adds_once_per_arming(self):
        t = target()
        self.assertEqual(self.act(t, offer()), 'carted')
        self.assertEqual(self.act(t, offer(price=1500)), 'already_carted')
        self.cart.assert_called_once()
        self.assertEqual(self.sent, [('In cart: Synthetic vacuum', autobuy.CART_URL, 5)])
        # A new price limit is a new arming.
        self.assertEqual(self.act(target(max_price_ron=1800), offer(price=1700)), 'carted')

    def test_failed_cart_alerts_once_then_only_notifies_on_lower_prices(self):
        self.cart.return_value = {'ok': False, 'detail': 'add-to-cart button missing or ambiguous'}
        t = target()
        self.assertEqual(self.act(t, offer()), 'cart_failed')
        self.assertEqual(self.act(t, offer()), 'notified')
        self.assertEqual(self.act(t, offer()), 'already_notified')
        self.assertEqual(self.act(t, offer(price=1800)), 'notified')
        self.cart.assert_called_once()
        self.assertTrue(self.sent[0][0].startswith('Could not add to cart'))

    def test_daily_cart_limit_falls_back_to_alerts(self):
        for n in range(2):
            self.assertEqual(self.act(target(id=f'other-{n}'), offer()), 'carted')
        self.assertEqual(self.act(target(id='third'), offer()), 'notified')
        self.assertEqual(self.cart.call_count, 2)
        # The limit resets on the next local day.
        self.assertEqual(self.act(target(id='fourth'), offer(), now=NOW + timedelta(days=1)), 'carted')

    def test_notify_mode_never_touches_the_cart(self):
        self.assertEqual(self.act(target(mode='notify'), offer()), 'notified')
        self.cart.assert_not_called()


class SprintTests(unittest.TestCase):
    def test_pass_checks_only_armed_targets_and_dry_runs_never_act(self):
        db, fetched = memory(), []
        targets = [target(), target(id='later', armed_from='2027-02-01T00:00:00+00:00')]
        def fetch(url):
            fetched.append(url)
            return 'html'
        cart, notify = MagicMock(), MagicMock()
        results = autobuy.sprint_once(config(), db, targets, fetch=fetch, parse=lambda html, url: ([offer()], []),
                                      cart=cart, notify=notify, live=False, now=NOW)
        self.assertEqual(fetched, [URL])
        self.assertEqual(results, [{'target': 'synthetic-vacuum', 'outcome': 'eligible', 'price': 1899.99, 'unit_price': None, 'unit_name': None}])
        cart.assert_not_called()
        notify.assert_not_called()

    def test_unreadable_page_is_reported_not_fatal(self):
        def fetch(url):
            raise PageCoverageFailure('no offer data')
        results = autobuy.sprint_once(config(), memory(), [target()], fetch=fetch, parse=None, cart=None, notify=None, live=True, now=NOW)
        self.assertEqual(results[0]['outcome'], 'unreadable page')

    def test_history_is_written_only_on_change_or_hourly(self):
        db = memory()
        for minutes, price in [(0, 1899.99), (1, 1899.99), (2, 1799.99), (63, 1799.99)]:
            autobuy.record_if_changed(db, [offer(price=price)], NOW + timedelta(minutes=minutes))
        self.assertEqual(db.execute('SELECT COUNT(*) FROM price_history').fetchone()[0], 3)

    def test_run_waits_locally_while_browser_is_paused(self):
        db = memory()
        calls = {'ready': 0}
        def ready():
            calls['ready'] += 1
            return calls['ready'] > 1
        fetch = MagicMock(return_value='html')
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 't.json'
            path.write_text(json.dumps({'targets': [{'id': 'a', 'product_url': URL, 'max_price_ron': 5}]}))
            with unittest.mock.patch('emag_monitor.autobuy.time.sleep'):
                code = autobuy.run_sprint('x', db, load_config=lambda _: config(targets_file=str(path)), fetch=fetch,
                                          parse=lambda h, u: ([offer()], []), ready=ready, cart=None, notify=None,
                                          live=False, once=True)
        self.assertEqual(code, 0)
        self.assertEqual(calls['ready'], 2)
        fetch.assert_called_once_with(URL)


class DisplayedPriceTests(unittest.TestCase):
    def test_romanian_formats(self):
        self.assertEqual(displayed_price('4.616,99 Lei'), 4616.99)
        self.assertEqual(displayed_price('6.029\n,99 Lei'), 6029.99)
        self.assertEqual(displayed_price('899 Lei'), 899.0)
        self.assertIsNone(displayed_price('Stoc epuizat'))


PRODUCT_HTML = ('<script type="application/ld+json">' + json.dumps({'@type': 'Product', 'name': 'Aspirator Synthetic V1', 'url': URL,
                'offers': {'price': '1899.99', 'priceCurrency': 'RON', 'availability': 'https://schema.org/InStock',
                           'itemCondition': 'https://schema.org/NewCondition', 'seller': {'name': 'eMAG'}}}) + '</script>')


class FakeLocator:
    def __init__(self, page, selector):
        self.page, self.selector = page, selector
        self.first = self

    async def inner_text(self, timeout=None):
        return self.page.shown_price

    async def count(self):
        return self.page.buttons

    async def get_attribute(self, name):
        return '424242'

    async def scroll_into_view_if_needed(self, timeout=None):
        pass

    async def click(self, timeout=None):
        if self.page.click_times_out:
            raise TimeoutError('Locator.click: Timeout 5000ms exceeded.\nelement intercepts pointer events')
        self.page.clicks += 1


class FakeResponse:
    def __init__(self, status):
        self.status = status


class FakePage:
    def __init__(self):
        self.url, self.shown_price, self.buttons, self.clicks = URL, '1.899,99 Lei', 1, 0
        self.cart_html, self.add_status = '<div data-pnk="SYNTH01">Synthetic</div>', 200
        self.click_times_out = False

    def locator(self, selector):
        return FakeLocator(self, selector)

    @asynccontextmanager
    async def expect_response(self, predicate, timeout=None):
        info = MagicMock()
        async def value():
            return FakeResponse(self.add_status)
        info.value = value()
        yield info

    async def wait_for_timeout(self, ms):
        pass

    async def wait_for_function(self, script, arg=None, timeout=None):
        self.waited_for = arg
        if not any(m in self.cart_html for m in arg):
            raise TimeoutError('synthetic cart never rendered the product')

    async def screenshot(self, path, full_page=False):
        Path(path).write_bytes(b'png')

    async def goto(self, url, **kwargs):
        self.url = url
        return FakeResponse(200)

    async def content(self):
        return self.cart_html


class BrowserCartTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.browser = Browser(self.tmp.name)
        self.browser.page = FakePage()
        self.browser.fetch = AsyncMock(return_value=PRODUCT_HTML)
        self.evidence = Path(self.tmp.name) / 'evidence'

    async def asyncTearDown(self):
        self.tmp.cleanup()

    async def add(self, limit=2000):
        return await checkout.add_to_cart(self.browser, {'url': URL, 'max_price_ron': limit, 'allowed_sellers': ['eMAG']}, self.evidence)

    async def test_verified_offer_is_clicked_once_and_found_in_cart(self):
        result = await self.add()
        self.assertTrue(result['ok'], result)
        self.assertEqual(self.browser.page.clicks, 1)
        self.assertEqual(self.browser.page.url, autobuy.CART_URL)
        self.assertEqual(sorted(p.name for p in self.evidence.iterdir()), ['1-product.png', '2-added.png', '3-cart.png'])
        self.assertEqual(self.browser.page.waited_for, ['SYNTH01', '424242'])

    async def test_checks_before_the_click_stop_without_clicking(self):
        for change, expected in [({'shown_price': '1.799,99 Lei'}, 'displayed price'), ({'buttons': 0}, 'button missing'),
                                 ({'buttons': 2}, 'ambiguous')]:
            with self.subTest(change=change):
                self.browser.page = FakePage()
                vars(self.browser.page).update(change)
                result = await self.add()
                self.assertFalse(result['ok'])
                self.assertIn(expected, result['detail'])
                self.assertEqual(self.browser.page.clicks, 0)
        result = await self.add(limit=1500)
        self.assertEqual(result['detail'], 'product page: above limit')

    async def test_missing_cart_item_or_failed_request_is_reported(self):
        self.browser.page.cart_html = '<div>Cosul tau este gol</div>'
        self.assertIn('not found in the cart', (await self.add())['detail'])
        self.browser.page = FakePage()
        self.browser.page.add_status = 500
        self.assertIn('HTTP 500', (await self.add())['detail'])

    async def test_challenge_on_cart_page_raises_for_the_gateway(self):
        self.browser.page.cart_html = '<html><title>eMAG captcha</title></html>'
        with self.assertRaises(AccessFailure):
            await self.add()


class GatewayCartTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = State(self.tmp.name)
        self.browser = AsyncMock()
        self.browser.inspect.return_value = (True, 'Synthetic access passed')
        self.steps = MagicMock()
        self.steps.add_to_cart = AsyncMock(return_value={'ok': True, 'detail': 'in cart'})
        self.steps.snapshot = AsyncMock(return_value={'ok': True, 'url': autobuy.CART_URL, 'html': '<html>cart</html>'})
        self.steps.validate = checkout.validate
        self.steps.STEPS = {'add_to_cart': self.steps.add_to_cart, 'snapshot': self.steps.snapshot}
        patcher = patch('emag_monitor.handoff.steps', return_value=self.steps)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.config = {'origin': 'https://browser.example.test:8447', 'owner_login': 'owner@example.test',
                       'product_url': URL, 'state_directory': self.tmp.name, 'purchases_enabled': True}
        self.gateway = Gateway(self.config, self.browser, self.state)
        self.client = TestClient(TestServer(self.gateway.app()))
        await self.client.start_server()
        self.headers = {'Host': 'browser.example.test:8447', 'Tailscale-User-Login': 'owner@example.test'}
        response = await self.client.get('/', headers=self.headers)
        csrf = re.search(r'name="csrf" content="([^"]+)"', await response.text())[1]
        self.headers.update({'Cookie': COOKIE + '=' + response.cookies[COOKIE].value, 'Origin': self.config['origin'], 'X-CSRF-Token': csrf})
        self.body = {'url': URL, 'max_price_ron': 2000, 'allowed_sellers': ['eMAG']}

    async def asyncTearDown(self):
        await self.client.close()
        self.state.close()
        self.tmp.cleanup()

    async def cart(self, body=None):
        return await self.client.post('/api/cart', headers=self.headers, json=body or self.body)

    async def test_cart_requires_enabled_purchases_and_validated_browser(self):
        self.config['purchases_enabled'] = False
        self.assertEqual((await self.cart()).status, 403)
        self.config['purchases_enabled'] = True
        self.assertEqual((await self.cart()).status, 423)
        await self.client.post('/api/check', headers=self.headers)
        response = await self.cart()
        self.assertEqual(response.status, 200)
        self.assertTrue((await response.json())['ok'])
        self.steps.add_to_cart.assert_awaited_once()
        call = self.steps.add_to_cart.await_args.args
        self.assertIs(call[0], self.browser)
        self.assertEqual(call[1], {'url': URL, 'max_price_ron': 2000.0, 'allowed_sellers': ['eMAG'], 'label': 'SYNTH01'})
        self.assertIs(call[3], self.gateway.memory)

    async def test_rejects_non_product_urls_and_bad_limits(self):
        await self.client.post('/api/check', headers=self.headers)
        for body in [{**self.body, 'url': 'https://www.emag.ro/search/x'}, {**self.body, 'url': 'https://evil.example/pd/X/'},
                     {**self.body, 'max_price_ron': True}, {**self.body, 'max_price_ron': -1}, {'url': URL}]:
            with self.subTest(body=body):
                self.assertEqual((await self.cart(body)).status, 400)
        self.steps.add_to_cart.assert_not_awaited()

    async def test_unexpected_page_hands_the_browser_to_the_phone(self):
        await self.client.post('/api/check', headers=self.headers)
        self.steps.add_to_cart.side_effect = RuntimeError('selector vanished')
        data = await (await self.cart()).json()
        self.assertFalse(data['ok'])
        self.assertEqual(self.state.mode, 'needs_attention')
        self.assertEqual((await self.cart()).status, 423)

    async def test_snapshot_is_gated_and_read_only(self):
        response = await self.client.post('/api/step', headers=self.headers, json={'step': 'snapshot', 'args': {'url': autobuy.CART_URL}})
        self.assertEqual(response.status, 423)
        await self.client.post('/api/check', headers=self.headers)
        data = await (await self.client.post('/api/step', headers=self.headers, json={'step': 'snapshot'})).json()
        self.assertEqual(data['html'], '<html>cart</html>')
        self.assertIsNone(self.steps.snapshot.await_args.args[1]['url'])
        for body in [{'step': 'snapshot', 'args': {'url': URL}}, {'step': 'place_everything'}, {'step': 'snapshot', 'args': []}]:
            with self.subTest(body=body):
                self.assertEqual((await self.client.post('/api/step', headers=self.headers, json=body)).status, 400)


class SnapshotTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_cart_and_checkout_pages_are_opened(self):
        browser = Browser(tempfile.mkdtemp())
        browser.page = FakePage()
        with self.assertRaises(ValueError):
            checkout.validate('snapshot', {'url': URL})
        result = await checkout.snapshot(browser, checkout.validate('snapshot', {'url': autobuy.CART_URL}), Path(tempfile.mkdtemp()))
        self.assertEqual(result['url'], autobuy.CART_URL)
        self.assertEqual(browser.page.clicks, 0)


class ReloadTests(unittest.TestCase):
    def test_gateway_reloads_the_buying_steps(self):
        from emag_monitor import handoff
        before = handoff.steps().add_to_cart
        self.assertIsNot(handoff.steps().add_to_cart, before)


class ClickTimeoutTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_click_that_cannot_happen_reports_its_stage(self):
        tmp = tempfile.mkdtemp()
        browser = Browser(tmp)
        browser.page = FakePage()
        browser.page.click_times_out = True
        browser.fetch = AsyncMock(return_value=PRODUCT_HTML)
        result = await checkout.add_to_cart(browser, {'url': URL, 'max_price_ron': 2000, 'allowed_sellers': ['eMAG']}, Path(tmp) / 'e')
        self.assertFalse(result['ok'])
        self.assertEqual(result['detail'], 'timed out clicking add to cart: Locator.click: Timeout 5000ms exceeded.')
        self.assertEqual(browser.page.clicks, 0)


def resealed_block(offer_id, price, grade):
    whole, cents = price.split(',')
    return (f'<div class="panel-body py-5 px-0 panel-resealed-products" data-offer-id="{offer_id}" data-images="[]"><form>'
            f'<span class="label label-in_stock">RESIGILAT</span> <span class="po-text-small text-muted">{grade}</span>'
            '<span class="po-text-small"> Vândut și livrat de <strong>eMAG</strong> </span>'
            f'<p class="pricing rrp-lp30d">NOU&nbsp;1.899<sup><small class="mf-decimal">,</small>99</sup></p>'
            f'<p class="product-new-price has-deal">{whole}<sup><small class="mf-decimal">,</small>{cents}</sup> <span>Lei</span></p>'
            f'<button data-offer-id="{offer_id}">Cumpara Resigilat</button></form></div>')


RESEALED_HTML = PRODUCT_HTML + resealed_block('111', '1.499,00', 'Produs fara urme de utilizare, ambalaj deteriorat') + \
    resealed_block('222', '1.299,50', 'Produs cu urme minore de utilizare')


class ResealedTests(unittest.TestCase):
    def setUp(self):
        self.db = memory()
        self.sent = []

    def notify(self, cfg, title, body, link=None, *, priority=None, actions=None):
        self.sent.append(title)

    def run_pass(self, html=RESEALED_HTML, now=NOW, **changes):
        from emag_monitor.__main__ import parse
        t = target(mode='notify', resealed=True, **changes)
        return autobuy.sprint_once(config(), self.db, [t], fetch=lambda url: html, parse=parse, cart=None, notify=self.notify,
                                   live=True, now=now)[0]

    def test_parses_every_grade_with_price_and_offer_id(self):
        offers = autobuy.resealed_offers(RESEALED_HTML, URL, 'Aspirator Synthetic V1')
        self.assertEqual([(o['offer_id'], o['price'], o['seller'], o['condition']) for o in offers],
                         [('111', 1499.0, 'eMAG', 'Resealed'), ('222', 1299.5, 'eMAG', 'Resealed')])
        self.assertEqual(offers[1]['grade'], 'Produs cu urme minore de utilizare')
        self.assertEqual(autobuy.resealed_offers(PRODUCT_HTML, URL), [])

    def test_alerts_each_grade_under_the_limit_once_then_only_cheaper(self):
        result = self.run_pass(resealed_max_price_ron=1400)
        self.assertEqual(result['resealed_alerts'], 1)
        self.assertEqual(self.sent[-1], 'Resealed: Synthetic vacuum at 1299.50 RON, new 1899.99')
        self.assertEqual(self.run_pass(resealed_max_price_ron=1400)['resealed_alerts'], 0)
        cheaper = RESEALED_HTML.replace('1.299<sup><small class="mf-decimal">,</small>50', '1.199<sup><small class="mf-decimal">,</small>00')
        self.assertEqual(self.run_pass(cheaper, resealed_max_price_ron=1400)['resealed_alerts'], 1)

    def test_resealed_limit_defaults_to_the_target_limit_and_is_off_by_default(self):
        self.assertEqual(self.run_pass()['resealed_alerts'], 2)  # both under 2000
        plain = autobuy.sprint_once(config(), memory(), [target(mode='notify')], fetch=lambda url: RESEALED_HTML,
                                    parse=__import__('emag_monitor.__main__', fromlist=['parse']).parse,
                                    cart=None, notify=self.notify, live=True, now=NOW)[0]
        self.assertNotIn('resealed', plain)
        with self.assertRaises(autobuy.TargetError):
            target(resealed='yes')

    def test_history_keeps_new_and_each_grade_as_separate_series(self):
        for minute in range(3):
            self.run_pass(now=NOW + timedelta(minutes=minute))
        rows = self.db.execute('SELECT condition, price FROM price_history ORDER BY id').fetchall()
        self.assertEqual(rows, [('NewCondition', 1899.99), ('Resealed', 1499.0), ('Resealed', 1299.5)])


class WishlistTests(unittest.TestCase):
    def setUp(self):
        self.db = memory()
        self.sent = []

    def notify(self, cfg, title, body, link=None, *, priority=None, actions=None):
        self.sent.append((title, priority))

    def slow(self, t, html=RESEALED_HTML, now=NOW):
        from emag_monitor.__main__ import parse
        return autobuy.slow_once(config(), self.db, t, fetch=lambda url: html, parse=parse, notify=self.notify, live=True, now=now)

    def test_only_unarmed_wishlist_products_are_due_and_spaced_by_hours(self):
        wish = target(id='wish', slow_check=True, enabled=False)
        armed_now = target(id='armed', slow_check=True)
        plain = target(id='plain', enabled=False)
        self.assertEqual([t['id'] for t in autobuy.slow_due(self.db, [wish, armed_now, plain], NOW, 6)], ['wish'])
        self.slow(wish)
        self.assertEqual(autobuy.slow_due(self.db, [wish], NOW + timedelta(hours=5), 6), [])
        self.assertEqual(len(autobuy.slow_due(self.db, [wish], NOW + timedelta(hours=6), 6)), 1)
        # Scheduled for later counts as not armed.
        later = target(id='later', slow_check=True, armed_from='2027-02-01T00:00:00+00:00')
        self.assertEqual([t['id'] for t in autobuy.slow_due(self.db, [later], NOW, 6)], ['later'])

    def test_alerts_at_your_price_but_never_carts(self):
        wish = target(id='wish', slow_check=True, enabled=False, mode='confirm', resealed=True, resealed_max_price_ron=1400)
        result = self.slow(wish)
        self.assertEqual(result['outcome'], 'wishlist alert sent')
        self.assertEqual(self.sent[0], ('Wishlist at your price: Synthetic vacuum', 3))
        self.assertTrue(any(title.startswith('Resealed:') for title, _ in self.sent))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM buy_events WHERE action IN ('carted','awaiting_confirmation')").fetchone()[0], 0)
        self.sent.clear()
        self.assertEqual(self.slow(wish, now=NOW + timedelta(hours=7))['outcome'], 'eligible')
        self.assertEqual(self.sent, [])
        row = self.db.execute("SELECT outcome, price FROM buy_checks WHERE target_id='wish'").fetchone()
        self.assertEqual(row, ('eligible', 1899.99))

    def test_unreadable_page_waits_for_the_next_slot(self):
        def fetch(url):
            raise PageCoverageFailure('no offer data')
        from emag_monitor.__main__ import parse
        wish = target(id='wish', slow_check=True, enabled=False)
        result = autobuy.slow_once(config(), self.db, wish, fetch=fetch, parse=parse, notify=self.notify, live=True, now=NOW)
        self.assertEqual(result['outcome'], 'unreadable page')
        self.assertEqual(autobuy.slow_due(self.db, [wish], NOW + timedelta(minutes=5), 6), [])

    def test_loop_runs_one_slow_check_when_nothing_is_armed(self):
        fetched = []
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 't.json'
            path.write_text(json.dumps({'targets': [
                {'id': 'a', 'product_url': URL, 'max_price_ron': 5, 'enabled': False, 'slow_check': True},
                {'id': 'b', 'product_url': URL.replace('SYNTH01', 'SYNTH02'), 'max_price_ron': 5, 'enabled': False, 'slow_check': True}]}))
            from emag_monitor.__main__ import parse
            code = autobuy.run_sprint('x', self.db, load_config=lambda _: config(targets_file=str(path)),
                                      fetch=lambda url: fetched.append(url) or RESEALED_HTML, parse=parse,
                                      ready=lambda: True, cart=None, notify=self.notify, live=True, once=True)
        self.assertEqual(code, 0)
        self.assertEqual(len(fetched), 1)


class PassivePaceTests(unittest.TestCase):
    """Armed products with interval_minutes: checked rarely, but they act at your price like the fast pace."""

    def setUp(self):
        self.db = memory()
        self.sent = []

    def notify(self, cfg, title, body, link=None, *, priority=None, actions=None):
        self.sent.append(title)

    def test_validation_and_pace_selection(self):
        passive = target(id='passive', interval_minutes=60)
        self.assertFalse(autobuy.fast(passive, NOW))
        self.assertTrue(autobuy.fast(target(), NOW))
        for bad in (30, 2000, True, '60'):
            with self.subTest(bad=bad), self.assertRaises(autobuy.TargetError):
                target(interval_minutes=bad)
        self.assertEqual([t['id'] for t in autobuy.slow_due(self.db, [passive, target()], NOW, 6)], ['passive'])
        autobuy.remember_check(self.db, {'target': 'passive', 'outcome': 'above limit', 'price': 2100.0}, NOW)
        self.assertEqual(autobuy.slow_due(self.db, [passive], NOW + timedelta(minutes=59), 6), [])
        self.assertEqual(len(autobuy.slow_due(self.db, [passive], NOW + timedelta(minutes=60), 6)), 1)

    def run_loop(self, targets, html=RESEALED_HTML):
        from emag_monitor.__main__ import parse
        fetched, carts = [], []
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 't.json'
            path.write_text(json.dumps({'targets': targets}))
            code = autobuy.run_sprint('x', self.db, load_config=lambda _: config(targets_file=str(path)),
                                      fetch=lambda url: fetched.append(url) or html, parse=parse, ready=lambda: True,
                                      cart=lambda t, o: carts.append(t['id']) or {'ok': True, 'detail': 'in cart'},
                                      notify=self.notify, live=True, once=True)
        return code, fetched, carts

    def test_passive_product_adds_to_cart_and_notifies_at_your_price(self):
        code, fetched, carts = self.run_loop([{'id': 'passive', 'label': 'Passive vacuum', 'product_url': URL,
                                               'max_price_ron': 2000, 'allowed_sellers': ['eMAG'], 'mode': 'cart',
                                               'interval_minutes': 60}])
        self.assertEqual((code, len(fetched), carts), (0, 1, ['passive']))
        self.assertEqual(self.sent, ['In cart: Passive vacuum'])
        self.assertEqual(self.db.execute("SELECT outcome FROM buy_checks WHERE target_id='passive'").fetchone()[0], 'carted')

    def test_passive_product_is_not_in_the_fast_loop(self):
        # Checked once now; a second pass within the hour reads nothing.
        product = {'id': 'passive', 'product_url': URL, 'max_price_ron': 1000, 'mode': 'cart', 'interval_minutes': 60}
        self.assertEqual(len(self.run_loop([product])[1]), 1)
        self.assertEqual(len(self.run_loop([product])[1]), 0)


class NoLimitWishlistTests(unittest.TestCase):
    """Wishlist entries may skip the price limit; they then alert on new lows and never buy."""

    def setUp(self):
        self.db = memory()
        self.sent = []

    def notify(self, cfg, title, body, link=None, *, priority=None, actions=None):
        self.sent.append(title)

    def test_only_wishlist_and_paused_entries_may_skip_the_limit(self):
        wish = autobuy.validate({'id': 'w', 'product_url': URL, 'enabled': False, 'slow_check': True}, timezone.utc)
        self.assertIsNone(wish['max_price_ron'])
        self.assertTrue(autobuy.arm_key(wish).endswith('|any'))
        with self.assertRaises(autobuy.TargetError):
            autobuy.validate({'id': 'b', 'product_url': URL}, timezone.utc)

    def check(self, price, minutes):
        from emag_monitor.__main__ import parse
        html = PRODUCT_HTML.replace('"1899.99"', f'"{price}"')
        t = autobuy.validate({'id': 'w', 'label': 'Synthetic vacuum', 'product_url': URL, 'enabled': False, 'slow_check': True,
                              'allowed_sellers': ['eMAG'], 'resealed': True}, timezone.utc)
        return autobuy.slow_once(config(), self.db, t, fetch=lambda url: html + resealed_block('9', '1.000,00', 'x'), parse=parse,
                                 notify=self.notify, live=True, now=NOW + timedelta(hours=minutes / 60))['outcome']

    def test_alerts_only_below_every_earlier_reading(self):
        self.assertEqual(self.check('1899.99', 0), 'eligible')     # first reading: a baseline, no alert
        self.assertEqual(self.check('1950.00', 360), 'eligible')   # higher
        self.assertEqual(self.check('1849.00', 720), 'wishlist alert sent')
        self.assertEqual(self.check('1849.00', 1080), 'eligible')  # same low again
        self.assertEqual(self.sent, ['Wishlist new low: Synthetic vacuum'])  # resealed offers need their own limit


FAIRY = 'Voucher -30% Extra XMAS Deals Cumpara de peste 100 Lei din campanie Vezi produse'


class PromotionTests(unittest.TestCase):
    """Unit prices and campaign vouchers: read from the page, estimated, and alerted, never bought."""

    def setUp(self):
        self.db = memory()
        self.sent = []

    def notify(self, cfg, title, body, link=None, *, priority=None, actions=None):
        self.sent.append((title, body))

    def test_unit_price_and_vouchers_are_parsed(self):
        html = '<p class="x">Pret/capsula: 1<sup><small class="mf-decimal">,</small>31</sup> Lei</p>'
        self.assertEqual(autobuy.unit_price(html), (1.31, 'capsula'))
        self.assertEqual(autobuy.unit_price('<p>Preț/calitate super!</p>'), (None, None))
        v = autobuy.parse_voucher(FAIRY)
        self.assertEqual((v['percent'], v['amount'], v['threshold'], v['up_to']), (30, None, 100.0, False))
        fixed = autobuy.parse_voucher('Voucher -50 Lei la comenzi de peste 1.000 Lei')
        self.assertEqual((fixed['percent'], fixed['amount'], fixed['threshold']), (None, 50.0, 1000.0))
        up_to = autobuy.parse_voucher('Voucher pana la 40% extra Ziua eMAG')
        self.assertTrue(up_to['up_to'])
        self.assertIsNone(autobuy.voucher_estimate(100, 1, up_to))

    def test_estimate_buys_enough_packs_for_the_threshold(self):
        e = autobuy.voucher_estimate(96.99, 1.31, autobuy.parse_voucher(FAIRY))
        self.assertEqual(e, {'packs': 2, 'total': 193.98, 'paid': 135.79, 'per_pack': 67.89, 'per_unit': 0.92})
        self.assertEqual(autobuy.voucher_estimate(120.0, None, autobuy.parse_voucher(FAIRY))['packs'], 1)
        self.assertIsNone(autobuy.voucher_estimate(10.0, None, autobuy.parse_voucher(FAIRY)))  # 10 packs: too many
        fixed = autobuy.voucher_estimate(600.0, 6.0, autobuy.parse_voucher('Voucher -50 Lei peste 1.000 Lei'))
        self.assertEqual((fixed['packs'], fixed['paid'], fixed['per_pack'], fixed['per_unit']), (2, 1150.0, 575.0, 5.75))

    def test_unit_limit_works_alongside_the_price_limit(self):
        t = target(max_unit_price_ron=1.2)
        self.assertEqual(autobuy.choose([offer(unit_price=1.31)], t), (None, 'above unit limit'))
        self.assertEqual(autobuy.choose([offer()], t), (None, 'unit price not shown'))
        self.assertIsNone(autobuy.choose([offer(unit_price=1.1)], t)[1])
        self.assertEqual(autobuy.choose([offer(price=2100, unit_price=1.1)], t), (None, 'above limit'))

    def run_pass(self, mode='cart', price='96.99', vouchers=(FAIRY,), now=NOW, **limits):
        from emag_monitor.__main__ import parse
        html = PRODUCT_HTML.replace('"1899.99"', f'"{price}"') + '<p>Pret/capsula: 1<sup><small>,</small>31</sup> Lei</p>'
        cart = MagicMock(return_value={'ok': True})
        t = target(mode=mode, vouchers=True, **limits)
        result = autobuy.sprint_once(config(), self.db, [t], fetch=None, parse=parse, cart=cart, notify=self.notify, live=True, now=now,
                                     promotions=lambda url: {'ok': True, 'html': html, 'vouchers': list(vouchers)})[0]
        return result, cart

    def test_voucher_alerts_when_it_brings_the_price_within_limits_but_never_carts(self):
        result, cart = self.run_pass(max_price_ron=80, max_unit_price_ron=1.0)
        self.assertEqual(result['outcome'], 'above limit')
        self.assertEqual(result['price'], 96.99)  # kept for the card even when it misses the limit
        self.assertEqual((result['unit_price'], result['vouchers'][0]['estimate']['per_unit']), (1.31, 0.92))
        cart.assert_not_called()
        title, body = self.sent[0]
        self.assertEqual(title, 'With a voucher: Synthetic vacuum at 67.89 RON')
        self.assertIn('2 × 96.99 = 193.98 RON → 135.79 RON', body)
        self.assertIn('0.92 RON per capsula', body)
        self.assertEqual(self.run_pass(max_price_ron=80, max_unit_price_ron=1.0)[0]['voucher_alerts'], 0)  # once
        self.run_pass(price='90.00', max_price_ron=80, max_unit_price_ron=1.0)
        self.assertEqual(len(self.sent), 2)  # again only when cheaper

    def test_no_voucher_alert_when_it_still_misses_a_limit_or_the_plain_price_already_fits(self):
        self.run_pass(max_price_ron=80, max_unit_price_ron=0.8)   # 0.92 per capsule is still too much
        self.run_pass(max_price_ron=60)                            # 67.89 per pack is still too much
        self.assertEqual(self.sent, [])
        result, cart = self.run_pass(max_price_ron=100)            # plain price fits: the normal cart path runs
        cart.assert_called_once()
        self.assertNotIn('voucher_alerts', result)

    def test_wishlist_check_alerts_on_vouchers_too(self):
        from emag_monitor.__main__ import parse
        html = PRODUCT_HTML.replace('"1899.99"', '"96.99"') + '<p>Pret/capsula: 1<sup><small>,</small>31</sup> Lei</p>'
        t = target(enabled=False, slow_check=True, vouchers=True, max_price_ron=80)
        result = autobuy.slow_once(config(), self.db, t, fetch=None, parse=parse, notify=self.notify, live=True, now=NOW,
                                   promotions=lambda url: {'ok': True, 'html': html, 'vouchers': [FAIRY]})
        self.assertEqual(result['outcome'], 'above limit')
        self.assertEqual([title for title, _ in self.sent], ['With a voucher: Synthetic vacuum at 67.89 RON'])
        extra = json.loads(self.db.execute("SELECT extra FROM buy_checks WHERE target_id='synthetic-vacuum'").fetchone()[0])
        self.assertEqual(extra['unit_price'], 1.31)


class DealReminderTests(PromotionTests):
    """repeat_after_days: a deal still on is announced again after that many days, then the clock starts over."""

    def test_days_are_validated(self):
        self.assertEqual(target(repeat_after_days=30)['repeat_after_days'], 30)
        self.assertIsNone(target()['repeat_after_days'])
        for bad in (0, 366, 2.5, '30', True):
            with self.assertRaises(autobuy.TargetError):
                target(repeat_after_days=bad)

    def test_voucher_deal_is_repeated_after_the_days(self):
        limits = {'max_price_ron': 80, 'max_unit_price_ron': 1.0, 'repeat_after_days': 30}
        for days in (0, 10, 29, 31, 40, 62):
            self.run_pass(now=NOW + timedelta(days=days), **limits)
        self.assertEqual(len(self.sent), 3)  # days 0, 31 and 62
        self.assertNotIn('Reminder', self.sent[0][1])
        self.assertIn('Reminder: unchanged since 16.01.2027', self.sent[1][1])
        self.assertIn('Reminder: unchanged since 16.02.2027', self.sent[2][1])

    def test_without_the_setting_nothing_repeats(self):
        for days in (0, 31, 400):
            self.run_pass(now=NOW + timedelta(days=days), max_price_ron=80, max_unit_price_ron=1.0)
        self.assertEqual(len(self.sent), 1)

    def test_alert_me_and_wishlist_deals_repeat_too(self):
        for days in (0, 5, 8):
            self.run_pass(mode='notify', vouchers=(), max_price_ron=100, repeat_after_days=7, now=NOW + timedelta(days=days))
        self.assertEqual([t for t, _ in self.sent], ['Buy now: Synthetic vacuum'] * 2)
        self.assertIn('Reminder', self.sent[1][1])
        self.sent.clear()
        from emag_monitor.__main__ import parse
        html = PRODUCT_HTML.replace('"1899.99"', '"96.99"')
        t = target(id='wish', enabled=False, slow_check=True, max_price_ron=100, repeat_after_days=7)
        for days in (0, 5, 8):
            autobuy.slow_once(config(), self.db, t, fetch=lambda url: html, parse=parse, notify=self.notify, live=True,
                              now=NOW + timedelta(days=days))
        self.assertEqual([t for t, _ in self.sent], ['Wishlist at your price: Synthetic vacuum'] * 2)
        self.assertIn('Reminder', self.sent[1][1])
