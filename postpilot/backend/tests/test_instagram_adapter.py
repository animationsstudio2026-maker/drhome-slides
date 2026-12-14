"""Instagram adapter contract tests (respx). No real Instagram endpoint is ever called."""

from __future__ import annotations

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
from app.platforms.instagram import (
    GRAPH,
    RUPLOAD,
    SCOPE_COMMENTS,
    SHORT_TOKEN_URL,
    InstagramAdapter,
    is_public_url,
)

V = "v25.0"
API = f"{GRAPH}/{V}"
PUBLIC = "https://media.example.com/clip.mp4?sig=1"


class FakeGraph:
    """Stateful stand-in for the Content Publishing API."""

    def __init__(self) -> None:
        self.containers: dict[str, dict[str, Any]] = {}
        self.polls_until_finished = 1
        self.published: list[dict[str, Any]] = []
        self.publish_calls = 0
        self.fail_publish_after_success = False
        self.quota_used = 0
        self.quota_total = 50
        self.uploads: list[httpx.Request] = []
        self.n = 0

    def create(self, request: httpx.Request) -> httpx.Response:
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        self.n += 1
        cid = f"c{self.n}"
        self.containers[cid] = {"form": form, "polls": 0, "status": "IN_PROGRESS"}
        return httpx.Response(200, json={"id": cid})

    def status(self, request: httpx.Request, cid: str) -> httpx.Response:
        c = self.containers[cid]
        if c["status"] == "IN_PROGRESS":
            c["polls"] += 1
            if c["polls"] >= self.polls_until_finished:
                c["status"] = "FINISHED"
        return httpx.Response(200, json={"status_code": c["status"], "status": ""})

    def publish(self, request: httpx.Request) -> httpx.Response:
        self.publish_calls += 1
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        c = self.containers[form["creation_id"]]
        assert c["status"] == "FINISHED", "publishing an unfinished or used container"
        c["status"] = "PUBLISHED"
        mid = f"m{len(self.published) + 1}"
        self.published.append(
            {
                "id": mid,
                "caption": c["form"].get("caption", ""),
                "timestamp": utcnow().strftime("%Y-%m-%dT%H:%M:%S+0000"),
            }
        )
        self.quota_used += 1
        if self.fail_publish_after_success:
            self.fail_publish_after_success = False
            raise httpx.ReadTimeout("lost the response", request=request)
        return httpx.Response(200, json={"id": mid})

    def media_list(self, request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": list(reversed(self.published))})

    def limit(self, request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "quota_usage": self.quota_used,
                        "config": {"quota_total": self.quota_total, "quota_duration": 86400},
                    }
                ]
            },
        )

    def upload(self, request: httpx.Request) -> httpx.Response:
        self.uploads.append(request)
        return httpx.Response(200, json={"success": True})


def routes(m: respx.MockRouter, g: FakeGraph) -> None:
    m.post(f"{API}/IG1/media").mock(side_effect=g.create)
    m.post(f"{API}/IG1/media_publish").mock(side_effect=g.publish)
    m.get(f"{API}/IG1/media").mock(side_effect=g.media_list)
    m.get(f"{API}/IG1/content_publishing_limit").mock(side_effect=g.limit)
    m.get(url__regex=rf"^{API}/(c\d+)\?").mock(
        side_effect=lambda req: g.status(req, req.url.path.rsplit("/", 1)[1])
    )
    m.post(url__startswith=RUPLOAD).mock(side_effect=g.upload)


@pytest.fixture
def ig() -> InstagramAdapter:
    a = InstagramAdapter(sleep=lambda s: None)
    a.app_id, a.app_secret = "appid", "appsecret"
    a.version = V
    a.upload_mode = "auto"
    a.poll_s, a.max_wait_s = 1.0, 10.0
    return a


def video(url: str | None = PUBLIC, path: str | None = None) -> MediaRef:
    return MediaRef(kind="video", url=url, path=path, size=1000, duration_ms=10_000)


def image(n: int) -> MediaRef:
    return MediaRef(kind="image", url=f"https://media.example.com/{n}.jpg", mime="image/jpeg")


def make_ctx(
    media: list[MediaRef], checkpoint: dict[str, Any] | None = None, **opts: Any
) -> PublishContext:
    return PublishContext(
        publication_id="p1",
        idempotency_key="k1",
        tokens=TokenSet(access_token="tok", scopes=["instagram_business_basic", SCOPE_COMMENTS]),
        account=AccountInfo(external_id="IG1", handle="me"),
        media=media,
        title=None,
        caption="Hello #reels",
        options=opts,
        checkpoint=checkpoint or {},
    )


