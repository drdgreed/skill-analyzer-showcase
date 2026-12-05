"""Freeze the setup before the held-out runs, and refuse a held-out run that does not match it.

The point of a held-out set is that nothing about the analyzer, the rubric or the skill changes after the first results are seen.
`freeze` records the analyzer version, the rubric file's SHA-256, each skill's content hash, which skills are held out and which
are for shakedown, who decided and when. `analyze` then checks a held-out skill against that record. A mismatch stops the run
unless the person passes --allow-freeze-drift, and the run then says plainly that it does not count as a held-out result.
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

from . import __version__

FILE = "phase4_freeze.json"


class FreezeRefused(RuntimeError):
    pass


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write(root: Path, rubric_file: Path, skill_hashes: dict[str, str], holdout: list[str], shakedown: list[str], by: str, note: str = "") -> dict:
    unknown = [n for n in holdout + shakedown if n not in skill_hashes]
    if unknown:
        raise FreezeRefused(f"not found in the skills folder: {', '.join(unknown)}")
    both = sorted(set(holdout) & set(shakedown))
    if both:
        raise FreezeRefused(f"a skill cannot be both held out and shakedown: {', '.join(both)}")
    rec = {"frozen_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "by": by, "note": note, "analyzer_version": __version__,
           "rubric_sha256": _sha(rubric_file), "holdout": sorted(holdout), "shakedown": sorted(shakedown),
           "skill_hashes": {n: skill_hashes[n] for n in sorted(holdout + shakedown)}}
    (Path(root) / FILE).write_text(json.dumps(rec, indent=1), encoding="utf-8")
    return rec


def load(root: Path) -> dict | None:
    f = Path(root) / FILE
    return json.loads(f.read_text(encoding="utf-8")) if f.is_file() else None


def check(root: Path, rubric_file: Path, skill: str, source_hash: str) -> dict:
    """Return {"state": "no_freeze"|"not_held_out"|"frozen"|"drift", "problems": [...]}."""
    rec = load(root)
    if not rec:
        return {"state": "no_freeze", "problems": []}
    if skill not in rec["holdout"]:
        return {"state": "not_held_out", "problems": []}
    problems = []
    if rec["analyzer_version"] != __version__:
        problems.append(f"the analyzer is {__version__} but the freeze recorded {rec['analyzer_version']}")
    if not rubric_file.is_file() or _sha(rubric_file) != rec["rubric_sha256"]:
        problems.append("the rubric file is not the one that was frozen (its SHA-256 differs)")
    if rec["skill_hashes"].get(skill) != source_hash:
        problems.append(f"the content of {skill} changed since it was frozen")
    return {"state": "drift" if problems else "frozen", "problems": problems, "frozen_at": rec["frozen_at"], "by": rec["by"]}
