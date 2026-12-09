"""Local/CI only: recreate the database, apply migrations, give the roles passwords.

    eval "$(python -m agent_gate.bootstrap)"

Reads ADMIN_DATABASE_URL (a superuser URL to the `postgres` maintenance DB) and prints
export lines for DATABASE_URL, AGENT_DATABASE_URL, APPROVER_DATABASE_URL.
"""
import os
import secrets
import sys
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import psycopg
from psycopg import sql

MIGRATIONS = Path(__file__).resolve().parent.parent / "supabase" / "migrations"
DB_NAME = os.environ.get("AGENT_GATE_DB", "agent_gate")


def _url(base: str, user: str, password: str, db: str) -> str:
    u = urlsplit(base)
    host = u.hostname + (f":{u.port}" if u.port else "")
    return urlunsplit((u.scheme, f"{user}:{password}@{host}", f"/{db}", u.query, ""))


def bootstrap() -> dict[str, str]:
    admin = os.environ["ADMIN_DATABASE_URL"]
    # Drop/create through the maintenance DB: you cannot drop the DB you are connected to.
    with psycopg.connect(admin, autocommit=True) as c:
        c.execute(sql.SQL("drop database if exists {} with (force)").format(sql.Identifier(DB_NAME)))
        c.execute(sql.SQL("create database {}").format(sql.Identifier(DB_NAME)))

    u = urlsplit(admin)
    env = {"DATABASE_URL": _url(admin, u.username, u.password, DB_NAME)}
    with psycopg.connect(env["DATABASE_URL"], autocommit=True) as c:
        for f in sorted(MIGRATIONS.glob("*.sql")):
            c.execute(f.read_text(encoding="utf-8"))
        for role, var in (("agent_runner", "AGENT_DATABASE_URL"), ("approver", "APPROVER_DATABASE_URL")):
            pw = secrets.token_hex(16)
            c.execute(sql.SQL("alter role {} login password {}").format(sql.Identifier(role), sql.Literal(pw)))
            env[var] = _url(admin, role, pw, DB_NAME)
    return env


def ensure_env() -> None:
    """For pytest/evals: if role URLs are not exported yet, build a fresh DB."""
    if os.environ.get("AGENT_DATABASE_URL"):
        return
    if not os.environ.get("ADMIN_DATABASE_URL"):
        raise RuntimeError("set ADMIN_DATABASE_URL (see README) or run the bootstrap first")
    os.environ.update(bootstrap())


if __name__ == "__main__":
    for k, v in bootstrap().items():
        print(f"export {k}='{v}'")
    print("bootstrap ok", file=sys.stderr)
