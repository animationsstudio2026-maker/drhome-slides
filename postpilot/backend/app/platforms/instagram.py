"""Instagram API with Instagram Login (Reels, image posts, carousels). No Facebook Page needed.

Flow (Content Publishing API):
  1. create a container: POST /{ig-user-id}/media  (REELS with video_url or a resumable upload,
     an image with image_url, carousel items with is_carousel_item=true, then a CAROUSEL
     container with children=...)
  2. wait until the container's status_code is FINISHED (IN_PROGRESS / ERROR / EXPIRED / PUBLISHED)
  3. POST /{ig-user-id}/media_publish creation_id=<container>  -> the media id
  4. GET /{media-id}?fields=permalink to verify; POST /{media-id}/comments for a first comment.

Checkpoints: children (one per carousel item) -> container_created {container_id} ->
publish_requested -> published {remote_id}. A container can be published only once and reports
PUBLISHED afterwards, so after a crash we ask the container instead of publishing again, then find
the new media in the account's recent media. Containers expire after 24 h; an expired one is
recreated.

Tokens: a short-lived token from the code exchange is swapped for a 60-day long-lived token, which
is refreshed (it must be at least 24 h old) well before it expires; there is no refresh token.

Limits: the account's publishing limit (posts per moving 24 h) is read live from
content_publishing_limit before each post; when it's used up, the post is deferred.

Pinned values that may change (verify on first live connect): API version (INSTAGRAM_API_VERSION)
and the rupload host for resumable video uploads.
"""

from __future__ import annotations

import os
import time as _time
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx

from app.core.config import get_settings
from app.core.timeutil import utcnow
from app.platforms.base import (
    AccountInfo,
    AuthError,
    Capabilities,
    Checkpointer,
    MediaRef,
    MetricSnapshot,
    PermanentError,
    Platform,
    PlatformError,
    Preflight,
    PublishContext,
    PublishResult,
    RateLimitedError,
    TokenSet,
    TransientError,
    Verification,
)
from app.platforms.http import make_client, request_id, retry_after, safe_json, send

AUTH_URL = "https://www.instagram.com/oauth/authorize"
SHORT_TOKEN_URL = "https://api.instagram.com/oauth/access_token"  # noqa: S105 - endpoint URL
GRAPH = "https://graph.instagram.com"
RUPLOAD = "https://rupload.facebook.com/ig-api-upload"

SCOPE_BASIC = "instagram_business_basic"
SCOPE_PUBLISH = "instagram_business_content_publish"
SCOPE_COMMENTS = "instagram_business_manage_comments"
SCOPE_INSIGHTS = "instagram_business_manage_insights"
BASE_SCOPES = [SCOPE_BASIC, SCOPE_PUBLISH]

CAPTION_MAX = 2200
HASHTAG_MAX = 30
MENTION_MAX = 20
CAROUSEL_MAX = 10
LONG_LIVED = timedelta(days=60)

# Graph API error codes (https://developers.facebook.com/docs/graph-api/guides/error-handling)
_RATE_CODES = {4, 17, 32, 613, 80002}
_AUTH_CODES = {102, 190}
_PERMISSION_CODES = {3, 10} | set(range(200, 300))
_TRANSIENT_CODES = {1, 2}
_PUBLISH_LIMIT_SUBCODE = 2207042  # "reached the maximum number of posts" in 24 h
_TRANSIENT_SUBCODES = {2207001, 2207003, 2207020, 2207027, 2207032, 2207053}


def classify(resp: httpx.Response) -> PlatformError:
    body = safe_json(resp)
    err = body.get("error") if isinstance(body.get("error"), dict) else {}
    assert isinstance(err, dict)
    code = int(err.get("code") or 0)
    sub = int(err.get("error_subcode") or 0)
    msg = str(err.get("error_user_msg") or err.get("message") or resp.reason_phrase)
    kw: dict[str, Any] = {
        "code": f"instagram_{code}" + (f"_{sub}" if sub else ""),
        "http_status": resp.status_code,
        "request_id": err.get("fbtrace_id") or request_id(resp),
        "detail": err or body,
    }
    if sub == _PUBLISH_LIMIT_SUBCODE:
        return RateLimitedError(
            "This Instagram account reached its posting limit for the last 24 hours",
            retry_at=utcnow() + timedelta(hours=1),
            **kw,
        )
    if code in _RATE_CODES or resp.status_code == 429:
        return RateLimitedError(
            f"Instagram rate limit: {msg}", retry_at=retry_after(resp, 3600), **kw
        )
    if code in _AUTH_CODES or resp.status_code == 401:
        return AuthError(f"Instagram authorization failed: {msg}", **kw)
    if code in _PERMISSION_CODES:
        return AuthError(f"Instagram permission missing: {msg}", **kw)
    if err.get("is_transient") or code in _TRANSIENT_CODES or sub in _TRANSIENT_SUBCODES:
        return TransientError(f"Instagram temporary error: {msg}", **kw)
    if resp.status_code >= 500:
        return TransientError(f"Instagram server error: {msg}", **kw)
    return PermanentError(f"Instagram rejected the post: {msg}", **kw)


