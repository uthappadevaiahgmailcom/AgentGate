import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_gate import bootstrap
from agent_gate.db import connect

bootstrap.ensure_env()  # `pytest -q` alone works against a fresh DB


@pytest.fixture
def agent():
    with connect("agent", autocommit=True) as c:
        yield c


@pytest.fixture
def approver():
    with connect("approver", autocommit=True) as c:
        yield c


@pytest.fixture
def admin():
    with connect("admin", autocommit=True) as c:
        yield c


def new_run(agent) -> str:
    return agent.execute(
        "insert into runs (agent, agent_version) values ('test', 'v0') returning id"
    ).fetchone()["id"]


def request_approval(agent, run_id, payload=None) -> str:
    payload = payload or {"title": "t", "intro": "i", "items": []}
    return agent.execute(
        "insert into approvals (run_id, action, payload) values (%s, 'publish_post', %s) returning id",
        (run_id, Jsonb(payload)),
    ).fetchone()["id"]


def denied(conn, query, params=None) -> str:
    """Run a statement that must fail; return the error message."""
    with pytest.raises(psycopg.Error) as e:
        conn.execute(query, params)
    return str(e.value)
