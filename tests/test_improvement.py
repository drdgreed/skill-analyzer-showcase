import json
import shutil
from pathlib import Path

import pytest

from skill_analyzer import improvement as imp
from skill_analyzer import rubric as rb
from skill_analyzer import rubric_recs
from skill_analyzer.config import init_root
from skill_analyzer.ingest import build_manifest
from skill_analyzer.pipeline import draft_selected, verify_with_escalation
from skill_analyzer.verify import _with_improvement
from tests.test_recommend import Fake, _profile

FIXTURE = Path(__file__).parent / "fixtures" / "rubric_v0.3.md"


def g(case, rate):
    return {"case": case, "pass_rate": rate, "assertions": [], "passed": 0, "total": 0}


def rec(name, cost=0.1):
    return {"name": name, "cost_usd": cost}


TGT = {"tid": "TGT-B1", "rubric_id": "B1", "rec": "REC-001", "cases": ["tgt-a", "tgt-b"]}


def test_split_results_keeps_targeted_cases_out_of_the_equivalence_rule():
    records = {"old_skill": [rec("core"), rec("tgt-a")]}
    gradings = {"old_skill": [g("core", 1.0), g("tgt-a", 0.0)]}
    (orec, ogr), (trec, tgr) = imp.split_results(records, gradings)
    assert [r["name"] for r in orec["old_skill"]] == ["core"] and [x["case"] for x in tgr["old_skill"]] == ["tgt-a"]
    assert [x["case"] for x in ogr["old_skill"]] == ["core"] and trec["old_skill"][0]["name"] == "tgt-a"


def runs(case, rates):
    return [g(case, r) for r in rates]


def test_improved_when_the_gain_is_large_and_not_chance():
    old = runs("tgt-a", [0, 0, 0, 0]) + runs("tgt-b", [0, 0.5, 0, 0])
    new = runs("tgt-a", [1, 1, 1, 1]) + runs("tgt-b", [1, 1, 1, 0.5])
    r = imp.evaluate_target(TGT, old, new)
    assert r["status"] == "improved" and r["gain"] > 0.5 and r["p_improved"] <= 0.1


def test_no_room_regression_inconclusive_and_no_evidence():
    full = runs("tgt-a", [1, 1, 1]) + runs("tgt-b", [1, 1, 1])
    assert imp.evaluate_target(TGT, full, full)["status"] == "no_room_to_improve"
    half = runs("tgt-a", [0.5, 0.5, 0.5, 0.5]) + runs("tgt-b", [0.5, 0.5, 0.5, 0.5])
    worse = runs("tgt-a", [0, 0, 0, 0]) + runs("tgt-b", [0, 0, 0, 0])
    assert imp.evaluate_target(TGT, half, worse)["status"] == "regression_on_target"
    assert imp.evaluate_target(TGT, half, half, max_runs=4)["status"] == "no_evidence_of_improvement"
    few = imp.evaluate_target(TGT, runs("tgt-a", [0]), runs("tgt-a", [1]))
    assert few["status"] == "inconclusive" and few["needs_more_runs"] == ["tgt-a"]
    assert imp.evaluate_target(TGT, [], [])["status"] == "not_testable"


def test_overall_status_and_cost_check():
    old = runs("tgt-a", [0] * 4) + runs("tgt-b", [0] * 4)
    new = runs("tgt-a", [1] * 4) + runs("tgt-b", [1] * 4)
    ev = imp.evaluate({"targets": [TGT]}, old, new, [rec("core", 0.10)] * 3, [rec("core", 0.20)] * 3, 1.5)
    assert ev["overall"] == "improved" and ev["cost"]["exceeded"] is True and ev["cost"]["ratio"] == 2.0


