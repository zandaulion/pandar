"""Buying steps run inside the saved browser. The gateway reloads this module on every use."""
import re
import secrets
import time

from .__main__ import AccessFailure, check_access, emag_url, parse
from .autobuy import CART_URL, choose
from .handoff import transient_browser_error
from .history import product_identity


def displayed_price(text):
    """Romanian price text such as '4.616,99 Lei' as a float; None if unreadable."""
    match = re.search(r'(\d{1,3}(?:\.\d{3})*|\d+)(?:\s*,\s*(\d{2}))?', text or '')
    if not match:
        return None
    return round(int(match[1].replace('.', '')) + int(match[2] or 0) / 100, 2)


async def screenshot(browser, folder, step):
    try:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        await browser.page.screenshot(path=str(folder / f'{step}.png'), full_page=False)
    except Exception:
        pass  # Evidence only; never fail a step because a screenshot failed.


async def add_to_cart(browser, args, evidence, memory=None):
    """Add one verified offer to the cart. Stops at the first unexpected state; never retries."""
    url, max_price_ron, allowed_sellers = args['url'], args['max_price_ron'], args['allowed_sellers']
    target = {'product_id': product_identity(url), 'max_price_ron': max_price_ron, 'allowed_sellers': allowed_sellers}
    html = await browser.fetch(url)
    offer, reason = choose(parse(html, browser.page.url)[0], target)
    await screenshot(browser, evidence, '1-product')
    if reason:
        return {'ok': False, 'step': 'product', 'detail': 'product page: ' + reason}
    stage = 'reading the displayed price'
    try:
        shown = await browser.page.locator('[data-test="main-price"]').first.inner_text(timeout=5000)
        if displayed_price(shown) != round(offer['price'], 2):
            return {'ok': False, 'step': 'product', 'detail': f'displayed price {shown.strip()!r} differs from offer data'}
        buttons = browser.page.locator('button[data-test="main-add-to-cart-button"]')
        if await buttons.count() != 1:
            return {'ok': False, 'step': 'product', 'detail': 'add-to-cart button missing or ambiguous'}
        offer_id = await buttons.get_attribute('data-offer-id')
        stage = 'scrolling to the add-to-cart button'
        await buttons.scroll_into_view_if_needed(timeout=5000)
        stage = 'clicking add to cart'
        async with browser.page.expect_response(lambda r: 'addtocart' in r.url.lower() and r.request.method == 'POST', timeout=15000) as info:
            await buttons.click(timeout=5000)
            stage = 'waiting for the add-to-cart request'
        response = await info.value
    except Exception as exc:
        if 'Timeout' not in type(exc).__name__:
            raise
        await screenshot(browser, evidence, '2-timeout')
        first = (str(exc).strip().splitlines() or [''])[0][:200]
        return {'ok': False, 'step': 'add', 'detail': f'timed out {stage}: {first}'}
    await browser.page.wait_for_timeout(1500)
    await screenshot(browser, evidence, '2-added')
    if response.status >= 400:
        return {'ok': False, 'step': 'add', 'detail': f'add-to-cart request returned HTTP {response.status}'}
    browser.status = None
    cart = await browser.page.goto(CART_URL, wait_until='domcontentloaded', timeout=30000)
    if cart is None or not emag_url(browser.page.url):
        raise AccessFailure('Cart page did not return a trusted eMAG document')
    check_access(await browser.page.content(), browser.status or cart.status, 'saved browser')
    # The cart page renders its items after load; wait for this product to appear.
    markers = [m for m in (target['product_id'], offer_id) if m]
    try:
        await browser.page.wait_for_function('markers => markers.some(m => document.body.innerHTML.includes(m))', arg=markers, timeout=15000)
    except Exception as exc:
        if transient_browser_error(exc) and 'Timeout' not in type(exc).__name__:
            raise
    cart_html = await browser.page.content()
    check_access(cart_html, browser.status or cart.status, 'saved browser')
    await screenshot(browser, evidence, '3-cart')
    if target['product_id'] not in cart_html and (not offer_id or offer_id not in cart_html):
        return {'ok': False, 'step': 'cart', 'detail': 'product not found in the cart after adding'}
    return {'ok': True, 'step': 'cart', 'offer_id': offer_id, 'price': offer['price'], 'seller': offer['seller'],
            'detail': f"in cart at {offer['price']:.2f} RON from {offer['seller']}"}


SNAPSHOT_PREFIXES = ('https://www.emag.ro/cart/', 'https://www.emag.ro/checkout')


