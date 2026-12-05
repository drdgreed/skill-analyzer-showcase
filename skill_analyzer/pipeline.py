"""Orchestration across steps. Only the verify-with-escalation loop lives here so far."""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from . import rubric as rubric_mod
from . import rubric_judge, rubric_recs, schemas
from .config import Config
from .cost import build_benchmark
from .llm import Claude
from .measure import collect_results, held_for_standin, run_cases, runnable
from .verify import MAX_RUNS, verify

ESCALATION_STEP = 4


def verify_with_escalation(cfg: Config, skill_name: str, plan: dict, profile: dict, wraps: dict[str, Path], out_dir: Path,
                           claude: Claude, current_runs: int, trig_old: dict | None = None, trig_new: dict | None = None,
                           description_changed: bool = False, recs_doc: dict | None = None, applied: list[str] | None = None,
                           progress: Callable[[str], None] = print, verify_dir: Path | None = None, live: bool = False,
                           targeted: dict | None = None) -> dict:
    """Verify, and while the answer is only 'could be chance', run more repetitions of the cases involved.

    Stops when the verdict is anything but inconclusive, when every involved case has MAX_RUNS runs, or when the
    spend cap is reached (the last verdict is then returned with `stopped_by` set).
    """
    runs = current_runs
    vd = verify_dir or out_dir / "verify"
    configs = ("old_skill", "with_skill")
    full_plan = improvement.merge_plans(plan, targeted)

    def assess():
        records, gradings = collect_results(out_dir, configs)
        (orec, ogr), (trec, tgr) = improvement.split_results(records, gradings)
        imp = None
        if targeted:
            imp = improvement.evaluate(targeted, tgr.get("old_skill", []), tgr.get("with_skill", []), orec.get("old_skill", []),
                                       orec.get("with_skill", []), cfg.max_cost_ratio)
        doc = verify(skill_name, plan, profile, build_benchmark(skill_name, orec, ogr), ogr, trig_old, trig_new,
                     description_changed, vd, out_dir / "old_skill", out_dir / "with_skill", recs_doc, applied, records=orec,
                     improvement=imp)
        return doc

    while True:
        doc = assess()
        doc["escalation_rounds"] = (runs - current_runs) // ESCALATION_STEP
        if doc["verdict"] != "inconclusive" or not doc["needs_more_runs"] or runs >= MAX_RUNS:
            return doc
        runs = min(MAX_RUNS, runs + ESCALATION_STEP)
        progress(f"inconclusive on {doc['needs_more_runs']}; running up to {runs} repetitions of those cases")
        before = claude.budget.spent
        run_cases(cfg, skill_name, full_plan, wraps, out_dir, claude, configs=configs, runs=runs,
                  only_cases=set(doc["needs_more_runs"]), progress=progress, live=live)
        if claude.budget.cap is not None and claude.budget.spent >= claude.budget.cap:
            doc = assess()
            doc["stopped_by"] = "spend cap"
            return doc
        if claude.budget.spent == before:      # nothing new ran (all cached), so another round cannot help
            return doc


# ---------------------------------------------------------------------------------------------
# Full analysis and revision verification
# ---------------------------------------------------------------------------------------------
import json
import time

from .characterize import characterize
from .ingest import build_manifest, open_skill, write_manifest
from .library import update_library
from .measure import measure, run_cases, run_triggers, wrappers_for
from .recommend import recommend
from . import limits as limits_mod
from .report import write_report
from .revise import draft_revision
from .testplan import build_test_plan
from .tokens import TokenCounter
from .cost import trigger_summary
from . import improvement

EST_RUN_USD = 0.13       # typical cost of one case run measured in testing ($0.08 to $0.25)
EST_GRADE_USD = 0.02
EST_TRIGGER_USD = 0.04


class SpendEstimateExceeds(RuntimeError):
    pass


def list_skills(skills_dir: Path) -> dict[str, Path]:
    return {p.name: p for p in sorted(Path(skills_dir).iterdir()) if p.is_dir() and (p / "SKILL.md").exists()}


