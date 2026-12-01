"""
ASGI config for past_django project.

Sirve Django y el servidor MCP de Vivir en el mismo origen:
- /mcp y los endpoints OAuth (/authorize, /token, /register, /revoke, /.well-known/oauth-*)
  van a la app MCP (pastapp/vivir_mcp/server.py);
- todo lo demás, a Django (con DEBUG también /static/, como hacía runserver).

Correr con: uvicorn past_django.asgi:application --host 0.0.0.0 --port 8443
"""

import os

from django.core.asgi import get_asgi_application

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'past_django.settings')

django_app = get_asgi_application()  # configura Django antes de importar el MCP (usa modelos)

from django.conf import settings  # noqa: E402
from django.contrib.staticfiles.handlers import ASGIStaticFilesHandler  # noqa: E402

from pastapp.vivir_mcp.server import build_app  # noqa: E402

if settings.DEBUG:
    # Como runserver: con DEBUG, /static/ sale de las carpetas de la app.
    django_app = ASGIStaticFilesHandler(django_app)

mcp_app = build_app()

MCP_PATHS = {'/mcp', '/mcp/', '/authorize', '/token', '/register', '/revoke'}
MCP_PREFIXES = ('/.well-known/oauth-',)


def is_mcp_path(path):
    return path in MCP_PATHS or path.startswith(MCP_PREFIXES)


async def application(scope, receive, send):
    if scope['type'] == 'lifespan':
        return await mcp_app(scope, receive, send)  # arranca el session manager del MCP
    if scope['type'] == 'http' and is_mcp_path(scope.get('path', '')):
        return await mcp_app(scope, receive, send)
    return await django_app(scope, receive, send)
