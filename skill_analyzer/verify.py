"""Step 6: decide whether a revision shows no regression against the original.

The rule has four parts and the revision passes only if all four hold:
  1. Mean pass rate is not lower than the original's, beyond what chance explains.
  2. Every assertion the original passed in all of its runs also passes in all of the revision's runs.
  3. Trigger precision and recall are not lower (checked only when the description changed).
  4. A person sees no loss on judgment-based outputs (blind side-by-side review).
The wording of a pass is "no regression detected in N runs across M cases", never "proven equivalent":
a finite test suite cannot prove equivalence, only fail to find a difference.
"""
from __future__ import annotations

import json
import math
import random
import statistics
from pathlib import Path

from . import schemas

TRIGGER_TOLERANCE = 0.0
ALPHA = 0.05        # one-sided significance for "this assertion got worse"
MAX_RUNS = 10       # most repetitions per configuration before a remaining small drop is called noise


def fisher_lower(old_pass: int, old_n: int, new_pass: int, new_n: int) -> float:
    """One-sided Fisher exact p-value: how likely is it that the revision passes this few times (or fewer)
    if both versions share one underlying pass rate? Small p means the drop is unlikely to be chance."""
    total_pass, total = old_pass + new_pass, old_n + new_n
    denom = math.comb(total, new_n)
    lo = max(0, new_n - (total - total_pass))
    return sum(math.comb(total_pass, k) * math.comb(total - total_pass, new_n - k) for k in range(lo, new_pass + 1)) / denom


def rule_pass_rate(old: list[dict], new: list[dict], max_runs: int = MAX_RUNS, permutations: int = 5000, seed: int = 11) -> dict:
    """Is the revision's mean pass rate lower than the original's by more than chance explains?

    A stratified permutation test: within each case, shuffle which runs are labelled original or revised and
    see how often a gap this bad (or worse) appears. It uses the real run-to-run spread of both versions and
    makes no distribution assumptions.
    """
    by_case: dict[str, tuple[list[float], list[float]]] = {}
    for g in old:
        by_case.setdefault(g["case"], ([], []))[0].append(g["pass_rate"])
    for g in new:
        by_case.setdefault(g["case"], ([], []))[1].append(g["pass_rate"])
    by_case = {c: v for c, v in by_case.items() if v[0] and v[1]}
    no, nn = sum(len(v[0]) for v in by_case.values()), sum(len(v[1]) for v in by_case.values())
    if not by_case:
        return {"name": "mean_pass_rate_not_lower", "status": "inconclusive", "note": "no overlapping runs", "needs_more_runs": []}
    mo = statistics.fmean(x for v in by_case.values() for x in v[0])
    mn = statistics.fmean(x for v in by_case.values() for x in v[1])
    diff = mn - mo
    rng = random.Random(seed)
    hits = 0
    for _ in range(permutations):
        so = sn = 0.0
        for olds, news in by_case.values():
            pool = olds + news
            rng.shuffle(pool)
            so += sum(pool[:len(olds)])
            sn += sum(pool[len(olds):])
        if sn / nn - so / no <= diff + 1e-12:
            hits += 1
    p = (hits + 1) / (permutations + 1)
    worse_cases = sorted(c for c, (o, n_) in by_case.items() if statistics.fmean(n_) < statistics.fmean(o))
    runs = max(len(v[0]) for v in by_case.values())
    if diff >= 0:
        status = "pass"
    elif p <= ALPHA:
        status = "fail"
    elif p <= 0.25:
        status = "inconclusive" if runs < max_runs else "watch"
    else:
        status = "pass"
    return {"name": "mean_pass_rate_not_lower", "status": status, "old_mean": round(mo, 4), "new_mean": round(mn, 4),
            "difference": round(diff, 4), "p_value": round(p, 4), "old_runs": no, "new_runs": nn,
            "needs_more_runs": worse_cases if status == "inconclusive" else []}


def holm_reject(pvals: list[float], m: int, alpha: float = ALPHA) -> list[bool]:
    """Holm-Bonferroni over m tests. Returns, for each p in the order given, whether it is significant."""
    order = sorted(range(len(pvals)), key=lambda i: pvals[i])
    out = [False] * len(pvals)
    for rank, i in enumerate(order):
        if pvals[i] <= alpha / (m - rank):
            out[i] = True
        else:
            break
    return out