def saver(ctx: PublishContext) -> tuple[list[str], Any]:
    """Like the engine: each save merges into the durable checkpoint."""
    phases: list[str] = []

    def save(phase: str, data: dict[str, Any]) -> None:
        phases.append(phase)
        ctx.checkpoint = {**ctx.checkpoint, **data, "phase": phase}

    return phases, save


# --- OAuth ---------------------------------------------------------------------------------------
def test_authorization_url(ig: InstagramAdapter) -> None:
    url = ig.authorization_url("st", "chal", "https://pp.example/cb", ["a", "b"])
    q = parse_qs(urlparse(url).query)
    assert url.startswith("https://www.instagram.com/oauth/authorize?")
    assert q["client_id"] == ["appid"] and q["scope"] == ["a,b"] and q["state"] == ["st"]
    assert q["response_type"] == ["code"]


def test_exchange_gets_long_lived_token(ig: InstagramAdapter) -> None:
    with respx.mock(assert_all_called=True) as m:
        short = m.post(SHORT_TOKEN_URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "access_token": "short",
                            "user_id": 42,
                            "permissions": "instagram_business_basic,"
                            "instagram_business_content_publish",
                        }
                    ]
                },
            )
        )
        long = m.get(f"{GRAPH}/access_token").mock(
            return_value=httpx.Response(
                200, json={"access_token": "long", "token_type": "bearer", "expires_in": 5183944}
            )
        )
        ts = ig.exchange_code("thecode#_", "verifier", "https://pp.example/cb")
    form = parse_qs(short.calls[0].request.content.decode())
    assert form["code"] == ["thecode"] and form["grant_type"] == ["authorization_code"]
    lq = parse_qs(long.calls[0].request.url.query.decode())
    assert lq["grant_type"] == ["ig_exchange_token"] and lq["access_token"] == ["short"]
    assert ts.access_token == "long" and ts.refresh_token is None
    assert ts.access_expires_at and ts.access_expires_at - utcnow() > timedelta(days=59)
    assert "instagram_business_content_publish" in ts.scopes


def test_refresh(ig: InstagramAdapter) -> None:
    with respx.mock() as m:
        r = m.get(f"{GRAPH}/refresh_access_token").mock(
            return_value=httpx.Response(200, json={"access_token": "new", "expires_in": 5184000})
        )
        ts = ig.refresh(TokenSet(access_token="old", scopes=["x"]))
    assert parse_qs(r.calls[0].request.url.query.decode())["grant_type"] == ["ig_refresh_token"]
    assert ts.access_token == "new" and ts.scopes == ["x"]


def test_refresh_of_dead_token_is_auth_error(ig: InstagramAdapter) -> None:
    err = {"error": {"message": "Error validating access token", "code": 190}}
    with respx.mock() as m:
        m.get(f"{GRAPH}/refresh_access_token").mock(return_value=httpx.Response(400, json=err))
        with pytest.raises(AuthError):
            ig.refresh(TokenSet(access_token="old"))


def test_account_info(ig: InstagramAdapter) -> None:
    me = {
        "user_id": "IG1",
        "username": "coolbrand",
        "name": "Cool Brand",
        "account_type": "BUSINESS",
        "profile_picture_url": "https://cdn.example/p.jpg",
    }
    with respx.mock() as m:
        m.get(f"{API}/me").mock(return_value=httpx.Response(200, json=me))
        info = ig.account_info(TokenSet(access_token="t"))
    assert info.external_id == "IG1" and info.handle == "coolbrand"
    me["account_type"] = "PERSONAL"
    with respx.mock() as m:
        m.get(f"{API}/me").mock(return_value=httpx.Response(200, json=me))
        with pytest.raises(PermanentError, match="professional"):
            ig.account_info(TokenSet(access_token="t"))


# --- publishing ----------------------------------------------------------------------------------
def test_reel_happy_path(ig: InstagramAdapter) -> None:
    g = FakeGraph()
    g.polls_until_finished = 3
    ctx = make_ctx([video()], share_to_feed=False, thumb_offset_ms=1500, ai_generated=True)
    phases, save = saver(ctx)
    with respx.mock(assert_all_called=False) as m:
        routes(m, g)
        assert ig.preflight(ctx).ok
        res = ig.publish(ctx, save)
    assert res.remote_id == "m1"
    assert phases == ["container_created", "publish_requested", "published"]
    form = g.containers["c1"]["form"]
    assert form["media_type"] == "REELS" and form["video_url"] == PUBLIC
    assert form["share_to_feed"] == "false" and form["thumb_offset"] == "1500"
    assert form["is_ai_generated"] == "true" and form["caption"] == "Hello #reels"
    assert g.publish_calls == 1


