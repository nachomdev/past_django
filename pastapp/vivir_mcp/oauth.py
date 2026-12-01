"""Servidor de autorización OAuth 2.1 para el MCP de Vivir (lo que pide claude.ai para un
custom connector): registro dinámico de clientes, código con PKCE, tokens de acceso y de
refresco rotativos, revocación.

El paso de login/consentimiento lo hace Django: authorize() redirige a la vista
vivir_mcp_authorize (pastapp/views.py) con el pedido firmado; si el usuario acepta, esa
vista crea el código (McpAuthCode) y vuelve al redirect_uri del cliente.

Códigos y tokens se guardan hasheados (sha256).
"""
import secrets
import uuid
from datetime import timedelta

from asgiref.sync import sync_to_async
from django.utils import timezone

from mcp.server.auth.provider import AccessToken, AuthorizationCode, AuthorizationParams, AuthorizeError, RefreshToken, TokenError
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

from ..models import McpAuthCode, McpClient, McpToken
from .common import SCOPE, base_url, log_event, resource_url, sign_authorize_request, token_hash

ACCESS_TTL = 60 * 60                  # 1 hora
REFRESH_TTL = 90 * 24 * 60 * 60       # 90 días (rota en cada uso)


def _epoch(dt):
    return int(dt.timestamp()) if dt else None


class VivirAccessToken(AccessToken):
    """AccessToken del SDK + el id del usuario de Django dueño del token."""
    user_id: int


class VivirAuthCode(AuthorizationCode):
    user_id: int


class VivirRefreshToken(RefreshToken):
    user_id: int
    grant: str