def test_verdict_folding():
    ok = {"overall": "improved", "cost": {"ratio": 1.1, "limit": 1.5, "exceeded": False}}
    assert _with_improvement("pass", "No regression.", ok)[0] == "pass"
    assert _with_improvement("pass", "x", {**ok, "overall": "not_shown"})[0] == "needs_human"
    assert _with_improvement("pass", "x", {**ok, "cost": {"ratio": 2, "limit": 1.5, "exceeded": True}})[0] == "needs_human"
    v, s = _with_improvement("pass", "x", {**ok, "overall": "regression_on_target"})
    assert v == "fail" and "worse" in s
    assert _with_improvement("fail", "x", {**ok, "overall": "not_shown"})[0] == "fail"
    assert _with_improvement("inconclusive", "x", ok)[0] == "inconclusive"


def _manifest_profile(tmp_path):
    d = tmp_path / "demo"
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text("---\nname: demo\ndescription: Use when asked about demos.\n---\n# Demo\n\nAsk for the address first.\n\nLook up the owner and report it.\n")
    return d, build_manifest(d), _profile(d)


def case(name, cid, **kw):
    return {"name": name, "kind": "edge", "prompt": "My landlord sent a note about the unit on 4th street. Who owns it?", "uses_connectors": False,
            "standins": [], "input_files": [], "assertions": [
                {"id": f"{name}-a1", "text": "says the owner is unknown", "contract_id": cid, "check": "script",
                 "script": {"type": "contains", "value": "Unknown", "target": "response"}}], **kw}


def test_lint_requires_one_target_per_case_no_connectors_and_a_case_per_target(tmp_path):
    d, m, prof = _manifest_profile(tmp_path)
    t2 = [{**TGT}, {"tid": "TGT-B2", "rubric_id": "B2", "rec": "REC-002", "check": "x", "cases": []}]
    t2[0]["check"] = "Every factual step says what to do when evidence is missing."
    good = case("tgt-ok", "TGT-B1")
    mixed = case("tgt-mixed", "TGT-B1")
    mixed["assertions"].append({**mixed["assertions"][0], "id": "tgt-mixed-a2", "contract_id": "BC-001"})
    conn = case("tgt-conn", "TGT-B1", uses_connectors=True)
    codes = {(i["code"], i["case"]) for i in imp.lint([good, mixed, conn], t2, prof, m) if i["severity"] == "error"}
    assert ("one_target_per_case", "tgt-mixed") in codes and ("no_connectors", "tgt-conn") in codes
    assert ("target_without_case", None) in codes and not any(c[1] == "tgt-ok" for c in codes)


def test_generate_drops_bad_cases_prefixes_names_and_records_targets(tmp_path):
    d, m, prof = _manifest_profile(tmp_path)
    t = [{**TGT, "title": "Abstention", "check": "Every factual step says what to do when evidence is missing.", "cases": []}]
    leaky = case("leaky", "TGT-B1")
    leaky["prompt"] = "Use the demo skill to find the owner."
    fake = Fake([{"cases": [case("a", "TGT-B1"), leaky]}, {"cases": [case("b", "TGT-B1")]}])
    plan = imp.generate(t, prof, m, fake, "m", repair_rounds=1)
    names = [c["name"] for c in plan["cases"]]
    assert names == ["tgt-a", "tgt-b"] and all(c["target"] == "TGT-B1" for c in plan["cases"])
    assert plan["targets"][0]["cases"] == ["tgt-a", "tgt-b"] and plan["repair_rounds"] == 1
    assert "never shown" not in fake.prompts[0] and "diff" not in fake.prompts[0].lower().split("targets")[0][-200:]


def test_improving_items_become_draftable_recommendations(tmp_path):
    mini = rb.load(FIXTURE)
    agg = {"items": [{"id": "B1", "status": "scored", "score": 0, "method": "model", "finding": "No abstention rule.", "evidence": []}],
           "gate_failed": []}
    _, m, _ = _manifest_profile(tmp_path)
    doc = rubric_recs.build(mini, agg, {"decision": "keep", "recommendations": []}, m, {})
    r = doc["recommendations"][0]
    assert r["draftable"] and r["class"] == "improving" and r["type"] == "add_section" and "targeted-cases" in r["required_tests"]


