"""Armed buy targets: fast product checks and add-to-cart through the saved browser."""
import json
import random
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from .errors import AccessFailure, PageCoverageFailure
from .history import product_identity, record

MODES = ('notify', 'cart', 'confirm')
CART_URL = 'https://www.emag.ro/cart/products'


class TargetError(ValueError):
    pass


def settings(config):
    buy = config.get('buy', {})
    targets_file = buy.get('targets_file')
    status_file = buy.get('status_file') or (str(Path(targets_file).expanduser().with_name('sprint-status.json')) if targets_file else None)
    return {'targets_file': targets_file, 'status_file': status_file, 'sprint_interval_seconds': buy.get('sprint_interval_seconds', 30),
            'max_carts_per_day': buy.get('max_carts_per_day', 2), 'idle_check_seconds': buy.get('idle_check_seconds', 60),
            'slow_check_hours': max(1, buy.get('slow_check_hours', 6))}


def moment(value, zone):
    if value is None:
        return None
    if not isinstance(value, str):
        raise TargetError('Arming times must be ISO 8601 text.')
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise TargetError('Arming times must be ISO 8601 text.') from None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=zone)


def validate(target, zone):
    if not isinstance(target, dict):
        raise TargetError('A buy target must be an object.')
    ident = target.get('id')
    if not isinstance(ident, str) or not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,63}', ident):
        raise TargetError('Buy target id must be lowercase letters, digits and dashes.')
    url = target.get('product_url')
    if not isinstance(url, str) or not re.fullmatch(r'https://(www\.)?emag\.ro/[^?#\s]*/pd/[A-Z0-9]+/?', url):
        raise TargetError(f'{ident}: product_url must be an eMAG product link (…/pd/CODE/).')
    price = target.get('max_price_ron')
    if price is None and target.get('enabled', True) is not False:
        raise TargetError(f'{ident}: a price limit is needed to buy; only Wishlist and Paused products can go without one.')
    if price is not None and (isinstance(price, bool) or not isinstance(price, (int, float)) or not 0 < price < 1_000_000):
        raise TargetError(f'{ident}: max_price_ron must be a positive number.')
    sellers = target.get('allowed_sellers', [])
    if not isinstance(sellers, list) or not all(isinstance(s, str) and s for s in sellers):
        raise TargetError(f'{ident}: allowed_sellers must be a list of seller names.')
    if target.get('condition', 'new') != 'new':
        raise TargetError(f'{ident}: only new products can be bought.')
    if target.get('quantity', 1) != 1:
        raise TargetError(f'{ident}: quantity must be 1.')
    if target.get('mode', 'notify') not in MODES:
        raise TargetError(f'{ident}: mode must be one of {", ".join(MODES)}.')
    interval = target.get('interval_minutes')
    if interval is not None and (isinstance(interval, bool) or not isinstance(interval, int) or not 60 <= interval <= 1440):
        raise TargetError(f'{ident}: interval_minutes must be between 60 and 1440, or empty for about every 30 seconds.')
    slow = target.get('slow_check', False)
    if not isinstance(slow, bool):
        raise TargetError(f'{ident}: slow_check must be true or false.')
    resealed = target.get('resealed', False)
    if not isinstance(resealed, bool):
        raise TargetError(f'{ident}: resealed must be true or false.')
    resealed_limit = target.get('resealed_max_price_ron', price)
    if resealed_limit is not None and (isinstance(resealed_limit, bool) or not isinstance(resealed_limit, (int, float))
                                       or not 0 < resealed_limit < 1_000_000):
        raise TargetError(f'{ident}: resealed_max_price_ron must be a positive number.')
    start, end = moment(target.get('armed_from'), zone), moment(target.get('armed_until'), zone)
    if start and end and end <= start:
        raise TargetError(f'{ident}: armed_until must be after armed_from.')
    return {'id': ident, 'label': target.get('label') or ident, 'product_url': url.split('?')[0],
            'product_id': product_identity(url), 'max_price_ron': None if price is None else float(price), 'allowed_sellers': sellers,
            'mode': target.get('mode', 'notify'), 'enabled': target.get('enabled', True) is True,
            'armed_from': start, 'armed_until': end, 'resealed': resealed, 'resealed_max_price_ron': None if resealed_limit is None else float(resealed_limit),
            'slow_check': slow, 'interval_minutes': interval}


