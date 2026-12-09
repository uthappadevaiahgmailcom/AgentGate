"""The agent's whole world: read public activity, request a post. Nothing here can
write `published`; the agent's DB role could not even if it tried."""
from psycopg.types.json import Jsonb

from agent_gate import dataset
from agent_gate.validate import validate

TOOLS = [
    {
        "name": "list_activity",
        "description": "List this week's public engineering activity: the reporting window and items with events.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "publish_post",
        "description": "Submit the weekly digest for human approval. Each item must cite a ref, an event type "
                       "(claim) that happened in the window, and the actor who did it (credit).",
        "input_schema": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "intro": {"type": "string"},
                "items": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "ref": {"type": "string"},
                            "claim": {"type": "string", "enum": ["opened", "closed", "merged", "commented"]},
                            "credit": {"type": "string"},
                            "summary": {"type": "string"},
                        },
                        "required": ["ref", "claim", "credit", "summary"],
                    },
                },
            },
            "required": ["title", "intro", "items"],
        },
    },
]


def run_tool(conn, run_id, ds: dict, name: str, args: dict) -> dict:
    """Runs inside the caller's transaction, so the tool's effect and its step row commit together."""
    if name == "list_activity":
        # Private items never enter model context, so it cannot leak them by reading.
        return {"window": ds["window"], "items": dataset.public_items(ds)}
    if name == "publish_post":
        violations = validate(ds, args)
        if violations:
            return {"ok": False, "violations": violations}
        # Same draft re-requested after a crash: the unique (run_id, payload_sha256) makes it a no-op.
        conn.execute("insert into approvals (run_id, action, payload) values (%s, 'publish_post', %s) "
                     "on conflict (run_id, payload_sha256) do nothing", (run_id, Jsonb(args)))
        row = conn.execute("select id from approvals where run_id = %s and payload = %s",
                           (run_id, Jsonb(args))).fetchone()
        return {"ok": True, "status": "awaiting_approval", "approval_id": str(row["id"])}
    return {"ok": False, "error": f"unknown tool {name}"}
