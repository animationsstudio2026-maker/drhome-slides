"""YouTube Data API v3 adapter (Shorts).

Docs checked for this stage:
- Resumable uploads: https://developers.google.com/youtube/v3/guides/using_resumable_upload_protocol
- videos.insert / videos.list / videos.delete, commentThreads.insert
- OAuth 2.0 for web server apps (PKCE, offline access, incremental scopes)
- Errors: https://developers.google.com/youtube/v3/docs/errors

Checkpoint phases (saved before the next external call):
  session_created {upload_url, size}  ->  uploaded {remote_id}  (YouTube creates the video when the
  last byte lands; there is no separate publish call)  ->  published.
Resuming: a saved upload_url is queried with `Content-Range: bytes */size`. 200/201 means the
upload already finished (reconcile: take the returned id, never upload again); 308 gives the
offset to resume from; 404/410 means the session expired before completion, so a new one starts.
"""

from __future__ import annotations

import contextlib
import json
import os
from datetime import datetime, time, timedelta
from typing import Any
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import httpx

from app.core.config import get_settings
from app.core.timeutil import utcnow
from app.platforms.base import (
    AccountInfo,
    AuthError,
    Capabilities,
    Checkpointer,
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

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105 - endpoint URL, not a secret
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
API = "https://www.googleapis.com/youtube/v3"
UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"

SCOPE_UPLOAD = "https://www.googleapis.com/auth/youtube.upload"
SCOPE_READONLY = "https://www.googleapis.com/auth/youtube.readonly"
SCOPE_FORCE_SSL = "https://www.googleapis.com/auth/youtube.force-ssl"  # needed for comments
BASE_SCOPES = [SCOPE_UPLOAD, SCOPE_READONLY]

PT = ZoneInfo("America/Los_Angeles")
SHORT_MAX_MS = 180_000
TITLE_MAX = 100
DESCRIPTION_MAX_BYTES = 5000
CHUNK_QUANTUM = 256 * 1024

# reason -> handling (https://developers.google.com/youtube/v3/docs/errors)
_QUOTA_REASONS = {"quotaExceeded", "dailyLimitExceeded"}
_RATE_REASONS = {"rateLimitExceeded", "userRateLimitExceeded"}
_UPLOAD_CAP_REASONS = {"uploadLimitExceeded"}
_AUTH_REASONS = {"authError", "insufficientPermissions", "forbidden", "unauthorized"}
_PERMANENT_REASONS = {
    "invalidTitle",
    "invalidDescription",
    "invalidTags",
    "invalidCategoryId",
    "invalidPublishAt",
    "invalidRecordingDetails",
    "invalidVideoGameRating",
    "invalidFilename",
    "mediaBodyRequired",
    "youtubeSignupRequired",
    "defaultLanguageNotSet",
    "invalidVideoMetadata",
    "badContent",
}


def next_quota_reset(now: datetime | None = None) -> datetime:
    """YouTube Data API quota resets at midnight Pacific time."""
    local = (now or utcnow()).astimezone(PT)
    nxt = datetime.combine(local.date() + timedelta(days=1), time(0, 0), tzinfo=PT)
    return nxt.astimezone(ZoneInfo("UTC")) + timedelta(minutes=2)


def short_url(video_id: str) -> str:
    return f"https://www.youtube.com/shorts/{video_id}"


def classify(resp: httpx.Response) -> PlatformError:
    """Map a failed YouTube response to a typed error."""
    body = safe_json(resp)
    raw_err = body.get("error")
    err: dict[str, Any] = raw_err if isinstance(raw_err, dict) else {}
    errors = err.get("errors") or [{}]
    reason = str(errors[0].get("reason") or err.get("status") or "")
    message = str(err.get("message") or body.get("error_description") or resp.reason_phrase)
    rid = request_id(resp)
    kw: dict[str, Any] = {
        "code": f"youtube_{reason}" if reason else f"youtube_http_{resp.status_code}",
        "http_status": resp.status_code,
        "request_id": rid,
        "detail": err or body,
    }
    status = resp.status_code
    if reason in _QUOTA_REASONS:
        return RateLimitedError(
            "YouTube API quota for this Google Cloud project is used up until midnight PT",
            retry_at=next_quota_reset(),
            **kw,
        )
    if reason in _UPLOAD_CAP_REASONS:
        return RateLimitedError(
            "This channel hit YouTube's 24-hour upload limit",
            retry_at=utcnow() + timedelta(hours=24),
            **kw,
        )
    if reason in _RATE_REASONS or status == 429:
        return RateLimitedError(
            f"YouTube rate limit: {message}", retry_at=retry_after(resp, 300), **kw
        )
    if status == 401 or reason in _AUTH_REASONS or body.get("error") == "invalid_grant":
        if reason == "youtubeSignupRequired":
            return PermanentError("This Google account has no YouTube channel yet", **kw)
        return AuthError(f"YouTube authorization failed: {message}", **kw)
    if status >= 500:
        return TransientError(f"YouTube server error: {message}", **kw)
    if reason in _PERMANENT_REASONS or status in (400, 403, 404, 409, 413, 422):
        return PermanentError(f"YouTube rejected the request: {message}", **kw)
    return TransientError(f"YouTube HTTP {status}: {message}", **kw)


def _clean_text(s: str) -> str:
    # YouTube rejects '<' and '>' in titles and descriptions.
    return s.replace("<", "\u2039").replace(">", "\u203a")  # single angle quotes


def build_metadata(ctx: PublishContext) -> dict[str, Any]:
    o = ctx.options
    title = _clean_text((ctx.title or ctx.caption.split("\n", 1)[0] or "Short").strip())[:TITLE_MAX]
    description = _clean_text(ctx.caption)
    if len(description.encode()) > DESCRIPTION_MAX_BYTES:
        description = description.encode()[:DESCRIPTION_MAX_BYTES].decode("utf-8", "ignore")
    status: dict[str, Any] = {
        "privacyStatus": o.get("privacy", "public"),
        "selfDeclaredMadeForKids": bool(o.get("made_for_kids", False)),
        "embeddable": bool(o.get("embeddable", True)),
    }
    if o.get("contains_synthetic_media") is not None:
        status["containsSyntheticMedia"] = bool(o["contains_synthetic_media"])
    if o.get("publish_at"):  # native scheduling: upload private, YouTube flips it public
        status["privacyStatus"] = "private"
        status["publishAt"] = o["publish_at"]
    snippet: dict[str, Any] = {
        "title": title,
        "description": description,
        "categoryId": str(o.get("category_id", "22")),
    }
    if o.get("tags"):
        snippet["tags"] = [str(t)[:100] for t in o["tags"]][:30]
    if o.get("default_language"):
        snippet["defaultLanguage"] = o["default_language"]
    return {"snippet": snippet, "status": status}


class YouTubeAdapter:
    platform = Platform.YOUTUBE
    capabilities = Capabilities(
        video=True,
        carousel=False,
        first_comment=True,
        native_schedule=True,
        max_caption_chars=5000,
        max_title_chars=TITLE_MAX,
        max_hashtags=15,  # more than 15 hashtags makes YouTube ignore all of them
    )

    def __init__(self, client: httpx.Client | None = None) -> None:
        s = get_settings()
        self.client_id = s.google_client_id or ""
        self.client_secret = s.google_client_secret or ""
        self.chunk_size = max(1, s.youtube_chunk_size_mb) * 1024 * 1024
        self.chunk_size -= self.chunk_size % CHUNK_QUANTUM
        self.http = client or make_client()

    # --- OAuth ----------------------------------------------------------------------------------
    def authorization_url(
        self, state: str, code_challenge: str, redirect_uri: str, scopes: list[str] | None = None
    ) -> str:
        q = {
            "client_id": self.client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": " ".join(scopes or BASE_SCOPES),
            "access_type": "offline",
            "prompt": "consent",  # always return a refresh token
            "include_granted_scopes": "true",
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        }
        return f"{AUTH_URL}?{urlencode(q)}"

    def _token_request(self, data: dict[str, str]) -> dict[str, Any]:
        req = self.http.build_request(
            "POST",
            TOKEN_URL,
            data={**data, "client_id": self.client_id, "client_secret": self.client_secret},
        )
        resp = send(self.http, req)
        body = safe_json(resp)
        if resp.status_code >= 500:
            raise TransientError("Google token endpoint error", http_status=resp.status_code)
        if resp.status_code != 200:
            err = str(body.get("error", "token_error"))
            msg = str(body.get("error_description", err))
            if err in ("invalid_grant", "unauthorized_client", "invalid_client"):
                raise AuthError(f"Google refused the token request: {msg}", code=f"google_{err}")
            raise PermanentError(f"Google token request failed: {msg}", code=f"google_{err}")
        return body

    @staticmethod
    def _tokens(body: dict[str, Any], previous_refresh: str | None = None) -> TokenSet:
        expires = utcnow() + timedelta(seconds=int(body.get("expires_in", 3600)))
        return TokenSet(
            access_token=str(body["access_token"]),
            refresh_token=body.get("refresh_token") or previous_refresh,
            access_expires_at=expires,
            scopes=str(body.get("scope", "")).split(),
        )

    def exchange_code(self, code: str, code_verifier: str, redirect_uri: str) -> TokenSet:
        body = self._token_request(
            {
                "grant_type": "authorization_code",
                "code": code,
                "code_verifier": code_verifier,
                "redirect_uri": redirect_uri,
            }
        )
        return self._tokens(body)

    def refresh(self, tokens: TokenSet) -> TokenSet:
        if not tokens.refresh_token:
            raise AuthError(
                "No refresh token stored; reconnect the channel", code="no_refresh_token"
            )
        body = self._token_request(
            {"grant_type": "refresh_token", "refresh_token": tokens.refresh_token}
        )
        new = self._tokens(body, previous_refresh=tokens.refresh_token)
        if not new.scopes:
            new.scopes = tokens.scopes
        return new

    def revoke(self, tokens: TokenSet) -> None:
        token = tokens.refresh_token or tokens.access_token
        req = self.http.build_request("POST", REVOKE_URL, data={"token": token})
        with contextlib.suppress(PlatformError):  # best effort
            send(self.http, req)

    # --- helpers ----------------------------------------------------------------------------------
    def _api(
        self,
        method: str,
        path: str,
        tokens: TokenSet,
        *,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
    ) -> httpx.Response:
        req = self.http.build_request(
            method,
            f"{API}/{path}",
            params=params,
            json=json_body,
            headers={"Authorization": f"Bearer {tokens.access_token}"},
        )
        resp = send(self.http, req)
        if resp.status_code >= 400:
            raise classify(resp)
        return resp

    def account_info(self, tokens: TokenSet) -> AccountInfo:
        resp = self._api(
            "GET", "channels", tokens, params={"part": "snippet,contentDetails", "mine": "true"}
        )
        items = safe_json(resp).get("items") or []
        if not items:
            raise PermanentError(
                "This Google account has no YouTube channel", code="youtube_no_channel"
            )
        ch = items[0]
        sn = ch.get("snippet", {})
        thumbs = sn.get("thumbnails", {})
        avatar = (thumbs.get("default") or thumbs.get("medium") or {}).get("url")
        uploads = ch.get("contentDetails", {}).get("relatedPlaylists", {}).get("uploads")
        return AccountInfo(
            external_id=str(ch["id"]),
            handle=sn.get("customUrl") or sn.get("title") or ch["id"],
            display_name=sn.get("title"),
            avatar_url=avatar,
            meta={"uploads_playlist": uploads},
        )

    # --- publishing ---------------------------------------------------------------------------
    def preflight(self, ctx: PublishContext) -> Preflight:
        if not ctx.media or ctx.media[0].kind != "video":
            raise PermanentError(
                "YouTube Shorts needs a video (carousels are converted to a slideshow first)",
                code="youtube_needs_video",
            )
        m = ctx.media[0]
        warnings: list[str] = []
        if m.duration_ms and m.duration_ms > SHORT_MAX_MS and not ctx.options.get("allow_long"):
            raise PermanentError(
                f"Video is {m.duration_ms / 1000:.0f}s; Shorts must be 3 minutes or less",
                code="youtube_too_long_for_short",
            )
        if m.width and m.height and m.width > m.height:
            warnings.append("landscape video will be published as a regular video, not a Short")
        if not m.path or not os.path.exists(m.path):
            raise PermanentError("Media file is missing from storage", code="media_missing")
        return Preflight(ok=True, info={"warnings": warnings})

    def _start_session(self, ctx: PublishContext, size: int, mime: str) -> str:
        params = {"uploadType": "resumable", "part": "snippet,status"}
        if ctx.options.get("notify_subscribers") is False:
            params["notifySubscribers"] = "false"
        req = self.http.build_request(
            "POST",
            UPLOAD_URL,
            params=params,
            content=json.dumps(build_metadata(ctx)).encode(),
            headers={
                "Authorization": f"Bearer {ctx.tokens.access_token}",
                "Content-Type": "application/json; charset=UTF-8",
                "X-Upload-Content-Length": str(size),
                "X-Upload-Content-Type": mime,
            },
        )
        resp = send(self.http, req)
        if resp.status_code >= 400:
            raise classify(resp)
        location = resp.headers.get("location")
        if not location:
            raise TransientError("YouTube did not return an upload session URL")
        return location

    def _query_session(self, ctx: PublishContext, url: str, size: int) -> tuple[str, Any]:
        """Ask a resumable session what it has.

        Returns ("done", video) | ("offset", bytes_received) | ("gone", None).
        """
        req = self.http.build_request(
            "PUT",
            url,
            headers={
                "Authorization": f"Bearer {ctx.tokens.access_token}",
                "Content-Range": f"bytes */{size}",
                "Content-Length": "0",
            },
        )
        resp = send(self.http, req)
        if resp.status_code in (200, 201):
            return "done", safe_json(resp)
        if resp.status_code == 308:
            return "offset", _received(resp)
        if resp.status_code in (404, 410):
            return "gone", None
        raise classify(resp)

    def _upload_from(
        self, ctx: PublishContext, url: str, path: str, size: int, start: int, mime: str
    ) -> dict[str, Any]:
        offset = start
        with open(path, "rb") as f:
            while True:
                f.seek(offset)
                chunk = f.read(self.chunk_size)
                end = offset + len(chunk) - 1
                req = self.http.build_request(
                    "PUT",
                    url,
                    content=chunk,
                    headers={
                        "Authorization": f"Bearer {ctx.tokens.access_token}",
                        "Content-Type": mime,
                        "Content-Range": f"bytes {offset}-{end}/{size}",
                    },
                )
                try:
                    resp = send(self.http, req)
                except TransientError:
                    # Network blip mid-chunk: ask the session where it got to and continue.
                    state, value = self._query_session(ctx, url, size)
                    if state == "done":
                        return dict(value)
                    if state == "gone":
                        raise
                    offset = int(value)
                    continue
                if resp.status_code in (200, 201):
                    return safe_json(resp)
                if resp.status_code == 308:
                    offset = _received(resp)
                    if offset >= size:
                        raise TransientError("YouTube kept the session open after the last byte")
                    continue
                if resp.status_code in (404, 410):
                    raise TransientError("upload session expired", code="youtube_session_expired")
                raise classify(resp)

    def publish(self, ctx: PublishContext, save: Checkpointer) -> PublishResult:
        cp = ctx.checkpoint
        if cp.get("remote_id"):
            vid = str(cp["remote_id"])
            return PublishResult(remote_id=vid, url=short_url(vid), status="processing")
        media = ctx.media[0]
        if not media.path:
            raise PermanentError("Media file is missing from storage", code="media_missing")
        size = media.size or os.path.getsize(media.path)
        mime = media.mime or "video/*"

        url = cp.get("upload_url")
        start = 0
        if url and int(cp.get("size", -1)) == size:
            state, value = self._query_session(ctx, url, size)
            if state == "done":  # reconcile: the earlier attempt finished
                video = dict(value)
                save("uploaded", {"remote_id": video["id"]})
                return PublishResult(remote_id=video["id"], url=short_url(video["id"]), raw=video)
            if state == "offset":
                start = int(value)
            else:
                url = None
        if not url:
            url = self._start_session(ctx, size, mime)
            save("session_created", {"upload_url": url, "size": size})
        try:
            video = self._upload_from(ctx, url, media.path, size, start, mime)
        except TransientError as exc:
            if exc.code == "youtube_session_expired":
                save("session_created", {"upload_url": None, "size": size})
            raise
        if "id" not in video:
            raise TransientError("YouTube finished the upload without returning a video id")
        save("uploaded", {"remote_id": video["id"]})
        return PublishResult(
            remote_id=str(video["id"]), url=short_url(video["id"]), status="processing", raw=video
        )

    def verify(self, ctx: PublishContext, remote_id: str) -> Verification:
        resp = self._api(
            "GET",
            "videos",
            ctx.tokens,
            params={"part": "status,processingDetails", "id": remote_id},
        )
        items = safe_json(resp).get("items") or []
        if not items:
            return Verification(live=False, status="not_found")
        st = items[0].get("status", {})
        upload = st.get("uploadStatus")
        if upload in ("rejected", "failed", "deleted"):
            reason = st.get("rejectionReason") or st.get("failureReason") or upload
            raise PermanentError(f"YouTube {upload} the video: {reason}", code=f"youtube_{upload}")
        privacy = st.get("privacyStatus")
        raw = {"uploadStatus": upload, "privacyStatus": privacy}
        if (
            ctx.options.get("privacy", "public") == "public"
            and privacy == "private"
            and not st.get("publishAt")
        ):
            raw["locked_private"] = True  # unverified API project: uploads are forced private
        return Verification(
            live=upload in ("uploaded", "processed"),
            url=short_url(remote_id),
            status=upload,
            raw=raw,
        )

    def delete(self, ctx: PublishContext, remote_id: str) -> None:
        self._api("DELETE", "videos", ctx.tokens, params={"id": remote_id})

    def post_comment(self, ctx: PublishContext, remote_id: str, text: str) -> str | None:
        if ctx.tokens.scopes and SCOPE_FORCE_SSL not in ctx.tokens.scopes:
            raise AuthError(
                "First comments need the youtube.force-ssl permission; reconnect with comments on",
                code="youtube_missing_comment_scope",
            )
        body = {
            "snippet": {
                "videoId": remote_id,
                "topLevelComment": {"snippet": {"textOriginal": text[:10000]}},
            }
        }
        resp = self._api(
            "POST", "commentThreads", ctx.tokens, params={"part": "snippet"}, json_body=body
        )
        cid = safe_json(resp).get("id")
        return str(cid) if cid else None

    def account_stats(self, tokens: TokenSet, external_id: str) -> dict[str, Any]:
        resp = self._api("GET", "channels", tokens, params={"part": "statistics", "mine": "true"})
        items = safe_json(resp).get("items") or [{}]
        st = items[0].get("statistics", {})
        return {
            "followers": None
            if st.get("hiddenSubscriberCount")
            else _int(st.get("subscriberCount")),
            "views": _int(st.get("viewCount")),
            "videos": _int(st.get("videoCount")),
        }

    def fetch_metrics(self, tokens: TokenSet, remote_ids: list[str]) -> list[MetricSnapshot]:
        out: list[MetricSnapshot] = []
        for i in range(0, len(remote_ids), 50):
            ids = ",".join(remote_ids[i : i + 50])
            resp = self._api("GET", "videos", tokens, params={"part": "statistics", "id": ids})
            for item in safe_json(resp).get("items") or []:
                s = item.get("statistics", {})
                out.append(
                    MetricSnapshot(
                        remote_id=item["id"],
                        views=_int(s.get("viewCount")),
                        likes=_int(s.get("likeCount")),
                        comments=_int(s.get("commentCount")),
                        raw=s,
                    )
                )
        return out


def _received(resp: httpx.Response) -> int:
    """Bytes the server has, from a 308 Range header like 'bytes=0-524287'."""
    rng = resp.headers.get("range")
    if not rng or "-" not in rng:
        return 0
    return int(rng.rsplit("-", 1)[1]) + 1


def _int(v: Any) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None
