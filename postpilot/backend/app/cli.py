"""`postpilot` command line. Every command supports --json for machine (agent) use."""

from __future__ import annotations

import json
import sys
from typing import Any

import typer
from cryptography.fernet import Fernet
from sqlalchemy import select

from app.core.config import get_settings
from app.db.session import get_sessionmaker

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

    with get_sessionmaker()() as db:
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

    with get_sessionmaker()() as db:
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
    with get_sessionmaker()() as db:
        for table in Base.metadata.sorted_tables:
            cols = [c.name for c in table.columns if isinstance(c.type, EncryptedText)]
            pk = [c.name for c in table.primary_key.columns]
            for col in cols:
                rows = db.execute(
                    text(
                        f"SELECT {pk[0]}, {col} FROM {table.name} "  # noqa: S608
                        f"WHERE {col} IS NOT NULL"
                    )
                ).all()
                for row_id, value in rows:
                    db.execute(
                        text(
                            f"UPDATE {table.name} SET {col} = :v "  # noqa: S608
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
