#!/usr/bin/env python3
"""Install this dashboard's service and runtime secrets without touching scans."""
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def main():
    config = Path.home() / '.config/emag-monitor'
    state = Path.home() / '.local/state/emag-monitor/web'
    config.mkdir(parents=True, exist_ok=True, mode=0o700)
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    env = config / 'web.env'
    if not env.exists():
        result = subprocess.run(['tailscale', 'status', '--json'], capture_output=True, text=True, check=True)
        hostname = json.loads(result.stdout)['Self']['DNSName'].rstrip('.')
        with os.fdopen(os.open(env, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as stream:
            stream.write('PRICE_WATCH_ADMIN_TOKEN=' + secrets.token_hex(32) + '\n')
            stream.write('PUBLIC_HOSTNAME=' + hostname + '\n')
        env.chmod(0o600)
    unit_dir = Path.home() / '.config/systemd/user'
    unit_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / 'deployment/pandar-web.service', unit_dir / 'pandar-web.service')
    subprocess.run(['systemctl', '--user', 'daemon-reload'], check=True)
    subprocess.run(['systemctl', '--user', 'enable', 'pandar-web.service'], check=True)
    subprocess.run(['systemctl', '--user', 'restart', 'pandar-web.service'], check=True)
    print('Price watch service installed; runtime credentials remain outside the checkout.')


if __name__ == '__main__':
    main()
