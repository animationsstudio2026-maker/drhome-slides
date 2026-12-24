"""TikTok Content Posting API (Direct Post and Inbox/draft upload; videos and photo posts).

Flow:
  1. POST /v2/post/publish/creator_info/query/  -> privacy options, disabled interactions,
     max video length. Checked before every post (TikTok requires posting to respect it).
  2. Video: POST /v2/post/publish/video/init/ (Direct Post) or /inbox/video/init/ (draft)
     with source FILE_UPLOAD -> publish_id + upload_url; PUT the file in chunks with
     Content-Range. (PULL_FROM_URL is used when TIKTOK_VIDEO_SOURCE=url; it needs a verified
     domain.) Photos: POST /v2/post/publish/content/init/ with PULL_FROM_URL image URLs.
  3. POST /v2/post/publish/status/fetch/ until PUBLISH_COMPLETE / SEND_TO_USER_INBOX / FAILED.
     The public post id arrives in `publicaly_available_post_id` (sic) once moderation passes.

Checkpoints: init {publish_id, upload_url, chunk_size, init_at} -> chunk {next_chunk} ->
uploaded -> published {remote_id}. A crash mid-upload resumes at the next chunk while the upload
URL is valid (1 h); after that a fresh init starts (the unfinished publish never posts). Once the
upload is complete we only poll the status; we never init again, so a retry can't post twice.

Settings TikTok requires the user to choose (no defaults: Direct Post guidelines): privacy level,
and whether comments/duets/stitches are allowed. They come from the post's TikTok options or the
account's saved posting settings, which the user picks in the UI with the creator info in view.

Tokens: access 24 h, refresh token 365 days and rotated on every refresh.
"""

from __future__ import annotations

import contextlib
import os
import time as _time
from collections.abc import Callable
from datetime import timedelta
from typing import Any
from urllib.parse import urlencode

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
from app.platforms.instagram import is_public_url

AUTH_URL = "https://www.tiktok.com/v2/auth/authorize/"
API = "https://open.tiktokapis.com"
TOKEN_URL = f"{API}/v2/oauth/token/"
REVOKE_URL = f"{API}/v2/oauth/revoke/"

SCOPE_BASIC = "user.info.basic"
SCOPE_PROFILE = "user.info.profile"
SCOPE_PUBLISH = "video.publish"
SCOPE_UPLOAD = "video.upload"
SCOPE_LIST = "video.list"
BASE_SCOPES = [SCOPE_BASIC, SCOPE_PROFILE, SCOPE_PUBLISH, SCOPE_UPLOAD]

PRIVACY = ("PUBLIC_TO_EVERYONE", "MUTUAL_FOLLOW_FRIENDS", "FOLLOWER_OF_CREATOR", "SELF_ONLY")
CAPTION_MAX = 2200
PHOTO_TITLE_MAX = 90
PHOTO_DESC_MAX = 4000
PHOTO_MAX = 35
MB = 1024 * 1024
MIN_CHUNK = 5 * MB
MAX_CHUNK = 64 * MB
UPLOAD_URL_TTL = timedelta(minutes=55)  # TikTok: valid for one hour

DONE = ("PUBLISH_COMPLETE", "SEND_TO_USER_INBOX")