async def snapshot(browser, args, evidence, memory=None):
    """Read-only look at a cart or checkout page for development. Never clicks or submits."""
    url = args.get('url')
    if url is not None:
        browser.status = None
        response = await browser.page.goto(url, wait_until='domcontentloaded', timeout=30000)
        if response is None or not emag_url(browser.page.url):
            raise AccessFailure('Snapshot page did not return a trusted eMAG document')
        await browser.page.wait_for_timeout(8000)
        check_access(await browser.page.content(), browser.status or response.status, 'saved browser')
    elif not emag_url(browser.page.url):
        raise ValueError('The browser is not on an eMAG page')
    await screenshot(browser, evidence, 'snapshot')
    html = await browser.page.content()
    return {'ok': True, 'url': browser.page.url, 'html': html[:8_000_000]}


# --- Confirm mode: verify the cart and checkout, then place the order only on the owner's tap ---

CHECKOUT_URL = 'https://www.emag.ro/cart/checkout'
PENDING_SECONDS = 15 * 60

READ_CART = '''() => {
  const text = s => ((document.querySelector(s) || {}).innerText || '').trim();
  const all = [...document.querySelectorAll('.cart-widget.cart-line')];
  // Loading placeholders share the cart-line class but have no product link yet.
  const lines = all.filter(l => l.querySelector('a.main-product-title')).map(l => ({
    offer_id: l.dataset.id || '',
    href: (l.querySelector('a.main-product-title') || {}).href || '',
    vendor: ((l.querySelector('.vendor-info a') || {}).textContent || '').trim(),
    qty: ((l.querySelector('[data-test="qtyValue"]') || {}).textContent || '').trim()}));
  return {lines, loading: all.length - lines.length, items: text('.order-summary-items-price'), total: text('[data-test="summaryTotal"]')};
}'''

READ_CHECKOUT = '''() => {
  const checked = n => { const e = document.querySelector(`input[name="${n}"]:checked`); return e ? e.value : null; };
  const text = s => ((document.querySelector(s) || {}).innerText || '').trim();
  const section = document.querySelector('[data-test="summary-section"]');
  const labelled = label => {
    let value = '';
    for (const d of (section ? section.querySelectorAll('div') : [])) {
      const own = d.textContent.trim();
      if (own.startsWith(label) && own.length < 80 && d.nextElementSibling) value = d.nextElementSibling.innerText.trim();
    }
    return value;
  };
  const token = checked('payment[card][token][token_id]');
  return {shipping_method: checked('shipping[method]'), pickup_point: text('[data-test="pointName"]'),
          payment_method: checked('payment[method]'),
          card_label: token ? text(`[data-tid="${token}"] .pm-select-main`) : '',
          products: labelled('Cost produse'), shipping: text('[data-test="summary-shipping-cost"]'),
          total: text('[data-test="summaryTotal"]'), submit_buttons: document.querySelectorAll('[data-test="summarySubmitBtn"]').length};
}'''


def check_cart(state, product_id, max_price_ron, allowed_sellers):
    """Return (product_price, None) when the cart holds only this product once, else (None, reason)."""
    lines = state.get('lines', [])
    if state.get('loading'):
        return None, 'cart page still loading'
    if len(lines) != 1:
        return None, f'cart has {len(lines)} lines; it must hold only this product'
    line = lines[0]
    if f'/pd/{product_id}/' not in line['href']:
        return None, 'cart holds a different product'
    if line['qty'] != '1':
        return None, f"cart quantity is {line['qty'] or 'unreadable'}, not 1"
    if allowed_sellers and line['vendor'] not in allowed_sellers:
        return None, f"cart seller {line['vendor'] or 'unreadable'} not allowed"
    items = displayed_price(state.get('items'))
    if items is None or items > max_price_ron:
        return None, f"cart product cost {state.get('items') or 'unreadable'} above limit"
    return items, None


def check_checkout(state, product_price, max_price_ron, expected):
    """Return (summary, None) when the checkout matches the private expectations, else (None, reason)."""
    if state.get('submit_buttons') != 1:
        return None, 'order button missing or ambiguous'
    products, shipping, total = (displayed_price(state.get(k)) for k in ('products', 'shipping', 'total'))
    if None in (products, total):
        return None, 'checkout summary unreadable'
    if products != product_price:
        return None, f'checkout product cost {products:.2f} differs from cart {product_price:.2f}'
    extras = round(total - products, 2)
    if extras < 0 or extras > expected.get('max_extra_ron', 25):
        return None, f"delivery and fees {extras:.2f} above the {expected.get('max_extra_ron', 25)} lei allowance"
    for key in ('shipping_method', 'payment_method'):
        if expected.get(key) and state.get(key) != expected[key]:
            return None, f"{key.replace('_', ' ')} is {state.get(key) or 'unset'}, expected {expected[key]}"
    if expected.get('pickup_point') and state.get('shipping_method') == 'personal' and expected['pickup_point'] not in state.get('pickup_point', ''):
        return None, 'pickup point differs from the expected one'
    if expected.get('card_last4'):
        card = re.search(r'[•*]{2,}\s*(\d{4})', state.get('card_label') or '')
        if not card or card[1] != expected['card_last4']:
            return None, 'selected card differs from the expected one'
    return {'products': products, 'shipping': shipping, 'extras': extras, 'total': total,
            'shipping_method': state.get('shipping_method'), 'payment_method': state.get('payment_method')}, None