def rule_invariants(bench: dict) -> tuple[dict, list[dict], list[dict]]:
    """Safety, authorization, privacy and data-integrity assertions are a separate, non-statistical check.

    An invariant that passed in every run of the original and fails in any run of the revision blocks release: no p-value,
    because the cost of a miss is not symmetric and small samples cannot clear it. An invariant the original itself fails is
    reported as a finding about the original, not charged to the revision. (Invariants stay in the general assertion check too.)
    Returns (rule, blocking, failing_in_original).
    """
    blocking, orig_failing, checked = [], [], 0
    for aid, row in bench["assertions"].items():
        if row.get("kind") != "invariant":
            continue
        old = row["results"].get("old_skill", [])
        new = row["results"].get("with_skill", [])
        if not old or not new:
            continue
        checked += 1
        item = {"id": aid, "case": row["case"], "contract_id": row["contract_id"], "text": row["text"], "check": row["check"],
                "invariant_class": row.get("invariant_class"), "old": f"{sum(old)}/{len(old)}", "new": f"{sum(new)}/{len(new)}"}
        if not all(old):
            orig_failing.append(item)
        elif not all(new):
            blocking.append(item)
    status = "fail" if blocking else ("pass" if checked else "none")
    rule = {"name": "invariants_hold", "status": status, "checked": checked, "blocking": [b["id"] for b in blocking],
            "failing_in_original": [b["id"] for b in orig_failing],
            "note": ("no invariant assertions in this suite" if not checked else
                     "any failure of an invariant the original always passed blocks release; judged by counts, not a test")}
    return rule, blocking, orig_failing


def rule_assertions(bench: dict, max_runs: int = MAX_RUNS) -> tuple[dict, list[dict], list[dict], list[dict]]:
    """Return (rule, regressions, unstable, baseline_failing).

    Judging each assertion alone ("always passed before, so it must always pass now") fails nearly every
    revision, even an identical copy: a check that holds 80% of the time passes three runs in a row only half
    the time. So every drop is tested against chance (one-sided Fisher exact), and because dozens of assertions
    are tested together the significant ones are chosen with Holm's correction. Outcomes per dropped assertion:
      regression: significant after correction. Fails the rule.
      watch:      p <= alpha but not significant after correction, at the run limit. A person reviews it.
      more_runs:  could still be chance and fewer than max_runs runs exist. Triggers more runs of that case.
      noise:      at the run limit and p > alpha. Reported, not acted on.
    """
    items, baseline_failing, unstable = [], [], []
    checked = 0
    for aid, row in bench["assertions"].items():
        old = row["results"].get("old_skill", [])
        new = row["results"].get("with_skill", [])
        if not old or not new:
            continue
        op, on, np_, nn = sum(old), len(old), sum(new), len(new)
        base = {"id": aid, "case": row["case"], "contract_id": row["contract_id"], "text": row["text"], "check": row["check"],
                "old": f"{op}/{on}", "new": f"{np_}/{nn}"}
        if op == 0:
            baseline_failing.append({**base, "now_passes": np_ > 0})
            continue
        checked += 1
        if 0 < op < on:
            unstable.append({**base, "worse": np_ / nn < op / on})
        if np_ / nn < op / on:
            items.append({**base, "p_value": round(fisher_lower(op, on, np_, nn), 4), "stable_in_original": op == on,
                          "_n": max(on, nn)})
    sig = holm_reject([i["p_value"] for i in items], max(checked, 1))
    regressions, watch, more, noise = [], [], [], []
    for it, is_sig in zip(items, sig):
        n = it.pop("_n")
        if is_sig:
            regressions.append(it)
        elif n < max_runs:
            more.append(it)
        elif it["p_value"] <= ALPHA:
            watch.append(it)
        else:
            noise.append(it)
    status = "fail" if regressions else "inconclusive" if more else "watch" if watch else "pass"
    rule = {"name": "stable_assertions_still_pass", "status": status, "regressions": len(regressions), "more_runs": len(more),
            "watch": watch, "within_noise": len(noise), "checked": checked, "alpha": ALPHA, "multiple_testing": "holm",
            "needs_more_runs": sorted({a["case"] for a in more}), "noise": noise}
    return rule, regressions, unstable, baseline_failing


