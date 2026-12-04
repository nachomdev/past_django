"""Servidor MCP de Vivir (SDK oficial `mcp`; en mcp 2.x FastMCP se llama MCPServer).

Transporte Streamable HTTP en /mcp, protegido con OAuth (oauth.py). build_app() devuelve
la app ASGI (Starlette) con /mcp y los endpoints OAuth (/authorize, /token, /register,
/revoke y los /.well-known/...); past_django/asgi.py la combina con Django.

Cada llamada a una tool queda en McpAccessLog (usuario, cliente, tool, argumentos,
resultado, IP, duración); los pedidos rechazados (401/403/421) también.
"""
import logging
import time
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from asgiref.sync import sync_to_async
from django.conf import settings
from django.contrib.auth.models import User
from pydantic import BaseModel, Field

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations

from . import services
from .common import SCOPE, base_url, client_ip, log_event, request_meta, resource_url
from .oauth import VivirOAuthProvider

logger = logging.getLogger('pastapp.mcp')

INSTRUCTIONS = """Vivir es la app personal de entrenamiento, comidas y peso del usuario.
- Las fechas van como AAAA-MM-DD (también 'hoy' o 'ayer'); sin fecha = hoy en la hora local del usuario.
- Antes de anotar, si hace falta contexto, consultá el día con get_day.
- kcal de ejercicio: se estiman con MET y el peso corporal, salvo que el usuario dé las de la máquina (parámetro kcal).
- kcal de comida: por porción; si la comida ya es conocida y no se indican, se usan las guardadas.
- Para corregir una comida ya anotada usá update_meal con su id (sale de get_day o get_range); no la anotes de nuevo.
- get_range sirve para resúmenes semanales o mensuales (hasta 93 días)."""

Fecha = Annotated[str | None, Field(description="Fecha AAAA-MM-DD, 'hoy' o 'ayer'. Vacío = hoy.")]


class Serie(BaseModel):
    reps: int | None = Field(None, ge=0, le=500, description='Repeticiones de la serie')
    kg: float | None = Field(None, ge=0, le=1000, description='Peso usado en la serie, en kg')


def _access_token(ctx: Context):
    request = getattr(ctx.request_context, 'request', None)
    user = request.scope.get('user') if request is not None else None
    return getattr(user, 'access_token', None) or get_access_token()


def _run(user_id, fn, kwargs):
    user = User.objects.filter(id=user_id, is_active=True).first()
    if user is None:
        raise services.VivirError('El usuario de este token ya no existe o está desactivado.')
    return fn(user, **kwargs)


async def _call(ctx: Context, tool: str, fn, **kwargs) -> dict[str, Any]:
    """Corre una función de services como el dueño del token y registra el acceso."""
    token = _access_token(ctx)
    if token is None or not getattr(token, 'user_id', None):
        raise ToolError('Sin autenticación')
    request = getattr(ctx.request_context, 'request', None)
    headers = request.headers if request is not None else {}
    ip = client_ip(headers, request.client.host if request is not None and request.client else None)
    started = time.monotonic()
    ok, detail = True, ''
    try:
        return await sync_to_async(_run)(token.user_id, fn, kwargs)
    except services.VivirError as e:
        ok, detail = False, str(e)
        raise ToolError(str(e)) from None
    except Exception as e:  # noqa: BLE001 - se registra y se devuelve un error genérico
        ok, detail = False, f'{type(e).__name__}: {e}'
        logger.exception('mcp tool %s falló', tool)
        raise ToolError('Error interno al procesar el pedido.') from None
    finally:
        await sync_to_async(log_event)(
            'tool', user_id=token.user_id, client_id=token.client_id, tool=tool,
            arguments={k: v for k, v in kwargs.items() if v is not None}, ok=ok, detail=detail, ip=ip,
            user_agent=(headers.get('user-agent') or '')[:255], duration_ms=round((time.monotonic() - started) * 1000),
        )