def classify(resp: httpx.Response) -> PlatformError:
    body = safe_json(resp)
    err = body.get("error") if isinstance(body.get("error"), dict) else {}
    assert isinstance(err, dict)
    code = str(err.get("code") or "")
    msg = str(err.get("message") or resp.reason_phrase)
    kw: dict[str, Any] = {
        "code": f"tiktok_{code}" if code else f"tiktok_http_{resp.status_code}",
        "http_status": resp.status_code,
        "request_id": err.get("log_id") or request_id(resp),
        "detail": err or body,
    }
    if code == "rate_limit_exceeded" or resp.status_code == 429:
        return RateLimitedError(f"TikTok rate limit: {msg}", retry_at=retry_after(resp, 60), **kw)
    if code == "spam_risk_too_many_posts":
        return RateLimitedError(
            "TikTok's daily posting cap for this account is reached",
            retry_at=utcnow() + timedelta(hours=4),
            **kw,
        )
    if code == "reached_active_user_cap":
        return RateLimitedError(
            "This TikTok app reached its daily cap of posting users (unaudited apps: 5/day)",
            retry_at=utcnow() + timedelta(hours=6),
            **kw,
        )
    if code in ("access_token_invalid", "scope_not_authorized", "scope_permission_missed") or (
        resp.status_code == 401
    ):
        return AuthError(f"TikTok authorization failed: {msg}", **kw)
    if code == "unaudited_client_can_only_post_to_private_accounts":
        return PermanentError(
            "Until TikTok audits your app, posts must be private (Only me). Set the privacy "
            "to 'Only me' or apply for the Direct Post audit (SETUP.md -> TikTok)",
            **kw,
        )
    if code == "url_ownership_unverified":
        return PermanentError(
            "TikTok pulls photos (and URL videos) only from a domain verified in the TikTok "
            "developer portal (SETUP.md -> TikTok -> verify your media domain)",
            **kw,
        )
    if code in ("spam_risk_user_banned_from_posting", "spam_risk"):
        return PermanentError(f"TikTok blocked posting from this account: {msg}", **kw)
    if code == "internal_error" or resp.status_code >= 500:
        return TransientError(f"TikTok server error: {msg}", **kw)
    return PermanentError(f"TikTok rejected the post: {msg}", **kw)


