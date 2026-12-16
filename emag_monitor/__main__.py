import argparse
import fcntl
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urljoin, urlparse
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo
from .errors import AccessFailure
from .configuration import load_config


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.scripts = []
        self.links = set()
        self.current = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'script' and attrs.get('type', '').lower() == 'application/ld+json':
            self.current = ''
        if tag == 'a' and '/pd/' in attrs.get('href', ''):
            self.links.add(urljoin('https://www.emag.ro', attrs['href']).split('?')[0])

    def handle_data(self, data):
        if self.current is not None:
            self.current += data

    def handle_endtag(self, tag):
        if tag == 'script' and self.current is not None:
            self.scripts.append(self.current)
            self.current = None


def emag_url(url):
    p = urlparse(url)
    return p.scheme == 'https' and p.hostname in ('emag.ro', 'www.emag.ro') and not p.username and not p.password


def emag_listing_url(url):
    if not emag_url(url):
        return False
    path = urlparse(url).path.rstrip('/')
    return path.startswith('/search/') or path.endswith('/c')


def check_access(html, status, backend, *, structured=False):
    lowered = html.lower()
    challenge = any(marker in lowered for marker in (
        'cf-chl-', 'g-recaptcha', 'verify you are human', 'access denied',
        'awswaf', 'captcha-sdk.awswaf.com', '<title>emag captcha',
    ))
    visible_captcha = bool(re.search(r'<title[^>]*>[^<]*captcha|<(?:div|iframe|form)[^>]+(?:class|id)=["\'][^"\']*(?:g-recaptcha|awswaf-captcha|captcha-container|captcha-form)', lowered))
    challenge = challenge or visible_captcha
    if challenge and structured and status == 200 and not visible_captcha:
        challenge = False
    if challenge or status >= 400:
        kind = 'captcha' if visible_captcha else ('verification' if challenge else 'http')
        description = 'visible CAPTCHA' if visible_captcha else ('access verification' if challenge else 'access failure')
        raise AccessFailure(f'{backend}: HTTP {status}; {description}; no bypass attempted',
                            retryable=not challenge and status in (408, 429, 500, 502, 503, 504),kind=kind)


def fetch(url, backend='http'):
    if not emag_url(url):
        raise ValueError('Only HTTPS eMAG URLs are accepted')
    if backend == 'handoff':
        from .handoff_client import BrowserUnavailable, fetch as saved_browser_fetch
        try:
            return saved_browser_fetch(url)
        except BrowserUnavailable as exc:
            raise AccessFailure(str(exc), retryable=exc.retryable) from None
    if backend == 'browser':
        try:
            from playwright.sync_api import sync_playwright, Error as BrowserError
        except ImportError:
            raise ValueError('Browser backend requires Playwright; see README') from None
        try:
            return browser_fetch(url, sync_playwright)
        except BrowserError:
            raise ValueError('Browser fetch failed; check browser installation, network access or site challenge') from None
    return http_fetch(url)


def browser_fetch(url, sync_playwright):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page(locale='ro-RO')
            response = page.goto(url, wait_until='domcontentloaded', timeout=30000)
            if response is None:
                raise AccessFailure('browser: no navigation response')
            if not emag_url(page.url):
                raise ValueError('Unexpected redirect outside eMAG')
            html = page.content()
            check_access(html, response.status, 'browser')
            return html
        finally:
            browser.close()


def http_fetch(url):
    req = Request(url, headers={'User-Agent': 'pandar/0.1', 'Accept': 'text/html'})
    try:
        response = urlopen(req, timeout=25)
    except HTTPError as exc:
        response = exc
    with response:
        if not emag_url(response.url):
            raise AccessFailure('Unexpected redirect outside eMAG')
        body = response.read(8_000_001)
        if len(body) > 8_000_000:
            raise ValueError('Page exceeds size limit')
        html = body.decode('utf-8', errors='replace')
        check_access(html, response.status, 'http')
    return html


