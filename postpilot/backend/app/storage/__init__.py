"""Media storage behind one interface: local disk (dev) or S3-compatible (S3, R2, MinIO).

Workers always process local files: with S3, `local_path()` downloads into a cache under
MEDIA_ROOT first. Platforms that pull media by URL (Instagram, TikTok) get `public_url()`.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import shutil
import time
import urllib.parse
from functools import cache
from pathlib import Path
from typing import Any, BinaryIO, Protocol

from app.core.config import get_settings
from app.core.ids import uuid7


class Storage(Protocol):
    supports_multipart: bool

    def put_stream(self, key: str, stream: BinaryIO, max_bytes: int) -> tuple[int, str]: ...
    def put_file(self, key: str, src: Path, mime: str | None = None) -> int: ...
    def local_path(self, key: str) -> Path: ...
    def delete(self, key: str) -> None: ...
    def exists(self, key: str) -> bool: ...
    def public_url(self, key: str, expires_in: int = 3600) -> str: ...


class TooLarge(Exception):
    pass


class LocalStorage:
    supports_multipart = False

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        p = (self.root / key).resolve()
        if self.root not in p.parents:
            raise ValueError("storage key escapes the media root")
        return p

    def put_stream(self, key: str, stream: BinaryIO, max_bytes: int) -> tuple[int, str]:
        """Write `stream` to `key`; returns (size, sha256). Partial files never remain."""
        dest = self._path(key)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".part")
        h = hashlib.sha256()
        size = 0
        try:
            with tmp.open("wb") as out:
                while chunk := stream.read(1024 * 1024):
                    size += len(chunk)
                    if size > max_bytes:
                        raise TooLarge(f"file is larger than {max_bytes // (1024 * 1024)} MB")
                    h.update(chunk)
                    out.write(chunk)
            os.replace(tmp, dest)
        finally:
            tmp.unlink(missing_ok=True)
        return size, h.hexdigest()

    def copy_file(self, key: str, src: Path, max_bytes: int) -> tuple[int, str]:
        with src.open("rb") as f:
            return self.put_stream(key, f, max_bytes)

    def put_file(self, key: str, src: Path, mime: str | None = None) -> int:
        """Move a finished local file (a rendition) into storage."""
        dest = self._path(key)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if src.resolve() != dest:
            shutil.move(str(src), dest)
        return dest.stat().st_size

    def local_path(self, key: str) -> Path:
        return self._path(key)

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)

    def exists(self, key: str) -> bool:
        return self._path(key).exists()

    def public_url(self, key: str, expires_in: int = 3600) -> str:
        """A signed link served by the API; public only if PUBLIC_BASE_URL is reachable."""
        base = get_settings().public_base_url.rstrip("/")
        return f"{base}/api/v1/files/{urllib.parse.quote(key)}?{sign(key, expires_in)}"

    def disk_free_bytes(self) -> int:
        return shutil.disk_usage(self.root).free


class _HashingReader:
    def __init__(self, stream: BinaryIO, max_bytes: int) -> None:
        self.stream, self.max_bytes = stream, max_bytes
        self.h = hashlib.sha256()
        self.size = 0

    def read(self, n: int = -1) -> bytes:
        chunk = self.stream.read(n)
        self.size += len(chunk)
        if self.size > self.max_bytes:
            raise TooLarge(f"file is larger than {self.max_bytes // (1024 * 1024)} MB")
        self.h.update(chunk)
        return chunk


class S3Storage:
    """S3-compatible object storage. Objects are private; access is by presigned URL."""

    supports_multipart = True

    def __init__(self) -> None:
        import boto3
        from botocore.config import Config

        s = get_settings()
        cfg = Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            retries={"max_attempts": 5, "mode": "standard"},
        )
        kw: dict[str, Any] = {
            "region_name": s.s3_region,
            "aws_access_key_id": s.s3_access_key_id,
            "aws_secret_access_key": s.s3_secret_access_key,
            "config": cfg,
        }
        self.client = boto3.client("s3", endpoint_url=s.s3_endpoint_url, **kw)
        # Presigned URLs must name a host the browser / platform can reach (MinIO in Docker
        # is "minio:9000" inside, "localhost:9000" outside).
        self.signer = boto3.client(
            "s3", endpoint_url=s.s3_public_endpoint_url or s.s3_endpoint_url, **kw
        )
        self.bucket = s.s3_bucket
        self.cache = LocalStorage(Path(s.media_root) / "cache")

    # --- whole objects ---
    def put_stream(self, key: str, stream: BinaryIO, max_bytes: int) -> tuple[int, str]:
        # Through the local cache: workers need the file locally anyway (probe, renditions).
        size, digest = self.cache.put_stream(key, stream, max_bytes)
        self.client.upload_file(str(self.cache.local_path(key)), self.bucket, key)
        return size, digest

    def put_file(self, key: str, src: Path, mime: str | None = None) -> int:
        extra = {"ContentType": mime} if mime else None
        self.client.upload_file(str(src), self.bucket, key, ExtraArgs=extra)
        return self.cache.put_file(key, src)

    def local_path(self, key: str) -> Path:
        p = self.cache.local_path(key)
        if not p.exists():
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_name(f".{p.name}.{os.getpid()}.part")
            try:
                self.client.download_file(self.bucket, key, str(tmp))
                os.replace(tmp, p)
            finally:
                tmp.unlink(missing_ok=True)
        return p

    def delete(self, key: str) -> None:
        self.client.delete_object(Bucket=self.bucket, Key=key)
        self.cache.delete(key)

    def exists(self, key: str) -> bool:
        from botocore.exceptions import ClientError

        try:
            self.client.head_object(Bucket=self.bucket, Key=key)
        except ClientError:
            return False
        return True

    def public_url(self, key: str, expires_in: int = 3600) -> str:
        url: str = self.signer.generate_presigned_url(
            "get_object", Params={"Bucket": self.bucket, "Key": key}, ExpiresIn=expires_in
        )
        return url

    # --- multipart upload from the browser (parts go straight to S3) ---
    def create_multipart(self, key: str, mime: str | None) -> str:
        kw: dict[str, Any] = {"Bucket": self.bucket, "Key": key}
        if mime:
            kw["ContentType"] = mime
        upload_id: str = self.client.create_multipart_upload(**kw)["UploadId"]
        return upload_id

    def sign_part(self, key: str, upload_id: str, part: int, expires_in: int = 3600) -> str:
        url: str = self.signer.generate_presigned_url(
            "upload_part",
            Params={"Bucket": self.bucket, "Key": key, "UploadId": upload_id, "PartNumber": part},
            ExpiresIn=expires_in,
        )
        return url

    def list_parts(self, key: str, upload_id: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        marker = 0
        while True:
            r = self.client.list_parts(
                Bucket=self.bucket, Key=key, UploadId=upload_id, PartNumberMarker=marker
            )
            out += [
                {"part": p["PartNumber"], "etag": p["ETag"], "size": p["Size"]}
                for p in r.get("Parts", [])
            ]
            if not r.get("IsTruncated"):
                return out
            marker = r["NextPartNumberMarker"]

    def complete_multipart(self, key: str, upload_id: str, parts: list[dict[str, Any]]) -> None:
        self.client.complete_multipart_upload(
            Bucket=self.bucket,
            Key=key,
            UploadId=upload_id,
            MultipartUpload={
                "Parts": [
                    {"PartNumber": int(p["part"]), "ETag": str(p["etag"])}
                    for p in sorted(parts, key=lambda p: int(p["part"]))
                ]
            },
        )

    def abort_multipart(self, key: str, upload_id: str) -> None:
        self.client.abort_multipart_upload(Bucket=self.bucket, Key=key, UploadId=upload_id)

    def size_of(self, key: str) -> int:
        size: int = self.client.head_object(Bucket=self.bucket, Key=key)["ContentLength"]
        return size


def backend() -> str:
    s = get_settings()
    if s.storage_backend == "auto":
        return "s3" if s.s3_access_key_id and s.s3_secret_access_key else "local"
    return s.storage_backend


@cache
def _s3(_ident: tuple[Any, ...]) -> S3Storage:
    return S3Storage()


def get_storage() -> LocalStorage | S3Storage:
    s = get_settings()
    if backend() == "s3":
        return _s3((s.s3_endpoint_url, s.s3_bucket, s.s3_access_key_id, s.media_root))
    return LocalStorage(s.media_root)


def hash_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def new_key(workspace_id: str, filename: str | None) -> str:
    ext = Path(filename or "").suffix.lower()[:10]
    if not ext.isascii() or not all(c.isalnum() or c == "." for c in ext):
        ext = ""
    return f"ws/{workspace_id}/{uuid7().hex}{ext}"


# --- signed URLs for local files (UI previews; public URLs for platforms come with S3) ---------
def sign(key: str, expires_in: int = 3600) -> str:
    exp = int(time.time()) + expires_in
    mac = hmac.new(get_settings().secret_key.encode(), f"{key}|{exp}".encode(), hashlib.sha256)
    return f"exp={exp}&sig={mac.hexdigest()}"


def verify_signature(key: str, exp: int, sig: str) -> bool:
    if exp < time.time():
        return False
    mac = hmac.new(get_settings().secret_key.encode(), f"{key}|{exp}".encode(), hashlib.sha256)
    return hmac.compare_digest(mac.hexdigest(), sig)
