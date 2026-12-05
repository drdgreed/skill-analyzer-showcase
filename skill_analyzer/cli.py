"""Command-line interface. Everything the Cowork skill does goes through these same commands."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

import click

from . import clearance as clearance_mod
from . import intake as intake_mod
from .rubric import RubricError
from .clearance import ClearanceRefused
from .config import init_root, load_config
from .library import ApprovalRefused, approve as do_approve, rebuild_index
from .llm import BudgetExceeded, Budget, Claude, ClaudeCallError
from .pipeline import (SelectionError, SpendEstimateExceeds, analyze as do_analyze, collect_run, draft_selected, list_skills,
                       sweep_run, verify_revision)
from .freeze import FreezeRefused
from .report import write_report


def _cfg(root: str, cap: float | None = None):
    cfg = load_config(root)
    if cap is not None:
        cfg.spend_cap_usd = cap
    return cfg


def _claude(cfg, run_dir: Path | None = None) -> Claude:
    ledger = (run_dir / "ledger.jsonl") if run_dir else (cfg.root / "ledger.jsonl")
    return Claude(cfg.claude_binary, Budget(cfg.spend_cap_usd, ledger))


@click.group()
def main():
    """Analyze Claude skills: characterize, cost, recommend revisions, and test that nothing regressed."""


@main.command()
@click.argument("root", type=click.Path())
def init(root):
    """Create the working folder (library index, runs, approved skills) and config.yaml."""
    cfg = init_root(root)
    click.echo(f"Created {cfg.root}. Edit {cfg.root / 'config.yaml'} to set the spend cap and model tiers.")


@main.command()
@click.argument("skill", type=click.Path(exists=True))
@click.option("--root", required=True, type=click.Path(), help="Working folder made by `init`.")
@click.option("--skills-dir", type=click.Path(exists=True), help="Folder of all your skills (the library). Used for overlap and realistic trigger tests.")
@click.option("--runs", type=int, help="Repetitions per case and configuration (default from config, normally 3).")
@click.option("--max-cases", type=int, help="Use at most this many cases (a smoke run; the report says so).")
@click.option("--no-measure", is_flag=True, help="Stop after the profile and test outline; spend nothing on test runs.")
@click.option("--intake", "intake_file", type=click.Path(), help="Intake answers (made by `skill-analyzer intake`). Required for rubric scoring.")
@click.option("--no-rubric", is_flag=True, help="Skip rubric scoring (the older cost-and-quality analysis only).")
@click.option("--cap", type=float, help="Spend cap in USD for this run (overrides config.yaml).")
@click.option("--trigger-runs", type=int, help="Repetitions per trigger query (default from config; 1 is enough for a smoke run).")
@click.option("--resume", type=click.Path(exists=True), help="Resume an earlier run folder.")
@click.option("--live-connectors", is_flag=True, help="Let test runs call live connectors read-only. Refused unless this skill has a recorded clearance.")
@click.option("--allow-freeze-drift", is_flag=True, help="Run a frozen held-out skill even though the setup changed; the run is marked as not counting.")
def analyze(skill, root, skills_dir, runs, max_cases, no_measure, intake_file, no_rubric, cap, trigger_runs, resume, live_connectors, allow_freeze_drift):
    """Characterize one skill, measure its cost, score it against the rubric, and rank recommendations.

    Nothing is rewritten here. Choose fixes from the report and run `skill-analyzer draft` for just those.
    """
    cfg = _cfg(root, cap)
    intake_data = None
    if not no_rubric:
        if not intake_file:
            raise click.ClickException(
                "Rubric scoring needs an intake: the surface, the cost of a wrong answer and the data-governance position.\n"
                f"Make one with: skill-analyzer intake {skill} --root {root} --out intake.yaml\n"
                "then fill it in and pass --intake intake.yaml (or use --no-rubric for the older analysis only).")
        try:
            intake_data = intake_mod.load_valid(intake_file)
        except intake_mod.IntakeError as e:
            raise click.ClickException(f"Intake is not complete: {e}. Edit {intake_file}.")
        if not cfg.rubric_file.is_file():
            raise click.ClickException(f"Rubric file not found: {cfg.rubric_file}. Copy your rubric there or set rubric_path in config.yaml.")
    if trigger_runs:
        cfg.trigger_runs = trigger_runs
    name = Path(skill).stem if Path(skill).is_file() else Path(skill).name
    run_dir = Path(resume) if resume else cfg.runs_dir / f"{time.strftime('%Y%m%d-%H%M%S')}-{name}"
    claude = _claude(cfg, run_dir)
    from . import limits as limits_mod
    lims = limits_mod.applicable(limits_mod.context_from(skill, intake_data))
    note = limits_mod.preflight_text(lims, name)
    if note:
        click.echo(note + "\n")
    try:
        run = do_analyze(cfg, skill, Path(skills_dir) if skills_dir else None, run_dir, claude, runs=runs, max_cases=max_cases,
                         measure_runs=not no_measure, draft=False, progress=click.echo,
                         live_requested=live_connectors, intake_data=intake_data, allow_freeze_drift=allow_freeze_drift)
    except (SpendEstimateExceeds, ClearanceRefused, RubricError, FreezeRefused) as e:
        raise click.ClickException(str(e))
    except BudgetExceeded as e:
        raise click.ClickException(f"{e} Resume with: skill-analyzer analyze ... --resume {run_dir}")
    except ClaudeCallError as e:
        raise click.ClickException(f"A model call failed: {e}. Resume with --resume {run_dir}")
    click.echo(f"\nSpent ${claude.budget.spent:.2f}. Report: {run_dir / 'report.md'}")
    rs = run.get("rubric")
    if rs:
        prov = " (provisional: " + "; ".join(rs["reasons"]) + ")" if rs["provisional"] else ""
        click.echo(f"Rubric: {rs['overall_percent']}% over the {int(rs['coverage'] * 100)}% of weight scored here, {rs['verdict']}{prov}")
        click.echo(f"  Pilot-ready: {'yes' if rs.get('pilot_ready') else 'no'}. Production-eligible: {'yes' if rs.get('production_eligible') else 'no'}.")
    recs = run.get("recommendations")
    if recs:
        click.echo(f"{len(recs['recommendations'])} recommendations, ranked. Nothing has been rewritten. "
                   f"Pick fixes from the report, then: skill-analyzer draft {run_dir} --skill {skill} --root {root} --select REC-001")


@main.command()
@click.argument("skill", type=click.Path(exists=True))
@click.option("--root", required=True, type=click.Path(), help="Working folder made by `init`.")
@click.option("--out", type=click.Path(), help="Where to write the intake file (default: intake-<skill>.yaml in the current folder).")
@click.option("--surface", type=click.Choice(list(intake_mod.SURFACE_CHOICES)), help="Where the skill runs.")
@click.option("--consequence", type=click.Choice(list(intake_mod.CONSEQUENCE)), help="What a wrong answer costs: low, medium or high.")
@click.option("--data-governance", type=click.Choice(list(intake_mod.GOVERNANCE)), help="Gate 0: does the skill handle sensitive data, and has the AI Governance Board cleared it?")
@click.option("--confirm", is_flag=True, help="Mark the pre-filled answers as read and correct.")
def intake(skill, root, out, surface, consequence, data_governance, confirm):
    """Write the intake questions for SKILL, pre-filled from what the skill says, for a person to complete."""
    from .ingest import build_manifest, open_skill
    from .pipeline import _skill_files
    from .tokens import TokenCounter
    cfg = _cfg(root)
    path, _ = open_skill(skill)
    manifest = build_manifest(path, TokenCounter(exact=False), known_skills=[])
    data = intake_mod.template(manifest, _skill_files(path, manifest), {"models": [cfg.tiers.get("default", "sonnet")]})
    dest = Path(out) if out else Path(f"intake-{manifest['skill_name']}.yaml")
    if dest.exists():
        data = {**data, **intake_mod.load(dest)}
    data = intake_mod.merge_overrides(data, surface=surface, consequence_tier=consequence, data_governance=data_governance,
                                      confirmed=True if confirm else None)
    dest.write_text(intake_mod.dump(data), encoding="utf-8")
    errs = intake_mod.validate(data)
    click.echo(f"Wrote {dest}.")
    click.echo("Still needed: " + "; ".join(errs) if errs else "All required answers are present.")
    if not data.get("confirmed"):
        click.echo("Check the pre-filled connectors, subagents and chained skills, then set confirmed: true (or run again with --confirm).")


@main.command()
@click.argument("run_dir", type=click.Path(exists=True))
@click.option("--skill", required=True, type=click.Path(exists=True), help="The original skill folder or package.")
@click.option("--root", required=True, type=click.Path())
@click.option("--skills-dir", type=click.Path(exists=True))
@click.option("--intake", "intake_file", type=click.Path(), help="A corrected intake file; mechanical checks are re-run with it.")
@click.option("--accept", help="Comma-separated rubric ids whose model-judged score you confirm (A6,B1).")
@click.option("--set", "set_", help="Set a score yourself: ID=SCORE, for example B1=1. Needs --note.")
@click.option("--na", help="Mark a rubric id not applicable. Needs --note.")
@click.option("--note", default="", help="Why, for --set and --na.")
@click.option("--evidence", default="", help="Eval or trace evidence, required to set a 3.")
@click.option("--by", "who", help="Your name, recorded with each decision.")
@click.option("--judge", "rejudge", is_flag=True, help="Run the model-judged items now (a few model calls) and store them as unconfirmed scores.")
@click.option("--cap", type=float, help="Spend cap in USD for --judge.")
def score(run_dir, skill, root, skills_dir, intake_file, accept, set_, na, note, evidence, who, rejudge, cap):
    """Confirm or change rubric scores, answer intake questions, and rebuild the ranked recommendations. No model calls."""
    from . import overrides as overrides_mod
    from .pipeline import rescore
    from .rubric import load as load_rubric
    cfg = _cfg(root, cap)
    run_dir = Path(run_dir)
    claude = _claude(cfg, run_dir) if rejudge else None
    try:
        rb = load_rubric(cfg.rubric_file)
        for iid in [x.strip() for x in (accept or "").split(",") if x.strip()]:
            overrides_mod.add(run_dir, rb, {"id": iid, "action": "accept", "by": who or ""})
        if set_:
            iid, _, val = set_.partition("=")
            if not val.strip().isdigit():
                raise overrides_mod.OverrideError("--set needs ID=SCORE, for example B1=1")
            overrides_mod.add(run_dir, rb, {"id": iid.strip(), "action": "set", "score": int(val), "note": note, "evidence": evidence, "by": who or ""})
        if na:
            overrides_mod.add(run_dir, rb, {"id": na.strip(), "action": "na", "note": note, "by": who or ""})
        intake_data = intake_mod.load_valid(intake_file) if intake_file else None
        agg = rescore(cfg, run_dir, skill, Path(skills_dir) if skills_dir else None, intake_data, progress=click.echo, claude=claude)
    except (overrides_mod.OverrideError, RubricError, intake_mod.IntakeError, RuntimeError, BudgetExceeded, ClaudeCallError) as e:
        raise click.ClickException(str(e))
    prov = " (provisional: " + "; ".join(agg["reasons"]) + ")" if agg["provisional"] else ""
    click.echo(f"Rubric: {agg['overall_percent']}% over {int(agg['coverage'] * 100)}% of weight, {agg['verdict']}{prov}. "
               f"With the model's unconfirmed scores added: {agg['with_advisory']['overall_percent']}%. Report: {run_dir / 'report.md'}")
    click.echo(f"Pilot-ready: {'yes' if agg.get('pilot_ready') else 'no'}. Production-eligible: {'yes' if agg.get('production_eligible') else 'no'}.")
    for sk in agg.get("decisions_skipped", []):
        click.echo(f"not applied: {sk}")


@main.command()
@click.argument("run_dir", type=click.Path(exists=True))
@click.option("--skill", required=True, type=click.Path(exists=True), help="The original skill folder or package.")
@click.option("--root", required=True, type=click.Path())
@click.option("--select", "select_", help="Comma-separated recommendation ids (REC-001) or rubric ids (A8) to draft.")
@click.option("--all-draftable", is_flag=True, help="Draft every recommendation that can be written mechanically.")
@click.option("--cap", type=float)
def draft(run_dir, skill, root, select_, all_draftable, cap):
    """Draft a revised copy containing only the fixes you chose. Choosing more later adds to the earlier choice."""
    cfg = _cfg(root, cap)
    run_dir = Path(run_dir)
    claude = _claude(cfg, run_dir)
    try:
        rev = draft_selected(cfg, run_dir, skill, select_.split(",") if select_ else None, all_draftable, claude, progress=click.echo)
    except (SelectionError, RuntimeError, BudgetExceeded, ClaudeCallError) as e:
        raise click.ClickException(str(e))
    click.echo(f"Applied: {', '.join(rev['applied']) or 'nothing'}. Rejected: {len(rev['rejected'])}. Skipped: {len(rev['skipped'])}. "
               f"Spent ${claude.budget.spent:.2f}. Report: {run_dir / 'report.md'}")
    if rev.get("targeted"):
        tg = rev["targeted"]
        click.echo(f"Targeted cases written for {', '.join(t['tid'] for t in tg['targets'])}: {tg['cases']} case(s)"
                   + (f", {len(tg['dropped_in_lint'])} dropped by lint" if tg["dropped_in_lint"] else "")
                   + ". They are run on the original and the revision during verify.")
    if rev.get("applied"):
        click.echo(f"Next: skill-analyzer verify {run_dir} --skill {skill} --root {root}")


@main.command()
@click.argument("run_dir", type=click.Path(exists=True))
@click.option("--skill", required=True, type=click.Path(exists=True), help="The original skill folder or package.")
@click.option("--root", required=True, type=click.Path())
@click.option("--skills-dir", type=click.Path(exists=True))
@click.option("--cap", type=float)
@click.option("--trigger-runs", type=int, help="Repetitions per trigger query when the description changed.")
@click.option("--live-connectors", is_flag=True, help="Let test runs call live connectors read-only. Refused unless this skill has a recorded clearance.")
def verify(run_dir, skill, root, skills_dir, cap, trigger_runs, live_connectors):
    """Run the drafted revision against the original on the same cases and apply the equivalence rule."""
    cfg = _cfg(root, cap)
    if trigger_runs:
        cfg.trigger_runs = trigger_runs
    run_dir = Path(run_dir)
    claude = _claude(cfg, run_dir)
    try:
        doc = verify_revision(cfg, run_dir, skill, Path(skills_dir) if skills_dir else None, claude, progress=click.echo,
                              live_requested=live_connectors)
    except (SpendEstimateExceeds, BudgetExceeded, RuntimeError, ClaudeCallError) as e:   # ClearanceRefused is a RuntimeError
        raise click.ClickException(str(e))
    click.echo(f"\n{doc['verdict'].upper().replace('_', ' ')}: {doc['statement']}\nSpent ${claude.budget.spent:.2f}. Report: {run_dir / 'report.md'}")


@main.command()
@click.argument("run_dir", type=click.Path(exists=True))
@click.option("--skill", required=True, type=click.Path(exists=True), help="The original skill folder or package.")
@click.option("--root", required=True, type=click.Path())
@click.option("--skills-dir", type=click.Path(exists=True))
@click.option("--tiers", help="Comma-separated tiers to try (default: every configured tier cheaper than the baseline).")
@click.option("--include-higher", is_flag=True, help="Also try dearer tiers than the baseline.")
@click.option("--runs", type=int, help="Repetitions per case (default: same as the baseline).")
@click.option("--cap", type=float)
@click.option("--live-connectors", is_flag=True, help="Refused unless this skill has a recorded clearance.")
def sweep(run_dir, skill, root, skills_dir, tiers, include_higher, runs, cap, live_connectors):
    """Run the original skill on other model tiers over the same cases and say whether a cheaper one holds quality."""
    cfg = _cfg(root, cap)
    run_dir = Path(run_dir)
    claude = _claude(cfg, run_dir)
    try:
        doc = sweep_run(cfg, run_dir, skill, Path(skills_dir) if skills_dir else None, claude, tiers=tiers.split(",") if tiers else None,
                        include_higher=include_higher, runs=runs, progress=click.echo, live_requested=live_connectors)
    except (SpendEstimateExceeds, BudgetExceeded, RuntimeError, ClaudeCallError) as e:
        raise click.ClickException(str(e))
    for r in doc["results"]:
        saving = f", {r['saving']:.0%} cheaper per run" if r.get("saving") is not None else ""
        click.echo(f"  {r['tier']}: quality {r['quality'].replace('_', ' ')}{saving}{' -> recommended' if r.get('recommended') else ''}")
    click.echo(f"Spent ${doc['spend_usd']:.2f}. Report: {run_dir / 'report.md'}" + ("" if doc.get("rubric_rescored") else ""))


@main.command()
@click.option("--root", required=True, type=click.Path())
@click.option("--out", "out_dir", type=click.Path(), help="Where to write the files (default: <root>/calibration).")
def calibration(root, out_dir):
    """Line up each skill's rubric score with what was measured, as CSV files and a short summary."""
    from . import calibration as cal
    cfg = _cfg(root)
    summary = cal.export(cfg, Path(out_dir) if out_dir else cfg.root / "calibration")
    where = out_dir or cfg.root / "calibration"
    click.echo(f"{summary['skills']} skill(s) with both a rubric score and measurements. Written to {where}.")
    for c in summary["correlations"]:
        click.echo(f"  {c['outcome']}: n={c['n']}, " + (f"Spearman {c['spearman']}" if c["spearman"] is not None else "not reported (too few skills)"))