def test_private_media_url_uses_resumable_upload(ig: InstagramAdapter, tmp_path: Path) -> None:
    f = tmp_path / "v.mp4"
    f.write_bytes(b"x" * 1000)
    g = FakeGraph()
    ctx = make_ctx([video(url="http://localhost:8000/api/v1/files/a", path=str(f))])
    _, save = saver(ctx)
    with respx.mock(assert_all_called=False) as m:
        routes(m, g)
        ig.publish(ctx, save)
    form = g.containers["c1"]["form"]
    assert form["upload_type"] == "resumable" and "video_url" not in form
    up = g.uploads[0]
    assert str(up.url) == f"{RUPLOAD}/{V}/c1"
    assert up.headers["authorization"] == "OAuth tok" and up.headers["file_size"] == "1000"
    assert up.headers["offset"] == "0" and len(up.content) == 1000


def test_carousel(ig: InstagramAdapter) -> None:
    g = FakeGraph()
    ctx = make_ctx([image(1), image(2), video()])
    phases, save = saver(ctx)
    with respx.mock(assert_all_called=False) as m:
        routes(m, g)
        res = ig.publish(ctx, save)
    assert res.remote_id == "m1"
    assert [g.containers[c]["form"].get("is_carousel_item") for c in ("c1", "c2", "c3")] == [
        "true"
    ] * 3
    assert g.containers["c3"]["form"]["media_type"] == "VIDEO"
    parent = g.containers["c4"]["form"]
    assert parent["media_type"] == "CAROUSEL" and parent["children"] == "c1,c2,c3"
    assert phases[:3] == ["children"] * 3


def test_crash_mid_carousel_reuses_made_children(ig: InstagramAdapter) -> None:
    g = FakeGraph()
    ctx = make_ctx([image(1), image(2)])
    with respx.mock(assert_all_called=False) as m:
        routes(m, g)
        g.create(httpx.Request("POST", "x", content=b"is_carousel_item=true"))  # c1 from before
        ctx.checkpoint = {"children": ["c1"], "phase": "children"}
        _, save = saver(ctx)
        ig.publish(ctx, save)
    assert g.containers["c3"]["form"]["children"] == "c1,c2"  # only one new child made


def test_crash_after_publish_reconciles_without_reposting(ig: InstagramAdapter) -> None:
    g = FakeGraph()
    ctx = make_ctx([video()])
    _, save = saver(ctx)
    with respx.mock(assert_all_called=False) as m:
        routes(m, g)
        g.fail_publish_after_success = True  # published, but the response was lost
        res = ig.publish(ctx, save)
    assert res.remote_id == "m1" and g.publish_calls == 1


def test_resume_with_published_container_never_publishes_again(ig: InstagramAdapter) -> None:
    g = FakeGraph()
    ctx = make_ctx([video()])
    _, save = saver(ctx)
    with respx.mock(assert_all_called=False) as m:
        routes(m, g)
        ig.publish(ctx, save)
        # Simulate a crash before "published" was saved: same container, run again.
        cp = {k: v for k, v in ctx.checkpoint.items() if k != "remote_id"}
        ctx2 = make_ctx([video()], checkpoint={**cp, "phase": "publish_requested"})
        _, save2 = saver(ctx2)
        res = ig.publish(ctx2, save2)
    assert res.remote_id == "m1" and g.publish_calls == 1 and g.n == 1


def test_published_checkpoint_short_circuits(ig: InstagramAdapter) -> None:
    ctx = make_ctx([video()], checkpoint={"remote_id": "m9", "phase": "published"})
    with respx.mock(assert_all_mocked=True):
        assert ig.publish(ctx, lambda *_: None).remote_id == "m9"


def test_expired_container_is_recreated(ig: InstagramAdapter) -> None:
    g = FakeGraph()
    with respx.mock(assert_all_called=False) as m:
        routes(m, g)
        g.create(httpx.Request("POST", "x", content=b"media_type=REELS"))
        g.containers["c1"]["status"] = "EXPIRED"
        ctx = make_ctx([video()], checkpoint={"container_id": "c1", "phase": "container_created"})
        _, save = saver(ctx)
        res = ig.publish(ctx, save)
    assert res.remote_id == "m1" and g.containers["c2"]["status"] == "PUBLISHED"


def test_container_error_is_permanent(ig: InstagramAdapter) -> None:
    g = FakeGraph()
    with respx.mock(assert_all_called=False) as m:
        m.get(url__regex=rf"^{API}/c1\?").mock(  # before routes(): first match wins
            return_value=httpx.Response(
                200, json={"status_code": "ERROR", "status": "Error: unsupported codec"}
            )
        )
        routes(m, g)
        ctx = make_ctx([video()])
        _, save = saver(ctx)
        with pytest.raises(PermanentError, match="unsupported codec"):
            ig.publish(ctx, save)
    assert g.publish_calls == 0


