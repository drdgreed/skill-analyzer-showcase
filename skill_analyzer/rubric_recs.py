"""Turn rubric scores into ranked recommendations, and bind the analyzer's own findings to rubric ids.

Order follows the rubric: gate failures first, then (weight x points missing) / effort. Every recommendation carries
the rubric id, current and target score, an impact band with one label (M, D, E or N), the assumption behind it and
a confidence, and the effort to apply. Bands are never added across items (the rubric says savings overlap).

`M-local` is a proposed extra label, not part of the rubric: a number this tool measured on this skill with these
runs. It is kept apart from M, which means a published source reports the number.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from . import intake as intake_mod
from . import rubric as rubric_mod
from .rubric import Rubric, rank_key

# Fixes that ADD a behavior (an abstention rule, a source restriction, a ledger, an error branch). They can be drafted
# when chosen, and whether they did anything is tested with cases written for the purpose (improvement.py).
# Only items whose effect shows in what Claude says or does belong here. A9 (a validate-fix loop in the skill's own
# workflow) was tried on a real skill and the cases it produced tested the answer's shape, not the loop, so it stays manual.
IMPROVEMENT_ITEMS = ("B1", "B2", "B4", "B11", "D11")
TARGET = 2        # static and judged scores top out at 2; a 3 needs eval or trace evidence

# Analyzer detectors and model suggestions -> the rubric item they are evidence for.
RULE_TO_RUBRIC = {
    "long_description": "C1", "large_body": "A4", "big_reference_no_headings": "C3", "embedded_blob": "C3",
    "unreferenced_text": "A5", "dangling_ref": "A5", "duplicate_text": "C2", "emphatic_rules": "A8", "staleness": "B8",
    "never_opened": "A5", "weak_triggering": "A3", "overlap_duplicates": "E3", "overlap_competes": "E3",
    "model_tier_sweep": "C6",
}
MODEL_TYPE_TO_RUBRIC = {"trim": "C2", "explain_why": "A8", "sharpen_description": "A2", "move_to_reference": "A4", "restructure": "C3"}

# What kind of change each rubric item's fix is, and whether the analyzer could ever write it mechanically.
REC_TYPE = {
    "A1": "change_setting", "A1b": "change_setting", "A2": "sharpen_description", "A3": "add_evals", "A4": "move_to_reference",
    "A5": "fix_reference", "A8": "explain_why", "A12": "add_evals", "A14": "restructure", "A15": "change_setting",
    "A16": "add_section", "A18": "review", "A19": "add_control", "B8": "fix_claim", "C1": "sharpen_description",
    "C2": "trim", "C3": "restructure", "C8": "trim", "C12": "add_evals", "C14": "change_setting", "D1": "change_setting",
    "D2": "add_section", "D3": "add_section", "D4": "change_setting", "D5": "add_control", "D12": "review",
    "D13": "add_section", "D18": "add_evals", "E1": "add_section", "E3": "sharpen_description", "E4": "fix_reference",
    "E5": "change_setting", "E11": "add_section", "A13": "add_evals",
}
# Effort to apply, in minutes (the rubric's divisor). Judgment calls, used only to order work.
EFFORT_MIN = {
    "A1": 10, "A1b": 5, "A2": 20, "A3": 60, "A4": 60, "A5": 20, "A8": 25, "A12": 120, "A13": 60, "A14": 30, "A15": 5, "A16": 30,
    "A18": 45, "A19": 60, "B8": 30, "C1": 20, "C2": 25, "C3": 60, "C8": 10, "C12": 45, "C14": 15, "D1": 10, "D2": 30,
    "D3": 15, "D4": 15, "D5": 30, "D12": 20, "D13": 45, "D18": 90, "E1": 45, "E3": 30, "E4": 20, "E5": 15, "E11": 15,
}
DEFAULT_EFFORT = 30
RISK_BY_TYPE = {"change_setting": "medium", "add_section": "medium", "add_control": "medium", "add_evals": "low", "review": "medium",
                "fix_claim": "medium", "fix_reference": "low", "trim": "low", "explain_why": "medium", "restructure": "medium",
                "move_to_reference": "medium", "sharpen_description": "medium"}


def _split_band(raw: str, limit: int = 230) -> tuple[str, str]:
    """(qualifier, text) from a rubric impact cell such as '**M, narrow preprint.** SkillsBench ...'. The qualifier keeps the
    conditions the rubric attaches to a label; the text is the band without the label repeated."""
    t = raw.strip()
    m = re.match(r"\*\*([MDEN](?:\b[^*]*)?)\*\*\.?\s*", t)
    qual = m.group(1).strip().rstrip(".,") if m else ""
    rest = t[m.end():] if m else t
    rest = re.sub(r"\*\*|`", "", rest).strip()
    parts = re.split(r"(?<=[.:])\s+", rest)
    out = parts[0] if parts and parts[0] else ""
    for p in parts[1:2]:
        if len(out) + len(p) < limit:
            out += " " + p
    return qual, (out[:limit].rstrip() or "not quantifiable")


def impact(item, manifest: dict, intake: dict) -> dict:
    """Band, label, assumption and confidence for one recommendation. Arithmetic only where the inputs are known."""
    lv = manifest["levels"]
    rpd = intake.get("runs_per_day")
    if item.id == "C1" and lv["always_loaded_tokens"] > 150:
        cut = lv["always_loaded_tokens"] - 150
        band = f"about {cut:,} fewer tokens in every conversation"
        assume = ("Target of 150 tokens for name plus description (the guides say 50 to 100; Claude Code caps an entry at 1,536 characters). "
                  "The listing is paid in every conversation whether or not the skill fires, and how many conversations is not known.")
        return {"band": band, "label": "D", "assumption": assume, "confidence": "medium", "measured": None}
    if item.id == "A4" and lv["body_tokens"] > 5000:
        cut = lv["body_tokens"] - 5000
        band = f"about {cut:,} fewer tokens on every use"
        if rpd:
            band += f", about {cut * rpd:,} per day at {rpd} runs a day"
        assume = "Target of 5,000 tokens, the guide's limit; actual saving depends on what moves to a reference file that is rarely opened."
        return {"band": band, "label": "D", "assumption": assume, "confidence": "medium", "measured": None}
    qual, text = _split_band(item.impact_raw)
    return {"band": text, "label": item.label, "label_detail": qual or item.label,
            "assumption": ("The rubric's own band for this item; no figure is claimed for it here." if item.label == "N" else
                           "The rubric's band, with the conditions stated in the rubric row; not measured on this skill."),
            "confidence": {"M": "medium", "D": "medium", "E": "low", "N": "n/a"}[item.label], "measured": None}


def _effort(item_id: str) -> dict:
    m = EFFORT_MIN.get(item_id, DEFAULT_EFFORT)
    return {"minutes": m, "label": f"about {m} min" if m < 90 else f"about {m / 60:.1f} h", "basis": "estimate"}


def _rubric_block(item, rec: dict) -> dict:
    return {"id": item.id, "title": item.title, "weight": item.weight, "gate": item.gate, "score_current": rec["score"],
            "score_target": TARGET, "method": rec["method"]}


def bind_existing(recs: list[dict], rubric: Rubric, scores: dict[str, dict]) -> None:
    """Attach a rubric id to each rule or model recommendation (in place). Unbound ones stay as analyzer findings."""
    for r in recs:
        iid = None
        if r.get("rule") in RULE_TO_RUBRIC:
            iid = RULE_TO_RUBRIC[r["rule"]]
        elif r.get("source") == "model":
            iid = MODEL_TYPE_TO_RUBRIC.get(r["type"])
        r["rubric_id"] = iid if iid in rubric.items else None


def build(rubric: Rubric, agg: dict, recs_doc: dict | None, manifest: dict, intake: dict) -> dict:
    """Merge rubric-driven recommendations with the analyzer's own into one ranked, renumbered list."""
    scores = {r["id"]: r for r in agg["items"] if not r.get("excluded")}
    existing = [dict(r) for r in (recs_doc or {}).get("recommendations", [])]
    bind_existing(existing, rubric, scores)
    by_item: dict[str, list[dict]] = {}
    for r in existing:
        if r.get("rubric_id"):
            by_item.setdefault(r["rubric_id"], []).append(r)

    out: list[dict] = []
    covered = set()
    for iid, rec in scores.items():
        item = rubric.items[iid]
        if rec["status"] != "scored" or rec["score"] >= TARGET:
            continue
        covered.add(iid)
        eff = _effort(iid)
        block = _rubric_block(item, rec)
        imp = impact(item, manifest, intake)
        rk = rank_key(item, {"status": "scored", "score": rec["score"], "target": TARGET}, eff["minutes"])
        mine = by_item.get(iid, [])
        if mine:
            for r in mine:
                r.update({"rubric": block, "impact": imp, "effort": eff, "rank_value": round(rk, 3), "finding": rec["finding"]})
                out.append(r)
        else:
            improving = iid in IMPROVEMENT_ITEMS
            t = "add_section" if improving else REC_TYPE.get(iid, "review")
            out.append({
                "id": "", "type": t, "target": {"file": "SKILL.md"},
                "rationale": f"{rec['finding']} Fix: {item.fix}", "evidence_refs": rec["evidence"][:4] or [f"rubric:{iid}"],
                "risk": RISK_BY_TYPE.get(t, "medium"), "draftable": improving, "class": "improving" if improving else "manual", "category": "rubric", "source": "rubric", "rule": f"rubric_{iid}",
                "expected_cost_delta": {"static_tokens": None, "runtime_tokens": None, "basis": "estimate"},
                "contract_ids_touched": [], "required_tests": ["targeted-cases", "all-cases"] if improving else ["all-cases"],
                "diff": None, "status": "proposed",
                "rubric": block, "impact": imp, "effort": eff, "rank_value": round(rk, 3), "finding": rec["finding"],
                "fix": item.fix})
    for r in out:
        r.setdefault("class", "preserving" if r.get("draftable") else "manual")
    for r in existing:      # analyzer findings with no failing rubric item behind them stay, ranked after the rubric's
        if r not in out:
            r.setdefault("rubric", None)
            r.setdefault("class", "preserving" if r.get("draftable") else "manual")
            r.setdefault("impact", {"band": "see the expected saving", "label": "E", "assumption": "the analyzer's own estimate", "confidence": "low", "measured": None})
            r.setdefault("effort", {"minutes": DEFAULT_EFFORT, "label": "about 30 min", "basis": "estimate"})
            r["rank_value"] = 0.0
            out.append(r)

    gates = set(agg["gate_failed"])
    out.sort(key=lambda r: (0 if (r.get("rubric") or {}).get("id") in gates else 1, -r["rank_value"], r.get("risk") != "low", r["target"]["file"]))
    for n, r in enumerate(out, 1):
        r["id"] = f"REC-{n:03d}"
        r["priority"] = n
    types = {r["type"] for r in out}
    decision = (recs_doc or {}).get("decision") or ("trim" if out else "keep")
    doc = {**(recs_doc or {}), "recommendations": out, "decision": decision, "ranked_by": "gates first, then (weight x points missing) / effort"}
    return doc