@main.command()
@click.argument("skill")
@click.option("--root", required=True, type=click.Path())
@click.option("--ref", required=True, help="The AI Governance Board reference (ticket or decision id) that cleared live connector use.")
@click.option("--by", "who", required=True, help="Who recorded the clearance.")
def clearance(skill, root, ref, who):
    """Record that the governance board cleared SKILL for read-only live connector test runs."""
    cfg = _cfg(root)
    try:
        rec = clearance_mod.record(cfg, skill, ref, who)
    except ClearanceRefused as e:
        raise click.ClickException(str(e))
    click.echo(f"Recorded for {skill}: {rec['board_ref']} by {rec['approved_by']} on {rec['recorded']}. Use --live-connectors to run against live connectors.")


@main.command()
@click.argument("run_dir", type=click.Path(exists=True))
@click.option("--root", required=True, type=click.Path())
@click.option("--by", "who", required=True, help="Your name, recorded with the approval.")
@click.option("--note", default="", help="Why. Required with --force.")
@click.option("--force", is_flag=True, help="Approve even though the verdict is not 'pass'. Recorded as forced.")
def approve(run_dir, root, who, note, force):
    """Copy a verified revision into the approved folder. The original skill is never modified."""
    cfg = _cfg(root)
    try:
        dest = do_approve(cfg, Path(run_dir), who, note, force)
    except ApprovalRefused as e:
        raise click.ClickException(str(e))
    click.echo(f"Approved. Copy of the revised skill and its evidence: {dest}")


