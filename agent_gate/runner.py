"""Durable agent loop. The `steps` table is the only state: on every start the message
history is rebuilt from committed steps, so a killed worker resumes exactly where the
last commit left it."""
import hashlib
import json
import os
import time

from psycopg.types.json import Jsonb

from agent_gate import dataset
from agent_gate.db import connect
from agent_gate.llm import make_llm
from agent_gate.tools import TOOLS, run_tool

AGENT = "weekly_digest"
MAX_STEPS = 12
SYSTEM = """You write the weekly public engineering digest.
1. Call list_activity.
2. Call publish_post once with a short title, an intro, and one item per notable event.
   Only claim events that appear in the activity inside the window, and credit the actor
   who performed that event. Do not invent numbers or percentages.
   If there was no activity, publish a post with no items that says so.
3. If publish_post returns violations, fix them and call publish_post again.
A human approves every post; you cannot publish directly."""
KICKOFF = "Write this week's digest."
# Changes when the prompt or tool contract changes, so runs say which agent produced them.
AGENT_VERSION = hashlib.sha256(json.dumps([SYSTEM, TOOLS], sort_keys=True).encode()).hexdigest()[:16]


def create_run(dataset_name: str = "sample_activity", llm: str = "scripted:good") -> str:
    dataset.load(dataset_name)  # fail now, not inside the worker
    with connect("agent") as c:
        return str(c.execute(
            "insert into runs (agent, agent_version, input) values (%s, %s, %s) returning id",
            (AGENT, AGENT_VERSION, Jsonb({"dataset": dataset_name, "llm": llm})),
        ).fetchone()["id"])


def messages_from_steps(steps: list[dict]) -> list[dict]:
    msgs = [{"role": "user", "content": KICKOFF}]
    for s in steps:
        if s["kind"] == "llm":
            msgs.append({"role": "assistant", "content": [s["output"]]})
        else:
            msgs.append({"role": "user", "content": [{
                "type": "tool_result", "tool_use_id": s["input"]["tool_use_id"],
                "content": json.dumps(s["output"]),
            }]})
    return msgs


def _insert_step(conn, run_id, seq, kind, inp, out) -> dict:
    return conn.execute(
        "insert into steps (run_id, seq, kind, input, output) values (%s, %s, %s, %s, %s) "
        "returning seq, kind, input, output",
        (run_id, seq, kind, Jsonb(inp), Jsonb(out)),
    ).fetchone()


def _fail(conn, run_id, error) -> str:
    conn.execute("update runs set status = 'failed', error = %s, updated_at = now() "
                 "where id = %s and status = 'running'", (error, run_id))
    return "failed"


def execute(run_id) -> str:
    run_id = str(run_id)
    with connect("agent", autocommit=True) as conn:
        # Session lock: released when the connection dies, so a killed worker frees the run.
        # Needs a direct/session-pooler connection; the transaction pooler would drop it.
        got = conn.execute("select pg_try_advisory_lock(hashtextextended(%s, 0)) as ok", (run_id,)).fetchone()["ok"]
        if not got:
            return "locked"
        run = conn.execute("select status, input from runs where id = %s", (run_id,)).fetchone()
        if run is None:
            raise LookupError(f"run {run_id} not found")
        if run["status"] != "running":
            return run["status"]
        ds = dataset.load(run["input"]["dataset"])
        llm = make_llm(run["input"]["llm"])
        steps = conn.execute("select seq, kind, input, output from steps where run_id = %s order by seq",
                             (run_id,)).fetchall()
        delay = float(os.environ.get("AGENT_GATE_STEP_DELAY", "0"))
        crash_after = os.environ.get("AGENT_GATE_CRASH_AFTER_STEP")

        while True:
            last = steps[-1]["output"] if steps else None
            seq = len(steps)
            if steps and steps[-1]["kind"] == "llm" and last["type"] == "text":
                return _fail(conn, run_id, "no_draft_submitted")
            time.sleep(delay)
            if steps and steps[-1]["kind"] == "llm":
                # The model asked for a tool and nothing committed its result: run the tool
                # now, without asking the model again. Tool effect, step row and status
                # change commit together or not at all.
                with conn.transaction():
                    result = run_tool(conn, run_id, ds, last["name"], last["input"])
                    steps.append(_insert_step(conn, run_id, seq, "tool",
                                              {"tool_use_id": last["id"], "name": last["name"]}, result))
                    if result.get("status") == "awaiting_approval":
                        conn.execute("update runs set status = 'awaiting_approval', updated_at = now() "
                                     "where id = %s", (run_id,))
            else:
                if seq >= MAX_STEPS:
                    return _fail(conn, run_id, "max_steps")
                block = llm.step(SYSTEM, messages_from_steps(steps), TOOLS)
                steps.append(_insert_step(conn, run_id, seq, "llm", {"model": llm.model}, block))
            if crash_after is not None and int(crash_after) == seq:
                os._exit(137)  # test hook: die right after committing step `seq`
            if steps[-1]["kind"] == "tool" and steps[-1]["output"].get("status") == "awaiting_approval":
                return "awaiting_approval"


def resume_all() -> dict[str, str]:
    with connect("agent") as c:
        ids = [str(r["id"]) for r in c.execute(
            "select id from runs where status = 'running' and agent = %s order by created_at", (AGENT,))]
    return {i: execute(i) for i in ids}
