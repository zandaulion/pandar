"""Publishes local service states to a file, so the sandboxed dashboard needs no systemd access."""
import argparse
import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

UNITS = ('pandar-hourly.timer', 'pandar-event-day.service', 'pandar-hourly.service', 'pandar-egress.service')
MAX_AGE = timedelta(minutes=3)


def write(path, units=UNITS, now=None):
    from .statistics import unit_active
    states = {}
    for unit in units:
        try:
            states[unit] = unit_active(unit)
        except (ValueError, OSError):
            states[unit] = None
    path = Path(path)
    temporary = path.with_name(path.name + '.tmp')
    temporary.write_text(json.dumps({'written_utc': (now or datetime.now(timezone.utc)).isoformat(), 'units': states}))
    os.replace(temporary, path)


def read(path, now=None):
    """Unit states from the file; empty when it is missing, malformed or stale."""
    try:
        data = json.loads(Path(path).read_text())
        written = datetime.fromisoformat(data['written_utc'])
        units = data['units']
    except (ValueError, OSError, KeyError, TypeError):
        return {}
    age = (now or datetime.now(timezone.utc)) - written
    if not isinstance(units, dict) or age > MAX_AGE or age < -MAX_AGE:
        return {}
    return {unit: state for unit, state in units.items() if isinstance(state, bool)}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', required=True)
    parser.add_argument('--interval', type=int, default=30)
    args = parser.parse_args()
    while True:
        try:
            write(args.output)
        except OSError:
            pass
        time.sleep(args.interval)


if __name__ == '__main__':
    main()