async def open_and_read(browser, url, script, ready_selector):
    browser.status = None
    response = await browser.page.goto(url, wait_until='domcontentloaded', timeout=30000)
    if response is None or not emag_url(browser.page.url):
        raise AccessFailure('Page did not return a trusted eMAG document')
    check_access(await browser.page.content(), browser.status or response.status, 'saved browser')
    try:
        await browser.page.wait_for_selector(ready_selector, timeout=15000)
    except Exception as exc:
        if transient_browser_error(exc) and 'Timeout' not in type(exc).__name__:
            raise
    return await browser.page.evaluate(script)


async def verify_order(browser, args, evidence):
    cart = await open_and_read(browser, CART_URL, READ_CART, '.cart-widget.cart-line a.main-product-title')
    if cart.get('loading'):
        # Other lines may render a moment after the first one.
        await browser.page.wait_for_timeout(3000)
        cart = await browser.page.evaluate(READ_CART)
    await screenshot(browser, evidence, '4-cart-check')
    price, reason = check_cart(cart, args['product_id'], args['max_price_ron'], args['allowed_sellers'])
    if reason:
        return None, 'cart: ' + reason
    state = await open_and_read(browser, CHECKOUT_URL, READ_CHECKOUT, '[data-test="summary-section"][data-test-loading="false"]')
    await screenshot(browser, evidence, '5-checkout')
    summary, reason = check_checkout(state, price, args['max_price_ron'], args['expected'])
    return summary, reason and 'checkout: ' + reason


async def prepare_order(browser, args, evidence, memory):
    """Verify cart and checkout without clicking, and keep a one-time confirmation token."""
    memory.pop('pending', None)
    summary, reason = await verify_order(browser, args, evidence)
    if reason:
        return {'ok': False, 'step': 'verify', 'detail': reason}
    token = secrets.token_urlsafe(16)
    memory['pending'] = {'token': token, 'args': args, 'summary': summary, 'expires': time.time() + PENDING_SECONDS}
    return {'ok': True, 'step': 'awaiting_confirmation', 'token': token, 'summary': summary,
            'expires_in': PENDING_SECONDS, 'detail': f"ready to order at {summary['total']:.2f} RON total"}


async def pending_order(browser, args, evidence, memory):
    pending = memory.get('pending')
    if not pending or pending['expires'] < time.time():
        return {'ok': False, 'detail': 'no order is waiting for confirmation'}
    return {'ok': True, 'label': pending['args'].get('title'), 'summary': pending['summary'],
            'expires_in': int(pending['expires'] - time.time())}


async def place_order(browser, args, evidence, memory):
    """Re-verify, then click 'Trimite comanda' exactly once for a matching, unexpired token."""
    pending = memory.get('pending')
    if not pending or not secrets.compare_digest(pending['token'], args['token']):
        return {'ok': False, 'detail': 'confirmation is unknown or already used'}
    memory.pop('pending')  # One click per confirmation, whatever happens next.
    if pending['expires'] < time.time():
        return {'ok': False, 'detail': 'confirmation expired; the order was not placed'}
    summary, reason = await verify_order(browser, pending['args'], evidence)
    if reason:
        return {'ok': False, 'step': 'verify', 'detail': reason + '; the order was not placed'}
    if summary['total'] != pending['summary']['total']:
        return {'ok': False, 'step': 'verify', 'detail': f"total changed to {summary['total']:.2f}; the order was not placed"}
    await browser.page.locator('[data-test="summarySubmitBtn"]').click(timeout=5000)
    return await await_outcome(browser, evidence)


async def await_outcome(browser, evidence, wait_seconds=180):
    """After the click: wait for eMAG's confirmation, allowing time for 3-D Secure approval in the bank app."""
    deadline = time.time() + wait_seconds
    left_emag = False
    while time.time() < deadline:
        await browser.page.wait_for_timeout(2000)
        url = browser.page.url
        if not emag_url(url):
            left_emag = True  # Bank 3-D Secure page; the owner approves it in the bank app.
            continue
        if '/cart/checkout' in url:
            continue
        html = await browser.page.content()
        number = re.search(r'(?i)comand[aă][^<0-9]{0,40}?#?\s*(\d{6,12})', html)
        await screenshot(browser, evidence, '6-outcome')
        return {'ok': bool(number), 'step': 'placed' if number else 'unknown', 'order_number': number and number[1],
                'url': url, 'detail': f'order {number[1]} placed' if number else 'order page not recognised; check the eMAG app'}
    await screenshot(browser, evidence, '6-outcome')
    return {'ok': False, 'step': '3ds_timeout' if left_emag else 'unknown', 'url': browser.page.url,
            'detail': 'card approval not finished in time; check the bank and eMAG apps' if left_emag
            else 'no confirmation page appeared; check the eMAG app before trying again'}


