"""Helpers compartidos de torcedor: config versionada, "hoy" en São Paulo, IP del cliente y rate limit."""

import datetime
import json
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.cache import caches

_config_cache = {'mtime': None, 'data': None}


def setting(name):
    return settings.TORCEDOR[name]


def load_config():
    """Lee torcedor/config/torcedor.json; se relee solo si cambió el archivo."""
    path = setting('CONFIG_FILE')
    mtime = path.stat().st_mtime
    if _config_cache['mtime'] != mtime:
        with open(path, encoding='utf-8') as f:
            _config_cache['data'] = json.load(f)
        _config_cache['mtime'] = mtime
    return _config_cache['data']


_legends_cache = {'mtime': None, 'data': None}


def load_legends():
    """Lee torcedor/config/legends.json (junto a torcedor.json); se relee solo si cambió."""
    path = setting('CONFIG_FILE').parent / 'legends.json'
    mtime = path.stat().st_mtime
    if _legends_cache['mtime'] != mtime:
        with open(path, encoding='utf-8') as f:
            _legends_cache['data'] = json.load(f)
        _legends_cache['mtime'] = mtime
    return _legends_cache['data']


def public_config():
    """La config tal como la ve la app: sin las claves internas que empiezan con '_'."""
    return {k: v for k, v in load_config().items() if not k.startswith('_')}


def clubs_by_slug():
    return {c['slug']: c for c in load_config()['clubs']}


def games_by_id():
    return {g['id']: g for g in load_config()['games']}


def today_sp():
    return datetime.datetime.now(ZoneInfo(setting('TIME_ZONE'))).date()


def cache():
    return caches['torcedor']


def client_ip(request):
    """IP real detrás de Cloudflare + nginx: CF-Connecting-IP, después X-Forwarded-For, después REMOTE_ADDR."""
    ip = request.META.get('HTTP_CF_CONNECTING_IP')
    if not ip:
        xff = request.META.get('HTTP_X_FORWARDED_FOR', '')
        ip = xff.split(',')[0].strip() if xff else ''
    return ip or request.META.get('REMOTE_ADDR', '') or 'unknown'


def rate_limited(key, limit, window):
    """Ventana fija: True si `key` ya superó `limit` pedidos en esta ventana de `window` segundos."""
    c = cache()
    bucket = f'rl:{key}:{int(datetime.datetime.now().timestamp()) // window}'
    if c.add(bucket, 1, timeout=window):
        return False
    try:
        count = c.incr(bucket)
    except ValueError:  # expiró entre add e incr
        c.set(bucket, 1, timeout=window)
        return False
    return count > limit
