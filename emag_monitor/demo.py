"""Synthetic data for trying the dashboard without eMAG: products, price history and auto-buy entries."""
import json
import random
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import autobuy, history, listing_state

PRODUCTS = [
    ('mini-home-server', 'DEMO01', 'Example Mini PC Nova, AMD Ryzen 7, 32 GB RAM, 1 TB SSD', 'eMAG', 2899.99),
    ('mini-home-server', 'DEMO02', 'Example Mini PC Atlas, AMD Ryzen 5, 32 GB RAM, 512 GB SSD', 'Example Store', 2249.00),
    ('mini-home-server', 'DEMO03', 'Example Mini PC Orbit, AMD Ryzen 9, 64 GB RAM, 2 TB SSD', 'eMAG', 4599.00),
    ('dyson-upright', 'DEMO04', 'Example upright vacuum V9 Absolute, 60 min, 0.76 l', 'eMAG', 2549.99),
    ('dyson-upright', 'DEMO05', 'Example upright vacuum V7 Origin, 40 min', 'eMAG', 1499.00),
    ('dyson-upright', 'DEMO06', 'Example upright vacuum Gen Detect, 70 min, laser head', 'Example Store', 3899.00),
]


def url(code):
    return f'https://www.emag.ro/example-product/pd/{code}/'


def build(directory, now=None, seed=7):
    """Write a demo config, database and auto-buy file into an empty directory and return their paths."""
    rng = random.Random(seed)
    now = now or datetime.now(timezone.utc)
    root = Path(directory)
    root.mkdir(parents=True, exist_ok=True)
    here = Path(__file__).resolve()
    source = here.parents[1] / 'watchlist.example.json'
    example = json.loads((source if source.exists() else here.parent / '_assets' / 'watchlist.example.json').read_text())
    example['monitoring']['category_overrides_file'] = str(root / 'categories.json')
    example['buy']['targets_file'] = str(root / 'buy-targets.json')
    # Every writable file of the demo lives in its own folder, never in the real state directory.
    example['monitoring']['hidden_products_file'] = str(root / 'hidden.json')
    config = root / 'watchlist.json'
    config.write_text(json.dumps(example, indent=2))
    database = root / 'prices.sqlite3'
    with closing(sqlite3.connect(database)) as db:
        # Throwaway data: skip the per-commit disk syncs that history.record relies on in production.
        db.execute('PRAGMA synchronous=OFF')
        db.execute('PRAGMA journal_mode=MEMORY')
        history.initialize(db)
        listing_state.initialize(db)
        autobuy.initialize(db)
        for watch, code, name, seller, base in PRODUCTS:
            price = base * 1.12
            for step in range(120):  # 30 days, every 6 hours
                observed = now - timedelta(hours=6 * (120 - step))
                price = max(base * 0.82, price * (1 + rng.uniform(-0.018, 0.014)))
                if step in (70, 71) and code in ('DEMO01', 'DEMO04'):
                    price = base * 0.9  # a short campaign dip
                offer = {'url': url(code), 'name': name, 'seller': seller, 'price': round(price, 2), 'currency': 'RON',
                         'stock': 'InStock', 'condition': 'NewCondition'}
                history.record(db, [offer], source='product', observed=observed.isoformat())
            db.execute('INSERT OR REPLACE INTO category_listings VALUES (?,?,?,?,?)',
                       (watch, 'demo', code, name, round(price, 2)))
        for target, price, action, minutes in (('demo-pc', 2459.0, 'carted', 3), ('demo-vacuum', 2099.0, 'resealed_notified', 55),
                                               ('demo-airfryer', 949.0, 'wishlist_notified', 140)):
            db.execute('INSERT INTO buy_events (target_id,arm_key,product_id,price,seller,action,detail,created) VALUES (?,?,?,?,?,?,?,?)',
                       (target, 'demo', 'DEMO', price, 'eMAG', action, None, (now - timedelta(minutes=minutes)).isoformat()))
        for target, price, outcome, hours in (('demo-phone', 4199.99, 'above limit', 2), ('demo-airfryer', 949.0, 'above limit', 2),
                                              ('demo-tv', 3899.0, 'eligible', 2), ('demo-pc', 2459.0, 'carted', 0.05)):
            db.execute('INSERT OR REPLACE INTO buy_checks (target_id, checked, outcome, price, resealed) VALUES (?,?,?,?,?)',
                       (target, (now - timedelta(hours=hours)).isoformat(), outcome, price, '[]'))
        # One example of a unit price and a campaign voucher (pandar's own estimate, as the checker stores it).
        voucher = autobuy.parse_voucher('Voucher -30% Extra Example Deals Cumpara de peste 1.000 Lei din campanie')
        db.execute('UPDATE buy_checks SET extra=? WHERE target_id=?', (json.dumps({
            'unit_price': 9.49, 'unit_name': 'portie', 'vouchers': [{**voucher, 'estimate': autobuy.voucher_estimate(949.0, 9.49, voucher)}]}),
            'demo-airfryer'))
        db.commit()
    targets = {'checkout': {'shipping_method': 'personal', 'pickup_point': 'easybox Example 1', 'payment_method': 'card',
                            'card_last4': '1111', 'max_extra_ron': 25},
               'targets': [
                   {'id': 'demo-vacuum', 'label': 'Example upright vacuum V9', 'product_url': url('DEMO04'), 'mode': 'confirm',
                    'max_price_ron': 2399, 'allowed_sellers': ['eMAG'], 'resealed': True, 'resealed_max_price_ron': 1999,
                    'enabled': True, 'slow_check': True},
                   {'id': 'demo-pc', 'label': 'Example Mini PC Atlas', 'product_url': url('DEMO02'), 'mode': 'cart',
                    'max_price_ron': 2500, 'allowed_sellers': [], 'enabled': True, 'slow_check': True, 'interval_minutes': 60},
                   {'id': 'demo-phone', 'label': 'Example foldable phone', 'product_url': url('DEMO07'), 'mode': 'notify',
                    'max_price_ron': 3500, 'allowed_sellers': ['eMAG'], 'armed_from': (now + timedelta(days=40)).strftime('%Y-%m-%dT09:00'),
                    'enabled': True, 'slow_check': True},
                   {'id': 'demo-airfryer', 'label': 'Example air fryer XXL', 'product_url': url('DEMO08'), 'mode': 'confirm',
                    'max_price_ron': 899, 'allowed_sellers': ['eMAG'], 'enabled': False, 'slow_check': True},
                   {'id': 'demo-tv', 'label': 'Example OLED TV 55"', 'product_url': url('DEMO09'), 'mode': 'notify',
                    'allowed_sellers': ['eMAG'], 'enabled': False, 'slow_check': True}]}
    (root / 'buy-targets.json').write_text(json.dumps(targets, indent=2))
    (root / 'sprint-status.json').write_text(json.dumps({'updated': now.isoformat(), 'armed': 1, 'paused': False, 'results': [
        {'target': 'demo-vacuum', 'outcome': 'above limit', 'price': 2549.99, 'resealed': [{'price': 2099.0, 'grade': 'damaged packaging'}]},
        ]}))
    return {'config': config, 'database': database, 'access_database': root / 'access.sqlite3'}
