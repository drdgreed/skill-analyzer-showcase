"""Step 5b: draft a revised copy of the skill from the recommendations that can be written mechanically.

The model returns exact edits, never whole files. A script applies each recommendation's edits
atomically (all or none), rejects anything that does not match the source exactly, and then checks the
result: valid frontmatter, same name, no new broken references, and how much of the evidence the
behavioral contract rests on is still present word for word.
"""
from __future__ import annotations

import difflib
import json
import re
import shutil
from pathlib import Path

from .characterize import _prompt, gather_context
from .evidence import norm
from .ingest import build_manifest
from .llm import Claude
from .runner import IGNORE
from .testplan import _fmt_claims
from .tokens import TokenCounter, estimate_tokens


class EditError(ValueError):
    pass


RATIONALE = re.compile(r"\b(because|so that|which is why|since|otherwise|tells you|this is why|the reason|prevents?|so you don't)\b", re.I)


def escalate_if_rationale_removed(rec: dict, diff: str) -> None:
    """Cutting a stated reason can change behavior even when the rule stays, so such an edit is never 'low'."""
    removed = [ln[1:] for ln in diff.splitlines() if ln.startswith("-") and not ln.startswith("---")]
    n = sum(bool(RATIONALE.search(ln)) for ln in removed)
    rec["removed_lines"] = len(removed)
    if n and rec["risk"] == "low":
        rec["risk"] = "medium"
        rec["risk_note"] = (f"The edit removes {n} line(s) that state a reason. The rule is kept, but the reason may be "
                            "what makes the model apply it well; the tests for the touched rules decide.")


def _safe(rel: str) -> str:
    p = Path(rel)
    if p.is_absolute() or ".." in p.parts or not rel.strip():
        raise EditError(f"unsafe path {rel!r}")
    return p.as_posix()


def apply_edit(root: Path, edit: dict) -> tuple[str, str | None, str | None]:
    """Apply one edit under root. Returns (path, before_text_or_None, after_text_or_None)."""
    op, rel = edit.get("op"), _safe(str(edit.get("file", "")))
    path = root / rel
    if op == "replace":
        if not path.is_file():
            raise EditError(f"{rel} does not exist")
        text = path.read_text(encoding="utf-8")
        old, new = edit.get("old_string"), edit.get("new_string")
        if not isinstance(old, str) or not isinstance(new, str) or not old:
            raise EditError("replace needs non-empty old_string and a new_string")
        n = text.count(old)
        if n != 1:
            raise EditError(f"old_string appears {n} times in {rel}; it must appear exactly once")
        path.write_text(text.replace(old, new, 1), encoding="utf-8")
        return rel, text, text.replace(old, new, 1)
    if op == "create":
        if path.exists():
            raise EditError(f"{rel} already exists")
        content = edit.get("content")
        if not isinstance(content, str) or not content.strip():
            raise EditError("create needs content")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return rel, None, content
    if op == "delete":
        if rel == "SKILL.md" or not path.is_file():
            raise EditError(f"cannot delete {rel}")
        text = path.read_text(encoding="utf-8", errors="replace")
        path.unlink()
        return rel, text, None
    raise EditError(f"unknown op {op!r}")


def _udiff(rel: str, before: str | None, after: str | None) -> str:
    a = (before or "").splitlines(keepends=True)
    b = (after or "").splitlines(keepends=True)
    return "".join(difflib.unified_diff(a, b, f"a/{rel}", f"b/{rel}" if after is not None else "/dev/null"))


def contract_retention(profile: dict, revised: dict[str, str]) -> dict:
    """Share of contract evidence quotes still present word for word. A missing quote is not a failure
    (the rule may have been rephrased) but it is where a human and the tests should look first."""
    whole = norm(" ".join(revised.values()))
    missing, total = [], 0
    for bc in profile["behavioral_contract"]:
        for ev in bc["evidence"]:
            total += 1
            segs = [norm(s) for s in ev["quote"].replace("…", "...").split("...") if len(norm(s)) >= 8]
            pos, ok = 0, True
            for s in segs:
                i = whole.find(s, pos)
                if i < 0:
                    ok = False
                    break
                pos = i + len(s)
            if not ok:
                missing.append({"contract_id": bc["id"], "file": ev["file"], "quote": ev["quote"][:140]})
    return {"quotes": total, "missing": len(missing), "retained_rate": round(1 - len(missing) / total, 3) if total else 1.0,
            "missing_quotes": missing}