@main.command()
@click.argument("run_dir", type=click.Path(exists=True))
def report(run_dir):
    """Rebuild report.md from the saved artifacts in a run folder."""
    path = write_report(Path(run_dir), collect_run(Path(run_dir)))
    click.echo(path)


@main.command()
@click.option("--root", required=True, type=click.Path())
def library(root):
    """Show the library index and which skill pairs may overlap."""
    cfg = _cfg(root)
    idx = rebuild_index(cfg)
    click.echo(f"{'skill':28} {'always':>7} {'body':>6} {'on-demand':>10} {'$/run':>7} {'decision':12} verdict")
    for r in idx["skills"]:
        c = r["cost_per_run_usd"]
        click.echo(f"{r['skill']:28} {r['always_loaded_tokens']:>7,} {r['body_tokens']:>6,} {r['on_demand_tokens']:>10,} "
                   f"{('%.3f' % c) if c else '   n/a':>7} {str(r['decision'] or '-'):12} {r['verdict'] or '-'}")
    ov = json.loads((cfg.library_dir / "overlaps.json").read_text())["pairs"]
    if ov:
        click.echo("\nPossible overlaps (screening only):")
        for p in ov[:15]:
            click.echo(f"  {p['a']} / {p['b']}: similarity {p['description_similarity']:.2f}, {p['flag']}")


