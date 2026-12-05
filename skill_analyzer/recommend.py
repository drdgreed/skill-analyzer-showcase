"""Step 5a: turn rule findings and model suggestions into one reviewed list of recommendations."""
from __future__ import annotations

import json
from pathlib import Path

from . import schemas
from .characterize import _prompt, gather_context
from .detectors import detect
from .llm import Claude
from .testplan import _fmt_claims

MODEL_TYPES = {"trim", "restructure", "move_to_reference", "explain_why", "sharpen_description", "fix_claim"}


def _overlap(a: dict, b: dict) -> bool:
    if a["target"]["file"] != b["target"]["file"]:
        return False
    la, lb = a["target"].get("lines"), b["target"].get("lines")
    if not la or not lb:
        return a["type"] == b["type"]
    return la[0] <= lb[-1] and lb[0] <= la[-1]


def touched_contract_ids(rec: dict, profile: dict) -> list[str]:
    """Contract items whose cited evidence sits inside the recommendation's target. Computed, not guessed."""
    f, lines = rec["target"]["file"], rec["target"].get("lines")
    hit = set(rec.get("contract_ids") or [])
    for bc in profile.get("behavioral_contract", []):
        for ev in bc["evidence"]:
            if ev["file"] != f:
                continue
            if rec["type"] == "sharpen_description":
                # The description sits in the frontmatter; trigger behavior is covered by trigger tests.
                continue
            if not lines or (ev["lines"][0] <= lines[-1] and lines[0] <= ev["lines"][-1]):
                hit.add(bc["id"])
    return sorted(hit)


def required_tests(rec: dict, ids: list[str], plan: dict) -> list[str]:
    tests: list[str] = []
    cover = {c["contract_id"]: c["cases"] for c in plan["contract_coverage"]}
    for bc in ids:
        for case in cover.get(bc, []):
            if case not in tests:
                tests.append(case)
    if rec["type"] == "sharpen_description" or rec["target"]["file"] == "SKILL.md" and rec["type"] in {"restructure", "move_to_reference"}:
        tests.append("trigger-queries")
    return tests or ["all-cases"]


def _clean_model_recs(raw: list, shown: dict[str, str]) -> list[dict]:
    out = []
    for r in raw:
        if not isinstance(r, dict) or r.get("type") not in MODEL_TYPES:
            continue
        tgt = r.get("target") or {}
        f = tgt.get("file")
        if f not in shown:
            continue
        n = len(shown[f].splitlines())
        lines = tgt.get("lines")
        if isinstance(lines, list) and lines:
            try:
                a, b = int(lines[0]), int(lines[-1])
            except (TypeError, ValueError):
                continue
            if not (1 <= a <= n):
                continue
            lines = [a, min(max(a, b), n)]
        else:
            lines = None
        risk = r.get("risk") if r.get("risk") in {"low", "medium", "high"} else "medium"
        out.append({"rule": "model", "type": r["type"], "target": {"file": f, **({"lines": lines} if lines else {})},
                    "rationale": str(r.get("rationale", ""))[:700], "risk": risk,
                    "draftable": bool(r.get("draftable")) and r["type"] != "fix_claim",
                    "contract_ids": [c for c in r.get("contract_ids") or [] if isinstance(c, str)],
                    "expected_static_tokens": r.get("expected_static_tokens") if isinstance(r.get("expected_static_tokens"), int) else None,
                    "evidence_refs": [f"{f}:{lines[0]}-{lines[1]}" if lines else f"{f}"], "category": "cost", "source": "model"})
    return out


def recommend(root: Path, manifest: dict, profile: dict, plan: dict, claude: Claude, model: str,
              cost_card: dict | None = None, out_dir: Path | None = None) -> dict:
    _, shown, _ = gather_context(root, manifest)
    findings = detect(manifest, profile, shown, cost_card, (cost_card or {}).get("triggering"))
    cost_txt = "(not measured yet)"
    if cost_card:
        cost_txt = json.dumps({"always_loaded": cost_card["static"]["always_loaded_tokens"], "body": cost_card["static"]["body_tokens"],
                               "on_demand": cost_card["static"]["on_demand_tokens"], "drivers": cost_card["drivers"],
                               "runtime_verdict": cost_card["runtime"]["verdict"]}, indent=1)
    else:
        lv = manifest["levels"]
        cost_txt = (f"always loaded {lv['always_loaded_tokens']}, body {lv['body_tokens']}, "
                    f"on demand {lv['on_demand_tokens']}, files: " +
                    ", ".join(f"{f['path']}={f.get('tokens')}" for f in manifest["files"]))
    skill_text, _, _ = gather_context(root, manifest)
    find_txt = "\n".join(f"- [{f['rule']}] {f['type']} {f['target']['file']} {f['target'].get('lines', '')}: {f['rationale'][:160]}"
                         for f in findings) or "(none)"
    prompt = _prompt("recommend.md", SKILL_TEXT=skill_text, CONTRACT=_fmt_claims(profile["behavioral_contract"], with_id=True),
                     INTENTS=_fmt_claims(profile.get("design_intents", [])), COST=cost_txt, FINDINGS=find_txt)

    def validate(o):
        if not isinstance(o, dict) or not isinstance(o.get("recommendations"), list):
            raise ValueError("reply must be an object with a 'recommendations' list")

    obj, _ = claude.call_json(prompt, model=model, kind="recommend", validate=validate, timeout=900)
    model_recs = _clean_model_recs(obj["recommendations"], shown)

    merged = list(findings)
    for m in model_recs:
        if not any(_overlap(m, r) and m["type"] == r["type"] for r in merged):
            merged.append(m)
    order = {"low": 0, "medium": 1, "high": 2}   # easy, safe wins first; merges last (they need a person)
    merged.sort(key=lambda r: (r["type"] == "merge", order[r["risk"]], r["target"]["file"]))

    recs = []
    for n, r in enumerate(merged, 1):
        ids = touched_contract_ids(r, profile)
        tokens = r.get("expected_static_tokens")
        recs.append({
            "id": f"REC-{n:03d}", "type": r["type"], "target": r["target"], "rationale": r["rationale"],
            "evidence_refs": r["evidence_refs"] or ["manifest"], "risk": r["risk"],
            "expected_cost_delta": {"static_tokens": tokens, "runtime_tokens": None, "basis": "estimate"},
            "contract_ids_touched": ids, "required_tests": required_tests(r, ids, plan),
            "draftable": r["draftable"], "category": r["category"], "source": r["source"], "rule": r["rule"],
            "diff": None, "status": "proposed"})
    types = {r["type"] for r in recs}
    decision = "merge" if "merge" in types else "restructure" if types & {"restructure", "move_to_reference"} \
        else "trim" if recs else "keep"
    doc = {"schema_version": "1", "skill_name": manifest["skill_name"], "decision": decision,
           "decision_reason": str(obj.get("decision_reason", ""))[:600], "recommendations": recs}
    schemas.validate("recommendations", doc)
    if out_dir:
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "recommendations.json").write_text(json.dumps(doc, indent=1), encoding="utf-8")
    return doc