def questions(rubric: Rubric, agg: dict) -> list[dict]:
    """Items that could not be scored because an answer is missing. Gates first."""
    out = []
    for r in agg["items"]:
        if r["status"] == "needs_input":
            it = rubric.items[r["id"]]
            out.append({"id": r["id"], "title": it.title, "gate": it.gate, "weight": it.weight, "ask": r["reason"]})
    out.sort(key=lambda q: (not q["gate"], -q["weight"], q["id"]))
    return out


def finalize(rubric: Rubric, raw: dict[str, dict], intake: dict, manifest: dict, extra: set[str], entries: list[dict] | None,
             judged_ids: set[str] | None = None) -> dict:
    """Apply a person's decisions to raw scores and aggregate. Cheap and repeatable, so decisions can be changed later."""
    from . import overrides as overrides_mod
    from .rubric_checks import CHECKS
    scores, skipped = overrides_mod.apply(raw, entries or [])
    agg = rubric_mod.aggregate(rubric, scores, intake.get("surface"), active_dims=intake_mod.active_dimensions(intake, manifest),
                               extra_items=extra, intake_confirmed=bool(intake.get("confirmed")),
                               consequential_writes=intake.get("consequential_writes"),
                               open_critical_failure=bool(intake.get("open_critical_failure")))
    agg["rubric"] = rubric.header()
    agg["rubric_defects"] = rubric.defects
    agg["questions"] = questions(rubric, agg)
    agg["not_bound"] = sorted(i for i in rubric.items if i not in CHECKS and i not in (judged_ids or set()))
    agg["decisions"] = entries or []
    agg["decisions_skipped"] = skipped
    agg["extra_items"] = sorted(extra)
    return agg


def score_review(rubric: Rubric, ctx, intake: dict, manifest: dict, library_given: bool, judged: dict | None = None,
                 entries: list[dict] | None = None) -> dict:
    """Run every bound check, add model-judged scores, apply a person's decisions, aggregate.

    `_raw` carries the scores before decisions so they can be re-applied later; callers pop it and save it separately.
    """
    from .rubric_checks import run_checks
    static = run_checks(rubric, ctx)
    raw = {**(judged or {}), **static}     # a mechanical score always wins over a model's
    extra = {"E3", "E4", "E5"} if library_given else set()
    if intake_mod.orchestration_signal(intake):
        extra.add("E1")
    agg = finalize(rubric, raw, intake, manifest, extra, entries, set(judged or {}))
    agg["_raw"] = raw
    return agg


def save(agg: dict, run_dir: Path) -> Path:
    p = run_dir / "rubric_scores.json"
    p.write_text(json.dumps(agg, indent=1), encoding="utf-8")
    return p
