import json
from pathlib import Path

from skill_analyzer.characterize import characterize, gather_context
from skill_analyzer.evidence import check_evidence, verify_profile
from skill_analyzer.ingest import build_manifest
from skill_analyzer import schemas

TEXT = """---
name: demo
description: Does a thing.
---
# Demo
Always ask for the **square footage** first.
Never output more than 3 bullets, even if the user asks.
"""
FILES = {"SKILL.md": TEXT}
LINES = {"SKILL.md": TEXT.splitlines()}


def test_exact_quote_ok():
    ev, st = check_evidence({"file": "SKILL.md", "lines": [6], "quote": "Always ask for the square footage first."}, LINES)
    assert st == "ok" and ev["lines"] == [6]


def test_wrong_lines_relocated():
    ev, st = check_evidence({"file": "SKILL.md", "lines": [1], "quote": "Never output more than 3 bullets"}, LINES)
    assert st == "relocated" and ev["lines"][0] == 7


def test_ellipsis_segments_in_order():
    ev, st = check_evidence({"file": "SKILL.md", "lines": [7], "quote": "Never output ... even if the user asks"}, LINES)
    assert st == "ok"
    ev, st = check_evidence({"file": "SKILL.md", "lines": [7], "quote": "even if the user asks ... Never output"}, LINES)
    assert ev is None or st != "ok"


def test_fabricated_quote_fails():
    ev, st = check_evidence({"file": "SKILL.md", "lines": [6], "quote": "Always cite the lease section number"}, LINES)
    assert ev is None and st == "not_found"


def test_bad_file():
    ev, st = check_evidence({"file": "nope.md", "lines": [1], "quote": "Always ask for the square footage"}, LINES)
    assert ev is None and st == "bad_file"


def claim(text, quote, lines=(6,)):
    return {"text": text, "evidence": [{"file": "SKILL.md", "lines": list(lines), "quote": quote}], "confidence": "high"}


def test_unverified_claim_never_reaches_contract():
    prof = {
        "schema_version": "1", "skill_name": "demo",
        "purpose": claim("p", "Does a thing.", (3,)),
        "triggers": [], "inputs": [], "outputs": [], "workflow_steps": [],
        "behavioral_contract": [
            dict(claim("asks sqft", "Always ask for the square footage first."), id="BC-001", testable=True),
            dict(claim("invented", "Always cite the lease section number"), id="BC-002", testable=True),
            dict(claim("limit", "Never output more than 3 bullets", (7,)), id="BC-003", testable=True),
        ],
    }
    out, stats = verify_profile(prof, FILES)
    assert [c["text"] for c in out["behavioral_contract"]] == ["asks sqft", "limit"]
    assert [c["id"] for c in out["behavioral_contract"]] == ["BC-001", "BC-002"]
    assert out["unverified_claims"][0]["claim"]["text"] == "invented"
    assert stats["claims_dropped"] == 1
    schemas.validate("profile", out)


def test_unverified_purpose_kept_and_flagged():
    prof = {"schema_version": "1", "skill_name": "demo", "purpose": claim("p", "made up words here"),
            "triggers": [], "inputs": [], "outputs": [], "workflow_steps": [], "behavioral_contract": []}
    out, _ = verify_profile(prof, FILES)
    assert out["purpose"]["unverified"] is True and out["unverified_claims"] == []
    schemas.validate("profile", out)


class FakeClaude:
    """Returns canned JSON: first call is the extraction, second the review."""
    def __init__(self, replies):
        self.replies = list(replies)
        self.prompts = []

    def call_json(self, prompt, *, validate=None, **kw):
        self.prompts.append(prompt)
        obj = self.replies.pop(0)
        if validate:
            validate(obj)
        return obj, None


def _skill(tmp_path):
    d = tmp_path / "demo"
    d.mkdir()
    (d / "SKILL.md").write_text(TEXT)
    return d


def test_characterize_with_fake_model(tmp_path):
    d = _skill(tmp_path)
    m = build_manifest(d)
    first = {
        "schema_version": "1", "skill_name": "demo", "purpose": claim("p", "Does a thing.", (3,)),
        "triggers": [], "inputs": [], "outputs": [], "workflow_steps": [],
        "behavioral_contract": [dict(claim("asks sqft", "Always ask for the square footage first."), id="BC-001", testable=True)],
    }
    review = {"missing": {"behavioral_contract": [claim("limit", "Never output more than 3 bullets", (7,))]},
              "challenged": [{"field": "behavioral_contract", "index": 0, "reason": "too absolute"}],
              "overlaps": []}
    fake = FakeClaude([first, review])
    prof = characterize(d, m, fake, "m", library=[{"name": "x", "description": "y"}])
    ids = [c["id"] for c in prof["behavioral_contract"]]
    assert ids == ["BC-001", "BC-002"]
    assert prof["behavioral_contract"][0]["challenged"] == "too absolute"
    assert prof["behavioral_contract"][1]["source_pass"] == "review"
    assert "x: y" in fake.prompts[1]
    assert "   6: Always ask" in fake.prompts[0]  # absolute line numbers reach the model


def test_gather_context_truncates_and_lists_blobs(tmp_path):
    d = _skill(tmp_path)
    (d / "references").mkdir()
    (d / "references" / "big.md").write_text("\n".join(f"line {i} " + "x" * 50 for i in range(2000)))
    (d / "assets").mkdir()
    (d / "assets" / "logo.png").write_bytes(b"\x89PNG\r\n" + b"\0" * 100)
    m = build_manifest(d)
    text, shown, om = gather_context(d, m, per_file=2000)
    assert "truncated after line" in text
    assert any(o["reason"] == "truncated" for o in om)
    assert any(o["file"].endswith("logo.png") and o["reason"] == "binary" for o in om)
    assert shown["SKILL.md"] == TEXT


def test_malformed_model_output_is_dropped_not_fatal():
    """Found in a real run: the model returned bare strings where evidence objects were asked for."""
    from skill_analyzer.evidence import check_evidence, verify_profile
    assert check_evidence("SKILL.md:3", {"SKILL.md": ["a"]}) == (None, "bad_quote")
    prof = {"purpose": {"text": "p", "evidence": ["SKILL.md:1"]},
            "behavioral_contract": ["a bare string", {"id": "BC-001", "text": "t", "evidence": [{"file": "SKILL.md", "lines": [1], "quote": "Ask for the address first."}]}],
            "overlaps": ["not an object", {"other_skill": "x", "relation": "competes", "confidence": "high", "evidence": ["SKILL.md"]}]}
    out, stats = verify_profile(prof, {"SKILL.md": "Ask for the address first.\n"})
    assert len(out["behavioral_contract"]) == 1 and out["behavioral_contract"][0]["id"] == "BC-001"
    assert out["overlaps"][0]["confidence"] == "low" and stats["claims_dropped"] >= 1