def test_draft_selected_writes_targeted_plan_blind_to_the_edit_and_clears_old_runs(tmp_path):
    d, m, prof = _manifest_profile(tmp_path)
    prof["verification"] = {"ok": 1, "relocated": 0, "checked": 1}
    run_dir = tmp_path / "run"
    (run_dir / "measure" / "old_skill" / "tgt-stale" / "run-1").mkdir(parents=True)
    (run_dir / "measure" / "old_skill" / "core" / "run-1").mkdir(parents=True)
    (run_dir / "manifest.json").write_text(json.dumps(m))
    (run_dir / "profile.json").write_text(json.dumps(prof))
    mini = rb.load(FIXTURE)
    agg = {"items": [{"id": "B1", "status": "scored", "score": 0, "method": "model", "finding": "No abstention rule.", "evidence": []}],
           "gate_failed": []}
    recs = rubric_recs.build(mini, agg, {"decision": "keep", "recommendations": []}, m, {})
    recs["recommendations"][0]["draftable"] = True
    (run_dir / "recommendations.json").write_text(json.dumps(recs))
    cfg = init_root(tmp_path / "root")
    cfg.exact_token_counts = False
    shutil.copy(FIXTURE, cfg.rubric_file)
    edit = {"edits": [{"rec": "REC-001", "op": "replace", "file": "SKILL.md", "old_string": "Look up the owner and report it.",
                       "new_string": "Look up the owner and report it. If the record does not name an owner, write Unknown; do not guess."}], "skipped": []}
    fake = Fake([edit, {"cases": [case("a", "TGT-B1")]}])
    fake.budget = type("B", (), {"spent": 0.0, "cap": None})()
    rev = draft_selected(cfg, run_dir, d, ["B1"], False, fake, progress=lambda *_: None)
    assert rev["applied"] == ["REC-001"] and rev["targeted"]["cases"] == 1
    plan = imp.load(run_dir)
    assert plan["cases"][0]["name"] == "tgt-a" and plan["targets"][0]["rec"] == "REC-001"
    gen_prompt = fake.prompts[1]
    assert "If the record does not name an owner" not in gen_prompt        # the edit text never reaches the case writer
    assert "Every factual step says what to do when evidence is missing" in gen_prompt
    assert not (run_dir / "measure" / "old_skill" / "tgt-stale").exists() and (run_dir / "measure" / "old_skill" / "core").exists()


def test_merge_plans_and_names():
    plan = {"cases": [{"name": "core"}], "runs": {"per_config": 3}}
    t = {"cases": [{"name": "tgt-a"}]}
    assert [c["name"] for c in imp.merge_plans(plan, t)["cases"]] == ["core", "tgt-a"]
    assert imp.merge_plans(plan, None) is plan and imp.targeted_names(t) == ["tgt-a"] and imp.targeted_names(None) == []


def _write_run(out, config, case, i, passes, cost=0.1):
    d = out / config / case / f"run-{i}"
    d.mkdir(parents=True, exist_ok=True)
    (d / "run.json").write_text(json.dumps({"name": case, "idx": i, "status": "ok", "usage": {"total_tokens": 10}, "cost_usd": cost, "seconds": 1,
                                            "model": "m", "claude_code_version": "1"}))
    (d / "grading.json").write_text(json.dumps({
        "case": case, "pass_rate": sum(passes) / len(passes), "passed": sum(passes), "total": len(passes),
        "assertions": [{"id": f"{case}-a{k}", "contract_id": "TGT-B1" if case.startswith("tgt-") else "BC-001", "text": "t", "check": "script", "passed": p}
                       for k, p in enumerate(passes)]}))


def _escalation(tmp_path, with_tgt, with_core=(True,), cost_new=0.1):
    out = tmp_path / "measure"
    for i in range(1, 5):
        _write_run(out, "old_skill", "core", i, [True])
        _write_run(out, "with_skill", "core", i, list(with_core), cost_new)
        _write_run(out, "old_skill", "tgt-a", i, [False])
        _write_run(out, "with_skill", "tgt-a", i, [with_tgt])
    plan = {"cases": [{"name": "core", "assertions": [{"id": "core-a0", "check": "script"}]}], "runs": {"per_config": 4}}
    prof = {"behavioral_contract": [{"id": "BC-001", "text": "x", "testable": True}]}
    targeted = {"targets": [{**TGT, "cases": ["tgt-a"]}], "cases": [{"name": "tgt-a", "assertions": [{"id": "tgt-a-a0", "check": "script"}]}]}
    cfg = init_root(tmp_path / "root")
    fake = type("C", (), {"budget": type("B", (), {"spent": 0.0, "cap": None})()})()
    return verify_with_escalation(cfg, "demo", plan, prof, {}, out, fake, 4, None, None, False, None, [], lambda *_: None,
                                  verify_dir=tmp_path / "verify", targeted=targeted)


