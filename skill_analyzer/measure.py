"""Step 4: run the test plan against the original skill and against no skill, then build the cost card.

The same module runs the revised skill later (config `with_skill`) so that original and revision are
measured by identical code, interleaved with the same cases, and graded the same way.
"""
from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable

from . import fixtures as fixtures_mod
from . import schemas
from .config import Config
from .cost import build_benchmark, build_cost_card, trigger_summary
from .grade import grade_run
from .llm import BudgetExceeded, Claude
from .runner import RunSpec, build_wrapper, run_one

CASE_CONFIGS = ("without_skill", "old_skill")


def wrappers_for(out_dir: Path, skill_name: str, skill_dirs: dict[str, Path], library: dict[str, Path]) -> dict[str, Path]:
    """One wrapper per configuration. `skill_dirs` maps config -> folder of the skill version to test (or absent)."""
    others = {n: p for n, p in library.items() if n != skill_name}
    wraps = {}
    for config in ("without_skill", "old_skill", "with_skill"):
        if config == "without_skill":
            skills = dict(others)
        elif config in skill_dirs:
            skills = {**others, skill_name: skill_dirs[config]}
        else:
            continue
        wraps[config] = build_wrapper(out_dir / "wrappers" / config, skills)
    return wraps


def runnable(case: dict, live: bool = False) -> bool:
    """A case runs when it needs no human-supplied fixture and, if it uses connectors, has a recorded stand-in
    (or the skill is cleared for live connectors)."""
    if case.get("needs_fixture"):
        return False
    if case.get("fixture_files") and not all(Path(f["path"]).is_file() for f in case["fixture_files"]):
        return False
    if case.get("uses_connectors") and not case.get("standins") and not live:
        return False
    return True


def held_for_standin(plan: dict, live: bool = False) -> list[str]:
    return [c["name"] for c in plan["cases"] if c.get("uses_connectors") and not c.get("standins") and not live
            and not c.get("needs_fixture")]


def _jobs(plan: dict, configs: tuple[str, ...], runs: int, only_cases: set[str] | None, live: bool = False) -> list[tuple[dict, str, int]]:
    cases = [c for c in plan["cases"] if runnable(c, live) and (not only_cases or c["name"] in only_cases)]
    # Interleave: for each repetition go through every case and configuration, so drift in the
    # service or in connector data hits the original and the revision alike.
    return [(c, cfg, i) for i in range(1, runs + 1) for c in cases for cfg in configs]


def run_cases(cfg: Config, skill_name: str, plan: dict, wraps: dict[str, Path], out_dir: Path, claude: Claude,
              configs: tuple[str, ...] = CASE_CONFIGS, runs: int | None = None, only_cases: set[str] | None = None,
              progress: Callable[[str], None] = lambda m: None, live: bool = False,
              models: dict[str, str] | None = None) -> tuple[dict, dict]:
    """Run and grade every (case, configuration, repetition). Returns (records, gradings) by configuration."""
    runs = runs or plan["runs"]["per_config"]
    jobs = _jobs(plan, configs, runs, only_cases, live)
    records: dict[str, list] = {c: [] for c in configs}
    gradings: dict[str, list] = {c: [] for c in configs}
    lock, stop = threading.Lock(), threading.Event()
    grader_model = cfg.model("strong")
    done = [0]

    def work(job):
        case, config, i = job
        if stop.is_set():
            return
        run_dir = out_dir / config / case["name"] / f"run-{i}"
        spec = RunSpec(skill_name, config, "case", case["name"], i, case["prompt"], wraps[config], run_dir,
                       list(case.get("input_files", [])) + fixtures_mod.as_input_files(case), bool(case.get("uses_connectors")),
                       standins=list(case.get("standins") or []), live=live and bool(case.get("uses_connectors")))
        try:
            rec = run_one(cfg, spec, claude.budget, model=(models or {}).get(config))
            gr = grade_run(run_dir, case, rec, claude, grader_model)
        except BudgetExceeded as e:
            stop.set()
            progress(str(e))
            return
        with lock:
            records[config].append(rec)
            gradings[config].append(gr)
            done[0] += 1
            progress(f"[{done[0]}/{len(jobs)}] {config} {case['name']} run {i}: {rec['status']}, "
                     f"{gr['passed']}/{gr['total']} passed, ${rec['cost_usd']:.3f}")

    with ThreadPoolExecutor(max_workers=cfg.max_workers) as ex:
        list(ex.map(work, jobs))
    return records, gradings


