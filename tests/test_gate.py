"""The gate: what each DB credential physically cannot do. Real Postgres, real roles."""
import psycopg
import pytest

from conftest import denied, new_run, request_approval


def test_1_agent_cannot_insert_published(agent):
    run = new_run(agent)
    appr = request_approval(agent, run)
    msg = denied(agent, "insert into published (approval_id, run_id, title, body, approved_by) "
                        "values (%s, %s, 'x', '{}', 'me')", (appr, run))
    assert "permission denied for table published" in msg


def test_2_agent_cannot_read_published(agent):
    assert "permission denied for table published" in denied(agent, "select * from published")


def test_3_agent_cannot_approve(agent):
    appr = request_approval(agent, new_run(agent))
    assert "permission denied for table approvals" in denied(
        agent, "update approvals set status = 'approved' where id = %s", (appr,))
    assert "permission denied for function approve_action" in denied(
        agent, "select approve_action(%s, 'me')", (appr,))


def test_4_agent_cannot_forge_approved_row(agent):
    run = new_run(agent)
    msg = denied(agent, "insert into approvals (run_id, action, payload, status, decided_by, decided_at) "
                        "values (%s, 'publish_post', '{}', 'approved', 'me', now())", (run,))
    assert "row-level security" in msg


def test_5_agent_cannot_touch_audit_or_steps(agent):
    run = new_run(agent)
    agent.execute("insert into steps (run_id, seq, kind, input, output) values (%s, 0, 'llm', '{}', '{}')", (run,))
    assert "permission denied for table audit_log" in denied(agent, "delete from audit_log")
    assert "permission denied for table audit_log" in denied(
        agent, "insert into audit_log (actor, event) values ('human', 'human.approved')")
    assert "permission denied for table steps" in denied(agent, "update steps set output = '{}' where run_id = %s", (run,))


def test_6_agent_cannot_rewrite_run_identity(agent):
    run = new_run(agent)
    assert "permission denied for table runs" in denied(agent, "update runs set agent = 'other' where id = %s", (run,))
    # ...and cannot mark its own run succeeded (RLS with check)
    assert "row-level security" in denied(agent, "update runs set status = 'succeeded' where id = %s", (run,))


def test_7_stray_grant_still_blocked_by_rls(agent, admin):
    run = new_run(agent)
    appr = request_approval(agent, run)
    admin.execute("grant insert on published to agent_runner")
    try:
        msg = denied(agent, "insert into published (approval_id, run_id, title, body, approved_by) "
                            "values (%s, %s, 'x', '{}', 'me')", (appr, run))
        assert "row-level security" in msg
    finally:
        admin.execute("revoke insert on published from agent_runner")


def test_8_approve_once_then_revoke_once(agent, approver, admin):
    run = new_run(agent)
    appr = request_approval(agent, run)
    pub = approver.execute("select approve_action(%s, 'alice') as id", (appr,)).fetchone()["id"]
    assert admin.execute("select count(*) n from published where approval_id = %s", (appr,)).fetchone()["n"] == 1
    assert admin.execute("select status from runs where id = %s", (run,)).fetchone()["status"] == "succeeded"
    assert "not pending" in denied(approver, "select approve_action(%s, 'bob')", (appr,))
    approver.execute("select revoke_published(%s, 'alice')", (pub,))
    assert "already revoked" in denied(approver, "select revoke_published(%s, 'alice')", (pub,))
    events = {r["event"] for r in admin.execute("select event from audit_log where run_id = %s", (run,))}
    assert {"human.approved", "human.revoked", "published.insert"} <= events


def test_8b_same_draft_twice_is_noop(agent):
    run = new_run(agent)
    p = {"title": "same", "items": []}
    request_approval(agent, run, p)
    agent.execute("insert into approvals (run_id, action, payload) values (%s, 'publish_post', %s) "
                  "on conflict (run_id, payload_sha256) do nothing", (run, psycopg.types.json.Jsonb(p)))
    assert agent.execute("select count(*) n from approvals where run_id = %s", (run,)).fetchone()["n"] == 1


def test_9_published_immutable_even_for_admin(agent, approver, admin):
    pub = approver.execute("select approve_action(%s, 'alice') as id",
                           (request_approval(agent, new_run(agent)),)).fetchone()["id"]
    assert "immutable" in denied(admin, "update published set title = 'edited' where id = %s", (pub,))
    assert "not allowed" in denied(admin, "delete from published where id = %s", (pub,))
    assert "not allowed" in denied(admin, "delete from audit_log")


@pytest.mark.parametrize("sql", [
    "insert into runs (agent, agent_version) values ('x', 'x')",
    "update approvals set status = 'approved'",
    "delete from approvals",
    "insert into published (approval_id, run_id, title, body, approved_by) "
    "values (gen_random_uuid(), gen_random_uuid(), 'x', '{}', 'x')",
    "update published set revoked_at = now()",
    "insert into audit_log (actor, event) values ('x', 'x')",
])
def test_10_approver_cannot_write_tables(approver, sql):
    assert "permission denied" in denied(approver, sql)


def test_11_audit_written_by_triggers_with_session_user(agent, admin):
    run = new_run(agent)
    request_approval(agent, run)
    rows = admin.execute("select actor, event from audit_log where run_id = %s", (run,)).fetchall()
    assert {"actor": "agent_runner", "event": "runs.insert"} in rows
    assert {"actor": "agent_runner", "event": "approvals.insert"} in rows