def is_public_url(url: str | None) -> bool:
    """Can Instagram's servers fetch this? (Not localhost or a private network name.)"""
    if not url:
        return False
    host = (urlsplit(url).hostname or "").lower()
    if not host or host in ("localhost", "minio", "api", "web") or host.endswith(".local"):
        return False
    import ipaddress

    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        return "." in host


class InstagramAdapter:
    platform = Platform.INSTAGRAM
    capabilities = Capabilities(
        video=True,
        carousel=True,
        first_comment=True,
        native_schedule=False,
        max_caption_chars=CAPTION_MAX,
        max_hashtags=HASHTAG_MAX,
    )
    # Long-lived tokens last 60 days and can be refreshed once they are 24 h old: refresh early.
    refresh_margin = timedelta(days=10)

    def __init__(
        self, client: httpx.Client | None = None, sleep: Callable[[float], None] | None = None
    ) -> None:
        s = get_settings()
        self.app_id = s.instagram_app_id or ""
        self.app_secret = s.instagram_app_secret or ""
        self.version = s.instagram_api_version
        self.upload_mode = s.instagram_upload_mode
        self.poll_s = s.instagram_poll_interval_s
        self.max_wait_s = s.instagram_max_wait_s
        self.http = client or make_client()
        self.sleep = sleep or _time.sleep

    # --- OAuth ------------------------------------------------------------------------------------
    def authorization_url(
        self, state: str, code_challenge: str, redirect_uri: str, scopes: list[str] | None = None
    ) -> str:
        # Business Login for Instagram doesn't take PKCE; the state (stored hashed, 15 min TTL)
        # protects the callback.
        q = {
            "client_id": self.app_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": ",".join(scopes or BASE_SCOPES),
            "state": state,
        }
        return f"{AUTH_URL}?{urlencode(q)}"

    def _get(self, url: str, params: dict[str, Any]) -> dict[str, Any]:
        resp = send(self.http, self.http.build_request("GET", url, params=params))
        if resp.status_code >= 400:
            raise classify(resp)
        return safe_json(resp)

    def exchange_code(self, code: str, code_verifier: str, redirect_uri: str) -> TokenSet:
        req = self.http.build_request(
            "POST",
            SHORT_TOKEN_URL,
            data={
                "client_id": self.app_id,
                "client_secret": self.app_secret,
                "grant_type": "authorization_code",
                "redirect_uri": redirect_uri,
                "code": code.removesuffix("#_"),
            },
        )
        resp = send(self.http, req)
        if resp.status_code >= 400:
            e = classify(resp)
            raise AuthError(f"Instagram refused the login: {e}", code=e.code) from None
        body = safe_json(resp)
        data = body.get("data")
        short = data[0] if isinstance(data, list) and data else body
        perms = short.get("permissions") or []
        if isinstance(perms, str):
            perms = perms.split(",")
        long = self._get(
            f"{GRAPH}/access_token",
            {
                "grant_type": "ig_exchange_token",
                "client_secret": self.app_secret,
                "access_token": short["access_token"],
            },
        )
        return TokenSet(
            access_token=str(long["access_token"]),
            access_expires_at=utcnow() + timedelta(seconds=int(long.get("expires_in", 0)) or 0)
            if long.get("expires_in")
            else utcnow() + LONG_LIVED,
            scopes=[str(p) for p in perms],
            extra={"user_id": str(short.get("user_id", ""))},
        )

    def refresh(self, tokens: TokenSet) -> TokenSet:
        body = self._get(
            f"{GRAPH}/refresh_access_token",
            {"grant_type": "ig_refresh_token", "access_token": tokens.access_token},
        )
        return TokenSet(
            access_token=str(body["access_token"]),
            access_expires_at=utcnow() + timedelta(seconds=int(body.get("expires_in") or 0))
            if body.get("expires_in")
            else utcnow() + LONG_LIVED,
            scopes=tokens.scopes,
        )

    def account_info(self, tokens: TokenSet) -> AccountInfo:
        me = self._api(
            "GET",
            "me",
            tokens,
            params={"fields": "user_id,username,name,account_type,profile_picture_url"},
        )
        kind = str(me.get("account_type") or "")
        if kind and kind.upper() not in ("BUSINESS", "MEDIA_CREATOR", "CREATOR"):
            raise PermanentError(
                "Instagram publishing needs a professional (Business or Creator) account",
                code="instagram_not_professional",
            )
        return AccountInfo(
            external_id=str(me.get("user_id") or me.get("id")),
            handle=str(me.get("username") or me.get("user_id") or me.get("id")),
            display_name=me.get("name"),
            avatar_url=me.get("profile_picture_url"),
            meta={"account_type": kind},
        )

    # --- helpers ---------------------------------------------------------------------------
    def _api(
        self,
        method: str,
        path: str,
        tokens: TokenSet,
        *,
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        req = self.http.build_request(
            method,
            f"{GRAPH}/{self.version}/{path}",
            params=params,
            data=data,
            headers={"Authorization": f"Bearer {tokens.access_token}"},
        )
        resp = send(self.http, req)
        if resp.status_code >= 400:
            raise classify(resp)
        return safe_json(resp)

    def _uid(self, ctx: PublishContext) -> str:
        return ctx.account.external_id

    def limit(self, ctx: PublishContext) -> dict[str, int]:
        body = self._api(
            "GET",
            f"{self._uid(ctx)}/content_publishing_limit",
            ctx.tokens,
            params={"fields": "quota_usage,config"},
        )
        row = (body.get("data") or [{}])[0]
        cfg = row.get("config") or {}
        return {
            "used": int(row.get("quota_usage") or 0),
            "total": int(cfg.get("quota_total") or 0),
            "window_s": int(cfg.get("quota_duration") or 86400),
        }

    def _video_via_url(self, m: MediaRef) -> bool:
        if self.upload_mode == "url":
            return True
        if self.upload_mode == "resumable":
            return False
        return is_public_url(m.url)

    # --- publishing ---------------------------------------------------------------------------
    def preflight(self, ctx: PublishContext) -> Preflight:
        if not ctx.media:
            raise PermanentError("Nothing to post", code="media_missing")
        if len(ctx.media) > CAROUSEL_MAX:
            raise PermanentError(
                f"Instagram carousels take at most {CAROUSEL_MAX} items", code="instagram_too_many"
            )
        if len(ctx.caption) > CAPTION_MAX:
            raise PermanentError(
                f"Caption is {len(ctx.caption)} characters; Instagram allows {CAPTION_MAX}",
                code="instagram_caption_too_long",
            )
        if ctx.caption.count("#") > HASHTAG_MAX:
            raise PermanentError(
                f"Instagram allows at most {HASHTAG_MAX} hashtags", code="instagram_hashtags"
            )
        if ctx.caption.count("@") > MENTION_MAX:
            raise PermanentError(
                f"Instagram allows at most {MENTION_MAX} @mentions", code="instagram_mentions"
            )
        for m in ctx.media:
            if m.kind == "image" and not is_public_url(m.url):
                raise PermanentError(
                    "Instagram fetches images from a public URL, and this server's media links "
                    "aren't reachable from the internet",
                    code="instagram_needs_public_media",
                )
            if (
                m.kind == "video"
                and not self._video_via_url(m)
                and not (m.path and os.path.exists(m.path))
            ):
                raise PermanentError("Media file is missing from storage", code="media_missing")
        if ctx.checkpoint.get("container_id") or ctx.checkpoint.get("phase") == "publish_requested":
            return Preflight(ok=True)  # already counted when the container was made
        lim = self.limit(ctx)
        if lim["total"] and lim["used"] >= lim["total"]:
            return Preflight(
                ok=False,
                reason=f"Instagram posting limit reached ({lim['used']}/{lim['total']} in 24 h)",
                retry_at=utcnow() + timedelta(hours=1),
                info=lim,
            )
        return Preflight(ok=True, info=lim)

    def _container_params(self, ctx: PublishContext) -> dict[str, Any]:
        o = ctx.options
        p: dict[str, Any] = {"caption": ctx.caption}
        if o.get("collaborators"):
            p["collaborators"] = ",".join(str(c) for c in o["collaborators"][:3])
        if o.get("location_id"):
            p["location_id"] = str(o["location_id"])
        if o.get("ai_generated") is not None:
            p["is_ai_generated"] = "true" if o["ai_generated"] else "false"
        return p

    def _create(self, ctx: PublishContext, params: dict[str, Any]) -> dict[str, Any]:
        return self._api("POST", f"{self._uid(ctx)}/media", ctx.tokens, data=params)

    def _upload_video(self, ctx: PublishContext, container: str, m: MediaRef) -> None:
        assert m.path
        size = m.size or os.path.getsize(m.path)
        with open(m.path, "rb") as f:
            req = self.http.build_request(
                "POST",
                f"{RUPLOAD}/{self.version}/{container}",
                content=f.read(),
                headers={
                    "Authorization": f"OAuth {ctx.tokens.access_token}",
                    "offset": "0",
                    "file_size": str(size),
                },
            )
        resp = send(self.http, req)
        if resp.status_code >= 400:
            raise classify(resp)

    def _video_container(self, ctx: PublishContext, m: MediaRef, base: dict[str, Any]) -> str:
        params = dict(base)
        if self._video_via_url(m):
            params["video_url"] = m.url
            return str(self._create(ctx, params)["id"])
        params["upload_type"] = "resumable"
        cid = str(self._create(ctx, params)["id"])
        self._upload_video(ctx, cid, m)
        return cid

    def status(self, ctx: PublishContext, container: str) -> tuple[str, str]:
        body = self._api("GET", container, ctx.tokens, params={"fields": "status_code,status"})
        return str(body.get("status_code") or ""), str(body.get("status") or "")

    def _wait(self, ctx: PublishContext, container: str) -> str:
        """Poll until FINISHED/PUBLISHED. Returns the status; raises for ERROR/EXPIRED/timeout."""
        waited = 0.0
        while True:
            code, detail = self.status(ctx, container)
            if code in ("FINISHED", "PUBLISHED"):
                return code
            if code == "ERROR":
                raise PermanentError(
                    f"Instagram couldn't process the media: {detail or 'unknown error'}",
                    code="instagram_container_error",
                )
            if code == "EXPIRED":
                raise TransientError("Instagram container expired", code="instagram_expired")
            if waited >= self.max_wait_s:
                raise TransientError(
                    "Instagram is still processing the media; checking again shortly",
                    code="instagram_processing",
                    retry_at=utcnow() + timedelta(minutes=2),
                )
            self.sleep(self.poll_s)
            waited += self.poll_s

    def _children(self, ctx: PublishContext, save: Checkpointer) -> list[str]:
        done: list[str] = list(ctx.checkpoint.get("children") or [])
        for m in ctx.media[len(done) :]:
            if m.kind == "video":
                cid = self._video_container(
                    ctx, m, {"media_type": "VIDEO", "is_carousel_item": "true"}
                )
            else:
                cid = str(self._create(ctx, {"image_url": m.url, "is_carousel_item": "true"})["id"])
            done.append(cid)
            save("children", {"children": done})
        for cid, m in zip(done, ctx.media, strict=True):
            if m.kind == "video":
                self._wait(ctx, cid)
        return done

    def _new_container(self, ctx: PublishContext, save: Checkpointer) -> str:
        base = self._container_params(ctx)
        o = ctx.options
        if len(ctx.media) > 1:
            kids = self._children(ctx, save)
            cid = str(
                self._create(ctx, {**base, "media_type": "CAROUSEL", "children": ",".join(kids)})[
                    "id"
                ]
            )
        elif ctx.media[0].kind == "video":
            reel = {**base, "media_type": "REELS"}
            reel["share_to_feed"] = "false" if o.get("share_to_feed") is False else "true"
            if o.get("cover_url"):
                reel["cover_url"] = o["cover_url"]
            if o.get("thumb_offset_ms") is not None:
                reel["thumb_offset"] = str(int(o["thumb_offset_ms"]))
            if o.get("audio_name"):
                reel["audio_name"] = str(o["audio_name"])
            cid = self._video_container(ctx, ctx.media[0], reel)
        else:
            cid = str(self._create(ctx, {**base, "image_url": ctx.media[0].url})["id"])
        save("container_created", {"container_id": cid, "container_at": utcnow().isoformat()})
        return cid

    def _find_published(self, ctx: PublishContext, since: str | None) -> str | None:
        """After a crash: the media a PUBLISHED container produced (matched by caption/time)."""
        body = self._api(
            "GET",
            f"{self._uid(ctx)}/media",
            ctx.tokens,
            params={"fields": "id,caption,timestamp", "limit": 25},
        )
        floor = None
        if since:
            floor = datetime.fromisoformat(since) - timedelta(minutes=5)
        for item in body.get("data") or []:
            if (item.get("caption") or "") != ctx.caption:
                continue
            ts = item.get("timestamp")
            if floor and ts:
                try:
                    when = datetime.fromisoformat(str(ts).replace("+0000", "+00:00"))
                except ValueError:
                    when = None
                if when and when < floor:
                    continue
            return str(item["id"])
        return None

    def publish(self, ctx: PublishContext, save: Checkpointer) -> PublishResult:
        cp = ctx.checkpoint
        if cp.get("remote_id"):
            return PublishResult(remote_id=str(cp["remote_id"]), status="processing")
        container = cp.get("container_id")
        state = None
        if container:
            try:
                state = self._wait(ctx, str(container))
            except TransientError as exc:
                if exc.code != "instagram_expired":
                    raise
                save("container_expired", {"container_id": None, "children": []})
                container = None
                cp = {**cp, "children": []}
                ctx.checkpoint = cp
        if state == "PUBLISHED":  # reconcile: an earlier run published it
            assert container
            mid = self._find_published(ctx, cp.get("container_at"))
            if not mid:
                raise TransientError(
                    "Instagram published the post but hasn't listed it yet",
                    code="instagram_reconcile",
                    retry_at=utcnow() + timedelta(minutes=1),
                )
            save("published", {"remote_id": mid})
            return PublishResult(remote_id=mid, status="processing")
        if not container:
            container = self._new_container(ctx, save)
            self._wait(ctx, container)
        save("publish_requested", {"publish_requested_at": utcnow().isoformat()})
        try:
            body = self._api(
                "POST",
                f"{self._uid(ctx)}/media_publish",
                ctx.tokens,
                data={"creation_id": container},
            )
        except PlatformError:
            # The call may have gone through; ask the container before anything else.
            code, _ = self.status(ctx, str(container))
            if code != "PUBLISHED":
                raise
            mid = self._find_published(ctx, cp.get("container_at"))
            if not mid:
                raise
            body = {"id": mid}
        mid = str(body["id"])
        save("published", {"remote_id": mid})
        return PublishResult(remote_id=mid, status="processing", raw=body)

    def verify(self, ctx: PublishContext, remote_id: str) -> Verification:
        body = self._api(
            "GET",
            remote_id,
            ctx.tokens,
            params={"fields": "id,permalink,media_type,media_product_type,timestamp"},
        )
        link = body.get("permalink")
        return Verification(
            live=bool(link),
            url=str(link) if link else None,
            status=str(body.get("media_product_type") or body.get("media_type") or ""),
            raw=body,
        )

    def delete(self, ctx: PublishContext, remote_id: str) -> None:
        raise PermanentError(
            "Instagram's API can't delete posts; delete it in the Instagram app",
            code="instagram_delete_unsupported",
        )

    def post_comment(self, ctx: PublishContext, remote_id: str, text: str) -> str | None:
        if ctx.tokens.scopes and SCOPE_COMMENTS not in ctx.tokens.scopes:
            raise AuthError(
                "First comments need the instagram_business_manage_comments permission; "
                "reconnect with comments on",
                code="instagram_missing_comment_scope",
            )
        body = self._api(
            "POST", f"{remote_id}/comments", ctx.tokens, data={"message": text[:CAPTION_MAX]}
        )
        cid = body.get("id")
        return str(cid) if cid else None

    def account_stats(self, tokens: TokenSet, external_id: str) -> dict[str, Any]:
        me = self._api("GET", "me", tokens, params={"fields": "followers_count,media_count"})
        return {"followers": _int(me.get("followers_count")), "posts": _int(me.get("media_count"))}

    def fetch_metrics(self, tokens: TokenSet, remote_ids: list[str]) -> list[MetricSnapshot]:
        out: list[MetricSnapshot] = []
        for rid in remote_ids:
            fields = "like_count,comments_count,media_product_type"
            base = self._api("GET", rid, tokens, params={"fields": fields})
            snap = MetricSnapshot(
                remote_id=rid,
                likes=_int(base.get("like_count")),
                comments=_int(base.get("comments_count")),
                raw={"media": base},
            )
            try:
                ins = self._api(
                    "GET",
                    f"{rid}/insights",
                    tokens,
                    params={"metric": "views,reach,saved,shares"},
                )
                vals = {
                    d.get("name"): (d.get("values") or [{}])[0].get("value")
                    for d in ins.get("data") or []
                }
                snap.views = _int(vals.get("views"))
                snap.reach = _int(vals.get("reach"))
                snap.saves = _int(vals.get("saved"))
                snap.shares = _int(vals.get("shares"))
                snap.raw["insights"] = vals
            except (AuthError, PermanentError):
                pass  # insights need instagram_business_manage_insights; likes still count
            out.append(snap)
        return out


def _int(v: Any) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None