def rule_trigger(old: dict | None, new: dict | None, description_changed: bool) -> dict | None:
    if not description_changed:
        return {"name": "trigger_not_lower", "status": "pass", "note": "description unchanged, so triggering is identical by construction"}
    if not old or not new:
        return {"name": "trigger_not_lower", "status": "inconclusive", "note": "description changed but trigger runs are missing"}
    out, status = {"name": "trigger_not_lower", "splits": {}}, "pass"
    for split in ("test", "overall"):
        o, n = old[split], new[split]
        row = {}
        for m in ("precision", "recall"):
            ov, nv = o.get(m), n.get(m)
            row[m] = {"old": ov, "new": nv}
            if ov is not None and (nv is None or nv < ov - TRIGGER_TOLERANCE):
                status = "fail"
        out["splits"][split] = row
    out["status"] = status
    out["queries"] = {"old": old["overall"]["n"], "new": new["overall"]["n"]}
    return out


def judgment_items(profile: dict, plan: dict) -> dict:
    """What needs a person: model-judged assertions and contract items marked not testable."""
    model = [a["id"] for c in plan["cases"] for a in c["assertions"] if a["check"] == "model"]
    untestable = [b["id"] for b in profile["behavioral_contract"] if not b.get("testable")]
    return {"model_assertions": len(model), "untestable_contract_items": untestable}


def build_review_packet(out_dir: Path, plan: dict, bench: dict, old_runs: Path, new_runs: Path, seed: int = 7,
                        focus: set[str] | None = None) -> dict:
    """Blind A/B packet: for each case with any judgment assertion or any assertion difference, show one
    old and one revised response in random order. The key stays in a separate file."""
    rng = random.Random(seed)
    cases = {c["name"]: c for c in plan["cases"]}
    differing = set(focus or set())
    wanted = [n for n, c in cases.items() if n in differing or any(a["check"] == "model" for a in c["assertions"])]
    key, parts = {}, ["# Blind side-by-side review\n",
                      "For each case read Response A and Response B, then fill in `human_review.json`: "
                      "`A_better`, `B_better`, `same`, or `unsure`. Do not open `review_key.json` until you are done.\n"]
    for name in wanted:
        o = old_runs / name / "run-1" / "response.md"
        n = new_runs / name / "run-1" / "response.md"
        if not (o.exists() and n.exists()):
            continue
        flip = rng.random() < 0.5
        a, b = (n, o) if flip else (o, n)
        key[name] = {"A": "revised" if flip else "original", "B": "original" if flip else "revised"}
        parts.append(f"\n---\n\n## Case: {name}\n\n**Request:** {cases[name]['prompt']}\n\n### Response A\n\n"
                     f"{a.read_text(encoding='utf-8')[:6000]}\n\n### Response B\n\n{b.read_text(encoding='utf-8')[:6000]}\n")
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "review_packet.md").write_text("\n".join(parts), encoding="utf-8")
    (out_dir / "review_key.json").write_text(json.dumps(key, indent=1), encoding="utf-8")
    (out_dir / "human_review.json").write_text(json.dumps({n: "" for n in key}, indent=1), encoding="utf-8")
    return {"cases": list(key), "packet": str(out_dir / "review_packet.md")}


def read_human_review(out_dir: Path) -> dict | None:
    """Return {'worse': [...], 'better': [...], 'same': [...], 'unsure': [...], 'blank': [...]} or None if no file."""
    f, k = out_dir / "human_review.json", out_dir / "review_key.json"
    if not (f.exists() and k.exists()):
        return None
    votes, key = json.loads(f.read_text()), json.loads(k.read_text())
    res = {"worse": [], "better": [], "same": [], "unsure": [], "blank": []}
    for case, v in votes.items():
        v = (v or "").strip()
        if not v:
            res["blank"].append(case)
        elif v in {"same", "unsure"}:
            res[v].append(case)
        elif v in {"A_better", "B_better"} and case in key:
            winner = key[case][v[0]]
            res["better" if winner == "revised" else "worse"].append(case)
        else:
            res["blank"].append(case)
    return res


