"""Did a fix that ADDS something change behavior? (Stage 2b)

The equivalence rule answers "did the revision lose anything?". It cannot answer "did the added instruction do
anything?", because the original test suite was written to the original skill and has no reason to exercise a
new abstention rule or a new error branch. So, for each chosen fix of the "improving" kind, this module:

  1. writes a few targeted cases from the rubric check text alone (blind to the edit), lints them by script;
  2. runs them on the original and on the revision, several times each;
  3. asks whether the revision passes them more often than the original, by a one-sided permutation test on the
     per-run pass rate, and whether the gain is large enough to matter (MIN_GAIN).

Statuses: improved, no_evidence_of_improvement, regression_on_target, inconclusive, no_room_to_improve, not_testable.
Cost is compared on the original suite's cases only, so added instructions are not charged for their own test cases.
"""
from __future__ import annotations

import copy
import json
import random
import statistics
from pathlib import Path

from . import testplan
from .llm import Claude
from .rubric import Rubric
from .rubric_recs import IMPROVEMENT_ITEMS

PREFIX = "tgt-"
MIN_GAIN = 0.2          # an improvement smaller than this is not worth the added words
ALPHA = 0.10
NO_ROOM = 0.95          # the original already passes this often: nothing to improve
MIN_RUNS = 2
PERMUTATIONS = 5000
PER_TARGET = 2
FILE = "targeted_plan.json"


def is_targeted(name: str) -> bool:
    return str(name).startswith(PREFIX)


def split_results(records: dict[str, list], gradings: dict[str, list]) -> tuple[tuple[dict, dict], tuple[dict, dict]]:
    """((original-plan records, gradings), (targeted records, gradings)); the equivalence rule must see only the first."""
    def part(want: bool):
        r = {c: [x for x in v if is_targeted(x.get("name", "")) == want] for c, v in records.items()}
        g = {c: [x for x in v if is_targeted(x.get("case", "")) == want] for c, v in gradings.items()}
        return {c: v for c, v in r.items() if v}, {c: v for c, v in g.items() if v}
    return part(False), part(True)


def merge_plans(plan: dict, targeted: dict | None) -> dict:
    if not targeted or not targeted.get("cases"):
        return plan
    return {**plan, "cases": list(plan["cases"]) + list(targeted["cases"])}


def targeted_names(targeted: dict | None) -> list[str]:
    return [c["name"] for c in (targeted or {}).get("cases", [])]


def targets_for(recs_doc: dict, rec_ids, rubric: Rubric | None = None) -> list[dict]:
    """The chosen recommendations that add behavior, with the rubric text each one is meant to satisfy."""
    out = []
    for r in recs_doc.get("recommendations", []):
        iid = (r.get("rubric") or {}).get("id")
        if r["id"] in rec_ids and r.get("class") == "improving" and iid in IMPROVEMENT_ITEMS:
            item = rubric.items.get(iid) if rubric else None
            check = (item.check if item else r.get("rationale", ""))
            out.append({"tid": f"TGT-{iid}", "rubric_id": iid, "rec": r["id"], "title": (item.title if item else iid),
                        "check": " ".join(check.replace("**", "").split())})
    return out


def _fmt_targets(targets: list[dict]) -> str:
    return "\n".join(f"- {t['tid']}: {t['title']}. The check says: {t['check']}" for t in targets)


def lint(cases: list[dict], targets: list[dict], profile: dict, manifest: dict, blocked: list[str] | None = None) -> list[dict]:
    """Per-case lint (leaks, assertion specs, sizes) plus: every case aims at exactly one target, every target has a case."""
    ids = {t["tid"] for t in targets}
    synth = copy.deepcopy(profile)
    synth.setdefault("behavioral_contract", [])
    synth["behavioral_contract"] = list(synth["behavioral_contract"]) + [
        {"id": t["tid"], "text": t["check"], "testable": True} for t in targets]
    issues = testplan.lint_cases(cases, synth, manifest, blocked, strict_suite=False, kinds={"edge"})
    seen: set[str] = set()
    for c in cases:
        cids = {a.get("contract_id") for a in c.get("assertions", [])}
        if len(cids & ids) != 1 or cids - ids:
            issues.append({"severity": "error", "code": "one_target_per_case", "case": c.get("name"),
                           "detail": f"assertions must all use exactly one target id from {sorted(ids)}; got {sorted(map(str, cids))}"})
        if c.get("uses_connectors"):
            issues.append({"severity": "error", "code": "no_connectors", "case": c.get("name"),
                           "detail": "targeted cases must not use connectors"})
        seen |= cids & ids
    for t in sorted(ids - seen):
        issues.append({"severity": "error", "code": "target_without_case", "case": None, "detail": f"{t} has no case"})
    return issues