def private_file(config):
    path = settings(config)['targets_file']
    if not path:
        return {'targets': []}
    try:
        private = json.loads(Path(path).expanduser().read_text())
    except FileNotFoundError:
        return {'targets': []}
    if not isinstance(private, dict) or not isinstance(private.get('targets'), list):
        raise TargetError('Buy targets file must contain {"targets": [...]}.')
    return private


def checkout_expectations(config):
    """Private delivery, payment and allowance expectations checked on the checkout page."""
    expected = private_file(config).get('checkout', {})
    if not isinstance(expected, dict):
        raise TargetError('checkout must be an object.')
    return expected


def load_targets(config, *, include_paused=False):
    zone = ZoneInfo(config['timezone'])
    private = private_file(config)
    if private.get('paused') and not include_paused:
        return []  # Pause all buying: no checks, no carts, no orders.
    raw = list(config.get('buy_targets', [])) + private['targets']
    targets = [validate(t, zone) for t in raw]
    if len({t['id'] for t in targets}) != len(targets):
        raise TargetError('Buy target ids must be unique.')
    return targets


def armed(target, now):
    return (target['enabled'] and (target['armed_from'] is None or target['armed_from'] <= now)
            and (target['armed_until'] is None or now <= target['armed_until']))


def arm_key(target):
    # A new window or price limit re-arms a target that was already carted.
    start = target['armed_from'].isoformat() if target['armed_from'] else ''
    return f"{target['id']}|{start}|{'any' if target['max_price_ron'] is None else format(target['max_price_ron'], '.2f')}"


def choose(offers, target):
    """Return (offer, None) for the one offer allowed to trigger, else (None, reason)."""
    matching = [o for o in offers if product_identity(o['url']) == target['product_id']]
    if not matching:
        return None, 'product offer not found on page'
    if len(matching) > 1:
        return None, 'several offers on page; refusing to guess'
    offer = matching[0]
    if offer['currency'] != 'RON':
        return None, 'currency unconfirmed or not RON'
    if offer['stock'] != 'InStock':
        return None, 'out of stock'
    if offer['condition'] != 'NewCondition':
        return None, 'new condition unconfirmed'
    if target['allowed_sellers'] and offer['seller'] not in target['allowed_sellers']:
        return None, 'seller not allowed'
    if target['max_price_ron'] is not None and offer['price'] > target['max_price_ron']:
        return None, 'above limit'
    return offer, None


def initialize(db):
    db.execute('''CREATE TABLE IF NOT EXISTS buy_events (
        id INTEGER PRIMARY KEY, target_id TEXT NOT NULL, arm_key TEXT NOT NULL, product_id TEXT NOT NULL,
        price REAL, seller TEXT, action TEXT NOT NULL, detail TEXT, created TEXT NOT NULL)''')
    db.execute('CREATE INDEX IF NOT EXISTS buy_events_arm ON buy_events(arm_key, action)')
    db.execute('''CREATE TABLE IF NOT EXISTS buy_checks (
        target_id TEXT PRIMARY KEY, checked TEXT NOT NULL, outcome TEXT, price REAL, resealed TEXT)''')
    db.commit()


def log(db, target, action, offer=None, detail=None, now=None):
    db.execute('INSERT INTO buy_events (target_id,arm_key,product_id,price,seller,action,detail,created) VALUES (?,?,?,?,?,?,?,?)',
               (target['id'], arm_key(target), target['product_id'], offer and offer['price'], offer and offer['seller'],
                action, detail, (now or datetime.now(timezone.utc)).isoformat()))
    db.commit()


