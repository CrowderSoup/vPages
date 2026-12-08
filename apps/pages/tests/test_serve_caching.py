"""ETags, 304s, HEAD, streamed bodies and the query budget for published files."""

import asyncio
import threading
import warnings

import httpx
import pytest
from asgiref.sync import sync_to_async
from django.http import StreamingHttpResponse
from django.test import Client

from apps.pages import services
from apps.pages.access import VIEWER_COOKIE, viewer_cookie_value
from apps.pages.models import ProjectFile
from apps.pages.storage import CHUNK_SIZE, LocalFileStore, S3FileStore, get_store
from apps.users.models import User

HOST = "alice.testserver"
BIG = "x" * (CHUNK_SIZE * 3 + 17)


@pytest.fixture
def alice(db):
    return User.objects.create_user("alice", email="alice@example.com", handle="alice")


def _publish(owner, slug="hello", visibility="public"):
    files = [
        {"path": "index.html", "text": "<h1>Hi</h1>"},
        {"path": "big.txt", "text": BIG},
        {"path": "docs/index.html", "text": "<p>docs</p>"},
    ]
    return services.publish(owner, slug, files, visibility)


def _etag(path, slug="hello"):
    return f'"{ProjectFile.objects.get(project__slug=slug, path=path).sha256}"'


@pytest.fixture
def no_store_reads(monkeypatch):
    """Fail the test if the file store is read at all."""
    store = get_store()

    def boom(*args, **kwargs):
        raise AssertionError("the store was read")

    monkeypatch.setattr(store, "get", boom)
    monkeypatch.setattr(store, "open", boom)


def _viewer(client, user, slug="hello"):
    client.cookies[VIEWER_COOKIE] = viewer_cookie_value(user, "alice", slug)
    client.cookies[VIEWER_COOKIE]["path"] = f"/{slug}/"


def test_files_carry_the_sha256_as_a_strong_etag(alice):
    _publish(alice)
    page = Client().get("/hello/", HTTP_HOST=HOST)
    assert page.status_code == 200
    assert page["ETag"] == _etag("index.html")
    assert page["Cache-Control"] == "public, max-age=60"


@pytest.mark.parametrize(
    "header",
    [
        "{etag}",
        "W/{etag}",
        '"nope", {etag}',
        '"nope",W/{etag} , "other"',
        "*",
    ],
)
def test_a_matching_if_none_match_gets_a_304_without_reading_the_store(alice, no_store_reads, header):
    _publish(alice)
    etag = _etag("index.html")
    response = Client().get("/hello/", HTTP_HOST=HOST, HTTP_IF_NONE_MATCH=header.format(etag=etag))
    assert response.status_code == 304
    assert response.content == b""
    assert response["ETag"] == etag
    assert response["Cache-Control"] == "public, max-age=60"
    assert response["Vary"] == "Host"
    assert "Content-Type" not in response
    assert "Content-Length" not in response


def test_a_stale_etag_gets_the_new_bytes(alice):
    _publish(alice)
    old = _etag("index.html")
    services.publish(alice, "hello", [{"path": "index.html", "text": "<h1>New</h1>"}], mode="patch")
    response = Client().get("/hello/", HTTP_HOST=HOST, HTTP_IF_NONE_MATCH=old)
    assert response.status_code == 200
    assert response["ETag"] != old
    assert response.getvalue() == b"<h1>New</h1>"


def test_a_file_without_a_hash_has_no_etag_and_never_304s(alice):
    _publish(alice)
    ProjectFile.objects.filter(path="index.html").update(sha256="")
    response = Client().get("/hello/", HTTP_HOST=HOST, HTTP_IF_NONE_MATCH="*")
    assert response.status_code == 200
    assert "ETag" not in response
    assert response.getvalue() == b"<h1>Hi</h1>"


