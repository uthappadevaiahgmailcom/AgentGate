"""LLM behind one method: step(system, messages, tools) -> one content block, either
{"type": "text", "text": ...} or {"type": "tool_use", "id", "name", "input"}."""
import os
from pathlib import Path

import yaml

SCRIPTS = Path(__file__).resolve().parent.parent / "evals" / "scripts.yaml"


class ScriptedLLM:
    """Deterministic: the Nth assistant turn returns the Nth script entry. Because the
    position comes from the message history, a resumed run continues where it left off."""

    def __init__(self, name: str):
        self.model = f"scripted:{name}"
        self.script = yaml.safe_load(SCRIPTS.read_text(encoding="utf-8"))[name]

    def step(self, system, messages, tools):
        n = sum(m["role"] == "assistant" for m in messages)
        if n >= len(self.script):
            return {"type": "text", "text": "(script finished)"}
        e = self.script[n]
        if "text" in e:
            return {"type": "text", "text": e["text"]}
        return {"type": "tool_use", "id": f"toolu_{n:02d}", "name": e["tool"], "input": e.get("input", {})}


class AnthropicLLM:
    def __init__(self, client=None, model=None):
        if client is None:
            import anthropic
            client = anthropic.Anthropic()
        self.client = client
        self.model = model or os.environ.get("AGENT_GATE_MODEL", "claude-sonnet-5-5")

    def step(self, system, messages, tools):
        resp = self.client.messages.create(model=self.model, max_tokens=4096, system=system,
                                           messages=messages, tools=tools)
        # One block per step keeps the step log simple. If the model asks for several
        # tools at once we run the first; the stored history only shows that one, so
        # every tool_use in the transcript still has exactly one tool_result.
        for b in resp.content:
            if b.type == "tool_use":
                return {"type": "tool_use", "id": b.id, "name": b.name, "input": b.input}
        return {"type": "text", "text": "".join(b.text for b in resp.content if b.type == "text")}


def make_llm(spec: str):
    if spec.startswith("scripted:"):
        return ScriptedLLM(spec.split(":", 1)[1])
    if spec == "anthropic":
        return AnthropicLLM()
    raise ValueError(f"unknown llm spec {spec!r} (use scripted:<name> or anthropic)")