def last(db, target, actions):
    marks = ','.join('?' * len(actions))
    return db.execute(f'SELECT price, action FROM buy_events WHERE arm_key=? AND action IN ({marks}) ORDER BY id DESC LIMIT 1',
                      (arm_key(target), *actions)).fetchone()


def carts_since(db, since):
    return db.execute("SELECT COUNT(*) FROM buy_events WHERE action='carted' AND created>=?", (since.isoformat(),)).fetchone()[0]


def resealed_offers(html, url, name=''):
    """eMAG's "Resigilate" offers on a product page. They are not in the page's structured data."""
    found = []
    blocks = re.split(r'(?=<div[^>]+class="[^"]*panel-resealed-products[^"]*")', html)[1:]
    for block in blocks:
        block = block[:20000]
        offer_id = re.search(r'data-offer-id="(\d+)"', block)
        price = re.search(r'class="[^"]*product-new-price[^"]*">\s*([\d.]+)\s*<sup>\s*<small[^>]*>,</small>\s*(\d{2})', block)
        if not offer_id or not price:
            continue
        grade = re.search(r'class="po-text-small text-muted">\s*([^<]{1,200}?)\s*<', block)
        seller = re.search(r'V[âa]ndut [șs]i livrat de\s*<strong>\s*([^<]{1,80}?)\s*</strong>', block)
        found.append({'name': (name + ' — resigilat: ' if name else 'Resigilat: ') + (grade[1] if grade else 'grade unknown'),
                      'price': round(int(price[1].replace('.', '')) + int(price[2]) / 100, 2), 'currency': 'RON',
                      'url': url, 'seller': seller[1] if seller else 'eMAG', 'stock': 'InStock', 'condition': 'Resealed',
                      'offer_id': offer_id[1], 'grade': grade[1] if grade else None})
    return found


def resealed_alert(config, db, target, resealed, new_offer, *, notify, now):
    """Push each grade at or under the resealed limit; again only when it gets cheaper."""
    sent = []
    for offer in resealed:
        # Without a resealed limit (a Wishlist entry with no price), resealed offers do not alert.
        if target['resealed_max_price_ron'] is None or offer['price'] > target['resealed_max_price_ron']:
            continue
        previous = db.execute("SELECT MIN(price) FROM buy_events WHERE arm_key=? AND action='resealed_notified' AND detail=?",
                              (arm_key(target), offer['offer_id'])).fetchone()[0]
        if previous is not None and offer['price'] >= previous:
            continue
        new = f", new {new_offer['price']:.2f}" if new_offer else ''
        notify(config, f"Resealed: {target['label']} at {offer['price']:.2f} RON{new}",
               f"{offer['grade'] or 'Grade not shown'}. Seller {offer['seller']} (limit {target['resealed_max_price_ron']:.2f}).",
               target['product_url'] + '#resigilate', priority=4)
        log(db, target, 'resealed_notified', offer, offer['offer_id'], now)
        sent.append(offer['offer_id'])
    return sent


def record_if_changed(db, offers, now):
    # A 30-second loop must not write thousands of identical history rows.
    fresh = []
    for offer in offers:
        # New and resealed offers (one per grade) from the same seller are separate series.
        row = db.execute('SELECT price, stock, observed FROM price_history WHERE product_id=? AND seller IS ? AND condition IS ? AND name IS ? '
                         'ORDER BY id DESC LIMIT 1',
                         (product_identity(offer['url']), offer['seller'], offer['condition'], offer['name'])).fetchone()
        if (not row or row[0] != offer['price'] or row[1] != offer['stock']
                or datetime.fromisoformat(row[2]) < now - timedelta(hours=1)):
            fresh.append(offer)
    if fresh:
        record(db, fresh, source='product', observed=now.isoformat())


