"""Dry-run adapter: behaves like a platform without calling one.

Used for every account in dry-run mode and in tests. Failure scenarios come from
`ctx.options["mock"]`, e.g. {"fail": "transient", "times": 2} or {"fail": "rate_limited"}.
Every simulated publish is recorded in `MockAdapter.ledger` so tests can prove "exactly once".
"""

from __future__ import annotations

import threading
from collections import Counter
from datetime import timedelta
from typing import Any, ClassVar

from app.core.ids import uuid7
from app.core.timeutil import utcnow
from app.platforms.base import (
    AccountInfo,
    AuthError,
    Capabilities,
    Checkpointer,
    MetricSnapshot,
    PermanentError,
    Platform,
    Preflight,
    PublishContext,
    PublishResult,
    RateLimitedError,
    TokenSet,
    TransientError,
    Verification,
)

_ERRORS: dict[str, type[Exception]] = {
    "transient": TransientError,
    "rate_limited": RateLimitedError,
    "auth": AuthError,
    "permanent": PermanentError,
}


class SimulatedCrash(BaseException):
    """Raised by the mock to imitate a worker dying (not caught by the engine's error handling)."""


class MockAdapter:
    ledger: ClassVar[Counter[str]] = Counter()  # idempotency_key -> remote publish count
    _attempts: ClassVar[Counter[str]] = Counter()
    _lock: ClassVar[threading.Lock] = threading.Lock()

    def __init__(self, platform: Platform) -> None:
        self.platform = platform
        self.capabilities = Capabilities(
            carousel=platform != Platform.YOUTUBE,
            first_comment=platform != Platform.TIKTOK,
            max_title_chars=100 if platform == Platform.YOUTUBE else None,
            max_caption_chars=5000 if platform == Platform.YOUTUBE else 2200,
            max_hashtags=30 if platform == Platform.INSTAGRAM else None,
        )

    @classmethod
    def reset(cls) -> None:
        with cls._lock:
            cls.ledger.clear()
            cls._attempts.clear()

    # --- auth (dry-run accounts never do real OAuth) --------------------------------------------
    def authorization_url(
        self, state: str, code_challenge: str, redirect_uri: str, scopes: list[str] | None = None
    ) -> str:
        return f"{redirect_uri}?code=mock-code&state={state}"

    def exchange_code(self, code: str, code_verifier: str, redirect_uri: str) -> TokenSet:
        return TokenSet(
            access_token=f"mock-access-{uuid7().hex[:8]}",
            refresh_token="mock-refresh",  # noqa: S106 - fake token for dry-run
            access_expires_at=utcnow() + timedelta(hours=1),
        )

    def refresh(self, tokens: TokenSet) -> TokenSet:
        return TokenSet(
            access_token=f"mock-access-{uuid7().hex[:8]}",
            refresh_token=tokens.refresh_token,
            access_expires_at=utcnow() + timedelta(hours=1),
        )

    def account_info(self, tokens: TokenSet) -> AccountInfo:
        return AccountInfo(
            external_id=f"mock-{self.platform.value}", handle=f"demo_{self.platform}"
        )

    # --- publishing -------------------------------------------------------------------------
    def _maybe_fail(self, ctx: PublishContext, stage: str) -> None:
        spec: dict[str, Any] = ctx.options.get("mock") or {}
        if not spec.get("fail") or spec.get("stage", "publish") != stage:
            return
        key = f"{ctx.idempotency_key}:{stage}"
        with self._lock:
            self._attempts[key] += 1
            n = self._attempts[key]
        if n <= int(spec.get("times", 10**9)):
            err = _ERRORS[spec["fail"]]
            kw: dict[str, Any] = {"code": f"mock_{spec['fail']}"}
            if spec["fail"] == "rate_limited":
                kw["retry_at"] = utcnow() + timedelta(minutes=int(spec.get("retry_minutes", 60)))
            raise err(f"simulated {spec['fail']} failure", **kw)

    def preflight(self, ctx: PublishContext) -> Preflight:
        self._maybe_fail(ctx, "preflight")
        return Preflight(ok=True, info={"mock": True})

    def publish(self, ctx: PublishContext, save: Checkpointer) -> PublishResult:
        rid = f"dry-{self.platform.value}-{ctx.idempotency_key[:12]}"
        if ctx.checkpoint.get("remote_id"):  # already published in an earlier attempt
            rid = str(ctx.checkpoint["remote_id"])
            return PublishResult(remote_id=rid, url=self._url(rid))
        if ctx.checkpoint.get("phase") == "publish_requested":
            # Reconcile before repeating: ask the "platform" whether the publish went through.
            with self._lock:
                done = self.ledger[ctx.idempotency_key] > 0
            if done:
                save("published", {"remote_id": rid})
                return PublishResult(remote_id=rid, url=self._url(rid))
        self._maybe_fail(ctx, "upload")
        save("uploaded", {"upload_id": f"up-{ctx.idempotency_key[:8]}"})
        self._maybe_fail(ctx, "publish")
        save("publish_requested", {})
        with self._lock:
            self.ledger[ctx.idempotency_key] += 1
        self._maybe_crash(ctx, "after_remote")
        save("published", {"remote_id": rid})
        return PublishResult(remote_id=rid, url=self._url(rid))

    def _maybe_crash(self, ctx: PublishContext, point: str) -> None:
        spec: dict[str, Any] = ctx.options.get("mock") or {}
        if spec.get("crash") != point:
            return
        key = f"{ctx.idempotency_key}:crash:{point}"
        with self._lock:
            self._attempts[key] += 1
            n = self._attempts[key]
        if n <= int(spec.get("times", 1)):
            raise SimulatedCrash(point)

    def _url(self, rid: str) -> str:
        return f"dryrun://{self.platform.value}/{rid}"

    def verify(self, ctx: PublishContext, remote_id: str) -> Verification:
        self._maybe_fail(ctx, "verify")
        return Verification(live=True, url=self._url(remote_id), status="live")

    def delete(self, ctx: PublishContext, remote_id: str) -> None:
        return None

    def post_comment(self, ctx: PublishContext, remote_id: str, text: str) -> str | None:
        if not self.capabilities.first_comment:
            return None
        return f"dry-comment-{remote_id[-6:]}"

    def account_stats(self, tokens: TokenSet, external_id: str) -> dict[str, Any]:
        seed = sum(ord(c) for c in external_id)
        return {"followers": 1000 + seed * 13 % 50000, "simulated": True}

    def fetch_metrics(self, tokens: TokenSet, remote_ids: list[str]) -> list[MetricSnapshot]:
        out = []
        for rid in remote_ids:
            seed = sum(ord(c) for c in rid)
            out.append(
                MetricSnapshot(
                    remote_id=rid,
                    views=1000 + seed * 7 % 9000,
                    likes=50 + seed % 400,
                    comments=seed % 60,
                    shares=seed % 90,
                    saves=seed % 40,
                    watch_time_s=float(seed % 5000),
                )
            )
        return out
