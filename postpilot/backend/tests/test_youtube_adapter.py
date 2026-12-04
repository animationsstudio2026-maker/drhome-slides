"""YouTube adapter contract tests (respx). No real Google endpoint is ever called."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

import httpx
import pytest
import respx

from app.platforms.base import (
    AccountInfo,
    AuthError,
    MediaRef,
    PermanentError,
    PublishContext,
    RateLimitedError,
    TokenSet,
    TransientError,
)
from app.platforms.youtube import (
    API,
    SCOPE_FORCE_SSL,
    TOKEN_URL,
    UPLOAD_URL,
    YouTubeAdapter,
    next_quota_reset,
)

SESSION = f"{UPLOAD_URL}?uploadType=resumable&upload_id=sess-1"
CHUNK = 256 * 1024


class FakeUploadServer:
    """Stateful stand-in for Google's resumable upload endpoint."""

    def __init__(self, total: int, *, drop_chunk: int | None = None) -> None:
        self.total = total
        self.received = 0
        self.sessions = 0
        self.data_puts = 0
        self.drop_chunk = drop_chunk  # 1-based chunk number to cut the connection on
        self.metadata: dict[str, Any] = {}
        self.gone = False
        self.video = {"id": "vid123", "status": {"uploadStatus": "uploaded"}}

    def start(self, request: httpx.Request) -> httpx.Response:
        self.sessions += 1
        self.metadata = json.loads(request.content)
        assert request.headers["x-upload-content-length"] == str(self.total)
        return httpx.Response(200, headers={"Location": SESSION})

    def put(self, request: httpx.Request) -> httpx.Response:
        if self.gone:
            return httpx.Response(404)
        cr = request.headers["content-range"]
        if cr.startswith("bytes */"):
            if self.received >= self.total:
                return httpx.Response(200, json=self.video)
            return self._partial()
        self.data_puts += 1
        if self.drop_chunk == self.data_puts:
            self.drop_chunk = None
            raise httpx.ConnectError("connection reset", request=request)
        span, _, total = cr.removeprefix("bytes ").partition("/")
        start, _, end = span.partition("-")
        assert int(total) == self.total
        assert int(start) == self.received, "client must resume exactly where the server is"
        self.received = int(end) + 1
        if self.received >= self.total:
            return httpx.Response(201, json=self.video)
        return self._partial()

    def _partial(self) -> httpx.Response:
        headers = {"Range": f"bytes=0-{self.received - 1}"} if self.received else {}
        return httpx.Response(308, headers=headers)


@pytest.fixture
def clip(tmp_path: Path) -> Path:
    p = tmp_path / "clip.mp4"
    p.write_bytes(os.urandom(CHUNK * 2 + 1000))  # 3 chunks
    return p


def make_ctx(clip: Path, checkpoint: dict[str, Any] | None = None, **opts: Any) -> PublishContext:
    return PublishContext(
        publication_id="p1",
        idempotency_key="k1",
        tokens=TokenSet(access_token="at", scopes=[SCOPE_FORCE_SSL]),
        account=AccountInfo(external_id="UC1", handle="@me"),
        media=[
            MediaRef(
                kind="video",
                path=str(clip),
                size=clip.stat().st_size,
                duration_ms=30_000,
                width=1080,
                height=1920,
            )
        ],
        title="My <first> Short",
        caption="Hello #shorts",
        options=opts,
        checkpoint=checkpoint or {},
    )


@pytest.fixture
def yt() -> YouTubeAdapter:
    a = YouTubeAdapter()
    a.chunk_size = CHUNK
    a.client_id, a.client_secret = "cid", "csecret"
    return a


def saver() -> tuple[list[tuple[str, dict[str, Any]]], Any]:
    saved: list[tuple[str, dict[str, Any]]] = []
    return saved, lambda phase, data: saved.append((phase, dict(data)))


def routes(m: respx.MockRouter, server: FakeUploadServer) -> None:
    m.post(url__startswith=UPLOAD_URL).mock(side_effect=server.start)
    m.put(url__startswith=UPLOAD_URL).mock(side_effect=server.put)


