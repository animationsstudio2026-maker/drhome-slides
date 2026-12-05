"""`postpilot` command line. Every command supports --json for machine (agent) use."""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, NoReturn

import typer
from cryptography.fernet import Fernet
from sqlalchemy import select

from app.agent import ops
from app.core.config import get_settings
from app.core.errors import Problem
from app.db import session as db_session
from app.permissions import Perm

app = typer.Typer(help="PostPilot command line", no_args_is_help=True)
STATE: dict[str, bool] = {"json": False}


@app.callback()
def main(json_out: bool = typer.Option(False, "--json", help="machine-readable output")) -> None:
    STATE["json"] = json_out


def emit(data: Any, human: str | None = None) -> None:
    if STATE["json"]:
        sys.stdout.write(json.dumps(data, default=str) + "\n")
    else:
        typer.echo(human if human is not None else json.dumps(data, indent=2, default=str))


@app.command("create-owner")
def create_owner_cmd(
    email: str = typer.Option(..., prompt=True),
    password: str = typer.Option(..., prompt=True, hide_input=True, confirmation_prompt=True),
    workspace: str = typer.Option("My Workspace"),
    timezone: str = typer.Option(None),
) -> None:
    """Create the first owner and their workspace."""
    from app.services.bootstrap import create_owner

    with db_session.get_sessionmaker()() as db:
        user, ws = create_owner(db, email, password, workspace, timezone)
        emit(
            {"user_id": user.id, "workspace_id": ws.id, "email": user.email},
            f"Created owner {user.email} with workspace '{ws.name}'. Sign in and set up 2FA.",
        )


@app.command("create-agent-token")
def create_agent_token(email: str, name: str = "claude") -> None:
    """Create a full-access agent token for Claude (MCP/CLI). Printed once."""
    from app.db.models import Membership, TokenKind, User, Workspace
    from app.services.tokens import create_token

    with db_session.get_sessionmaker()() as db:
        user = db.scalar(select(User).where(User.email == email.lower()))
        if user is None:
            raise typer.BadParameter(f"no user {email}")
        ws_id = db.scalar(
            select(Membership.workspace_id)
            .where(Membership.user_id == user.id)
            .order_by(Membership.created_at)
        )
        ws = db.get(Workspace, ws_id)
        assert ws is not None
        raw, tok = create_token(db, user, ws, name, TokenKind.AGENT)
        db.commit()
        emit(
            {"token": raw, "workspace_id": ws.id, "scopes": tok.scopes},
            f"Agent token (shown once):\n{raw}",
        )


# --- operating commands (same ops as the MCP server) ----------------------------------------------
@contextmanager
def op_ctx(as_email: str | None) -> Iterator[ops.OpCtx]:
    """Run as a workspace member (default: the first owner). Problems become JSON errors."""
    from app.db.models import ActorType, Membership, User, Workspace
    from app.permissions import perms_for
    from app.services.audit import Actor

    with db_session.get_sessionmaker()() as db:
        q = select(Membership, User).join(User, User.id == Membership.user_id)
        if as_email:
            q = q.where(User.email == as_email.lower())
        else:
            q = q.where(Membership.role == "owner")
        row = db.execute(q.order_by(Membership.created_at).limit(1)).first()
        if row is None:
            fail("no_user", "No matching workspace member", "Run `postpilot create-owner` first.")
        m, user = row
        ws = db.get(Workspace, m.workspace_id)
        assert ws is not None
        actor = Actor(type=ActorType.USER, id=str(user.id), label=f"cli:{user.email}")
        oc = ops.OpCtx(
            db=db,
            workspace=ws,
            actor=actor,
            perms=perms_for(m.role),
            user_id=user.id,
            source="cli",
        )
        try:
            yield oc
        except Problem as p:
            db.rollback()
            fail(p.code, p.detail, p.hint)


def fail(code: str, detail: str | None, hint: str | None = None) -> NoReturn:
    err = {"error": code, "detail": detail, **({"hint": hint} if hint else {})}
    if STATE["json"]:
        sys.stdout.write(json.dumps(err) + "\n")
    else:
        typer.echo(f"error: {detail}" + (f"\nhint: {hint}" if hint else ""), err=True)
    raise typer.Exit(1)