def test_private_pages_check_access_before_any_304(alice, no_store_reads):
    _publish(alice, visibility="private")
    etag = _etag("index.html")

    anonymous = Client().get("/hello/", HTTP_HOST=HOST, HTTP_IF_NONE_MATCH=etag)
    assert anonymous.status_code == 302
    assert anonymous["Location"].startswith("http://testserver/auth/view/")
    assert "ETag" not in anonymous

    anonymous_star = Client().get("/hello/", HTTP_HOST=HOST, HTTP_IF_NONE_MATCH="*")
    assert anonymous_star.status_code == 302
    assert "ETag" not in anonymous_star

    anonymous_head = Client().head("/hello/", HTTP_HOST=HOST)
    assert anonymous_head.status_code == 302
    assert "ETag" not in anonymous_head

    stranger = User.objects.create_user("sam", email="sam@example.com", handle="sam")
    client = Client()
    _viewer(client, stranger)
    refused = client.get("/hello/", HTTP_HOST=HOST, HTTP_IF_NONE_MATCH=etag)
    assert refused.status_code == 404
    assert "ETag" not in refused
    assert client.get("/hello/", HTTP_HOST=HOST, HTTP_IF_NONE_MATCH="*").status_code == 404
    assert client.head("/hello/", HTTP_HOST=HOST).status_code == 404

    client = Client()
    _viewer(client, alice)
    allowed = client.get("/hello/", HTTP_HOST=HOST, HTTP_IF_NONE_MATCH=etag)
    assert allowed.status_code == 304
    assert allowed["ETag"] == etag
    assert allowed["Cache-Control"] == "private, no-cache"
    assert allowed["Referrer-Policy"] == "no-referrer"
    assert "Content-Length" not in allowed


def test_private_pages_are_never_stored_by_a_shared_cache(alice):
    _publish(alice, visibility="private")
    client = Client()
    _viewer(client, alice)
    page = client.get("/hello/", HTTP_HOST=HOST)
    assert page.status_code == 200
    assert page["Cache-Control"] == "private, no-cache"
    assert page["ETag"] == _etag("index.html")


def test_head_answers_from_the_row_without_reading_the_store(alice, no_store_reads):
    _publish(alice)
    response = Client().head("/hello/big.txt", HTTP_HOST=HOST)
    assert response.status_code == 200
    assert response.content == b""
    assert response["Content-Length"] == str(len(BIG))
    assert response["Content-Type"].startswith("text/plain")
    assert response["ETag"] == _etag("big.txt")


def test_get_streams_the_body_with_its_length_and_type(alice):
    _publish(alice)
    response = Client().get("/hello/big.txt", HTTP_HOST=HOST)
    assert response.status_code == 200
    assert isinstance(response, StreamingHttpResponse)
    assert response["Content-Length"] == str(len(BIG))
    assert response["Content-Type"].startswith("text/plain")
    chunks = list(response.streaming_content)
    assert len(chunks) > 1
    assert all(len(chunk) <= CHUNK_SIZE for chunk in chunks)
    assert b"".join(chunks) == BIG.encode()


def test_closing_the_response_closes_the_stored_body(alice, monkeypatch):
    _publish(alice)
    store = get_store()
    opened = []
    real_open = store.open

    def spy(key):
        body = real_open(key)
        opened.append(body)
        return body

    monkeypatch.setattr(store, "open", spy)
    response = Client().get("/hello/big.txt", HTTP_HOST=HOST)
    next(iter(response.streaming_content))
    response.close()
    assert opened and opened[0].closed


def test_a_nested_index_resolves_through_the_prefetch(alice):
    _publish(alice)
    client = Client()
    assert client.get("/hello/docs", HTTP_HOST=HOST)["Location"] == "/hello/docs/"
    page = client.get("/hello/docs/", HTTP_HOST=HOST)
    assert page.getvalue() == b"<p>docs</p>"
    assert page["ETag"] == _etag("docs/index.html")
    assert client.get("/hello/missing.css", HTTP_HOST=HOST).status_code == 404


def test_a_public_file_costs_two_queries(alice, django_assert_num_queries):
    _publish(alice)
    etag = _etag("index.html")
    client = Client()
    # The project, then only the candidate file rows. No grants, no second file lookup.
    with django_assert_num_queries(2):
        response = client.get("/hello/big.txt", HTTP_HOST=HOST)
        assert response.status_code == 200
    with django_assert_num_queries(2):
        assert client.get("/hello/", HTTP_HOST=HOST, HTTP_IF_NONE_MATCH=etag).status_code == 304


def test_a_private_file_for_its_owner_costs_three_queries(alice, django_assert_num_queries):
    _publish(alice, visibility="private")
    client = Client()
    _viewer(client, alice)
    # The project, its candidate files, and the viewer from the cookie.
    with django_assert_num_queries(3):
        assert client.get("/hello/", HTTP_HOST=HOST).status_code == 200