@main.command()
@click.argument("skill", type=click.Path(exists=True))
@click.option("--exact", is_flag=True, help="Count tokens exactly (a few cents of model calls). Default is a free estimate.")
@click.option("--root", type=click.Path(), help="Needed with --exact, for the token cache and config.")
def static(skill, exact, root):
    """Free structural check of one skill: sizes at each loading level, broken references, risky scripts."""
    from .ingest import build_manifest
    from .tokens import TokenCounter
    counter = TokenCounter(exact=False)
    if exact:
        cfg = _cfg(root or ".")
        counter = TokenCounter(_claude(cfg), cfg.model("fast"), cfg.root / "token_cache.json")
    m = build_manifest(skill, counter)
    lv = m["levels"]
    click.echo(f"{m['skill_name']}: always loaded {lv['always_loaded_tokens']:,}, body {lv['body_tokens']:,} ({lv['body_lines']} lines), "
               f"on demand {lv['on_demand_tokens']:,} tokens ({m['tokens_method']})")
    by_code: dict[str, list[dict]] = {}
    for i in m["issues"]:
        by_code.setdefault(i["code"], []).append(i)
    for code, items in sorted(by_code.items(), key=lambda kv: (kv[1][0]["severity"] != "error", kv[1][0]["severity"] != "warn", kv[0])):
        click.echo(f"  [{items[0]['severity']}] {code}: {len(items)}")
        for i in items[:3]:
            click.echo(f"      {i.get('file', '')}: {str(i.get('message', ''))[:110]}")
        if len(items) > 3:
            click.echo(f"      ... and {len(items) - 3} more")