def nodes(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from nodes(child)
    elif isinstance(value, list):
        for child in value:
            yield from nodes(child)


def installed_ram_property(properties):
    capacities = set()
    for prop in properties:
        if not isinstance(prop, dict):
            continue
        key = str(prop.get('name', '')).lower().strip()
        if key not in ('memorie ram', 'capacitate memorie ram', 'capacitate ram', 'installed ram', 'ram instalata', 'ram instalată'):
            continue
        value = str(prop.get('value', ''))
        match = re.fullmatch(r'\s*(\d+)\s*gb\s*', value, re.I)
        if match:
            capacities.add(int(match[1]))
    return capacities.pop() if len(capacities) == 1 else None


def parse(html, source):
    page = Page()
    page.feed(html)
    offers = []
    for script in page.scripts:
        try:
            data = json.loads(script)
        except ValueError:
            continue
        for product in nodes(data):
            types = product.get('@type', [])
            if isinstance(types, str):
                types = [types]
            if 'Product' not in types:
                continue
            raw = product.get('offers', [])
            raw = raw if isinstance(raw, list) else [raw]
            for offer in raw:
                if not isinstance(offer, dict) or 'price' not in offer:
                    continue
                try:
                    price = float(offer['price'])
                except (ValueError, TypeError):
                    continue
                if not 0 < price < float('inf'):
                    continue
                seller = offer.get('seller', {})
                brand = product.get('brand', {})
                props = product.get('additionalProperty', [])
                props = props if isinstance(props, list) else [props]
                specs = ' '.join(str(p.get('name', '')) + ' ' + str(p.get('value', '')) for p in props if isinstance(p, dict))
                offers.append({
                    'name': product.get('name', ''), 'price': price,
                    'currency': offer.get('priceCurrency'),
                    'url': urljoin(source, offer.get('url') or product.get('url') or source),
                    'seller': seller.get('name', '') if isinstance(seller, dict) else seller,
                    'brand': brand.get('name', '') if isinstance(brand, dict) else brand,
                    'stock': str(offer.get('availability', '')).rsplit('/', 1)[-1],
                    'condition': str(offer.get('itemCondition', product.get('itemCondition', ''))).rsplit('/', 1)[-1],
                    'specs': specs,
                    'installed_ram_gb': installed_ram_property(props),
                })
    return offers, sorted(page.links)


def installed_ram_title(name):
    """Match RAM capacity qualifiers locally; CPU boost wording is unrelated."""
    text = name.lower()
    patterns = (r'\b(\d+)\s*gb\s+(?:de\s+)?ram\b',
                r'(?:memorie\s+ram|\bram)\s*[:=]?\s*(\d+)\s*gb\b')
    supported = r'(?:suport[aă]?|supports?|p[aâ]n[ăa]\s+la|maxim(?:um|a|ă)?|up\s+to)\s*[:=]?\s*$'
    for pattern in patterns:
        for match in re.finditer(pattern, text):
            if re.search(supported, text[:match.start()]):
                continue
            if re.match(r'\s*(?:maxim(?:um|a|ă)?|supported|suportat[aă]?)\b', text[match.end():]):
                continue
            return int(match[1])
    return None


def folding_style(name):
    """Recognize flexible-screen smartphone families, not any hinged feature phone."""
    name = name.lower().replace('-', ' ')
    book = (r'\bgalaxy\s+z\s*fold\s*\d|\bpixel(?:\s+\d+)?(?:\s+pro)?\s+fold\b|'
            r'\bhonor\s+magic\s*v\d|\bhuawei\s+mate\s*x\d|\boppo\s+find\s*n\d(?!\s*flip)|'
            r'\boneplus\s+open\b|\bxiaomi\s+mix\s+fold\b|\bvivo\s+x\s*fold\b|'
            r'\bphantom\s+v\s*fold\b')
    flip = (r'\bgalaxy\s+z\s*flip\s*\d|\bmotorola\s+razr\b(?!\s*(?:v3|v8|v9)\b)|'
            r'\boppo\s+find\s*n\d\s*flip\b|\bxiaomi\s+(?:mix\s+)?flip\b|'
            r'\bvivo\s+x\s*flip\b|\bhuawei\s+(?:pocket|pura\s*x)\b|'
            r'\bphantom\s+v\s*flip\b|\bnubia\s+flip\b')
    # Check Flip first because some families share a name prefix with book models.
    if re.search(flip, name):
        return 'clamshell'
    if re.search(book, name):
        return 'book'
    return None


def evaluate(offer, watch, config, baseline=None):
    defaults, filters = config['defaults'], watch['filters']
    name = offer['name'].lower()
    text = name + ' ' + offer.get('specs', '').lower()
    if not emag_url(offer['url']):
        return 'untrusted product URL'
    if offer['currency'] != 'RON':
        return 'currency unconfirmed or not RON'
    if config['monitoring'].get('notify_only_when_in_stock', True) and offer['stock'] != 'InStock':
        return 'stock unavailable or unconfirmed'
    if defaults.get('condition') == 'new' and offer['condition'] != 'NewCondition':
        return 'new condition unconfirmed'
    sellers = defaults.get('allowed_sellers', [])
    if sellers and offer['seller'] not in sellers:
        return 'seller not allowed'
    if filters.get('exclude_accessories') and re.search(r'\b(husa|husă|carcasa|carcasă|folie|filtru|filtre|accesoriu|accesorii|incarcator|încărcător|baterie|suport|cover|case|charger|balama|balamă|hinge)\b', name):
        return 'possible accessory'
    brand = filters.get('brand')
    if brand and brand.lower() not in name + ' ' + offer.get('brand', '').lower():
        return 'brand mismatch'
    if filters.get('model') and not re.search(r'\b' + re.escape(filters['model'].lower()) + r'\b', name):
        return 'model mismatch'
    if filters.get('model_family') and filters['model_family'].lower() not in name:
        return 'model family mismatch'
    if any(m.lower() in name for m in filters.get('exclude_model_families', [])):
        return 'excluded model family'
    if filters.get('product_type') == 'vacuum_cleaner' and not re.search(r'aspirator|vacuum', name):
        return 'vacuum type unconfirmed'
    if filters.get('product_type') == 'smartphone' and not re.search(r'telefon|smartphone', name):
        return 'phone type unconfirmed'
    if filters.get('foldable'):
        style = folding_style(name)
        if style not in filters.get('fold_styles', ['book', 'clamshell']):
            return 'foldable smartphone family/style unconfirmed'
    if filters.get('product_type') == 'computer':
        if not re.search(r'mini\s*[- ]?(pc|server)|mini\s*calculator', name):
            return 'mini computer type unconfirmed'
        if not filters.get('allow_barebones', False) and 'barebone' in text:
            return 'barebones excluded'
        confirmed_ram = offer.get('installed_ram_gb')
        if confirmed_ram is None:
            explicit = re.search(r'(?:ram\s+instalat[ăa]?|installed\s+ram)\s*[:=]?\s*(\d+)\s*gb', text)
            confirmed_ram = int(explicit[1]) if explicit else installed_ram_title(name)
        if confirmed_ram is None and not re.search(r'suport|support|pana la|până la|maxim|up to', text):
            generic = re.search(r'(?:memorie\s+ram|\bram)\s*[:=]?\s*(\d+)\s*gb', text)
            confirmed_ram = int(generic[1]) if generic else None
        if confirmed_ram is None or confirmed_ram < filters.get('minimum_installed_ram_gb', 0):
            return 'installed RAM insufficient or unconfirmed'
        # Optional hardware constraints need a richer verified specification parser.
        if filters.get('cpu_allowlist') or filters.get('minimum_ethernet_speed_gbps'):
            return 'CPU/network constraints require manual verification'
    if filters.get('minimum_storage_gb'):
        return 'storage constraint requires manual verification'
    if filters.get('brand_allowlist') and not any(b.lower() in name + ' ' + offer.get('brand', '').lower() for b in filters['brand_allowlist']):
        return 'brand not allowed'
    ceiling = watch.get('max_price_ron')
    if ceiling is None:
        ceiling = defaults.get('max_price_ron')
    drop = defaults.get('minimum_drop_percent_from_observed_baseline')
    if ceiling is not None and offer['price'] > ceiling:
        return 'above budget'
    if drop is not None:
        if not baseline or offer['price'] > baseline * (1 - drop / 100):
            return 'baseline discount insufficient or unavailable'
    if ceiling is None and drop is None:
        return 'no price rule configured'
    return None


def database(path):
    from .history import initialize
    from .detail_schedule import initialize as initialize_details
    from .listing_state import initialize as initialize_listings
    db = sqlite3.connect(path)
    db.execute('CREATE TABLE IF NOT EXISTS observations (key TEXT, price REAL, observed TEXT)')
    db.execute('CREATE TABLE IF NOT EXISTS alerts (watch TEXT, key TEXT, price REAL, PRIMARY KEY(watch,key))')
    initialize(db)
    initialize_details(db)
    initialize_listings(db)
    db.commit()
    return db


def identity(offer):
    return hashlib.sha256((offer['url'].split('?')[0] + '|' + str(offer['seller'])).encode()).hexdigest()


def notify(config, title, body, link=None, *, priority=None, actions=None):
    settings = config['notifications']
    topic = os.environ.get(settings['topic_env'], '')
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', topic):
        raise ValueError('Set a valid ' + settings['topic_env'])
    server = (os.environ.get(settings['server_env'], '') if settings.get('server_env') else settings.get('server', '')).rstrip('/')
    if urlparse(server).scheme != 'https':
        raise ValueError('Notification server requires HTTPS')
    # A token is needed for protected servers; public ntfy.sh topics work without one.
    token = os.environ.get(settings['token_env'], '')
    payload = {'topic': topic, 'title': title, 'message': body}
    if priority is not None:
        payload['priority'] = priority
    if link:
        payload['click'] = link
    if actions:
        payload['actions'] = actions
    headers = {'Content-Type': 'application/json', 'Accept': 'application/json', 'User-Agent': 'pandar/0.1'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    request = Request(server, data=json.dumps(payload).encode(), headers=headers)
    with urlopen(request, timeout=20) as response:
        if response.status != 200:
            raise ValueError('Unexpected notification response')
        receipt = json.loads(response.read(65537))
        if not isinstance(receipt, dict) or receipt.get('event') != 'message' or receipt.get('topic') != topic or not receipt.get('id'):
            raise ValueError('ntfy did not return a valid message receipt')
        return receipt['id']


def rank_discovered_links(links, watch):
    """URL hints prioritize visits; they never establish product eligibility."""
    filters = watch['filters']
    required = ' '.join(str(filters.get(key, '')) for key in ('brand', 'model', 'model_family'))
    tokens = set(re.findall(r'[a-z0-9]+', required.lower()))
    def score(url):
        path = urlparse(url).path.lower()
        words = set(re.findall(r'[a-z0-9]+', path))
        accessory = bool(re.search(r'\b(husa|folie|carcasa|cover|case|suport|filtru|accesoriu)\b', path))
        matches = len(tokens & words)
        if filters.get('foldable') and folding_style(path):
            matches += 2
        if filters.get('product_type') == 'computer':
            if re.search(r'mini[- ]?(pc|server|calculator)|\bnuc\b', path):
                matches += 2
            ram = re.search(r'\b(\d+)[- ]?gb[- ]?(?:ram|ddr\d)', path)
            if ram and int(ram[1]) >= filters.get('minimum_installed_ram_gb', 0):
                matches += 1
            if 'barebone' in path and not filters.get('allow_barebones', False):
                accessory = True
        return accessory, -matches
    return sorted(links, key=score)


def scan(config, db, args, *, stop_on_access_failure=False, propagate_transient=False):
    # Share a lock across all notifying processes using this database. The
    # event watcher holds it only during a scan, never while waiting for a date.
    path = db.execute('PRAGMA database_list').fetchone()[2]
    if args.notify and not args.html and path:
        fd = os.open(path + '.scan.lock', os.O_RDWR | os.O_CREAT, 0o600)
        with os.fdopen(fd, 'a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                print('Scan skipped: another live scan owns this database.', file=sys.stderr)
                return 0
            return scan_offers(config, db, args, stop_on_access_failure=stop_on_access_failure,propagate_transient=propagate_transient)
    return scan_offers(config, db, args, stop_on_access_failure=stop_on_access_failure,propagate_transient=propagate_transient)


def hidden_product(config, offer):
    """Hidden in Explore means not interested: the product is still recorded, but its category alerts stop."""
    from .hidden import read
    from .history import product_identity
    return product_identity(offer['url']) in read(config)


def process_offer(config, db, args, watch, offer):
    """Apply the same baseline and notification rules to every discovery source."""
    key = identity(offer)
    baseline = db.execute('SELECT MIN(price) FROM observations WHERE key=?', (key,)).fetchone()[0]
    reason = evaluate(offer, watch, config, baseline)
    print(json.dumps({'watch': watch['id'], 'status': 'rejected' if reason else 'eligible', 'reason': reason, **offer}, ensure_ascii=False))
    if args.html:
        return reason, False
    if offer['stock'] == 'InStock' and offer['currency'] == 'RON' and offer['condition'] == 'NewCondition':
        db.execute('INSERT INTO observations VALUES (?,?,?)', (key, offer['price'], datetime.now(timezone.utc).isoformat()))
    db.commit()
    last = db.execute('SELECT price FROM alerts WHERE watch=? AND key=?', (watch['id'], key)).fetchone()
    sent = False
    if not reason and args.notify and (not last or offer['price'] < last[0]) and not hidden_product(config, offer):
        notify(config, watch['label'], f"{offer['name']} — {offer['price']:.2f} RON\nSeller: {offer['seller'] or 'unconfirmed'}", offer['url'])
        db.execute('INSERT OR REPLACE INTO alerts VALUES (?,?,?)', (watch['id'], key, offer['price']))
        db.commit()
        sent = True
    return reason, sent


def scan_offers(config, db, args, *, stop_on_access_failure=False, propagate_transient=False):
    failures = 0
    cache = {}
    def load(url):
        if url not in cache:
            if cache:
                time.sleep(2)
            try:
                cache[url] = parse(fetch(url, args.backend), url)
                from .history import record
                record(db, cache[url][0])
            except (ValueError, URLError, TimeoutError) as exc:
                cache[url] = exc
        if isinstance(cache[url], Exception):
            raise cache[url]
        return cache[url]
    for watch in config['watches']:
        if not watch['enabled'] or (args.watch_id and watch['id'] != args.watch_id):
            continue
        urls = list(watch.get('product_urls', []))
        try:
            if watch.get('category_urls') and not args.html:
                from .categories import scan_category
                from .history import record
                from .detail_schedule import DetailSchedule
                from .listing_state import ListingState
                event_day = datetime.now(timezone.utc).astimezone(ZoneInfo(config['timezone'])).date().isoformat() == config['monitoring']['event_date']
                policy = DetailSchedule(db, watch['id'],
                    refresh_seconds=watch.get('event_detail_refresh_seconds' if event_day else 'detail_refresh_seconds', 0),
                    unreadable_retry_seconds=watch.get('event_unreadable_retry_seconds' if event_day else 'unreadable_retry_seconds', 21600),
                    context={'filters':watch['filters'], 'defaults':config['defaults'], 'max_price_ron':watch.get('max_price_ron')}) if args.notify else None
                for category_url in watch['category_urls']:
                    def report_summary(report):
                        summary = {k:v for k,v in report.items() if k not in ('pages','listing_skips','offers','unreadable_products','deferred_products')}
                        summary.update(listing_pages_read=len(report['pages']), unreadable_product_count=len(report['unreadable_products']), deferred_product_count=len(report['deferred_products']))
                        print(json.dumps({'event':'category_scan', **summary}, ensure_ascii=False), flush=True)
                    report = scan_category(category_url, watch, config, lambda url: fetch(url, args.backend),
                        max_pages=watch.get('max_category_pages', 10),
                        max_products=watch.get('max_product_details', 100),
                        recorder=lambda offers, source: record(db, offers, source=source),
                        offer_handler=lambda offer: process_offer(config, db, args, watch, offer),
                        detail_schedule=policy, request_delay=watch.get('request_delay_seconds', 2),
                        listing_state=ListingState(db,watch['id'],category_url) if args.notify else None,
                        stop_on_access_failure=stop_on_access_failure,report_callback=report_summary)
                    if report['status']=='failed' or not report['listing_coverage_complete'] or report['pending_product_details']:
                        failures += 1
                    if report['status']=='failed':
                        return failures
                continue
            if args.html:
                offers, _ = parse(Path(args.html).read_text(), 'https://www.emag.ro/')
            else:
                if not urls:
                    offers, urls = [], []
                    # Round robin across terms so one broad term cannot consume the budget.
                    discovered = []
                    for term in watch['search_terms']:
                        search = 'https://www.emag.ro/search/' + quote(term, safe='')
                        found, links = load(search)
                        offers.extend(found)
                        discovered.append(rank_discovered_links(links, watch))
                    for i in range(args.limit):
                        for links in discovered:
                            if i < len(links) and links[i] not in urls:
                                urls.append(links[i])
                    urls = urls[:args.limit]
                else:
                    offers = []
                for url in urls[:args.limit]:
                    found, _ = load(url)
                    offers.extend(found)
            if not offers:
                raise ValueError('No structured offers parsed; access or parser coverage needs inspection')
            seen = set()
            for offer in offers:
                key = identity(offer)
                if key in seen:
                    continue
                seen.add(key)
                process_offer(config, db, args, watch, offer)
        except AccessFailure as exc:
            if stop_on_access_failure and (not exc.retryable or propagate_transient):
                raise
            print(f"{watch['id']}: CHECK FAILED: {exc}; remaining watches skipped", file=sys.stderr)
            return failures + 1
        except (ValueError, URLError, TimeoutError) as exc:
            failures += 1
            # Avoid logging credentials, response bodies, or request headers.
            detail = f'HTTP {exc.code}' if isinstance(exc, HTTPError) else (str(exc) if isinstance(exc, ValueError) else type(exc).__name__)
            print(f"{watch['id']}: CHECK FAILED: {detail}", file=sys.stderr)
    return failures


def hourly_scan_due(config, now=None):
    settings = config['monitoring']
    if not settings['enabled']:
        return False
    # Ongoing monitoring has no event-date cutoff. Keep the legacy event
    # handover for configurations that only select pre_event_schedule.
    if settings.get('schedule') == 'hourly':
        return True
    if settings.get('pre_event_schedule') != 'hourly':
        return False
    current = now if now is not None else datetime.now(timezone.utc)
    local_date = current.astimezone(ZoneInfo(config['timezone'])).date().isoformat()
    return local_date < settings['event_date']


def main():
    parser = argparse.ArgumentParser(description='Conservative eMAG monitor prototype; scans do not send unless --notify is given.')
    parser.add_argument('command', choices=['scan', 'watch', 'test-notification', 'diagnose', 'hourly-scan', 'category-scan', 'history', 'sprint', 'schedule'])
    parser.add_argument('--config', default='watchlist.json')
    parser.add_argument('--database', default='emag.sqlite3')
    parser.add_argument('--watch-id')
    parser.add_argument('--backend', choices=['http', 'browser', 'handoff'], help='Defaults to monitoring.backend in the config, otherwise http')
    parser.add_argument('--limit', type=int, default=3)
    parser.add_argument('--html', help='Offline HTML fixture; never sends or records observations')
    parser.add_argument('--dry-run', action='store_true', help='Evaluate and record prices without sending (default)')
    parser.add_argument('--notify', action='store_true', help='Publish eligible live offers to the configured topic')
    parser.add_argument('--category-url', help='Filtered category URL for a bounded category dry test')
    parser.add_argument('--max-pages', type=int, default=3)
    parser.add_argument('--max-products', type=int, default=20)
    parser.add_argument('--report', help='JSON report path for category-scan')
    parser.add_argument('--product-url', help='Filter history by product URL (seller histories remain separate)')
    parser.add_argument('--history-limit', type=int, default=100, help='Recent history rows to show, maximum 10000')
    parser.add_argument('--once', action='store_true', help='sprint: run a single pass and exit')
    parser.add_argument('--handoff-config', default=str(Path.home() / '.config/emag-monitor/handoff.json'),
                        help='schedule: the saved browser configuration, for recovery events')
    args = parser.parse_args()
    config = load_config(args.config)
    args.backend = args.backend or config['monitoring'].get('backend', 'http')
    if args.command == 'history':
        if not 1 <= args.history_limit <= 10000:
            parser.error('--history-limit must be between 1 and 10000')
        from .history import read
        with closing(database(args.database)) as db:
            rows = read(db, url=args.product_url, limit=args.history_limit)
        for row in rows:
            row['observed_local'] = datetime.fromisoformat(row['observed']).astimezone(ZoneInfo(config['timezone'])).isoformat()
            print(json.dumps(row, ensure_ascii=False))
        return 0
    if args.limit < 1 or args.limit > 20:
        parser.error('--limit must be between 1 and 20')
    if args.dry_run and args.notify:
        parser.error('--dry-run and --notify are mutually exclusive')
    if args.command == 'test-notification' and (args.dry_run or args.html):
        parser.error('test-notification sends a real test message; do not combine with --dry-run or --html')
    if args.watch_id and args.watch_id not in {w['id'] for w in config['watches']}:
        parser.error('unknown watch ID')
    if args.html and args.command != 'scan':
        parser.error('--html is only supported by scan')
    if args.command == 'category-scan':
        if not args.category_url or not args.watch_id:
            parser.error('category-scan requires --category-url and --watch-id')
        if args.notify:
            parser.error('category-scan currently supports dry tests only; no publishing')
        from .categories import dry_category_scan
        watch = next(w for w in config['watches'] if w['id'] == args.watch_id)
        from .history import record
        with closing(database(args.database)) as db:
            result = dry_category_scan(args.category_url, watch, config,
                                      lambda url: fetch(url, args.backend),
                                      max_pages=args.max_pages, max_products=args.max_products,
                                      recorder=lambda offers, source: record(db, offers, source=source))
        if args.report:
            Path(args.report).write_text(json.dumps(result, indent=2, ensure_ascii=False) + '\n')
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result['status'].startswith('completed') else 1
    if args.command == 'diagnose':
        watch = next((w for w in config['watches'] if (w['id'] == args.watch_id if args.watch_id else w['enabled'])), None)
        if watch is None:
            parser.error('no enabled watch to diagnose; specify --watch-id')
        url = next(iter(watch.get('product_urls', [])), None) or 'https://www.emag.ro/search/' + quote(watch['search_terms'][0], safe='')
        try:
            html = fetch(url, args.backend)
            offers, links = parse(html, url)
            print(json.dumps({'backend': args.backend, 'status': 'parsed' if offers or links else 'unrecognized', 'offers': len(offers), 'product_links': len(links)}))
            return 0 if offers or links else 1
        except (ValueError, URLError, TimeoutError) as exc:
            detail = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
            print(json.dumps({'backend': args.backend, 'status': 'failed', 'reason': detail}))
            return 1
    if args.command == 'sprint':
        if args.backend != 'handoff':
            parser.error('sprint requires the handoff backend')
        from .autobuy import run_sprint
        from .handoff_client import config_origin, ready, step
        cart = lambda target, offer: step('add_to_cart', {'url': target['product_url'], 'max_price_ron': target['max_price_ron'],
                                                          'allowed_sellers': target['allowed_sellers']})
        prepare = lambda target, expected: step('prepare_order', {'url': target['product_url'], 'max_price_ron': target['max_price_ron'],
                                                                  'allowed_sellers': target['allowed_sellers'], 'title': target['label'],
                                                                  'expected': expected})
        from .errors import PageCoverageFailure

        def promotions(url):
            # The product page after its scripts ran: the HTML plus the voucher box, from one read.
            result = step('read_promotions', {'url': url}, timeout=120)
            if result.get('ok'):
                return result
            if result.get('status') == 423 or 'paused' in str(result.get('detail', '')):
                raise AccessFailure(result.get('detail') or 'Saved browser is paused', retryable=False)
            if result.get('retryable'):
                raise AccessFailure(result.get('detail') or 'Temporary browser failure', retryable=True)
            raise PageCoverageFailure(result.get('detail') or 'Product page unreadable')
        with closing(database(args.database)) as db:
            return run_sprint(args.config, db, load_config=load_config, fetch=lambda url: fetch(url, 'handoff'), parse=parse,
                              ready=ready, notify=notify, live=args.notify, once=args.once, cart=cart, prepare=prepare,
                              confirm_origin=config_origin, promotions=promotions)
    if args.command == 'schedule':
        with closing(database(args.database)) as db:
            return run_schedule(args, db)
    if args.command == 'test-notification':
        notify(config, 'eMAG monitor test', 'Notification delivery test from the local prototype.')
        print('Test notification accepted by ntfy; confirm receipt on Android.')
        return
    if args.command == 'hourly-scan':
        if not hourly_scan_due(config):
            print('Hourly scan skipped: disabled or outside the configured schedule.', flush=True)
            return 0
    if args.command == 'watch' and not config['monitoring']['enabled']:
        parser.error('set monitoring.enabled=true before continuous monitoring')
    with closing(database(args.database)) as db:
        if args.command == 'hourly-scan':
            return run_hourly(config, db, args)
        if args.command == 'scan':
            return 1 if scan(config, db, args) else 0
        print(f"Event-day monitor scheduled for {config['monitoring']['event_date']} ({config['timezone']}); this process waits until that date.", flush=True)
        return run_watch(config, db, args)


def run_hourly(config, db, args):
    waiting = False
    retry_delay = 30
    while True:
        # A pending CAPTCHA handoff may outlive PWA edits. Take a fresh snapshot
        # before starting the next scan; an in-progress scan keeps its snapshot.
        if getattr(args, 'config', None):
            config = load_config(args.config)
        if not hourly_scan_due(config):
            break
        if args.backend == 'handoff':
            from .handoff_client import ready
            try:
                browser_ready = ready()
            except (ValueError, OSError, KeyError):
                browser_ready = False
            if not browser_ready:
                if not waiting:
                    print('Hourly scan paused for the private browser handoff; waiting locally for validation.', flush=True)
                waiting = True
                time.sleep(10)
                continue
            if waiting:
                print('Browser access restored; running the pending hourly scan now.', flush=True)
            waiting = False
        try:
            return 1 if scan(config, db, args, stop_on_access_failure=True,propagate_transient=True) else 0
        except AccessFailure as exc:
            if exc.retryable:
                print(f'Temporary browser connection failure; retrying in {retry_delay}s.', flush=True)
                time.sleep(retry_delay)
                retry_delay=min(retry_delay*2,300)
                continue
            if args.backend != 'handoff':
                print('Hourly scan stopped: access failure requires inspection.', file=sys.stderr)
                return 1
            print('Browser needs human attention; the hourly scan remains pending.', flush=True)
    print('Hourly scan finished without fetching: disabled or outside the configured schedule.', flush=True)
    return 0


def next_hour(now, zone):
    local = now.astimezone(ZoneInfo(zone)).replace(minute=0, second=0, microsecond=0)
    return (local + timedelta(hours=1)).astimezone(timezone.utc)


def run_schedule(args, db, *, clock=None, sleep=time.sleep, dispatch=None, forever=True):
    """Hourly scans without systemd: the top of every hour, and at once after a passed access check."""
    from .handoff_recovery import dispatch_once
    clock = clock or (lambda: datetime.now(timezone.utc))
    state = Path(json.loads(Path(args.handoff_config).read_text())['host_state_directory']) / 'handoff.sqlite3'

    def recovery(request):
        try:
            return state.exists() and (dispatch or dispatch_once)(load_config(args.config), state, request_scan=request)
        except (ValueError, OSError, sqlite3.Error):
            return False
    print('Scheduler running: category scans at the top of every hour.', flush=True)
    while True:
        config = load_config(args.config)
        due = next_hour(clock(), config['timezone'])
        reason = 'hourly'
        while clock() < due:
            if recovery(lambda: True):
                reason = 'recovery'
                break
            sleep(3)
        print(f'Starting the {reason} scan.', flush=True)
        try:
            run_hourly(config, db, args)
        except (ValueError, OSError) as exc:
            print(f'Scan failed: {type(exc).__name__}; the next one runs on schedule.', file=sys.stderr, flush=True)
        # A recovery during the scan was served by it, as a running systemd job would coalesce it.
        recovery(lambda: False)
        if not forever:
            return 0


def run_watch(config, db, args):
    backoff = 1
    waiting_for_browser = False
    reopening = None
    if (config['monitoring'].get('reopening_alert_enabled') and args.backend == 'handoff'
            and args.notify and not args.html):
        from .reopening import ReopeningWatch
        reopening = ReopeningWatch(config, db)
    while True:
        today = datetime.now(ZoneInfo(config['timezone'])).date().isoformat()
        if today < config['monitoring']['event_date']:
            time.sleep(60)
            continue
        if today > config['monitoring']['event_date']:
            print('Event date has ended; stopping.')
            break
        if args.backend == 'handoff':
            from .handoff_client import ready
            try:
                browser_ready = ready()
            except (ValueError, OSError, KeyError):
                browser_ready = False
            if not browser_ready:
                if reopening:
                    reopening.confirmations = 0
                if not waiting_for_browser:
                    print('Monitoring paused for the private browser handoff. No eMAG requests will be made.', flush=True)
                waiting_for_browser = True
                time.sleep(10)
                continue
            if waiting_for_browser:
                print('Private browser access restored; continuing the scheduled monitor.', flush=True)
            waiting_for_browser = False
        if reopening and not reopening.check():
            time.sleep(30)
            continue
        try:
            failures = scan(config, db, args, stop_on_access_failure=True)
        except AccessFailure as exc:
            if args.backend == 'handoff':
                print('Browser needs human attention; eMAG polling is paused. The handoff relay sends the notification.', file=sys.stderr)
                continue
            print(f'MONITOR STOPPED: {exc}; establish permitted access before restarting.', file=sys.stderr)
            if args.notify:
                try:
                    notify(config, 'eMAG monitor stopped',
                           'eMAG access is blocked or challenged. Monitoring has stopped; '
                           'deal coverage is unavailable. Operator action is required before restarting.')
                except (ValueError, OSError):
                    print('Operational notification failed; check ntfy connectivity and credentials.', file=sys.stderr)
            return 3
        backoff = min(backoff * 2, 16) if failures else 1
        time.sleep(max(60, config['monitoring']['poll_interval_seconds']) * backoff)


def cli():
    """The `pandar` command."""
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        pass
    except (ValueError, OSError, KeyError) as exc:
        print(f'ERROR: {type(exc).__name__}: check configuration, network and credentials.', file=sys.stderr)
        sys.exit(1)


if __name__ == '__main__':
    cli()
