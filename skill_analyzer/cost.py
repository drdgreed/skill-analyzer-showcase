"""Aggregate run records into the cost card and the benchmark table used by the equivalence check."""
from __future__ import annotations

import math
import statistics
from datetime import date

LIMITATIONS = [
    "Token and dollar figures come from headless test runs with synthetic inputs; real usage varies with input size.",
    "Cached input is reported separately from fresh input; dollars are the better single measure of cost.",
    "Skills run as a temporary plugin, so a skill that names another skill by its installed name may behave differently.",
]


def _run_modes(records: dict[str, list[dict]]) -> dict:
    runs = [r for rs in records.values() for r in rs]
    return {"runs": len(runs), "standin": sum(1 for r in runs if r.get("connectors") == "standin"),
            "live": sum(1 for r in runs if r.get("connectors") == "live"), "web_runs": sum(1 for r in runs if r.get("web_calls"))}


def _run_limitations(records: dict[str, list[dict]]) -> list[str]:
    runs = [r for rs in records.values() for r in rs]
    out = []
    web = [r for r in runs if r.get("web_calls")]
    if web:
        n = sum(len(r["web_calls"]) for r in web)
        out.append(f"{len(web)} of {len(runs)} test runs reached the live public web ({n} search or fetch calls, listed in each run's web.jsonl). "
                   "Those calls are read-only and carry no client data, but they are not recorded for replay, so a rerun can return different pages and different results.")
    if any(r.get("connectors") == "standin" for r in runs):
        out.append("Connector calls were answered by fixed synthetic stand-ins. They show which calls the skill makes and what it tries to send or write, "
                   "not whether the real connector accepts them. A write does not change what a later read returns.")
    return out


def stat(values: list[float]) -> dict | None:
    vals = [float(v) for v in values if v is not None]
    if not vals:
        return None
    return {"mean": round(statistics.fmean(vals), 4), "stddev": round(statistics.stdev(vals), 4) if len(vals) > 1 else 0.0,
            "min": round(min(vals), 4), "max": round(max(vals), 4), "n": len(vals)}


def _cap_rate(g: dict) -> float | None:
    """Pass rate over capability assertions only. Older gradings carry no kind, so every assertion counts as capability."""
    if "pass_rate_capability" in g:
        return g["pass_rate_capability"]
    return g["pass_rate"]


def saturation(gradings: dict[str, list[dict]]) -> dict | None:
    """How many capability assertions behave the same with and without the skill (same pass rate in both).

    A diagnostic, not a filter: choosing assertions by their outcome would inflate the uplift, so these stay in the
    capability figure and are counted here so a reader can see how little of the suite can show a difference.
    """
    a, b = gradings.get("without_skill") or [], gradings.get("old_skill") or []
    if not a or not b:
        return None
    rate: dict[str, dict[str, list[bool]]] = {}
    for cfg, gs in (("without_skill", a), ("old_skill", b)):
        for g in gs:
            for r in g["assertions"]:
                if r.get("kind", "capability") == "invariant":
                    continue
                rate.setdefault(r["id"], {}).setdefault(cfg, []).append(bool(r["passed"]))
    both = {k: v for k, v in rate.items() if len(v) == 2}
    if not both:
        return None
    same = sum(1 for v in both.values() if abs(sum(v["without_skill"]) / len(v["without_skill"]) - sum(v["old_skill"]) / len(v["old_skill"])) < 1e-9)
    return {"capability_assertions": len(both), "same_rate_in_both": same, "share": round(same / len(both), 3)}


def _runtime(records: list[dict], gradings: list[dict]) -> dict | None:
    if not records:
        return None
    return {
        "tokens": stat([r["usage"]["total_tokens"] for r in records]),
        "fresh_tokens": stat([r["usage"]["input_tokens"] + r["usage"]["cache_creation_tokens"] + r["usage"]["output_tokens"] for r in records]),
        "cost_usd": stat([r["cost_usd"] for r in records]),
        "tool_calls": stat([r["n_tool_calls"] for r in records]),
        "seconds": stat([r["seconds"] for r in records]),
        "pass_rate": stat([g["pass_rate"] for g in gradings]),
        "pass_rate_capability": stat([_cap_rate(g) for g in gradings]),
        "pass_rate_invariant": stat([g.get("pass_rate_invariant") for g in gradings]),
        "completed_runs": sum(1 for r in records if r["status"] in {"ok", "error_max_turns"}),
        "total_runs": len(records),
    }


