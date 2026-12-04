"""Shared HTTP helpers for platform adapters (httpx, so respx can mock every call in tests)."""

from __future__ import annotations

import base64
import hashlib
import secrets
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from app.core.timeutil import utcnow
from app.platforms.base import PlatformError, TransientError

USER_AGENT = "PostPilot/0.1 (+self-hosted)"
DEFAULT_TIMEOUT = httpx.Timeout(30.0, connect=10.0, read=120.0, write=120.0)


def make_client(timeout: httpx.Timeout = DEFAULT_TIMEOUT) -> httpx.Client:
    return httpx.Client(timeout=timeout, headers={"User-Agent": USER_AGENT}, follow_redirects=False)


def new_pkce() -> tuple[str, str]:
    """Return (code_verifier, S256 code_challenge)."""
    verifier = secrets.token_urlsafe(64)[:96]
    digest = hashlib.sha256(verifier.encode()).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
    return verifier, challenge


def safe_json(resp: httpx.Response) -> dict[str, Any]:
    try:
        data = resp.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {"data": data}


def retry_after(resp: httpx.Response, default_s: int = 60) -> datetime:
    """Parse Retry-After (seconds or HTTP date); fall back to `default_s`."""
    raw = resp.headers.get("retry-after")
    if raw:
        if raw.isdigit():
            return utcnow() + timedelta(seconds=int(raw))
        try:
            return parsedate_to_datetime(raw)
        except (TypeError, ValueError):
            pass
    return utcnow() + timedelta(seconds=default_s)


def send(client: httpx.Client, request: httpx.Request) -> httpx.Response:
    """Send, turning network failures into TransientError."""
    try:
        return client.send(request)
    except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError) as exc:
        raise TransientError(f"network error: {exc.__class__.__name__}", code="network") from exc


def request_id(resp: httpx.Response) -> str | None:
    for h in ("x-request-id", "x-goog-request-id", "x-fb-trace-id", "x-tt-logid"):
        if h in resp.headers:
            return resp.headers[h]
    return None


def server_error(resp: httpx.Response, platform: str) -> PlatformError:
    return TransientError(
        f"{platform} returned HTTP {resp.status_code}",
        code=f"http_{resp.status_code}",
        http_status=resp.status_code,
        request_id=request_id(resp),
        retry_at=retry_after(resp, 30) if "retry-after" in resp.headers else None,
    )
