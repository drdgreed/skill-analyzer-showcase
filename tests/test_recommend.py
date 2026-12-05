import json
from pathlib import Path

import pytest

from skill_analyzer.detectors import detect, duplicates
from skill_analyzer.ingest import build_manifest
from skill_analyzer.recommend import recommend, required_tests, touched_contract_ids
from skill_analyzer.revise import EditError, apply_edit, contract_retention, draft_revision


def test_duplicates_found_across_files():
    para = "This sentence is repeated verbatim in two files so that a script can notice it. " * 4
    d = duplicates({"SKILL.md": "intro\n\n" + para, "references/a.md": "x\n\n" + para})
    assert len(d) == 1 and d[0]["second"][0] == "references/a.md"


def test_detect_finds_blob_and_inconsistency(brand):
    """Runs on the invented brand skill."""
    m = brand.manifest
    files = {f["path"]: (Path(brand.dir) / f["path"]).read_text(errors="replace")
             for f in m["files"] if f["is_text"] and "embedded_blob" not in f["flags"]}
    recs = detect(m, brand.profile, files)
    rules = {r["rule"] for r in recs}
    assert "embedded_blob" in rules and "inconsistency" in rules and "dangling_ref" in rules
    blob = next(r for r in recs if r["rule"] == "embedded_blob")
    assert blob["target"]["file"].endswith("logos.json") and not blob["draftable"]
    assert all(r["evidence_refs"] for r in recs)


def test_touched_ids_follow_evidence_overlap(brand):
    profile = brand.profile
    bc = profile["behavioral_contract"][0]
    ev = bc["evidence"][0]
    rec = {"type": "trim", "target": {"file": ev["file"], "lines": ev["lines"][:2]}}
    assert bc["id"] in touched_contract_ids(rec, profile)
    far = {"type": "trim", "target": {"file": ev["file"], "lines": [9000, 9001]}}
    assert bc["id"] not in touched_contract_ids(far, profile)
    desc = {"type": "sharpen_description", "target": {"file": "SKILL.md"}}
    assert touched_contract_ids(desc, profile) == []


def test_required_tests_always_nonempty_and_trigger_for_description():
    plan = {"contract_coverage": [{"contract_id": "BC-001", "cases": ["a", "b"]}]}
    assert required_tests({"type": "trim", "target": {"file": "x"}}, ["BC-001"], plan) == ["a", "b"]
    assert required_tests({"type": "trim", "target": {"file": "x"}}, [], plan) == ["all-cases"]
    assert "trigger-queries" in required_tests({"type": "sharpen_description", "target": {"file": "SKILL.md"}}, [], plan)


# ---- edits ----------------------------------------------------------------
def test_apply_edit_rules(tmp_path):
    (tmp_path / "SKILL.md").write_text("one\ntwo\ntwo\n")
    with pytest.raises(EditError):
        apply_edit(tmp_path, {"op": "replace", "file": "SKILL.md", "old_string": "two", "new_string": "x"})   # twice
    with pytest.raises(EditError):
        apply_edit(tmp_path, {"op": "replace", "file": "SKILL.md", "old_string": "zzz", "new_string": "x"})   # none
    with pytest.raises(EditError):
        apply_edit(tmp_path, {"op": "replace", "file": "../x", "old_string": "a", "new_string": "b"})
    with pytest.raises(EditError):
        apply_edit(tmp_path, {"op": "delete", "file": "SKILL.md"})
    apply_edit(tmp_path, {"op": "replace", "file": "SKILL.md", "old_string": "one", "new_string": "uno"})
    apply_edit(tmp_path, {"op": "create", "file": "references/r.md", "content": "hi"})
    with pytest.raises(EditError):
        apply_edit(tmp_path, {"op": "create", "file": "references/r.md", "content": "again"})
    assert (tmp_path / "SKILL.md").read_text().startswith("uno")


def test_contract_retention_reports_missing_quotes():
    prof = {"behavioral_contract": [
        {"id": "BC-001", "evidence": [{"file": "SKILL.md", "lines": [1], "quote": "Always ask for the square footage"}]},
        {"id": "BC-002", "evidence": [{"file": "SKILL.md", "lines": [2], "quote": "Never exceed three bullets"}]}]}
    r = contract_retention(prof, {"SKILL.md": "Always ask for the SQUARE footage first.\nOther."})
    assert r["quotes"] == 2 and r["missing"] == 1 and r["missing_quotes"][0]["contract_id"] == "BC-002"


class Fake:
    def __init__(self, replies):
        self.replies = list(replies)
        self.prompts = []
        self.budget = None

    def call_json(self, prompt, *, validate=None, **kw):
        self.prompts.append(prompt)
        o = self.replies.pop(0)
        if validate:
            validate(o)
        return o, None


