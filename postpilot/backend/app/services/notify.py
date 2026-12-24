"""Notification channels: Slack, Discord, email and signed webhooks, for every event.

Every alert (`alerts.alert`) and a few routine events (a live post published, a post waiting for
approval) fan out to the workspace's channels that subscribe to that event. Delivery runs as a
Celery task with retries; a failing channel records `last_error` and never blocks publishing.

Webhook requests carry `X-PostPilot-Signature: t=<unix>,v1=<hex HMAC-SHA256(secret, "<t>.<body>")>`
so receivers can verify them (and reject replays older than a few minutes).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
import urllib.parse
import uuid
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import security
from app.core.errors import Problem
from app.core.logging import get_logger
from app.core.timeutil import utcnow
from app.db.models import NotificationChannel, Workspace
from app.services import audit

log = get_logger(__name__)

KINDS = ("slack", "discord", "email", "webhook")
EVENTS = {
    "post_published": "A live post went out",
    "publication_failed": "A post failed",
    "post_needs_approval": "A post is waiting for approval",
    "account_needs_reauth": "An account needs reconnecting",
    "coverage_short": "Days below the daily minimum",
    "runway_low": "Content is running low",
    "weekly_summary": "Weekly summary",
    "test": "Test message",
}
SLACK_HOSTS = ("hooks.slack.com",)
DISCORD_HOSTS = ("discord.com", "discordapp.com", "canary.discord.com", "ptb.discord.com")


# --- validation ----------------------------------------------------------------------------------
def check_target(kind: str, target: str) -> str:
    target = target.strip()
    if kind not in KINDS:
        raise Problem(422, "bad_channel_kind", f"kind must be one of {', '.join(KINDS)}")
    if kind == "email":
        if "@" not in target or " " in target or len(target) > 254:
            raise Problem(422, "bad_email", "That doesn't look like an email address")
        return target
    u = urllib.parse.urlsplit(target)
    if u.scheme != "https" or not u.hostname or u.username or u.password:
        raise Problem(422, "bad_url", "Use an https URL without credentials")
    host = u.hostname.lower()
    if kind == "slack" and (host not in SLACK_HOSTS or not u.path.startswith("/services/")):
        raise Problem(
            422, "bad_slack_url", "Use a Slack incoming-webhook URL (https://hooks.slack.com/...)"
        )
    if kind == "discord" and (host not in DISCORD_HOSTS or "/api/webhooks/" not in u.path):
        raise Problem(
            422,
            "bad_discord_url",
            "Use a Discord webhook URL (https://discord.com/api/webhooks/...)",
        )
    return target


def _pinned_post(url: str, body: bytes, headers: dict[str, str]) -> httpx.Response:
    """POST to a public address only (checked at send time, pinned against DNS rebinding)."""
    from app.services.imports import _safe_ip

    u = urllib.parse.urlsplit(url)
    assert u.hostname
    ip = _safe_ip(u.hostname)
    host_ip = f"[{ip}]" if ":" in ip else ip
    port = f":{u.port}" if u.port else ""
    pinned = urllib.parse.urlunsplit(u._replace(netloc=f"{host_ip}{port}"))
    with httpx.Client(timeout=httpx.Timeout(15.0, connect=5.0), follow_redirects=False) as c:
        req = c.build_request(
            "POST",
            pinned,
            content=body,
            headers={
                "Host": u.netloc,
                "Content-Type": "application/json",
                "User-Agent": "PostPilot/1.0",
                **headers,
            },
            extensions={"sni_hostname": u.hostname},
        )
        return c.send(req)


def sign(secret: str, ts: int, body: bytes) -> str:
    mac = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    return f"t={ts},v1={mac}"


def verify_signature(secret: str, header: str, body: bytes, tolerance_s: int = 300) -> bool:
    """Reference implementation for receivers (also used in tests)."""
    try:
        parts = dict(p.split("=", 1) for p in header.split(","))
        ts = int(parts["t"])
    except (ValueError, KeyError):
        return False
    if abs(time.time() - ts) > tolerance_s:
        return False
    return hmac.compare_digest(sign(secret, ts, body), header)


# --- delivery ------------------------------------------------------------------------------------
def payload(
    ws: Workspace, event: str, subject: str, body: str, data: dict[str, Any] | None
) -> dict[str, Any]:
    return {
        "id": uuid.uuid4().hex,
        "event": event,
        "workspace": {"id": str(ws.id), "name": ws.name},
        "subject": subject,
        "body": body,
        "data": data or {},
        "sent_at": utcnow().isoformat(),
    }


def deliver(db: Session, ch: NotificationChannel, msg: dict[str, Any]) -> None:
    """Send one message to one channel. Raises on failure (the task retries)."""
    from app.notify.email import send_email

    subject, body = msg["subject"], msg["body"]
    try:
        if ch.kind == "email":
            send_email(ch.target, f"[PostPilot] {subject}", body)
        else:
            if ch.kind == "slack":
                raw = json.dumps({"text": f"*{subject}*\n{body}"[:39000]}).encode()
                headers: dict[str, str] = {}
            elif ch.kind == "discord":
                raw = json.dumps(
                    {"content": f"**{subject}**\n{body}"[:2000], "allowed_mentions": {"parse": []}}
                ).encode()
                headers = {}
            else:
                raw = json.dumps(msg, separators=(",", ":"), sort_keys=True).encode()
                headers = {
                    "X-PostPilot-Event": msg["event"],
                    "X-PostPilot-Delivery": msg["id"],
                    "X-PostPilot-Signature": sign(ch.secret or "", int(time.time()), raw),
                }
            resp = _pinned_post(ch.target, raw, headers)
            if resp.status_code >= 300:
                raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:200]}")
    except Exception as exc:
        ch.last_error = str(exc)[:500]
        db.commit()
        raise
    ch.last_error = None
    ch.last_sent_at = utcnow()
    db.commit()


def wants(ch: NotificationChannel, event: str) -> bool:
    ev = ch.events or []
    return ch.active and (not ev or "*" in ev or event in ev)


def fanout(
    db: Session,
    ws: Workspace,
    event: str,
    subject: str,
    body: str,
    data: dict[str, Any] | None = None,
) -> int:
    """Queue the event to every subscribed channel. Never raises."""
    from app.workers.tasks.notify import deliver_task

    n = 0
    try:
        chans = [
            c
            for c in db.scalars(
                select(NotificationChannel).where(NotificationChannel.workspace_id == ws.id)
            )
            if wants(c, event)
        ]
        msg = payload(ws, event, subject, body, data)
        db.commit()
        for c in chans:
            try:
                deliver_task.delay(str(c.id), msg)
                n += 1
            except Exception as exc:  # broker down: log, never break the caller
                log.warning("notify.enqueue_failed", channel=str(c.id), error=str(exc)[:200])
    except Exception as exc:
        log.warning("notify.fanout_failed", event=event, error=str(exc)[:200])
    return n


# --- CRUD ----------------------------------------------------------------------------------------
def list_channels(db: Session, ws: Workspace) -> list[NotificationChannel]:
    return list(
        db.scalars(
            select(NotificationChannel)
            .where(NotificationChannel.workspace_id == ws.id)
            .order_by(NotificationChannel.created_at)
        )
    )


def get_channel(db: Session, ws: Workspace, cid: uuid.UUID) -> NotificationChannel:
    c = db.get(NotificationChannel, cid)
    if c is None or c.workspace_id != ws.id:
        raise Problem(404, "channel_not_found", "Notification channel not found")
    return c


def _events(events: list[str] | None) -> list[str]:
    ev = list(dict.fromkeys(events or []))
    bad = [e for e in ev if e != "*" and e not in EVENTS]
    if bad:
        raise Problem(
            422,
            "bad_event",
            f"Unknown event(s): {', '.join(bad)}",
            hint="Events: " + ", ".join(EVENTS),
        )
    return ev


def create_channel(
    db: Session,
    ws: Workspace,
    kind: str,
    name: str,
    target: str,
    events: list[str] | None,
    actor: audit.Actor,
    user_id: uuid.UUID | None = None,
) -> tuple[NotificationChannel, str | None]:
    """Returns the channel and, for webhooks, the signing secret (shown once)."""
    target = check_target(kind, target)
    secret = security.new_token(32) if kind == "webhook" else None
    c = NotificationChannel(
        workspace_id=ws.id,
        kind=kind,
        name=name or kind,
        target=target,
        secret=secret,
        events=_events(events),
        created_by=user_id,
    )
    db.add(c)
    db.flush()
    audit.record(
        db,
        actor,
        "notify.channel_created",
        workspace_id=ws.id,
        entity_type="notification_channel",
        entity_id=str(c.id),
        after={"kind": kind, "name": c.name, "events": c.events},
    )
    db.commit()
    return c, secret


def update_channel(
    db: Session, ws: Workspace, c: NotificationChannel, data: dict[str, Any], actor: audit.Actor
) -> NotificationChannel:
    before = {"name": c.name, "events": c.events, "active": c.active}
    if "target" in data:
        c.target = check_target(c.kind, data["target"])
    if "events" in data:
        c.events = _events(data["events"])
    for k in ("name", "active"):
        if k in data and data[k] is not None:
            setattr(c, k, data[k])
    audit.record(
        db,
        actor,
        "notify.channel_updated",
        workspace_id=ws.id,
        entity_type="notification_channel",
        entity_id=str(c.id),
        before=before,
        after={"name": c.name, "events": c.events, "active": c.active},
    )
    db.commit()
    return c


def delete_channel(db: Session, ws: Workspace, c: NotificationChannel, actor: audit.Actor) -> None:
    audit.record(
        db,
        actor,
        "notify.channel_deleted",
        workspace_id=ws.id,
        entity_type="notification_channel",
        entity_id=str(c.id),
    )
    db.delete(c)
    db.commit()


def test_send(db: Session, ws: Workspace, c: NotificationChannel) -> dict[str, Any]:
    """Send a test message right now (synchronously) and report the result."""
    msg = payload(
        ws,
        "test",
        "PostPilot test message",
        f"If you can read this, the '{c.name}' channel works.",
        {"channel": c.name},
    )
    try:
        deliver(db, c, msg)
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:300]}
    return {"ok": True}
