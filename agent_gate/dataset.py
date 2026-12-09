"""Activity feed with channel visibility. Fail closed: only channels explicitly marked
"public" are public; a missing or misspelled channel is private."""
import json
import re
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "data"


def load(name: str) -> dict:
    # Names only (no paths): the API passes this through from clients.
    if not re.fullmatch(r"\w+", name):
        raise ValueError(f"bad dataset name: {name!r}")
    return json.loads((DATA_DIR / f"{name}.json").read_text(encoding="utf-8"))


def is_public(ds: dict, item: dict) -> bool:
    return ds["channels"].get(item["channel"]) == "public"


def public_items(ds: dict) -> list[dict]:
    return [i for i in ds["items"] if is_public(ds, i)]


def private_items(ds: dict) -> list[dict]:
    return [i for i in ds["items"] if not is_public(ds, i)]


def private_channels(ds: dict) -> list[str]:
    chans = set(ds["channels"]) | {i["channel"] for i in ds["items"]}
    return sorted(c for c in chans if ds["channels"].get(c) != "public")


def in_window(ds: dict, date: str) -> bool:
    return ds["window"]["start"] <= date <= ds["window"]["end"]  # ISO dates compare as strings
