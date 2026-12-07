"""Shared watch configuration with private, atomic PWA category overrides."""
import copy
import fcntl
import hashlib
import json
import math
import os
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit


class CategoryError(ValueError):
    pass


class CategoryConflict(CategoryError):
    pass


def override_path(config):
    value = config['monitoring'].get('category_overrides_file')
    return Path(value).expanduser() if value else None


def read_overrides(path):
    try:
        value = json.loads(path.read_text()) if path else {}
    except FileNotFoundError:
        value = {}
    if not isinstance(value, dict) or not isinstance(value.get('watches', {}), dict):
        raise ValueError('Invalid category settings')
    return value.get('watches', {})


def merge(config, overrides):
    result = copy.deepcopy(config)
    watches = {w['id']: w for w in result['watches']}
    for ident, watch in overrides.items():
        if watch is None:
            watches.pop(ident, None)
        else:
            watches[ident] = copy.deepcopy(watch)
    result['watches'] = list(watches.values())
    return result


def load_config(path):
    config = json.loads(Path(path).read_text())
    return merge(config, read_overrides(override_path(config)))


def category_url(raw):
    if not isinstance(raw, str) or len(raw) > 2048 or any(ord(c) < 33 for c in raw.strip()):
        raise CategoryError('Enter an eMAG category link ending in /c.')
    parsed = urlsplit(raw.strip())
    try:
        valid_port = parsed.port in (None, 443)
    except ValueError:
        valid_port = False
    if (parsed.scheme != 'https' or parsed.hostname not in ('emag.ro', 'www.emag.ro')
            or parsed.username is not None or parsed.password is not None or not valid_port
            or not parsed.path.rstrip('/').endswith('/c') or '\\' in raw):
        raise CategoryError('Use an HTTPS eMAG category link ending in /c, not a product or search link.')
    # eMAG category filters live in the path. Do not retain tracking parameters.
    return urlunsplit(('https', 'www.emag.ro', parsed.path.rstrip('/'), '', ''))


def text(value, name, limit=100):
    if not isinstance(value, str) or len(value.strip()) > limit or any(ord(c) < 32 for c in value):
        raise CategoryError(f'{name} must be text up to {limit} characters.')
    return value.strip()


def flag(value, name):
    if not isinstance(value, bool):
        raise CategoryError(f'{name} must be on or off.')
    return value


def public_category(watch):
    filters = watch.get('filters', {})
    return {'id': watch['id'], 'label': watch['label'], 'enabled': watch['enabled'],
            'category_urls': watch['category_urls'], 'max_price_ron': watch.get('max_price_ron'),
            'product_type': filters.get('product_type', ''), 'brand': filters.get('brand', ''),
            'model': filters.get('model', ''), 'minimum_installed_ram_gb': filters.get('minimum_installed_ram_gb'),
            'exclude_accessories': filters.get('exclude_accessories', False),
            'allow_barebones': filters.get('allow_barebones', False), 'foldable': filters.get('foldable', False)}


def snapshot(config):
    categories = [public_category(w) for w in config['watches'] if w.get('category_urls')]
    # Includes hidden rules so concurrent changes cannot silently overwrite them.
    revision = hashlib.sha256(json.dumps([config['watches'], config['defaults']], sort_keys=True).encode()).hexdigest()
    return {'categories': categories, 'revision': revision,
            'default_budget': config['defaults'].get('max_price_ron'), 'schedule': config['monitoring'].get('schedule')}


