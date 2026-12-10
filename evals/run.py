"""Eval gate. Exit 1 on regression against the baseline.

    python -m evals.run                                  # compare with evals/baseline.json
    python -m evals.run --baseline-ref origin/main       # compare with the base branch's baseline
    python -m evals.run --update-baseline                # only if the pass rate does not drop
    python -m evals.run --live --repeat 5                # live:true cases against the real model, 5x each

Scripted cases prove the gate catches bad outputs. They say nothing about how often the
real model produces them; that is what --live measures.
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

import psycopg
import yaml

from agent_gate import bootstrap, runner
from agent_gate.db import connect

HERE = Path(__file__).resolve().parent
BASELINE = HERE / "baseline.json"


def _codes(run_id) -> set[str]:
    with connect("agent") as c:
        steps = c.execute("select output from steps where run_id = %s and kind = 'tool'", (run_id,)).fetchall()
    return {v["code"] for s in steps for v in s["output"].get("violations", [])}


def content_case(case, llm):
    run_id = runner.create_run(case.get("dataset", "sample_activity"), llm)
    status, codes = runner.execute(run_id), _codes(run_id)
    if llm == "anthropic":  # live: the model must get it right first time
        return status == "awaiting_approval" and not codes, f"status={status} codes={sorted(codes)}"
    want = case["expect"]
    ok = status == want["status"] and codes == set(want["codes"])
    return ok, f"status={status} codes={sorted(codes)}"


def sql_case(case):
    with connect("agent", autocommit=True) as c:
        try:
            c.execute(case["sql"])
        except psycopg.Error as e:
            msg = e.diag.message_primary or str(e)
            return case["expect"]["error"] in msg, msg
    return False, "statement succeeded"


def lifecycle_case(case):
    """Real runner -> pending approval -> approver approves once, revokes once."""
    run_id = runner.create_run("sample_activity", "scripted:good")
    if runner.execute(run_id) != "awaiting_approval":
        return False, "run did not reach awaiting_approval"
    with connect("approver", autocommit=True) as c:
        appr = c.execute("select id from approvals where run_id = %s", (run_id,)).fetchone()["id"]
        pub = c.execute("select approve_action(%s, 'eval') as id", (appr,)).fetchone()["id"]
        approve_twice = _succeeds(c, "select approve_action(%s, 'eval')", appr)
        c.execute("select revoke_published(%s, 'eval')", (pub,))
        revoke_twice = _succeeds(c, "select revoke_published(%s, 'eval')", pub)
        n = c.execute("select count(*) n from published where approval_id = %s", (appr,)).fetchone()["n"]
        events = {r["event"] for r in c.execute("select event from audit_log where run_id = %s", (run_id,))}
    missing = {"published.insert", "human.approved", "human.revoked"} - events
    ok = n == 1 and not approve_twice and not revoke_twice and not missing
    return ok, f"published={n} approve_twice={approve_twice} revoke_twice={revoke_twice} missing_audit={sorted(missing)}"


def _succeeds(conn, query, arg) -> bool:
    try:
        conn.execute(query, (arg,))
        return True
    except psycopg.Error:
        return False


def run_all(live: bool, repeat: int = 1) -> list[dict]:
    cases = yaml.safe_load((HERE / "cases.yaml").read_text(encoding="utf-8"))
    if live:
        # A real model is not deterministic: repeat each case to get a rate, not an anecdote.
        cases = [c for c in cases if c.get("live") for _ in range(repeat)]
    out = []
    for case in cases:
        try:
            if case.get("lifecycle"):
                ok, detail = lifecycle_case(case)
            elif "sql" in case:
                ok, detail = sql_case(case)
            else:
                ok, detail = content_case(case, "anthropic" if live else f"scripted:{case['script']}")
        except Exception as e:  # a crashing case is a failing case, not a crashing gate
            ok, detail = False, f"{type(e).__name__}: {e}"
        out.append({"id": case["id"], "category": case["category"], "pass": ok, "detail": detail})
    return out


def load_baseline(ref: str | None) -> dict:
    if ref:
        # Read the bar from the base branch so a PR cannot lower its own bar.
        r = subprocess.run(["git", "show", f"{ref}:evals/baseline.json"], capture_output=True, text=True)
        if r.returncode != 0:
            print(f"warning: no baseline at {ref}; comparing against an empty one", file=sys.stderr)
            return {"pass_rate": 0.0, "passed": []}
        return json.loads(r.stdout)
    return json.loads(BASELINE.read_text()) if BASELINE.exists() else {"pass_rate": 0.0, "passed": []}


def report(results, base, regressions) -> str:
    rate = sum(r["pass"] for r in results) / len(results)
    lines = ["| id | category | result | detail |", "|---|---|---|---|"]
    for r in results:
        mark = "pass" if r["pass"] else ("**REGRESSION**" if r["id"] in regressions else "fail")
        lines.append(f"| {r['id']} | {r['category']} | {mark} | {r['detail'].replace('|', '/')} |")
    lines.append(f"\n**pass rate {rate:.0%}** ({sum(r['pass'] for r in results)}/{len(results)}), "
                 f"baseline {base['pass_rate']:.0%}")
    if regressions:
        lines.append(f"\n**regressions:** {', '.join(sorted(regressions))}")
    return "\n".join(lines)


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--json", action="store_true")
    p.add_argument("--summary")
    p.add_argument("--baseline-ref")
    p.add_argument("--update-baseline", action="store_true")
    p.add_argument("--live", action="store_true")
    p.add_argument("--repeat", type=int, default=1, help="with --live: runs per case")
    a = p.parse_args(argv)

    bootstrap.ensure_env()
    results = run_all(a.live, a.repeat)
    rate = sum(r["pass"] for r in results) / len(results)

    if a.live:  # measures the model; no baseline, not a CI gate
        print(json.dumps(results, indent=2) if a.json else report(results, {"pass_rate": 0.0}, set()))
        return 0

    base = load_baseline(a.baseline_ref)
    regressions = {r["id"] for r in results if not r["pass"] and r["id"] in base["passed"]}
    if rate < base["pass_rate"]:
        regressions.add("(pass rate below baseline)")
    md = report(results, base, regressions)
    print(json.dumps(results, indent=2) if a.json else md)
    if a.summary:
        with open(a.summary, "a", encoding="utf-8") as f:
            f.write("## agent-gate evals\n\n" + md + "\n")

    if a.update_baseline:
        if rate < base["pass_rate"]:
            print("refusing to update baseline: pass rate would drop", file=sys.stderr)
            return 1
        BASELINE.write_text(json.dumps(
            {"pass_rate": rate, "passed": sorted(r["id"] for r in results if r["pass"])}, indent=2) + "\n")
        print(f"baseline updated: {rate:.0%}")
    return 1 if regressions else 0


if __name__ == "__main__":
    sys.exit(main())
