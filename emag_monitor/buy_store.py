"""Dashboard access to the private buy targets file: read, validated edits, pause switch, status and activity."""
import copy
import hashlib
import json
import re
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from .autobuy import MODES, TargetError, armed, private_file, settings, validate
from .configuration import file_lock, load_config, write_private_json


class BuyConflict(TargetError):
    pass


TARGET_FIELDS = {'label', 'product_url', 'mode', 'max_price_ron', 'emag_only', 'resealed', 'resealed_max_price_ron',
                 'armed_from', 'armed_until', 'enabled', 'slow_check', 'interval_minutes', 'max_unit_price_ron', 'vouchers',
                 'repeat_after_days'}
CHECKOUT_FIELDS = {'shipping_method', 'pickup_point', 'payment_method', 'card_last4', 'max_extra_ron'}


def local_time(value):
    """'2027-01-15T09:30' from the form; empty clears. Times without an offset are Bucharest time."""
    if value in (None, ''):
        return None
    if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?', value):
        raise TargetError('Use a date and time such as 2027-01-15 09:30.')
    return value


def edited(existing, changes):
    if changes.keys() - TARGET_FIELDS:
        raise TargetError('Unsupported setting.')
    target = copy.deepcopy(existing)
    for key in ('label', 'product_url'):
        if key in changes:
            if not isinstance(changes[key], str):
                raise TargetError(f'{key} must be text.')
            target[key] = changes[key].strip()
    if 'product_url' in changes:
        target['product_url'] = target['product_url'].split('?')[0].split('#')[0]
    if 'label' in changes and not 0 < len(target['label']) <= 80:
        raise TargetError('Give the product a short name.')
    for key in ('mode', 'max_price_ron', 'resealed', 'enabled', 'slow_check', 'max_unit_price_ron', 'vouchers', 'repeat_after_days'):
        if key in changes:
            target[key] = changes[key]
    if target.get('max_price_ron') == '':
        target.pop('max_price_ron', None)  # No limit: allowed for Wishlist and Paused only (checked by validate).
    if target.get('max_unit_price_ron') in ('', None):
        target.pop('max_unit_price_ron', None)
    if target.get('repeat_after_days') in ('', None):
        target.pop('repeat_after_days', None)
    if not isinstance(target.get('enabled', True), bool):
        raise TargetError('Enabled must be on or off.')
    if 'interval_minutes' in changes:
        if changes['interval_minutes'] in (None, ''):
            target.pop('interval_minutes', None)
        else:
            target['interval_minutes'] = changes['interval_minutes']
    if 'resealed_max_price_ron' in changes:
        if changes['resealed_max_price_ron'] in (None, ''):
            target.pop('resealed_max_price_ron', None)
        else:
            target['resealed_max_price_ron'] = changes['resealed_max_price_ron']
    if 'emag_only' in changes:
        if not isinstance(changes['emag_only'], bool):
            raise TargetError('Seller choice must be on or off.')
        target['allowed_sellers'] = ['eMAG'] if changes['emag_only'] else []
    for key in ('armed_from', 'armed_until'):
        if key in changes:
            value = local_time(changes[key])
            if value:
                target[key] = value
            else:
                target.pop(key, None)
    return target


def public(target, zone, now, slow=None, hours=6):
    checked = validate(target, zone)
    is_armed = armed(checked, now)
    # Slow-paced: armed with an interval (acts at your price) or an unarmed wishlist product (alerts only).
    pace = timedelta(minutes=checked['interval_minutes']) if is_armed and checked['interval_minutes'] else \
        timedelta(hours=hours) if not is_armed and checked['slow_check'] else None
    return {'id': target['id'], 'label': checked['label'], 'product_url': checked['product_url'], 'product_id': checked['product_id'],
            'mode': checked['mode'], 'max_price_ron': checked['max_price_ron'], 'emag_only': checked['allowed_sellers'] == ['eMAG'],
            'allowed_sellers': checked['allowed_sellers'], 'resealed': checked['resealed'],
            'resealed_max_price_ron': target.get('resealed_max_price_ron'), 'enabled': checked['enabled'],
            'armed_from': target.get('armed_from'), 'armed_until': target.get('armed_until'), 'armed_now': armed(checked, now),
            'phase': 'scheduled' if checked['armed_from'] and now < checked['armed_from']
                     else 'ended' if checked['armed_until'] and now > checked['armed_until'] else 'open',
            'slow_check': checked['slow_check'], 'last_slow_check': slow,
            'interval_minutes': checked['interval_minutes'],
            'max_unit_price_ron': checked['max_unit_price_ron'], 'vouchers': checked['vouchers'],
            'repeat_after_days': checked['repeat_after_days'],
            'next_slow_check': (max(now, datetime.fromisoformat(slow['checked']) + pace).isoformat()
                                if slow else now.isoformat()) if pace else None}