def select_cases(plan: dict, n: int | None, live: bool = False) -> dict:
    """Pick at most n runnable cases that keep the most contract coverage and at least one near miss."""
    cases = [c for c in plan["cases"] if runnable(c, live)]
    if not n or n >= len(cases):
        return plan
    chosen: list[dict] = []
    covered: set[str] = set()
    pool = list(cases)
    near = next((c for c in pool if c["kind"] == "near_miss"), None)
    if near:
        chosen.append(near)
        pool.remove(near)
        covered |= {a["contract_id"] for a in near["assertions"]}
    while pool and len(chosen) < n:
        best = max(pool, key=lambda c: len({a["contract_id"] for a in c["assertions"]} - covered))
        chosen.append(best)
        pool.remove(best)
        covered |= {a["contract_id"] for a in best["assertions"]}
    names = {c["name"] for c in chosen}
    sub = {**plan, "cases": [c for c in plan["cases"] if c["name"] in names]}
    sub["subset"] = {"cases_used": len(chosen), "cases_available": len(cases)}
    sub["contract_coverage"] = [{"contract_id": cc["contract_id"], "cases": [x for x in cc["cases"] if x in names]}
                                for cc in plan["contract_coverage"]]
    return sub


def estimate_spend(plan: dict, runs: int, n_queries: int, trigger_runs: int, stage: str = "analyze", live: bool = False) -> float:
    """Rough dollars for a stage, from per-run costs seen in testing. `analyze` runs the original and no-skill
    configurations plus trigger queries; `verify` runs the revision once, re-runs triggers, and reserves for escalation."""
    cases = [c for c in plan["cases"] if runnable(c, live)]
    graded = sum(1 for c in cases if any(a["check"] == "model" for a in c["assertions"]))
    per_config = len(cases) * runs * EST_RUN_USD + graded * runs * EST_GRADE_USD
    trig = n_queries * trigger_runs * EST_TRIGGER_USD
    if stage == "analyze":
        return round(2 * per_config + trig + 1.5, 2)          # 1.5 = recommend + revise model calls
    return round(per_config + trig + 0.5 * per_config, 2)     # escalation reserve


def _load(path: Path):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def _save(path: Path, obj) -> None:
    path.write_text(json.dumps(obj, indent=1), encoding="utf-8")


def collect_run(run_dir: Path) -> dict:
    return {"rubric": _load(run_dir / "rubric_scores.json"), "rubric_revised": _load(run_dir / "rubric_scores_revised.json"),
            "intake": _load(run_dir / "intake.json"), "manifest": _load(run_dir / "manifest.json"), "profile": _load(run_dir / "profile.json"),
            "plan": _load(run_dir / "test_plan.json"), "cost_card": _load(run_dir / "measure" / "cost_card.json"),
            "recommendations": _load(run_dir / "recommendations.json"), "revision": _load(run_dir / "revision.json"),
            "equivalence": _load(run_dir / "verify" / "equivalence.json"), "sweep": _load(run_dir / "sweep.json"),
            "limits": limits_mod.load(run_dir), "benchmark": _load(run_dir / "measure" / "benchmark.json"),
            "freeze": _load(run_dir / "freeze_status.json")}


def _snapshot_skill(root: Path, manifest: dict, run_dir: Path) -> None:
    """Keep a copy of the text that was analyzed, so the check-up can quote the author's own words and the run is auditable."""
    snap = run_dir / "skill_snapshot"
    if snap.exists():
        return
    for rel, text in _skill_files(root, manifest).items():
        dst = snap / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(text[:300_000], encoding="utf-8")


def _skill_files(root: Path, manifest: dict) -> dict[str, str]:
    files = {}
    for f in manifest["files"]:
        if f.get("is_text"):
            try:
                files[f["path"]] = (root / f["path"]).read_text(encoding="utf-8", errors="replace")
            except OSError:
                pass
    return files


def rubric_review(root: Path, manifest: dict, intake_data: dict, others: list[dict], card: dict | None, rb, *, claude=None,
                  model: str | None = None, judged: dict | None = None, entries: list[dict] | None = None) -> dict:
    """Score a skill folder against the rubric. Mechanical checks spend nothing; with `claude`, judged items cost a few calls."""
    from .ingest import parse_frontmatter
    from .rubric_checks import Ctx, run_checks
    files = _skill_files(root, manifest)
    ctx = Ctx(root, manifest, files, parse_frontmatter(files.get("SKILL.md", "")), intake_data, intake_data.get("surface"),
              {o["name"]: o["description"] for o in others}, card)
    if judged is None and claude is not None:
        judged = rubric_judge.judge(rb, root, manifest, intake_data, run_checks(rb, ctx), claude, model)
    return rubric_recs.score_review(rb, ctx, intake_data, manifest, bool(others), judged=judged, entries=entries)


