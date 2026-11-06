"""Where published bytes live.

Keys are internal ids, never the public path. The app is the only writer
and the only reader: the bucket stays private, and private projects are
gated before a byte is returned.
"""

from __future__ import annotations

import functools
from pathlib import Path

from django.conf import settings


class FileStore:
    def put(self, key: str, data: bytes, content_type: str) -> None:
        raise NotImplementedError

    def get(self, key: str) -> bytes:
        raise NotImplementedError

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

    def delete(self, key: str) -> None:
        path = self._path(key)
        if path.is_file():
            path.unlink()


class S3FileStore(FileStore):
    def __init__(self, bucket: str, **client_kwargs):
        import boto3
        from botocore.config import Config

        self.bucket = bucket
        self.client = boto3.client(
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

    def delete(self, key: str) -> None:
        self.client.delete_object(Bucket=self.bucket, Key=key)


@functools.cache
def get_store() -> FileStore:
    if settings.FILE_STORE == "s3":
        conf = settings.FILE_STORE_S3
        if not conf["bucket"]:
            raise RuntimeError("FILE_STORE=s3 needs FILE_STORE_S3_BUCKET")
        return S3FileStore(conf["bucket"], **{k: v for k, v in conf.items() if k != "bucket"})
    if settings.FILE_STORE == "local":
        return LocalFileStore(settings.FILE_STORE_DIR)
    raise RuntimeError(f"unknown FILE_STORE {settings.FILE_STORE!r}")