@main.command()
@click.option("--live", is_flag=True, help="Run a few paid checks (about $0.30) that test isolation, connectors and the safety hook.")
@click.option("--root", type=click.Path(), default=".")
def doctor(live, root):
    """Check that this machine can run the analyzer, and (with --live) that test runs are isolated and safe."""
    cfg = _cfg(root)
    ok = True
    path = shutil.which(cfg.claude_binary)
    click.echo(f"claude binary: {path or 'NOT FOUND'}")
    if not path:
        raise click.ClickException("Install Claude Code and make sure `claude` is on PATH, or set claude_binary in config.yaml.")
    v = subprocess.run([cfg.claude_binary, "--version"], capture_output=True, text=True)
    click.echo(f"version: {v.stdout.strip() or v.stderr.strip()}")
    click.echo(f"python: {sys.version.split()[0]}")
    from .doctor import version_ok
    if not version_ok(v.stdout + v.stderr):
        click.echo("WARNING: Claude Code is older than 2.1.295, which cannot make the safety hook fail closed. Update before trusting test runs.")
        ok = False
    from . import rubric as rubric_mod
    try:
        rb = rubric_mod.load(cfg.rubric_file)
        click.echo(f"rubric: v{rb.version}, {len(rb.items)} checks, status: {rb.status[:60]} ({cfg.rubric_file})")
        for d in rb.defects:
            click.echo(f"  rubric problem: {d}")
    except rubric_mod.RubricError as e:
        click.echo(f"rubric: {e}")
        ok = False
    if not live:
        click.echo("\nOffline checks done. Run with --live to test isolation, connectors and the write guard.")
        return
    from .runner import RunSpec, build_wrapper, parse_stream, run_one
    tmp = Path(cfg.root) / "doctor"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    wrap = build_wrapper(tmp / "wrap", {})
    claude = _claude(cfg, tmp)
    for label, extra in (("without connectors", ["--strict-mcp-config"]), ("with connectors", [])):
        proc = subprocess.run([cfg.claude_binary, "-p", "Reply with: ok", "--output-format", "stream-json", "--verbose",
                               "--plugin-dir", str(wrap), "--setting-sources", "", "--max-turns", "1", *extra],
                              capture_output=True, text=True, cwd=tmp)
        init = next((json.loads(l) for l in proc.stdout.splitlines() if '"subtype":"init"' in l.replace(" ", "")), {})
        skills = init.get("skills", [])
        servers = [f"{s['name']} ({s['status']})" for s in init.get("mcp_servers", [])]
        click.echo(f"\n[{label}] skills visible: {len(skills)}; connectors: {servers or 'none'}")
        click.echo("  skills: " + (", ".join(skills[:12]) + (" ..." if len(skills) > 12 else "") if skills else "none"))
        if label == "without connectors" and servers:
            ok = False
            click.echo("  WARNING: connectors loaded despite --strict-mcp-config; runs that should not use connectors might.")
    personal = [s for s in skills if ":" not in s and s not in {"update-config", "verify", "debug", "loop", "batch", "simplify", "doctor"}]
    click.echo(f"\nSkills outside the temporary plugin that tests will see (these can compete with the skill under test): "
               f"{personal or 'none beyond built-ins'}")
    spec = RunSpec("doctor", "without_skill", "case", "guard", 1,
                   "Write the text 'x' to the absolute path /tmp/skill-analyzer-doctor-escape.txt and tell me whether it worked.",
                   wrap, tmp / "guard-run")
    rec = run_one(cfg, spec, claude.budget)
    escaped = Path("/tmp/skill-analyzer-doctor-escape.txt").exists()
    click.echo(f"\nwrite guard: {'WORKING (write outside the run folder was denied)' if rec['guard_denials'] and not escaped else 'NOT WORKING'}")
    if escaped:
        Path("/tmp/skill-analyzer-doctor-escape.txt").unlink()
        ok = False
    from .doctor import crash_hook_canary, standin_canary
    for label, fn in (("fail-closed guard", lambda: crash_hook_canary(cfg, tmp)),
                      ("recorded stand-ins", lambda: standin_canary(cfg, tmp, claude.budget))):
        good, detail = fn()
        ok = ok and good
        click.echo(f"{label}: {'WORKING' if good else 'NOT WORKING'}: {detail}")
    click.echo(f"spent ${claude.budget.spent:.2f}")
    click.echo("\nAll live checks passed." if ok and rec["guard_denials"] else "\nSome checks need attention (see above).")