# --- OAuth ---------------------------------------------------------------------------------------
def test_authorization_url_uses_pkce_offline_and_scopes(yt: YouTubeAdapter) -> None:
    url = yt.authorization_url("st", "chal", "https://pp.example/cb", ["s1", "s2"])
    q = parse_qs(urlparse(url).query)
    assert q["code_challenge"] == ["chal"] and q["code_challenge_method"] == ["S256"]
    assert q["access_type"] == ["offline"] and q["prompt"] == ["consent"]
    assert q["scope"] == ["s1 s2"] and q["state"] == ["st"]


@respx.mock
def test_exchange_and_refresh(yt: YouTubeAdapter) -> None:
    route = respx.post(TOKEN_URL)
    route.side_effect = [
        httpx.Response(
            200,
            json={"access_token": "a1", "refresh_token": "r1", "expires_in": 3600, "scope": "x y"},
        ),
        httpx.Response(200, json={"access_token": "a2", "expires_in": 3600}),
    ]
    t = yt.exchange_code("code", "verifier", "https://pp.example/cb")
    assert t.refresh_token == "r1" and t.scopes == ["x", "y"]
    form = parse_qs(route.calls[0].request.content.decode())
    assert form["code_verifier"] == ["verifier"] and form["grant_type"] == ["authorization_code"]
    t2 = yt.refresh(t)
    assert t2.access_token == "a2" and t2.refresh_token == "r1"  # kept: Google omits it on refresh
    assert t2.scopes == ["x", "y"]


@respx.mock
def test_refresh_invalid_grant_is_auth_error(yt: YouTubeAdapter) -> None:
    respx.post(TOKEN_URL).respond(400, json={"error": "invalid_grant", "error_description": "bad"})
    with pytest.raises(AuthError):
        yt.refresh(TokenSet(access_token="a", refresh_token="r"))


@respx.mock
def test_account_info(yt: YouTubeAdapter) -> None:
    respx.get(f"{API}/channels").respond(
        200,
        json={
            "items": [
                {
                    "id": "UC9",
                    "snippet": {
                        "title": "Wealthy",
                        "customUrl": "@wealthy",
                        "thumbnails": {"default": {"url": "https://img/a.jpg"}},
                    },
                    "contentDetails": {"relatedPlaylists": {"uploads": "UU9"}},
                }
            ]
        },
    )
    info = yt.account_info(TokenSet(access_token="a"))
    assert (info.external_id, info.handle, info.meta["uploads_playlist"]) == (
        "UC9",
        "@wealthy",
        "UU9",
    )


@respx.mock
def test_account_without_channel(yt: YouTubeAdapter) -> None:
    respx.get(f"{API}/channels").respond(200, json={"items": []})
    with pytest.raises(PermanentError):
        yt.account_info(TokenSet(access_token="a"))


# --- upload ------------------------------------------------------------------------------------
def test_upload_happy_path(yt: YouTubeAdapter, clip: Path) -> None:
    server = FakeUploadServer(clip.stat().st_size)
    saved, save = saver()
    with respx.mock(assert_all_called=False) as m:
        routes(m, server)
        res = yt.publish(make_ctx(clip, privacy="unlisted", tags=["a"]), save)
    assert res.remote_id == "vid123" and res.url == "https://www.youtube.com/shorts/vid123"
    assert [p for p, _ in saved] == ["session_created", "uploaded"]
    assert saved[0][1]["upload_url"] == SESSION
    assert server.sessions == 1 and server.data_puts == 3
    meta = server.metadata
    assert meta["snippet"]["title"] == "My ‹first› Short"  # '<' and '>' are rejected
    assert meta["status"]["privacyStatus"] == "unlisted"
    assert meta["status"]["selfDeclaredMadeForKids"] is False


def test_upload_resumes_after_connection_drop(yt: YouTubeAdapter, clip: Path) -> None:
    server = FakeUploadServer(clip.stat().st_size, drop_chunk=2)
    _, save = saver()
    with respx.mock(assert_all_called=False) as m:
        routes(m, server)
        res = yt.publish(make_ctx(clip), save)
    assert res.remote_id == "vid123"
    assert server.sessions == 1 and server.received == server.total