AS = typer.Option(None, "--as", envvar="POSTPILOT_CLI_USER", help="member email")


INLINE = typer.Option(False, "--inline", help="publish in this process (no worker needed)")


def run_inline(oc: ops.OpCtx, results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Execute just-queued publications here and return their final rows."""
    from app.db.models import Publication
    from app.services import publisher

    out = []
    for row in results:
        if "pub" not in row:
            out.append(row)
            continue
        pub = ops.resolve(oc, Publication, row["pub"], "Publication")
        oc.db.commit()
        publisher.execute(pub.id, owner="cli")
        oc.db.expire_all()
        fresh = oc.db.get(Publication, pub.id)
        assert fresh is not None
        new = {**row, "state": fresh.state}
        if fresh.remote_url:
            new["url"] = fresh.remote_url
        if fresh.state_reason and fresh.state != "published":
            new["why"] = fresh.state_reason[:160]
        out.append(new)
    return out


@app.command("status")
def status_cmd(as_email: str | None = AS) -> None:
    """Today per account vs the daily minimum, what needs attention, worker health."""
    with op_ctx(as_email) as oc:
        emit(ops.status(oc))


@app.command("accounts")
def accounts_cmd(as_email: str | None = AS) -> None:
    """Connected accounts."""
    with op_ctx(as_email) as oc:
        emit(ops.list_accounts(oc))


@app.command("demo-account")
def demo_account_cmd(platform: str, as_email: str | None = AS) -> None:
    """Create a dry-run demo account (no platform credentials needed)."""
    from app.services import accounts as accounts_svc

    with op_ctx(as_email) as oc:
        oc.need(Perm.ACCOUNTS_MANAGE)
        a = accounts_svc.create_demo_account(oc.db, oc.workspace, platform, oc.actor)
        oc.db.commit()
        emit({"id": ops.sid(a.id), "p": a.platform, "handle": a.handle, "demo": True})


@app.command("push")
def push_cmd(
    files: list[str] = typer.Argument(..., help="files, bundle folders, or http(s) URLs"),
    title: str | None = typer.Option(None, help="YouTube title (and internal title)"),
    caption: str | None = typer.Option(None, help="caption for every platform"),
    hashtags: str | None = typer.Option(None, help="comma-separated hashtags"),
    to: str | None = typer.Option(None, help="platforms, comma-separated (default: connected)"),
    carousel: bool = typer.Option(False, help="all files form one carousel post"),
    post_now: bool = typer.Option(False, "--post-now", help="publish immediately"),
    queue: bool = typer.Option(False, "--queue", help="add the new posts to the default queue"),
    inline: bool = INLINE,
    as_email: str | None = AS,
) -> None:
    """Create posts from local files (one per file, or one --carousel), bundle folders (video or
    images + caption.txt/meta.json) and URLs (incl. Drive/Dropbox share links)."""
    from app.services import accounts as accounts_svc
    from app.services import imports, media

    with op_ctx(as_email) as oc:
        oc.need(Perm.CONTENT_WRITE)
        if to:
            platforms = [p.strip() for p in to.split(",") if p.strip()]
        else:
            platforms = sorted(
                {a.platform for a in accounts_svc.list_accounts(oc.db, oc.workspace.id)}
            )
        tags = [t.strip() for t in (hashtags or "").split(",") if t.strip()]
        captions: dict[str, dict[str, Any]] = {}
        for p in platforms:
            v: dict[str, Any] = {}
            if title and p == "youtube":
                v["title"] = title
            if caption:
                v["caption"] = caption
            if tags:
                v["hashtags"] = tags
            captions[p] = v
        ids = []
        bundles: list[dict[str, Any]] = []
        for ref in files:
            if ref.startswith(("http://", "https://")):
                asset = imports.import_url(
                    oc.db, oc.workspace, ref, oc.actor, created_by=oc.user_id, source="cli"
                )
                ids.append(str(asset.id))
                continue
            f = Path(ref).expanduser()
            if f.is_dir():
                post, warns = imports.import_bundle(
                    oc.db, oc.workspace, f, oc.actor, source="cli", created_by=oc.user_id
                )
                bundles.append(
                    {
                        "post": ops.sid(post.id),
                        "kind": post.kind,
                        "status": post.status,
                        **({"warnings": warns} if warns else {}),
                    }
                )
                continue
            if not f.is_file():
                fail("file_not_found", f"No file or folder at {ref}")
            with f.open("rb") as fh:
                asset = media.ingest_stream(
                    oc.db,
                    oc.workspace.id,
                    fh,
                    f.name,
                    None,
                    oc.actor,
                    source="cli",
                    source_ref=str(f),
                    created_by=oc.user_id,
                )
            ids.append(str(asset.id))
        oc.db.commit()
        groups = ([ids] if carousel else [[i] for i in ids]) if ids else []
        items = [{"media_ids": g, "title": title, "captions": captions} for g in groups]
        out = ops.add_content(oc, items) if items else {"created": []}
        out["created"] = bundles + out["created"]
        oc.db.commit()
        refs = [c["post"] for c in out["created"]]
        if queue and refs and not post_now:
            out["scheduled"] = ops.schedule(oc, posts_refs=refs)
        if post_now:
            res = ops.change_post(oc, "post_now", refs)["results"]
            out["results"] = run_inline(oc, res) if inline else res
        emit(out)


@app.command("post-now")
def post_now_cmd(
    posts: list[str],
    account: list[str] = typer.Option(None, "--account", help="account id (repeatable)"),
    inline: bool = INLINE,
    as_email: str | None = AS,
) -> None:
    """Publish posts now on their accounts (default: every active account with text)."""
    with op_ctx(as_email) as oc:
        res = ops.change_post(oc, "post_now", posts, account or None)["results"]
        emit({"results": run_inline(oc, res) if inline else res})


@app.command("pub")
def pub_cmd(
    action: str = typer.Argument(..., help="cancel | pause | resume | retry | skip"),
    posts: list[str] = typer.Argument(...),
    confirm: bool = typer.Option(False, "--yes"),
    as_email: str | None = AS,
) -> None:
    """Change publications of posts."""
    with op_ctx(as_email) as oc:
        emit(ops.change_post(oc, action, posts, None, confirm))


@app.command("schedule")
def schedule_cmd(
    posts: list[str] = typer.Argument(None, help="post ids (in order)"),
    batch: str | None = typer.Option(None, help="every post of this batch"),
    mode: str = typer.Option("queue", help="queue | at | spread"),
    queue: str | None = typer.Option(None),
    account: list[str] = typer.Option(None, "--account"),
    at: str | None = typer.Option(None, help="local time for mode=at"),
    start: str | None = typer.Option(None),
    end: str | None = typer.Option(None),
    min_gap: int = typer.Option(60, help="minutes, mode=spread"),
    preview: bool = typer.Option(False),
    as_email: str | None = AS,
) -> None:
    """Book posts into queue slots (or exact times / spread). --preview shows the plan only."""
    with op_ctx(as_email) as oc:
        emit(
            ops.schedule(
                oc, posts, batch, mode, queue, account or None, at, start, end, min_gap, preview
            )
        )


@app.command("calendar")
def calendar_cmd(
    from_day: str | None = typer.Option(None, "--from", help="YYYY-MM-DD"),
    days: int = typer.Option(7),
    detail: bool = typer.Option(False),
    as_email: str | None = AS,
) -> None:
    """Planned vs minimum per day and platform, short days, runway."""
    with op_ctx(as_email) as oc:
        emit(ops.get_schedule(oc, from_day, days, detail))


@app.command("queue")
def queue_cmd(
    name: str | None = typer.Argument(None),
    slot: list[str] = typer.Option(None, "--slot", help="'daily 07:30' (repeatable; replaces)"),
    minimum: int | None = typer.Option(None, "--min", help="daily minimum for its accounts"),
    paused: bool | None = typer.Option(None, "--paused/--active"),
    as_email: str | None = AS,
) -> None:
    """View or change a queue."""
    with op_ctx(as_email) as oc:
        emit(ops.set_queue(oc, name, slot or None, None, None, minimum, None, paused))


@app.command("captions")
def captions_cmd(
    post: str,
    auto: bool = typer.Option(False, "--auto", help="AI captions from the media"),
    instructions: str | None = typer.Option(None, "--instructions"),
    caption: str | None = typer.Option(None, "--caption", help="Same caption for every platform"),
    title: str | None = typer.Option(None, "--title", help="YouTube title"),
    as_email: str | None = AS,
) -> None:
    """Write a post's captions yourself, or --auto to let the server's AI do it."""
    caps: dict[str, dict[str, Any]] | None = None
    if caption is not None or title is not None:
        caps = {p: {"caption": caption or ""} for p in ("youtube", "instagram", "tiktok")}
        if title:
            caps["youtube"]["title"] = title
    with op_ctx(as_email) as oc:
        emit(ops.write_captions(oc, post, caps, auto, instructions))


@app.command("find")
def find_cmd(
    text: str | None = typer.Argument(None),
    status: str | None = typer.Option(None, "--status"),
    tag: str | None = typer.Option(None, "--tag"),
    limit: int = typer.Option(20, "--limit"),
    as_email: str | None = AS,
) -> None:
    """Search posts."""
    with op_ctx(as_email) as oc:
        emit(ops.find(oc, text, status, tag, None, limit))


@app.command("audit")
def audit_cmd(
    action: str | None = typer.Option(None, "--action"),
    limit: int = typer.Option(30, "--limit"),
    as_email: str | None = AS,
) -> None:
    """Recent audit-log entries."""
    with op_ctx(as_email) as oc:
        emit(ops.audit_log(oc, action, None, limit))


@app.command("import-buffer")
def import_buffer_cmd(
    csv_file: Path | None = typer.Option(None, "--csv", help="CSV export to import"),
    platform: list[str] = typer.Option(None, "--platform", help="for CSV rows without one"),
    go: bool = typer.Option(False, "--go", help="import for real (default: preview only)"),
    as_email: str | None = AS,
) -> None:
    """Move queued posts from Buffer: --csv FILE, or its API with BUFFER_ACCESS_TOKEN set."""
    import os

    from app.services import buffer_import as bi

    with op_ctx(as_email) as oc:
        skipped: list[str] = []
        if csv_file is not None:
            items = bi.parse_csv(csv_file.read_text(), oc.workspace.timezone, platform or None)
        else:
            token = os.environ.get("BUFFER_ACCESS_TOKEN")
            if not token:
                fail("token_required", "Set BUFFER_ACCESS_TOKEN or pass --csv")
            items, skipped = bi.fetch_buffer(token)
        rep = bi.apply(oc.db, oc.workspace, items, oc.actor, preview=not go)
        emit({**rep, "found": len(items), "unsupported_profiles": skipped})


@app.command("seed-demo")
def seed_demo_cmd(
    posts_n: int = typer.Option(12, "--posts", help="sample posts to create"),
    as_email: str | None = AS,
) -> None:
    """Try PostPilot without real accounts: demo accounts for every platform, generated sample
    clips, a filled queue for the week, a few dry-run posts already out with simulated metrics."""
    import tempfile

    from app.media import ffmpeg
    from app.services import accounts as acc
    from app.services import analytics as an
    from app.services import media as media_svc
    from app.services import posts as posts_svc
    from app.services import publisher as pub_svc
    from app.services import scheduling as sch

    if not ffmpeg.available():
        fail("ffmpeg_missing", "seed-demo makes sample clips with ffmpeg; install it first")
    with op_ctx(as_email) as oc:
        db, ws, actor = oc.db, oc.workspace, oc.actor
        have = {a.platform for a in sch.active_accounts(db, ws)}
        demo = [
            acc.create_demo_account(db, ws, p, actor)
            for p in ("youtube", "instagram", "tiktok")
            if p not in have
        ]
        colors = ["0x1f6feb", "0x8250df", "0xbf3989", "0x1a7f37", "0x9a6700", "0xcf222e"]
        created = []
        with tempfile.TemporaryDirectory(prefix="pp-demo-") as tmp:
            for i in range(posts_n):
                clip = Path(tmp) / f"demo-{i + 1}.mp4"
                ffmpeg.run(
                    [
                        "-f",
                        "lavfi",
                        "-i",
                        f"color=c={colors[i % len(colors)]}:s=1080x1920:d=6:r=30",
                        "-f",
                        "lavfi",
                        "-i",
                        "sine=frequency=440:duration=6",
                        "-shortest",
                        "-c:v",
                        "libx264",
                        "-preset",
                        "veryfast",
                        "-pix_fmt",
                        "yuv420p",
                        "-c:a",
                        "aac",
                        str(clip),
                    ],
                    timeout=120,
                )
                with clip.open("rb") as f:
                    asset = media_svc.ingest_stream(db, ws.id, f, clip.name, "video/mp4", actor)
                title = f"Demo tip #{i + 1}: save before you spend"
                post, _ = posts_svc.create_post(
                    db,
                    ws,
                    actor,
                    media_ids=[asset.id],
                    title_internal=title,
                    source="cli",
                    variants={
                        "youtube": {
                            "title": title,
                            "caption": "A sample post.",
                            "hashtags": ["shorts", "money"],
                        },
                        "instagram": {
                            "caption": f"{title}. Save this!",
                            "hashtags": ["money", "budgeting"],
                        },
                        "tiktok": {"caption": title, "hashtags": ["fyp", "money"]},
                    },
                )
                created.append(post)
        out_now = created[:3]
        for post in out_now:  # a few go out now (dry-run) so analytics has something
            pub_svc.post_now(db, ws, post, [a.id for a in sch.active_accounts(db, ws)], actor)
        plan = sch.plan_queue(db, ws, created[3:], sch.ensure_default_queue(db, ws))
        sch.commit(db, ws, plan, actor)
        db.commit()
        an.backfill_schedule(db)
        from sqlalchemy import update as sa_update

        from app.core.timeutil import utcnow
        from app.db.models import Publication, PubState

        db.execute(
            sa_update(Publication)
            .where(Publication.state == PubState.PUBLISHED)
            .values(metrics_next_at=utcnow())
        )
        db.commit()
        an.sync_due(db)
        emit(
            {
                "demo_accounts": [a.platform for a in demo],
                "posts": len(created),
                "published_now": len(out_now),
                "queued": len(plan.assignments),
            },
            f"Demo ready: {len(created)} posts, {len(plan.assignments)} queued slots.",
        )


@app.command("analytics")
def analytics_cmd(
    days: int = typer.Option(28, "--days"),
    platform: str | None = typer.Option(None, "--platform"),
    evergreen: bool | None = typer.Option(None, "--evergreen/--no-evergreen", help="fill toggle"),
    as_email: str | None = AS,
) -> None:
    """Totals, top posts, best times, platforms and evergreen setup."""
    with op_ctx(as_email) as oc:
        emit(ops.analytics(oc, days, platform, evergreen))


@app.command("metrics-sync")
def metrics_sync_cmd() -> None:
    """Read metrics that are due now (what the beat task does every 10 minutes)."""
    from app.db.session import get_sessionmaker
    from app.services import analytics as an

    with get_sessionmaker()() as db:
        an.backfill_schedule(db)
        emit(an.sync_due(db))


@app.command("undo")
def undo_cmd(batch: str, as_email: str | None = AS) -> None:
    """Undo a batch: cancel what it scheduled that hasn't posted yet."""
    with op_ctx(as_email) as oc:
        emit(ops.change_post(oc, "undo", None, batch=batch))


@app.command("dispatch-once")
def dispatch_once_cmd() -> None:
    """Run one dispatcher tick here (missed slots, due posts) and a coverage check."""
    from sqlalchemy import select as _select

    from app.db.models import Workspace
    from app.services import publisher, scheduling

    n = publisher.dispatch_once()
    cov = {}
    with db_session.get_sessionmaker()() as db:
        for ws in db.scalars(_select(Workspace)):
            cov[str(ws.id)] = scheduling.check_coverage(db, ws)
            db.commit()
    emit({"enqueued": n, "coverage": cov})


@app.command("post")
def post_cmd(post: str, as_email: str | None = AS) -> None:
    """One post with its captions and publications."""
    with op_ctx(as_email) as oc:
        emit(ops.get_post(oc, post))


@app.command("smoke")
def smoke_cmd(
    platform: str = typer.Argument(..., help="youtube"),
    account: str | None = typer.Option(None, help="account id (default: first live-capable)"),
    upload: Path | None = typer.Option(
        None, exists=True, dir_okay=False, help="also upload this clip PRIVATE, verify, delete"
    ),
    as_email: str | None = AS,
) -> None:
    """Check a real connection: refresh tokens and read the channel.

    Read-only unless --upload is given. Never runs against demo accounts.
    """
    import uuid as _uuid

    from app.db.models import SocialAccount
    from app.platforms.base import AccountInfo, MediaRef, PublishContext
    from app.services import accounts as accounts_svc
    from app.services import media

    with op_ctx(as_email) as oc:
        oc.need(Perm.ACCOUNTS_READ)
        if account:
            acct = ops.resolve(oc, SocialAccount, account, "Account")
        else:
            acct = next(
                (
                    a
                    for a in accounts_svc.list_accounts(oc.db, oc.workspace.id)
                    if a.platform == platform and not a.is_demo
                ),
                None,
            )
        if acct is None or acct.is_demo:
            fail(
                "no_real_account",
                f"No real {platform} account connected",
                "Set the platform keys in .env (SETUP.md), restart, then Connect in Accounts.",
            )
        adapter = accounts_svc.real_adapter(acct.platform)
        steps: dict[str, Any] = {}
        tokens = accounts_svc.tokens_for(oc.db, acct, adapter)
        oc.db.commit()
        steps["auth"] = "ok"
        info = adapter.account_info(tokens)
        steps["account"] = {"id": info.external_id, "handle": info.handle}
        ctx = PublishContext(
            publication_id=f"smoke-{_uuid.uuid4().hex[:8]}",
            idempotency_key=f"smoke-{_uuid.uuid4().hex}",
            tokens=tokens,
            account=AccountInfo(external_id=acct.external_id, handle=acct.handle),
            media=[],
            title="PostPilot smoke test",
            caption="Private test upload from PostPilot; deleted right after.",
            options={"privacy": "private"},
            checkpoint={},
        )
        if upload is not None:
            from app.db.models import MediaAsset

            probed = MediaAsset()
            media._apply_probe(probed, media.probe(upload))
            ctx.media = [
                MediaRef(
                    kind="video",
                    path=str(upload),
                    size=upload.stat().st_size,
                    mime="video/mp4",
                    duration_ms=probed.duration_ms,
                    width=probed.width,
                    height=probed.height,
                )
            ]
        if upload is None:
            emit({"platform": acct.platform, "account": ops.sid(acct.id), **steps})
            return
        pf = adapter.preflight(ctx)
        steps["preflight"] = {"ok": pf.ok, "reason": pf.reason, **pf.info}
        if pf.ok:
            res = adapter.publish(ctx, lambda phase, data: ctx.checkpoint.update(data))
            steps["upload"] = {"remote_id": res.remote_id, "url": res.url}
            ver = adapter.verify(ctx, res.remote_id)
            steps["verify"] = {"live": ver.live, "status": ver.status}
            adapter.delete(ctx, res.remote_id)
            steps["deleted"] = True
        emit({"platform": acct.platform, "account": ops.sid(acct.id), **steps})


@app.command("gen-key")
def gen_key() -> None:
    """Generate a new TOKEN_ENCRYPTION_KEYS entry."""
    key = Fernet.generate_key().decode()
    emit({"key": key}, key)


@app.command("rotate-keys")
def rotate_keys() -> None:
    """Re-encrypt every secret with the first key in TOKEN_ENCRYPTION_KEYS."""
    from sqlalchemy import text

    from app.core import crypto
    from app.db.base import Base, EncryptedText

    n = 0
    with db_session.get_sessionmaker()() as db:
        for table in Base.metadata.sorted_tables:
            cols = [c.name for c in table.columns if isinstance(c.type, EncryptedText)]
            pk = [c.name for c in table.primary_key.columns]
            for col in cols:
                rows = db.execute(
                    text(
                        # Names come from our own model metadata, never from input.
                        f"SELECT {pk[0]}, {col} FROM {table.name} "  # noqa: S608  # nosec B608
                        f"WHERE {col} IS NOT NULL"
                    )
                ).all()
                for row_id, value in rows:
                    db.execute(
                        text(
                            f"UPDATE {table.name} SET {col} = :v "  # noqa: S608  # nosec B608
                            f"WHERE {pk[0]} = :id"
                        ),
                        {"v": crypto.rotate(value), "id": row_id},
                    )
                    n += 1
        db.commit()
    emit({"rotated": n}, f"Re-encrypted {n} values.")


@app.command("config")
def show_config() -> None:
    """Show non-secret settings."""
    s = get_settings()
    safe = {
        k: v
        for k, v in s.model_dump().items()
        if not any(w in k for w in ("secret", "password", "key", "token"))
    }
    emit(safe)


if __name__ == "__main__":
    app()


@app.command("watch")
def watch_cmd(
    action: str = typer.Argument("list", help="list | add | scan | remove"),
    path: str | None = typer.Argument(None, help="folder (add) or watch id (scan/remove)"),
    no_schedule: bool = typer.Option(False, "--no-schedule", help="import only, don't queue"),
    as_email: str | None = AS,
) -> None:
    """Watch folders: new files there become posts and join the queue automatically."""
    from sqlalchemy import select

    from app.db.models import WatchFolder
    from app.services import audit, imports

    with op_ctx(as_email) as oc:
        db, ws = oc.db, oc.workspace
        rows = list(db.scalars(select(WatchFolder).where(WatchFolder.workspace_id == ws.id)))

        def row(w: WatchFolder) -> dict[str, Any]:
            return {
                "id": ops.sid(w.id),
                "path": w.path,
                "auto_schedule": w.auto_schedule,
                "last_scan": w.last_scan_at.isoformat() if w.last_scan_at else None,
                **({"error": w.last_error} if w.last_error else {}),
            }

        def pick() -> WatchFolder:
            hit = [
                w
                for w in rows
                if path and (str(w.id).replace("-", "").endswith(path) or w.path == path)
            ]
            if len(hit) != 1:
                fail("not_found", f"No watch folder {path!r}", "See `postpilot watch list`.")
            return hit[0]

        if action == "list":
            emit({"folders": [row(w) for w in rows]})
        elif action == "add":
            oc.need(Perm.SETTINGS_MANAGE)
            if not path:
                fail("path_required", "Give the folder to watch")
            folder = str(imports.check_root(path))
            if any(w.path == folder for w in rows):
                fail("already_watched", f"{folder} is already watched")
            w = WatchFolder(
                workspace_id=ws.id,
                path=folder,
                auto_schedule=not no_schedule,
                created_by=oc.user_id,
            )
            db.add(w)
            db.flush()
            audit.record(
                db,
                oc.actor,
                "watch.create",
                workspace_id=ws.id,
                entity_type="watch_folder",
                entity_id=str(w.id),
                after={"path": folder},
            )
            db.commit()
            emit(row(w))
        elif action == "scan":
            emit(imports.scan(db, pick()))
        elif action == "remove":
            oc.need(Perm.SETTINGS_MANAGE)
            w = pick()
            audit.record(
                db,
                oc.actor,
                "watch.delete",
                workspace_id=ws.id,
                entity_type="watch_folder",
                entity_id=str(w.id),
                before={"path": w.path},
            )
            db.delete(w)
            db.commit()
            emit({"removed": w.path})
        else:
            fail("unknown_action", f"Unknown action {action!r}", "Use list, add, scan or remove.")
