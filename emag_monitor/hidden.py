"""Products hidden from the dashboard's Explore view. They are still scanned and recorded, but category alerts skip them."""
import json
from datetime import datetime, timezone
from pathlib import Path

from .configuration import file_lock, write_private_json

DEFAULT = '~/.local/state/emag-monitor/web/hidden.json'


def path(config):
    return Path(config['monitoring'].get('hidden_products_file') or DEFAULT).expanduser()


def read(config):
    try:
        data = json.loads(path(config).read_text())
    except FileNotFoundError:
        return {}
    products = data.get('products', {}) if isinstance(data, dict) else {}
    return products if isinstance(products, dict) else {}


def valid_id(product_id):
    return isinstance(product_id, str) and 0 < len(product_id) <= 300 and not any(ord(c) < 32 for c in product_id)


def change(config, product_id, hidden, name=None, now=None):
    """Hide or show one product; returns the hidden product ids."""
    if not valid_id(product_id) or not isinstance(hidden, bool):
        raise ValueError('A product id and hidden true/false are required.')
    target = path(config)
    with file_lock(target):
        products = read(config)
        if hidden:
            products[product_id] = {'hidden_at': (now or datetime.now(timezone.utc)).isoformat(),
                                    'name': (name or '')[:200] if isinstance(name, str) else ''}
        else:
            products.pop(product_id, None)
        write_private_json(target, {'products': products}, prefix='.hidden-')
    return sorted(products)
