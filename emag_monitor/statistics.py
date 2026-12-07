"""Hourly ntfy run summaries from local journal metrics, with durable send receipts."""
import argparse
import json
import sqlite3
import subprocess
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from .__main__ import notify
from .configuration import load_config


def window(config, now):
    local = now.astimezone(ZoneInfo(config['timezone']))
    anchor = (now - timedelta(minutes=5)).astimezone(ZoneInfo(config['timezone']))
    target = anchor.replace(minute=0, second=0, microsecond=0)
    slot = target.isoformat()
    event = target.date().isoformat() == config['monitoring']['event_date']
    start = now - timedelta(hours=1) if event else target
    end = min(now.astimezone(timezone.utc), target.astimezone(timezone.utc) + timedelta(hours=1)).astimezone(local.tzinfo) if not event else local
    return slot, start, end, 'pandar-event-day.service' if event else 'pandar-hourly.service'


def journal_reports(unit, start, end):
    result = subprocess.run(['journalctl', '--user', '-u', unit, '--since', '@'+str(start.timestamp()),
                             '--until', '@'+str(end.timestamp()), '-o', 'json', '--no-pager'],
                            capture_output=True, text=True, timeout=20)
    if result.returncode:
        raise ValueError('Local run metrics unavailable')
    reports = []
    for line in result.stdout.splitlines():
        try:
            entry = json.loads(line)
            report = json.loads(entry.get('MESSAGE', ''))
        except (ValueError, TypeError):
            continue
        if isinstance(report, dict) and report.get('event') == 'category_scan':
            reports.append(report)
    return reports


def unit_active(unit):
    result = subprocess.run(['systemctl', '--user', 'show', unit, '--property=ActiveState', '--value'],
                            capture_output=True, text=True, timeout=10)
    if result.returncode:
        raise ValueError('Local service state unavailable')
    return result.stdout.strip() in ('active', 'activating')


def browser_mode(handoff_path):
    config = json.loads(Path(handoff_path).read_text())
    path = Path(config['host_state_directory']) / 'handoff.sqlite3'
    with closing(sqlite3.connect('file:'+str(path)+'?mode=ro', uri=True, timeout=5)) as db:
        row = db.execute('SELECT mode FROM state WHERE id=1').fetchone()
    return row[0] if row else 'unknown'


def number(report, key):
    value = report.get(key, 0)
    return value if isinstance(value, int) and value >= 0 else 0


def render(config, slot, start, end, reports, mode, running, tunnel_active):
    zone = ZoneInfo(config['timezone'])
    latest = {}
    for report in reports:
        latest[(report.get('watch'), report.get('category_url'))] = report
    expected = sum(len(w.get('category_urls', [])) for w in config['watches'] if w['enabled'])
    if not tunnel_active:
        status = 'Paused: egress tunnel unavailable'
    elif mode == 'user_control':
        status = 'Paused: phone controls the browser'
    elif mode in ('needs_attention', 'validating'):
        status = 'Paused: browser access validation required'
    elif mode != 'idle':
        status = 'Browser readiness unavailable'
    elif running:
        status = 'Scan still running; counts are partial'
    elif not reports:
        status = 'No category run reported in this window'
    elif len(latest) < expected or any(r.get('status') == 'failed' or r.get('pending_product_details', 0) or not r.get('listing_coverage_complete', False) for r in latest.values()):
        status = 'Partial scan: inspection or more coverage needed'
    elif any(number(r, 'unreadable_product_count') + number(r, 'unreadable_products_deferred') for r in latest.values()):
        status = 'Completed with unreadable product pages'
    else:
        status = 'Completed'
    stamp = datetime.fromisoformat(slot).astimezone(zone)
    title = 'eMAG run statistics · ' + stamp.strftime('%H:00')
    lines = [stamp.strftime('%d %b %Y · %H:00 %Z'), status]
    cached_matches = False
    for watch in config['watches']:
        if not watch['enabled'] or not watch.get('category_urls'):
            continue
        label = watch.get('summary_label', watch['label'])
        current = [latest[(watch['id'], url)] for url in watch['category_urls'] if (watch['id'], url) in latest]
        category_reports = [r for r in reports if r.get('watch') == watch['id']]
        lines.extend(['', label])
        if not current:
            lines.extend(['Listings: — · Matches: —', 'New: — · Changed: —', 'Errors: no run data'])
            continue
        listings = sum(number(r, 'unique_products_discovered') for r in current)
        listing_known = all(r.get('listing_coverage_complete') or number(r, 'unique_products_discovered') for r in current)
        known_matches = listing_known and all('filter_matches' in r for r in current)
        matches = str(sum(number(r, 'filter_matches') for r in current)) if known_matches else '—'
        unverified = sum(number(r, 'filter_unverified') for r in current)
        count_line = 'Listings: ' + (str(listings) if listing_known else '—') + ' · Matches: ' + matches
        if unverified:count_line += ' · Unverified: ' + str(unverified)
        lines.append(count_line)
        measured = [r for r in category_reports if r.get('new_listings') is not None and r.get('changed_listings') is not None]
        if measured:
            new_ids = {code for r in measured for code in r.get('new_listing_ids', [])}
            changed_ids = {code for r in measured for code in r.get('changed_listing_ids', [])}
            lines.append('New: ' + str(len(new_ids)) + ' · Changed: ' + str(len(changed_ids)))
        elif any(r.get('listing_baseline_created') for r in current):
            lines.append('New/changed: baseline established')
        else:
            lines.append('New: — · Changed: —')
        errors = []
        unreadable = sum(number(r, 'unreadable_product_count') + number(r, 'unreadable_products_deferred') for r in current)
        if unreadable:errors.append(str(unreadable) + ' unreadable')
        if any(r.get('access_blocked') for r in current):errors.append('access blocked')
        elif any(r.get('failure_kind')=='connection' for r in current):errors.append('connection interrupted; retry pending')
        elif any(r.get('status') == 'failed' for r in current):errors.append('scan failed')
        if any(not r.get('listing_coverage_complete', False) for r in current):errors.append('listing coverage incomplete')
        pending = sum(number(r, 'pending_product_details') for r in current)
        if pending:errors.append(str(pending) + ' not checked')
        lines.append('Errors: ' + ('; '.join(errors) if errors else 'none'))
        cached_matches = cached_matches or any(number(r, 'cached_filter_matches') for r in current)
    if cached_matches:
        lines.extend(['', 'Matches include recent verified checks.'])
    return {'title': title, 'body': '\n'.join(lines)}