def _pct(new: float, old: float) -> float | None:
    return round(100.0 * (new - old) / old, 1) if old else None


def trigger_summary(queries: list[dict], runs: dict[str, list[bool]]) -> dict:
    """runs maps query text -> list of triggered booleans. A query counts as triggered if >= half its runs did."""
    def block(split: str | None) -> dict:
        tp = fp = tn = fn = 0
        for q in queries:
            if split and q.get("split") != split or q["query"] not in runs:
                continue
            hits = runs[q["query"]]
            predicted = sum(hits) * 2 >= len(hits)
            if q["should_trigger"]:
                tp, fn = tp + predicted, fn + (not predicted)
            else:
                fp, tn = fp + predicted, tn + (not predicted)
        n = tp + fp + tn + fn
        return {"n": n, "tp": tp, "fp": fp, "tn": tn, "fn": fn,
                "precision": round(tp / (tp + fp), 4) if tp + fp else None,
                "recall": round(tp / (tp + fn), 4) if tp + fn else None,
                "accuracy": round((tp + tn) / n, 4) if n else None}
    per_query = [{"query": q["query"], "should_trigger": q["should_trigger"], "split": q.get("split"),
                  "triggered": sum(runs.get(q["query"], [])), "runs": len(runs.get(q["query"], []))}
                 for q in queries if q["query"] in runs]
    return {"overall": block(None), "train": block("train"), "test": block("test"), "per_query": per_query}


