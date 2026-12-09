"""Prove the gate tests can fail: weaken the schema, expect red; rebuild, expect green.

    ADMIN_DATABASE_URL=... python scripts/mutation_check.py
"""
import os
import subprocess
import sys

import psycopg

from agent_gate import bootstrap

MUTATION = """
grant insert, select on published to agent_runner;
create policy oops on published for all to agent_runner using (true) with check (true);
grant execute on function approve_action(uuid, text) to agent_runner;
"""
EXPECT_RED = {"test_1_", "test_2_", "test_3_", "test_7_"}


def pytest_gate(env):
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-rf", "tests/test_gate.py"],
                       env=env, capture_output=True, text=True)
    print(r.stdout[-2500:])
    return r.returncode, {t for t in EXPECT_RED if f"::{t}" in r.stdout}


env = {**os.environ, **bootstrap.bootstrap()}
with psycopg.connect(env["DATABASE_URL"], autocommit=True) as c:
    c.execute(MUTATION)
code, red = pytest_gate(env)
assert code != 0 and red == EXPECT_RED, f"mutation not caught: exit={code} red={sorted(red)}"
print(f"MUTATED: red as expected -> {sorted(red)}\n")

env = {**os.environ, **bootstrap.bootstrap()}
code, _ = pytest_gate(env)
assert code == 0, "restored schema should be green"
print("RESTORED: green")