def _card_with_sweep(card: dict | None, sweep: dict | None) -> dict | None:
    """Rubric checks read measured results from the cost card; the sweep rides along under its own key, never saved into the card."""
    return {**card, "sweep": sweep} if card and sweep else card


def rescore(cfg: Config, run_dir: Path, skill_path: str | Path, skills_dir: Path | None = None, intake_data: dict | None = None,
            progress: Callable[[str], None] = print, claude: Claude | None = None) -> dict:
    """Re-apply a person's score decisions (and optionally a corrected intake), then rebuild the ranked recommendations.

    No model calls unless `claude` is given, which re-runs the judged items: mechanical checks are re-run on the skill and
    model-judged scores are otherwise reused from the run.
    """
    run = collect_run(run_dir)
    if (run["revision"] or {}).get("selected"):
        raise RuntimeError("a revision has already been drafted from the current recommendation ids; scores can no longer be re-ranked in "
                           "this run. Start a new analysis, or decide the rest by hand.")
    base = _load(run_dir / "recommendations.analyzer.json")
    manifest, saved = run["manifest"], run["rubric"]
    if not (base and manifest and saved):
        raise RuntimeError("this run has no rubric scores to re-apply; run `analyze` with --intake first")
    rb = rubric_mod.load(cfg.rubric_file)
    intake_data = intake_data if intake_data is not None else run["intake"]
    _save(run_dir / "intake.json", intake_data)
    root, _ = open_skill(skill_path)
    library = list_skills(skills_dir) if skills_dir else {}
    if saved.get("extra_items") and not library and any(i in saved["extra_items"] for i in ("E3", "E4", "E5")):
        progress("note: the original run compared against a skills folder; pass --skills-dir again so those items are re-scored")
    others = [{"name": n, "description": build_manifest(p, TokenCounter(exact=False))["description"]} for n, p in library.items() if n != manifest["skill_name"]]
    from . import overrides as overrides_mod
    judged = None if claude else (_load(run_dir / "rubric_judged.json") or {})
    if claude:
        progress("re-running the judged rubric items (a few model calls, every quote checked by script)")
    agg = rubric_review(root, manifest, intake_data, others, _card_with_sweep(run["cost_card"], run["sweep"]), rb, claude=claude, model=cfg.model("strong"), judged=judged,
                        entries=overrides_mod.load(run_dir))
    raw = agg.pop("_raw")
    if claude:
        rubric_judge.save({k: v for k, v in raw.items() if v["method"] == "model"}, run_dir)
    _save(run_dir / "rubric_raw.json", raw)
    rubric_recs.save(agg, run_dir)
    recs = rubric_recs.build(rb, agg, base, manifest, intake_data)
    schemas.validate("recommendations", recs)
    _save(run_dir / "recommendations.json", recs)
    write_report(run_dir, collect_run(run_dir))
    return agg


class SelectionError(ValueError):
    pass


def resolve_selection(recs_doc: dict, tokens: list[str] | None, all_draftable: bool) -> list[str]:
    """Turn what a person chose (REC-### or a rubric id such as A8) into recommendation ids. Refuses what cannot be drafted."""
    recs = recs_doc["recommendations"]
    if all_draftable:
        ids = [r["id"] for r in recs if r.get("draftable")]
        if not ids:
            raise SelectionError("no recommendation can be drafted mechanically; every one needs a person to write the change")
        return ids
    if not tokens:
        raise SelectionError("choose what to draft: --select REC-001,A8 (recommendation ids or rubric ids) or --all-draftable")
    chosen: list[str] = []
    for t in tokens:
        t = t.strip()
        hits = [r for r in recs if r["id"].lower() == t.lower() or ((r.get("rubric") or {}).get("id") or "").lower() == t.lower()]
        if not hits:
            raise SelectionError(f"{t!r} matches no recommendation in this run")
        for r in hits:
            if not r.get("draftable"):
                raise SelectionError(f"{r['id']} ({r['type'].replace('_', ' ')}) cannot be drafted mechanically; it needs a person. "
                                     + (r.get("fix") or r["rationale"])[:200])
            if r["id"] not in chosen:
                chosen.append(r["id"])
    return chosen


