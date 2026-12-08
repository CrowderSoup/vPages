"""Scanner noise kept out of GlitchTip's transactions, and profile samples
labelled by endpoint (observability/profiling.py). Nothing leaves the
process: the SDK has an in-memory transport and pyroscope is a stand-in."""

import sys
import types
from contextlib import contextmanager

import pytest
from django.http import HttpResponse
from django.urls import path

import observability
from observability import profiling

labels = []


def labelled(request, pk):
    labels.append(list(_tags.items()))
    return HttpResponse("ok")


urlpatterns = [path("things/<int:pk>/", labelled)]

_tags: dict[str, str] = {}
_tag_calls: list[tuple[str, str, str]] = []


@pytest.fixture
def fake_pyroscope(monkeypatch):
    """pyroscope's thread tags, kept as a per-key map like the real agent."""

    @contextmanager
    def tag_wrapper(tags):
        for k, v in tags.items():
            add_thread_tag(k, v)
        try:
            yield
        finally:
            for k, v in tags.items():
                remove_thread_tag(k, v)

    def add_thread_tag(key, value):
        _tag_calls.append(("add", key, value))
        _tags[key] = value

    def remove_thread_tag(key, value):
        _tag_calls.append(("remove", key, value))
        _tags.pop(key, None)

    monkeypatch.setitem(
        sys.modules,
        "pyroscope",
        types.SimpleNamespace(
            tag_wrapper=tag_wrapper, add_thread_tag=add_thread_tag, remove_thread_tag=remove_thread_tag
        ),
    )
    monkeypatch.setattr(profiling, "_started", True)
    labels.clear()
    _tags.clear()
    _tag_calls.clear()
    yield
    _tags.clear()
    _tag_calls.clear()


def test_the_profiler_stays_off_without_its_settings(monkeypatch):
    monkeypatch.delenv("PYROSCOPE_SERVER", raising=False)
    monkeypatch.setattr(profiling, "_started", False)
    assert profiling.start("web") is False
    with profiling.endpoint("/x/"):
        pass  # a no-op, not an error


@pytest.mark.django_db
def test_a_view_samples_carry_its_route(client, settings, fake_pyroscope):
    settings.ROOT_URLCONF = __name__
    assert client.get("/things/7/").status_code == 200
    assert labels == [[("endpoint", "/things/{pk}/")]]
    assert _tags == {}  # taken off again


def test_unmatched_paths_are_not_transactions():
    """The SDK names a request no route matched by its URL (source "url")."""
    keep = observability.before_send_transaction

    def txn(name, source, op="http.server"):
        return {"transaction": name, "transaction_info": {"source": source}, "contexts": {"trace": {"op": op}}}

    assert keep(txn("/wp-login.php", "url"), {}) is None
    assert keep(txn("/things/{pk}/", "route"), {}) is not None
    assert keep(txn("/mcp", "route"), {}) is not None
    # Not a request: a task or a tool named some other way stays.
    assert keep(txn("sync", "url", op="task"), {}) is not None


def test_nothing_is_sent_without_a_dsn(monkeypatch):
    monkeypatch.delenv("SENTRY_DSN", raising=False)
    assert observability.init() is False


def test_health_checks_and_static_files_are_not_traced():
    sample = observability.traces_sampler
    assert sample({"asgi_scope": {"path": "/healthz"}}) == 0.0
    assert sample({"asgi_scope": {"path": "/static/web/app.css"}}) == 0.0
    assert sample({"asgi_scope": {"path": "/_profile"}}) == 1.0


def _blocked_on_a_lock(seconds):
    import time

    time.sleep(seconds)


def test_wall_clock_endpoints_record_where_the_time_went(monkeypatch):
    """CPU samples miss a request that waits; the wall-clock sampler sees the
    frame it waited in, weighted by how long."""
    from observability import profiling

    sent = []
    monkeypatch.setattr(profiling, "_started", True)
    monkeypatch.setattr(profiling, "send_wall", lambda *args: sent.append(args))
    with profiling.wall_clock("/o/token/"):
        _blocked_on_a_lock(0.2)
    for thread in __import__("threading").enumerate():
        if thread.name == "wall-clock-sampler":
            thread.join(2)
    [(name, stacks, start, end)] = sent
    assert name == "/o/token/"
    waited = sum(s for stack, s in stacks.items() if stack.endswith("_blocked_on_a_lock"))
    assert 0.12 < waited < 0.35
    assert 0.19 < end - start < 1