def create_server() -> MCPServer:
    base = base_url()
    server = MCPServer(
        name='vivir',
        title='Vivir',
        description='Entrenamiento, comidas y peso corporal, día a día.',
        instructions=INSTRUCTIONS,
        website_url=f'{base}/vivir',
        version='1.0',
        auth_server_provider=VivirOAuthProvider(),
        auth=AuthSettings(
            issuer_url=base,
            resource_server_url=resource_url(),
            validate_token_resource=True,
            required_scopes=[SCOPE],
            client_registration_options=ClientRegistrationOptions(enabled=True, default_scopes=[SCOPE]),
            revocation_options=RevocationOptions(enabled=True),
        ),
    )

    @server.tool(annotations=ToolAnnotations(title='Anotar entrenamiento', read_only_hint=False, destructive_hint=False, idempotent_hint=False))
    async def log_workout(
        ctx: Context,
        ejercicio: Annotated[str, Field(description='Nombre del ejercicio, p. ej. "Bici", "Bíceps", "Caminata rápida", "Correr". Si ya está anotado ese día, se actualiza.')],
        minutos: Annotated[float | None, Field(ge=0, le=600, description='Duración en minutos. En fuerza se puede omitir: sale de las repeticiones.')] = None,
        series: Annotated[list[Serie] | None, Field(description='Series de fuerza, cada una con reps y kg, p. ej. [{"reps": 12, "kg": 20}, {"reps": 10, "kg": 22}].')] = None,
        km: Annotated[float | None, Field(ge=0, le=500, description='Distancia en km (cardio).')] = None,
        pasos: Annotated[int | None, Field(ge=0, le=200000, description='Pasos (caminatas).')] = None,
        rpm: Annotated[int | None, Field(ge=0, le=300, description='Cadencia en rpm (bici).')] = None,
        kcal: Annotated[int | None, Field(ge=0, le=5000, description='Calorías que marcó la máquina o el reloj. Si se omite, se estiman.')] = None,
        met: Annotated[float | None, Field(ge=1, le=20, description='Esfuerzo en MET, solo para ejercicios nuevos (suave 2,5 · moderado 3,5 · intenso 5 · muy intenso 8).')] = None,
        notas: Annotated[str | None, Field(max_length=255, description='Nota opcional.')] = None,
        completada: Annotated[bool, Field(description='Marcar la sesión del día como completada.')] = True,
        fecha: Fecha = None,
    ) -> dict[str, Any]:
        """Anota un ejercicio hecho: fuerza (series con reps y kg), cardio (minutos, km, pasos o rpm) u otro (minutos).
        Un día sin nada anotado queda solo con lo que se informa (no con la rutina sugerida)."""
        return await _call(ctx, 'log_workout', services.log_workout, name=ejercicio, date=fecha, minutes=minutos,
                           sets=[s.model_dump() for s in series] if series else None, km=km, steps=pasos, rpm=rpm,
                           kcal=kcal, met=met, notes=notas, done=completada)

    @server.tool(annotations=ToolAnnotations(title='Anotar comida', read_only_hint=False, destructive_hint=False, idempotent_hint=False))
    async def log_meal(
        ctx: Context,
        descripcion: Annotated[str, Field(min_length=1, max_length=200, description='Qué se comió, p. ej. "Milanesa de pollo" o "Empanada".')],
        kcal: Annotated[int | None, Field(ge=0, le=10000, description='Calorías por porción. Si se omite y la comida es conocida, se usan las guardadas.')] = None,
        proteina: Annotated[bool | None, Field(description='Si la comida aporta proteína (carne, huevo, lácteos, legumbres).')] = None,
        tipo: Annotated[Literal['desayuno', 'almuerzo', 'merienda', 'cena', 'snack'] | None, Field(description='Comida del día; snack = colación. Vacío = según la hora.')] = None,
        porciones: Annotated[float, Field(ge=0.25, le=20, description='Cantidad de porciones (las kcal se multiplican).')] = 1,
        fecha: Fecha = None,
    ) -> dict[str, Any]:
        """Registra una comida con sus calorías y si tiene proteína. Las comidas nuevas quedan en la lista del usuario."""
        return await _call(ctx, 'log_meal', services.log_meal, description=descripcion, kcal=kcal, protein=proteina,
                           meal_type=tipo, portions=porciones, date=fecha)

    @server.tool(annotations=ToolAnnotations(title='Corregir comida', read_only_hint=False, destructive_hint=True, idempotent_hint=True))
    async def update_meal(
        ctx: Context,
        id: Annotated[int, Field(ge=1, description='Id de la comida, como lo devuelven get_day o get_range.')],
        descripcion: Annotated[str | None, Field(min_length=1, max_length=200, description='Qué se comió (componentes), p. ej. "Milanesa con puré".')] = None,
        kcal: Annotated[int | None, Field(ge=0, le=10000, description='Calorías por porción nuevas.')] = None,
        proteina: Annotated[bool | None, Field(description='Si la comida aporta proteína.')] = None,
        tipo: Annotated[Literal['desayuno', 'almuerzo', 'merienda', 'cena', 'snack'] | None, Field(description='Comida del día.')] = None,
        porciones: Annotated[float | None, Field(ge=0.25, le=20, description='Cantidad de porciones. Sin kcal nuevas, el total se recalcula con las kcal por porción que tenía.')] = None,
        fecha: Annotated[str | None, Field(description="Mover a otra fecha: AAAA-MM-DD, 'hoy' o 'ayer'.")] = None,
    ) -> dict[str, Any]:
        """Corrige una comida ya anotada: descripción, kcal por porción, proteína, porciones, tipo o fecha.
        Solo cambia lo que se indica. Devuelve cómo estaba y cómo quedó."""
        return await _call(ctx, 'update_meal', services.update_meal, meal_id=id, description=descripcion, kcal=kcal,
                           protein=proteina, meal_type=tipo, portions=porciones, date=fecha)

    @server.tool(annotations=ToolAnnotations(title='Anotar peso', read_only_hint=False, destructive_hint=False, idempotent_hint=True))
    async def log_weight(
        ctx: Context,
        peso_kg: Annotated[float, Field(ge=25, le=400, description='Peso corporal en kg.')],
        fecha: Fecha = None,
        notas: Annotated[str | None, Field(max_length=255, description='Nota opcional (p. ej. "en ayunas").')] = None,
    ) -> dict[str, Any]:
        """Registra el peso corporal de un día (si ya había uno ese día, lo reemplaza). Devuelve la variación."""
        return await _call(ctx, 'log_weight', services.log_weight, weight_kg=peso_kg, date=fecha, notes=notas)

    @server.tool(annotations=ToolAnnotations(title='Ver un día', read_only_hint=True, open_world_hint=False))
    async def get_day(ctx: Context, fecha: Fecha = None) -> dict[str, Any]:
        """Todo un día: rutina e ítems de entrenamiento (con kcal), agua, comidas, peso vigente y balance calórico."""
        return await _call(ctx, 'get_day', services.get_day, date=fecha)

    @server.tool(annotations=ToolAnnotations(title='Ver un período', read_only_hint=True, open_world_hint=False))
    async def get_range(
        ctx: Context,
        desde: Annotated[str, Field(description='Fecha inicial AAAA-MM-DD.')],
        hasta: Annotated[str, Field(description='Fecha final AAAA-MM-DD (incluida). Hasta 93 días.')],
    ) -> dict[str, Any]:
        """Resumen por día de un período (entrenamientos, comidas, agua, peso, balance) y totales."""
        return await _call(ctx, 'get_range', services.get_range, start=desde, end=hasta)

    return server


