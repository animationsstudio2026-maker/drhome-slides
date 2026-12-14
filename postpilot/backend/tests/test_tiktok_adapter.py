"""TikTok adapter contract tests (respx). No real TikTok endpoint is ever called."""

from __future__ import annotations

import json
import os
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
import respx

from app.core.timeutil import utcnow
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
from app.platforms.mock import SimulatedCrash
from app.platforms.tiktok import API, MB, TOKEN_URL, TikTokAdapter, chunk_plan

UPLOAD = "https://open-upload.tiktokapis.com/upload/?upload_id=u1"
SETTINGS = {"privacy_level": "PUBLIC_TO_EVERYONE", "music_consent": True, "allow_comment": True}
CREATOR = {
    "creator_username": "brand",
    "creator_nickname": "Brand",
    "privacy_level_options": ["PUBLIC_TO_EVERYONE", "SELF_ONLY"],
    "comment_disabled": False,
    "duet_disabled": False,
    "stitch_disabled": False,
    "max_video_post_duration_sec": 600,
}


def ok(data: dict[str, Any]) -> httpx.Response:
    return httpx.Response(200, json={"data": data, "error": {"code": "ok", "message": ""}})


def err(status: int, code: str, msg: str = "") -> httpx.Response:
    return httpx.Response(status, json={"data": {}, "error": {"code": code, "message": msg}})


class FakeTikTok:
    def __init__(self) -> None:
        self.inits: list[dict[str, Any]] = []
        self.received = 0
        self.size = 0
        self.puts: list[str] = []
        self.crash_on_put: int | None = None
        self.final = {"status": "PUBLISH_COMPLETE", "publicaly_available_post_id": [7311]}
        self.polls_left = 1
        self.posted = 0

    def init(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.inits.append({"path": request.url.path, **body})
        self.size = body.get("source_info", {}).get("video_size", 0)
        self.received = 0
        n = len(self.inits)
        return ok({"publish_id": f"v_pub_file~{n}", "upload_url": UPLOAD})

    def put(self, request: httpx.Request) -> httpx.Response:
        cr = request.headers["content-range"]
        self.puts.append(cr)
        start, end = cr.removeprefix("bytes ").split("/")[0].split("-")
        assert int(start) == self.received, "client must resume where TikTok is"
        assert len(request.content) == int(end) - int(start) + 1
        self.received = int(end) + 1
        if self.crash_on_put == len(self.puts):
            raise SimulatedCrash("worker died after the chunk landed")
        return httpx.Response(201 if self.received >= self.size else 206)

    def status(self, request: httpx.Request) -> httpx.Response:
        pid = json.loads(request.content)["publish_id"]
        assert pid == f"v_pub_file~{len(self.inits)}"
        if self.size and self.received < self.size:
            return ok({"status": "PROCESSING_UPLOAD", "uploaded_bytes": self.received})
        if self.polls_left > 0:
            self.polls_left -= 1
            return ok({"status": "PROCESSING_UPLOAD", "uploaded_bytes": self.received})
        self.posted = 1
        return ok(self.final)


def routes(m: respx.MockRouter, t: FakeTikTok) -> None:
    m.post(f"{API}/v2/post/publish/creator_info/query/").mock(return_value=ok(CREATOR))
    m.post(url__regex=rf"^{API}/v2/post/publish/(inbox/)?video/init/").mock(side_effect=t.init)
    m.post(f"{API}/v2/post/publish/content/init/").mock(side_effect=t.init)
    m.post(f"{API}/v2/post/publish/status/fetch/").mock(side_effect=t.status)
    m.put(url__startswith="https://open-upload.tiktokapis.com/").mock(side_effect=t.put)


@pytest.fixture
def tt() -> TikTokAdapter:
    a = TikTokAdapter(sleep=lambda s: None)
    a.client_key, a.client_secret = "ck", "cs"
    a.chunk_size = 5 * MB
    a.video_source = "file"
    a.poll_s, a.max_wait_s = 1.0, 10.0
    return a


@pytest.fixture
def clip(tmp_path: Path) -> Path:
    p = tmp_path / "v.mp4"
    p.write_bytes(os.urandom(12 * MB + 123))  # 2 chunks of 5 MB, last one 7 MB
    return p


def make_ctx(
    media: list[MediaRef],
    *,
    settings: dict[str, Any] | None = None,
    mode: str = "live",
    checkpoint: dict[str, Any] | None = None,
    **opts: Any,
) -> PublishContext:
    return PublishContext(
        publication_id="p1",
        idempotency_key="k1",
        tokens=TokenSet(access_token="tok"),
        account=AccountInfo(
            external_id="oid",
            handle="brand",
            meta={"mode": mode, "post_settings": SETTINGS if settings is None else settings},
        ),
        media=media,
        title="Title",
        caption="Hello #fyp",
        options=opts,
        checkpoint=checkpoint or {},
    )


def vid(clip: Path) -> MediaRef:
    return MediaRef(kind="video", path=str(clip), size=clip.stat().st_size, duration_ms=20_000)


def saver(ctx: PublishContext) -> tuple[list[str], Any]:
    phases: list[str] = []

    def save(phase: str, data: dict[str, Any]) -> None:
        phases.append(phase)
        ctx.checkpoint = {**ctx.checkpoint, **data, "phase": phase}

    return phases, save


# --- units ---------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("size", "pref", "expected"),
    [
        (3 * MB, 10 * MB, (3 * MB, 1)),
        (12 * MB + 1, 5 * MB, (5 * MB, 2)),
        (30 * MB, 10 * MB, (10 * MB, 3)),
        (200 * MB, 100 * MB, (64 * MB, 3)),
        (6 * MB, 10 * MB, (6 * MB, 1)),
    ],
)
def test_chunk_plan(size: int, pref: int, expected: tuple[int, int]) -> None:
    assert chunk_plan(size, pref) == expected