def generate(targets: list[dict], profile: dict, manifest: dict, claude: Claude, model: str, *, per_target: int = PER_TARGET,
             runs: int = 3, blocked: list[str] | None = None, repair_rounds: int = 1) -> dict:
    """Targeted plan from the rubric text and the profile only. The edit itself is never shown to the model."""
    base = testplan._prompt("targeted_cases.md", PER_TARGET=str(per_target), SKILL_NAME=manifest["skill_name"],
                            FILE_NAMES=", ".join(f["path"] for f in manifest["files"]), TARGETS=_fmt_targets(targets),
                            CONTRACT=testplan._fmt_claims(profile.get("behavioral_contract", []), with_id=False))

    def validate(o):
        if not isinstance(o, dict) or not isinstance(o.get("cases"), list) or not o["cases"]:
            raise ValueError("reply must be an object with a non-empty 'cases' list")

    def prep(raw: list[dict]) -> list[dict]:
        cases = [c for c in raw if isinstance(c, dict)]
        for c in cases:
            c["kind"] = "edge"
            c["name"] = PREFIX + testplan.slug(str(c.get("name", "case"))).removeprefix(PREFIX)
            c["uses_connectors"] = bool(c.get("uses_connectors"))
            for a in c.get("assertions", []) if isinstance(c.get("assertions"), list) else []:
                a.setdefault("check", "script" if isinstance(a.get("script"), dict) else "model")
            c.setdefault("assertions", [])
        return testplan.normalize_cases(cases)

    obj, _ = claude.call_json(base, model=model, kind="targeted_cases", validate=validate, timeout=900)
    cases = prep(obj["cases"])
    issues = lint(cases, targets, profile, manifest, blocked)
    rounds = 0
    while any(i["severity"] == "error" for i in issues) and rounds < repair_rounds:
        rounds += 1
        repair = (base + "\n\nPREVIOUS CASES\n" + json.dumps({"cases": cases}, indent=1) +
                  "\n\nA script checked them and found these problems:\n" + testplan._problems_text(issues) +
                  "\n\nReply with one JSON object {\"cases\": [...]} holding ONLY new or replacement cases (a case with the same "
                  "name replaces the old one). Every case must be complete and use exactly one target id.")
        fix, _ = claude.call_json(repair, model=model, kind="targeted_repair", validate=validate, timeout=900)
        by = {c["name"]: c for c in cases}
        for c in prep(fix["cases"]):
            by[c["name"]] = c
        cases = prep(list(by.values()))
        issues = lint(cases, targets, profile, manifest, blocked)
    bad = {i["case"] for i in issues if i["severity"] == "error" and i.get("case")}
    cases = [c for c in cases if c["name"] not in bad]       # a case that failed lint is dropped, never run
    for t in targets:
        t["cases"] = [c["name"] for c in cases if any(a.get("contract_id") == t["tid"] for a in c["assertions"])]
        for c in cases:
            if c["name"] in t["cases"]:
                c["target"] = t["tid"]
    return {"schema_version": "1", "skill_name": manifest["skill_name"], "targets": targets, "cases": cases,
            "runs": {"per_config": runs}, "lint": issues, "repair_rounds": rounds,
            "note": "Written from the rubric check text only; the edit was not shown to the model."}


def save(doc: dict, run_dir: Path) -> Path:
    p = run_dir / FILE
    p.write_text(json.dumps(doc, indent=1), encoding="utf-8")
    return p


def load(run_dir: Path) -> dict | None:
    p = run_dir / FILE
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def _by_case(gradings: list[dict], names: set[str]) -> dict[str, list[float]]:
    out: dict[str, list[float]] = {}
    for g in gradings:
        if g["case"] in names:
            out.setdefault(g["case"], []).append(g["pass_rate"])
    return out


def _perm_p(old: dict[str, list[float]], new: dict[str, list[float]], *, greater: bool, seed: int = 5) -> float:
    """Stratified permutation p-value for new-minus-old mean pass rate being at least (greater) or at most (not greater) what was seen."""
    cases = [c for c in old if c in new]
    no, nn = sum(len(old[c]) for c in cases), sum(len(new[c]) for c in cases)
    mo = statistics.fmean(x for c in cases for x in old[c])
    mn = statistics.fmean(x for c in cases for x in new[c])
    diff = mn - mo
    rng = random.Random(seed)
    hits = 0
    for _ in range(PERMUTATIONS):
        so = sn = 0.0
        for c in cases:
            pool = old[c] + new[c]
            rng.shuffle(pool)
            so += sum(pool[:len(old[c])])
            sn += sum(pool[len(old[c]):])
        d = sn / nn - so / no
        if (d >= diff - 1e-12) if greater else (d <= diff + 1e-12):
            hits += 1
    return (hits + 1) / (PERMUTATIONS + 1)


