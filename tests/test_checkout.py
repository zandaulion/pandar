"""Confirm-mode tests: synthetic cart/checkout states and a fake page; no live eMAG requests, no real details."""
import sqlite3
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock

from emag_monitor import autobuy, checkout
from emag_monitor.errors import AccessFailure
from emag_monitor.history import initialize as initialize_history

URL = 'https://www.emag.ro/synthetic-vacuum/pd/SYNTH01/'
NOW = datetime(2027, 1, 16, 10, 0, tzinfo=timezone.utc)


def cart_state(**changes):
    line = {'offer_id': '424242', 'href': URL, 'vendor': 'eMAG', 'qty': '1', **changes.pop('line', {})}
    return {'lines': [line], 'items': '1.899,99 Lei', 'total': '1.912,98 Lei', **changes}


def checkout_state(**changes):
    return {'shipping_method': 'personal', 'pickup_point': 'easybox Example Street 1', 'payment_method': 'card',
            'card_label': 'EXAMPLE BANK\nMASTERCARD •••• 1111\nExpira in Ianuarie 2030', 'products': '1.899,99 Lei',
            'shipping': '12,99 Lei', 'total': '1.913,97 Lei', 'submit_buttons': 1, **changes}


EXPECTED = {'shipping_method': 'personal', 'payment_method': 'card', 'card_last4': '1111',
            'pickup_point': 'Example Street', 'max_extra_ron': 25.0}


class CartCheckTests(unittest.TestCase):
    def test_only_this_product_once_from_an_allowed_seller(self):
        self.assertEqual(checkout.check_cart(cart_state(), 'SYNTH01', 2000, ['eMAG']), (1899.99, None))
        cases = [(cart_state(lines=[]), 'cart has 0 lines'),
                 ({**cart_state(), 'lines': cart_state()['lines'] * 2}, 'cart has 2 lines'),
                 (cart_state(line={'href': 'https://www.emag.ro/other/pd/OTHER/'}), 'different product'),
                 (cart_state(line={'qty': '2'}), 'quantity is 2'),
                 (cart_state(line={'vendor': 'Marketplace Seller'}), 'not allowed'),
                 (cart_state(items='2.100,00 Lei'), 'above limit'), (cart_state(items=''), 'above limit'),
                 (cart_state(loading=3), 'still loading')]
        for state, reason in cases:
            with self.subTest(reason=reason):
                price, found = checkout.check_cart(state, 'SYNTH01', 2000, ['eMAG'])
                self.assertIsNone(price)
                self.assertIn(reason, found)


class CheckoutCheckTests(unittest.TestCase):
    def test_matching_checkout_returns_the_summary(self):
        summary, reason = checkout.check_checkout(checkout_state(), 1899.99, 2000, EXPECTED)
        self.assertIsNone(reason)
        self.assertEqual((summary['products'], summary['extras'], summary['total']), (1899.99, 13.98, 1913.97))

    def test_every_expectation_is_enforced(self):
        cases = [(checkout_state(submit_buttons=0), 'order button'), (checkout_state(total=''), 'unreadable'),
                 (checkout_state(products='1.799,99 Lei'), 'differs from cart'),
                 (checkout_state(total='1.950,00 Lei'), 'above the 25'),
                 (checkout_state(shipping_method='courier'), 'shipping method is courier'),
                 (checkout_state(payment_method='numerar'), 'payment method is numerar'),
                 (checkout_state(pickup_point='easybox Elsewhere 9'), 'pickup point'),
                 (checkout_state(card_label='MASTERCARD •••• 2222'), 'selected card'),
                 (checkout_state(card_label=''), 'selected card')]
        for state, reason in cases:
            with self.subTest(reason=reason):
                summary, found = checkout.check_checkout(state, 1899.99, 2000, EXPECTED)
                self.assertIsNone(summary)
                self.assertIn(reason, found)
        # Unset expectations are not enforced.
        self.assertIsNone(checkout.check_checkout(checkout_state(payment_method='numerar', card_label=''), 1899.99, 2000, {'max_extra_ron': 25})[1])

    def test_step_arguments_are_validated(self):
        base = {'url': URL, 'max_price_ron': 2000, 'allowed_sellers': ['eMAG']}
        args = checkout.validate('prepare_order', {**base, 'expected': {'card_last4': '1111'}, 'title': 'Synthetic'})
        self.assertEqual((args['product_id'], args['expected']['max_extra_ron']), ('SYNTH01', 25.0))
        for bad in [{'expected': {'card_last4': '11'}}, {'expected': {'shipping_method': 'drone'}},
                    {'expected': {'max_extra_ron': 500}}, {'expected': []}, {'title': 'x' * 200}]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                checkout.validate('prepare_order', {**base, **bad})
        with self.assertRaises(ValueError):
            checkout.validate('place_order', {'token': 'short'})
        self.assertEqual(checkout.validate('read_promotions', {'url': URL + '?utm_source=x'})['url'], URL)
        with self.assertRaises(ValueError):
            checkout.validate('read_promotions', {'url': 'https://www.emag.ro/search/x'})