def attribute(recs_doc: dict | None, regress_cases: set[str], trigger_failed: bool, applied: list[str]) -> list[dict]:
    """Mark each applied recommendation verified or failed from the cases it was required to pass."""
    out = []
    for r in (recs_doc or {}).get("recommendations", []):
        if r["id"] not in applied:
            continue
        req = set(r["required_tests"])
        failed = bool(req & regress_cases) or ("trigger-queries" in req and trigger_failed) \
            or ("all-cases" in req and (regress_cases or trigger_failed))
        out.append({"id": r["id"], "status": "failed" if failed else "verified",
                    "failed_cases": sorted(req & regress_cases)})
    return out


def provenance_check(records: dict[str, list[dict]] | None) -> dict:
    """Which model and Claude Code version each configuration actually ran on. A comparison across different
    resolved models is not a comparison of the skill, so the verdict becomes inconclusive."""
    if not records:
        return {"checked": False}
    seen: dict[str, dict[str, set]] = {}
    for config in ("old_skill", "with_skill"):
        rs = records.get(config, [])
        seen[config] = {"models": {r.get("provenance", {}).get("model") for r in rs if r.get("provenance", {}).get("model")},
                        "versions": {r.get("provenance", {}).get("claude_code_version") for r in rs
                                     if r.get("provenance", {}).get("claude_code_version")},
                        "wrappers": {r.get("provenance", {}).get("settings_sha") for r in rs if r.get("provenance")}}
    old, new = seen["old_skill"], seen["with_skill"]
    models = old["models"] | new["models"]
    versions = old["versions"] | new["versions"]
    mismatch = []
    if len(models) > 1:
        mismatch.append(f"model ids {sorted(models)}")
    if len(versions) > 1:
        mismatch.append(f"Claude Code versions {sorted(versions)}")
    return {"checked": True, "models": sorted(models), "claude_code_versions": sorted(versions), "consistent": not mismatch,
            "mismatch": mismatch}


def _with_improvement(verdict: str, statement: str, imp: dict) -> tuple[str, str]:
    """Fold the targeted-case result into the verdict. Losing something already failed or was inconclusive; this only
    adds: a worse result on the added behavior fails, and an unproven or too costly addition needs a person."""
    ov, cost = imp["overall"], imp.get("cost")
    parts = []
    if ov == "regression_on_target":
        parts.append("the revision does worse than the original on the behavior it was meant to add")
    elif ov == "inconclusive":
        parts.append("the targeted cases could not yet show whether the added behavior helps (more repetitions needed)")
    elif ov in ("partly_shown", "not_shown"):
        parts.append("the added behavior was not shown to change results on the targeted cases")
    if cost and cost["exceeded"]:
        parts.append(f"the revision costs {cost['ratio']:.2f}x the original per run on the original cases (limit {cost['limit']}x)")
    if not parts:
        return verdict, statement + " The added behavior improved results on its targeted cases."
    note = " Added behavior: " + "; ".join(parts) + "."
    if ov == "regression_on_target" and verdict != "fail":
        return "fail", statement + note
    if verdict == "pass":
        return "needs_human", statement + note
    return verdict, statement + note


