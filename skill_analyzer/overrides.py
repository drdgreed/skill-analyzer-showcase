"""A person's decisions on rubric scores: confirm a model's score, set a different one, or mark an item not applicable.

Stored in `score_overrides.yaml` in the run folder, one entry per item (a later entry for the same item replaces the
earlier one). Each entry records who decided and why. A 3 needs written evidence, because the rubric reserves 3 for
eval or trace evidence.
"""
from __future__ import annotations

import time
from pathlib import Path

import yaml

from .rubric import Rubric, score_record

FILE = "score_overrides.yaml"


class OverrideError(ValueError):
    pass


def load(run_dir: Path) -> list[dict]:
    p = Path(run_dir) / FILE
    if not p.exists():
        return []
    data = yaml.safe_load(p.read_text(encoding="utf-8")) or []
    return data if isinstance(data, list) else []


def add(run_dir: Path, rubric: Rubric, entry: dict) -> dict:
    iid, action, who = entry.get("id"), entry.get("action"), str(entry.get("by", "")).strip()
    if iid not in rubric.items:
        raise OverrideError(f"{iid!r} is not an item in the rubric")
    if action not in ("accept", "set", "na"):
        raise OverrideError("action must be accept, set or na")
    if not who:
        raise OverrideError("say who is deciding (--by)")
    if action in ("set", "na") and not str(entry.get("note", "")).strip():
        raise OverrideError(f"{iid}: a note explaining the decision is required")
    if action == "set":
        s = entry.get("score")
        if isinstance(s, bool) or not isinstance(s, int) or not 0 <= s <= 3:
            raise OverrideError(f"{iid}: score must be 0 to 3")
        if s == 3 and not str(entry.get("evidence", "")).strip():
            raise OverrideError(f"{iid}: a 3 needs eval or trace evidence; say what it is (--evidence)")
    entry = {**entry, "date": time.strftime("%Y-%m-%d")}
    rows = [r for r in load(run_dir) if r.get("id") != iid] + [entry]
    (Path(run_dir) / FILE).write_text("# Decisions on rubric scores. One entry per item.\n" + yaml.safe_dump(rows, sort_keys=False), encoding="utf-8")
    return entry


def apply(raw: dict[str, dict], entries: list[dict]) -> tuple[dict[str, dict], list[str]]:
    """Return the scores after the person's decisions, and a list of entries that could not be applied."""
    out = {k: dict(v) for k, v in raw.items()}
    skipped = []
    for e in entries:
        iid, action = e.get("id"), e.get("action")
        cur = out.get(iid)
        if action == "accept":
            if not cur or cur["status"] != "scored" or not cur.get("advisory"):
                skipped.append(f"{iid}: nothing to confirm (no model-judged score)")
                continue
            cur.update({"confirmed": True, "confirmed_by": e.get("by"), "confirmed_on": e.get("date")})
        elif action == "set":
            rec = score_record(iid, e["score"], "scored", method="override", ceiling=3, finding=str(e.get("note", "")),
                               evidence=[f"set by {e.get('by')} on {e.get('date')}" + (f"; evidence: {e['evidence']}" if e.get("evidence") else "")])
            rec.update({"advisory": False, "confirmed": True, "previous": {"score": (cur or {}).get("score"), "method": (cur or {}).get("method")}})
            out[iid] = rec
        elif action == "na":
            rec = score_record(iid, None, "n/a", method="override", reason=str(e.get("note", "")))
            out[iid] = rec
        else:
            skipped.append(f"{iid}: unknown action {action!r}")
    return out, skipped
