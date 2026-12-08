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


def test_mcp_worker_threads_close_db_connections_on_success_and_error(monkeypatch):
    """Both auth._verify and tools._call must return pooled connections before
    and after running, even when the lookup or tool raises."""
    from mcp.server.mcpserver.exceptions import ToolError

    from apps.mcp_server import auth

    events = []
    monkeypatch.setattr(auth, "close_old_connections", lambda: events.append("auth_close"))
    monkeypatch.setattr(auth, "_lookup", lambda token: events.append("lookup") or None)
    auth._verify("tok")
    assert events == ["auth_close", "lookup", "auth_close"]

    events.clear()

    def failing_lookup(token):
        events.append("lookup_err")
        raise RuntimeError("db boom")

    monkeypatch.setattr(auth, "_lookup", failing_lookup)
    with pytest.raises(RuntimeError):
        auth._verify("tok")
    assert events == ["auth_close", "lookup_err", "auth_close"]

    events.clear()
    monkeypatch.setattr(tools, "close_old_connections", lambda: events.append("tool_close"))
    monkeypatch.setattr(tools, "_run", lambda fn, args, kwargs: events.append("run") or {"ok": True})
    assert tools._call(lambda: None, (), {}) == {"ok": True}
    assert events == ["tool_close", "run", "tool_close"]

    for exc_cls in (ToolError, RuntimeError):
        events.clear()

        def failing_run(fn, args, kwargs, err=exc_cls):
            events.append("run_err")
            raise err("nope")

        monkeypatch.setattr(tools, "_run", failing_run)
        with pytest.raises(exc_cls):
            tools._call(lambda: None, (), {})
        assert events == ["tool_close", "run_err", "tool_close"]


def test_get_store_initializes_once_under_concurrent_cold_start(monkeypatch):
    from apps.pages import storage

    built = []
    barrier = threading.Barrier(4)

    def build():
        store = object()
        built.append(store)
        return store

    monkeypatch.setattr(storage, "_store", None)
    monkeypatch.setattr(storage, "_build_store", build)

    results = []

    def worker():
        barrier.wait(5)
        results.append(storage.get_store())

    workers = [threading.Thread(target=worker) for _ in range(4)]
    for w in workers:
        w.start()
    for w in workers:
        w.join(5)

    assert len(built) == 1
    assert len(results) == 4
    assert all(r is built[0] for r in results)