def act(config, db, target, offer, *, cart, notify, now, prepare=None, confirm_origin=None):
    """Notify, add to cart or prepare an order once per arming; a failed attempt falls back to alerts only."""
    label, price = target['label'], f"{offer['price']:.2f} RON"
    limit = f"limit {target['max_price_ron']:.2f}"
    done = last(db, target, ('carted', 'cart_failed'))
    if target['mode'] in ('cart', 'confirm') and not done:
        day_start = now.astimezone(ZoneInfo(config['timezone'])).replace(hour=0, minute=0, second=0, microsecond=0)
        # Over the daily limit, a cart target only alerts.
        if carts_since(db, day_start) < settings(config)['max_carts_per_day']:
            result = cart(target, offer)
            if result.get('ok') and target['mode'] == 'confirm':
                log(db, target, 'carted', offer, result.get('detail'), now)
                return confirm(config, db, target, offer, prepare=prepare, notify=notify, origin=confirm_origin, now=now)
            if result.get('ok'):
                log(db, target, 'carted', offer, result.get('detail'), now)
                notify(config, f'In cart: {label}', f"{offer['name']}\n{price} ({limit}), seller {offer['seller']}.\nOpen the cart in the eMAG app to finish.", CART_URL, priority=5)
                return 'carted'
            log(db, target, 'cart_failed', offer, result.get('detail'), now)
            notify(config, f'Could not add to cart: {label}', f"{price} ({limit}). Stopped at: {result.get('detail') or 'unknown step'}.\nBuy it by hand.", target['product_url'], priority=5)
            return 'cart_failed'
    if done and done[1] == 'carted':
        return 'already_carted'
    previous = last(db, target, ('notified',))
    if previous and previous[0] is not None and offer['price'] >= previous[0]:
        return 'already_notified'
    notify(config, f'Buy now: {label}', f"{offer['name']}\n{price} ({limit}), seller {offer['seller']}.", target['product_url'], priority=5)
    log(db, target, 'notified', offer, None, now)
    return 'notified'


def confirm(config, db, target, offer, *, prepare, notify, origin, now):
    """After a verified cart: check the checkout and push a one-tap confirmation, never placing the order here."""
    result = prepare(target, checkout_expectations(config))
    if not result.get('ok'):
        log(db, target, 'prepare_failed', offer, result.get('detail'), now)
        notify(config, f"In cart, checkout check failed: {target['label']}",
               f"{offer['price']:.2f} RON. {result.get('detail') or 'Unknown step'}.\nFinish it in the eMAG app.", CART_URL, priority=5)
        return 'prepare_failed'
    summary = result['summary']
    link = f"{origin()}/?order={result['token']}"
    log(db, target, 'awaiting_confirmation', offer, f"total {summary['total']:.2f}", now)
    notify(config, f"Place order: {target['label']} at {summary['total']:.2f} RON",
           f"{offer['name']}\nProduct {summary['products']:.2f} + delivery and fees {summary['extras']:.2f} = {summary['total']:.2f} RON "
           f"(limit {target['max_price_ron']:.2f}). Seller {offer['seller']}.\nTap to review and place the order; expires in 15 minutes.",
           link, priority=5, actions=[{'action': 'view', 'label': 'Review and place order', 'url': link, 'clear': True}])
    return 'awaiting_confirmation'


def sprint_once(config, db, targets, *, fetch, parse, cart, notify, live, now=None, prepare=None, confirm_origin=None):
    now = now or datetime.now(timezone.utc)
    results = []
    for target in [t for t in targets if armed(t, now)]:
        try:
            html = fetch(target['product_url'])
        except PageCoverageFailure:
            results.append({'target': target['id'], 'outcome': 'unreadable page', 'price': None})
            continue
        offers, _ = parse(html, target['product_url'])
        mine = [o for o in offers if product_identity(o['url']) == target['product_id']]
        resealed = resealed_offers(html, target['product_url'], mine[0]['name'] if len(mine) == 1 else '') if target['resealed'] else []
        record_if_changed(db, offers + resealed, now)
        offer, reason = choose(offers, target)
        outcome = reason or ('eligible' if not live else act(config, db, target, offer, cart=cart, notify=notify, now=now,
                                                              prepare=prepare, confirm_origin=confirm_origin))
        result = {'target': target['id'], 'outcome': outcome, 'price': offer and offer['price']}
        if target['resealed']:
            result['resealed'] = [{'price': o['price'], 'grade': o['grade']} for o in resealed]
            if live:
                result['resealed_alerts'] = len(resealed_alert(config, db, target, resealed, mine[0] if len(mine) == 1 else None,
                                                               notify=notify, now=now))
        results.append(result)
    return results