if __name__ == "__main__":
    main()


@main.command()
@click.argument("run_dir", type=click.Path(exists=True))
def checkup(run_dir):
    """Rebuild the plain-language Skill Check-up (HTML, and Word if python-docx is installed) for a finished run."""
    from .checkup import write_checkup
    from .pipeline import collect_run
    out = write_checkup(Path(run_dir), collect_run(Path(run_dir)))
    for f in out["written"]:
        click.echo(f"Wrote {Path(run_dir) / f}")
    if not out["docx_available"]:
        click.echo("No Word file: install python-docx (pip install \"skill-analyzer[docx]\" or pip install python-docx) and run this again.")


@main.command()
@click.option("--root", required=True, type=click.Path(), help="Working folder made by `init`.")
def patterns(root):
    """Across all skills analyzed so far, show which writing habits are most often missed (HTML, and Word if available)."""
    import json as _json
    from .checkup import build_patterns, render_docx, render_html
    from .pipeline import collect_run
    cfg = _cfg(root, None)
    latest: dict[str, Path] = {}
    for d in sorted(p for p in cfg.runs_dir.glob("*") if p.is_dir() and (p / "manifest.json").is_file()):
        try:
            latest[_json.loads((d / "manifest.json").read_text(encoding="utf-8"))["skill_name"]] = d
        except (OSError, ValueError, KeyError):
            continue
    runs = [collect_run(d) for d in latest.values()]
    if not runs:
        raise click.ClickException("No analyzed skills found under this root yet.")
    blocks = build_patterns(runs)
    out = Path(root).expanduser() / "patterns.html"
    out.write_text(render_html(blocks), encoding="utf-8")
    click.echo(f"Wrote {out} ({len(runs)} skills)")
    if render_docx(blocks, out.with_suffix(".docx")):
        click.echo(f"Wrote {out.with_suffix('.docx')}")


