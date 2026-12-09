from fastapi.testclient import TestClient

from agent_gate import runner
from agent_gate.api import app

client = TestClient(app)  # not used as a context manager: no resume_all thread in tests
AUTH = {"Authorization": "Bearer s3cret", "X-Approver": "alice"}


def _pending_approval():
    run_id = runner.create_run("sample_activity", "scripted:good")
    assert runner.execute(run_id) == "awaiting_approval"
    return run_id, client.get(f"/runs/{run_id}").json()["approvals"][0]["id"]


def test_no_token_configured_is_503(monkeypatch):
    monkeypatch.delenv("APPROVER_TOKEN", raising=False)
    _, appr = _pending_approval()
    assert client.post(f"/approvals/{appr}/approve", headers=AUTH).status_code == 503


def test_approve_flow(monkeypatch, admin):
    monkeypatch.setenv("APPROVER_TOKEN", "s3cret")
    run_id, appr = _pending_approval()
    assert appr in [a["id"] for a in client.get("/approvals?status=pending").json()]
    assert client.post(f"/approvals/{appr}/approve").status_code == 401
    assert client.post(f"/approvals/{appr}/approve",
                       headers={**AUTH, "Authorization": "Bearer wrong"}).status_code == 401

    r = client.post(f"/approvals/{appr}/approve", headers=AUTH)
    assert r.status_code == 200, r.text
    pub = admin.execute("select * from published where approval_id = %s", (appr,)).fetchone()
    assert pub["approved_by"] == "alice" and str(pub["id"]) == r.json()["result"]
    assert client.get(f"/runs/{run_id}").json()["run"]["status"] == "succeeded"

    assert client.post(f"/approvals/{appr}/approve", headers=AUTH).status_code == 409
    assert client.post(f"/published/{pub['id']}/revoke", headers=AUTH).status_code == 200
    assert client.post(f"/published/{pub['id']}/revoke", headers=AUTH).status_code == 409


def test_post_runs_is_202_and_runs_in_background():
    r = client.post("/runs", json={"dataset": "sample_activity", "llm": "scripted:good"})
    assert r.status_code == 202
    assert client.get(f"/runs/{r.json()['run_id']}").json()["run"]["status"] == "awaiting_approval"
    assert client.post("/runs", json={"dataset": "../etc/passwd"}).status_code == 400
