"""Django, plus the MCP server at /mcp.

/mcp and its OAuth protected-resource metadata go to the MCP app. Everything
else, including the OAuth server at /o, goes to Django. Run with:

    uvicorn config.asgi:application
"""

import os

from asgiref.sync import SyncToAsync, ThreadSensitiveContext
from django.core.asgi import get_asgi_application
from django.db import connections

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django_app = get_asgi_application()

from mcp.server.transport_security import TransportSecuritySettings  # noqa: E402

from apps.mcp_server.tools import server  # noqa: E402
from observability import profiling  # noqa: E402

MCP_PATHS = ("/mcp", "/mcp/")
MCP_PREFIXES = ("/.well-known/oauth-protected-resource",)
# One inline file is capped at 5 MB. Base64 in a JSON tool call is larger than
# the file, and anything past this is refused before the process keeps it.
MCP_MAX_BODY = 8 * 1024 * 1024


def _is_mcp(path: str) -> bool:
    return path in MCP_PATHS or path.startswith(MCP_PREFIXES)


def _content_lengths(scope) -> list[bytes]:
    return [value for name, value in scope.get("headers", []) if name.lower() == b"content-length"]


async def _reject(send, status: int, body: bytes) -> None:
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"text/plain"),
                (b"content-length", str(len(body)).encode()),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


async def _collect_body(receive, limit: int):
    """Return (body, too_big, other). other is a non-body event consumed first."""
    chunks = []
    total = 0
    while True:
        message = await receive()
        if message["type"] != "http.request":
            if chunks:
                return b"".join(chunks), False, None
            return b"", False, message
        body = message.get("body", b"") or b""
        total += len(body)
        if total > limit:
            return b"", True, None
        chunks.append(body)
        if not message.get("more_body", False):
            return b"".join(chunks), False, None


def _replay(body: bytes, receive, first=None):
    pending = [first] if first is not None else []
    sent_body = first is not None

    async def inner():
        nonlocal sent_body
        if pending:
            return pending.pop(0)
        if not sent_body:
            sent_body = True
            return {"type": "http.request", "body": body, "more_body": False}
        return await receive()

    return inner


async def _guard_mcp(scope, receive, send, app) -> None:
    lengths = _content_lengths(scope)
    if len(lengths) > 1:
        await _reject(send, 400, b"bad request")
        return
    if lengths:
        try:
            declared = int(lengths[0])
        except ValueError:
            await _reject(send, 400, b"bad request")
            return
        if declared < 0 or declared > MCP_MAX_BODY:
            await _reject(send, 413, b"request is too large")
            return
    body, too_big, other = await _collect_body(receive, MCP_MAX_BODY)
    if too_big:
        await _reject(send, 413, b"request is too large")
        return
    if other is not None:
        await app(scope, _replay(b"", receive, other), send)
        return
    await app(scope, _replay(body, receive), send)


MCP_METHODS = frozenset({"POST", "GET", "DELETE"})


def mcp_endpoint(scope) -> str | None:
    """`POST /mcp`, the profile label for a request to the MCP endpoint
    (None for its metadata or unexpected HTTP methods)."""
    if scope.get("path") not in MCP_PATHS:
        return None
    method = scope.get("method", "")
    if method not in MCP_METHODS:
        return None
    return f"{method} /mcp"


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
        if scope["type"] == "http" and _is_mcp(path):
            # The MCP app bypasses Django, so ProfileMiddleware never labels
            # it: label the loop's samples as GlitchTip names the request.
            with profiling.loop_endpoint(mcp_endpoint(scope)):
                await _guard_mcp(scope, receive, send, mcp_app)
            return
        await _serve_django(scope, receive, send)

    return application


async def _serve_django(scope, receive, send):
    """Run Django's ASGI handler inside an outer ThreadSensitiveContext so
    abnormal exits (CancelledError, client disconnects or errors in
    send_response that bypass Django's response.close() / request_finished)
    still return any pooled DB connection on the request's worker thread
    before ThreadSensitiveContext shuts that thread down."""
    async with ThreadSensitiveContext() as ctx:
        try:
            await django_app(scope, receive, send)
        except BaseException:
            executor = SyncToAsync.context_to_thread_executor.get(ctx)
            if executor is not None:
                executor.submit(connections.close_all)
            raise


async def _healthz(send):
    await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/plain")]})
    await send({"type": "http.response.body", "body": b"ok"})


application = build(make_mcp_app())