class BuyStore:
    def __init__(self, config_path, database=None):
        self.config_path, self.database = Path(config_path), database

    def paths(self):
        config = load_config(self.config_path)
        options = settings(config)
        if not options['targets_file']:
            raise TargetError('Buying is not configured (buy.targets_file).')
        return config, Path(options['targets_file']).expanduser(), options

    def read(self, now=None):
        config, path, options = self.paths()
        now = now or datetime.now(timezone.utc)
        private = private_file(config)
        zone = ZoneInfo(config['timezone'])
        revision = hashlib.sha256(json.dumps(private, sort_keys=True).encode()).hexdigest()
        targets, problems = [], []
        checks = self.slow_checks()
        for target in private['targets']:
            try:
                targets.append(public(target, zone, now, checks.get(target.get('id')), options['slow_check_hours']))
            except TargetError as error:
                problems.append(str(error))
        try:
            status = json.loads(Path(options['status_file']).read_text()) if options['status_file'] else None
        except (OSError, ValueError):
            status = None
        return {'revision': revision, 'paused': bool(private.get('paused')), 'targets': targets, 'problems': problems,
                'checkout': {k: private.get('checkout', {}).get(k) for k in CHECKOUT_FIELDS}, 'modes': list(MODES),
                'max_carts_per_day': options['max_carts_per_day'], 'interval_seconds': options['sprint_interval_seconds'],
                'status': status, 'events': self.events(), 'timezone': config['timezone']}

    def slow_checks(self):
        if not self.database:
            return {}
        try:
            with closing(sqlite3.connect(f'file:{self.database}?mode=ro', uri=True)) as db:
                columns = {row[1] for row in db.execute('PRAGMA table_info(buy_checks)')}
                extra = ', extra' if 'extra' in columns else ', NULL'
                rows = db.execute('SELECT target_id, checked, outcome, price, resealed' + extra + ' FROM buy_checks').fetchall()
        except sqlite3.Error:
            return {}
        return {row[0]: {'checked': row[1], 'outcome': row[2], 'price': row[3], 'resealed': json.loads(row[4] or '[]'),
                         **json.loads(row[5] or '{}')} for row in rows}

    def events(self, limit=40):
        if not self.database:
            return []
        try:
            with closing(sqlite3.connect(f'file:{self.database}?mode=ro', uri=True)) as db:
                rows = db.execute('SELECT target_id, price, seller, action, detail, created FROM buy_events ORDER BY id DESC LIMIT ?',
                                  (limit,)).fetchall()
        except sqlite3.Error:
            return []
        return [dict(zip(('target_id', 'price', 'seller', 'action', 'detail', 'created'), row)) for row in rows]

    def change(self, revision, mutate):
        config, path, _ = self.paths()
        zone = ZoneInfo(config['timezone'])
        with file_lock(path):
            private = private_file(config)
            if revision != hashlib.sha256(json.dumps(private, sort_keys=True).encode()).hexdigest():
                raise BuyConflict('Auto-buy settings changed elsewhere. Refresh and try again.')
            private = copy.deepcopy(private)
            mutate(private)
            for target in private['targets']:
                validate(target, zone)
            if len({t['id'] for t in private['targets']}) != len(private['targets']):
                raise TargetError('Product ids must be unique.')
            write_private_json(path, private, prefix='.buy-targets-')
        return self.read()

    def save_target(self, ident, changes, revision, *, delete=False):
        def mutate(private):
            targets = private['targets']
            if ident is None:
                if len(targets) >= 30:
                    raise TargetError('Keep at most 30 products.')
                base = {'id': 'buy-' + uuid.uuid4().hex[:10], 'label': '', 'product_url': '', 'mode': 'notify',
                        'allowed_sellers': ['eMAG'], 'enabled': True, 'slow_check': True}
                targets.append(edited(base, changes))
                return
            index = next((i for i, t in enumerate(targets) if t.get('id') == ident), None)
            if index is None:
                raise TargetError('This product no longer exists. Refresh.')
            if delete:
                targets.pop(index)
            else:
                targets[index] = edited(targets[index], changes)
        return self.change(revision, mutate)

    def save_settings(self, changes, revision):
        if changes.keys() - {'paused', 'checkout', 'all_enabled'}:
            raise TargetError('Unsupported setting.')

        def mutate(private):
            if 'all_enabled' in changes:
                if not isinstance(changes['all_enabled'], bool):
                    raise TargetError('Arm all must be on or off.')
                for target in private['targets']:
                    if changes['all_enabled'] and target.get('max_price_ron') is None:
                        continue  # "Buy all" needs a price limit; entries without one stay on the wishlist.
                    target['enabled'] = changes['all_enabled']
                    if not changes['all_enabled']:
                        target['slow_check'] = True  # "Wishlist all": every product keeps its 6-hourly checks.
            if 'paused' in changes:
                if not isinstance(changes['paused'], bool):
                    raise TargetError('Pause must be on or off.')
                private['paused'] = changes['paused']
            if 'checkout' in changes:
                checkout = changes['checkout']
                if not isinstance(checkout, dict) or checkout.keys() - CHECKOUT_FIELDS:
                    raise TargetError('Unsupported checkout setting.')
                from .checkout import validate as validate_step
                cleaned = {k: (None if v == '' else v) for k, v in checkout.items()}
                if cleaned.get('max_extra_ron') is None:
                    cleaned.pop('max_extra_ron', None)
                try:
                    expected = validate_step('prepare_order', {'url': 'https://www.emag.ro/x/pd/CHECK/', 'max_price_ron': 1,
                                                               'expected': cleaned})['expected']
                except ValueError as error:
                    raise TargetError(str(error)) from None
                private['checkout'] = {k: v for k, v in expected.items() if v is not None}
        return self.change(revision, mutate)