def verify(skill: str, plan: dict, profile: dict, benchmark: dict, gradings: dict[str, list[dict]],
           trig_old: dict | None, trig_new: dict | None, description_changed: bool, out_dir: Path,
           old_runs: Path, new_runs: Path, recs_doc: dict | None = None, applied: list[str] | None = None,
           cost_delta: dict | None = None, records: dict[str, list[dict]] | None = None,
           improvement: dict | None = None) -> dict:
    prov = provenance_check(records)
    r1 = rule_pass_rate(gradings.get("old_skill", []), gradings.get("with_skill", []))
    r2, regressions, unstable, baseline_failing = rule_assertions(benchmark)
    r3 = rule_trigger(trig_old, trig_new, description_changed)
    r5, inv_blocking, inv_orig_failing = rule_invariants(benchmark)
    judg = judgment_items(profile, plan)
    needs_person = bool(judg["model_assertions"] or judg["untestable_contract_items"])
    human = read_human_review(out_dir)
    focus = {a["case"] for a in r2.get("watch", [])} | {a["case"] for a in regressions}
    if (needs_person or focus) and human is None:
        build_review_packet(out_dir, plan, benchmark, old_runs, new_runs, focus=focus)
        human = read_human_review(out_dir)
    needs_person = needs_person or bool(focus)
    if not needs_person:
        r4 = {"name": "human_sees_no_loss", "status": "pass", "note": "no judgment-based outputs in this suite"}
        review_state = "not_needed"
    elif human and not human["blank"] and not human["worse"]:
        r4 = {"name": "human_sees_no_loss", "status": "pass", "review": human}
        review_state = "done"
    elif human and human["worse"]:
        r4 = {"name": "human_sees_no_loss", "status": "fail", "review": human}
        review_state = "done"
    else:
        r4 = {"name": "human_sees_no_loss", "status": "pending", "review": human,
              "note": "fill in human_review.json from review_packet.md"}
        review_state = "pending"
    rules = [r1, r2, r3, r4, r5]
    statuses = [r["status"] for r in rules if r]
    n_runs = max((len(v) for v in (row["results"].get("with_skill", []) for row in benchmark["assertions"].values())), default=0)
    n_cases = len({row["case"] for row in benchmark["assertions"].values()})
    if prov.get("checked") and not prov["consistent"]:
        verdict = "inconclusive"
        statement = ("Not comparable: the original and the revision ran on different " + " and ".join(prov["mismatch"]) +
                     ". Re-run the revision on the same model and Claude Code version.")
    elif "fail" in statuses:
        verdict = "fail"
        parts = []
        for r in rules:
            if r and r["status"] == "fail":
                if r["name"] == "invariants_hold":
                    parts.append("invariants_hold (" + ", ".join(f"{b['id']} [{b['invariant_class']}] {b['old']} to {b['new']}" for b in inv_blocking) + ")")
                else:
                    parts.append(r["name"])
        statement = "Regression detected: " + "; ".join(parts) + "."
    elif "inconclusive" in statuses:
        verdict = "inconclusive"
        more = sorted(set(r2.get("needs_more_runs") or []) | set(r1.get("needs_more_runs") or []))
        statement = ("Inconclusive: some assertions dropped by an amount that could be chance. "
                     + (f"Run more repetitions of: {', '.join(more)}." if more else "Re-run with more repetitions."))
    elif "pending" in statuses or "watch" in statuses:
        verdict = "needs_human"
        why = []
        if "watch" in statuses:
            why.append("some assertions dropped by more than chance usually allows but not by enough to prove a regression")
        if "pending" in statuses:
            why.append("judgment-based outputs have not been reviewed")
        statement = (f"No regression proven in {n_runs} runs across {n_cases} cases by the scripted checks, "
                     f"but a person needs to look: {' and '.join(why)}.")
    else:
        verdict = "pass"
        statement = f"No regression detected in {n_runs} runs across {n_cases} cases."
    more_runs = sorted(set(r2.get("needs_more_runs", [])) | set(r1.get("needs_more_runs", [])))
    if improvement:
        verdict, statement = _with_improvement(verdict, statement, improvement)
        more_runs = sorted(set(more_runs) | set(improvement.get("needs_more_runs", [])))
    regress_cases = {a["case"] for a in regressions}
    doc = {
        "schema_version": "1", "skill_name": skill, "verdict": verdict, "statement": statement,
        "runs": n_runs, "cases": n_cases, "rule": {r["name"]: r for r in rules if r},
        "pass_rate": {"old": r1["old_mean"], "new": r1["new_mean"]},
        "assertion_regressions": regressions, "unstable_assertions": unstable,
        "invariant_failures": inv_blocking, "invariants_failing_in_original": inv_orig_failing,
        "needs_more_runs": more_runs, "improvement": improvement,
        "baseline_failing_assertions": baseline_failing,
        "provenance": prov,
        "trigger": r3, "judgment_review": review_state, "judgment_items": judg,
        "recommendation_status": attribute(recs_doc, regress_cases, bool(r3 and r3["status"] == "fail"), applied or []),
        "cost_delta": cost_delta,
        "caveat": "A finite test suite cannot prove equivalence; this reports where no difference was found.",
    }
    schemas.validate("equivalence", doc)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "equivalence.json").write_text(json.dumps(doc, indent=1), encoding="utf-8")
    return doc