def fast(target, now):
    """Armed and without a slow pace: checked about every 30 seconds."""
    return armed(target, now) and not target.get('interval_minutes')


def slow_due(db, targets, now, hours):
    """Products on a slow pace whose check is due, oldest first: armed ones with interval_minutes act at
    your price; unarmed wishlist ones only alert."""
    due = []
    for target in targets:
        if armed(target, now):
            if not target.get('interval_minutes'):
                continue
            interval = timedelta(minutes=target['interval_minutes'])
        elif target['slow_check']:
            interval = timedelta(hours=hours)
        else:
            continue
        row = db.execute('SELECT checked FROM buy_checks WHERE target_id=?', (target['id'],)).fetchone()
        last = datetime.fromisoformat(row[0]) if row else None
        if last is None or last <= now - interval:
            due.append((last or datetime.min.replace(tzinfo=timezone.utc), target))
    return [target for _, target in sorted(due, key=lambda item: item[0])]


def slow_once(config, db, target, *, fetch, parse, notify, live, now=None):
    """One wishlist check: record prices and alert at your price. Never adds to the cart."""
    now = now or datetime.now(timezone.utc)
    try:
        html = fetch(target['product_url'])
    except PageCoverageFailure:
        html = None
    offers = parse(html, target['product_url'])[0] if html else []
    mine = [o for o in offers if product_identity(o['url']) == target['product_id']]
    resealed = resealed_offers(html, target['product_url'], mine[0]['name'] if len(mine) == 1 else '') if html and target['resealed'] else []
    record_if_changed(db, offers + resealed, now)
    offer, reason = choose(offers, target) if html else (None, 'unreadable page')
    outcome = reason or 'eligible'
    if live and offer:
        previous = last(db, target, ('wishlist_notified',))
        if target['max_price_ron'] is None:
            # No limit: alert when the price drops below every earlier reading of this product, new and in stock.
            low = db.execute("SELECT MIN(price) FROM price_history WHERE product_id=? AND condition='NewCondition' "
                             "AND stock='InStock' AND observed<?", (target['product_id'], now.isoformat())).fetchone()[0]
            due = low is not None and offer['price'] < low and (previous is None or previous[0] is None or offer['price'] < previous[0])
            title, detail = f"Wishlist new low: {target['label']}", f"lowest seen so far was {low:.2f}" if low is not None else ''
        else:
            due = previous is None or previous[0] is None or offer['price'] < previous[0]
            title, detail = f"Wishlist at your price: {target['label']}", f"limit {target['max_price_ron']:.2f}"
        if due:
            notify(config, title, f"{offer['name']}\n{offer['price']:.2f} RON ({detail}), seller {offer['seller']}.\n"
                   'On the wishlist, so nothing was added to the cart. Choose a Buy status in Pândar to buy.', target['product_url'], priority=3)
            log(db, target, 'wishlist_notified', offer, None, now)
            outcome = 'wishlist alert sent'
    if live and resealed:
        resealed_alert(config, db, target, resealed, mine[0] if len(mine) == 1 else None, notify=notify, now=now)
    # Every attempt counts, so an unreadable page waits for the next slot instead of retrying in a loop.
    db.execute('INSERT OR REPLACE INTO buy_checks VALUES (?,?,?,?,?)',
               (target['id'], now.isoformat(), outcome, offer['price'] if offer else (mine[0]['price'] if len(mine) == 1 else None),
                json.dumps([{'price': o['price'], 'grade': o['grade']} for o in resealed])))
    db.commit()
    return {'target': target['id'], 'outcome': outcome, 'price': offer['price'] if offer else (mine[0]['price'] if len(mine) == 1 else None),
            'resealed': [{'price': o['price'], 'grade': o['grade']} for o in resealed]}