def test_crash_after_session_resumes_same_session(yt: YouTubeAdapter, clip: Path) -> None:
    """A worker died after 1 chunk; the next attempt continues the saved session."""
    server = FakeUploadServer(clip.stat().st_size)
    server.sessions = 1
    server.received = CHUNK
    cp = {"upload_url": SESSION, "size": server.total, "phase": "session_created"}
    _, save = saver()
    with respx.mock(assert_all_called=False) as m:
        routes(m, server)
        res = yt.publish(make_ctx(clip, cp), save)
    assert res.remote_id == "vid123"
    assert server.sessions == 1  # no new session
    assert server.data_puts == 2  # only the remaining chunks


def test_reconcile_finished_upload_never_reuploads(yt: YouTubeAdapter, clip: Path) -> None:
    """Crash after the last byte but before we recorded the id: the session returns the video."""
    server = FakeUploadServer(clip.stat().st_size)
    server.sessions = 1
    server.received = server.total
    cp = {"upload_url": SESSION, "size": server.total, "phase": "session_created"}
    saved, save = saver()
    with respx.mock(assert_all_called=False) as m:
        routes(m, server)
        res = yt.publish(make_ctx(clip, cp), save)
    assert res.remote_id == "vid123"
    assert server.data_puts == 0 and server.sessions == 1
    assert saved == [("uploaded", {"remote_id": "vid123"})]


def test_expired_session_starts_a_new_one(yt: YouTubeAdapter, clip: Path) -> None:
    server = FakeUploadServer(clip.stat().st_size)
    server.gone = True
    cp = {"upload_url": SESSION, "size": server.total}
    with respx.mock(assert_all_called=False) as m:
        m.post(url__startswith=UPLOAD_URL).mock(side_effect=server.start)

        def put(req: httpx.Request) -> httpx.Response:
            server.gone = False if server.sessions else server.gone
            return server.put(req)

        m.put(url__startswith=UPLOAD_URL).mock(side_effect=put)
        res = yt.publish(make_ctx(clip, cp), saver()[1])
    assert res.remote_id == "vid123" and server.sessions == 1


def test_already_published_checkpoint_skips_everything(yt: YouTubeAdapter, clip: Path) -> None:
    with respx.mock(assert_all_called=True):
        res = yt.publish(make_ctx(clip, {"remote_id": "v9"}), saver()[1])
    assert res.remote_id == "v9"


def _yt_error(status: int, reason: str, **headers: str) -> httpx.Response:
    return httpx.Response(
        status,
        headers=headers,
        json={"error": {"code": status, "message": reason, "errors": [{"reason": reason}]}},
    )


@pytest.mark.parametrize(
    ("response", "exc", "code"),
    [
        (_yt_error(403, "quotaExceeded"), RateLimitedError, "youtube_quotaExceeded"),
        (_yt_error(400, "uploadLimitExceeded"), RateLimitedError, "youtube_uploadLimitExceeded"),
        (_yt_error(403, "rateLimitExceeded"), RateLimitedError, "youtube_rateLimitExceeded"),
        (_yt_error(401, "authError"), AuthError, "youtube_authError"),
        (_yt_error(403, "insufficientPermissions"), AuthError, "youtube_insufficientPermissions"),
        (_yt_error(400, "invalidTitle"), PermanentError, "youtube_invalidTitle"),
        (_yt_error(401, "youtubeSignupRequired"), PermanentError, "youtube_youtubeSignupRequired"),
        (_yt_error(503, "backendError"), TransientError, "youtube_backendError"),
        (httpx.Response(429, headers={"Retry-After": "120"}), RateLimitedError, None),
    ],
)
def test_error_classification(
    yt: YouTubeAdapter, clip: Path, response: httpx.Response, exc: type[Exception], code: str | None
) -> None:
    with respx.mock(assert_all_called=False) as m:
        m.post(url__startswith=UPLOAD_URL).mock(return_value=response)
        with pytest.raises(exc) as info:
            yt.publish(make_ctx(clip), saver()[1])
    if code:
        assert info.value.code == code  # type: ignore[attr-defined]