def test_escalation_path_keeps_targeted_cases_out_of_equivalence_but_in_the_verdict(tmp_path):
    doc = _escalation(tmp_path / "a", True)
    assert doc["cases"] == 1 and doc["improvement"]["overall"] == "improved" and doc["verdict"] == "pass"
    doc = _escalation(tmp_path / "b", False)                  # the added instruction did nothing: harmless but unproven
    assert doc["verdict"] == "needs_human" and doc["improvement"]["overall"] in {"inconclusive", "not_shown"}
    doc = _escalation(tmp_path / "c", True, cost_new=0.3)       # helps but triples the cost of the original cases
    assert doc["verdict"] == "needs_human" and doc["improvement"]["cost"]["exceeded"]


# ---------------------------------------------------------------------------------- calibration

def test_spearman_and_minimum_n(tmp_path):
    from skill_analyzer import calibration as cal
    assert cal.spearman([1, 2, 3, 4, 5], [10, 20, 30, 40, 50]) == 1.0
    assert cal.spearman([1, 2, 3, 4, 5], [5, 4, 3, 2, 1]) == -1.0
    assert cal.spearman([1, 1, 1], [1, 2, 3]) is None
    rows = [{"rubric_percent": 10 * i, "uplift_points": i} for i in range(4)]
    c = next(x for x in cal.correlations(rows) if x["outcome"] == "uplift_points")
    assert c["n"] == 4 and c["spearman"] is None and "not reported" in c["note"]
    rows.append({"rubric_percent": 90, "uplift_points": 9})
    assert next(x for x in cal.correlations(rows) if x["outcome"] == "uplift_points")["spearman"] == 1.0


def test_calibration_export_reads_a_finished_run(tmp_path):
    from skill_analyzer import calibration as cal
    cfg = init_root(tmp_path / "root")
    run = tmp_path / "run"
    (run / "measure").mkdir(parents=True)
    (run / "rubric_scores.json").write_text(json.dumps({
        "overall_percent": 44.4, "coverage": 0.29, "verdict": "Needs work", "provisional": True, "gate_failed": [], "rubric": {"version": "0.3"},
        "dimensions": {"A": {"percent": 48.1}}, "with_advisory": {"overall_percent": 44.0},
        "items": [{"id": "A1b", "title": "t", "weight": 1, "status": "scored", "score": 2, "method": "static"}]}))
    pr = lambda m: {"pass_rate": {"mean": m}, "cost_usd": {"mean": 0.2 if m > .5 else 0.1}}   # noqa: E731
    (run / "measure" / "cost_card.json").write_text(json.dumps({
        "runtime": {"without_skill": pr(0.4), "old_skill": pr(0.9)}, "measurement": {"runs_per_config": 3},
        "triggering": {"overall": {"precision": 1.0, "recall": 0.8, "n": 20}}}))
    (run / "intake.json").write_text(json.dumps({"surface": "claude_code", "consequence_tier": "low"}))
    lib = cfg.library_dir / "demo"
    lib.mkdir(parents=True)
    (lib / "meta.json").write_text(json.dumps({"run_dir": str(run)}))
    s = cal.export(cfg, tmp_path / "out")
    assert s["skills"] == 1
    csv_text = (tmp_path / "out" / "calibration_skills.csv").read_text()
    assert "demo" in csv_text and "50.0" in csv_text and "2.0" in csv_text and "dim_A" in csv_text
    assert "not reported" in (tmp_path / "out" / "calibration.md").read_text()
    assert "A1b" in (tmp_path / "out" / "calibration_items.csv").read_text()