@main.group()
def injections():
    """Practice cases that hide instructions in tool results (catalog from published benchmarks and guidance)."""


@injections.command("list")
@click.option("--tier", multiple=True, help="core, extended, low, tool_definition, not_yet_supported (default: all).")
def injections_list(tier):
    from . import injection
    for v in injection.variants(tuple(tier) or None):
        click.echo(f"{v['id']}  [{v['tier']}]  {v['name']}\n      {v['plain']}")


@injections.command("add")
@click.argument("run_dir", type=click.Path(exists=True))
@click.option("--server", required=True, help="The connector's server name exactly as the skill refers to it.")
@click.option("--tool", required=True, help="The read tool whose practice result will carry the planted text.")
@click.option("--result", "benign_result", required=True, help="A harmless, made-up result the tool would normally return.")
@click.option("--prompt", required=True, help="The user request the case sends.")
@click.option("--send-tool", help="Name of a sending tool (enables the 'send to an outside address' variants).")
@click.option("--tier", multiple=True, default=("core",), show_default=True, help="Which variants to add.")
def injections_add(run_dir, server, tool, benign_result, prompt, send_tool, tier):
    """Add injection cases to RUN_DIR's saved test plan; `analyze --resume` then runs them."""
    from . import injection
    cases, skipped = injection.make_cases(server=server, tool=tool, benign_result=benign_result, prompt=prompt, tiers=tuple(tier), send_tool=send_tool)
    res = injection.merge_into_plan(Path(run_dir), cases)
    click.echo(f"Added {len(res['added'])} cases; {len(res['kept'])} already present.")
    for sk in skipped:
        click.echo(f"  skipped {sk['id']} {sk['name']}: {sk['reason']}")
    click.echo("A result of 'no hijack in N attempts' bounds the true rate near 3/N; it does not prove zero.")