def enqueue(db, slot, payload):
    db.execute('CREATE TABLE IF NOT EXISTS hourly_statistics (slot TEXT PRIMARY KEY, payload TEXT NOT NULL, receipt TEXT)')
    db.execute('INSERT OR IGNORE INTO hourly_statistics VALUES (?,?,NULL)', (slot, json.dumps(payload)))
    db.commit()


def deliver(config, db, sender=notify):
    count = 0
    for slot, text in db.execute('SELECT slot,payload FROM hourly_statistics WHERE receipt IS NULL ORDER BY slot').fetchall():
        payload = json.loads(text)
        receipt = sender(config, payload['title'], payload['body'])
        if not receipt:
            raise ValueError('Statistics notification missing receipt')
        db.execute('UPDATE hourly_statistics SET receipt=? WHERE slot=?', (receipt, slot))
        db.commit()
        count += 1
    return count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', default='watchlist.json')
    parser.add_argument('--database', required=True)
    parser.add_argument('--handoff-config', required=True)
    parser.add_argument('--preview', action='store_true')
    args = parser.parse_args()
    config = load_config(args.config)
    now = datetime.now(timezone.utc)
    local = now.astimezone(ZoneInfo(config['timezone']))
    settings = config['monitoring']
    if not settings.get('enabled') or not settings.get('hourly_statistics_enabled') or local.date().isoformat() > settings['event_date']:
        print('Statistics skipped: disabled or event ended.')
        return 0
    slot, start, end, unit = window(config, now)
    def build_payload():
        reports = journal_reports(unit, start, end)
        return render(config, slot, start, end, reports, browser_mode(args.handoff_config), unit_active(unit), unit_active('pandar-egress.service'))
    if args.preview:
        payload = build_payload()
        print(payload['title'] + '\n' + payload['body'])
        return 0
    with closing(sqlite3.connect(args.database, timeout=10)) as db:
        # Only the statistics outbox is modified; product and alert rows are untouched.
        db.execute('CREATE TABLE IF NOT EXISTS hourly_statistics (slot TEXT PRIMARY KEY, payload TEXT NOT NULL, receipt TEXT)')
        exists = db.execute('SELECT 1 FROM hourly_statistics WHERE slot=?', (slot,)).fetchone()
        if not exists:
            enqueue(db, slot, build_payload())
        sent = deliver(config, db)
        print('Statistics messages accepted:', sent)
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (ValueError, OSError, KeyError, sqlite3.Error, subprocess.SubprocessError):
        print('Statistics delivery failed; check local metrics and ntfy connectivity. Details withheld.')
        raise SystemExit(1)
