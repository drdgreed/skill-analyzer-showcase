"""Supply the sample files a case needs (a .docx, .xlsx or .pdf) without putting real material into a test.

A test plan marks a case `needs_fixture` when the skill can only work from a binary file. A person (or this tool's author) then
supplies a MADE-UP file: `skill-analyzer fixtures add <run> --case NAME --file sample.docx`. The file is copied into the run folder,
the case stops being held back, and each test run gets a fresh copy in its own working folder. Inputs must be mock data only: no real
client reports and no licensed vendor material.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

MAX_BYTES = 5_000_000


class FixtureError(ValueError):
    pass


def add(run_dir: Path, case_name: str, files: list[Path]) -> dict:
    plan_path = Path(run_dir) / "test_plan.json"
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    case = next((c for c in plan["cases"] if c["name"] == case_name), None)
    if case is None:
        raise FixtureError(f"no case named {case_name!r}; cases: {', '.join(c['name'] for c in plan['cases'][:12])}")
    if not files:
        raise FixtureError("give at least one --file")
    dest = Path(run_dir) / "fixtures" / case_name
    dest.mkdir(parents=True, exist_ok=True)
    saved = []
    for f in files:
        f = Path(f).expanduser()
        if not f.is_file():
            raise FixtureError(f"not a file: {f}")
        if f.stat().st_size > MAX_BYTES:
            raise FixtureError(f"{f.name} is larger than {MAX_BYTES // 1_000_000} MB")
        shutil.copyfile(f, dest / f.name)  # not copy2: a read-only source must not make the copy read-only
        saved.append({"name": f.name, "path": str((dest / f.name).resolve())})
    case["fixture_files"] = saved
    if case.get("needs_fixture"):
        case["fixture_note"] = case["needs_fixture"]
        case["needs_fixture"] = None
    plan["held_for_fixture"] = [n for n in plan.get("held_for_fixture", []) if n != case_name]
    plan_path.write_text(json.dumps(plan, indent=1), encoding="utf-8")
    return {"case": case_name, "files": [s["name"] for s in saved]}


def as_input_files(case: dict) -> list[dict]:
    """Fixture files as run inputs: {"name", "src"}; a missing file is an error, not a silent skip."""
    out = []
    for f in case.get("fixture_files") or []:
        if not Path(f["path"]).is_file():
            raise FixtureError(f"fixture for {case['name']} is missing: {f['path']}")
        out.append({"name": f["name"], "src": f["path"]})
    return out
