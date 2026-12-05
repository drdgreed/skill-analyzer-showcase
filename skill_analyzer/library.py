"""The local library index and the approval gate.

The index is a folder of JSON files under <root>/library/<skill>/ plus index.json and overlaps.json. It is
what lets the analyzer say things about a collection of skills (which pairs overlap, which are costly)
without anyone supplying two skills at once. Nothing here judges whether a skill is *used*: retiring a
skill needs usage data the analyzer does not have, so it only flags candidates.
"""
from __future__ import annotations

import json
import re
import shutil
import time
from pathlib import Path

from .config import Config

STOP = set("a an and are as at be but by can do does for from has have how i if in into is it its of on or "
           "so that the their then this to use used using what when whenever where which who will with you your".split())


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z][a-z0-9-]{2,}", text.lower()) if w not in STOP}


def jaccard(a: str, b: str) -> float:
    wa, wb = _words(a), _words(b)
    return len(wa & wb) / len(wa | wb) if wa | wb else 0.0


def update_library(cfg: Config, run_dir: Path, run: dict) -> Path:
    name = run["manifest"]["skill_name"]
    d = cfg.library_dir / name
    d.mkdir(parents=True, exist_ok=True)
    for key, fname in (("manifest", "manifest.json"), ("profile", "profile.json"), ("cost_card", "cost_card.json"),
                       ("recommendations", "recommendations.json"), ("equivalence", "equivalence.json")):
        if run.get(key):
            (d / fname).write_text(json.dumps(run[key], indent=1), encoding="utf-8")
    (d / "meta.json").write_text(json.dumps({"updated": time.strftime("%Y-%m-%dT%H:%M:%S"), "run_dir": str(run_dir),
                                             "source_hash": run["manifest"]["source_hash"]}, indent=1), encoding="utf-8")
    rebuild_index(cfg)
    return d


def rebuild_index(cfg: Config) -> dict:
    rows, descs, profiles = [], {}, {}
    for d in sorted(p for p in cfg.library_dir.iterdir() if p.is_dir()) if cfg.library_dir.exists() else []:
        try:
            man = json.loads((d / "manifest.json").read_text())
        except (OSError, json.JSONDecodeError):
            continue
        card = json.loads((d / "cost_card.json").read_text()) if (d / "cost_card.json").exists() else None
        recs = json.loads((d / "recommendations.json").read_text()) if (d / "recommendations.json").exists() else None
        eq = json.loads((d / "equivalence.json").read_text()) if (d / "equivalence.json").exists() else None
        meta = json.loads((d / "meta.json").read_text()) if (d / "meta.json").exists() else {}
        old = ((card or {}).get("runtime") or {}).get("old_skill") or {}
        rows.append({"skill": man["skill_name"], "always_loaded_tokens": man["levels"]["always_loaded_tokens"],
                     "body_tokens": man["levels"]["body_tokens"], "on_demand_tokens": man["levels"]["on_demand_tokens"],
                     "cost_per_run_usd": (old.get("cost_usd") or {}).get("mean"), "pass_rate": (old.get("pass_rate") or {}).get("mean"),
                     "decision": (recs or {}).get("decision"), "verdict": (eq or {}).get("verdict"), "updated": meta.get("updated")})
        descs[man["skill_name"]] = man["description"]
        if (d / "profile.json").exists():
            profiles[man["skill_name"]] = json.loads((d / "profile.json").read_text())
    pairs = []
    names = sorted(descs)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            j = jaccard(descs[a], descs[b])
            rel = []
            for x, y in ((a, b), (b, a)):
                for ov in (profiles.get(x) or {}).get("overlaps", []):
                    if ov["other_skill"] == y and ov["relation"] != "none":
                        rel.append({"from": x, "relation": ov["relation"], "confidence": ov["confidence"]})
            if j >= 0.2 or rel:
                pairs.append({"a": a, "b": b, "description_similarity": round(j, 3), "profile_relations": rel,
                              "flag": "merge candidate" if any(r["relation"] == "duplicates" for r in rel) or j >= 0.4
                              else "check trigger overlap"})
    pairs.sort(key=lambda p: -p["description_similarity"])
    idx = {"skills": rows, "generated": time.strftime("%Y-%m-%dT%H:%M:%S")}
    cfg.library_dir.mkdir(parents=True, exist_ok=True)
    (cfg.library_dir / "index.json").write_text(json.dumps(idx, indent=1), encoding="utf-8")
    (cfg.library_dir / "overlaps.json").write_text(json.dumps({
        "pairs": pairs, "note": "Similarity is a screening aid. Whether two skills should merge needs a person; "
                                 "whether one should be retired needs usage data this tool does not have."}, indent=1), encoding="utf-8")
    return idx


class ApprovalRefused(RuntimeError):
    pass


def approve(cfg: Config, run_dir: Path, who: str, note: str = "", force: bool = False) -> Path:
    """Copy the verified revision into <root>/approved/. The source skill folder is never touched."""
    eq_path = run_dir / "verify" / "equivalence.json"
    if not eq_path.exists():
        eq_path = run_dir / "equivalence.json"
    if not eq_path.exists():
        raise ApprovalRefused("no verification result in this run; run `skill-analyzer verify` first")
    eq = json.loads(eq_path.read_text())
    if eq["verdict"] != "pass" and not (force and note.strip()):
        raise ApprovalRefused(f"verdict is {eq['verdict']!r}: {eq['statement']} "
                              "Approving anyway needs --force and a written --note, and is recorded.")
    revised = next((run_dir / "revised").glob("*"), None) if (run_dir / "revised").exists() else None
    if not revised:
        raise ApprovalRefused("this run has no drafted revision")
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dest = cfg.approved_dir / eq["skill_name"] / stamp
    shutil.copytree(revised, dest / revised.name)
    for f in ("report.md", "recommendations.json", "revision.patch"):
        if (run_dir / f).exists():
            shutil.copy2(run_dir / f, dest / f)
    shutil.copy2(eq_path, dest / "equivalence.json")
    (dest / "approval.json").write_text(json.dumps({
        "approved_by": who, "when": stamp, "verdict_at_approval": eq["verdict"], "forced": eq["verdict"] != "pass",
        "note": note, "run_dir": str(run_dir), "statement": eq["statement"]}, indent=1), encoding="utf-8")
    return dest