def _try_rubric(cfg: Config):
    try:
        return rubric_mod.load(cfg.rubric_file)
    except (rubric_mod.RubricError, OSError):
        return None


def draft_selected(cfg: Config, run_dir: Path, skill_path: str | Path, tokens: list[str] | None, all_draftable: bool, claude: Claude,
                   progress: Callable[[str], None] = print) -> dict:
    """Draft only the fixes a person chose. Choosing more later adds to the earlier choice; the draft restarts from the original."""
    import shutil
    run = collect_run(run_dir)
    recs, manifest, profile = run["recommendations"], run["manifest"], run["profile"]
    if not recs or not profile:
        raise RuntimeError("this run has no recommendations yet; run `analyze` first")
    ids = resolve_selection(recs, tokens, all_draftable)
    chosen = sorted(set((run["revision"] or {}).get("selected", [])) | set(ids))
    for r in recs["recommendations"]:
        r["selected"] = r["id"] in chosen
        r["diff"] = None
        if r["status"] not in ("proposed",):
            r["status"] = "proposed"
    stale_dirs = [run_dir / "measure" / "with_skill", run_dir / "verify", run_dir / improvement.FILE,
                  *(run_dir / "measure" / "old_skill").glob(improvement.PREFIX + "*")]
    for stale in stale_dirs:
        if stale.is_file():
            stale.unlink()
        elif stale.exists():
            progress(f"removing earlier verification results ({stale.name}); they belonged to a different draft")
            shutil.rmtree(stale)
    root, _ = open_skill(skill_path)
    counter = TokenCounter(claude if cfg.exact_token_counts else None, cfg.model("fast"), cfg.root / "token_cache.json", exact=cfg.exact_token_counts)
    progress(f"drafting {len(chosen)} chosen fix(es): {', '.join(chosen)}")
    revision = draft_revision(root, manifest, profile, recs, claude, cfg.model("strong"), run_dir, counter, only=set(chosen))
    revision["selected"] = chosen
    tgts = improvement.targets_for(recs, set(revision.get("applied", [])), _try_rubric(cfg))
    if tgts:
        progress(f"writing targeted test cases for {', '.join(t['tid'] for t in tgts)} (from the rubric text, blind to the edit)")
        tplan = improvement.generate(tgts, profile, manifest, claude, cfg.model("strong"), runs=cfg.runs_per_case,
                                     blocked=cfg.blocked_domains)
        improvement.save(tplan, run_dir)
        revision["targeted"] = {"targets": [{k: t[k] for k in ("tid", "rec", "cases")} for t in tplan["targets"]],
                                "cases": len(tplan["cases"]), "dropped_in_lint": sorted({i["case"] for i in tplan["lint"] if i.get("case") and i["severity"] == "error"})}
    _save(run_dir / "revision.json", revision)
    _save(run_dir / "recommendations.json", recs)
    run = collect_run(run_dir)
    write_report(run_dir, run)
    return revision