class FakeLocator:
    def __init__(self, page):
        self.page = page

    async def click(self, timeout=None):
        self.page.clicks += 1
        self.page.url = self.page.after_click


class FakePage:
    def __init__(self):
        self.url, self.clicks = 'about:blank', 0
        self.cart, self.checkout = cart_state(), checkout_state()
        self.after_click = 'https://www.emag.ro/cart/thank-you'
        self.final_html = '<h1>Comanda nr. 987654321 a fost plasata</h1>'

    async def goto(self, url, **kwargs):
        self.url = url
        return MagicMock(status=200)

    async def content(self):
        return self.final_html if self.clicks else '<html>synthetic</html>'

    async def wait_for_selector(self, selector, timeout=None):
        pass

    async def wait_for_timeout(self, ms):
        pass

    async def evaluate(self, script):
        return self.cart if script == checkout.READ_CART else self.checkout

    async def screenshot(self, path, full_page=False):
        Path(path).write_bytes(b'png')

    def locator(self, selector):
        assert selector == '[data-test="summarySubmitBtn"]'
        return FakeLocator(self)


class FakeBrowser:
    def __init__(self):
        self.page, self.status = FakePage(), None


class OrderFlowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.evidence = Path(self.tmp.name)
        self.browser, self.memory = FakeBrowser(), {}
        self.args = checkout.validate('prepare_order', {'url': URL, 'max_price_ron': 2000, 'allowed_sellers': ['eMAG'],
                                                        'expected': EXPECTED, 'title': 'Synthetic vacuum'})

    async def asyncTearDown(self):
        self.tmp.cleanup()

    async def prepare(self):
        return await checkout.prepare_order(self.browser, self.args, self.evidence, self.memory)

    async def place(self, token):
        return await checkout.place_order(self.browser, {'token': token}, self.evidence, self.memory)

    async def test_prepare_never_clicks_and_place_clicks_exactly_once(self):
        prepared = await self.prepare()
        self.assertTrue(prepared['ok'], prepared)
        self.assertEqual(self.browser.page.clicks, 0)
        pending = await checkout.pending_order(self.browser, {}, self.evidence, self.memory)
        self.assertEqual((pending['label'], pending['summary']['total']), ('Synthetic vacuum', 1913.97))
        placed = await self.place(prepared['token'])
        self.assertEqual((placed['ok'], placed['order_number']), (True, '987654321'))
        self.assertEqual(self.browser.page.clicks, 1)
        again = await self.place(prepared['token'])
        self.assertIn('already used', again['detail'])
        self.assertEqual(self.browser.page.clicks, 1)

    async def test_wrong_token_or_expiry_never_clicks(self):
        prepared = await self.prepare()
        self.assertIn('unknown', (await self.place('x' * 22))['detail'])
        self.memory['pending']['expires'] = time.time() - 1
        self.assertIn('expired', (await self.place(prepared['token']))['detail'])
        self.assertEqual(self.browser.page.clicks, 0)

    async def test_any_change_before_the_click_stops_the_order(self):
        for change, reason in [({'cart': cart_state(line={'qty': '2'})}, 'quantity'),
                               ({'checkout': checkout_state(total='1.915,00 Lei')}, 'total changed'),
                               ({'checkout': checkout_state(card_label='MASTERCARD •••• 2222')}, 'selected card')]:
            with self.subTest(reason=reason):
                self.browser = FakeBrowser()
                prepared = await self.prepare()
                vars(self.browser.page).update(change)
                result = await self.place(prepared['token'])
                self.assertFalse(result['ok'])
                self.assertIn(reason, result['detail'])
                self.assertIn('not placed', result['detail'])
                self.assertEqual(self.browser.page.clicks, 0)

    async def test_failed_verification_leaves_no_pending_order(self):
        self.browser.page.cart = cart_state(lines=[])
        result = await self.prepare()
        self.assertFalse(result['ok'])
        self.assertNotIn('pending', self.memory)

    async def test_bank_approval_then_confirmation_and_unclear_outcomes(self):
        prepared = await self.prepare()
        page = self.browser.page
        page.after_click = 'https://3ds.bank.example/approve'
        steps = iter(['https://3ds.bank.example/approve', 'https://www.emag.ro/cart/thank-you'])
        async def wait(ms):
            page.url = next(steps, page.url)
        page.wait_for_timeout = wait
        self.assertEqual((await self.place(prepared['token']))['order_number'], '987654321')
        # A page without an order number is reported as unclear, not as success.
        self.browser = FakeBrowser()
        prepared = await self.prepare()
        self.browser.page.final_html = '<h1>Ceva neasteptat</h1>'
        result = await self.place(prepared['token'])
        self.assertEqual((result['ok'], result['step']), (False, 'unknown'))

    async def test_challenge_while_verifying_raises_for_the_gateway(self):
        async def content():
            return '<html><title>eMAG captcha</title></html>'
        self.browser.page.content = content
        with self.assertRaises(AccessFailure):
            await self.prepare()


class ConfirmModeTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        initialize_history(self.db)
        autobuy.initialize(self.db)
        self.sent = []
        self.target = autobuy.validate({'id': 'synthetic', 'label': 'Synthetic vacuum', 'product_url': URL,
                                        'max_price_ron': 2000, 'allowed_sellers': ['eMAG'], 'mode': 'confirm'}, timezone.utc)
        self.offer = {'name': 'Aspirator Synthetic', 'price': 1899.99, 'currency': 'RON', 'url': URL, 'seller': 'eMAG',
                      'stock': 'InStock', 'condition': 'NewCondition'}
        self.config = {'timezone': 'Europe/Bucharest', 'buy': {}, 'buy_targets': []}

    def notify(self, cfg, title, body, link=None, *, priority=None, actions=None):
        self.sent.append({'title': title, 'link': link, 'actions': actions})

    def act(self, prepare):
        return autobuy.act(self.config, self.db, self.target, self.offer, cart=lambda t, o: {'ok': True}, notify=self.notify,
                           now=NOW, prepare=prepare, confirm_origin=lambda: 'https://browser.example.test:8447')

    def test_ready_order_pushes_a_one_tap_review_link(self):
        prepare = MagicMock(return_value={'ok': True, 'token': 'synthetic-token', 'summary': {'products': 1899.99, 'extras': 13.98, 'total': 1913.97}})
        self.assertEqual(self.act(prepare), 'awaiting_confirmation')
        push = self.sent[0]
        self.assertTrue(push['title'].startswith('Place order: Synthetic vacuum at 1913.97'))
        self.assertEqual(push['link'], 'https://browser.example.test:8447/?order=synthetic-token')
        self.assertEqual(push['actions'][0]['url'], push['link'])
        self.assertEqual(self.act(prepare), 'already_carted')
        prepare.assert_called_once()

    def test_failed_checkout_check_tells_the_owner_to_finish_by_hand(self):
        result = self.act(MagicMock(return_value={'ok': False, 'detail': 'checkout: selected card differs from the expected one'}))
        self.assertEqual(result, 'prepare_failed')
        self.assertIn('checkout check failed', self.sent[0]['title'])
        self.assertEqual(self.sent[0]['link'], autobuy.CART_URL)
