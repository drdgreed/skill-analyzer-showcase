"""Evidence checking: every claim in a profile must quote the skill text, and a script verifies it.

The model proposes (file, lines, quote) for each claim. This module confirms the quote really appears
there, relocates it when the line numbers are slightly off, and removes evidence that cannot be found.
A claim left with no verified evidence is moved to `unverified_claims`, never into the behavioral
contract, so a hallucinated behavior cannot become a test assertion.
"""
from __future__ import annotations

import copy
import re
from pathlib import Path

MIN_SEGMENT = 8
LINE_SLACK = 2

# Profile fields whose items are claims (each carries `evidence`).
CLAIM_LIST_FIELDS = (
    "triggers", "inputs", "outputs", "workflow_steps", "scripts", "tools_used", "connectors",
    "design_intents", "staleness_risks", "inconsistencies", "behavioral_contract",
)
SINGLE_CLAIM_FIELDS = ("purpose",)


def norm(s: str) -> str:
    """Lowercase, drop markdown emphasis and backticks, collapse whitespace and curly quotes."""
    s = s.replace("‘", "'").replace("’", "'").replace("“", '"').replace("”", '"')
    s = s.replace("—", "-").replace("–", "-")
    s = re.sub(r"[*_`]", "", s)
    return re.sub(r"\s+", " ", s).strip().casefold()


def _segments(quote: str) -> list[str]:
    parts = re.split(r"\.\.\.|…", quote)
    segs = [norm(p) for p in parts]
    return [s for s in segs if len(s) >= MIN_SEGMENT]


def _in_order(haystack: str, segs: list[str]) -> bool:
    pos = 0
    for s in segs:
        i = haystack.find(s, pos)
        if i == -1:
            return False
        pos = i + len(s)
    return True


def check_evidence(ev: dict, files: dict[str, list[str]]) -> tuple[dict | None, str]:
    """Return (verified_evidence_or_None, status).

    status is one of: ok, relocated, bad_file, bad_quote, not_found.
    `files` maps a relative path to its list of lines (line 1 is index 0).
    """
    if not isinstance(ev, dict):          # a model sometimes returns a bare string where an object was asked for
        return None, "bad_quote"
    path = str(ev.get("file", "")).strip().lstrip("./")
    if path not in files:
        # tolerate a bare file name when it is unambiguous
        matches = [p for p in files if p.endswith("/" + path) or p == path]
        if len(matches) != 1:
            return None, "bad_file"
        path = matches[0]
    lines = files[path]
    segs = _segments(str(ev.get("quote", "")))
    if not segs:
        return None, "bad_quote"
    raw = ev.get("lines") or [1]
    try:
        a = int(raw[0])
        b = int(raw[-1])
    except (TypeError, ValueError):
        a = b = 1
    a, b = max(1, min(a, b)), min(len(lines), max(a, b))
    lo, hi = max(1, a - LINE_SLACK), min(len(lines), b + LINE_SLACK)
    window = norm(" ".join(lines[lo - 1:hi]))
    if _in_order(window, segs):
        return {"file": path, "lines": [a, b] if a != b else [a], "quote": ev["quote"]}, "ok"
    whole = norm(" ".join(lines))
    if not _in_order(whole, segs):
        return None, "not_found"
    # Relocate: find the first line whose normalized text contains the first segment.
    first = segs[0]
    for i, line in enumerate(lines, 1):
        if first in norm(line):
            end = i
            while end < len(lines) and not _in_order(norm(" ".join(lines[i - 1:end])), segs):
                end += 1
                if end - i > 40:
                    break
            return {"file": path, "lines": [i, end] if end != i else [i], "quote": ev["quote"]}, "relocated"
    return None, "not_found"


def verify_profile(profile: dict, files: dict[str, str]) -> tuple[dict, dict]:
    """Verify all evidence. Returns (clean_profile, stats).

    Claims with no surviving evidence move to `unverified_claims` with the reason. Overlap entries are
    verified the same way but are kept (relation downgraded to low confidence) rather than dropped,
    since an overlap is a judgment across skills and may rest on the description alone.
    """
    line_map = {p: t.splitlines() for p, t in files.items()}
    out = copy.deepcopy(profile)
    stats = {"checked": 0, "ok": 0, "relocated": 0, "failed": 0, "claims_dropped": 0}
    unverified: list[dict] = []

    def fix_claim(claim: dict, field: str) -> bool:
        if not isinstance(claim, dict):
            stats["claims_dropped"] += 1
            unverified.append({"field": field, "claim": {"text": str(claim)[:300], "evidence": []}, "reason": "not_an_object"})
            return False
        kept = []
        reasons = []
        for ev in claim.get("evidence") or []:
            stats["checked"] += 1
            good, status = check_evidence(ev, line_map)
            if good is None:
                stats["failed"] += 1
                reasons.append(status)
            else:
                stats["ok" if status == "ok" else "relocated"] += 1
                kept.append(good)
        claim["evidence"] = kept
        if not kept:
            unverified.append({"field": field, "claim": claim, "reason": ",".join(reasons) or "no_evidence"})
            stats["claims_dropped"] += 1
            return False
        return True

    for field in SINGLE_CLAIM_FIELDS:
        if isinstance(out.get(field), dict):
            original = copy.deepcopy(out[field].get("evidence") or [])
            if not fix_claim(out[field], field):
                # The purpose must exist, so keep it but flag it; the report shows it as unverified.
                unverified.pop()
                out[field]["evidence"] = original
                out[field]["confidence"] = "low"
                out[field]["unverified"] = True
    for field in CLAIM_LIST_FIELDS:
        items = out.get(field)
        if isinstance(items, list):
            out[field] = [c for c in items if fix_claim(c, field)]
    out["overlaps"] = [o for o in (out.get("overlaps") or []) if isinstance(o, dict)]
    for ov in out.get("overlaps") or []:
        good = []
        for ev in ov.get("evidence") or []:
            stats["checked"] += 1
            v, status = check_evidence(ev, line_map)
            if v is None:
                stats["failed"] += 1
            else:
                stats["ok" if status == "ok" else "relocated"] += 1
                good.append(v)
        if not good and ov.get("relation") != "none":
            ov["confidence"] = "low"
        ov["evidence"] = good

    # Behavioral contract ids are re-issued after drops so they stay sequential and unique.
    for n, c in enumerate(out.get("behavioral_contract") or [], 1):
        c["id"] = f"BC-{n:03d}"
    out["unverified_claims"] = unverified
    stats["verified_rate"] = round((stats["ok"] + stats["relocated"]) / stats["checked"], 3) if stats["checked"] else 0.0
    out["verification"] = stats
    return out, stats
