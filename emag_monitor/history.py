"""Append-only observations, independent of deal eligibility and alert state."""
import math
import re
from datetime import datetime, timezone
from urllib.parse import urlsplit, urlunsplit


def product_identity(url):
    parsed = urlsplit(url)
    match = re.search(r'/pd/([^/]+)', parsed.path)
    return match[1] if match else urlunsplit((parsed.scheme, parsed.netloc, parsed.path, '', ''))


def initialize(db):
    db.execute('''CREATE TABLE IF NOT EXISTS price_history (
        id INTEGER PRIMARY KEY, product_id TEXT NOT NULL, url TEXT NOT NULL,
        name TEXT, seller TEXT, price REAL NOT NULL, currency TEXT NOT NULL,
        stock TEXT, condition TEXT, source TEXT NOT NULL, observed TEXT NOT NULL
    )''')
    db.execute('CREATE INDEX IF NOT EXISTS price_history_product_time ON price_history(product_id, observed)')
    db.commit()


def record(db, offers, *, source='product', observed=None):
    """Persist each distinct readable offer once per document, including rejected ones."""
    timestamp = observed or datetime.now(timezone.utc).isoformat()
    seen = set()
    for offer in offers:
        price = offer.get('price')
        if isinstance(price, bool) or not isinstance(price, (float, int)) or not math.isfinite(price) or price <= 0:
            continue
        url, currency = offer.get('url'), offer.get('currency')
        if not url or not currency:
            continue
        key = (product_identity(url), offer.get('seller'), price, currency, offer.get('stock'), offer.get('condition'))
        if key in seen:
            continue
        seen.add(key)
        db.execute('''INSERT INTO price_history
            (product_id,url,name,seller,price,currency,stock,condition,source,observed)
            VALUES (?,?,?,?,?,?,?,?,?,?)''',
            (key[0], url.split('?')[0], offer.get('name'), offer.get('seller'), price,
             currency, offer.get('stock'), offer.get('condition'), source, timestamp))
    # Commit on reading, so a later blocked page or failed notification cannot lose history.
    db.commit()


def read(db, *, url=None, limit=100):
    where = ' WHERE product_id=?' if url else ''
    params = (product_identity(url), limit) if url else (limit,)
    cursor = db.execute('SELECT * FROM price_history' + where + ' ORDER BY observed DESC, id DESC LIMIT ?', params)
    names = [column[0] for column in cursor.description]
    return [dict(zip(names, row)) for row in cursor]
