"""One connection string per role. The process only gets the credentials it needs."""
import os

import psycopg
from psycopg.rows import dict_row

ENV = {"agent": "AGENT_DATABASE_URL", "approver": "APPROVER_DATABASE_URL", "admin": "DATABASE_URL"}


def connect(role: str, **kw) -> psycopg.Connection:
    url = os.environ.get(ENV[role])
    if not url:
        raise RuntimeError(f'{ENV[role]} is not set; run: eval "$(python -m agent_gate.bootstrap)"')
    return psycopg.connect(url, row_factory=dict_row, **kw)