def run_triggers(cfg: Config, skill_name: str, queries: list[dict], wrap: Path, out_dir: Path, claude: Claude,
                 config: str = "old_skill", runs: int | None = None, limit: int | None = None,
                 progress: Callable[[str], None] = lambda m: None) -> dict[str, list[bool]]:
    """Run each query with only a turn or two allowed and record whether the skill under test fired."""
    runs = runs or cfg.trigger_runs
    qs = queries[:limit] if limit else queries
    result: dict[str, list[bool]] = {q["query"]: [] for q in qs}
    lock, stop = threading.Lock(), threading.Event()

    def work(job):
        n, q, i = job
        if stop.is_set():
            return
        spec = RunSpec(skill_name, config, "trigger", f"q{n}", i, q["query"], wrap,
                       out_dir / "triggers" / config / f"q{n}" / f"run-{i}", max_turns=1)
        try:
            rec = run_one(cfg, spec, claude.budget)
        except BudgetExceeded as e:
            stop.set()
            progress(str(e))
            return
        with lock:
            result[q["query"]].append(bool(rec["skill_triggered"]))

    jobs = [(n, q, i) for i in range(1, runs + 1) for n, q in enumerate(qs, 1)]
    with ThreadPoolExecutor(max_workers=cfg.max_workers) as ex:
        list(ex.map(work, jobs))
    return {k: v for k, v in result.items() if v}


def collect_results(out_dir: Path, configs: tuple[str, ...] = ("without_skill", "old_skill", "with_skill")) -> tuple[dict, dict]:
    """Read every finished and graded run under out_dir, so escalation rounds and resumed runs aggregate together."""
    records: dict[str, list] = {}
    gradings: dict[str, list] = {}
    for c in configs:
        rs, gs = [], []
        for run_json in sorted((out_dir / c).glob("*/run-*/run.json")) if (out_dir / c).exists() else []:
            g = run_json.with_name("grading.json")
            if g.exists():
                rs.append(json.loads(run_json.read_text(encoding="utf-8")))
                gs.append(json.loads(g.read_text(encoding="utf-8")))
        if rs:
            records[c], gradings[c] = rs, gs
    return records, gradings


def measure(cfg: Config, manifest: dict, profile: dict, plan: dict, queries: list[dict], skill_dirs: dict[str, Path],
            library: dict[str, Path], out_dir: Path, claude: Claude, runs: int | None = None,
            only_cases: set[str] | None = None, trigger_limit: int | None = None, do_triggers: bool = True,
            progress: Callable[[str], None] = print, live: bool = False) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    name = manifest["skill_name"]
    wraps = wrappers_for(out_dir, name, skill_dirs, library)
    records, gradings = run_cases(cfg, name, plan, wraps, out_dir, claude, runs=runs, only_cases=only_cases, progress=progress, live=live)
    trig = None
    if do_triggers and "old_skill" in wraps and queries:
        raw = run_triggers(cfg, name, queries, wraps["old_skill"], out_dir, claude, limit=trigger_limit, progress=progress)
        trig = trigger_summary(queries, raw)
    card = build_cost_card(
        manifest, profile, records, gradings, trig,
        {"runs_per_config": runs or plan["runs"]["per_config"], "cases": len(plan["cases"]) if not only_cases else len(only_cases),
         "executor_model": cfg.model("executor"), "grader_model": cfg.model("strong"),
         "spend_usd": round(claude.budget.spent, 4)})
    schemas.validate("cost_card", card)
    bench = build_benchmark(name, records, gradings)
    (out_dir / "cost_card.json").write_text(json.dumps(card, indent=1), encoding="utf-8")
    (out_dir / "benchmark.json").write_text(json.dumps(bench, indent=1), encoding="utf-8")
    return {"cost_card": card, "benchmark": bench, "records": records, "gradings": gradings}
