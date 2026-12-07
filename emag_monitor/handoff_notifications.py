"""Host-side handoff event relay; browser container never sees ntfy credentials."""
import argparse
import json
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from .__main__ import notify


def deliver_once(config, state_path, link):
    with closing(sqlite3.connect(state_path, timeout=5)) as db:
        events = db.execute('SELECT id,kind,reason FROM events WHERE notified=0 ORDER BY id').fetchall()
        skipped=set()
        for first,second in zip(events,events[1:]):
            if first[1]=='attention' and second[1]=='restored':
                skipped.update((first[0],second[0]))
        if skipped:
            db.executemany('UPDATE events SET notified=1 WHERE id=?',[(event_id,) for event_id in skipped])
            db.commit()
        for event_id, kind, reason in events:
            if event_id in skipped:
                continue
            if kind == 'attention':
                title,body={
                    'captcha':('eMAG CAPTCHA needs attention','A CAPTCHA was detected. Solve it in the private browser, then check access.'),
                    'verification':('eMAG access verification paused','Browser verification did not finish. A visible CAPTCHA may not be present. Open the private browser and check access.'),
                    'network':('eMAG connection unavailable','The browser connection is unavailable. Check the egress host and Tailscale connectivity before validating access.'),
                    'restart':('eMAG browser restarted','The saved browser needs one product-access validation after restart.'),
                    'validation':('eMAG product access not verified','No readable product offer was confirmed. This does not necessarily mean a CAPTCHA. Load eMAG once and check access.'),
                }.get(reason,('eMAG browser needs attention','Browser access failed. Open the private handoff to inspect and check access.'))
                notify(config,title,body+' Monitoring is paused.',link)
            elif kind == 'restored':
                notify(config, 'eMAG browser access restored',
                       'The current browser session can read product data again. Scheduled checks can continue.', link)
            db.execute('UPDATE events SET notified=1 WHERE id=?', (event_id,))
            db.commit()
    return len(events)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--handoff-config', required=True)
    parser.add_argument('--monitor-config', default='watchlist.json')
    parser.add_argument('--credentials', required=True)
    args = parser.parse_args()
    handoff = json.loads(Path(args.handoff_config).read_text())
    config = json.loads(Path(args.monitor_config).read_text())
    for line in Path(args.credentials).read_text().splitlines():
        key, value = line.split('=', 1)
        if key in (config['notifications']['topic_env'], config['notifications']['token_env'], config['notifications'].get('server_env')):
            os.environ[key] = value
    path = Path(handoff['host_state_directory']) / 'handoff.sqlite3'
    delay = 3
    while True:
        try:
            if path.exists():
                deliver_once(config, path, handoff['origin'])
            delay = 3
        except (ValueError, OSError, sqlite3.Error):
            print('Handoff notification failed; retrying with backoff. Details withheld.', flush=True)
            delay = min(delay * 2, 300)
        time.sleep(delay)


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        pass
