"""Loopback price dashboard and private category editor; price history is read-only."""
import argparse
import hashlib
import http.cookies
import os
import re
import secrets
import json
import mimetypes
import sqlite3
import subprocess
from contextlib import closing
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from .detail_schedule import DetailSchedule
from .web_access import Access, AccessError, COOKIE, MAX_AGE, TTL_DAYS
from .configuration import CategoryStore, CategoryError, CategoryConflict, load_config, snapshot
from .autobuy import TargetError
from .buy_store import BuyConflict, BuyStore
from . import hidden

# A checkout keeps pwa/ next to the package; an installed wheel carries a copy inside it.
_CHECKOUT_ASSETS = Path(__file__).resolve().parents[1] / 'pwa'
ASSETS = _CHECKOUT_ASSETS if _CHECKOUT_ASSETS.is_dir() else Path(__file__).resolve().parent / '_assets' / 'pwa'


def connect(path):
    db = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, timeout=3)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA query_only=ON')
    return db


def tables(db):
    return {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def catalog(db, config, now=None):
    now = now or datetime.now(timezone.utc)
    existing = tables(db)
    watches = {w['id']: w for w in config['watches'] if w.get('enabled') or w.get('category_urls')}
    memberships = {}
    if 'category_listings' in existing:
        for row in db.execute('SELECT watch,product_id FROM category_listings'):
            if row['watch'] in watches:
                memberships.setdefault(row['product_id'], set()).add(row['watch'])
    if 'detail_checks' in existing:
        for row in db.execute('SELECT watch,product_id FROM detail_checks'):
            if row['watch'] in watches:
                memberships.setdefault(row['product_id'], set()).add(row['watch'])
    rows = []
    has_classifications = 'detail_checks' in existing and 'matches' in {
        r[1] for r in db.execute('PRAGMA table_info(detail_checks)')}
    if 'price_history' in existing:
        rows = db.execute('''WITH ranked AS (
            SELECT *, ROW_NUMBER() OVER (PARTITION BY product_id ORDER BY observed DESC,id DESC) AS rank
            FROM price_history)
            SELECT r.*, (SELECT MIN(p.price) FROM price_history p
                WHERE p.product_id=r.product_id AND p.source=r.source AND p.seller IS r.seller
                AND p.condition IS r.condition AND p.currency=r.currency
                AND (p.observed<r.observed OR (p.observed=r.observed AND p.id<r.id))) AS baseline
            FROM ranked r WHERE rank=1 ORDER BY observed DESC,id DESC''').fetchall()
    event_day = now.astimezone(ZoneInfo(config['timezone'])).date().isoformat() == config['monitoring']['event_date']
    policies = {wid: DetailSchedule(db, wid,
        refresh_seconds=w.get('event_detail_refresh_seconds' if event_day else 'detail_refresh_seconds', 0),
        unreadable_retry_seconds=w.get('event_unreadable_retry_seconds' if event_day else 'unreadable_retry_seconds', 21600),
        clock=lambda: now.timestamp(),
        context={'filters': w.get('filters', {}), 'defaults': config['defaults'], 'max_price_ron': w.get('max_price_ron')})
        for wid, w in watches.items() if w.get('enabled')}
    products = []
    for raw in rows:
        row = dict(raw)
        row.pop('rank')
        row.pop('id')
        row['watches'] = sorted(memberships.get(row['product_id'], set()))
        row['verified_watches'] = []
        # Use the latest listing to invalidate a cached result when its price/title changed.
        card = db.execute("SELECT name,price FROM price_history WHERE product_id=? AND source='listing' ORDER BY observed DESC,id DESC LIMIT 1", (row['product_id'],)).fetchone()
        if card and has_classifications:
            for wid in row['watches']:
                if wid not in policies:
                    continue
                decision, _ = policies[wid].decision({'url': row['url'], 'name': card['name'], 'listed_price_ron': card['price']})
                if decision and decision['matches']:
                    row['verified_watches'].append(wid)
        baseline = row['baseline']
        row['drop_percent'] = round((baseline-row['price']) / baseline * 100, 2) if baseline and baseline > 0 else None
        products.append(row)
    public_watches = [{'id': wid, 'label': w.get('summary_label', w['label']), 'enabled': w.get('enabled', False),
        'budget': w.get('max_price_ron') or config['defaults'].get('max_price_ron')}
        for wid, w in watches.items()]
    return {'products': products, 'watches': public_watches,
            'generated_at': now.isoformat(), 'latest_observation': rows[0]['observed'] if rows else None,
            'event_date': config['monitoring']['event_date'], 'timezone': config['timezone'],
            'schedule': config['monitoring'].get('schedule')}


def history(db, product):
    if 'price_history' not in tables(db):
        return {'observations': [], 'truncated': False}
    rows = db.execute('''SELECT name,seller,price,currency,stock,condition,source,observed
        FROM price_history WHERE product_id=? ORDER BY observed DESC,id DESC LIMIT 2001''', (product,)).fetchall()
    return {'observations': [dict(row) for row in rows[:2000]], 'truncated': len(rows) > 2000}


def health(config, handoff_path, now=None, unit_status_path=None):
    from .statistics import journal_reports, unit_active, browser_mode
    now = now or datetime.now(timezone.utc)
    if unit_status_path:
        # Sandboxed deployment: states come from the file written by emag_monitor.unit_status.
        from .unit_status import read
        published = read(unit_status_path, now)
        unit_active = published.get
    result = {'checked_at': now.isoformat(), 'browser': 'unknown', 'services': {}, 'categories': [], 'metrics_available': True}
    for label, unit in [('hourly_schedule', 'pandar-hourly.timer'), ('event_monitor', 'pandar-event-day.service'),
                        ('scan_running', 'pandar-hourly.service'), ('connection', 'pandar-egress.service')]:
        try:
            result['services'][label] = unit_active(unit)
        except (ValueError, OSError, subprocess.TimeoutExpired):
            result['services'][label] = None
    try:
        result['browser'] = browser_mode(handoff_path)
    except (ValueError, OSError, sqlite3.Error, KeyError):
        pass
    reports = []
    for unit in ('pandar-hourly.service', 'pandar-event-day.service'):
        try:
            reports.extend(journal_reports(unit, now - timedelta(days=1), now))
        except (ValueError, OSError, subprocess.TimeoutExpired):
            result['metrics_available'] = False
    keys = ('status', 'finished_utc', 'unique_products_discovered', 'filter_matches', 'filter_unverified',
            'new_listings', 'changed_listings', 'listing_coverage_complete', 'pending_product_details',
            'unreadable_product_count', 'unreadable_products_deferred', 'access_blocked', 'failure_kind')
    for watch in config['watches']:
        if not watch.get('enabled'):
            continue
        for category in watch.get('category_urls', []):
            candidates = [r for r in reports if r.get('watch') == watch['id'] and r.get('category_url') == category]
            latest = max(candidates, key=lambda r: r.get('finished_utc', ''), default={})
            result['categories'].append({'watch': watch['id'], 'label': watch.get('summary_label', watch['label']),
                **{k: latest[k] for k in keys if k in latest}})
    return result


def build_version():
    digest = hashlib.sha256()
    for path in sorted(ASSETS.rglob('*')):
        if path.is_file() and path.suffix in {'.js', '.css', '.html', '.webmanifest', '.png'}:
            digest.update(str(path.relative_to(ASSETS)).encode())
            digest.update(path.read_bytes())
    return digest.hexdigest()[:16]


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(15)

    def log_message(self, *_):
        pass

    def respond(self, status, body, kind, headers=None):
        self.send_response(status)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store' if self.path.startswith('/api/') or self.path.startswith('/bust') else 'no-cache, must-revalidate')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; worker-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def json(self, status, payload, headers=None):
        self.respond(status, json.dumps(payload, allow_nan=False).encode(), 'application/json; charset=utf-8', headers)

    def admin(self):
        expected = getattr(self.server, 'admin_token', '')
        return bool(expected and secrets.compare_digest(self.headers.get('X-Admin-Token', '').encode(), expected.encode()))

    def boundary(self):
        allowed = {f'127.0.0.1:{self.server.server_port}', f'localhost:{self.server.server_port}'}
        allowed.update(getattr(self.server, 'allowed_hosts', ()))
        if self.headers.get('Host', '').lower() not in allowed:
            self.json(403, {'error': 'Forbidden'})
            return False
        if self.headers.get('Sec-Fetch-Site') == 'cross-site' and self.headers.get('Sec-Fetch-Mode') != 'navigate':
            self.json(403, {'error': 'Cross-site requests are not allowed'})
            return False
        origin = self.headers.get('Origin')
        if origin and not self.admin():
            host = self.headers.get('X-Forwarded-Host', self.headers.get('Host'))
            scheme = self.headers.get('X-Forwarded-Proto', 'http')
            if origin != f'{scheme}://{host}':
                self.json(403, {'error': 'Origin mismatch'})
                return False
        return True

    def device(self):
        jar = http.cookies.SimpleCookie()
        try:
            jar.load(self.headers.get('Cookie', ''))
            token = jar[COOKIE].value if COOKIE in jar else ''
        except http.cookies.CookieError:
            token = ''
        return self.server.access.device(token)

    def body(self, max_bytes=4096):
        if self.headers.get('Content-Type', '').split(';')[0].strip() != 'application/json':
            raise ValueError('Expected JSON')
        length = int(self.headers.get('Content-Length', '0'))
        if length <= 0 or length > max_bytes or self.headers.get('Transfer-Encoding'):
            raise ValueError('Invalid request size')
        value = json.loads(self.rfile.read(length))
        if not isinstance(value, dict):
            raise ValueError('Expected an object')
        return value

    def current_config(self):
        path = getattr(self.server, 'config_path', None)
        return load_config(path) if path else self.server.config

    def category_request(self, path):
        if not self.device():
            return self.json(401, {'error': 'This device needs an invitation.'})
        store = getattr(self.server, 'categories', None)
        if self.command == 'GET' and path == '/api/categories':
            return self.json(200, store.read() if store else snapshot(self.current_config()))
        match = re.fullmatch(r'/api/categories/([a-zA-Z0-9_-]{1,100})', path)
        if self.command not in ('POST', 'DELETE') or (path != '/api/categories' and not match):
            return self.json(404, {'error': 'Not found'})
        if self.command == 'DELETE' and not match:
            return self.json(404, {'error': 'Not found'})
        # Requiring JSON and a custom header prevents form/navigation CSRF,
        # including requests without an Origin header. Origin is checked above.
        if self.headers.get('X-Price-Watch') != '1':
            return self.json(403, {'error': 'Use the Categories form to change monitoring.'})
        if store is None:
            return self.json(503, {'error': 'Category editing is not configured.'})
        body = self.body(max_bytes=16384)
        revision = body.pop('revision', None)
        if self.command == 'DELETE' and body:
            return self.json(400, {'error': 'Unsupported category setting.'})
        try:
            result = store.change(match[1] if match else None, body, revision, delete=self.command == 'DELETE')
        except CategoryConflict as error:
            return self.json(409, {'error': str(error)})
        except CategoryError as error:
            return self.json(400, {'error': str(error)})
        return self.json(201 if not match else 200, result)

    def buy_request(self, path):
        if not self.device():
            return self.json(401, {'error': 'This device needs an invitation.'})
        store = getattr(self.server, 'buying', None)
        if store is None:
            return self.json(503, {'error': 'Auto-buy is not configured.'})
        try:
            if self.command == 'GET' and path == '/api/buy':
                return self.json(200, store.read())
            match = re.fullmatch(r'/api/buy/targets/([a-z0-9-]{1,64})', path)
            known = path in ('/api/buy/targets', '/api/buy/settings') or match
            if self.command not in ('POST', 'DELETE') or not known or (self.command == 'DELETE' and not match):
                return self.json(404, {'error': 'Not found'})
            if self.headers.get('X-Price-Watch') != '1':
                return self.json(403, {'error': 'Use the Auto-buy tab to change buying.'})
            body = self.body(max_bytes=8192)
            revision = body.pop('revision', None)
            if path == '/api/buy/settings':
                return self.json(200, store.save_settings(body, revision))
            if self.command == 'DELETE' and body:
                return self.json(400, {'error': 'Unsupported setting.'})
            result = store.save_target(match[1] if match else None, body, revision, delete=self.command == 'DELETE')
            return self.json(201 if not match else 200, result)
        except BuyConflict as error:
            return self.json(409, {'error': str(error)})
        except TargetError as error:
            return self.json(400, {'error': str(error)})

    def hidden_request(self):
        if not self.device():
            return self.json(401, {'error': 'This device needs an invitation.'})
        if self.command != 'POST':
            return self.json(404, {'error': 'Not found'})
        if self.headers.get('X-Price-Watch') != '1':
            return self.json(403, {'error': 'Use the app to hide products.'})
        body = self.body(max_bytes=2048)
        try:
            ids = hidden.change(self.current_config(), body.get('product_id'), body.get('hidden'), body.get('name'))
        except ValueError as error:
            return self.json(400, {'error': str(error)})
        return self.json(200, {'hidden': ids})

    def learn_public_url(self):
        host = self.headers.get('X-Forwarded-Host', '')
        candidate = urlsplit('https://' + host)
        # Accessing port validates malformed and out-of-range authorities.
        candidate.port
        expected = getattr(self.server, 'public_hostname', '')
        if (expected and candidate.hostname == expected and not candidate.username and not candidate.password
                and candidate.netloc == host and not candidate.path and not candidate.query and not candidate.fragment
                and self.headers.get('X-Forwarded-Proto') == 'https'):
            value = 'https://' + host
            if self.server.access.public_url() != value:
                self.server.access.public_url(value)

    def admin_request(self, path):
        if not self.admin():
            return self.json(404, {'error': 'Not found'})
        access = self.server.access
        base = access.public_url()
        if self.command == 'GET':
            if path == '/api/admin/devices':
                return self.json(200, {'devices': access.devices()})
            if path == '/api/admin/invites':
                return self.json(200, {'invites': access.invites(base), 'ttl_days': TTL_DAYS})
        elif self.command == 'POST':
            body = self.body() if int(self.headers.get('Content-Length', '0')) else {}
            if path == '/api/admin/invites':
                label = body.get('label', '')
                if not isinstance(label, str):
                    raise ValueError('Invalid label')
                code = access.create_invite(label.strip()[:80])
                return self.json(201, {'code': code, 'url': f'{base}/?code={code}' if base else None, 'expires_in_days': TTL_DAYS})
            match = re.fullmatch(r'/api/admin/(devices|invites)/(\d+)/(revoke|label)', path)
            if match:
                kind, ident, action = match.groups()
                value = body.get('revoked', True) if action == 'revoke' else body.get('label', '')
                if action == 'label' and not isinstance(value, str):
                    raise ValueError('Invalid label')
                if action == 'revoke' and not isinstance(value, bool):
                    raise ValueError('Invalid revocation flag')
                if access.change(kind, int(ident), action, value[:80] if isinstance(value, str) else value):
                    return self.json(200, {'ok': True})
        elif self.command == 'DELETE':
            match = re.fullmatch(r'/api/admin/devices/(\d+)', path)
            if match and access.change('devices', int(match[1]), 'delete'):
                return self.json(200, {'ok': True})
        self.json(404, {'error': 'Not found'})

    def dispatch(self):
        if not self.boundary():
            return
        target = urlsplit(self.path)
        if target.path == '/api/admin' or target.path.startswith('/api/admin/'):
            return self.admin_request(target.path)
        if target.path == '/api/categories' or target.path.startswith('/api/categories/'):
            return self.category_request(target.path)
        if target.path == '/api/buy' or target.path.startswith('/api/buy/'):
            return self.buy_request(target.path)
        if target.path == '/api/hidden':
            return self.hidden_request()
        if self.command == 'POST':
            if target.path != '/api/invites/redeem':
                return self.json(404, {'error': 'Not found'})
            if self.server.access.throttle(self.client_address[0]):
                return self.json(429, {'error': 'Too many attempts. Try again in a minute.'}, {'Retry-After': '60'})
            body = self.body()
            if not isinstance(body.get('code'), str):
                raise ValueError('Invalid invitation code')
            try:
                ident, token = self.server.access.redeem(body['code'])
            except AccessError as error:
                return self.json(400, {'error': str(error)})
            return self.json(200, {'ok': True, 'device_id': ident},
                {'Set-Cookie': f'{COOKIE}={token}; Path=/; Secure; HttpOnly; SameSite=Lax; Max-Age={MAX_AGE}'})
        if self.command != 'GET':
            return self.json(404, {'error': 'Not found'})
        self.learn_public_url()
        if target.path.startswith('/api/'):
            device = self.device()
            if not device:
                return self.json(401, {'error': 'This device needs an invitation.'})
            if target.path == '/api/session':
                return self.json(200, {'device_id': device['id']})
            if target.path == '/api/health':
                return self.json(200, health(self.current_config(), self.server.handoff_path, unit_status_path=self.server.unit_status_path))
            if target.path in ('/api/catalog', '/api/history'):
                with closing(connect(self.server.database)) as db:
                    db.execute('BEGIN')
                    payload = catalog(db, self.current_config()) if target.path == '/api/catalog' else history(db, parse_qs(target.query).get('product', [''])[0])
                if target.path == '/api/catalog':
                    payload['hidden'] = sorted(hidden.read(self.current_config()))
                return self.json(200, payload)
            return self.json(404, {'error': 'Not found'})
        allowed = {'/': 'index.html', '/index.html': 'index.html', '/activate': 'index.html',
                   '/app.js': 'app.js', '/categories.js': 'categories.js', '/buy.js': 'buy.js', '/theme.js': 'theme.js',
                   '/fonts/inter-latin.woff2': 'fonts/inter-latin.woff2', '/fonts/inter-latin-ext.woff2': 'fonts/inter-latin-ext.woff2', '/style.css': 'style.css', '/sw.js': 'sw.js',
                   '/pwa-update.js': 'pwa-update.js', '/sw-update.js': 'sw-update.js',
                   '/bust': 'bust.html', '/bust.js': 'bust.js', '/bust.css': 'bust.css',
                   '/manifest.webmanifest': 'manifest.webmanifest',
                   '/icons/192.png': 'icons/192.png', '/icons/512.png': 'icons/512.png', '/icons/180.png': 'icons/180.png'}
        if target.path not in allowed:
            return self.json(404, {'error': 'Not found'})
        path = ASSETS / allowed[target.path]
        body = path.read_bytes()
        headers = {}
        if target.path == '/sw.js':
            body = body.replace(b'__BUILD_VERSION__', self.server.build_version.encode())
            headers['Service-Worker-Allowed'] = '/'
        if target.path == '/bust':
            headers['Clear-Site-Data'] = '"cache"'
        self.respond(200, body, mimetypes.guess_type(path)[0] or 'application/octet-stream', headers)

    def handle_request(self):
        try:
            self.dispatch()
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass
        except (ValueError, UnicodeError):
            self.json(400, {'error': 'Invalid request'})
        except (sqlite3.Error, OSError):
            self.json(503, {'error': 'Data unavailable. Check the local monitor database and services.'})

    do_GET = do_POST = do_DELETE = handle_request


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', default=str(Path.home() / '.local/state/emag-monitor/prices.sqlite3'))
    parser.add_argument('--config', default='watchlist.json')
    parser.add_argument('--handoff-config', default=str(Path.home() / '.config/emag-monitor/handoff.json'))
    parser.add_argument('--port', type=int, default=8787)
    parser.add_argument('--access-database', default=str(Path.home() / '.local/state/emag-monitor/web/access.sqlite3'))
    parser.add_argument('--public-url', default=os.environ.get('PUBLIC_BASE_URL', ''))
    parser.add_argument('--public-hostname', default=os.environ.get('PUBLIC_HOSTNAME', ''))
    parser.add_argument('--unit-status-file', default=os.environ.get('EMAG_UNIT_STATUS_FILE', ''))
    parser.add_argument('--allowed-host', action='append', default=os.environ.get('PANDAR_ALLOWED_HOSTS', '').split(),
                        help='Additional exact Host header for a trusted HTTPS reverse proxy (repeatable)')
    parser.add_argument('--invite', metavar='LABEL', help='Create a device invitation, print its code and exit')
    parser.add_argument('--demo', action='store_true', help='Serve made-up data from a temporary folder; no eMAG, browser or alerts')
    args = parser.parse_args()
    if args.invite is not None:
        code = Access(args.access_database).create_invite(args.invite[:60] or 'Device')
        print(f'Invitation code for {args.invite!r}: {code}\nEnter it in the app within {TTL_DAYS} days.')
        return
    if args.demo:
        import tempfile
        from .demo import build
        paths = build(tempfile.mkdtemp(prefix='pandar-demo-'))
        args.config, args.database, args.access_database = str(paths['config']), str(paths['database']), str(paths['access_database'])
        args.handoff_config = str(paths['config'].with_name('no-browser.json'))
        os.environ.setdefault('PRICE_WATCH_ADMIN_TOKEN', secrets.token_urlsafe(32))
        code = Access(args.access_database).create_invite('Demo')
        print(f'Demo data in {paths["config"].parent}\nOpen http://localhost:{args.port} and enter the invitation code {code}', flush=True)
    admin_token = os.environ.get('PRICE_WATCH_ADMIN_TOKEN', '')
    if len(admin_token) < 32:
        parser.error('Set PRICE_WATCH_ADMIN_TOKEN to a random secret of at least 32 characters.')
    server = ThreadingHTTPServer(('127.0.0.1', args.port), Handler)
    server.access = Access(args.access_database)
    server.admin_token = admin_token
    server.public_hostname = args.public_hostname
    server.build_version = build_version()
    if args.public_url:
        parsed = urlsplit(args.public_url)
        if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password or parsed.path not in ('', '/') or parsed.query or parsed.fragment:
            parser.error('--public-url must be an HTTPS origin')
        server.access.public_url(args.public_url.rstrip('/'))
        server.public_hostname = parsed.hostname
    server.database = args.database
    server.config_path = args.config
    server.categories = CategoryStore(args.config)
    server.buying = BuyStore(args.config, args.database)
    server.handoff_path = args.handoff_config
    server.unit_status_path = args.unit_status_file
    server.allowed_hosts = {host.lower() for host in args.allowed_host}
    print(f'Dashboard: http://127.0.0.1:{server.server_port}', flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == '__main__':
    main()