def analyze(cfg: Config, skill_path: str | Path, skills_dir: Path | None, run_dir: Path, claude: Claude, *,
            runs: int | None = None, max_cases: int | None = None, measure_runs: bool = True, draft: bool = False,
            progress: Callable[[str], None] = print, live_requested: bool = False, intake_data: dict | None = None,
            allow_freeze_drift: bool = False) -> dict:
    """Steps 1-5 and 7 for one skill. Every step saves its artifact first, so a rerun resumes where it stopped."""
    run_dir.mkdir(parents=True, exist_ok=True)
    rb = None
    if intake_data is not None:
        rb = rubric_mod.load(cfg.rubric_file)       # fail before any paid step if the rubric is missing or unreadable
        _save(run_dir / "intake.json", intake_data)
    root, tmp = open_skill(skill_path)
    library = list_skills(skills_dir) if skills_dir else {}
    counter = TokenCounter(claude if cfg.exact_token_counts else None, cfg.model("fast"), cfg.root / "token_cache.json",
                           exact=cfg.exact_token_counts)

    manifest = _load(run_dir / "manifest.json")
    if not manifest:
        progress("1/5 ingest")
        manifest = build_manifest(root, counter, known_skills=list(library))
        write_manifest(manifest, run_dir)
    from . import freeze as freeze_mod
    fz = freeze_mod.check(cfg.root, cfg.rubric_file, manifest["skill_name"], manifest["source_hash"])
    if fz["state"] == "drift" and not allow_freeze_drift:
        raise freeze_mod.FreezeRefused(
            f"{manifest['skill_name']} is a frozen held-out skill, and " + "; ".join(fz["problems"]) + ". A run now would not count as a held-out result. "
            "Restore the frozen setup, re-freeze on purpose (and say why), or pass --allow-freeze-drift to run anyway; the run will be marked as not counting.")
    if fz["state"] in ("drift", "frozen"):
        _save(run_dir / "freeze_status.json", fz)
    _snapshot_skill(root, manifest, run_dir)
    if not (run_dir / "limits.json").exists():
        ctx = limits_mod.context_from(root, intake_data)
        limits_mod.save(run_dir, limits_mod.applicable(ctx), time.strftime("%Y-%m-%dT%H:%M:%S"))
    name = manifest["skill_name"]
    live = False
    if live_requested:
        from .clearance import require
        require(cfg, name)          # raises ClearanceRefused when the board has not cleared this skill
        live = True
    others = []
    for n, p in library.items():
        if n != name:
            others.append({"name": n, "description": build_manifest(p, TokenCounter(exact=False))["description"]})

    profile = _load(run_dir / "profile.json")
    if not profile:
        progress("2/5 characterize (two model passes, then a script checks every quote)")
        profile = characterize(root, manifest, claude, cfg.model("strong"), library=others)
        _save(run_dir / "profile.json", profile)
    plan = _load(run_dir / "test_plan.json")
    if not plan:
        progress("3/5 test outline")
        plan, _ = build_test_plan(profile, manifest, claude, cfg.model("strong"), library=others, out_dir=run_dir,
                                  per_config=cfg.runs_per_case, blocked_domains=cfg.blocked_domains)
    queries = _load(run_dir / "trigger_queries.json") or []
    used_plan = select_cases(plan, max_cases, live)
    n_runs = runs or cfg.runs_per_case

    card = _load(run_dir / "measure" / "cost_card.json")
    if measure_runs and not card:
        est = estimate_spend(used_plan, n_runs, len(queries), cfg.trigger_runs, "analyze", live)
        remaining = (claude.budget.cap or 1e9) - claude.budget.spent
        progress(f"4/5 measure: estimated spend ${est:.2f} (cap ${claude.budget.cap}, spent so far ${claude.budget.spent:.2f})")
        if est > remaining:
            raise SpendEstimateExceeds(
                f"Estimated spend ${est:.2f} exceeds the remaining cap ${remaining:.2f}. The profile and test plan are saved in "
                f"{run_dir}. Lower --runs or --max-cases, or raise spend_cap_usd in config.yaml, then run the same command again to resume.")
        out = run_dir / "measure"
        res = measure(cfg, manifest, profile, used_plan, queries, {"old_skill": root}, library, out, claude, runs=n_runs,
                      progress=progress, live=live)
        card = res["cost_card"]
        if used_plan.get("subset"):
            card["measurement"]["subset"] = used_plan["subset"]
            _save(out / "cost_card.json", card)

    progress("5/5 recommend" + (" and score against the rubric" if rb else ""))
    recs = _load(run_dir / "recommendations.json")
    if not recs:
        recs = recommend(root, manifest, profile, used_plan, claude, cfg.model("strong"), cost_card=card, out_dir=run_dir)
    if rb and not recs.get("ranked_by"):
        agg = _load(run_dir / "rubric_scores.json")
        if not agg:
            judged = _load(run_dir / "rubric_judged.json")
            progress("scoring the judged rubric items (a few model calls, every quote checked by script)")
            agg = rubric_review(root, manifest, intake_data, others, card, rb, claude=claude, model=cfg.model("strong"), judged=judged)
            if judged is None:
                rubric_judge.save({k: v for k, v in agg["_raw"].items() if v["method"] == "model"}, run_dir)
            _save(run_dir / "rubric_raw.json", agg.pop("_raw"))
            rubric_recs.save(agg, run_dir)
        _save(run_dir / "recommendations.analyzer.json", recs)       # kept so scores can be re-applied and recommendations rebuilt
        recs = rubric_recs.build(rb, agg, recs, manifest, intake_data)
        schemas.validate("recommendations", recs)
        _save(run_dir / "recommendations.json", recs)
    revision = _load(run_dir / "revision.json")
    if draft and revision is None:
        revision = draft_revision(root, manifest, profile, recs, claude, cfg.model("strong"), run_dir, counter)
        _save(run_dir / "revision.json", revision)
    _save(run_dir / "used_plan.json", used_plan)
    run = collect_run(run_dir)
    write_report(run_dir, run)
    update_library(cfg, run_dir, run)
    return run