def evaluate_target(target: dict, old_g: list[dict], new_g: list[dict], max_runs: int = 10) -> dict:
    names = set(target.get("cases", []))
    old, new = _by_case(old_g, names), _by_case(new_g, names)
    common = [c for c in old if c in new]
    base = {"target": target["tid"], "rubric_id": target["rubric_id"], "rec": target["rec"], "cases": sorted(names)}
    if not common:
        return {**base, "status": "not_testable", "note": "no targeted case ran on both versions (held for a fixture or never run)"}
    runs = min(min(len(old[c]), len(new[c])) for c in common)
    mo = statistics.fmean(x for c in common for x in old[c])
    mn = statistics.fmean(x for c in common for x in new[c])
    res = {**base, "old_mean": round(mo, 4), "new_mean": round(mn, 4), "gain": round(mn - mo, 4), "runs_per_case": runs,
           "needs_more_runs": []}
    if mo >= NO_ROOM:
        return {**res, "status": "no_room_to_improve",
                "note": "the original already passes these cases; the added instruction cannot be shown to help on them"}
    if runs < MIN_RUNS:
        return {**res, "status": "inconclusive", "note": "too few repetitions", "needs_more_runs": sorted(common)}
    p_up = _perm_p({c: old[c] for c in common}, {c: new[c] for c in common}, greater=True)
    p_down = _perm_p({c: old[c] for c in common}, {c: new[c] for c in common}, greater=False)
    res["p_improved"], res["p_worse"] = round(p_up, 4), round(p_down, 4)
    if mn < mo and p_down <= ALPHA:
        return {**res, "status": "regression_on_target", "note": "the revision does worse than the original on the behavior it was meant to add"}
    if mn - mo >= MIN_GAIN and p_up <= ALPHA:
        return {**res, "status": "improved"}
    if runs < max_runs and (mn - mo >= MIN_GAIN / 2 or p_up <= 0.25):
        return {**res, "status": "inconclusive", "note": "a gain is possible but could be chance", "needs_more_runs": sorted(common)}
    return {**res, "status": "no_evidence_of_improvement",
            "note": f"gain {mn - mo:+.2f} is below {MIN_GAIN} or not distinguishable from chance"}


def cost_ratio(old_records: list[dict], new_records: list[dict], limit: float) -> dict | None:
    """Mean cost per run of the revision over the original, original-plan cases only."""
    o = [r["cost_usd"] for r in old_records]
    n = [r["cost_usd"] for r in new_records]
    if not o or not n or statistics.fmean(o) <= 0:
        return None
    ratio = statistics.fmean(n) / statistics.fmean(o)
    return {"ratio": round(ratio, 3), "limit": limit, "exceeded": ratio > limit}


def evaluate(targeted: dict, old_g: list[dict], new_g: list[dict], old_records: list[dict], new_records: list[dict],
             max_cost_ratio: float, max_runs: int = 10) -> dict:
    """Per-target results, the cost check, and one overall status for the verdict."""
    results = [evaluate_target(t, old_g, new_g, max_runs) for t in targeted.get("targets", [])]
    cost = cost_ratio(old_records, new_records, max_cost_ratio)
    statuses = {r["status"] for r in results}
    if "regression_on_target" in statuses:
        overall = "regression_on_target"
    elif "inconclusive" in statuses:
        overall = "inconclusive"
    elif statuses <= {"improved"}:
        overall = "improved"
    elif statuses <= {"no_room_to_improve", "not_testable"}:
        overall = "not_shown"
    else:
        overall = "partly_shown" if "improved" in statuses else "not_shown"
    return {"overall": overall, "targets": results, "cost": cost,
            "needs_more_runs": sorted({c for r in results for c in r.get("needs_more_runs", [])}),
            "thresholds": {"min_gain": MIN_GAIN, "alpha": ALPHA, "no_room_at": NO_ROOM, "min_runs": MIN_RUNS},
            "caveat": "Targeted cases were written from the rubric text by a model and checked by script; they show whether the "
                      "added instruction changes behavior on those situations, not on every situation."}
