"""Private, setup-only remote browser. Never starts deal polling."""
import argparse
import asyncio
import fcntl
import hmac
import importlib
import json
import os
import secrets
import signal
import sqlite3
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from aiohttp import WSMsgType, web

from .errors import PageCoverageFailure

from .__main__ import AccessFailure, check_access, emag_listing_url, emag_url, parse

COOKIE = '__Host-pandar-browser'


def steps():
    """The buying steps, reloaded on every use so selector fixes apply without restarting the browser."""
    from . import checkout
    return importlib.reload(checkout)


def transient_browser_error(exc):
    if isinstance(exc,(TimeoutError,ConnectionError)):
        return True
    if type(exc).__module__.startswith('playwright.') and type(exc).__name__=='TimeoutError':
        return True
    return any(code in str(exc) for code in ('net::ERR_PROXY_CONNECTION_FAILED','net::ERR_SOCKS_CONNECTION_FAILED',
        'net::ERR_TUNNEL_CONNECTION_FAILED','net::ERR_CONNECTION_RESET','net::ERR_CONNECTION_CLOSED',
        'net::ERR_CONNECTION_TIMED_OUT','net::ERR_TIMED_OUT','net::ERR_NAME_NOT_RESOLVED',
        'net::ERR_NETWORK_CHANGED','net::ERR_INTERNET_DISCONNECTED','net::ERR_ABORTED'))


class State:
    def __init__(self, root):
        root = Path(root)
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.lock = (root / 'owner.lock').open('a')
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self.lock.close()
            raise ValueError('Another browser owner is already running') from None
        self.db = sqlite3.connect(root / 'handoff.sqlite3')
        self.db.execute('CREATE TABLE IF NOT EXISTS state (id INTEGER PRIMARY KEY CHECK(id=1), mode TEXT, detail TEXT, updated REAL)')
        self.db.execute('CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, kind TEXT, created REAL, notified INTEGER DEFAULT 0)')
        columns={row[1] for row in self.db.execute('PRAGMA table_info(events)')}
        for column in ('reason','detail'):
            if column not in columns:self.db.execute('ALTER TABLE events ADD COLUMN '+column+' TEXT')
        self.db.execute('CREATE TABLE IF NOT EXISTS incident (id INTEGER PRIMARY KEY CHECK(id=1), active INTEGER)')
        self.db.execute('INSERT OR IGNORE INTO incident VALUES (1,0)')
        previous = self.db.execute('SELECT mode FROM state WHERE id=1').fetchone()
        self.mode = 'needs_attention' if previous else 'idle'
        self.detail = 'Browser restarted. Explicit validation is required.' if previous else 'Setup only. Deal monitoring is disabled.'
        if previous:
            self.attention(self.detail,reason='restart')
        else:
            self.set(self.mode, self.detail)

    def set(self, mode, detail):
        self.mode, self.detail = mode, detail
        self.db.execute('INSERT OR REPLACE INTO state VALUES (1,?,?,?)', (mode, detail, time.time()))
        self.db.commit()

    def attention(self, detail, *, reason='access'):
        # One notification per unresolved incident, including across restarts.
        active = self.db.execute('SELECT active FROM incident WHERE id=1').fetchone()[0]
        if not active:
            self.db.execute("INSERT INTO events(kind,created,reason,detail) VALUES('attention',?,?,?)", (time.time(),reason,detail))
            self.db.execute('UPDATE incident SET active=1 WHERE id=1')
        self.set('needs_attention', detail)

    def restored(self, detail):
        active = self.db.execute('SELECT active FROM incident WHERE id=1').fetchone()[0]
        if active:
            self.db.execute("INSERT INTO events(kind,created) VALUES('restored',?)", (time.time(),))
            self.db.execute('UPDATE incident SET active=0 WHERE id=1')
        self.set('idle', detail)

    def close(self):
        self.db.close()
        self.lock.close()


