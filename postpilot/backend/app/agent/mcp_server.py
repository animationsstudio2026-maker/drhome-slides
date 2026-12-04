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
earlier replies. Typical flow: add_content -> write_captions -> change_post(action="post_now").
Platform limits are enforced by the server; "deferred" means it will post in the next allowed
window, so don't retry. Accounts in dry-run never post for real (url starts with dryrun://)."""

TOKEN_STATE_KEY = "pp_token_id"  # noqa: S105 - a dict key, not a secret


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
                    "hint": "Send 'Authorization: Bearer pp_...' (agent token from Settings).",
                }
            ).encode()
            await send(
                {
                    "type": "http.response.start",
                    "status": 401,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"www-authenticate", b'Bearer realm="postpilot"'),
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
                    "One post per item. Keys: media_id/media_ids (uploaded media) or "
                    "path/paths (server files under IMPORT_ROOTS); optional title, tags, captions="
                    "{platform: {title, caption, hashtags[], first_comment, options}}."
                )
            ),
        ],
    ) -> dict[str, Any]:
        """Create posts from media. Several items share a batch id (undo with change_post)."""
        return _run(ctx, lambda oc: ops.add_content(oc, items))

    @server.tool()
    def write_captions(
        ctx: Context,
        post: Annotated[str, Field(description="Post id (short id is fine)")],
        captions: Annotated[
            dict[str, dict[str, Any]],
            Field(
                description=(
                    "{youtube|instagram|tiktok: {title, caption, hashtags[], first_comment, "
                    "options}}. Limits: YouTube title 100, captions 5000/2200/2200."
                )
            ),
        ],
    ) -> dict[str, Any]:
        """Set per-platform text. Write it yourself here; no server AI key is needed."""
        return _run(ctx, lambda oc: ops.write_captions(oc, post, captions))

    @server.tool()
    def change_post(
        ctx: Context,
        action: Annotated[
            str, Field(description="post_now | cancel | pause | resume | retry | skip")
        ],
        posts: Annotated[list[str], Field(description="Post ids")],
        accounts: Annotated[
            list[str] | None,
            Field(description="Account ids; default: all active accounts the post has text for"),
        ] = None,
        confirm: Annotated[bool, Field(description="Required to cancel several posts")] = False,
    ) -> dict[str, Any]:
        """Publish now or change publications. Returns state per account and the live URL."""
        return _run(ctx, lambda oc: ops.change_post(oc, action, posts, accounts, confirm))

    @server.tool()
    def get_post(
        ctx: Context, post: Annotated[str, Field(description="Post id")]
    ) -> dict[str, Any]:
        """One post: media, captions per platform, and each publication's state and URL."""
        return _run(ctx, lambda oc: ops.get_post(oc, post))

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