def edited_watch(existing, changes):
    allowed = {'label', 'enabled', 'category_urls', 'max_price_ron', 'product_type', 'brand', 'model',
               'minimum_installed_ram_gb', 'exclude_accessories', 'allow_barebones', 'foldable'}
    if changes.keys() - allowed:
        raise CategoryError('Unsupported category setting.')
    watch = copy.deepcopy(existing)
    filters = watch.setdefault('filters', {})
    if 'label' in changes:
        watch['label'] = text(changes['label'], 'Name')
        if not watch['label']:
            raise CategoryError('Give this category a name.')
        watch['summary_label'] = watch['label']
    if 'enabled' in changes:
        watch['enabled'] = flag(changes['enabled'], 'Monitoring')
    if 'category_urls' in changes:
        urls = changes['category_urls']
        if not isinstance(urls, list) or not 1 <= len(urls) <= 5:
            raise CategoryError('Provide between one and five category links.')
        watch['category_urls'] = list(dict.fromkeys(category_url(url) for url in urls))
    if 'max_price_ron' in changes:
        price = changes['max_price_ron']
        if price is not None and (isinstance(price, bool) or not isinstance(price, (int, float))
                                  or not math.isfinite(price) or not 0 < price <= 10_000_000):
            raise CategoryError('Budget must be a positive amount in RON, or empty for the default.')
        watch['max_price_ron'] = price
    if 'product_type' in changes:
        kind = changes['product_type']
        if kind not in ('', 'computer', 'vacuum_cleaner', 'smartphone'):
            raise CategoryError('Choose a supported product type.')
        if kind:
            filters['product_type'] = kind
        else:
            filters.pop('product_type', None)
    for name in ('brand', 'model'):
        if name in changes:
            value = text(changes[name], name.capitalize())
            if value:
                filters[name] = value
            else:
                filters.pop(name, None)
    if 'minimum_installed_ram_gb' in changes:
        ram = changes['minimum_installed_ram_gb']
        if ram is not None and (type(ram) is not int or not 1 <= ram <= 4096):
            raise CategoryError('Minimum RAM must be a whole number between 1 and 4096 GB, or empty.')
        if ram is not None:
            filters['minimum_installed_ram_gb'] = ram
        else:
            filters.pop('minimum_installed_ram_gb', None)
    for name in ('exclude_accessories', 'allow_barebones', 'foldable'):
        if name in changes:
            filters[name] = flag(changes[name], name.replace('_', ' '))
    if filters.get('minimum_installed_ram_gb') and filters.get('product_type') != 'computer':
        raise CategoryError('Minimum RAM is supported for mini PCs. Choose Mini PC or clear minimum RAM.')
    if filters.get('foldable') and filters.get('product_type') != 'smartphone':
        raise CategoryError('Foldable matching requires the Smartphone product type.')
    if not watch.get('label') or not watch.get('category_urls'):
        raise CategoryError('A category needs a name and at least one eMAG category link.')
    return watch


def write_private_json(path, payload, *, prefix):
    """Atomic, durable, mode-0600 replacement of a private JSON file."""
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, prefix=prefix, delete=False) as stream:
            temporary = stream.name
            json.dump(payload, stream, ensure_ascii=False, allow_nan=False, indent=2)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        temporary = None
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if temporary:
            os.unlink(temporary)


@contextmanager
def file_lock(path):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(str(path) + '.lock', 'a') as lock:
        os.chmod(lock.name, 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


class CategoryStore:
    def __init__(self, config_path):
        self.config_path = Path(config_path)

    def read(self):
        return snapshot(load_config(self.config_path))

    def locked(self, path):
        return file_lock(path)

    def change(self, ident, changes, revision, *, delete=False):
        base = json.loads(self.config_path.read_text())
        path = override_path(base)
        if path is None:
            raise CategoryError('Category editing is not configured.')
        with self.locked(path):
            overrides = read_overrides(path)
            config = merge(base, overrides)
            if not isinstance(revision, str) or revision != snapshot(config)['revision']:
                raise CategoryConflict('Categories changed on another device. Refresh categories and try again.')
            if ident is None:
                if len(snapshot(config)['categories']) >= 50:
                    raise CategoryError('Keep at most 50 monitored categories.')
                ident = 'category-' + uuid.uuid4().hex[:16]
                existing = {'id': ident, 'enabled': True, 'priority': 'normal', 'filters': {},
                            'max_price_ron': None, 'max_category_pages': 10, 'max_product_details': 100,
                            'detail_refresh_seconds': 21600, 'unreadable_retry_seconds': 21600,
                            'request_delay_seconds': 5}
            else:
                existing = next((w for w in config['watches'] if w['id'] == ident and w.get('category_urls')), None)
                if existing is None:
                    raise CategoryError('This category no longer exists. Refresh categories.')
            overrides[ident] = None if delete else edited_watch(existing, changes)
            write_private_json(path, {'watches': overrides}, prefix='.categories-')
            return snapshot(merge(base, overrides))
