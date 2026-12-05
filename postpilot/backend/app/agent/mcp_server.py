"""MCP server for AI operators (Streamable HTTP at /mcp, bearer agent token).

Tools are task-shaped and return compact JSON. Every call opens its own DB session, acts as the
token's user within the token's workspace, and is audit-logged with actor type `agent`.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Annotated, Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.streamable_http_manager import StreamableHTTPASGIApp
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import Field
from starlette.types import ASGIApp, Receive, Scope, Send

from app import __version__
from app.agent import ops
from app.core.errors import Problem
from app.db import session as db_session
from app.db.models import ActorType, ApiToken, TokenKind, User, Workspace
from app.permissions import perms_for
from app.services.audit import Actor
from app.services.tokens import token_from_raw
from app.services.workspaces import get_membership

INSTRUCTIONS = """\
PostPilot posts short videos and carousels to YouTube Shorts, Instagram and TikTok on a schedule.
Start with `status` (today vs the daily minimum, what needs attention). Ids are short ids from
earlier replies. Typical flow: add_content -> write_captions -> schedule (queue slots; use
preview=true first for big batches) or change_post(action="post_now"). get_schedule shows days
under the minimum; every bulk change returns a batch id that change_post(action="undo") reverts.
Platform limits are enforced by the server; "deferred" means it will post in the next allowed
window, so don't retry. Accounts in dry-run never post for real (url starts with dryrun://).
`analytics` shows what works (top posts, best times) and can turn on evergreen reposting so short
days fill themselves from proven posts."""

TOKEN_STATE_KEY = "pp_token_id"  # noqa: S105 - a dict key, not a secret


def _www_authenticate() -> bytes:
    from app.services.oauth_provider import issuer

    meta = f"{issuer()}/.well-known/oauth-protected-resource"
    return f'Bearer realm="postpilot", resource_metadata="{meta}"'.encode()


class BearerAuth:
    """ASGI wrapper: only valid, unrevoked PostPilot tokens reach the MCP app."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
        auth = headers.get("authorization", "")
        raw = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        token_id = None
        if raw:
            with db_session.get_sessionmaker()() as db:
                tok = token_from_raw(db, raw)
                if tok is not None:
                    user = db.get(User, tok.user_id)
                    if user is not None and user.is_active:
                        token_id = str(tok.id)
                        db.commit()  # last_used_at
        if token_id is None:
            body = json.dumps(
                {
                    "error": "unauthorized",
                    "hint": "Send 'Authorization: Bearer pp_...' (agent token from Settings) "
                    "or connect through OAuth (claude.ai custom connector).",
                }
            ).encode()
            await send(
                {
                    "type": "http.response.start",
                    "status": 401,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"www-authenticate", _www_authenticate()),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return
        scope.setdefault("state", {})[TOKEN_STATE_KEY] = token_id
        await self.app(scope, receive, send)


@contextmanager
def op_context(ctx: Context) -> Iterator[ops.OpCtx]:
    request = ctx.request_context.request
    token_id = getattr(getattr(request, "state", None), TOKEN_STATE_KEY, None)
    if token_id is None:
        raise PermissionError("not authenticated")
    with db_session.get_sessionmaker()() as db:
        tok = db.get(ApiToken, uuid.UUID(token_id))
        if tok is None or tok.revoked_at is not None:
            raise PermissionError("token revoked")
        user = db.get(User, tok.user_id)
        ws = db.get(Workspace, tok.workspace_id)
        m = get_membership(db, tok.user_id, tok.workspace_id)
        if user is None or ws is None or m is None:
            raise PermissionError("token owner is no longer a member of this workspace")
        kind = ActorType.AGENT if tok.kind == TokenKind.AGENT else ActorType.API
        actor = Actor(
            type=kind, id=str(user.id), label=f"{kind.value}:{tok.name}", meta={"token": tok.prefix}
        )
        yield ops.OpCtx(
            db=db,
            workspace=ws,
            actor=actor,
            perms=perms_for(m.role, tok.scopes),
            user_id=user.id,
            source="agent",
        )


def _run(ctx: Context, fn: Callable[[ops.OpCtx], dict[str, Any]]) -> dict[str, Any]:
    """Run an op; turn Problems into compact, actionable error payloads."""
    try:
        with op_context(ctx) as oc:
            return fn(oc)
    except Problem as p:
        err: dict[str, Any] = {"error": p.code, "detail": p.detail}
        if p.hint:
            err["hint"] = p.hint
        return err
    except PermissionError as exc:
        return {"error": "unauthorized", "detail": str(exc)}


def build_server() -> MCPServer:
    server = MCPServer(
        name="postpilot",
        title="PostPilot",
        instructions=INSTRUCTIONS,
        version=__version__,
        warn_on_duplicate_tools=True,
    )

    @server.tool()
    def status(ctx: Context) -> dict[str, Any]:
        """Overview: posts today per account vs its daily minimum (short = still missing),
        items needing attention (failed, paused, deferred with next time) and autopilot health."""
        return _run(ctx, ops.status)

    @server.tool()
    def list_accounts(ctx: Context) -> dict[str, Any]:
        """Connected accounts: platform, handle, dry-run/live, status, daily minimum."""
        return _run(ctx, ops.list_accounts)

    @server.tool()
    def add_content(
        ctx: Context,
        items: Annotated[
            list[dict[str, Any]],
            Field(
                description=(
                    "One post per item. Media from: media_id/media_ids (uploaded), path/paths "
                    "(server files under IMPORT_ROOTS), url/urls (public links, Drive/Dropbox "
                    "share links) or bundle (a folder: video or images + caption.txt/meta.json). "
                    "Images make a carousel (a slideshow Short on YouTube). Optional title, tags, "
                    "captions={platform: {title, caption, hashtags[], first_comment, options}}."
                )
            ),
        ],
    ) -> dict[str, Any]:
        """Create posts from media. Several items share a batch id (undo with change_post).
        Media is fixed per platform automatically; `cant_post_to` lists what can't be fixed."""
        return _run(ctx, lambda oc: ops.add_content(oc, items))

    @server.tool()
    def write_captions(
        ctx: Context,
        post: Annotated[str, Field(description="Post id (short id is fine)")],
        captions: Annotated[
            dict[str, dict[str, Any]] | None,
            Field(
                description=(
                    "{youtube|instagram|tiktok: {title, caption, hashtags[], first_comment, "
                    "options}}. Limits: YouTube title 100, captions 5000/2200/2200."
                )
            ),
        ] = None,
        auto: Annotated[
            bool, Field(description="Let the server's AI (Claude) write them from the media")
        ] = False,
        instructions: Annotated[str | None, Field(description="Guidance for auto")] = None,
    ) -> dict[str, Any]:
        """Set per-platform text: write it yourself in `captions` (no server key needed), or
        auto=true to have the server write it from keyframes + brand voice (needs its key)."""
        return _run(ctx, lambda oc: ops.write_captions(oc, post, captions, auto, instructions))

    @server.tool()
    def change_post(
        ctx: Context,
        action: Annotated[
            str,
            Field(
                description="post_now | reschedule (needs at) | pause | resume | retry | skip | "
                "cancel | undo (needs batch: cancels what that batch scheduled)"
            ),
        ],
        posts: Annotated[list[str] | None, Field(description="Post ids")] = None,
        batch: Annotated[
            str | None, Field(description="Batch id from add_content or schedule")
        ] = None,
        accounts: Annotated[
            list[str] | None,
            Field(description="Account ids; default: all active accounts the post has text for"),
        ] = None,
        at: Annotated[
            str | None, Field(description="For reschedule: local time, e.g. 2027-06-08 18:30")
        ] = None,
        confirm: Annotated[bool, Field(description="Required to cancel several posts")] = False,
    ) -> dict[str, Any]:
        """Publish now or change publications of posts (or a whole batch)."""
        return _run(
            ctx, lambda oc: ops.change_post(oc, action, posts, accounts, confirm, at, batch)
        )

    @server.tool()
    def schedule(
        ctx: Context,
        posts: Annotated[list[str] | None, Field(description="Post ids, in posting order")] = None,
        batch: Annotated[str | None, Field(description="Or: every post of this batch")] = None,
        mode: Annotated[
            str,
            Field(
                description="queue (next open slots, default) | at (exact time) | "
                "spread (evenly between start and end)"
            ),
        ] = "queue",
        queue: Annotated[
            str | None, Field(description="Queue name; default queue if empty")
        ] = None,
        accounts: Annotated[
            list[str] | None, Field(description="Account ids; default: the queue's accounts")
        ] = None,
        at: Annotated[str | None, Field(description="mode=at: local time")] = None,
        start: Annotated[str | None, Field(description="mode=spread: local start")] = None,
        end: Annotated[str | None, Field(description="mode=spread: local end")] = None,
        min_gap_minutes: Annotated[int, Field(description="mode=spread: minimum gap")] = 60,
        preview: Annotated[bool, Field(description="Show the plan without saving it")] = False,
    ) -> dict[str, Any]:
        """Book posts into slots on every target account. Returns counts per day, a batch id
        (undo with change_post(action='undo', batch=...)) and any days still under the minimum."""
        return _run(
            ctx,
            lambda oc: ops.schedule(
                oc, posts, batch, mode, queue, accounts, at, start, end, min_gap_minutes, preview
            ),
        )

    @server.tool()
    def get_schedule(
        ctx: Context,
        from_day: Annotated[
            str | None, Field(description="YYYY-MM-DD (local); default today")
        ] = None,
        days: Annotated[int, Field(description="1-31")] = 7,
        detail: Annotated[bool, Field(description="Also list each item")] = False,
    ) -> dict[str, Any]:
        """Calendar summary: planned/minimum per day per platform, days under the minimum,
        runway in days per account."""
        return _run(ctx, lambda oc: ops.get_schedule(oc, from_day, days, detail))

    @server.tool()
    def set_queue(
        ctx: Context,
        queue: Annotated[
            str | None, Field(description="Queue name; default queue if empty")
        ] = None,
        slots: Annotated[
            list[Any] | None,
            Field(description="Replaces all slots: ['daily 07:30', 'weekdays 13:00', 'Sat 09:30']"),
        ] = None,
        offsets: Annotated[
            dict[str, int] | None,
            Field(description="Minutes after the slot per platform or account id"),
        ] = None,
        accounts: Annotated[
            list[str] | None, Field(description="Replaces the queue's accounts")
        ] = None,
        daily_minimum: Annotated[
            Any, Field(description="int, or {platform: n} for the queue's accounts")
        ] = None,
        warn_above: Annotated[Any, Field(description="int, or {platform: n}")] = None,
        paused: Annotated[bool | None, Field(description="Pause/resume the queue")] = None,
        timezone: Annotated[str | None, Field(description="IANA zone, e.g. Europe/London")] = None,
        create: Annotated[bool, Field(description="Create a new queue named `queue`")] = False,
    ) -> dict[str, Any]:
        """View the queue (no other arguments) or change its slots, offsets, accounts, and the
        accounts' daily minimum / warning level. Queued posts move to fit."""
        return _run(
            ctx,
            lambda oc: ops.set_queue(
                oc,
                queue,
                slots,
                offsets,
                accounts,
                daily_minimum,
                warn_above,
                paused,
                timezone,
                create,
            ),
        )

    @server.tool()
    def get_post(
        ctx: Context, post: Annotated[str, Field(description="Post id")]
    ) -> dict[str, Any]:
        """One post: media, captions per platform, and each publication's state and URL."""
        return _run(ctx, lambda oc: ops.get_post(oc, post))

    @server.tool()
    def find(
        ctx: Context,
        text: Annotated[str | None, Field(description="Words in title or captions")] = None,
        status: Annotated[
            str | None,
            Field(description="draft|approved|scheduled|publishing|published|failed"),
        ] = None,
        tag: Annotated[str | None, Field(description="Internal tag")] = None,
        platform: Annotated[str | None, Field(description="Has text for this platform")] = None,
        limit: Annotated[int, Field(ge=1, le=100)] = 20,
    ) -> dict[str, Any]:
        """Search posts. Returns short ids to use with get_post / change_post / schedule."""
        return _run(ctx, lambda oc: ops.find(oc, text, status, tag, platform, limit))

    @server.tool()
    def audit(
        ctx: Context,
        action: Annotated[
            str | None, Field(description="Action prefix, e.g. post. or schedule.")
        ] = None,
        entity: Annotated[str | None, Field(description="Id (or its short tail)")] = None,
        limit: Annotated[int, Field(ge=1, le=200)] = 30,
    ) -> dict[str, Any]:
        """Who did what, newest first (the append-only audit log)."""
        return _run(ctx, lambda oc: ops.audit_log(oc, action, entity, limit))

    @server.tool()
    def analytics(
        ctx: Context,
        days: Annotated[int, Field(description="Period length in days", ge=1, le=366)] = 28,
        platform: Annotated[str | None, Field(description="youtube|instagram|tiktok")] = None,
        evergreen_fill: Annotated[
            bool | None, Field(description="Turn reposting proven posts into short days on/off")
        ] = None,
        evergreen_rule: Annotated[
            dict[str, Any] | None,
            Field(
                description=(
                    "Add a rule: {name, platforms[], metric: views|engagement|likes, "
                    "min_percentile (80 = top 20%), maturity_days, cooldown_days (>=7), "
                    "max_recycles, only_marked}"
                )
            ),
        ] = None,
    ) -> dict[str, Any]:
        """Performance: totals vs the previous period, top posts, per-platform numbers, best
        posting times (needs 20+ posts a week old) and evergreen setup. Can change evergreen."""
        return _run(
            ctx,
            lambda oc: ops.analytics(oc, days, platform, evergreen_fill, evergreen_rule),
        )

    return server


def mount(app: Any) -> MCPServer:
    """Add /mcp to a FastAPI app. Returns the server (its session manager must run in lifespan)."""
    from starlette.routing import Route

    server = build_server()
    server.streamable_http_app(
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    endpoint = BearerAuth(StreamableHTTPASGIApp(server.session_manager))
    app.router.routes.append(Route("/mcp", endpoint=endpoint, methods=["GET", "POST", "DELETE"]))
    return server
