#!/usr/bin/env python3
"""Add the prepared Word-sample cases for one skill to an analysis run folder, and attach each case's sample files.

    python3 phase4/fixtures/attach_cases.py RUN_DIR SKILL [--only CASE[,CASE...]] [--dry-run]

RUN_DIR is a folder made by `skill-analyzer analyze` (it holds profile.json, manifest.json and test_plan.json). The cases are read from
phase4/fixtures/cases/SKILL.json. Each assertion names a contract item by a few words (`contract_hint`); the item whose text shares the most
words with the hint is used, and the first testable item when nothing matches. The merged plan is checked with the same lint the planner
uses; any error stops the merge. A case with the same name is replaced, so running this twice is safe.
"""
from __future__ import annotations

import argparse
import copy
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))

from skill_analyzer import fixtures as fx_mod  # noqa: E402
from skill_analyzer import testplan  # noqa: E402

STOP = {"the", "a", "an", "of", "and", "or", "to", "in", "is", "are", "it", "for", "that", "on", "with", "not", "do", "does", "be"}


def _words(s: str) -> set[str]:
    return {w for w in re.findall(r"[a-z]{3,}", s.lower()) if w not in STOP}


def pick_contract(contracts: list[dict], hint: str) -> str:
    best, best_score = contracts[0]["id"], -1
    hw = _words(hint)
    for c in contracts:
        score = len(hw & _words(c.get("text", "")))
        if score > best_score:
            best, best_score = c["id"], score
    return best


def attach(run_dir: Path, skill: str, only: list[str] | None = None, dry_run: bool = False, cases_dir: Path | None = None) -> dict:
    run_dir = Path(run_dir)
    doc = json.loads(((cases_dir or HERE / "cases") / f"{skill}.json").read_text(encoding="utf-8"))
    plan = json.loads((run_dir / "test_plan.json").read_text(encoding="utf-8"))
    profile = json.loads((run_dir / "profile.json").read_text(encoding="utf-8"))
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    contracts = [c for c in profile.get("behavioral_contract", []) if c.get("testable")] or profile.get("behavioral_contract", [])
    if not contracts:
        raise SystemExit("profile.json has no behavioral_contract items to attach assertions to")
    chosen = [c for c in doc["cases"] if not only or c["name"] in only]
    if not chosen:
        raise SystemExit(f"no case matches {only}; available: {', '.join(c['name'] for c in doc['cases'])}")
    new, files = [], {}
    for c in chosen:
        c = copy.deepcopy(c)
        files[c["name"]] = [HERE / f for f in c.pop("fixtures")]
        for f in files[c["name"]]:
            if not f.is_file():
                raise SystemExit(f"sample file missing: {f}")
        c.pop("covers", None)
        for a in c["assertions"]:
            a["contract_id"] = pick_contract(contracts, a.pop("contract_hint", ""))
        new.append(c)
    new = testplan.normalize_cases(new)
    issues = [i for i in testplan.lint_cases(new, profile, manifest, strict_suite=False) if i["severity"] == "error"]
    if issues:
        raise SystemExit("lint errors:\n" + "\n".join(f"  {i['case']}: {i['code']}: {i['detail']}" for i in issues))
    if dry_run:
        return {"would_add": [c["name"] for c in new], "lint_errors": 0}
    have = {c["name"]: i for i, c in enumerate(plan["cases"])}
    for c in new:
        if c["name"] in have:
            plan["cases"][have[c["name"]]] = c
        else:
            plan["cases"].append(c)
    plan["contract_coverage"] = testplan.coverage_table(plan["cases"], profile)
    plan["held_for_fixture"] = sorted(set(plan.get("held_for_fixture", [])) | {c["name"] for c in new})
    (run_dir / "test_plan.json").write_text(json.dumps(plan, indent=1), encoding="utf-8")
    for c in new:
        fx_mod.add(run_dir, c["name"], files[c["name"]])
    return {"added": [c["name"] for c in new], "replaced": sorted(set(have) & {c["name"] for c in new})}


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("run_dir")
    ap.add_argument("skill")
    ap.add_argument("--only", default="")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    print(json.dumps(attach(Path(a.run_dir), a.skill, [x for x in a.only.split(",") if x] or None, a.dry_run), indent=1))