def verify_revision(cfg: Config, run_dir: Path, skill_path: str | Path, skills_dir: Path | None, claude: Claude, *,
                    progress: Callable[[str], None] = print, live_requested: bool = False) -> dict:
    """Run the drafted revision through the same cases as the original and apply the equivalence rule."""
    run = collect_run(run_dir)
    plan = _load(run_dir / "used_plan.json") or run["plan"]
    manifest, profile, revision, card = run["manifest"], run["profile"], run["revision"], run["cost_card"]
    if not (revision and revision.get("applied")):
        raise RuntimeError("this run has no drafted revision to verify")
    if not card:
        raise RuntimeError("the original skill has not been measured yet; run `analyze` without --no-measure first")
    live = False
    if live_requested:
        from .clearance import require
        require(cfg, manifest["skill_name"])
        live = True
    root, _ = open_skill(skill_path)
    rev_root = next((run_dir / "revised").glob("*"))
    library = list_skills(skills_dir) if skills_dir else {}
    name = manifest["skill_name"]
    out = run_dir / "measure"
    n_runs = card["measurement"]["runs_per_config"]
    wraps = wrappers_for(out, name, {"old_skill": root, "with_skill": rev_root}, library)
    targeted = improvement.load(run_dir)
    full_plan = improvement.merge_plans(plan, targeted)
    tnames = improvement.targeted_names(targeted)
    est = estimate_spend(full_plan, n_runs, len(_load(run_dir / "trigger_queries.json") or []), cfg.trigger_runs, "verify", live)
    runnable_names = [c["name"] for c in full_plan["cases"] if runnable(c, live)]
    total_runs_needed = len(runnable_names) * n_runs
    done_runs = sum(1 for c in runnable_names for i in range(1, n_runs + 1) if (out / "with_skill" / c / f"run-{i}" / "run.json").exists())
    if total_runs_needed:
        est = round(est * (1 - done_runs / total_runs_needed) if done_runs < total_runs_needed else 0.3, 2)   # finished runs cost nothing
    remaining = (claude.budget.cap or 1e9) - claude.budget.spent
    progress(f"verify: estimated spend ${est:.2f} (remaining cap ${remaining:.2f})")
    if est > remaining:
        raise SpendEstimateExceeds(f"Estimated spend ${est:.2f} exceeds the remaining cap ${remaining:.2f}. Raise --cap or spend_cap_usd.")
    if tnames:
        t_runnable = [c for c in tnames if runnable(next(x for x in targeted["cases"] if x["name"] == c), live)]
        est_t = round(len(t_runnable) * n_runs * (EST_RUN_USD + EST_GRADE_USD), 2)
        if est_t > remaining - est:
            raise SpendEstimateExceeds(f"The targeted cases for the original need about ${est_t:.2f} more; raise --cap or spend_cap_usd.")
        progress(f"verify: running the original on {len(tnames)} targeted case(s)")
        run_cases(cfg, name, full_plan, wraps, out, claude, configs=("old_skill",), runs=n_runs, only_cases=set(tnames),
                  progress=progress, live=live)
    progress("verify: running the revision on the same cases")
    run_cases(cfg, name, full_plan, wraps, out, claude, configs=("with_skill",), runs=n_runs, progress=progress, live=live)

    queries = _load(run_dir / "trigger_queries.json") or []
    new_desc = build_manifest(rev_root, TokenCounter(exact=False))["description"]
    changed = new_desc != manifest["description"]
    trig_old = card.get("triggering")
    trig_new = None
    if changed and queries and trig_old:
        progress("verify: description changed, so re-running trigger queries on the revision")
        raw = run_triggers(cfg, name, queries, wraps["with_skill"], out, claude, config="with_skill", progress=progress)
        trig_new = trigger_summary(queries, raw)
    applied = revision["applied"]
    doc = verify_with_escalation(cfg, name, plan, profile, wraps, out, claude, n_runs, trig_old, trig_new, changed,
                                 run["recommendations"], applied, progress, verify_dir=run_dir / "verify", live=live, targeted=targeted)
    # Cost of the revision measured the same way as the original.
    records, gradings = collect_results(out, ("old_skill", "with_skill"))
    (records, gradings), _ = improvement.split_results(records, gradings)      # cost is compared on the original cases only
    from .cost import _runtime
    o, n = _runtime(records.get("old_skill", []), gradings.get("old_skill", [])), _runtime(records.get("with_skill", []), gradings.get("with_skill", []))
    if o and n:
        doc["cost_delta"] = {"tokens_pct": round(100 * (n["tokens"]["mean"] - o["tokens"]["mean"]) / o["tokens"]["mean"], 1),
                             "cost_usd_pct": round(100 * (n["cost_usd"]["mean"] - o["cost_usd"]["mean"]) / o["cost_usd"]["mean"], 1),
                             "static_per_use_tokens": revision["checks"]["per_use_tokens"]}
        _save(run_dir / "verify" / "equivalence.json", doc)
    # Rubric step 5: re-score after the changes. Static items are re-read from the revised files.
    if run.get("intake") and run.get("rubric"):
        try:
            rb = rubric_mod.load(cfg.rubric_file)
            others = [{"name": n, "description": build_manifest(p, TokenCounter(exact=False))["description"]}
                      for n, p in library.items() if n != name]
            new_manifest = build_manifest(rev_root, TokenCounter(exact=False), known_skills=list(library))
            agg2 = rubric_review(rev_root, new_manifest, run["intake"], others, {"triggering": trig_new or trig_old}, rb)
            _save(run_dir / "rubric_scores_revised.json", agg2)
        except (rubric_mod.RubricError, OSError) as e:
            progress(f"could not re-score against the rubric: {e}")
    # Write statuses back into the recommendations.
    recs = run["recommendations"]
    status = {s["id"]: s["status"] for s in doc.get("recommendation_status", [])}
    imp_by_rec = {t["rec"]: t for t in (doc.get("improvement") or {}).get("targets", [])}
    for r in recs["recommendations"]:
        if r["id"] in status:
            r["status"] = status[r["id"]]
        if r["id"] in imp_by_rec:
            r["improvement_status"] = imp_by_rec[r["id"]]["status"]
            if r["improvement_status"] == "regression_on_target":
                r["status"] = "failed"
            elif r["improvement_status"] != "improved" and r["status"] == "verified":
                r["status"] = "proposed"          # harmless is not the same as shown to help
    _save(run_dir / "recommendations.json", recs)
    run = collect_run(run_dir)
    write_report(run_dir, run)
    update_library(cfg, run_dir, run)
    return doc