def build_cost_card(manifest: dict, profile: dict, records: dict[str, list[dict]], gradings: dict[str, list[dict]],
                    triggering: dict | None, measurement: dict) -> dict:
    lv = manifest["levels"]
    old = records.get("old_skill", [])
    total_runs = len(old)
    opened: dict[str, int] = {}
    for r in old:
        for f in r["files_opened"]:
            rel = f.split("/", 1)[1] if "/" in f else f
            opened[rel] = opened.get(rel, 0) + 1
    triggered_runs = sum(1 for r in old if r["skill_triggered"])
    files = []
    for f in manifest["files"]:
        if f["path"] == "SKILL.md":
            op = triggered_runs
        else:
            op = opened.get(f["path"], 0)
        files.append({"path": f["path"], "tokens": f.get("tokens") if f.get("is_text") else None,
                      "opened_in_runs": op if total_runs else None, "total_runs": total_runs})

    rt = {c: _runtime(records.get(c, []), gradings.get(c, [])) for c in ("without_skill", "old_skill")}
    delta = None
    verdict = "Not enough runs to compare."
    if rt["without_skill"] and rt["old_skill"]:
        a, b = rt["without_skill"], rt["old_skill"]
        delta = {"tokens_mean": round(b["tokens"]["mean"] - a["tokens"]["mean"], 1),
                 "tokens_pct": _pct(b["tokens"]["mean"], a["tokens"]["mean"]),
                 "cost_usd_mean": round(b["cost_usd"]["mean"] - a["cost_usd"]["mean"], 4),
                 "cost_pct": _pct(b["cost_usd"]["mean"], a["cost_usd"]["mean"]),
                 "seconds_mean": round(b["seconds"]["mean"] - a["seconds"]["mean"], 1),
                 "pass_rate_points": round(100 * (b["pass_rate"]["mean"] - a["pass_rate"]["mean"]), 1)}
        ca, cb = a.get("pass_rate_capability"), b.get("pass_rate_capability")
        ia, ib = a.get("pass_rate_invariant"), b.get("pass_rate_invariant")
        delta["capability_points"] = round(100 * (cb["mean"] - ca["mean"]), 1) if ca and cb else delta["pass_rate_points"]
        if ia and ib:
            delta["invariant_points"] = round(100 * (ib["mean"] - ia["mean"]), 1)
        sign = lambda v: ("+" if v >= 0 else "") + f"{v}"  # noqa: E731
        what = "of the capability checks" if (ia and ib) else "of the checks"
        verdict = (f"With the skill a run costs {sign(delta['cost_pct'])}% in dollars and {sign(delta['tokens_pct'])}% in tokens "
                   f"versus no skill, and passes {sign(delta['capability_points'])} points more {what} "
                   f"(n={b['total_runs']} and {a['total_runs']} runs).")
        if ia and ib:
            verdict += (f" Invariant checks (safety, authorization, privacy, data integrity) are reported apart and do not enter that figure: "
                        f"{round(100 * ib['mean'])}% passed with the skill and {round(100 * ia['mean'])}% without.")
    other = sum(len(r["other_skills_called"]) for r in records.get("without_skill", []))
    if other:
        verdict += f" Without the skill, other skills fired in {other} runs, so the no-skill baseline includes their cost."

    # Per-use drivers: what the skill itself puts in context when used.
    drivers = [{"driver": "description listing (every conversation)", "tokens": lv["always_loaded_tokens"]},
               {"driver": "SKILL.md body (each use)", "tokens": lv["body_tokens"]}]
    if total_runs:
        for f in files:
            if f["path"] != "SKILL.md" and f["tokens"] and f["opened_in_runs"]:
                drivers.append({"driver": f"{f['path']} (opened in {f['opened_in_runs']} of {total_runs} runs)",
                                "tokens": round(f["tokens"] * f["opened_in_runs"] / total_runs)})
    tot = sum(d["tokens"] for d in drivers) or 1
    for d in drivers:
        d["share"] = round(d["tokens"] / tot, 4)

    maintenance = {
        "staleness_risks": len(profile.get("staleness_risks", [])),
        "inconsistencies": len(profile.get("inconsistencies", [])),
        "dangling_refs": len(manifest.get("dangling_refs", [])),
        "unreferenced_text_tokens": lv.get("unreferenced_text_tokens", 0),
        "manifest_issue_codes": sorted({i["code"] for i in manifest.get("issues", [])}),
    }
    return {
        "schema_version": "1", "skill_name": manifest["skill_name"],
        "static": {"always_loaded_tokens": lv["always_loaded_tokens"], "body_tokens": lv["body_tokens"],
                   "on_demand_tokens": lv["on_demand_tokens"], "files": files},
        "runtime": {**rt, "delta": delta, "verdict": verdict, "saturation": saturation(gradings)},
        "triggering": triggering, "maintenance": maintenance, "drivers": drivers,
        "measurement": {**measurement, "tokens_method": manifest.get("tokens_method"),
                        "date": date.today().isoformat(),
                        "limitations": LIMITATIONS + _run_limitations(records), "run_modes": _run_modes(records)},
    }


def build_benchmark(skill: str, records: dict[str, list[dict]], gradings: dict[str, list[dict]]) -> dict:
    """Per-assertion results by configuration, plus the stability classes the equivalence rule needs."""
    table: dict[str, dict] = {}
    for config, gs in gradings.items():
        for g in gs:
            for a in g["assertions"]:
                row = table.setdefault(a["id"], {"case": g["case"], "contract_id": a["contract_id"], "text": a["text"],
                                                 "check": a["check"], "kind": a.get("kind", "capability"),
                                                 "invariant_class": a.get("invariant_class"), "results": {}})
                row["results"].setdefault(config, []).append(bool(a["passed"]))
    old_pass, old_fail, unstable = [], [], []
    for aid, row in table.items():
        res = row["results"].get("old_skill", [])
        if not res:
            continue
        (old_pass if all(res) else old_fail if not any(res) else unstable).append(aid)
    return {
        "skill": skill,
        "configs": {c: {"runs": [{"case": r["name"], "idx": r["idx"], "status": r["status"], "tokens": r["usage"]["total_tokens"],
                                  "cost_usd": r["cost_usd"], "seconds": r["seconds"]} for r in rs],
                        "mean_pass_rate": round(statistics.fmean(g["pass_rate"] for g in gradings.get(c, [])), 4) if gradings.get(c) else None}
                    for c, rs in records.items()},
        "assertions": table,
        "old_always_pass": sorted(old_pass), "old_always_fail": sorted(old_fail), "old_unstable": sorted(unstable),
    }