def browser_network_options(proxy_server):
    if proxy_server is None:
        return {}
    if not isinstance(proxy_server, str):
        raise ValueError('Browser proxy must be a local SOCKS5 endpoint')
    parsed = urlparse(proxy_server)
    if (parsed.scheme != 'socks5' or parsed.hostname not in ('127.0.0.1', '10.0.2.2', 'host.containers.internal')
            or parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment or not parsed.port):
        raise ValueError('Browser proxy must be a local SOCKS5 endpoint')
    return {'proxy': {'server': proxy_server, 'bypass': '<-loopback>'},
            'args': ['--disable-quic', '--force-webrtc-ip-handling-policy=disable_non_proxied_udp',
                     '--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE ' + parsed.hostname]}


class Browser:
    def __init__(self, root, executable='/usr/bin/chromium', proxy_server=None):
        self.root, self.executable = Path(root), executable
        self.network_options = browser_network_options(proxy_server)
        self.context = None
        self.page = None
        self.status = None
        self.last_failure_kind = 'validation'

    async def start(self):
        from playwright.async_api import async_playwright
        self.playwright = await async_playwright().start()
        options = dict(self.network_options)
        extra_args = options.pop('args', [])
        self.context = await self.playwright.chromium.launch_persistent_context(
            str(self.root / 'profile'), executable_path=self.executable, headless=False,
            locale='ro-RO', viewport={'width': 1000, 'height': 1000},
            accept_downloads=False, args=['--window-size=1000,1100', *extra_args], **options)
        self.page = self.context.pages[0] if self.context.pages else await self.context.new_page()
        self.page.on('response', self.track_response)
        # A restored page must not cause an implicit network retry after a restart.
        # Discard all restored tabs and start a new local-only page.
        for page in list(self.context.pages):
            if page != self.page:
                await page.close()
        await self.page.goto('about:blank')
        await self.page.set_content('''<html lang="en"><body style="font:28px sans-serif;padding:35px">
          <h1>Private eMAG browser</h1><p>Setup only. No eMAG request has been made.</p>
          <p>Tap the button below to test remote control from your phone.</p>
          <button style="font-size:30px;padding:25px" onclick="this.textContent='Touch works!'">Test touch</button>
          </body></html>''')

    def track_response(self, response):
        if response.request.is_navigation_request() and response.frame == self.page.main_frame:
            self.status = response.status

    async def navigate(self, url):
        if not emag_url(url):
            raise ValueError('Only configured HTTPS eMAG products are allowed')
        # Use the current primary tab; no new profile and no backend switching.
        await self.fetch(url)
        return await self.inspect(require_status=True)

    async def fetch(self, url):
        self.status = None
        response = await self.page.goto(url, wait_until='domcontentloaded', timeout=30000)
        if response is None or not emag_url(self.page.url):
            raise AccessFailure('Saved browser returned no trusted eMAG document')
        if self.status is None:self.status = response.status
        html = await self.page.content()
        if len(html.encode()) > 8_000_000:
            raise ValueError('Page exceeds size limit')
        offers, links = parse(html, self.page.url)
        readable = bool(offers or (emag_listing_url(url) and links))
        try:
            check_access(html, self.status, 'saved browser', structured=readable)
        except AccessFailure as exc:
            if exc.kind != 'verification':raise
            # Allow the browser's ordinary verification to finish in this same
            # navigation. Never reload, solve a CAPTCHA, or switch routes here.
            await self.wait_for_document(15000)
            html = await self.page.content()
            offers, links = parse(html, self.page.url)
            check_access(html, self.status, 'saved browser', structured=bool(offers or (emag_listing_url(url) and links)))
        if not offers and not (emag_listing_url(url) and links):
            # DOMContentLoaded can precede asynchronously inserted offer data.
            # Wait within this navigation; never retry or wait through a challenge.
            await self.wait_for_document(5000)
            html = await self.page.content()
            offers, links = parse(html, self.page.url)
            check_access(html, self.status, 'saved browser', structured=bool(offers or (emag_listing_url(url) and links)))
            if not offers and not (emag_listing_url(url) and links):
                raise PageCoverageFailure('HTTP 200 page has no supported structured offer or listing data')
        return html

    async def wait_for_document(self, timeout):
        try:
            await self.page.wait_for_function('''() => /emag\\s+captcha/i.test(document.title) || Boolean(document.querySelector('#card_grid a[href*="/pd/"]')) || Array.from(document.querySelectorAll('script[type="application/ld+json"]')).some(s => /"Product"/.test(s.textContent) && /"offers"/.test(s.textContent))''', timeout=timeout)
        except Exception:
            pass

    async def inspect(self, require_status=False):
        self.last_failure_kind = 'validation'
        if not emag_url(self.page.url):
            return False, 'The browser is not on an eMAG page.'
        html = await self.page.content()
        offers, _ = parse(html, self.page.url)
        try:
            # A manual solve can replace/navigate the challenge document. Validate
            # the present page rather than rejecting a stale original 511 status.
            check_access(html, (self.status or 200) if require_status else 200, 'browser',structured=bool(offers))
        except AccessFailure as exc:
            self.last_failure_kind = exc.kind
            return False, str(exc)
        offers = [offer for offer in offers if emag_url(offer['url'])]
        if not offers:
            return False, 'No structured product offers are readable. Polling remains paused.'
        return True, f'Access test passed: {len(offers)} structured offer(s).'

    async def close(self):
        if self.context:
            await self.context.close()
        if hasattr(self, 'playwright'):
            await self.playwright.stop()


