"""Media storage: local filesystem now; S3/R2/MinIO joins in stage 4 behind the same interface."""

from __future__ import annotations

import hashlib
import hmac
import os
import shutil
import time
from pathlib import Path
from typing import BinaryIO, Protocol

from app.core.config import get_settings
from app.core.ids import uuid7


class Storage(Protocol):
    def put_stream(self, key: str, stream: BinaryIO, max_bytes: int) -> tuple[int, str]: ...
    def local_path(self, key: str) -> Path: ...
    def delete(self, key: str) -> None: ...
    def exists(self, key: str) -> bool: ...


class TooLarge(Exception):
    pass


class LocalStorage:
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

    def local_path(self, key: str) -> Path:
        return self._path(key)

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)

    def exists(self, key: str) -> bool:
        return self._path(key).exists()

    def disk_free_bytes(self) -> int:
        return shutil.disk_usage(self.root).free


def get_storage() -> LocalStorage:
    return LocalStorage(get_settings().media_root)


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