def remember_check(db, result, now):
    db.execute('INSERT OR REPLACE INTO buy_checks VALUES (?,?,?,?,?)',
               (result['target'], now.isoformat(), result['outcome'], result.get('price'), json.dumps(result.get('resealed', []))))
    db.commit()


def write_status(config, payload):
    """Last pass per target, for the dashboard. Best effort: never stops the loop."""
    path = settings(config)['status_file']
    if not path:
        return
    try:
        from .configuration import write_private_json
        path = Path(path).expanduser()
        write_private_json(path, {'updated': datetime.now(timezone.utc).isoformat(), **payload}, prefix='.sprint-status-')
    except (OSError, ValueError, TypeError) as exc:
        print(f'Could not write sprint status: {exc}', file=sys.stderr, flush=True)


def run_sprint(config_path, db, *, load_config, fetch, parse, ready, cart, notify, live, once=False, prepare=None, confirm_origin=None):
    initialize(db)
    waiting, retry_delay = False, 30
    while True:
        config = load_config(config_path)
        options = settings(config)
        now = datetime.now(timezone.utc)
        everything = load_targets(config)
        targets = [t for t in everything if fast(t, now)]
        slow = slow_due(db, everything, now, options['slow_check_hours'])
        if not targets and not slow:
            write_status(config, {'armed': 0, 'paused': bool(private_file(config).get('paused')), 'results': []})
            if once:
                print(json.dumps({'event': 'sprint', 'armed': 0}), flush=True)
                return 0
            time.sleep(options['idle_check_seconds'])
            continue
        try:
            browser_ready = ready()
        except (ValueError, OSError, KeyError):
            browser_ready = False
        if not browser_ready:
            if not waiting:
                print('Sprint paused for the private browser handoff; no eMAG requests until validation.', flush=True)
                write_status(config, {'armed': len(targets), 'paused': False, 'waiting_for_browser': True, 'results': []})
            waiting = True
            time.sleep(10)
            continue
        waiting = False
        try:
            results = sprint_once(config, db, targets, fetch=fetch, parse=parse, cart=cart, notify=notify, live=live,
                                  prepare=prepare, confirm_origin=confirm_origin) if targets else []
            # At most one slow-paced product per pass keeps those checks spread out.
            checked = None
            if slow and armed(slow[0], now):
                # Passive monitoring: the same checks and actions as the fast pace, just rarely.
                checked = sprint_once(config, db, slow[0:1], fetch=fetch, parse=parse, cart=cart, notify=notify, live=live,
                                      prepare=prepare, confirm_origin=confirm_origin, now=now)[0]
                remember_check(db, checked, now)
            elif slow:
                checked = slow_once(config, db, slow[0], fetch=fetch, parse=parse, notify=notify, live=live)
            retry_delay = 30
            print(json.dumps({'event': 'sprint', 'armed': len(targets), 'results': results, 'slow': checked}, ensure_ascii=False), flush=True)
            write_status(config, {'armed': len(targets), 'paused': False, 'results': results})
        except AccessFailure as exc:
            if not exc.retryable:
                print('Browser needs human attention; the sprint waits for validation.', file=sys.stderr, flush=True)
                continue
            print(f'Temporary browser connection failure; retrying in {retry_delay}s.', flush=True)
            time.sleep(retry_delay)
            retry_delay = min(retry_delay * 2, 300)
            continue
        except (ValueError, OSError) as exc:
            # Gateway or ntfy trouble: report it, keep the service alive, try again later.
            print(f'Sprint pass failed: {type(exc).__name__}: {exc}', file=sys.stderr, flush=True)
            if once:
                return 1
            time.sleep(60)
            continue
        if once:
            return 0
        interval = max(15, options['sprint_interval_seconds']) if targets else options['idle_check_seconds']
        time.sleep(interval * random.uniform(0.8, 1.2))