READ_PROMOTIONS = '''() => [...new Set([...document.querySelectorAll('.js-vcr-voucher-placeholder, .js-vcr-vouchers-carousel')]
  .map(el => el.innerText.replace(/\\s+/g, ' ').trim()).filter(Boolean))]'''


async def read_promotions(browser, args, evidence, memory=None):
    """Read-only: open a product page, let its scripts fill the voucher box, and return what it shows."""
    html = await browser.fetch(args['url'])
    # Poll with evaluate: a page's content security policy can forbid wait_for_function's string evaluation.
    for _ in range(16):
        found = await browser.page.evaluate(
            "() => [...document.querySelectorAll('.js-vcr-voucher-placeholder')].some(el => el.innerText.trim())")
        if found:
            break
        await browser.page.wait_for_timeout(500)
    await screenshot(browser, evidence, 'promotions')
    # The HTML is the server-rendered page, so one read serves both the offer and its vouchers.
    return {'ok': True, 'html': html, 'vouchers': await browser.page.evaluate(READ_PROMOTIONS)}


def validate(name, data):
    """Check a step's arguments before the gateway takes the browser. Raises ValueError."""
    if name == 'add_to_cart':
        url, limit, sellers = data.get('url'), data.get('max_price_ron'), data.get('allowed_sellers', [])
        if not (isinstance(url, str) and emag_url(url) and '/pd/' in url):
            raise ValueError('An eMAG product URL is required.')
        if isinstance(limit, bool) or not isinstance(limit, (int, float)) or not 0 < limit < 1_000_000:
            raise ValueError('A positive price limit is required.')
        if not isinstance(sellers, list) or not all(isinstance(s, str) for s in sellers):
            raise ValueError('allowed_sellers must be a list of names.')
        return {'url': url, 'max_price_ron': float(limit), 'allowed_sellers': sellers, 'label': product_identity(url)}
    if name == 'snapshot':
        url = data.get('url')
        if url is not None and not (isinstance(url, str) and url.startswith(SNAPSHOT_PREFIXES)):
            raise ValueError('Snapshots are limited to cart and checkout pages.')
        return {'url': url, 'label': 'snapshot'}
    if name == 'prepare_order':
        base = validate('add_to_cart', data)
        expected = data.get('expected', {})
        if not isinstance(expected, dict):
            raise ValueError('expected must be an object.')
        allowed = {'shipping_method': ('personal', 'courier'), 'payment_method': ('card', 'numerar', 'ropay')}
        for key, values in allowed.items():
            if expected.get(key) is not None and expected[key] not in values:
                raise ValueError(f'{key} must be one of {", ".join(values)}.')
        if expected.get('card_last4') is not None and not re.fullmatch(r'\d{4}', str(expected['card_last4'])):
            raise ValueError('card_last4 must be four digits.')
        if expected.get('pickup_point') is not None and not (isinstance(expected['pickup_point'], str) and 0 < len(expected['pickup_point']) <= 120):
            raise ValueError('pickup_point must be text.')
        extra = expected.get('max_extra_ron', 25)
        if isinstance(extra, bool) or not isinstance(extra, (int, float)) or not 0 <= extra <= 200:
            raise ValueError('max_extra_ron must be between 0 and 200.')
        title = data.get('title', '')
        if not isinstance(title, str) or len(title) > 120:
            raise ValueError('title must be short text.')
        return {**base, 'product_id': product_identity(base['url']), 'title': title,
                'expected': {**{k: expected.get(k) for k in ('shipping_method', 'payment_method', 'card_last4', 'pickup_point')},
                             'max_extra_ron': float(extra)}}
    if name == 'place_order':
        token = data.get('token')
        if not isinstance(token, str) or not 10 <= len(token) <= 64:
            raise ValueError('A confirmation token is required.')
        return {'token': token, 'label': 'order'}
    if name == 'read_promotions':
        url = data.get('url')
        if not (isinstance(url, str) and emag_url(url) and '/pd/' in url):
            raise ValueError('An eMAG product URL is required.')
        return {'url': url.split('?')[0], 'label': 'promotions-' + product_identity(url)}
    if name == 'pending_order':
        return {'label': 'pending'}
    raise ValueError('Unknown buying step.')


STEPS = {'add_to_cart': add_to_cart, 'snapshot': snapshot, 'prepare_order': prepare_order,
         'pending_order': pending_order, 'place_order': place_order, 'read_promotions': read_promotions}