def _skill(tmp_path):
    d = tmp_path / "demo"
    d.mkdir()
    long = "This paragraph is intentionally long and appears twice so the duplicate detector will flag it for trimming. " * 3
    (d / "SKILL.md").write_text(f"---\nname: demo\ndescription: Does a demo thing when asked about demos.\n---\n# Demo\n\nAsk for the address first.\n\n{long}\n\nMore.\n\n{long}\n")
    return d


def _profile(d):
    return {"schema_version": "1", "skill_name": "demo",
            "purpose": {"text": "p", "evidence": [{"file": "SKILL.md", "lines": [3], "quote": "Does a demo thing"}]},
            "triggers": [], "inputs": [], "outputs": [], "workflow_steps": [],
            "behavioral_contract": [{"id": "BC-001", "text": "asks address", "testable": True, "confidence": "high",
                                     "evidence": [{"file": "SKILL.md", "lines": [7], "quote": "Ask for the address first."}]}]}


def test_recommend_and_draft_end_to_end_with_fake_model(tmp_path):
    d = _skill(tmp_path)
    m, prof = build_manifest(d), _profile(d)
    plan = {"contract_coverage": [{"contract_id": "BC-001", "cases": ["asks-first"]}]}
    model_reply = {"decision": "trim", "decision_reason": "duplicate paragraph",
                   "recommendations": [{"type": "trim", "target": {"file": "nope.md", "lines": [1, 2]}, "rationale": "x", "risk": "low"}]}
    doc = recommend(d, m, prof, plan, Fake([model_reply]), "m", out_dir=tmp_path / "out")
    assert doc["decision"] == "trim"
    dup = next(r for r in doc["recommendations"] if r["rule"] == "duplicate_text")
    assert dup["draftable"] and dup["required_tests"]
    assert not any(r["rule"] == "model" for r in doc["recommendations"])   # target file did not exist, dropped

    text = (d / "SKILL.md").read_text()
    long = text.split("\n\n")[4].rstrip("\n")
    edit = {"edits": [{"rec": dup["id"], "op": "replace", "file": "SKILL.md", "old_string": "More.\n\n" + long, "new_string": "More."},
                      {"rec": "REC-999", "op": "replace", "file": "SKILL.md", "old_string": "nothing", "new_string": "x"}],
            "skipped": []}
    res = draft_revision(d, m, prof, doc, Fake([edit]), "m", tmp_path / "out")
    assert res["applied"] == [dup["id"]] and res["checks"]["passed_structure"]
    assert res["checks"]["tokens"]["body_tokens"]["delta"] < 0
    assert res["checks"]["contract_retention"]["missing"] == 0
    assert "-" in doc["recommendations"][0]["diff"] or dup["diff"]
    assert (tmp_path / "out" / "revised" / "demo" / "SKILL.md").exists()
    assert (d / "SKILL.md").read_text() == text   # original untouched


def test_failed_edit_rolls_back_whole_recommendation(tmp_path):
    d = _skill(tmp_path)
    m, prof = build_manifest(d), _profile(d)
    plan = {"contract_coverage": [{"contract_id": "BC-001", "cases": ["a"]}]}
    doc = recommend(d, m, prof, plan, Fake([{"recommendations": []}]), "m")
    rid = next(r["id"] for r in doc["recommendations"] if r["draftable"])
    edit = {"edits": [{"rec": rid, "op": "replace", "file": "SKILL.md", "old_string": "# Demo", "new_string": "# Demo!"},
                      {"rec": rid, "op": "replace", "file": "SKILL.md", "old_string": "does not exist", "new_string": "x"}]}
    res = draft_revision(d, m, prof, doc, Fake([edit]), "m", tmp_path / "out")
    assert res["applied"] == [] and res["rejected"][0]["rec"] == rid
    assert not (tmp_path / "out" / "revised").exists() or not any((tmp_path / "out" / "revised").rglob("SKILL.md"))


def test_removed_rationale_escalates_low_risk():
    from skill_analyzer.revise import escalate_if_rationale_removed
    rec = {"risk": "low"}
    escalate_if_rationale_removed(rec, "--- a/x\n+++ b/x\n-Do it this way because otherwise it breaks.\n+Do it this way.\n")
    assert rec["risk"] == "medium" and "risk_note" in rec and rec["removed_lines"] == 1
    rec2 = {"risk": "low"}
    escalate_if_rationale_removed(rec2, "--- a/x\n+++ b/x\n-A repeated line.\n+\n")
    assert rec2["risk"] == "low"