class VivirOAuthProvider:
    """Implementa OAuthAuthorizationServerProvider (mcp.server.auth.provider) sobre la base de Django."""

    # ---------- clientes ----------
    async def get_client(self, client_id):
        return await sync_to_async(self._get_client)(client_id)

    def _get_client(self, client_id):
        row = McpClient.objects.filter(client_id=client_id).first()
        return OAuthClientInformationFull.model_validate(row.info) if row else None

    async def register_client(self, client_info: OAuthClientInformationFull):
        await sync_to_async(self._register_client)(client_info)

    def _register_client(self, client_info):
        McpClient.objects.update_or_create(
            client_id=client_info.client_id,
            defaults={'name': (client_info.client_name or '')[:200], 'info': client_info.model_dump(mode='json', exclude_none=True)},
        )
        log_event('register', client_id=client_info.client_id,
                  detail=f'{client_info.client_name or "sin nombre"} · {", ".join(str(u) for u in client_info.redirect_uris or [])}')

    # ---------- autorización ----------
    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        resource = params.resource or resource_url()
        if resource.rstrip('/') != resource_url():
            raise AuthorizeError('invalid_target', f'Este servidor solo emite tokens para {resource_url()}')
        payload = {
            'client_id': client.client_id,
            'client_name': client.client_name or '',
            'redirect_uri': str(params.redirect_uri),
            'explicit': params.redirect_uri_provided_explicitly,
            'code_challenge': params.code_challenge,
            'state': params.state,
            'scopes': sorted(set(params.scopes or []) | {SCOPE}),  # siempre incluye 'vivir'
            'resource': resource,
        }
        await sync_to_async(log_event)('authorize', client_id=client.client_id, detail=client.client_name or '')
        req = sign_authorize_request(payload)
        return f'{base_url()}/vivir/mcp/autorizar?req={req}'

    async def load_authorization_code(self, client, authorization_code):
        return await sync_to_async(self._load_code)(client.client_id, authorization_code)

    def _load_code(self, client_id, code):
        row = McpAuthCode.objects.filter(code_hash=token_hash(code), client_id=client_id).first()
        if not row:
            return None
        return VivirAuthCode(
            code=code, scopes=row.scopes, expires_at=row.expires_at.timestamp(), client_id=row.client_id,
            code_challenge=row.code_challenge, redirect_uri=row.redirect_uri,
            redirect_uri_provided_explicitly=row.redirect_uri_provided_explicitly,
            resource=row.resource or None, subject=str(row.user_id), user_id=row.user_id,
        )

    async def exchange_authorization_code(self, client, authorization_code: VivirAuthCode) -> OAuthToken:
        return await sync_to_async(self._exchange_code)(client, authorization_code)

    def _exchange_code(self, client, code):
        deleted, _ = McpAuthCode.objects.filter(code_hash=token_hash(code.code)).delete()  # un solo uso
        if not deleted:
            raise TokenError('invalid_grant', 'El código ya se usó')
        token = self._issue(client.client_id, code.user_id, code.scopes, code.resource)
        log_event('token', user_id=code.user_id, client_id=client.client_id)
        return token

    def _issue(self, client_id, user_id, scopes, resource, grant=None):
        grant = grant or uuid.uuid4().hex
        access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(40)
        now = timezone.now()
        common = {'grant': grant, 'client_id': client_id, 'user_id': user_id, 'scopes': scopes, 'resource': resource or ''}
        McpToken.objects.create(token_hash=token_hash(access), kind='access', expires_at=now + timedelta(seconds=ACCESS_TTL), **common)
        McpToken.objects.create(token_hash=token_hash(refresh), kind='refresh', expires_at=now + timedelta(seconds=REFRESH_TTL), **common)
        McpToken.objects.filter(expires_at__lt=now).delete()  # limpieza de vencidos
        return OAuthToken(access_token=access, token_type='Bearer', expires_in=ACCESS_TTL,
                          scope=' '.join(scopes), refresh_token=refresh)

    # ---------- refresco ----------
    async def load_refresh_token(self, client, refresh_token):
        return await sync_to_async(self._load_refresh)(client.client_id, refresh_token)

    def _load_refresh(self, client_id, value):
        row = McpToken.objects.filter(token_hash=token_hash(value), kind='refresh', client_id=client_id).first()
        if not row:
            return None
        return VivirRefreshToken(token=value, client_id=row.client_id, scopes=row.scopes, expires_at=_epoch(row.expires_at),
                                 resource=row.resource or None, subject=str(row.user_id), user_id=row.user_id, grant=row.grant)

    async def exchange_refresh_token(self, client, refresh_token: VivirRefreshToken, scopes) -> OAuthToken:
        return await sync_to_async(self._exchange_refresh)(client, refresh_token, scopes)

    def _exchange_refresh(self, client, refresh, scopes):
        # Rotación: se borran el refresh usado y los access de ese mismo grant.
        deleted, _ = McpToken.objects.filter(token_hash=token_hash(refresh.token), kind='refresh').delete()
        if not deleted:
            raise TokenError('invalid_grant', 'El token de refresco ya se usó')
        McpToken.objects.filter(grant=refresh.grant, kind='access').delete()
        token = self._issue(client.client_id, refresh.user_id, scopes, refresh.resource, grant=refresh.grant)
        log_event('refresh', user_id=refresh.user_id, client_id=client.client_id)
        return token

    # ---------- acceso ----------
    async def load_access_token(self, token):
        return await sync_to_async(self._load_access)(token)

    def _load_access(self, value):
        row = McpToken.objects.filter(token_hash=token_hash(value), kind='access').first()
        if not row or (row.expires_at and row.expires_at < timezone.now()):
            return None
        return VivirAccessToken(token=value, client_id=row.client_id, scopes=row.scopes, expires_at=_epoch(row.expires_at),
                                resource=row.resource or None, subject=str(row.user_id), user_id=row.user_id)

    async def revoke_token(self, token):
        await sync_to_async(self._revoke)(token)

    def _revoke(self, token):
        row = McpToken.objects.filter(token_hash=token_hash(token.token)).first()
        if row:
            McpToken.objects.filter(grant=row.grant).delete()  # access y refresh juntos
            log_event('revoke', user_id=row.user_id, client_id=row.client_id)

    async def exchange_identity_assertion(self, client, params):
        raise TokenError('unsupported_grant_type', 'No soportado')