def test_other_endpoints_are_not_wall_clock_sampled(monkeypatch):
    from observability import profiling

    monkeypatch.setattr(profiling, "_started", True)
    monkeypatch.setattr(profiling, "send_wall", lambda *args: pytest.fail("sampled"))
    with profiling.wall_clock("/somewhere/else/"):
        pass
    with profiling.wall_clock(None):
        pass


def test_wall_clock_profiles_go_to_pyroscope_as_the_wall_type(monkeypatch):
    import urllib.parse
    from collections import Counter

    from observability import profiling

    requests = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return b""

    def urlopen(request, timeout):
        requests.append(request)
        return Response()

    monkeypatch.setenv("PYROSCOPE_SERVER", "https://pyro.example/pyroscope/")
    monkeypatch.setenv("PYROSCOPE_PASSWORD", "pw")
    monkeypatch.setattr(profiling, "_tags", {"component": "web", "release": "r1"})
    monkeypatch.setattr(profiling.urllib.request, "urlopen", urlopen)
    profiling.send_wall("/o/token/", Counter({"a;b": 1.25, "a;c": 0.0001}), 100.0, 101.3)
    [request] = requests
    url = urllib.parse.urlsplit(request.full_url)
    query = dict(urllib.parse.parse_qsl(url.query))
    assert url.path == "/pyroscope/ingest"
    assert query["name"] == f"{profiling.SERVICE}.wall{{component=web,endpoint=/o/token/,release=r1}}"
    assert (query["from"], query["until"], query["sampleRate"]) == ("100", "101", "1000")
    assert request.data == b"a;b 1250"  # under a millisecond is dropped
    assert request.get_header("Authorization").startswith("Basic ")


def test_overlapping_loop_requests_keep_the_label_until_the_last_ends(fake_pyroscope):
    first = profiling.loop_endpoint("POST /mcp")
    second = profiling.loop_endpoint("POST /mcp")
    first.__enter__()
    second.__enter__()
    assert _tags == {"endpoint": "POST /mcp"}
    assert _tag_calls == [("add", "endpoint", "POST /mcp")]  # once, not twice
    first.__exit__(None, None, None)
    assert _tags == {"endpoint": "POST /mcp"}  # the second is still running
    second.__exit__(None, None, None)
    assert _tags == {}


def test_overlapping_different_loop_labels_restore_the_remaining_label(fake_pyroscope):
    # Inner finishes first: outer label is restored instead of dropped.
    post = profiling.loop_endpoint("POST /mcp")
    get = profiling.loop_endpoint("GET /mcp")
    post.__enter__()
    get.__enter__()
    assert _tags == {"endpoint": "GET /mcp"}
    get.__exit__(None, None, None)
    assert _tags == {"endpoint": "POST /mcp"}
    post.__exit__(None, None, None)
    assert _tags == {}

    # Outer finishes first: inner label stays installed until it ends.
    post = profiling.loop_endpoint("POST /mcp")
    get = profiling.loop_endpoint("GET /mcp")
    post.__enter__()
    get.__enter__()
    post.__exit__(None, None, None)
    assert _tags == {"endpoint": "GET /mcp"}
    get.__exit__(None, None, None)
    assert _tags == {}


def test_mcp_requests_are_labelled_and_unexpected_methods_are_ignored(fake_pyroscope):
    """The MCP app bypasses Django, so ProfileMiddleware never sees it.
    Arbitrary client HTTP methods must not become Pyroscope labels."""
    import asyncio

    from config.asgi import build

    seen = []

    async def mcp_app(scope, receive, send):
        seen.append((scope["method"], scope["path"], dict(_tags)))
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    async def receive():
        return {"type": "http.request", "body": b"{}", "more_body": False}

    async def send(message):
        pass

    app = build(mcp_app)
    for method, path in [
        ("POST", "/mcp"),
        ("GET", "/.well-known/oauth-protected-resource/mcp"),
        ("XYZZY", "/mcp"),
    ]:
        scope = {"type": "http", "method": method, "path": path, "headers": []}
        asyncio.run(app(scope, receive, send))
    assert seen == [
        ("POST", "/mcp", {"endpoint": "POST /mcp"}),
        ("GET", "/.well-known/oauth-protected-resource/mcp", {}),
        ("XYZZY", "/mcp", {}),
    ]
    assert _tags == {}