def test_oauth(tt: TikTokAdapter) -> None:
    url = tt.authorization_url("st", "c", "https://pp.example/cb", ["video.publish"])
    q = parse_qs(urlparse(url).query)
    assert q["client_key"] == ["ck"] and q["scope"] == ["video.publish"] and q["state"] == ["st"]
    tok = {
        "access_token": "act",
        "refresh_token": "rft",
        "expires_in": 86400,
        "refresh_expires_in": 31536000,
        "open_id": "oid",
        "scope": "user.info.basic,video.publish",
    }
    with respx.mock() as m:
        r = m.post(TOKEN_URL).respond(200, json=tok)
        ts = tt.exchange_code("code", "", "https://pp.example/cb")
        assert parse_qs(r.calls[0].request.content.decode())["grant_type"] == ["authorization_code"]
        assert ts.refresh_token == "rft" and ts.scopes == ["user.info.basic", "video.publish"]
        r.respond(200, json={**tok, "access_token": "act2", "refresh_token": "rft2"})
        new = tt.refresh(ts)
    assert new.access_token == "act2" and new.refresh_token == "rft2"
    with respx.mock() as m:
        m.post(TOKEN_URL).respond(
            400, json={"error": "invalid_grant", "error_description": "Refresh token is invalid"}
        )
        with pytest.raises(AuthError):
            tt.refresh(ts)


def test_account_info(tt: TikTokAdapter) -> None:
    with respx.mock() as m:
        m.get(url__startswith=f"{API}/v2/user/info/").mock(
            return_value=ok({"user": {"open_id": "oid", "username": "brand", "display_name": "B"}})
        )
        info = tt.account_info(TokenSet(access_token="t"))
    assert info.external_id == "oid" and info.handle == "brand"


# --- publishing ----------------------------------------------------------------------------------
def test_direct_post_video(tt: TikTokAdapter, clip: Path) -> None:
    t = FakeTikTok()
    ctx = make_ctx([vid(clip)])
    phases, save = saver(ctx)
    with respx.mock(assert_all_called=False) as m:
        routes(m, t)
        assert tt.preflight(ctx).ok
        res = tt.publish(ctx, save)
    assert res.remote_id == "7311" and res.url == "https://www.tiktok.com/@brand/video/7311"
    init = t.inits[0]
    assert init["path"] == "/v2/post/publish/video/init/"
    assert init["source_info"] == {
        "source": "FILE_UPLOAD",
        "video_size": 12 * MB + 123,
        "chunk_size": 5 * MB,
        "total_chunk_count": 2,
    }
    pi = init["post_info"]
    assert pi["privacy_level"] == "PUBLIC_TO_EVERYONE" and pi["title"] == "Hello #fyp"
    assert pi["disable_comment"] is False and pi["disable_duet"] is True
    assert t.puts == [
        f"bytes 0-{5 * MB - 1}/{12 * MB + 123}",
        f"bytes {5 * MB}-{12 * MB + 122}/{12 * MB + 123}",
    ]
    assert phases == ["init", "chunk", "chunk", "uploaded", "published"]


