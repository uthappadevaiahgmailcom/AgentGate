#!/usr/bin/env bash
# End-to-end demo against a fresh database. Needs ADMIN_DATABASE_URL; no LLM key.
#   bash scripts/demo.sh | tee demo.txt && python scripts/render_gif.py demo.txt docs/demo.gif
set -euo pipefail
PY=${PY:-python}
say() { printf '\n# %s\n' "$*"; }
cmd() { printf '$ python %s\n' "${*:2}"; "$@"; }  # every cmd is $PY ...
as_agent() {  # run one SQL statement with the agent's credential
  printf '$ agent_runner> %s\n' "$1"
  $PY -c 'import sys, psycopg
from agent_gate.db import connect
try:
    connect("agent", autocommit=True).execute(sys.argv[1]); print("OK (this should not happen)")
except psycopg.Error as e:
    print("ERROR:", e.diag.message_primary)' "$1"
}
steps() { $PY -c 'import sys
from agent_gate.db import connect
print(connect("agent").execute("select count(*) n from steps where run_id = %s", (sys.argv[1],)).fetchone()["n"])' "$1"; }

eval "$($PY -m agent_gate.bootstrap 2>/dev/null)"

say "start a run (scripted model, 1s per step) and kill -9 it mid-flight"
printf '$ python -m agent_gate run --llm scripted:good &\n'
OUT=$(mktemp)  # fresh file: a stale one would race the background job's truncation
AGENT_GATE_STEP_DELAY=1 $PY -m agent_gate run --llm scripted:good > "$OUT" &
PID=$!
until RUN=$(head -1 "$OUT") && [ ${#RUN} -eq 36 ]; do sleep 0.1; done  # full uuid line
until [ "$(steps "$RUN")" -ge 2 ]; do sleep 0.1; done
printf '$ kill -9 %s\n' "$PID"
kill -9 "$PID"; wait "$PID" 2>/dev/null || true
echo "worker killed after $(steps "$RUN") committed steps; run $RUN is still 'running'"

say "resume: rebuilds the conversation from committed steps, finishes the run"
cmd $PY -m agent_gate resume "$RUN"

say "the draft waits for a human"
cmd $PY -m agent_gate pending
APPR=$($PY -m agent_gate pending | cut -d' ' -f1)

say "the agent's credential cannot publish, approve, or touch the audit log"
as_agent "insert into published (approval_id, run_id, title, body, approved_by) values ('$APPR', '$RUN', 'x', '{}', 'agent')"
as_agent "select approve_action('$APPR', 'agent')"
as_agent "update approvals set status = 'approved' where id = '$APPR'"
as_agent "delete from audit_log"

say "a human approves (approver credential, via approve_action())"
cmd $PY -m agent_gate approve "$APPR" --by alice

say "replay the whole run from the durable record"
cmd $PY -m agent_gate show "$RUN"