def test_slow_processing_is_transient_and_resumes(ig: InstagramAdapter) -> None:
    g = FakeGraph()
    g.polls_until_finished = 100
    ctx = make_ctx([video()])
    _, save = saver(ctx)
    with respx.mock(assert_all_called=False) as m:
        routes(m, g)
        with pytest.raises(TransientError) as ei:
            ig.publish(ctx, save)
        assert ei.value.code == "instagram_processing"
        g.polls_until_finished = 1
        g.containers["c1"]["polls"] = 99
        res = ig.publish(ctx, save)  # next attempt reuses c1
    assert res.remote_id == "m1" and g.n == 1


def test_publishing_limit_defers(ig: InstagramAdapter) -> None:
    g = FakeGraph()
    g.quota_used = g.quota_total = 50
    ctx = make_ctx([video()])
    with respx.mock(assert_all_called=False) as m:
        routes(m, g)
        pf = ig.preflight(ctx)
    assert not pf.ok and pf.retry_at and "50/50" in (pf.reason or "")


def test_preflight_rules(ig: InstagramAdapter) -> None:
    with pytest.raises(PermanentError, match="at most 10"):
        ig.preflight(make_ctx([image(i) for i in range(11)]))
    c = make_ctx([video()])
    c.caption = "x" * 2201
    with pytest.raises(PermanentError, match="2200"):
        ig.preflight(c)
    c = make_ctx([video()])
    c.caption = " ".join(f"#t{i}" for i in range(31))
    with pytest.raises(PermanentError, match="hashtags"):
        ig.preflight(c)
    priv = MediaRef(kind="image", url="http://localhost:8000/x.jpg", mime="image/jpeg")
    with pytest.raises(PermanentError) as ei:
        ig.preflight(make_ctx([priv]))
    assert ei.value.code == "instagram_needs_public_media"


@pytest.mark.parametrize(
    ("status", "error", "kind"),
    [
        (400, {"code": 190, "message": "bad token"}, AuthError),
        (403, {"code": 10, "message": "no permission"}, AuthError),
        (400, {"code": 4, "message": "app limit"}, RateLimitedError),
        (400, {"code": 9, "error_subcode": 2207042, "message": "max posts"}, RateLimitedError),
        (500, {"code": 2, "message": "service"}, TransientError),
        (400, {"code": 100, "message": "bad param", "is_transient": True}, TransientError),
        (400, {"code": 100, "message": "Invalid parameter"}, PermanentError),
    ],
)
def test_error_classification(
    ig: InstagramAdapter, status: int, error: dict[str, Any], kind: type[Exception]
) -> None:
    with respx.mock() as m:
        m.post(f"{API}/IG1/media").mock(return_value=httpx.Response(status, json={"error": error}))
        ctx = make_ctx([video()])
        with pytest.raises(kind):
            ig.publish(ctx, lambda *_: None)


def test_verify_comment_metrics_delete(ig: InstagramAdapter) -> None:
    ctx = make_ctx([video()])
    with respx.mock() as m:
        m.get(url__regex=rf"^{API}/m1\?fields=id").mock(
            return_value=httpx.Response(
                200, json={"id": "m1", "permalink": "https://www.instagram.com/reel/abc/"}
            )
        )
        cm = m.post(f"{API}/m1/comments").mock(return_value=httpx.Response(200, json={"id": "cm1"}))
        m.get(url__regex=rf"^{API}/m1\?fields=like").mock(
            return_value=httpx.Response(200, json={"like_count": 7, "comments_count": 2})
        )
        m.get(url__startswith=f"{API}/m1/insights").mock(
            return_value=httpx.Response(
                200,
                json={
                    "data": [
                        {"name": "views", "values": [{"value": 120}]},
                        {"name": "reach", "values": [{"value": 90}]},
                    ]
                },
            )
        )
        v = ig.verify(ctx, "m1")
        assert v.live and v.url == "https://www.instagram.com/reel/abc/"
        assert ig.post_comment(ctx, "m1", "first!") == "cm1"
        assert parse_qs(cm.calls[0].request.content.decode())["message"] == ["first!"]
        snap = ig.fetch_metrics(ctx.tokens, ["m1"])[0]
    assert (snap.likes, snap.comments, snap.views, snap.reach) == (7, 2, 120, 90)
    with pytest.raises(PermanentError):
        ig.delete(ctx, "m1")
    ctx.tokens.scopes = ["instagram_business_basic"]
    with pytest.raises(AuthError):
        ig.post_comment(ctx, "m1", "x")


def test_is_public_url() -> None:
    assert is_public_url("https://abc.r2.cloudflarestorage.com/x?sig")
    assert not is_public_url("http://localhost:8000/x")
    assert not is_public_url("http://minio:9000/x")
    assert not is_public_url("http://10.0.0.5/x")
    assert not is_public_url(None)