def test_crash_after_last_chunk_never_reinits(tt: TikTokAdapter, clip: Path) -> None:
    t = FakeTikTok()
    t.crash_on_put = 2  # the last chunk lands, then the worker dies before saving
    ctx = make_ctx([vid(clip)])
    _, save = saver(ctx)
    with respx.mock(assert_all_called=False) as m:
        routes(m, t)
        with pytest.raises(SimulatedCrash):
            tt.publish(ctx, save)
        res = tt.publish(ctx, save)
    assert res.remote_id == "7311" and len(t.inits) == 1 and len(t.puts) == 2


def test_crash_mid_upload_resumes_at_tiktoks_offset(tt: TikTokAdapter, clip: Path) -> None:
    t = FakeTikTok()
    t.crash_on_put = 1
    ctx = make_ctx([vid(clip)])
    _, save = saver(ctx)
    with respx.mock(assert_all_called=False) as m:
        routes(m, t)
        with pytest.raises(SimulatedCrash):
            tt.publish(ctx, save)
        tt.publish(ctx, save)
    assert len(t.inits) == 1 and len(t.puts) == 2  # chunk 1 not sent twice


def test_stale_upload_url_starts_over(tt: TikTokAdapter, clip: Path) -> None:
    t = FakeTikTok()
    t.crash_on_put = 1
    ctx = make_ctx([vid(clip)])
    _, save = saver(ctx)
    with respx.mock(assert_all_called=False) as m:
        routes(m, t)
        with pytest.raises(SimulatedCrash):
            tt.publish(ctx, save)
        ctx.checkpoint["init_at"] = (utcnow() - timedelta(hours=2)).isoformat()
        res = tt.publish(ctx, save)
    assert res.remote_id == "7311" and len(t.inits) == 2  # old publish never completed


def test_inbox_mode_uploads_a_draft(tt: TikTokAdapter, clip: Path) -> None:
    t = FakeTikTok()
    t.final = {"status": "SEND_TO_USER_INBOX"}
    ctx = make_ctx([vid(clip)], mode="inbox", settings={})  # no settings needed for drafts
    _, save = saver(ctx)
    with respx.mock(assert_all_called=False) as m:
        routes(m, t)
        assert tt.preflight(ctx).ok
        res = tt.publish(ctx, save)
        assert tt.verify(ctx, res.remote_id).live
    assert t.inits[0]["path"] == "/v2/post/publish/inbox/video/init/"
    assert "post_info" not in t.inits[0] and res.remote_id == "v_pub_file~1"


def test_photo_post(tt: TikTokAdapter) -> None:
    t = FakeTikTok()
    imgs = [
        MediaRef(kind="image", url=f"https://media.example.com/{i}.jpg", mime="image/jpeg")
        for i in range(3)
    ]
    ctx = make_ctx(imgs)
    _, save = saver(ctx)
    with respx.mock(assert_all_called=False) as m:
        routes(m, t)
        tt.preflight(ctx)
        tt.publish(ctx, save)
    body = t.inits[0]
    assert body["media_type"] == "PHOTO" and body["post_mode"] == "DIRECT_POST"
    assert body["source_info"]["source"] == "PULL_FROM_URL"
    assert len(body["source_info"]["photo_images"]) == 3
    assert (
        body["post_info"]["title"] == "Title" and body["post_info"]["description"] == "Hello #fyp"
    )


def test_private_post_verifies_without_public_id(tt: TikTokAdapter, clip: Path) -> None:
    t = FakeTikTok()
    t.final = {"status": "PUBLISH_COMPLETE"}
    ctx = make_ctx([vid(clip)], settings={**SETTINGS, "privacy_level": "SELF_ONLY"})
    _, save = saver(ctx)
    with respx.mock(assert_all_called=False) as m:
        routes(m, t)
        res = tt.publish(ctx, save)
        v = tt.verify(ctx, res.remote_id)
    assert res.status == "processing" and v.live and v.url is None