@pytest.mark.django_db(transaction=True)
def test_asgi_streams_with_an_async_iterator_and_handles_head():
    alice = User.objects.create_user("alice", email="alice@example.com", handle="alice")
    _publish(alice)
    etag = _etag("big.txt")

    async def go():
        from apps.mcp_server.tests.conftest import _lifespan
        from config.asgi import build, make_mcp_app

        mcp_app = make_mcp_app()
        async with _lifespan(mcp_app):
            transport = httpx.ASGITransport(app=build(mcp_app))
            async with httpx.AsyncClient(transport=transport, base_url=f"http://{HOST}") as http:
                got = await http.get("/hello/big.txt")
                head = await http.head("/hello/big.txt")
                cached = await http.get("/hello/big.txt", headers={"If-None-Match": f"W/{etag}"})
                return got, head, cached

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        got, head, cached = asyncio.run(go())
    # Django buffers a sync iterator under ASGI and warns that it did.
    assert not [w for w in caught if "StreamingHttpResponse" in str(w.message)]
    assert got.status_code == 200
    assert got.content == BIG.encode()
    assert got.headers["content-length"] == str(len(BIG))
    assert got.headers["etag"] == etag
    assert head.status_code == 200
    assert head.content == b""
    assert head.headers["content-length"] == str(len(BIG))
    assert cached.status_code == 304
    assert cached.content == b""
    assert "content-length" not in cached.headers


class _FakeS3Body:
    def __init__(self, data: bytes):
        self.data = data
        self.closed = False
        self.chunk_sizes = []

    def iter_chunks(self, chunk_size):
        self.chunk_sizes.append(chunk_size)
        for start in range(0, len(self.data), chunk_size):
            yield self.data[start : start + chunk_size]

    def read(self):
        return self.data

    def close(self):
        self.closed = True


class _FakeS3Client:
    def __init__(self, body):
        self.body = body
        self.calls = []

    def get_object(self, **kwargs):
        self.calls.append(kwargs)
        return {"Body": self.body}


def _s3_store(body):
    store = S3FileStore.__new__(S3FileStore)
    store.bucket = "bucket"
    store.client = _FakeS3Client(body)
    return store


def test_s3_open_streams_chunks_and_closes_the_body():
    data = b"y" * (CHUNK_SIZE * 2 + 5)
    body = _FakeS3Body(data)
    store = _s3_store(body)
    opened = store.open("key-1")
    assert store.client.calls == [{"Bucket": "bucket", "Key": "key-1"}]
    chunks = list(opened)
    assert [len(c) for c in chunks] == [CHUNK_SIZE, CHUNK_SIZE, 5]
    assert body.chunk_sizes == [CHUNK_SIZE]
    opened.close()
    opened.close()
    assert body.closed


def test_s3_body_closes_even_if_never_read():
    body = _FakeS3Body(b"abc")
    opened = _s3_store(body).open("key")
    opened.close()
    assert body.closed
    assert list(opened) == []


def test_async_body_reads_in_a_worker_thread_and_closes():
    body = _FakeS3Body(b"z" * (CHUNK_SIZE + 1))
    stream = _s3_store(body).open("key").as_async()

    async def drain():
        return [chunk async for chunk in stream]

    chunks = asyncio.run(drain())
    assert b"".join(chunks) == body.data
    stream.close()
    assert body.closed


def test_local_open_streams_chunks_and_closes_the_file(tmp_path):
    store = LocalFileStore(tmp_path)
    data = b"q" * (CHUNK_SIZE + 3)
    store.put("a/b", data, "text/plain")
    opened = store.open("a/b")
    assert [len(c) for c in opened] == [CHUNK_SIZE, 3]
    opened.close()
    assert opened.closed


def test_asgi_closes_db_connection_when_django_exits_abnormally(monkeypatch):
    """If Django's ASGIHandler exits via CancelledError or an unhandled error
    in send_response, Django skips response.close() / request_finished. The
    outer ThreadSensitiveContext in config.asgi must still close the worker
    thread's DB connections before shutting that thread down."""
    from django.db import connections

    import config.asgi as asgi_mod

    worker_threads = []
    closed_on = []

    async def failing_django(scope, receive, send):
        await sync_to_async(lambda: worker_threads.append(threading.get_ident()), thread_sensitive=True)()
        raise asyncio.CancelledError

    monkeypatch.setattr(asgi_mod, "django_app", failing_django)
    monkeypatch.setattr(connections, "close_all", lambda: closed_on.append(threading.get_ident()))

    async def run():
        with pytest.raises(asyncio.CancelledError):
            await asgi_mod._serve_django({"type": "http", "path": "/"}, None, None)

    asyncio.run(run())
    assert worker_threads
    assert closed_on == worker_threads