@dataclass
class Session:
    csrf: str
    expires: float
    interactive: bool = False


class Gateway:
    def __init__(self, config, browser, state):
        self.config, self.browser, self.state = config, browser, state
        self.origin = config['origin'].rstrip('/')
        origin = urlparse(self.origin)
        if origin.scheme != 'https' or origin.path or origin.query or origin.fragment or origin.username:
            raise ValueError('A private HTTPS origin is required')
        if not config.get('owner_login') or not emag_url(config.get('product_url', '')):
            raise ValueError('Owner login and trusted product URL are required')
        self.host = origin.netloc
        self.sessions = {}
        self.sockets = set()
        self.writers = {}
        self.operation = asyncio.Lock()
        self.access_validated = False
        # Survives reloads of the checkout module, e.g. a pending order confirmation.
        self.memory = {}
        self.assets = Path(config.get('assets', '/usr/share/novnc')).resolve()
        here = Path(__file__).resolve()
        self.ui = here.parents[1] / 'handoff' if (here.parents[1] / 'handoff').is_dir() else here.parent / '_assets' / 'handoff'

    @web.middleware
    async def guard(self, request, handler):
        # The container port is published only on host loopback. Serve strips and
        # overwrites identity headers. Other local services are a trusted boundary.
        login = request.headers.get('Tailscale-User-Login', '')
        if not hmac.compare_digest(login, self.config['owner_login']):
            raise web.HTTPForbidden(text='This private page is restricted to its owner.')
        if request.host != self.host:
            raise web.HTTPForbidden(text='Unexpected host.')
        if request.method != 'GET' or request.path == '/ws':
            if request.headers.get('Origin') != self.origin:
                raise web.HTTPForbidden(text='Unexpected origin.')
        if request.method == 'POST':
            session = self.session(request)
            if not hmac.compare_digest(request.headers.get('X-CSRF-Token', ''), session.csrf):
                raise web.HTTPForbidden(text='Invalid request token.')
        response = await handler(request)
        if not response.prepared:
            response.headers.update({'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
                                     'Referrer-Policy': 'no-referrer', 'X-Frame-Options': 'DENY',
                                     'Content-Security-Policy': "default-src 'self'; connect-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; script-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"})
        return response

    def session(self, request):
        session = self.sessions.get(request.cookies.get(COOKIE, ''))
        if not session or session.expires <= time.monotonic():
            raise web.HTTPUnauthorized(text='Session expired. Reload this page.')
        return session

    async def index(self, request):
        token = request.cookies.get(COOKIE, '')
        session = self.sessions.get(token)
        if not session or session.expires <= time.monotonic():
            token = secrets.token_urlsafe(32)
            session = Session(secrets.token_urlsafe(32), time.monotonic() + 900)
            self.sessions[token] = session
        html = (self.ui / 'index.html').read_text().replace('__CSRF__', session.csrf).replace('__MODE__', 'Setup only · deal monitoring disabled' if self.config.get('setup_only', True) else 'Event monitor · private browser handoff')
        response = web.Response(text=html, content_type='text/html')
        response.set_cookie(COOKIE, token, secure=True, httponly=True, samesite='Strict', path='/', max_age=900)
        return response

    async def static(self, request):
        self.session(request)
        if request.path == '/app.js':
            path = self.ui / 'app.js'
        else:
            path = (self.assets / request.match_info['path']).resolve()
            if not path.is_relative_to(self.assets) or path.suffix not in ('.js', '.css', '.json', '.svg', '.png'):
                raise web.HTTPNotFound()
        if not path.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(path)

    async def status(self, request):
        self.session(request)
        return web.json_response({'mode': self.state.mode, 'detail': self.state.detail,
                                  'setup_only': self.config.get('setup_only', True),
                                  'monitoring_enabled': not self.config.get('setup_only', True),
                                  'ready': self.access_validated and self.state.mode == 'idle'})

    async def disconnect(self):
        for session in self.sessions.values():
            session.interactive = False
        sockets = list(self.sockets)
        for writer in list(self.writers.values()):
            writer.close()
        await asyncio.gather(*(ws.close(code=1000, message=b'Browser control ended') for ws in sockets))

    async def control(self, request):
        session = self.session(request)
        async with self.operation:
            await self.disconnect()
            session.interactive = True
            self.state.set('user_control', 'You control the remote browser. Automatic navigation is paused.')
        return web.json_response({'ok': True})

    async def end_control(self, request):
        self.session(request)
        async with self.operation:
            await self.disconnect()
            self.state.set('needs_attention', 'Remote control closed. Deal monitoring is disabled.')
        return web.json_response({'ok': True})

    async def check(self, request):
        self.session(request)
        async with self.operation:
            await self.disconnect()
            self.state.set('validating', 'Checking the current browser page once.')
            try:
                good, detail = await self.browser.inspect()
            except Exception:
                good, detail = False, 'Browser inspection failed. No automatic retry was made.'
            if good:
                self.access_validated = True
                self.state.restored(detail)
            else:
                reason=getattr(self.browser,'last_failure_kind','validation')
                self.state.attention(detail,reason=reason if isinstance(reason,str) else 'validation')
        return web.json_response({'ok': good, 'detail': detail})

    async def navigate(self, request):
        self.session(request)
        if not self.operation.locked() and self.state.mode != 'user_control':
            async with self.operation:
                await self.disconnect()
                self.state.set('validating', 'Opening the configured eMAG product once.')
                try:
                    good, detail = await self.browser.navigate(self.config['product_url'])
                    reason=getattr(self.browser,'last_failure_kind','validation')
                    if not isinstance(reason,str):reason='validation'
                except AccessFailure as exc:
                    good,detail,reason=False,str(exc),exc.kind
                except Exception as exc:
                    good, detail = False, 'Browser navigation failed. No automatic retry was made.'
                    reason='network' if transient_browser_error(exc) else 'validation'
                if good:
                    self.access_validated = True
                    self.state.restored(detail)
                else:
                    self.state.attention(detail,reason=reason)
            return web.json_response({'ok': good, 'detail': detail})
        raise web.HTTPConflict(text='End remote control before navigating.')

    async def fetch(self, request):
        self.session(request)
        try:
            data = await request.json()
            url = data.get('url') if isinstance(data, dict) else None
            trusted = isinstance(url, str) and emag_url(url) and (emag_listing_url(url) or '/pd/' in urlparse(url).path)
        except (ValueError, TypeError):
            trusted = False
        if not trusted:
            raise web.HTTPBadRequest(text='A public eMAG category, search or product URL is required.')
        async with self.operation:
            if not self.access_validated or self.state.mode != 'idle':
                return web.json_response({'reason': 'Saved browser is paused; complete the phone handoff and Check access first.', 'retryable': False}, status=423)
            try:
                html = await self.browser.fetch(url)
                return web.json_response({'html': html})
            except PageCoverageFailure as exc:
                # Coverage failure is not proof of a CAPTCHA or expired session.
                # Return it separately so a bounded catalog test can report/skip it.
                return web.json_response({'reason': str(exc)}, status=422)
            except AccessFailure as exc:
                if not exc.retryable:
                    self.access_validated = False
                    self.state.attention(str(exc),reason=exc.kind)
                return web.json_response({'reason': str(exc), 'retryable': exc.retryable}, status=502 if exc.retryable else 423)
            except Exception as exc:
                if transient_browser_error(exc):
                    return web.json_response({'reason':'Temporary browser/tunnel connection failure; automatic retry is pending.','retryable':True},status=502)
                self.access_validated = False
                self.state.attention('Saved browser request failed. Inspect the browser before retrying.',reason='browser')
                return web.json_response({'reason': self.state.detail, 'retryable': False}, status=423)

    async def cart(self, request):
        # Kept for clients that predate /api/step.
        return await self.step(request, name='add_to_cart')

    async def step(self, request, name=None):
        """Run one buying step from the reloadable checkout module under the gateway's safety rules."""
        self.session(request)
        if not self.config.get('purchases_enabled', False):
            return web.json_response({'ok': False, 'detail': 'purchases are disabled in the gateway configuration'}, status=403)
        try:
            data = await request.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            raise web.HTTPBadRequest(text='A JSON object is required.')
        if name is None:
            name, data = data.get('step'), data.get('args', {})
        module = steps()
        handler = module.STEPS.get(name) if isinstance(name, str) else None
        if handler is None or not isinstance(data, dict):
            raise web.HTTPBadRequest(text='Unknown buying step.')
        try:
            args = module.validate(name, data)
        except ValueError as exc:
            raise web.HTTPBadRequest(text=str(exc)) from None
        async with self.operation:
            if not self.access_validated or self.state.mode != 'idle':
                return web.json_response({'ok': False, 'detail': 'saved browser is paused for the phone handoff', 'retryable': False}, status=423)
            label = args.get('label') or name
            evidence = Path(self.config['state_directory']) / 'purchases' / (time.strftime('%Y%m%d-%H%M%S') + '-' + label)
            try:
                return web.json_response(await handler(self.browser, args, evidence, self.memory))
            except PageCoverageFailure as exc:
                return web.json_response({'ok': False, 'step': name, 'detail': str(exc)})
            except AccessFailure as exc:
                if not exc.retryable:
                    self.access_validated = False
                    self.state.attention(str(exc), reason=exc.kind)
                return web.json_response({'ok': False, 'detail': 'access check: ' + str(exc), 'retryable': exc.retryable})
            except Exception as exc:
                if transient_browser_error(exc):
                    return web.json_response({'ok': False, 'detail': 'temporary browser/tunnel failure', 'retryable': True})
                # Unknown page state during a buying step: hand the browser to the phone, never continue blind.
                self.access_validated = False
                self.state.attention(f'Buying step {name} stopped on an unexpected page. Inspect the browser.', reason='browser')
                return web.json_response({'ok': False, 'detail': f'unexpected page ({type(exc).__name__})'})

    async def websocket(self, request):
        async with self.operation:
            session = self.session(request)
            if not session.interactive or self.state.mode != 'user_control':
                raise web.HTTPForbidden(text='Open remote control first.')
            if self.sockets:
                raise web.HTTPConflict(text='One remote viewer is already connected.')
            reader, writer = await asyncio.open_connection('127.0.0.1', self.config.get('vnc_port', 5900))
            ws = web.WebSocketResponse(protocols=['binary'], max_msg_size=2**20, heartbeat=20)
            try:
                await ws.prepare(request)
            except BaseException:
                writer.close()
                await writer.wait_closed()
                raise
            self.sockets.add(ws)
            self.writers[ws] = writer

        async def receive_vnc():
            while session.interactive and session.expires > time.monotonic():
                data = await reader.read(65536)
                if not data:
                    break
                await ws.send_bytes(data)
            await ws.close()

        relay = asyncio.create_task(receive_vnc())
        try:
            async for message in ws:
                if not session.interactive or session.expires <= time.monotonic():
                    break
                if message.type == WSMsgType.BINARY:
                    writer.write(message.data)
                    await writer.drain()
                elif message.type == WSMsgType.TEXT:
                    break
        finally:
            relay.cancel()
            await asyncio.gather(relay, return_exceptions=True)
            self.sockets.discard(ws)
            self.writers.pop(ws, None)
            writer.close()
            await writer.wait_closed()
            await ws.close()
        return ws

    async def lifetime(self, app):
        async def expire():
            while True:
                await asyncio.sleep(1)
                expired = [key for key, value in self.sessions.items() if value.expires <= time.monotonic()]
                if any(self.sessions[key].interactive for key in expired):
                    async with self.operation:
                        await self.disconnect()
                        self.state.set('needs_attention', 'Phone session expired. Reload to reconnect; monitoring is paused.')
                for key in expired:
                    self.sessions.pop(key, None)
        task = asyncio.create_task(expire())
        yield
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await self.disconnect()

    def app(self):
        app = web.Application(middlewares=[self.guard], client_max_size=1024)
        app.router.add_get('/', self.index)
        app.router.add_get('/app.js', self.static)
        app.router.add_get('/novnc/{path:.*}', self.static)
        app.router.add_get('/api/status', self.status)
        app.router.add_post('/api/control', self.control)
        app.router.add_post('/api/close', self.end_control)
        app.router.add_post('/api/check', self.check)
        app.router.add_post('/api/navigate', self.navigate)
        app.router.add_post('/api/fetch', self.fetch)
        app.router.add_post('/api/cart', self.cart)
        app.router.add_post('/api/step', self.step)
        app.router.add_get('/ws', self.websocket)
        app.cleanup_ctx.append(self.lifetime)
        return app


