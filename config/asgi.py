"""Django, plus the MCP server at /mcp.

/mcp and its OAuth protected-resource metadata go to the MCP app. Everything
else, including the OAuth server at /o, goes to Django. Run with:

    uvicorn config.asgi:application
"""

import os

from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django_app = get_asgi_application()

from mcp.server.transport_security import TransportSecuritySettings  # noqa: E402

from apps.mcp_server.tools import server  # noqa: E402

MCP_PATHS = ("/mcp", "/mcp/")
MCP_PREFIXES = ("/.well-known/oauth-protected-resource",)


def make_mcp_app():
    return server.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )


def build(mcp_app):
    async def application(scope, receive, send):
        if scope["type"] == "lifespan":
            await mcp_app(scope, receive, send)
            return
        path = scope.get("path", "")
        if scope["type"] == "http" and path == "/healthz":
            await _healthz(send)
            return
        if scope["type"] == "http" and (path in MCP_PATHS or path.startswith(MCP_PREFIXES)):
            await mcp_app(scope, receive, send)
            return
        await django_app(scope, receive, send)

    return application


async def _healthz(send):
    await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/plain")]})
    await send({"type": "http.response.body", "body": b"ok"})


application = build(make_mcp_app())
