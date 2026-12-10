"""Regenerate docs/screenshots from the demo (made-up data only).

    uv run python tools/screenshots.py

Needs Playwright's Chromium (`uv run playwright install chromium`).
"""
import base64
import json
import os
import re
import socket
import subprocess
import sys
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'docs' / 'screenshots'
PHONE, LAPTOP = {'width': 390, 'height': 844}, {'width': 1366, 'height': 860}
SHOTS = [('phone-dark-autobuy', PHONE, 'dark', 'buy', False), ('phone-light-explore', PHONE, 'light', 'browse', False),
         ('laptop-dark-explore', LAPTOP, 'dark', 'browse', False), ('laptop-light-autobuy', LAPTOP, 'light', 'buy', False),
         ('laptop-light-history', LAPTOP, 'light', 'browse', True)]


def start_demo():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        port = s.getsockname()[1]
    env = {**os.environ, 'PRICE_WATCH_ADMIN_TOKEN': 'screenshots-' + 'x' * 32}
    server = subprocess.Popen([sys.executable, '-u', '-m', 'emag_monitor.web', '--demo', '--port', str(port)], cwd=ROOT, env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    output = ''
    while 'Dashboard:' not in output:
        line = server.stdout.readline()
        if not line:
            raise SystemExit('The demo did not start:\n' + output)
        output += line
    code = re.search(r'invitation code (\S+)', output)[1]
    request = urllib.request.Request(f'http://127.0.0.1:{port}/api/invites/redeem', data=json.dumps({'code': code}).encode(),
                                     headers={'Content-Type': 'application/json', 'Host': f'localhost:{port}'})
    with urllib.request.urlopen(request) as response:
        return server, port, response.headers['Set-Cookie'].split(';')[0]


def main():
    server, port, cookie = start_demo()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            for name, viewport, scheme, tab, history in SHOTS:
                page = browser.new_context(viewport=viewport, device_scale_factor=2, color_scheme=scheme,
                                           extra_http_headers={'Cookie': cookie}).new_page()
                errors = []
                page.on('pageerror', lambda error: errors.append(str(error)))
                page.goto(f'http://localhost:{port}/', wait_until='networkidle')
                page.evaluate("document.getElementById('update-toast')?.remove()")
                if tab != 'browse':
                    page.click(f'.tabs [data-tab="{tab}"]')
                page.wait_for_timeout(600)
                if history:
                    page.click('[data-history]')
                    page.wait_for_timeout(700)
                page.screenshot(path=str(OUT / f'{name}.png'))
                page.context.close()
                if errors:
                    raise SystemExit(f'{name}: page errors {errors}')
                print('wrote', name)
            image = lambda name: 'data:image/png;base64,' + base64.b64encode((OUT / f'{name}.png').read_bytes()).decode()
            page = browser.new_page(viewport={'width': 1600, 'height': 900}, device_scale_factor=1.5)
            page.set_content(f'''<body style="margin:0;width:1600px;height:900px;overflow:hidden;position:relative;
                background:radial-gradient(circle at 30% 20%,#232a52,#0d1225 70%)">
              <img src="{image('laptop-dark-explore')}" style="position:absolute;left:60px;top:70px;width:1180px;
                border-radius:14px;box-shadow:0 30px 80px #0009;border:1px solid #29315a">
              <img src="{image('phone-dark-autobuy')}" style="position:absolute;right:70px;top:120px;width:340px;
                border-radius:34px;box-shadow:0 30px 80px #000b;border:8px solid #05070e"></body>''')
            page.wait_for_timeout(300)
            page.screenshot(path=str(OUT / 'overview-dark.png'))
            print('wrote overview-dark')
            browser.close()
    finally:
        server.terminate()
        server.wait(10)


if __name__ == '__main__':
    main()
