"""Where published bytes live.

Keys are internal ids, never the public path. The app is the only writer
and the only reader: the bucket stays private, and private projects are
gated before a byte is returned.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from pathlib import Path

from asgiref.sync import sync_to_async
from django.conf import settings

CHUNK_SIZE = 64 * 1024


class StoredBody:
    """An open stored file, read one chunk at a time.

    A response streams it and closes it when the body runs out, errors, or the
    client goes away. close() is safe to call more than once, before the first
    chunk, or from another thread while a read is in flight: if a read is
    active, the reading thread closes the underlying stream as soon as that
    read returns so urllib3 / BufferedReader never sees read() and close() at
    once.
    """

    def __init__(self, chunks: Iterator[bytes], close: Callable[[], None] | None = None):
        self._chunks = chunks
        self._close = close
        self._lock = threading.Lock()
        self._reading = False
        self._close_pending = False
        self.closed = False

    def __iter__(self):
        return self

    def __next__(self) -> bytes:
        with self._lock:
            if self.closed or self._close_pending:
                raise StopIteration
            self._reading = True
        try:
            chunk = next(self._chunks)
        except BaseException:
            with self._lock:
                self._reading = False
                self._close_pending = True
            self._finish_close()
            raise
        with self._lock:
            self._reading = False
            close_now = self._close_pending
        if close_now:
            self._finish_close()
            raise StopIteration
        return chunk

    def close(self) -> None:
        with self._lock:
            if self.closed:
                return
            self._close_pending = True
            if self._reading:
                return
        self._finish_close()

    def _finish_close(self) -> None:
        with self._lock:
            if self.closed:
                return
            close = self._close
            self._close = None
            self.closed = True
        if close is not None:
            close()

    def as_async(self) -> AsyncStoredBody:
        return AsyncStoredBody(self)


class AsyncStoredBody:
    """The same body for the ASGI handler, which buffers a sync iterator whole.

    Each read runs in a worker thread, so a slow S3 read never blocks the loop.
    """

    def __init__(self, body: StoredBody):
        self._body = body
        self._read = sync_to_async(self._next, thread_sensitive=False)

    def _next(self) -> bytes | None:
        return next(self._body, None)

    def __aiter__(self):
        return self

    async def __anext__(self) -> bytes:
        chunk = await self._read()
        if chunk is None:
            raise StopAsyncIteration
        return chunk

    def close(self) -> None:
        self._body.close()


class FileStore:
    def put(self, key: str, data: bytes, content_type: str) -> None:
        raise NotImplementedError

    def get(self, key: str) -> bytes:
        raise NotImplementedError

    def open(self, key: str) -> StoredBody:
        """The bytes for key, as chunks, without holding the whole file in memory."""
        return StoredBody(iter([self.get(key)]))

    def delete(self, key: str) -> None:
        raise NotImplementedError


class LocalFileStore(FileStore):
    def __init__(self, root: Path):
        self.root = Path(root)

    def _path(self, key: str) -> Path:
        path = (self.root / key).resolve()
        if not path.is_relative_to(self.root.resolve()):
            raise ValueError(f"key escapes the store: {key!r}")
        return path

    def put(self, key: str, data: bytes, content_type: str) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_bytes(data)
        tmp.replace(path)

    def get(self, key: str) -> bytes:
        return self._path(key).read_bytes()

    def open(self, key: str) -> StoredBody:
        handle = self._path(key).open("rb")
        return StoredBody(iter(lambda: handle.read(CHUNK_SIZE), b""), handle.close)

    def delete(self, key: str) -> None:
        path = self._path(key)
        if path.is_file():
            path.unlink()


class S3FileStore(FileStore):
    def __init__(self, bucket: str, **client_kwargs):
        import boto3
        from botocore.config import Config

        self.bucket = bucket
        # Use a fresh Session rather than boto3.client()'s shared default
        # session, which is not thread-safe to initialize from concurrent
        # worker threads at cold start.
        self.client = boto3.session.Session().client(
            "s3",
            endpoint_url=client_kwargs.get("endpoint_url"),
            region_name=client_kwargs.get("region_name"),
            aws_access_key_id=client_kwargs.get("access_key_id"),
            aws_secret_access_key=client_kwargs.get("secret_access_key"),
            # Spaces rejects the CRC checksums newer botocore sends by default.
            config=Config(request_checksum_calculation="when_required", response_checksum_validation="when_required"),
        )

    def put(self, key: str, data: bytes, content_type: str) -> None:
        self.client.put_object(Bucket=self.bucket, Key=key, Body=data, ContentType=content_type)

    def get(self, key: str) -> bytes:
        return self.client.get_object(Bucket=self.bucket, Key=key)["Body"].read()

    def open(self, key: str) -> StoredBody:
        body = self.client.get_object(Bucket=self.bucket, Key=key)["Body"]
        return StoredBody(body.iter_chunks(CHUNK_SIZE), body.close)

    def delete(self, key: str) -> None:
        self.client.delete_object(Bucket=self.bucket, Key=key)


_store_lock = threading.Lock()
_store: FileStore | None = None


def _build_store() -> FileStore:
    if settings.FILE_STORE == "s3":
        conf = settings.FILE_STORE_S3
        if not conf["bucket"]:
            raise RuntimeError("FILE_STORE=s3 needs FILE_STORE_S3_BUCKET")
        return S3FileStore(conf["bucket"], **{k: v for k, v in conf.items() if k != "bucket"})
    if settings.FILE_STORE == "local":
        return LocalFileStore(settings.FILE_STORE_DIR)
    raise RuntimeError(f"unknown FILE_STORE {settings.FILE_STORE!r}")


def get_store() -> FileStore:
    global _store
    if _store is not None:
        return _store
    with _store_lock:
        if _store is None:
            _store = _build_store()
        return _store
