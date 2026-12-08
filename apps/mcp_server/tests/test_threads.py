"""MCP calls run side by side (apps/mcp_server/threads.py): one slow tool
call must not hold up the others in the same worker."""

import asyncio
import threading

import httpx
import pytest
from django.contrib.auth import get_user_model

from apps.mcp_server import tools

from .conftest import _lifespan, oauth_token


@pytest.fixture
def alice(transactional_db):
    return get_user_model().objects.create_user("alice", email="alice@example.com")


def test_a_slow_tool_call_does_not_hold_up_the_others(alice, monkeypatch):
    token = oauth_token(alice)
    release = threading.Event()
    threads = {}
    real_run = tools._run

    def run(fn, args, kwargs):
        threads[fn.__name__] = threading.current_thread().name
        if fn.__name__ == "create_upload":
            # A stuck S3 call or database connect.
            assert release.wait(10)
        return real_run(fn, args, kwargs)

    monkeypatch.setattr(tools, "_run", run)
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }

    def body(i, name):
        return {"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": name, "arguments": {}}}

    async def scenario():
        from config.asgi import build, make_mcp_app

        mcp_app = make_mcp_app()
        async with _lifespan(mcp_app):
            transport = httpx.ASGITransport(app=build(mcp_app))
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as http:
                slow = asyncio.create_task(http.post("/mcp", json=body(1, "create_upload"), headers=headers))
                while "create_upload" not in threads:
                    await asyncio.sleep(0.01)
                # Before: this waited for create_upload on the one shared thread.
                fast = await asyncio.wait_for(http.post("/mcp", json=body(2, "list"), headers=headers), 5)
                release.set()
                return fast, await slow

    try:
        fast, slow = asyncio.run(scenario())
    finally:
        release.set()
    assert fast.status_code == 200 and "result" in fast.json()
    assert slow.status_code == 200 and "result" in slow.json()
    assert threads["list_projects"].startswith("mcp") and threads["list_projects"] != threads["create_upload"]
