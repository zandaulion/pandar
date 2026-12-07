"""Loopback-only client for the user's persistent headed browser owner."""
import json
import os
import re
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from .errors import PageCoverageFailure

class BrowserUnavailable(ValueError):
    def __init__(self, message, *, retryable=False):
        super().__init__(message)
        self.retryable = retryable



def _session(post=False):
    path = Path(os.environ.get('EMAG_HANDOFF_CONFIG', Path.home() / '.config/emag-monitor/handoff.json'))
    config = json.loads(path.read_text())
    base = config.get('local_url', 'http://127.0.0.1:8117').rstrip('/')
    parsed = urlparse(base)
    if parsed.scheme != 'http' or parsed.hostname != '127.0.0.1' or parsed.path or parsed.username or parsed.query or parsed.fragment:
        raise ValueError('Browser gateway must be a trusted loopback HTTP endpoint')
    headers = {'Host': urlparse(config['origin']).netloc, 'Tailscale-User-Login': config['owner_login']}
    with urlopen(Request(base + '/', headers=headers), timeout=10) as response:
        html = response.read(65536).decode()
        headers['Cookie'] = response.headers['Set-Cookie'].split(';')[0]
    if post:
        csrf = re.search(r'name="csrf" content="([^"]+)"', html)
        if not csrf:
            raise ValueError('Browser gateway did not supply a request token')
        headers.update({'Origin': config['origin'], 'X-CSRF-Token': csrf[1], 'Content-Type': 'application/json'})
    return base, headers


def fetch(url):
    try:
        base, headers = _session(post=True)
        with urlopen(Request(base + '/api/fetch', headers=headers, data=json.dumps({'url': url}).encode()), timeout=65) as response:
            payload = json.loads(response.read(8_100_000))
            return payload['html']
    except HTTPError as exc:
        if exc.code == 422:
            with exc:
                data = json.loads(exc.read(4096))
            raise PageCoverageFailure(data.get('reason', 'Product markup is unsupported')) from None
        if exc.code in (423, 502):
            with exc:
                data = json.loads(exc.read(4096))
            raise BrowserUnavailable(data.get('reason', 'Saved browser access unavailable'), retryable=data.get('retryable') is True) from None
        raise ValueError('Browser gateway request failed: HTTP ' + str(exc.code)) from None


def config_origin():
    """The private page's origin, for links in pushes."""
    path = Path(os.environ.get('EMAG_HANDOFF_CONFIG', Path.home() / '.config/emag-monitor/handoff.json'))
    return json.loads(path.read_text())['origin'].rstrip('/')


def step(name, args, *, timeout=180):
    """Run one buying step in the saved browser. Returns its JSON result; gateway refusals come back as ok=False."""
    try:
        base, headers = _session(post=True)
        body = json.dumps({'step': name, 'args': args}).encode()
        with urlopen(Request(base + '/api/step', headers=headers, data=body), timeout=timeout) as response:
            return json.loads(response.read(8_100_000))
    except HTTPError as exc:
        with exc:
            raw = exc.read(4096)
        try:
            data = json.loads(raw)
        except ValueError:
            data = {'detail': raw.decode(errors='replace')}
        return {'ok': False, 'detail': data.get('detail') or data.get('reason') or f'gateway HTTP {exc.code}', 'status': exc.code}


def ready():
    """Poll local state only. Never navigate eMAG while intervention is pending."""
    base, headers = _session()
    with urlopen(Request(base + '/api/status', headers=headers), timeout=10) as response:
        data = json.loads(response.read(4096))
    return data.get('ready') is True