async def serve(config, display_services=False):
    os.umask(0o077)
    state = State(config['state_directory'])
    browser = Browser(config['state_directory'], config.get('chromium', '/usr/bin/chromium'), config.get('browser_proxy_server'))
    processes = []
    runner = None
    try:
        if display_services:
            processes.append(subprocess.Popen(['Xvfb', ':99', '-screen', '0', '1000x1100x24', '-nolisten', 'tcp'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
            for _ in range(50):
                if Path('/tmp/.X11-unix/X99').exists():
                    break
                await asyncio.sleep(0.1)
            processes.append(subprocess.Popen(['x11vnc', '-display', ':99', '-localhost', '-rfbport', '5900', '-forever', '-shared', '-nopw', '-noxdamage', '-nosel', '-noclipboard'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        Path('/tmp/browser-home').mkdir(mode=0o700, exist_ok=True)
        os.environ['HOME'] = '/tmp/browser-home'
        await browser.start()
        gateway = Gateway(config, browser, state)
        runner = web.AppRunner(gateway.app(), access_log=None)
        await runner.setup()
        await web.TCPSite(runner, config.get('bind', '127.0.0.1'), config.get('port', 8080)).start()
        print('Private phone handoff ready. Browser startup makes no eMAG navigation.', flush=True)
        stop = asyncio.Event()
        for signum in (signal.SIGTERM, signal.SIGINT):
            asyncio.get_running_loop().add_signal_handler(signum, stop.set)
        await stop.wait()
    finally:
        if runner:
            await runner.cleanup()
        await browser.close()
        for process in reversed(processes):
            process.terminate()
            process.wait(timeout=10)
        state.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True)
    parser.add_argument('--display-services', action='store_true')
    args = parser.parse_args()
    try:
        asyncio.run(serve(json.loads(Path(args.config).read_text()), args.display_services))
    except KeyboardInterrupt:
        pass


if __name__ == '__main__':
    main()
