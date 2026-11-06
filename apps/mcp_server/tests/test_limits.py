"""The MCP request body is capped before the process keeps it."""

import asyncio

from apps.mcp_server.tests.conftest import _request
from config.asgi import _collect_body


def test_mcp_rejects_an_oversized_body(monkeypatch):
    monkeypatch.setattr("config.asgi.MCP_MAX_BODY", 64)
    response = asyncio.run(
        _request(
            "POST",
            "/mcp",
            content=b"x" * 80,
            headers={"content-type": "application/json"},
        )
    )
    assert response.status_code == 413


def test_mcp_counts_a_chunked_body():
    async def receive():
        step = receive.step
        receive.step += 1
        if step == 0:
            return {"type": "http.request", "body": b"x" * 40, "more_body": True}
        if step == 1:
            return {"type": "http.request", "body": b"y" * 40, "more_body": False}
        return {"type": "http.disconnect"}

    receive.step = 0
    _body, too_big, _other = asyncio.run(_collect_body(receive, 64))
    assert too_big is True