def test_wall_clock_labels_strip_pyroscope_tag_delimiters(monkeypatch):
    """/{path} contains { and }, which would break Pyroscope's /ingest
    name=app{k=v,...} tag syntax if sent unescaped."""
    import urllib.parse
    from collections import Counter

    requests = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return b""

    monkeypatch.setenv("PYROSCOPE_SERVER", "https://pyro.example/pyroscope/")
    monkeypatch.setenv("PYROSCOPE_PASSWORD", "pw")
    monkeypatch.setattr(profiling, "_tags", {"component": "web", "release": "r1"})
    monkeypatch.setattr(profiling.urllib.request, "urlopen", lambda req, timeout: (requests.append(req), Response())[1])

    profiling.send_wall("/{path}", Counter({"a;b": 0.5}), 100.0, 101.0)
    profiling.send_wall("POST /mcp", Counter({"a;b": 0.5}), 100.0, 101.0)
    names = [dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(r.full_url).query))["name"] for r in requests]
    assert names == [
        f"{profiling.SERVICE}.wall{{component=web,endpoint=/path,release=r1}}",
        f"{profiling.SERVICE}.wall{{component=web,endpoint=POST /mcp,release=r1}}",
    ]


def test_serve_and_mcp_are_wall_clock_sampled(settings):
    """By the labels they really get: the serve route as route_name() names
    it, and the MCP threads' "POST /mcp"."""
    from django.test import RequestFactory

    settings.ROOT_URLCONF = "config.urls"
    assert profiling.route_name(RequestFactory().get("/site/index.html")) == "/{path}"
    assert {"/{path}", "POST /mcp", "/o/token/"} <= profiling.WALL_CLOCK_ENDPOINTS


def test_one_request_per_endpoint_is_wall_clock_sampled_at_a_time(monkeypatch):
    import threading

    sent = []
    monkeypatch.setattr(profiling, "_started", True)
    monkeypatch.setattr(profiling, "send_wall", lambda *args: sent.append(args))
    before = {t for t in threading.enumerate() if t.name == "wall-clock-sampler"}
    with profiling.wall_clock("/{path}"):
        with profiling.wall_clock("/{path}"):  # another request meanwhile
            samplers = [t for t in threading.enumerate() if t.name == "wall-clock-sampler" and t not in before]
            assert len(samplers) == 1
        _blocked_on_a_lock(0.03)
    samplers[0].join(2)
    assert len(sent) == 1
    with profiling.wall_clock("/{path}"):  # free again once that one ended
        pass
    for t in threading.enumerate():
        if t.name == "wall-clock-sampler" and t not in before:
            t.join(2)


def test_wall_clock_holds_slot_while_uploading_to_pyroscope(monkeypatch):
    """A slow or hanging send_wall() must not let new requests pile up
    extra sampler threads for the same endpoint."""
    import threading

    in_upload = threading.Event()
    release_upload = threading.Event()
    uploads = []

    def slow_send(*args):
        uploads.append(args)
        in_upload.set()
        assert release_upload.wait(5)

    monkeypatch.setattr(profiling, "_started", True)
    monkeypatch.setattr(profiling, "send_wall", slow_send)
    before = {t for t in threading.enumerate() if t.name == "wall-clock-sampler"}
    try:
        with profiling.wall_clock("/{path}"):
            _blocked_on_a_lock(0.02)
        assert in_upload.wait(5)
        # While the first sampler is blocked in send_wall(), a second request
        # must run unsampled rather than spawning another thread.
        with profiling.wall_clock("/{path}"):
            samplers = [t for t in threading.enumerate() if t.name == "wall-clock-sampler" and t not in before]
            assert len(samplers) == 1
    finally:
        release_upload.set()
    for t in threading.enumerate():
        if t.name == "wall-clock-sampler" and t not in before:
            t.join(2)
    assert len(uploads) == 1