def _transport_security():
    hosts = {h for h in settings.ALLOWED_HOSTS if h and h != '*'}
    base = urlsplit(base_url())
    hosts.add(base.netloc)
    allowed_hosts = sorted({h for h in hosts} | {f'{h.split(":")[0]}:*' for h in hosts})
    origins = {f'{base.scheme}://{base.netloc}', 'https://claude.ai', 'https://claude.com'}
    return TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=allowed_hosts,
                                     allowed_origins=sorted(origins))


class AccessLogMiddleware:
    """Registra los pedidos rechazados (sin token, token inválido, host u origen no permitidos)."""

    REJECTED = {401: 'sin token o token inválido', 403: 'permisos insuficientes', 421: 'host no permitido'}

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        status = {}
        headers = {k.decode('latin-1').lower(): v.decode('latin-1') for k, v in scope.get('headers', [])}
        meta = {'ip': client_ip(headers, (scope.get('client') or [None])[0]), 'user_agent': headers.get('user-agent', '')[:255]}

        async def send_wrapper(message):
            if message['type'] == 'http.response.start':
                status['code'] = message['status']
            await send(message)

        ctx_token = request_meta.set(meta)
        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            request_meta.reset(ctx_token)
        code = status.get('code')
        logger.info('mcp %s %s -> %s', scope.get('method'), scope.get('path'), code)
        if code in self.REJECTED or (code == 400 and scope.get('path') == '/mcp'):
            reason = self.REJECTED.get(code, 'pedido inválido')
            if code == 401 and 'authorization' not in headers:
                reason = 'sin token (descubrimiento OAuth)'
            await sync_to_async(log_event)(
                'rejected', ok=False, detail=f"{scope.get('method')} {scope.get('path')} → {code}: {reason}", **meta,
            )


def build_app():
    """App ASGI del MCP: /mcp (Streamable HTTP, sin estado) + endpoints OAuth."""
    server = create_server()
    app = server.streamable_http_app(
        streamable_http_path='/mcp',
        stateless_http=True,
        json_response=True,
        transport_security=_transport_security(),
    )
    app.add_middleware(AccessLogMiddleware)
    return app
