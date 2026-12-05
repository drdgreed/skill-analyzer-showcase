"""Rule-based findings: cheap, deterministic, and each one carries its evidence.

These run before any model is asked for ideas. A finding is a draft recommendation; recommend.py adds
model-suggested ones, assigns ids, attaches required tests, and drafts edits for the safe ones.
"""
from __future__ import annotations

import re
from pathlib import Path

DESCRIPTION_TOKENS = 350
BODY_TOKENS = 5000
BIG_REFERENCE_TOKENS = 15000
DUP_MIN_CHARS = 200
EMPHASIS_LINES = 8
EMPHASIS = re.compile(r"\b(MUST|NEVER|ALWAYS|CRITICAL|IMPORTANT|DO NOT|REQUIRED)\b")
MIN_UNOPENED_RUNS = 6


def _rec(rule, type_, file, lines, rationale, refs, risk, *, draftable, saving=None, contract_ids=None, category="cost"):
    return {"rule": rule, "type": type_, "target": {"file": file, **({"lines": lines} if lines else {})},
            "rationale": rationale, "evidence_refs": refs, "risk": risk, "draftable": draftable,
            "category": category, "contract_ids": contract_ids or [],
            "expected_static_tokens": saving, "source": "rule"}


def _paragraphs(text: str) -> list[tuple[int, int, str]]:
    """(first_line, last_line, normalized_text) for blank-line separated blocks."""
    out, start, buf = [], None, []
    for i, line in enumerate(text.splitlines(), 1):
        if line.strip():
            if start is None:
                start = i
            buf.append(line.strip())
        elif buf:
            out.append((start, i - 1, " ".join(buf)))
            start, buf = None, []
    if buf:
        out.append((start, start + len(buf) - 1, " ".join(buf)))
    return [(a, b, re.sub(r"\s+", " ", t.lower())) for a, b, t in out]


def duplicates(files: dict[str, str]) -> list[dict]:
    seen: dict[str, tuple[str, int, int]] = {}
    found = []
    for path in sorted(files):
        for a, b, t in _paragraphs(files[path]):
            if len(t) < DUP_MIN_CHARS or t.startswith("|") or t.startswith("```"):
                continue
            if t in seen:
                p0, a0, b0 = seen[t]
                found.append({"first": (p0, a0, b0), "second": (path, a, b), "chars": len(t)})
            else:
                seen[t] = (path, a, b)
    return found


