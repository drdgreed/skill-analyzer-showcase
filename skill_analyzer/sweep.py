"""Model-tier sweep: can the skill run on a cheaper model without losing quality?

The original skill is run on the same cases on each candidate tier and compared with the baseline runs (the model the
analysis was measured on). Quality counts as held only if the same rules as the equivalence test pass: mean pass rate
not lower than chance explains, and no assertion that always passed got worse. A cheaper tier is recommended only when
quality held AND it costs at least MIN_SAVING less per run. Anything less is reported and not recommended.

What this does not cover: reasoning effort is not swept, judgment-graded outputs are graded by a model, and a pass here
means no difference was found on this suite, not that none exists.
"""
from __future__ import annotations

import statistics

from .cost import build_benchmark
from .verify import MAX_RUNS, rule_assertions, rule_invariants, rule_pass_rate

MIN_RUNS = 3               # fewer repetitions per case than this cannot support moving to another model
MIN_SAVING = 0.10          # a tier must cost at least 10% less per run to be worth recommending
CONFIG_PREFIX = "tier-"


def config_name(tier: str) -> str:
    return CONFIG_PREFIX + tier


def baseline_tier(cfg_tiers: dict, sweep_tiers: list[str], model_id: str) -> str | None:
    for t in sweep_tiers:
        if cfg_tiers.get(t, t) == model_id or t == model_id:
            return t
    return None


def candidate_tiers(sweep_tiers: list[str], baseline: str | None, include_higher: bool = False, only: list[str] | None = None) -> list[str]:
    """Tiers to try, cheapest first (config lists them cheapest to dearest). Default: only those below the baseline."""
    if only:
        return [t for t in only if t != baseline]
    if baseline not in sweep_tiers:
        return [t for t in sweep_tiers]
    i = sweep_tiers.index(baseline)
    return [t for k, t in enumerate(sweep_tiers) if k < i or (include_higher and k > i)]


def _mean(xs):
    return statistics.fmean(xs) if xs else None


def evaluate_tier(tier: str, base_g: list[dict], base_r: list[dict], tier_g: list[dict], tier_r: list[dict], max_runs: int = MAX_RUNS) -> dict:
    """Quality and cost of one tier against the baseline. Both sides must come from the same cases."""
    if not tier_g or not base_g:
        return {"tier": tier, "quality": "not_tested", "recommended": False, "note": "no graded runs on this tier"}
    r1 = rule_pass_rate(base_g, tier_g, max_runs=max_runs)
    bench = build_benchmark("sweep", {"old_skill": base_r, "with_skill": tier_r}, {"old_skill": base_g, "with_skill": tier_g})
    r2, regressions, unstable, baseline_failing = rule_assertions(bench, max_runs=max_runs)
    r5, inv_blocking, _ = rule_invariants(bench)
    statuses = [r1["status"], r2["status"], r5["status"]]
    if "fail" in statuses:
        quality = "drops"
    elif "inconclusive" in statuses:
        quality = "inconclusive"
    elif "watch" in statuses:
        quality = "needs_human"
    else:
        quality = "holds"
    common = {g["case"] for g in tier_g} & {g["case"] for g in base_g}
    per_case = min((min(sum(1 for g in base_g if g["case"] == c), sum(1 for g in tier_g if g["case"] == c)) for c in common), default=0)
    if quality in ("holds", "needs_human") and per_case < MIN_RUNS:
        quality = "inconclusive"
    bc = [r["cost_usd"] for r in base_r if r["name"] in common]
    tc = [r["cost_usd"] for r in tier_r if r["name"] in common]
    bt = [r["usage"]["total_tokens"] for r in base_r if r["name"] in common]
    tt = [r["usage"]["total_tokens"] for r in tier_r if r["name"] in common]
    ratio = (_mean(tc) / _mean(bc)) if bc and tc and _mean(bc) else None
    done = sum(1 for r in tier_r if r["status"] in {"ok", "error_max_turns"})
    out = {"tier": tier, "quality": quality, "pass_rate": {"baseline": r1.get("old_mean"), "tier": r1.get("new_mean"),
                                                           "difference": r1.get("difference"), "p_value": r1.get("p_value")},
           "assertion_regressions": [a["id"] for a in regressions], "watch": [a["id"] for a in r2.get("watch", [])],
           "invariant_failures": [a["id"] for a in inv_blocking],
           "cost_ratio": round(ratio, 3) if ratio is not None else None,
           "tokens_ratio": round(_mean(tt) / _mean(bt), 3) if bt and tt and _mean(bt) else None,
           "runs": len(tier_g), "baseline_runs": len(base_g), "completed_runs": done,
           "needs_more_runs": sorted(set(r1.get("needs_more_runs", [])) | set(r2.get("needs_more_runs", [])))}
    saving = (1 - ratio) if ratio is not None else None
    out["saving"] = round(saving, 3) if saving is not None else None
    if quality == "inconclusive" and per_case < MIN_RUNS:
        out["needs_more_runs"] = sorted(common)
        out["note"] = f"{per_case} run(s) per case so far; at least {MIN_RUNS} are needed before a move to another model is considered"
    out["recommended"] = quality == "holds" and saving is not None and saving >= MIN_SAVING
    if quality == "holds" and not out["recommended"]:
        out["note"] = (f"quality held but the saving is below {MIN_SAVING:.0%}" if saving is not None else "quality held but cost could not be compared")
    elif quality == "needs_human":
        out["note"] = "some assertions dropped by more than chance usually allows, not provably; a person should read those outputs before moving down"
    return out