def test_quota_exhaustion_defers_to_next_pacific_midnight(yt: YouTubeAdapter, clip: Path) -> None:
    with respx.mock(assert_all_called=False) as m:
        m.post(url__startswith=UPLOAD_URL).mock(return_value=_yt_error(403, "quotaExceeded"))
        with pytest.raises(RateLimitedError) as info:
            yt.publish(make_ctx(clip), saver()[1])
    at = info.value.retry_at
    assert at is not None
    local = at.astimezone(ZoneInfo("America/Los_Angeles"))
    assert (local.hour, local.minute) == (0, 2)


@pytest.mark.parametrize(
    ("now", "expected_utc_hour"),
    [
        (datetime(2027, 3, 13, 20, 0, tzinfo=UTC), 8),  # PST night before spring-forward
        (datetime(2027, 3, 14, 20, 0, tzinfo=UTC), 7),  # PDT
        (datetime(2027, 11, 7, 20, 0, tzinfo=UTC), 8),  # after fall-back
    ],
)
def test_next_quota_reset_is_dst_safe(now: datetime, expected_utc_hour: int) -> None:
    assert next_quota_reset(now).hour == expected_utc_hour


def test_preflight_rejects_long_video(yt: YouTubeAdapter, clip: Path) -> None:
    ctx = make_ctx(clip)
    ctx.media[0].duration_ms = 200_000
    with pytest.raises(PermanentError):
        yt.preflight(ctx)
    ctx.options["allow_long"] = True
    assert yt.preflight(ctx).ok


def test_preflight_warns_on_landscape(yt: YouTubeAdapter, clip: Path) -> None:
    ctx = make_ctx(clip)
    ctx.media[0].width, ctx.media[0].height = 1920, 1080
    assert yt.preflight(ctx).info["warnings"]


# --- verify / comment / delete / metrics ----------------------------------------------------------
@respx.mock
def test_verify_live_and_locked_private(yt: YouTubeAdapter, clip: Path) -> None:
    respx.get(f"{API}/videos").respond(
        200,
        json={
            "items": [
                {"id": "v", "status": {"uploadStatus": "processed", "privacyStatus": "private"}}
            ]
        },
    )
    v = yt.verify(make_ctx(clip), "v")
    assert v.live and v.url == "https://www.youtube.com/shorts/v"
    assert v.raw["locked_private"] is True


@respx.mock
def test_verify_rejected_is_permanent(yt: YouTubeAdapter, clip: Path) -> None:
    respx.get(f"{API}/videos").respond(
        200,
        json={
            "items": [
                {"id": "v", "status": {"uploadStatus": "rejected", "rejectionReason": "duplicate"}}
            ]
        },
    )
    with pytest.raises(PermanentError, match="duplicate"):
        yt.verify(make_ctx(clip), "v")


@respx.mock
def test_first_comment(yt: YouTubeAdapter, clip: Path) -> None:
    route = respx.post(f"{API}/commentThreads").respond(200, json={"id": "c1"})
    assert yt.post_comment(make_ctx(clip), "v", "Link in bio") == "c1"
    body = json.loads(route.calls[0].request.content)
    assert body["snippet"]["videoId"] == "v"
    assert body["snippet"]["topLevelComment"]["snippet"]["textOriginal"] == "Link in bio"


def test_first_comment_needs_force_ssl_scope(yt: YouTubeAdapter, clip: Path) -> None:
    ctx = make_ctx(clip)
    ctx.tokens.scopes = ["https://www.googleapis.com/auth/youtube.upload"]
    with pytest.raises(AuthError):
        yt.post_comment(ctx, "v", "hi")


@respx.mock
def test_delete_and_metrics(yt: YouTubeAdapter, clip: Path) -> None:
    respx.delete(f"{API}/videos").respond(204)
    yt.delete(make_ctx(clip), "v")
    respx.get(f"{API}/videos").respond(
        200,
        json={
            "items": [
                {
                    "id": "v",
                    "statistics": {"viewCount": "10", "likeCount": "2", "commentCount": "1"},
                }
            ]
        },
    )
    (snap,) = yt.fetch_metrics(TokenSet(access_token="a"), ["v"])
    assert (snap.views, snap.likes, snap.comments) == (10, 2, 1)