def detect(manifest: dict, profile: dict, files: dict[str, str], cost_card: dict | None = None,
           triggering: dict | None = None) -> list[dict]:
    recs: list[dict] = []
    lv = manifest["levels"]

    if lv["always_loaded_tokens"] > DESCRIPTION_TOKENS:
        recs.append(_rec(
            "long_description", "sharpen_description", "SKILL.md", None,
            f"The name and description cost {lv['always_loaded_tokens']} tokens in every conversation, above the "
            f"{DESCRIPTION_TOKENS}-token guide. Tighten wording without dropping any trigger phrase or exclusion.",
            [f"manifest:levels.always_loaded_tokens={lv['always_loaded_tokens']}"], "medium", draftable=True,
            category="cost", saving=None))
    if lv["body_tokens"] > BODY_TOKENS:
        recs.append(_rec(
            "large_body", "move_to_reference", "SKILL.md", None,
            f"The body is {lv['body_tokens']} tokens and loads on every use. Material needed only for some "
            "requests can move to a reference file that the body points to with a clear condition.",
            [f"manifest:levels.body_tokens={lv['body_tokens']}"], "medium", draftable=True))

    for f in manifest["files"]:
        if f["role"] == "reference" and f.get("is_text") and (f.get("tokens") or 0) > BIG_REFERENCE_TOKENS \
                and "embedded_blob" not in f.get("flags", []):
            text = files.get(f["path"], "")
            if not re.search(r"^#{1,3} ", text, re.M):
                recs.append(_rec(
                    "big_reference_no_headings", "restructure", f["path"], None,
                    f"{f['path']} is {f['tokens']} tokens with no headings, so a model that opens it reads it all. "
                    "Add headings or split it, and have the body say which part to open.",
                    [f"manifest:files[{f['path']}].tokens={f['tokens']}"], "medium", draftable=False))
        if "embedded_blob" in f.get("flags", []):
            recs.append(_rec(
                "embedded_blob", "bundle_script", f["path"], None,
                f"{f['path']} holds encoded binary data as text (about {f.get('tokens')} tokens if read whole). "
                "Store the real files as assets and let a script insert them, so nothing opens this file.",
                [f"manifest:issues[embedded_blob:{f['path']}]"], "medium", draftable=False,
                saving=None))

    for issue in manifest.get("issues", []):
        if issue["code"] == "unreferenced_bundled_text":
            recs.append(_rec(
                "unreferenced_text", "fix_reference", issue["file"], None,
                f"{issue['file']} is bundled but SKILL.md never points to it, so it is probably never opened. "
                "Either reference it with a condition or remove it. Confirm no script reads it first.",
                [f"manifest:issues[unreferenced_bundled_text:{issue['file']}]"], "low", draftable=False))
    for d in manifest.get("dangling_refs", []):
        if d.get("confidence") == "high":
            recs.append(_rec(
                "dangling_ref", "fix_reference", "SKILL.md", [d["line"]] if d.get("line") else None,
                f"SKILL.md refers to {d['ref']!r}, which is not in the skill. A model following it will fail or guess.",
                [f"manifest:dangling_refs[{d['ref']}]"], "low", draftable=False, category="quality"))

    for dup in duplicates(files):
        (p1, a1, b1), (p2, a2, b2) = dup["first"], dup["second"]
        recs.append(_rec(
            "duplicate_text", "trim", p2, [a2, b2],
            f"This passage ({dup['chars']} characters) also appears at {p1}:{a1}-{b1}. Keep one copy and point to it.",
            [f"{p1}:{a1}-{b1}", f"{p2}:{a2}-{b2}"], "low", draftable=True,
            saving=round(dup["chars"] / 3.0)))

    body = files.get("SKILL.md", "")
    emph = [i for i, ln in enumerate(body.splitlines(), 1) if EMPHASIS.search(ln)]
    if len(emph) > EMPHASIS_LINES:
        recs.append(_rec(
            "emphatic_rules", "explain_why", "SKILL.md", [emph[0], emph[-1]],
            f"{len(emph)} lines lean on capitalised MUST/NEVER/ALWAYS wording. Models follow a stated reason more "
            "reliably than volume, and the capitals add little. Replace with the reason, keeping each rule.",
            [f"SKILL.md:lines {len(emph)} with capitalised emphasis"], "medium", draftable=True, category="quality"))

    for inc in profile.get("inconsistencies", []):
        ev = inc["evidence"][0]
        recs.append(_rec(
            "inconsistency", "fix_claim", ev["file"], ev["lines"][:2], inc["text"],
            [f"profile:inconsistencies:{ev['file']}:{ev['lines'][0]}"], "medium", draftable=False, category="quality"))
    for st in profile.get("staleness_risks", []):
        ev = st["evidence"][0]
        recs.append(_rec(
            "staleness", "fix_claim", ev["file"], ev["lines"][:2], st["text"] +
            " Keep these values in one clearly labelled place and note when to re-check them.",
            [f"profile:staleness_risks:{ev['file']}:{ev['lines'][0]}"], "low", draftable=False, category="maintainability"))

    if cost_card:
        total = cost_card["static"]["files"][0]["total_runs"] if cost_card["static"]["files"] else 0
        if total >= MIN_UNOPENED_RUNS:
            for f in cost_card["static"]["files"]:
                if f["path"] != "SKILL.md" and f["opened_in_runs"] == 0 and (f["tokens"] or 0) >= 1000 \
                        and not any(r["target"]["file"] == f["path"] for r in recs):
                    recs.append(_rec(
                        "never_opened", "fix_reference", f["path"], None,
                        f"{f['path']} ({f['tokens']} tokens) was opened in 0 of {total} test runs. Test inputs are "
                        "synthetic, so this is a prompt to check usage, not proof it is unneeded.",
                        [f"cost_card:files[{f['path']}].opened_in_runs=0/{total}"], "medium", draftable=False))
    if triggering:
        t = triggering["train"] if triggering.get("train", {}).get("n") else triggering["overall"]
        weak = [m for m in ("precision", "recall") if t.get(m) is not None and t[m] < 0.8]
        if weak:
            missed = [q["query"] for q in triggering["per_query"]
                      if q.get("split") in (None, "train") and q["runs"]
                      and (q["triggered"] * 2 >= q["runs"]) != q["should_trigger"]][:6]
            recs.append(_rec(
                "weak_triggering", "sharpen_description", "SKILL.md", None,
                f"On the training queries {', '.join(weak)} is below 0.8. Misrouted examples: {missed}. "
                "Adjust the description so these route correctly without hurting the others.",
                ["cost_card:triggering.train"], "high", draftable=True, category="quality"))
    for ov in profile.get("overlaps", []):
        if ov["relation"] in {"duplicates", "competes"} and ov["confidence"] in {"high", "medium"}:
            ev = (ov.get("evidence") or [{"file": "SKILL.md", "lines": [1]}])[0]
            recs.append(_rec(
                f"overlap_{ov['relation']}", "merge" if ov["relation"] == "duplicates" else "sharpen_description",
                ev["file"], ev["lines"][:2],
                f"Possible {ov['relation']} with the skill {ov['other_skill']!r} ({ov['confidence']} confidence). "
                "Compare trigger text and decide whether to merge, or separate the two descriptions. "
                "This needs a person; the analyzer drafts nothing for it.",
                [f"profile:overlaps:{ov['other_skill']}"], "high", draftable=False, category="quality"))
    return recs
