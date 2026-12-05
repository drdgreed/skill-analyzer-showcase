"""Step 2: build a verified functional profile of one skill (two model passes plus a script check)."""
from __future__ import annotations

import json
from pathlib import Path

from . import schemas
from .evidence import CLAIM_LIST_FIELDS, verify_profile
from .ingest import numbered_text
from .llm import Claude, ClaudeCallError

PROMPT_DIR = Path(__file__).parent / "prompts"
PER_FILE_CHARS = 30_000
TOTAL_CHARS = 160_000
ROLE_ORDER = {"skill": 0, "script": 1, "reference": 2, "template": 3, "other": 4, "asset": 5}


def _prompt(name: str, **subs: str) -> str:
    text = (PROMPT_DIR / name).read_text(encoding="utf-8")
    for k, v in subs.items():
        text = text.replace("{{" + k + "}}", v)
    return text


def gather_context(root: Path, manifest: dict, per_file: int = PER_FILE_CHARS,
                   total: int = TOTAL_CHARS) -> tuple[str, dict[str, str], list[dict]]:
    """Build the numbered skill text for the prompt.

    Returns (prompt_text, {path: text actually shown}, omissions). SKILL.md is always shown whole.
    Other text files are shown in role order until the budget runs out; long files are cut at a line
    boundary with a visible marker. Embedded blobs and binaries are listed, not shown. Line numbers
    stay absolute, so evidence from a cut file still checks.
    """
    parts: list[str] = []
    shown: dict[str, str] = {}
    omissions: list[dict] = []
    used = 0
    files = sorted(manifest["files"], key=lambda f: (ROLE_ORDER.get(f["role"], 9), f["path"]))
    for f in files:
        rel = f["path"]
        if not f.get("is_text") or "embedded_blob" in f.get("flags", []):
            why = "embedded blob" if f.get("is_text") else "binary"
            omissions.append({"file": rel, "reason": why, "bytes": f["bytes"]})
            parts.append(f'<file path="{rel}" omitted="{why}" bytes="{f["bytes"]}"/>')
            continue
        text = (root / rel).read_text(encoding="utf-8", errors="replace")
        limit = len(text) if rel == "SKILL.md" else min(per_file, max(0, total - used))
        if limit <= 0:
            omissions.append({"file": rel, "reason": "budget", "bytes": f["bytes"]})
            parts.append(f'<file path="{rel}" omitted="budget" bytes="{f["bytes"]}"/>')
            continue
        cut_note = ""
        if len(text) > limit:
            cut = text[:limit]
            cut = cut[: cut.rfind("\n")] if "\n" in cut else cut
            omissions.append({"file": rel, "reason": "truncated", "shown_lines": cut.count("\n") + 1,
                              "total_lines": f["lines"]})
            cut_note = f"\n[... file truncated after line {cut.count(chr(10)) + 1} of {f['lines']} ...]"
            text = cut
        shown[rel] = text
        used += len(text)
        parts.append(f'<file path="{rel}">\n{numbered_text(root, rel, text)}{cut_note}\n</file>')
    return "\n".join(parts), shown, omissions


def normalize_confidence(profile: dict) -> None:
    """Models sometimes answer 'medium'. The contract has two levels, so anything but 'high' is 'low'."""
    def fix(c):
        if isinstance(c, dict) and "confidence" in c and c["confidence"] != "high":
            c["confidence"] = "low"
    fix(profile.get("purpose"))
    for field in CLAIM_LIST_FIELDS:
        for c in profile.get(field) or []:
            fix(c)


def _validate_extract(obj: dict) -> None:
    if isinstance(obj, dict):
        normalize_confidence(obj)
    errs = schemas.errors("profile", obj)
    if errs:
        raise ValueError("; ".join(errs[:6]))


def _apply_review(profile: dict, review: dict) -> dict:
    """Merge the second pass into the profile: add missing claims, flag challenged ones, add overlaps."""
    missing = review.get("missing") or {}
    for field in CLAIM_LIST_FIELDS:
        add = missing.get(field) or []
        if isinstance(add, list):
            profile.setdefault(field, [])
            for item in add:
                if isinstance(item, dict) and item.get("text") and item.get("evidence"):
                    item["source_pass"] = "review"
                    if field == "triggers":
                        item.setdefault("kind", "include")
                    if field == "workflow_steps":
                        item.setdefault("kind", "judgment")
                    if field == "behavioral_contract":
                        item.setdefault("testable", False)
                        item.setdefault("id", "BC-000")
                    profile[field].append(item)
    for ch in review.get("challenged") or []:
        field, idx = ch.get("field"), ch.get("index")
        items = profile.get(field)
        if isinstance(items, list) and isinstance(idx, int) and 0 <= idx < len(items):
            items[idx]["confidence"] = "low"
            items[idx]["challenged"] = str(ch.get("reason", ""))[:400]
    ov = [o for o in (review.get("overlaps") or []) if isinstance(o, dict) and o.get("other_skill")]
    if ov:
        profile["overlaps"] = ov
    return profile


def characterize(root: Path, manifest: dict, claude: Claude, model: str,
                 library: list[dict] | None = None, review: bool = True) -> dict:
    """Return a verified profile. `library` is [{name, description}] for the other skills."""
    skill_text, shown, omissions = gather_context(root, manifest)

    first, _ = claude.call_json(_prompt("characterize_extract.md", SKILL_TEXT=skill_text), model=model,
                                kind="characterize_extract", validate=_validate_extract, timeout=900)
    first["schema_version"] = "1"
    for item in first.get("behavioral_contract", []):
        item["source_pass"] = "extract"

    if review:
        lib = "\n".join(f"- {s['name']}: {s['description'][:400]}" for s in (library or [])) or "(none provided)"
        try:
            rev, _ = claude.call_json(
                _prompt("characterize_review.md", SKILL_TEXT=skill_text, LIBRARY=lib,
                        PROFILE=json.dumps(first, indent=1)),
                model=model, kind="characterize_review", timeout=900,
                validate=lambda o: (_ for _ in ()).throw(ValueError("not an object")) if not isinstance(o, dict) else None)
            first = _apply_review(first, rev)
            normalize_confidence(first)
        except ClaudeCallError as e:
            first.setdefault("notes", []).append(f"review pass failed and was skipped: {e}")

    profile, stats = verify_profile(first, shown)
    profile["context"] = {"omissions": omissions, "source_hash": manifest.get("source_hash")}
    # Re-validate: model output plus our additions must still satisfy the contract.
    schemas.validate("profile", profile)
    return profile