def draft_revision(root: Path, manifest: dict, profile: dict, recs_doc: dict, claude: Claude, model: str,
                   out_dir: Path, counter: TokenCounter | None = None, only: set[str] | None = None) -> dict:
    """Draft edits for the draftable recommendations; with `only`, for just those chosen by a person."""
    eligible = [r for r in recs_doc["recommendations"] if r.get("draftable") and (only is None or r["id"] in only)]
    result = {"skill": manifest["skill_name"], "eligible": [r["id"] for r in eligible], "applied": [], "rejected": [],
              "skipped": [], "checks": None}
    if not eligible:
        result["note"] = "no recommendation can be drafted mechanically"
        return result
    skill_text, shown, _ = gather_context(root, manifest)
    recs_txt = "\n".join(f"- {r['id']} [{r['type']}, risk {r['risk']}{', improving' if r.get('class') == 'improving' else ''}] target {r['target']}: {r['rationale']}" for r in eligible)
    prompt = _prompt("revise.md", SKILL_TEXT=skill_text, RECS=recs_txt,
                     CONTRACT=_fmt_claims(profile["behavioral_contract"], with_id=True),
                     INTENTS=_fmt_claims(profile.get("design_intents", [])))

    def validate(o):
        if not isinstance(o, dict) or not isinstance(o.get("edits"), list):
            raise ValueError("reply must be an object with an 'edits' list")

    obj, _ = claude.call_json(prompt, model=model, kind="revise", validate=validate, timeout=900)

    rev_root = out_dir / "revised" / manifest["folder_name"]
    if rev_root.exists():
        shutil.rmtree(rev_root)
    shutil.copytree(root, rev_root, ignore=IGNORE)

    groups: dict[str, list[dict]] = {}
    for e in obj["edits"][:60]:
        if isinstance(e, dict) and isinstance(e.get("rec"), str):
            groups.setdefault(e["rec"], []).append(e)
    touched: dict[str, dict[str, tuple]] = {}
    for rec in eligible:
        edits = groups.get(rec["id"], [])
        if not edits:
            continue
        snapshot = {p.relative_to(rev_root).as_posix(): p.read_bytes() for p in rev_root.rglob("*") if p.is_file()}
        local: dict[str, tuple] = {}
        try:
            for e in edits:
                rel, before, after = apply_edit(rev_root, e)
                first_before = local[rel][0] if rel in local else before
                local[rel] = (first_before, after)
        except EditError as err:
            for p in [p for p in rev_root.rglob("*") if p.is_file()]:
                if p.relative_to(rev_root).as_posix() not in snapshot:
                    p.unlink()
            for rel, data in snapshot.items():
                (rev_root / rel).parent.mkdir(parents=True, exist_ok=True)
                (rev_root / rel).write_bytes(data)
            result["rejected"].append({"rec": rec["id"], "reason": str(err)})
            continue
        touched[rec["id"]] = local
        result["applied"].append(rec["id"])
        diff = "".join(_udiff(rel, b, a) for rel, (b, a) in local.items())
        rec["diff"] = diff
        escalate_if_rationale_removed(rec, diff)
        saved = sum(estimate_tokens(b or "") - estimate_tokens(a or "") for b, a in local.values())
        rec["expected_cost_delta"] = {**rec.get("expected_cost_delta", {}), "static_tokens": saved, "basis": "estimate"}
    for s in obj.get("skipped") or []:
        if isinstance(s, dict):
            result["skipped"].append({"rec": s.get("rec"), "reason": str(s.get("reason", ""))[:300]})
    for rec in eligible:
        if rec["id"] not in groups and rec["id"] not in {s["rec"] for s in result["skipped"]}:
            result["skipped"].append({"rec": rec["id"], "reason": "model returned no edit"})

    if not result["applied"]:
        shutil.rmtree(rev_root, ignore_errors=True)
        return result
    new_manifest = build_manifest(rev_root, counter)
    revised_files = {p.relative_to(rev_root).as_posix(): p.read_text(encoding="utf-8", errors="replace")
                     for p in rev_root.rglob("*") if p.is_file() and p.suffix.lower() in {".md", ".txt", ".py", ".json", ".yaml", ".yml", ".csv"}}
    old_dangling = {d["ref"] for d in manifest.get("dangling_refs", []) if d.get("confidence") == "high"}
    new_dangling = [d["ref"] for d in new_manifest.get("dangling_refs", []) if d.get("confidence") == "high" and d["ref"] not in old_dangling]
    bad = [i for i in new_manifest["issues"] if i["code"] in {"bad_frontmatter", "missing_description"}]
    ol, nl = manifest["levels"], new_manifest["levels"]
    checks = {
        "frontmatter_valid": not bad, "name_unchanged": new_manifest["skill_name"] == manifest["skill_name"],
        "description_chars": len(new_manifest["description"]), "description_within_limit": len(new_manifest["description"]) <= 1024,
        "new_dangling_refs": new_dangling,
        "tokens": {k: {"before": ol[k], "after": nl[k], "delta": nl[k] - ol[k]}
                   for k in ("always_loaded_tokens", "body_tokens", "on_demand_tokens")},
        "per_use_tokens": {"before": ol["always_loaded_tokens"] + ol["body_tokens"], "after": nl["always_loaded_tokens"] + nl["body_tokens"]},
        "tokens_method": new_manifest.get("tokens_method"),
        "contract_retention": contract_retention(profile, revised_files),
    }
    checks["passed_structure"] = bool(checks["frontmatter_valid"] and checks["name_unchanged"]
                                      and checks["description_within_limit"] and not new_dangling)
    result["checks"] = checks
    patch = "".join(rec["diff"] for rec in eligible if rec.get("diff"))
    (out_dir / "revision.patch").write_text(patch, encoding="utf-8")
    (out_dir / "revision.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    (out_dir / "recommendations.json").write_text(json.dumps(recs_doc, indent=1), encoding="utf-8")
    return result
