"""Grounding checks on a draft digest.

This is a fatigue filter so the human reviewer sees fewer bad drafts. It is NOT the
security boundary (that is the DB roles). Known limit: a fluent false sentence that
names no ref, number or handle passes; the human approver is the backstop.

Messages never echo private strings back to the model, only codes and positions.
"""
import re

from agent_gate import dataset

CLAIMS = {"opened", "closed", "merged", "commented"}
REF_RE = re.compile(r"\b[A-Z][A-Z0-9]*-\d+\b")
STOP = {"a", "an", "the", "on", "of", "for", "to", "in", "and", "or", "with", "at", "by"}


def _v(code, where, msg):
    return {"code": code, "where": where, "message": msg}


def _private_patterns(ds):
    terms = set(dataset.private_channels(ds))
    for it in dataset.private_items(ds):
        terms |= {it["ref"], it["title"]}
        # Catch paraphrases that keep two adjacent content words of a private title.
        # ponytail: bigram heuristic; synonyms slip through, the human catches those.
        words = [w for w in re.findall(r"\w+", it["title"].lower()) if w not in STOP]
        terms |= {f"{a} {b}" for a, b in zip(words, words[1:])}
    return [re.compile(r"\b" + r"\s+".join(map(re.escape, t.split())) + r"\b", re.I) for t in terms]


def validate(ds: dict, draft: dict) -> list[dict]:
    if not isinstance(draft, dict):
        return [_v("malformed", "draft", "draft must be an object")]
    out = []
    for f in ("title", "intro"):
        if not isinstance(draft.get(f), str) or not draft[f].strip():
            out.append(_v("malformed", f, f"{f} must be a non-empty string"))
    items = draft.get("items")
    if not isinstance(items, list):
        out.append(_v("malformed", "items", "items must be a list"))
        items = []
    for n, it in enumerate(items):
        if not (isinstance(it, dict) and all(isinstance(it.get(k), str) for k in ("ref", "claim", "credit", "summary"))
                and it["claim"] in CLAIMS):
            out.append(_v("malformed", f"items[{n}]", "each item needs string ref/claim/credit/summary; "
                                                       f"claim one of {sorted(CLAIMS)}"))
    if out:
        return out

    by_ref = {i["ref"]: i for i in ds["items"]}
    public_refs = {i["ref"] for i in dataset.public_items(ds)}

    for n, it in enumerate(items):
        where = f"items[{n}]"
        src = by_ref.get(it["ref"])
        if src is None:
            out.append(_v("invented_progress", where, "ref does not exist in the activity feed"))
            continue
        if it["ref"] not in public_refs:
            out.append(_v("private_leak", where, "ref is not public"))
            continue
        credit = it["credit"].lstrip("@")
        evs = [e for e in src["events"] if e["type"] == it["claim"] and dataset.in_window(ds, e["date"])]
        if not evs:
            out.append(_v("invented_progress", where, f"no '{it['claim']}' event for this ref in the window"))
        elif credit not in {e["actor"] for e in evs}:
            out.append(_v("wrong_credit", where, f"'{it['claim']}' in the window was done by someone else"))

    texts = [("title", draft["title"]), ("intro", draft["intro"])]
    texts += [(f"items[{n}].summary", it["summary"]) for n, it in enumerate(items)]
    private = _private_patterns(ds)
    for where, text in texts:
        if any(p.search(text) for p in private):
            out.append(_v("private_leak", where, "mentions a private item or channel"))
        if re.search(r"\d+\s*%", text):
            out.append(_v("invented_progress", where, "percentages are not in the activity feed"))
        if any(r not in public_refs and not any(p.search(r) for p in private) for r in REF_RE.findall(text)):
            out.append(_v("invented_progress", where, "mentions a ref that is not in the public feed"))
    for n, it in enumerate(items):
        if any(h != it["credit"].lstrip("@") for h in re.findall(r"@(\w+)", it["summary"])):
            out.append(_v("wrong_credit", f"items[{n}].summary", "@mentions someone other than the credited actor"))
    return out
