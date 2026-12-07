"""Queue an hourly scan after a new validated browser recovery.

Runs independently of ntfy delivery so a publishing outage cannot delay recovery.
Only local SQLite and user systemd are accessed; this process never fetches eMAG.
"""
import argparse
import json
import sqlite3
import subprocess
import time
from contextlib import closing
from pathlib import Path

from .__main__ import hourly_scan_due
from .configuration import load_config


def request_hourly_scan():
    # Disabling the timer must also disable these extra recovery scans.
    active = subprocess.run(['systemctl', '--user', 'is-active', '--quiet', 'pandar-hourly.timer'],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
    if active.returncode:
        return False
    queued = subprocess.run(['systemctl', '--user', 'start', '--no-block', 'pandar-hourly.service'],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
    if queued.returncode:
        raise OSError('Could not queue the recovery scan')
    # Starting an already-running unit coalesces with its pending scan.
    return True


def dispatch_once(config, state_path, *, request_scan=request_hourly_scan, now=None):
    with closing(sqlite3.connect(state_path, timeout=5)) as db:
        db.execute('CREATE TABLE IF NOT EXISTS recovery_cursor (id INTEGER PRIMARY KEY CHECK(id=1), last_event INTEGER)')
        cursor = db.execute('SELECT last_event FROM recovery_cursor WHERE id=1').fetchone()
        latest = db.execute('SELECT COALESCE(MAX(id),0) FROM events').fetchone()[0]
        if cursor is None:
            # Deployment never replays old solves as new live scan requests.
            db.execute('INSERT INTO recovery_cursor VALUES(1,?)', (latest,))
            db.commit()
            return 0
        if latest == cursor[0]:
            return 0
        events = db.execute('SELECT kind FROM events WHERE id>? AND id<=?', (cursor[0], latest)).fetchall()
        queued = 0
        if any(kind == 'restored' for (kind,) in events) and hourly_scan_due(config, now):
            queued = int(request_scan())
        # Do not advance on dispatch failure: the next loop retries locally.
        db.execute('UPDATE recovery_cursor SET last_event=? WHERE id=1', (latest,))
        db.commit()
        return queued


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--handoff-config', required=True)
    parser.add_argument('--monitor-config', default='watchlist.json')
    args = parser.parse_args()
    handoff = json.loads(Path(args.handoff_config).read_text())
    path = Path(handoff['host_state_directory']) / 'handoff.sqlite3'
    while True:
        try:
            config = load_config(args.monitor_config)
            if path.exists() and dispatch_once(config, path):
                print('Validated browser recovery queued an immediate hourly scan.', flush=True)
        except (ValueError, OSError, sqlite3.Error, subprocess.TimeoutExpired):
            print('Recovery dispatch unavailable; retrying locally. Details withheld.', flush=True)
        time.sleep(3)


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        pass