def test_public_id_after_moderation_updates_remote_id(tt: TikTokAdapter, clip: Path) -> None:
    t = FakeTikTok()
    t.final = {"status": "PUBLISH_COMPLETE"}
    ctx = make_ctx([vid(clip)])
    _, save = saver(ctx)
    with respx.mock(assert_all_called=False) as m:
        routes(m, t)
        res = tt.publish(ctx, save)
        assert not tt.verify(ctx, res.remote_id).live  # still in moderation
        t.final = {"status": "PUBLISH_COMPLETE", "publicaly_available_post_id": [99]}
        v = tt.verify(ctx, res.remote_id)
    assert v.live and v.raw["remote_id"] == "99" and v.url and v.url.endswith("/video/99")


def test_settings_are_required_and_checked(tt: TikTokAdapter, clip: Path) -> None:
    with respx.mock(assert_all_called=False) as m:
        routes(m, FakeTikTok())
        with pytest.raises(PermanentError) as ei:
            tt.preflight(make_ctx([vid(clip)], settings={}))
        assert ei.value.code == "tiktok_settings_required"
        with pytest.raises(PermanentError) as ei:
            tt.preflight(make_ctx([vid(clip)], settings={**SETTINGS, "music_consent": False}))
        assert ei.value.code == "tiktok_settings_required"
        bad = {**SETTINGS, "privacy_level": "FOLLOWER_OF_CREATOR"}  # not offered by creator
        with pytest.raises(PermanentError) as ei:
            tt.preflight(make_ctx([vid(clip)], settings=bad))
        assert ei.value.code == "tiktok_privacy_not_allowed"
        # per-post options override the account's saved settings
        assert tt.preflight(make_ctx([vid(clip)], settings={}, **SETTINGS)).ok
        long = MediaRef(kind="video", path=str(clip), duration_ms=700_000)
        with pytest.raises(PermanentError) as ei:
            tt.preflight(make_ctx([long]))
        assert ei.value.code == "tiktok_too_long"


@pytest.mark.parametrize(
    ("resp", "kind"),
    [
        (err(429, "rate_limit_exceeded"), RateLimitedError),
        (err(403, "spam_risk_too_many_posts"), RateLimitedError),
        (err(403, "reached_active_user_cap"), RateLimitedError),
        (err(401, "access_token_invalid"), AuthError),
        (err(403, "unaudited_client_can_only_post_to_private_accounts"), PermanentError),
        (err(500, "internal_error"), TransientError),
        (err(400, "invalid_params"), PermanentError),
    ],
)
def test_error_classification(
    tt: TikTokAdapter, clip: Path, resp: httpx.Response, kind: type[Exception]
) -> None:
    with respx.mock() as m:
        m.post(f"{API}/v2/post/publish/video/init/").mock(return_value=resp)
        ctx = make_ctx([vid(clip)])
        with pytest.raises(kind):
            tt.publish(ctx, lambda *_: None)


def test_failed_processing_is_permanent(tt: TikTokAdapter, clip: Path) -> None:
    t = FakeTikTok()
    t.final = {"status": "FAILED", "fail_reason": "duration_check_failed"}
    ctx = make_ctx([vid(clip)])
    _, save = saver(ctx)
    with respx.mock(assert_all_called=False) as m:
        routes(m, t)
        with pytest.raises(PermanentError, match="duration_check_failed"):
            tt.publish(ctx, save)


def test_no_comments_no_delete_metrics(tt: TikTokAdapter, clip: Path) -> None:
    ctx = make_ctx([vid(clip)])
    with pytest.raises(PermanentError):
        tt.delete(ctx, "1")
    assert not tt.capabilities.first_comment
    with respx.mock() as m:
        m.post(url__startswith=f"{API}/v2/video/query/").mock(
            return_value=ok({"videos": [{"id": "7311", "view_count": 50, "like_count": 4}]})
        )
        snap = tt.fetch_metrics(TokenSet(access_token="t", scopes=["video.list"]), ["7311"])
    assert snap[0].views == 50 and snap[0].likes == 4
    assert tt.fetch_metrics(TokenSet(access_token="t", scopes=["video.publish"]), ["1"]) == []
