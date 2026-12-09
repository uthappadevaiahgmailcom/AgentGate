"""HTTP surface. Only the decision endpoints touch the approver credential.

ponytail: one process holds both credentials for the demo; in production deploy the
decision endpoints as a separate service that alone has APPROVER_DATABASE_URL.
"""
import hmac
import os
import threading
from contextlib import asynccontextmanager

import psycopg
from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel

from agent_gate import runner
from agent_gate.db import connect


@asynccontextmanager
async def lifespan(app):
    threading.Thread(target=runner.resume_all, daemon=True).start()
    yield


app = FastAPI(title="agent-gate", lifespan=lifespan)


class RunIn(BaseModel):
    dataset: str = "sample_activity"
    llm: str = os.environ.get("AGENT_GATE_LLM", "scripted:good")


@app.post("/runs", status_code=202)
def create_run(body: RunIn, bg: BackgroundTasks):
    try:
        run_id = runner.create_run(body.dataset, body.llm)
    except (ValueError, FileNotFoundError, KeyError) as e:
        raise HTTPException(400, str(e))
    bg.add_task(runner.execute, run_id)
    return {"run_id": run_id}


@app.get("/runs/{run_id}")
def get_run(run_id: str):
    with connect("agent") as c:
        run = c.execute("select * from runs where id = %s", (run_id,)).fetchone()
        if run is None:
            raise HTTPException(404, "run not found")
        q = "select * from {} where run_id = %s order by {}"
        return {
            "run": run,
            "steps": c.execute(q.format("steps", "seq"), (run_id,)).fetchall(),
            "approvals": c.execute(q.format("approvals", "created_at"), (run_id,)).fetchall(),
            "audit": c.execute(q.format("audit_log", "id"), (run_id,)).fetchall(),
        }


@app.get("/approvals")
def list_approvals(status: str = "pending"):
    with connect("agent") as c:
        return c.execute("select * from approvals where status = %s order by created_at", (status,)).fetchall()


def approver(authorization: str = Header(""), x_approver: str = Header("")) -> str:
    token = os.environ.get("APPROVER_TOKEN")
    if not token:
        raise HTTPException(503, "approvals disabled: APPROVER_TOKEN not configured")  # fail closed
    if not hmac.compare_digest(authorization.encode(), f"Bearer {token}".encode()):
        raise HTTPException(401, "bad approver token")
    if not x_approver.strip():
        raise HTTPException(400, "X-Approver header required")
    return x_approver.strip()


def _decide(fn: str, target: str, who: str):
    try:
        with connect("approver") as c:
            row = c.execute(f"select {fn}(%s, %s)::text as result", (target, who)).fetchone()
    except psycopg.Error as e:
        raise HTTPException(409, (e.diag.message_primary or str(e)))
    return {"ok": True, "result": row["result"]}


@app.post("/approvals/{approval_id}/approve")
def approve(approval_id: str, who: str = Depends(approver)):
    return _decide("approve_action", approval_id, who)


@app.post("/approvals/{approval_id}/reject")
def reject(approval_id: str, who: str = Depends(approver)):
    return _decide("reject_action", approval_id, who)


@app.post("/published/{published_id}/revoke")
def revoke(published_id: str, who: str = Depends(approver)):
    return _decide("revoke_published", published_id, who)