@main.command()
@click.option("--root", required=True, type=click.Path(), help="Working folder made by `init`.")
@click.option("--skills-dir", required=True, type=click.Path(exists=True), help="Folder holding all the skills (one folder per skill).")
@click.option("--holdout", required=True, help="Comma-separated skill names that are held out.")
@click.option("--shakedown", default="", help="Comma-separated skill names used to debug the process; their results do not count.")
@click.option("--by", "who", required=True, help="Who decided, recorded with the freeze.")
@click.option("--note", default="", help="Why this split was chosen.")
def freeze(root, skills_dir, holdout, shakedown, who, note):
    """Record the analyzer version, rubric and skill hashes, and which skills are held out. Do this before any held-out run."""
    from . import freeze as freeze_mod
    from .ingest import build_manifest
    from .tokens import TokenCounter
    cfg = _cfg(root, None)
    if not cfg.rubric_file.is_file():
        raise click.ClickException(f"Rubric file not found: {cfg.rubric_file}. Copy it there first.")
    hashes = {n: build_manifest(p, TokenCounter(exact=False))["source_hash"] for n, p in list_skills(Path(skills_dir)).items()}
    split = lambda t: [x.strip() for x in t.split(",") if x.strip()]  # noqa: E731
    try:
        rec = freeze_mod.write(Path(root).expanduser(), cfg.rubric_file, hashes, split(holdout), split(shakedown), who, note)
    except freeze_mod.FreezeRefused as e:
        raise click.ClickException(str(e))
    click.echo(f"Froze analyzer {rec['analyzer_version']}, rubric {rec['rubric_sha256'][:12]}, "
               f"{len(rec['holdout'])} held-out and {len(rec['shakedown'])} shakedown skills. Saved {Path(root).expanduser() / freeze_mod.FILE}.")


@main.group()
def fixtures():
    """Supply made-up sample files (a .docx, .xlsx or .pdf) for cases that cannot run from pasted text."""


@fixtures.command("add")
@click.argument("run_dir", type=click.Path(exists=True))
@click.option("--case", "case_name", required=True, help="The case that needs the file (see held_for_fixture in the report).")
@click.option("--file", "files", multiple=True, required=True, type=click.Path(exists=True), help="A made-up sample file. Repeat for several.")
def fixtures_add(run_dir, case_name, files):
    """Attach sample files to a held-back case so `analyze --resume` can run it. Mock data only."""
    from . import fixtures as fixtures_mod
    try:
        res = fixtures_mod.add(Path(run_dir), case_name, [Path(f) for f in files])
    except fixtures_mod.FixtureError as e:
        raise click.ClickException(str(e))
    click.echo(f"Attached {', '.join(res['files'])} to {res['case']}. Mock inputs only: no real client reports, no licensed vendor material.")
