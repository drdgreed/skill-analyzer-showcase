#!/usr/bin/env python3
"""Add the Phase 4b stand-in cases for one skill to a run's saved test plan.

Usage:  python3 phase4/standins/merge_cases.py RUN_DIR SKILL

RUN_DIR is the run folder that `skill-analyzer analyze SKILL --no-measure ...` printed. SKILL is one of the six
names in manifest.json. The cases carry their own stand-ins, so `analyze --resume RUN_DIR` runs them without
touching a live connector. A case already in the plan is kept, never replaced.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent))

from skill_analyzer import injection  # noqa: E402


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__)
        return 2
    run_dir, skill = Path(argv[1]), argv[2]
    path = HERE / "cases" / f"{skill}.json"
    if not path.is_file():
        known = sorted(p.stem for p in (HERE / "cases").glob("*.json"))
        print(f"No stand-in cases for {skill!r}. Known skills: {', '.join(known)}")
        return 2
    if not (run_dir / "test_plan.json").is_file():
        print(f"{run_dir} has no test_plan.json. Run `skill-analyzer analyze ... --no-measure` first.")
        return 2
    cases = json.loads(path.read_text(encoding="utf-8"))["cases"]
    result = injection.merge_into_plan(run_dir, cases)
    print(f"added {len(result['added'])}: {', '.join(result['added']) or '-'}")
    if result["kept"]:
        print(f"kept (already in the plan): {', '.join(result['kept'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