@pytest.mark.django_db(transaction=True)
def test_serve_releases_db_connection_before_opening_the_store(monkeypatch):
    """Streaming a file must not hold a DB connection across S3 I/O or slow
    client reads."""
    from django.db import connection

    alice = User.objects.create_user("alice", email="alice@example.com", handle="alice")
    _publish(alice)
    store = get_store()
    real_open = store.open
    real_close = connection.close
    events = []

    def spy_close():
        events.append("db_close")
        return real_close()

    def spy_open(key):
        events.append("store_open")
        return real_open(key)

    monkeypatch.setattr(connection, "close", spy_close)
    monkeypatch.setattr(store, "open", spy_open)
    response = Client().get("/hello/big.txt", HTTP_HOST=HOST)
    assert response.status_code == 200
    assert response.getvalue() == BIG.encode()
    assert events.index("db_close") < events.index("store_open")


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("failure", ["send_error", "disconnect"])
def test_asgi_closes_stored_body_on_send_error_or_disconnect(monkeypatch, failure):
    """An abnormal exit in send_response skips Django's response.close(), and
    http.disconnect aborts mid-stream. Both must still close the stored body."""
    from config.asgi import build, make_mcp_app

    alice = User.objects.create_user("alice", email="alice@example.com", handle="alice")
    _publish(alice)
    store = get_store()
    real_open = store.open
    opened = []

    def spy(key):
        body = real_open(key)
        opened.append(body)
        return body

    monkeypatch.setattr(store, "open", spy)

    async def go():
        app = build(make_mcp_app())
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/hello/big.txt",
            "raw_path": b"/hello/big.txt",
            "query_string": b"",
            "headers": [(b"host", HOST.encode())],
        }
        sent_body_chunks = 0
        disconnect = asyncio.Event()
        first_receive = True

        async def receive():
            nonlocal first_receive
            if first_receive:
                first_receive = False
                return {"type": "http.request", "body": b"", "more_body": False}
            await disconnect.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            nonlocal sent_body_chunks
            if message["type"] == "http.response.body":
                sent_body_chunks += 1
                if sent_body_chunks == 1:
                    if failure == "send_error":
                        raise ConnectionResetError("client gone")
                    disconnect.set()
                    await asyncio.sleep(0.05)

        if failure == "send_error":
            with pytest.raises(ConnectionResetError):
                await app(scope, receive, send)
        else:
            await app(scope, receive, send)

    asyncio.run(go())
    assert opened and opened[0].closed


def test_close_during_an_in_flight_read_waits_for_the_read_to_finish():
    """Calling close() from another thread while a chunk read is blocked must
    not race with the underlying stream, and must close once the read ends."""
    from apps.pages.storage import StoredBody

    in_read = threading.Event()
    release = threading.Event()
    events = []

    def chunks():
        in_read.set()
        events.append("read_start")
        assert release.wait(5)
        events.append("read_end")
        yield b"chunk-1"
        yield b"chunk-2"

    body = StoredBody(chunks(), lambda: events.append("close"))
    reader = threading.Thread(target=lambda: list(body))
    reader.start()
    assert in_read.wait(5)

    # Close while next() is blocked inside chunks(); must defer, not race.
    body.close()
    assert not body.closed
    assert "close" not in events

    release.set()
    reader.join(5)
    assert body.closed
    assert events == ["read_start", "read_end", "close"]


def test_stored_body_closes_on_exhaustion_and_on_read_error():
    from apps.pages.storage import StoredBody

    closed = []
    body = StoredBody(iter([b"a", b"b"]), lambda: closed.append("done"))
    assert list(body) == [b"a", b"b"]
    assert body.closed and closed == ["done"]

    def failing():
        yield b"a"
        raise OSError("s3 reset")

    closed_err = []
    err_body = StoredBody(failing(), lambda: closed_err.append("err"))
    assert next(err_body) == b"a"
    with pytest.raises(OSError):
        next(err_body)
    assert err_body.closed and closed_err == ["err"]
