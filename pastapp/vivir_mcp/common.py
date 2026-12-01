"""Piezas del MCP de Vivir que no dependen del SDK de MCP: las usan tanto el servidor
(oauth.py, server.py) como la vista de consentimiento de Django."""
import contextvars
import hashlib
import logging

from django.conf import settings
from django.core import signing

from ..models import McpAccessLog

logger = logging.getLogger('pastapp.mcp')

SCOPE = 'vivir'
AUTHORIZE_SIGNING_SALT = 'pastapp.vivir_mcp.authorize'
AUTHORIZE_MAX_AGE = 15 * 60  # el pedido firmado de /authorize vale 15 minutos
CODE_TTL = 5 * 60            # código de autorización

# IP y user agent del pedido HTTP en curso (los pone AccessLogMiddleware), para que el log de
# los eventos OAuth (registro, autorización, tokens) tenga de dónde vino el pedido.
request_meta = contextvars.ContextVar('vivir_mcp_request_meta', default=None)


def token_hash(value):
    return hashlib.sha256(value.encode()).hexdigest()


def base_url():
    return settings.MCP_BASE_URL.rstrip('/')


def resource_url():
    return f'{base_url()}/mcp'


def sign_authorize_request(payload):
    return signing.dumps(payload, salt=AUTHORIZE_SIGNING_SALT, compress=True)


def load_authorize_request(req):
    """Pedido de autorización firmado; None si es inválido o venció."""
    try:
        return signing.loads(req or '', salt=AUTHORIZE_SIGNING_SALT, max_age=AUTHORIZE_MAX_AGE)
    except signing.BadSignature:
        return None


def client_ip(headers, fallback=None):
    """IP del cliente: primera de X-Forwarded-For (detrás de nginx) o la del socket."""
    fwd = (headers.get('x-forwarded-for') or '').split(',')[0].strip()
    return fwd or fallback or None


def log_event(event, *, user=None, user_id=None, client_id='', ok=True, detail='', **extra):
    """Guarda un acceso en McpAccessLog y lo manda al logger 'pastapp.mcp'."""
    for key, value in (request_meta.get() or {}).items():
        if not extra.get(key):
            extra[key] = value
    entry = McpAccessLog.objects.create(event=event, user=user, user_id=user_id if user is None else user.id,
                                        client_id=client_id or '', ok=ok, detail=str(detail or '')[:2000], **extra)
    logger.log(logging.INFO if ok else logging.WARNING, 'mcp %s user=%s client=%s tool=%s ok=%s ip=%s %s',
               event, entry.user_id or '-', client_id or '-', extra.get('tool', '-'), ok, extra.get('ip') or '-', detail or '')
    return entry