def cheapest_holding(results: list[dict], order: list[str]) -> str | None:
    """The cheapest tier (by config order) where quality held, whether or not it was cheap enough to recommend."""
    ok = {r["tier"] for r in results if r["quality"] == "holds"}
    return next((t for t in order if t in ok), None)


def build_sweep(baseline: str | None, baseline_model: str, tiers: list[str], results: list[dict], order: list[str], runs: int,
                spend: float | None = None) -> dict:
    return {"schema_version": "1", "baseline": {"tier": baseline, "model": baseline_model}, "tiers_tested": tiers,
            "results": results, "cheapest_tier_where_quality_held": cheapest_holding(results, order), "order": order,
            "runs_per_case": runs, "spend_usd": spend,
            "not_covered": "Reasoning effort was not varied. Judgment-graded outputs are graded by a model. A tier that 'holds' showed no "
                           "difference on this suite, not none."}


def recommendation(sweep: dict) -> dict | None:
    """One model_tier recommendation for the cheapest recommended tier, or None when no cheaper tier is justified."""
    recs = [r for r in sweep["results"] if r.get("recommended")]
    if not recs:
        return None
    best = min(recs, key=lambda r: r["cost_ratio"])
    pr = best["pass_rate"]
    n = best["runs"]
    return {
        "id": "", "type": "model_tier", "target": {"file": "SKILL.md"},
        "rationale": (f"On {best['tier']} the skill passed {pr['tier']:.0%} of checks against {pr['baseline']:.0%} on the baseline model "
                      f"(no drop beyond chance, {n} graded runs, same cases), at {best['saving']:.0%} lower cost per run "
                      f"({best['cost_ratio']:.2f}x). Move to {best['tier']} only after a person has read a sample of the model-graded outputs; "
                      "reasoning effort was not varied."),
        "fix": f"Run the skill on {best['tier']} (document it as the minimum tested model) and keep the baseline as a fallback for hard inputs.",
        "evidence_refs": [f"measure/{config_name(best['tier'])}"], "risk": "medium", "draftable": False, "class": "manual",
        "category": "cost", "source": "sweep", "rule": "model_tier_sweep",
        "expected_cost_delta": {"static_tokens": None, "runtime_tokens": None, "basis": "measured"},
        "contract_ids_touched": [], "required_tests": ["all-cases"], "diff": None, "status": "proposed",
        "measured": {"tier": best["tier"], "cost_ratio": best["cost_ratio"], "saving": best["saving"], "runs": n,
                     "label": "M-local"},
    }