def chunk_plan(size: int, preferred: int) -> tuple[int, int]:
    """(chunk_size, total_chunk_count) per TikTok's media transfer rules.

    Under 5 MB: one chunk. Otherwise chunks of 5-64 MB; the last chunk absorbs the remainder
    (so it can be up to 2x - 1 the chunk size), and the count is floor(size / chunk_size).
    """
    if size < MIN_CHUNK:
        return size, 1
    chunk = max(MIN_CHUNK, min(MAX_CHUNK, preferred, size))
    return chunk, max(1, size // chunk)


def post_settings(ctx: PublishContext) -> dict[str, Any]:
    """The post's TikTok options over the account's saved settings."""
    saved = dict((ctx.account.meta or {}).get("post_settings") or {})
    return {**saved, **{k: v for k, v in ctx.options.items() if v is not None}}


class TikTokAdapter:
    platform = Platform.TIKTOK
    capabilities = Capabilities(
        video=True,
        carousel=True,
        first_comment=False,  # the Content Posting API can't comment
        native_schedule=False,
        max_caption_chars=CAPTION_MAX,
    )

    def __init__(
        self, client: httpx.Client | None = None, sleep: Callable[[float], None] | None = None
    ) -> None:
        s = get_settings()
        self.client_key = s.tiktok_client_key or ""
        self.client_secret = s.tiktok_client_secret or ""
        self.chunk_size = s.tiktok_chunk_size_mb * MB
        self.video_source = s.tiktok_video_source
        self.poll_s = s.tiktok_poll_interval_s
        self.max_wait_s = s.tiktok_max_wait_s
        self.http = client or make_client()
        self.sleep = sleep or _time.sleep

    # --- OAuth ------------------------------------------------------------------------------------
    def authorization_url(
        self, state: str, code_challenge: str, redirect_uri: str, scopes: list[str] | None = None
    ) -> str:
        q = {
            "client_key": self.client_key,
            "response_type": "code",
            "scope": ",".join(scopes or BASE_SCOPES),
            "redirect_uri": redirect_uri,
            "state": state,
        }
        return f"{AUTH_URL}?{urlencode(q)}"

    def _token(self, data: dict[str, str]) -> TokenSet:
        req = self.http.build_request(
            "POST",
            TOKEN_URL,
            data={"client_key": self.client_key, "client_secret": self.client_secret, **data},
            headers={"Cache-Control": "no-cache"},
        )
        resp = send(self.http, req)
        body = safe_json(resp)
        if resp.status_code >= 400 or (body.get("error") and not body.get("access_token")):
            if isinstance(body.get("error"), str):  # OAuth errors use the flat shape
                raise AuthError(
                    f"TikTok refused the token: {body.get('error_description') or body['error']}",
                    code=f"tiktok_{body['error']}",
                    http_status=resp.status_code,
                    request_id=body.get("log_id"),
                )
            e = classify(resp)
            if isinstance(e, PermanentError):
                raise AuthError(str(e), code=e.code) from None
            raise e
        now = utcnow()
        return TokenSet(
            access_token=str(body["access_token"]),
            refresh_token=body.get("refresh_token"),
            access_expires_at=now + timedelta(seconds=int(body.get("expires_in") or 86400)),
            refresh_expires_at=now
            + timedelta(seconds=int(body.get("refresh_expires_in") or 365 * 86400)),
            scopes=[s for s in str(body.get("scope") or "").split(",") if s],
            extra={"open_id": body.get("open_id")},
        )

    def exchange_code(self, code: str, code_verifier: str, redirect_uri: str) -> TokenSet:
        return self._token(
            {"code": code, "grant_type": "authorization_code", "redirect_uri": redirect_uri}
        )

    def refresh(self, tokens: TokenSet) -> TokenSet:
        if not tokens.refresh_token:
            raise AuthError("No TikTok refresh token; reconnect", code="tiktok_no_refresh")
        new = self._token({"grant_type": "refresh_token", "refresh_token": tokens.refresh_token})
        new.scopes = new.scopes or tokens.scopes
        return new

    def revoke(self, tokens: TokenSet) -> None:
        req = self.http.build_request(
            "POST",
            REVOKE_URL,
            data={
                "client_key": self.client_key,
                "client_secret": self.client_secret,
                "token": tokens.access_token,
            },
        )
        with contextlib.suppress(PlatformError):  # best effort; local tokens go either way
            send(self.http, req)

    def _api(
        self,
        method: str,
        path: str,
        tokens: TokenSet,
        *,
        json: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        req = self.http.build_request(
            method,
            f"{API}{path}",
            json=json,
            params=params,
            headers={
                "Authorization": f"Bearer {tokens.access_token}",
                "Content-Type": "application/json; charset=UTF-8",
            },
        )
        resp = send(self.http, req)
        body = safe_json(resp)
        err = body.get("error") if isinstance(body.get("error"), dict) else {}
        if resp.status_code >= 400 or (err and err.get("code") not in (None, "", "ok")):
            raise classify(resp)
        data = body.get("data")
        return data if isinstance(data, dict) else {}

    def account_info(self, tokens: TokenSet) -> AccountInfo:
        fields = "open_id,union_id,avatar_url,display_name"
        if not tokens.scopes or SCOPE_PROFILE in tokens.scopes:
            fields += ",username"
        user = (
            self._api("GET", "/v2/user/info/", tokens, params={"fields": fields}).get("user") or {}
        )
        oid = str(user.get("open_id") or tokens.extra.get("open_id") or "")
        return AccountInfo(
            external_id=oid,
            handle=str(user.get("username") or user.get("display_name") or oid),
            display_name=user.get("display_name"),
            avatar_url=user.get("avatar_url"),
            meta={"union_id": user.get("union_id")},
        )

    def creator_info(self, tokens: TokenSet) -> dict[str, Any]:
        return self._api("POST", "/v2/post/publish/creator_info/query/", tokens, json={})

    # --- publishing ---------------------------------------------------------------------------
    @staticmethod
    def _inbox(ctx: PublishContext) -> bool:
        return (ctx.account.meta or {}).get("mode") == "inbox"

    def preflight(self, ctx: PublishContext) -> Preflight:
        if not ctx.media:
            raise PermanentError("Nothing to post", code="media_missing")
        photos = [m for m in ctx.media if m.kind == "image"]
        if photos and len(photos) != len(ctx.media):
            raise PermanentError(
                "TikTok photo posts can't mix photos and videos", code="tiktok_mixed_media"
            )
        if len(ctx.media) > 1 and not photos:
            raise PermanentError("TikTok posts one video at a time", code="tiktok_one_video")
        if len(photos) > PHOTO_MAX:
            raise PermanentError(
                f"TikTok photo posts take at most {PHOTO_MAX} photos", code="tiktok_too_many"
            )
        if len(ctx.caption) > CAPTION_MAX:
            raise PermanentError(
                f"Caption is {len(ctx.caption)} characters; TikTok allows {CAPTION_MAX}",
                code="tiktok_caption_too_long",
            )
        for m in photos:
            if not is_public_url(m.url):
                raise PermanentError(
                    "TikTok pulls photos from a public URL on a verified domain, and this "
                    "server's media links aren't reachable from the internet",
                    code="tiktok_needs_public_media",
                )
        video = None if photos else ctx.media[0]
        if (
            video
            and self.video_source == "file"
            and not (video.path and os.path.exists(video.path))
        ):
            raise PermanentError("Media file is missing from storage", code="media_missing")
        if ctx.checkpoint.get("publish_id"):
            return Preflight(ok=True)  # already started: resume, don't re-check
        info = self.creator_info(ctx.tokens)
        warnings: list[str] = []
        if not self._inbox(ctx):
            s = post_settings(ctx)
            self._check_settings(s, info, bool(photos))
        max_s = info.get("max_video_post_duration_sec")
        if video and max_s and video.duration_ms and video.duration_ms > int(max_s) * 1000:
            raise PermanentError(
                f"Video is {video.duration_ms // 1000} s; this TikTok account can post up to "
                f"{max_s} s",
                code="tiktok_too_long",
            )
        return Preflight(ok=True, info={"creator": info, "warnings": warnings})

    @staticmethod
    def _check_settings(s: dict[str, Any], info: dict[str, Any], photo: bool) -> None:
        privacy = s.get("privacy_level")
        if not privacy:
            raise PermanentError(
                "Choose who can see this TikTok post (privacy) in the post or the account's "
                "TikTok settings; TikTok doesn't allow a default",
                code="tiktok_settings_required",
            )
        options = info.get("privacy_level_options") or list(PRIVACY)
        if privacy not in options:
            raise PermanentError(
                f"This TikTok account can't post with privacy {privacy}; it allows "
                f"{', '.join(options)}",
                code="tiktok_privacy_not_allowed",
            )
        if not s.get("music_consent"):
            raise PermanentError(
                "Agree to TikTok's Music Usage Confirmation in the TikTok settings first",
                code="tiktok_settings_required",
            )
        if (s.get("brand_content")) and privacy == "SELF_ONLY":
            raise PermanentError(
                "Branded content can't be private on TikTok", code="tiktok_branded_private"
            )
        if s.get("disclose_commercial") and not (s.get("brand_content") or s.get("brand_organic")):
            raise PermanentError(
                "Commercial content is on: pick 'Your brand', 'Branded content' or both",
                code="tiktok_disclosure_incomplete",
            )
        _ = photo

    def _post_info(self, ctx: PublishContext, photo: bool) -> dict[str, Any]:
        s = post_settings(ctx)
        info: dict[str, Any] = {
            "privacy_level": s["privacy_level"],
            "disable_comment": not s.get("allow_comment", False),
            "brand_content_toggle": bool(s.get("brand_content")),
            "brand_organic_toggle": bool(s.get("brand_organic")),
        }
        if photo:
            info["title"] = (ctx.title or "")[:PHOTO_TITLE_MAX]
            info["description"] = ctx.caption[:PHOTO_DESC_MAX]
            info["auto_add_music"] = bool(s.get("auto_add_music", True))
        else:
            info["title"] = ctx.caption
            info["disable_duet"] = not s.get("allow_duet", False)
            info["disable_stitch"] = not s.get("allow_stitch", False)
            if s.get("cover_ms") is not None:
                info["video_cover_timestamp_ms"] = int(s["cover_ms"])
            if s.get("ai_generated"):
                info["is_aigc"] = True
        return info

    def _init_video(self, ctx: PublishContext, m: MediaRef, save: Checkpointer) -> dict[str, Any]:
        inbox = self._inbox(ctx)
        path = "/v2/post/publish/inbox/video/init/" if inbox else "/v2/post/publish/video/init/"
        body: dict[str, Any] = {}
        if not inbox:
            body["post_info"] = self._post_info(ctx, photo=False)
        cp: dict[str, Any] = {"init_at": utcnow().isoformat(), "next_chunk": 0}
        if self.video_source == "url":
            body["source_info"] = {"source": "PULL_FROM_URL", "video_url": m.url}
        else:
            assert m.path
            size = os.path.getsize(m.path)
            chunk, count = chunk_plan(size, self.chunk_size)
            body["source_info"] = {
                "source": "FILE_UPLOAD",
                "video_size": size,
                "chunk_size": chunk,
                "total_chunk_count": count,
            }
            cp |= {"chunk_size": chunk, "chunk_count": count, "size": size}
        data = self._api("POST", path, ctx.tokens, json=body)
        cp |= {"publish_id": data["publish_id"], "upload_url": data.get("upload_url")}
        if self.video_source == "url":
            save("uploaded", cp)
        else:
            save("init", cp)
        return cp

    def _upload(self, ctx: PublishContext, m: MediaRef, save: Checkpointer) -> None:
        cp = ctx.checkpoint
        size, chunk, count = int(cp["size"]), int(cp["chunk_size"]), int(cp["chunk_count"])
        assert m.path
        with open(m.path, "rb") as f:
            for i in range(int(cp.get("next_chunk") or 0), count):
                start = i * chunk
                end = size - 1 if i == count - 1 else start + chunk - 1
                f.seek(start)
                data = f.read(end - start + 1)
                req = self.http.build_request(
                    "PUT",
                    str(cp["upload_url"]),
                    content=data,
                    headers={
                        "Content-Type": m.mime or "video/mp4",
                        "Content-Length": str(len(data)),
                        "Content-Range": f"bytes {start}-{end}/{size}",
                    },
                )
                resp = send(self.http, req)
                if resp.status_code in (403, 404, 410):
                    raise TransientError(
                        "TikTok upload URL is no longer valid", code="tiktok_upload_expired"
                    )
                if resp.status_code >= 400:
                    raise classify(resp)
                save("chunk", {"next_chunk": i + 1})
        save("uploaded", {})

    def _init_photos(self, ctx: PublishContext, save: Checkpointer) -> None:
        inbox = self._inbox(ctx)
        s = post_settings(ctx)
        body: dict[str, Any] = {
            "media_type": "PHOTO",
            "post_mode": "MEDIA_UPLOAD" if inbox else "DIRECT_POST",
            "post_info": self._post_info(ctx, photo=True)
            if not inbox
            else {"title": (ctx.title or "")[:PHOTO_TITLE_MAX], "description": ctx.caption},
            "source_info": {
                "source": "PULL_FROM_URL",
                "photo_cover_index": int(s.get("photo_cover_index") or 0),
                "photo_images": [m.url for m in ctx.media],
            },
        }
        data = self._api("POST", "/v2/post/publish/content/init/", ctx.tokens, json=body)
        save("uploaded", {"publish_id": data["publish_id"], "init_at": utcnow().isoformat()})

    def status(self, tokens: TokenSet, publish_id: str) -> dict[str, Any]:
        return self._api(
            "POST", "/v2/post/publish/status/fetch/", tokens, json={"publish_id": publish_id}
        )

    def _upload_fresh(self, ctx: PublishContext) -> bool:
        at = ctx.checkpoint.get("init_at")
        if not at or not ctx.checkpoint.get("upload_url"):
            return False
        from datetime import datetime

        return utcnow() - datetime.fromisoformat(str(at)) < UPLOAD_URL_TTL

    def _result(self, ctx: PublishContext, st: dict[str, Any], publish_id: str) -> PublishResult:
        ids = st.get("publicaly_available_post_id") or st.get("publicly_available_post_id") or []
        if ids:
            pid = str(ids[0])
            return PublishResult(
                remote_id=pid,
                url=f"https://www.tiktok.com/@{ctx.account.handle}/video/{pid}",
                status="published",
                raw=st,
            )
        return PublishResult(remote_id=publish_id, status="processing", raw=st)

    def _resume_point(self, ctx: PublishContext) -> int | None:
        """After a crash mid-upload: how many bytes TikTok has (None if unknown)."""
        try:
            st = self.status(ctx.tokens, str(ctx.checkpoint["publish_id"]))
        except PermanentError:
            return None
        if st.get("status") not in (None, "", "PROCESSING_UPLOAD"):
            return int(ctx.checkpoint.get("size") or 0)  # past the upload stage
        got = st.get("uploaded_bytes")
        return int(got) if got is not None else None

    def _restart(self, save: Checkpointer) -> None:
        save("restart", {"publish_id": None, "upload_url": None, "next_chunk": 0})

    def publish(self, ctx: PublishContext, save: Checkpointer) -> PublishResult:
        cp = ctx.checkpoint
        if cp.get("remote_id"):
            return PublishResult(remote_id=str(cp["remote_id"]), status="processing")
        photos = all(m.kind == "image" for m in ctx.media)
        if cp.get("publish_id") and cp.get("phase") in ("init", "chunk"):
            # Never start over without asking TikTok: the last chunk may have landed.
            have = self._resume_point(ctx)
            size, chunk = int(cp.get("size") or 0), int(cp.get("chunk_size") or 1)
            if have is not None and size and have >= size:
                save("uploaded", {})
            elif have is not None and self._upload_fresh(ctx):
                save("chunk", {"next_chunk": have // chunk})
            elif not self._upload_fresh(ctx):
                self._restart(save)
        if not ctx.checkpoint.get("publish_id"):
            if photos:
                self._init_photos(ctx, save)
            else:
                self._init_video(ctx, ctx.media[0], save)
        if ctx.checkpoint.get("phase") in ("init", "chunk"):
            try:
                self._upload(ctx, ctx.media[0], save)
            except TransientError as exc:
                if exc.code == "tiktok_upload_expired":
                    self._restart(save)
                raise
        publish_id = str(ctx.checkpoint["publish_id"])
        waited = 0.0
        while True:
            st = self.status(ctx.tokens, publish_id)
            state = str(st.get("status") or "")
            if state == "FAILED":
                reason = str(st.get("fail_reason") or "unknown")
                if reason in ("internal", "timeout"):
                    self._restart(save)
                    raise TransientError(
                        f"TikTok failed to process the post ({reason})",
                        code="tiktok_processing_failed",
                    )
                raise PermanentError(
                    f"TikTok couldn't publish the post: {reason}", code=f"tiktok_{reason}"[:64]
                )
            if state in DONE:
                res = self._result(ctx, st, publish_id)
                save("published", {"remote_id": res.remote_id, "tiktok_status": state})
                return res
            if waited >= self.max_wait_s:
                raise TransientError(
                    "TikTok is still processing the post; checking again shortly",
                    code="tiktok_processing",
                    retry_at=utcnow() + timedelta(minutes=2),
                )
            self.sleep(self.poll_s)
            waited += self.poll_s or 1

    def verify(self, ctx: PublishContext, remote_id: str) -> Verification:
        if self._inbox(ctx):
            return Verification(live=True, url=None, status="sent_to_inbox")
        publish_id = str(ctx.checkpoint.get("publish_id") or remote_id)
        st = self.status(ctx.tokens, publish_id)
        if st.get("status") == "FAILED":
            raise PermanentError(
                f"TikTok removed or rejected the post: {st.get('fail_reason')}",
                code="tiktok_rejected",
            )
        res = self._result(ctx, st, publish_id)
        private = post_settings(ctx).get("privacy_level") == "SELF_ONLY"
        done = st.get("status") == "PUBLISH_COMPLETE"
        return Verification(
            live=res.status == "published" or (done and private),
            url=res.url,
            status=str(st.get("status") or ""),
            raw={**st, "remote_id": res.remote_id if res.status == "published" else None},
        )

    def delete(self, ctx: PublishContext, remote_id: str) -> None:
        raise PermanentError(
            "TikTok's API can't delete posts; delete it in the TikTok app",
            code="tiktok_delete_unsupported",
        )

    def post_comment(self, ctx: PublishContext, remote_id: str, text: str) -> str | None:
        raise PermanentError("TikTok's API can't post comments", code="tiktok_no_comments")

    def account_stats(self, tokens: TokenSet, external_id: str) -> dict[str, Any]:
        if tokens.scopes and "user.info.stats" not in tokens.scopes:
            return {}
        user = (
            self._api(
                "GET",
                "/v2/user/info/",
                tokens,
                params={"fields": "follower_count,likes_count,video_count"},
            ).get("user")
            or {}
        )
        return {
            "followers": user.get("follower_count"),
            "likes": user.get("likes_count"),
            "videos": user.get("video_count"),
        }

    def fetch_metrics(self, tokens: TokenSet, remote_ids: list[str]) -> list[MetricSnapshot]:
        if tokens.scopes and SCOPE_LIST not in tokens.scopes:
            return []
        ids = [r for r in remote_ids if r.isdigit()]
        out: list[MetricSnapshot] = []
        for i in range(0, len(ids), 20):
            data = self._api(
                "POST",
                "/v2/video/query/",
                tokens,
                params={"fields": "id,view_count,like_count,comment_count,share_count"},
                json={"filters": {"video_ids": ids[i : i + 20]}},
            )
            for v in data.get("videos") or []:
                out.append(
                    MetricSnapshot(
                        remote_id=str(v.get("id")),
                        views=v.get("view_count"),
                        likes=v.get("like_count"),
                        comments=v.get("comment_count"),
                        shares=v.get("share_count"),
                        raw=v,
                    )
                )
        return out
