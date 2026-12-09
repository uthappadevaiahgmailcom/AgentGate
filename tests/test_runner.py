import os
import subprocess
import sys
import time
from types import SimpleNamespace

from agent_gate import runner
from agent_gate.llm import AnthropicLLM


def _steps(admin, run_id):
    return admin.execute("select seq, kind, output::text as out from steps where run_id = %s order by seq",
                         (run_id,)).fetchall()


def _count(admin, table, run_id):
    return admin.execute(f"select count(*) n from {table} where run_id = %s", (run_id,)).fetchone()["n"]


def test_happy_path_ends_awaiting_with_one_pending(admin):
    run_id = runner.create_run("sample_activity", "scripted:good")
    assert runner.execute(run_id) == "awaiting_approval"
    assert admin.execute("select count(*) n from approvals where run_id = %s and status = 'pending'",
                         (run_id,)).fetchone()["n"] == 1
    assert _count(admin, "published", run_id) == 0


def test_bad_draft_rejected_nothing_pending(admin):
    run_id = runner.create_run("sample_activity", "scripted:unknown_ref")
    assert runner.execute(run_id) == "failed"
    run = admin.execute("select status, error from runs where id = %s", (run_id,)).fetchone()
    assert run == {"status": "failed", "error": "no_draft_submitted"}
    assert _count(admin, "approvals", run_id) == 0
    assert any('"invented_progress"' in s["out"] for s in _steps(admin, run_id))


def test_kill_9_then_resume(admin):
    env = {**os.environ, "AGENT_GATE_STEP_DELAY": "1.0"}
    proc = subprocess.Popen([sys.executable, "-m", "agent_gate", "run", "--llm", "scripted:good"],
                            env=env, stdout=subprocess.PIPE, text=True)
    run_id = proc.stdout.readline().strip()
    deadline = time.time() + 30
    while len(_steps(admin, run_id)) < 2:
        assert time.time() < deadline, "worker never committed 2 steps"
        time.sleep(0.05)
    proc.kill()  # SIGKILL on POSIX, TerminateProcess on Windows: no cleanup runs
    proc.wait()
    before = _steps(admin, run_id)
    assert 2 <= len(before) < 4, "kill should land mid-run"
    time.sleep(1.5)  # longer than one step: prove the worker is really dead, not orphaned
    assert _steps(admin, run_id) == before
    assert admin.execute("select status from runs where id = %s", (run_id,)).fetchone()["status"] == "running"

    # The dead worker's session lock goes away once Postgres notices the socket closed.
    for _ in range(50):
        status = runner.execute(run_id)
        if status != "locked":
            break
        time.sleep(0.1)
    assert status == "awaiting_approval"

    after = _steps(admin, run_id)
    assert [s["seq"] for s in after] == list(range(len(after)))
    assert _count(admin, "approvals", run_id) == 1
    assert [s for s in after if s["kind"] == "llm"][:len([s for s in before if s["kind"] == "llm"])] == \
           [s for s in before if s["kind"] == "llm"], "pre-kill LLM steps must be byte-identical"


def test_second_worker_gets_locked(agent):
    run_id = runner.create_run("sample_activity", "scripted:good")
    agent.execute("select pg_advisory_lock(hashtextextended(%s, 0))", (run_id,))
    try:
        assert runner.execute(run_id) == "locked"
    finally:
        agent.execute("select pg_advisory_unlock(hashtextextended(%s, 0))", (run_id,))


def test_crash_between_llm_and_tool_does_not_call_llm_again(admin, monkeypatch):
    run_id = runner.create_run("sample_activity", "scripted:good")
    env = {**os.environ, "AGENT_GATE_CRASH_AFTER_STEP": "2"}
    r = subprocess.run([sys.executable, "-m", "agent_gate", "resume", run_id], env=env)
    assert r.returncode == 137
    assert [s["kind"] for s in _steps(admin, run_id)] == ["llm", "tool", "llm"]
    llm_calls = []
    monkeypatch.setattr(runner, "make_llm", lambda spec: SimpleNamespace(
        model="spy", step=lambda *a: llm_calls.append(a) or {"type": "text", "text": "should not happen"}))
    assert runner.execute(run_id) == "awaiting_approval"
    assert llm_calls == []


def test_anthropic_llm_conversion_with_stub_client():
    calls = []

    def create(**kw):
        calls.append(kw)
        return SimpleNamespace(content=[
            SimpleNamespace(type="text", text="Let me look."),
            SimpleNamespace(type="tool_use", id="toolu_x", name="list_activity", input={}),
        ])

    llm = AnthropicLLM(client=SimpleNamespace(messages=SimpleNamespace(create=create)), model="m")
    steps = [{"kind": "llm", "input": {}, "output": {"type": "tool_use", "id": "t1", "name": "list_activity", "input": {}}},
             {"kind": "tool", "input": {"tool_use_id": "t1", "name": "list_activity"}, "output": {"items": []}}]
    msgs = runner.messages_from_steps(steps)
    block = llm.step(runner.SYSTEM, msgs, [])
    assert block == {"type": "tool_use", "id": "toolu_x", "name": "list_activity", "input": {}}
    sent = calls[0]["messages"]
    assert [m["role"] for m in sent] == ["user", "assistant", "user"]
    assert sent[2]["content"][0] == {"type": "tool_result", "tool_use_id": "t1", "content": '{"items": []}'}
    assert calls[0]["model"] == "m" and calls[0]["system"] == runner.SYSTEM

    llm.client.messages.create = lambda **kw: SimpleNamespace(content=[SimpleNamespace(type="text", text="done")])
    assert llm.step("s", msgs, []) == {"type": "text", "text": "done"}