def sweep_run(cfg: Config, run_dir: Path, skill_path: str | Path, skills_dir: Path | None, claude: Claude, *, tiers: list[str] | None = None,
              include_higher: bool = False, runs: int | None = None, progress: Callable[[str], None] = print, live_requested: bool = False) -> dict:
    """Run the ORIGINAL skill on other model tiers over the same cases and compare with the baseline runs."""
    from . import sweep as sw
    run = collect_run(run_dir)
    manifest, card = run["manifest"], run["cost_card"]
    plan = _load(run_dir / "used_plan.json") or run["plan"]
    if not (manifest and plan and card):
        raise RuntimeError("the original skill has not been measured yet; run `analyze` without --no-measure first")
    live = False
    if live_requested:
        from .clearance import require
        require(cfg, manifest["skill_name"])
        live = True
    order = list(cfg.sweep_tiers)
    base_model = cfg.model("executor")
    base = sw.baseline_tier(cfg.tiers, order, base_model) or sw.baseline_tier(cfg.tiers, order, "executor")
    todo = sw.candidate_tiers(order, base, include_higher, tiers)
    unknown = [t for t in todo if t not in order and t not in cfg.tiers]
    if unknown:
        raise RuntimeError(f"unknown tier(s): {', '.join(unknown)}. Configured tiers: {', '.join(order)}")
    if not todo:
        raise RuntimeError(f"nothing to sweep: the baseline {base or base_model} is already the cheapest configured tier. "
                           "Use --include-higher to test dearer ones.")
    n_runs = runs or card["measurement"]["runs_per_config"]
    root, _ = open_skill(skill_path)
    out = run_dir / "measure"
    cases = [c for c in plan["cases"] if runnable(c, live)]
    graded = sum(1 for c in cases if any(a["check"] == "model" for a in c["assertions"]))
    est = round(len(todo) * (len(cases) * n_runs * EST_RUN_USD + graded * n_runs * EST_GRADE_USD), 2)
    remaining = (claude.budget.cap or 1e9) - claude.budget.spent
    progress(f"sweep: tiers {', '.join(todo)} against baseline {base or base_model}; estimated spend ${est:.2f} (remaining cap ${remaining:.2f})")
    if est > remaining:
        raise SpendEstimateExceeds(f"Estimated spend ${est:.2f} exceeds the remaining cap ${remaining:.2f}. Sweep fewer tiers (--tiers), "
                                   "lower --runs, or raise --cap.")
    wraps = wrappers_for(out, manifest["skill_name"], {"old_skill": root}, list_skills(skills_dir) if skills_dir else {})
    models = {}
    for t in todo:
        wraps[sw.config_name(t)] = wraps["old_skill"]
        models[sw.config_name(t)] = cfg.model(t)
    configs = tuple(sw.config_name(t) for t in todo)
    before = claude.budget.spent
    run_cases(cfg, manifest["skill_name"], plan, wraps, out, claude, configs=configs, runs=n_runs, progress=progress, live=live, models=models)

    def assess():
        records, gradings = collect_results(out, ("old_skill", *configs))
        (orec, ogr), _ = improvement.split_results(records, gradings)
        return [sw.evaluate_tier(t, ogr.get("old_skill", []), orec.get("old_skill", []), ogr.get(sw.config_name(t), []),
                                 orec.get(sw.config_name(t), [])) for t in todo]

    results = assess()
    rounds = 0
    while rounds < 2 and any(r["quality"] == "inconclusive" for r in results):
        more = sorted({c for r in results if r["quality"] == "inconclusive" for c in r["needs_more_runs"]})
        if not more or n_runs >= MAX_RUNS:
            break
        rounds += 1
        n_runs = min(MAX_RUNS, n_runs + ESCALATION_STEP)
        pending = tuple(sw.config_name(r["tier"]) for r in results if r["quality"] == "inconclusive")
        progress(f"sweep: inconclusive on {more}; running up to {n_runs} repetitions of those cases")
        spent = claude.budget.spent
        run_cases(cfg, manifest["skill_name"], plan, wraps, out, claude, configs=("old_skill", *pending), runs=n_runs, only_cases=set(more),
                  progress=progress, live=live, models=models)
        results = assess()
        if claude.budget.spent == spent or (claude.budget.cap is not None and claude.budget.spent >= claude.budget.cap):
            break
    doc = sw.build_sweep(base, base_model, todo, results, order, n_runs, round(claude.budget.spent - before, 4))
    _save(run_dir / "sweep.json", doc)
    # The recommendation goes into the base list the rubric rebuild starts from, so a later `score` keeps it.
    rec = sw.recommendation(doc)
    for fname in ("recommendations.analyzer.json", "recommendations.json"):
        p = run_dir / fname
        d = _load(p)
        if not d:
            continue
        d["recommendations"] = [r for r in d["recommendations"] if r.get("rule") != "model_tier_sweep"]
        if rec:
            d["recommendations"].append({**rec, "id": f"REC-{len(d['recommendations']) + 1:03d}"})
        _save(p, d)
    rescored = False
    if run["intake"] and run["rubric"] and _load(run_dir / "recommendations.analyzer.json"):
        try:
            rescore(cfg, run_dir, skill_path, skills_dir, progress=lambda *_: None)
            rescored = True
        except (RuntimeError, rubric_mod.RubricError, OSError) as e:
            progress(f"sweep recorded; the rubric was not re-scored automatically ({e})")
    doc["rubric_rescored"] = rescored
    write_report(run_dir, collect_run(run_dir))
    return doc
