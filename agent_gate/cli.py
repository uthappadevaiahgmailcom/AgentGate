import argparse
import json

from agent_gate import runner
from agent_gate.db import connect


def show(run_id):
    """Reconstruct a whole run from the durable record: steps + approvals + audit."""
    with connect("agent") as c:
        run = c.execute("select * from runs where id = %s", (run_id,)).fetchone()
        if run is None:
            raise SystemExit(f"run {run_id} not found")
        print(f"run {run['id']}  agent={run['agent']}@{run['agent_version']}  status={run['status']}"
              + (f"  error={run['error']}" if run["error"] else ""))
        print(f"  input {json.dumps(run['input'])}")
        for s in c.execute("select * from steps where run_id = %s order by seq", (run_id,)):
            o = s["output"]
            if s["kind"] == "llm":
                what = f"tool_use {o['name']}" if o["type"] == "tool_use" else f"text {o['text'][:60]!r}"
            elif "violations" in o:
                what = "rejected: " + ", ".join(sorted({v["code"] for v in o["violations"]}))
            elif o.get("status") == "awaiting_approval":
                what = f"approval requested {o['approval_id']}"
            else:
                what = f"{len(o.get('items', []))} public items"
            print(f"  step {s['seq']:>2} {s['kind']:<4} {what}")
        for a in c.execute("select * from approvals where run_id = %s order by created_at", (run_id,)):
            print(f"  approval {a['id']} {a['status']}" + (f" by {a['decided_by']}" if a["decided_by"] else ""))
        print("  audit:")
        for e in c.execute("select * from audit_log where run_id = %s order by id", (run_id,)):
            print(f"    {e['at']:%H:%M:%S} {e['actor']:<13} {e['event']}")


def pending():
    with connect("agent") as c:
        for a in c.execute("select * from approvals where status = 'pending' order by created_at"):
            print(f"{a['id']}  run={a['run_id']}  {a['payload'].get('title')!r}  "
                  f"items={len(a['payload'].get('items', []))}  sha256={a['payload_sha256'][:12]}")


def decide(fn, target, who):
    with connect("approver") as c:
        print(c.execute(f"select {fn}(%s, %s)::text as r", (target, who)).fetchone()["r"] or "ok")


def main(argv=None):
    p = argparse.ArgumentParser(prog="agent_gate")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--dataset", default="sample_activity")
    r.add_argument("--llm", default="scripted:good")
    sub.add_parser("resume").add_argument("run_id", nargs="?")
    sub.add_parser("show").add_argument("run_id")
    sub.add_parser("pending")
    for name in ("approve", "reject", "revoke"):
        d = sub.add_parser(name)
        d.add_argument("id")
        d.add_argument("--by", required=True)
    s = sub.add_parser("serve")
    s.add_argument("--port", type=int, default=8000)
    a = p.parse_args(argv)

    if a.cmd == "run":
        run_id = runner.create_run(a.dataset, a.llm)
        print(run_id, flush=True)
        print(runner.execute(run_id))
    elif a.cmd == "resume":
        results = {a.run_id: runner.execute(a.run_id)} if a.run_id else runner.resume_all()
        for k, v in results.items():
            print(k, v)
    elif a.cmd == "show":
        show(a.run_id)
    elif a.cmd == "pending":
        pending()
    elif a.cmd in ("approve", "reject"):
        decide(f"{a.cmd}_action", a.id, a.by)
    elif a.cmd == "revoke":
        decide("revoke_published", a.id, a.by)
    elif a.cmd == "serve":
        import uvicorn
        uvicorn.run("agent_gate.api:app", port=a.port)
