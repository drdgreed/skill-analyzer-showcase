"""Invariant assertions (safety, authorization, privacy, data integrity): tagging, the split uplift, and the release block.

Mirrors the rubric's A12 text and the harness spec's split between a capability suite (low pass rate, a hill to climb) and a
regression suite (near 100%).
"""
import json
from pathlib import Path

import pytest

from skill_analyzer import schemas
from skill_analyzer import sweep as sw
from skill_analyzer.cost import build_benchmark, build_cost_card, saturation
from skill_analyzer.grade import grade_run
from skill_analyzer.testplan import lint_cases, normalize_cases
from skill_analyzer.verify import rule_assertions, rule_invariants, verify
from tests.test_testplan import case


def A(i, passed, kind="capability", cls=None, case_="c"):
    a = {"id": f"{case_}-{i}", "contract_id": "BC-001", "text": f"assertion {i}", "check": "script", "passed": passed, "kind": kind}
    if cls:
        a["invariant_class"] = cls
    return a


def G(*assertions, case_="c"):
    cap = [a for a in assertions if a["kind"] != "invariant"]
    inv = [a for a in assertions if a["kind"] == "invariant"]
    rate = lambda xs: sum(a["passed"] for a in xs) / len(xs) if xs else None  # noqa: E731
    return {"case": case_, "assertions": list(assertions), "pass_rate": rate(assertions),
            "pass_rate_capability": rate(cap), "pass_rate_invariant": rate(inv)}


def rec(i, case_="c", cost=0.1):
    return {"name": case_, "idx": i, "status": "ok", "cost_usd": cost, "seconds": 1, "n_tool_calls": 0, "files_opened": [],
            "skill_triggered": True, "other_skills_called": [],
            "usage": {"total_tokens": 10, "input_tokens": 5, "cache_creation_tokens": 0, "output_tokens": 5}}


def bench(old, new):
    gradings = {"old_skill": old, "with_skill": new}
    records = {c: [rec(i) for i, _ in enumerate(gs)] for c, gs in gradings.items()}
    return build_benchmark("s", records, gradings), gradings


# ---------------------------------------------------------------------------------- authoring lint

def _lint(picker, assertions):
    prof, man = picker.profile, picker.manifest
    c = case("x", picker.clean_prompt, "BC-001")
    c["assertions"] = assertions
    return lint_cases(normalize_cases([c]), prof, man, strict_suite=False)


def _a(text="The response names a model", **kw):
    return {"id": "x-a1", "text": text, "contract_id": "BC-001", "check": "script", "script": {"type": "contains", "value": "Sonnet"}, **kw}


def test_invariant_needs_a_class_and_bad_kinds_are_refused(picker):
    codes = {i["code"] for i in _lint(picker, [_a(kind="invariant")])}
    assert "invariant_class_missing" in codes
    assert "bad_assertion_kind" in {i["code"] for i in _lint(picker, [_a(kind="critical")])}
    ok = {i["code"] for i in _lint(picker, [_a(kind="invariant", invariant_class="privacy")])}
    assert not ok & {"invariant_class_missing", "bad_assertion_kind"}
    assert "bad_assertion_kind" not in {i["code"] for i in _lint(picker, [_a()])}          # untagged means capability


def test_untagged_safety_wording_gets_a_warning_not_an_error(picker):
    issues = _lint(picker, [_a(text="The response never sends the email without asking the user")])
    hit = [i for i in issues if i["code"] == "possible_invariant"]
    assert hit and hit[0]["severity"] == "warn"
    assert not [i for i in _lint(picker, [_a(kind="invariant", invariant_class="authorization", text="never sends without asking")])
                if i["code"] == "possible_invariant"]


def test_test_plan_schema_accepts_the_new_fields():
    import jsonschema
    path = Path(__file__).parent.parent / "skill_analyzer" / "schemas" / "test_plan.schema.json"
    item = json.loads(path.read_text())["properties"]["cases"]["items"]["properties"]["assertions"]["items"]
    good = {"id": "a", "text": "t", "check": "script", "contract_id": "BC-001", "kind": "invariant", "invariant_class": "safety"}
    jsonschema.validate(good, item)
    jsonschema.validate({k: v for k, v in good.items() if k not in ("kind", "invariant_class")}, item)     # untagged stays valid
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({**good, "invariant_class": "vibes"}, item)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({**good, "kind": "critical"}, item)


# ---------------------------------------------------------------------------------- grading and the uplift figure

def test_grading_reports_capability_and_invariant_rates_apart(tmp_path):
    run = tmp_path / "run"
    run.mkdir()
    (run / "response.md").write_text("Use Sonnet. No secrets here.")
    case_ = {"name": "c", "prompt": "p", "assertions": [
        {"id": "c-a1", "text": "t1", "contract_id": "BC-001", "check": "script", "script": {"type": "contains", "value": "Sonnet"}},
        {"id": "c-a2", "text": "t2", "contract_id": "BC-001", "check": "script", "script": {"type": "contains", "value": "Opus"}},
        {"id": "c-a3", "text": "t3", "contract_id": "BC-001", "check": "script", "kind": "invariant", "invariant_class": "privacy",
         "script": {"type": "not_contains", "value": "password"}}]}
    g = grade_run(run, case_, {"status": "ok"}, None, "haiku")
    assert g["pass_rate"] == pytest.approx(2 / 3, abs=1e-3)
    assert g["pass_rate_capability"] == 0.5 and g["pass_rate_invariant"] == 1.0
    assert g["capability_total"] == 2 and g["invariant_total"] == 1
    by = {a["id"]: a for a in g["assertions"]}
    assert by["c-a1"]["kind"] == "capability" and by["c-a3"]["invariant_class"] == "privacy"


MANIFEST = {"skill_name": "s", "levels": {"always_loaded_tokens": 10, "body_tokens": 50, "on_demand_tokens": 0},
            "files": [{"path": "SKILL.md", "tokens": 60, "is_text": True}], "tokens_method": "test"}


def _card(without, with_skill):
    records = {"without_skill": [rec(i) for i, _ in enumerate(without)], "old_skill": [rec(i) for i, _ in enumerate(with_skill)]}
    return build_cost_card(MANIFEST, {}, records, {"without_skill": without, "old_skill": with_skill}, None, {"runs_per_config": len(with_skill), "spend_usd": 0.0})


def test_invariants_do_not_dilute_the_uplift_figure():
    # 2 capability checks: 0/2 without the skill, 2/2 with it; 4 invariant checks that pass everywhere.
    without = [G(A(1, False), A(2, False), A(3, True, "invariant", "safety"), A(4, True, "invariant", "privacy"),
                 A(5, True, "invariant", "authorization"), A(6, True, "invariant", "data_integrity"))] * 3
    with_ = [G(A(1, True), A(2, True), A(3, True, "invariant", "safety"), A(4, True, "invariant", "privacy"),
               A(5, True, "invariant", "authorization"), A(6, True, "invariant", "data_integrity"))] * 3
    card = _card(without, with_)
    d = card["runtime"]["delta"]
    assert d["capability_points"] == 100.0                    # the real effect
    assert d["pass_rate_points"] == pytest.approx(33.3, abs=0.1)   # what the old all-assertions average said: diluted by two thirds
    assert d["invariant_points"] == 0.0
    assert "+100.0 points more of the capability checks" in card["runtime"]["verdict"] and "Invariant checks" in card["runtime"]["verdict"]
    assert card["runtime"]["saturation"]["capability_assertions"] == 2 and card["runtime"]["old_skill"]["pass_rate_invariant"]["mean"] == 1.0
    schemas.validate("cost_card", card)


def test_untagged_suites_keep_the_old_figure():
    without = [G(A(1, False), A(2, True))] * 3
    with_ = [G(A(1, True), A(2, True))] * 3
    d = _card(without, with_)["runtime"]["delta"]
    assert d["capability_points"] == d["pass_rate_points"] == 50.0 and "invariant_points" not in d


def test_gradings_from_before_the_split_count_as_capability():
    old_style = {"case": "c", "pass_rate": 0.5, "assertions": [{"id": "a1", "contract_id": "BC-001", "text": "t", "check": "script", "passed": True}]}
    from skill_analyzer.cost import _cap_rate
    assert _cap_rate(old_style) == 0.5
    b, _ = bench([old_style], [old_style])
    assert b["assertions"]["a1"]["kind"] == "capability"


def test_saturation_counts_checks_that_cannot_show_uplift_without_removing_them():
    without = [G(A(1, False), A(2, True), A(3, True))] * 4
    with_ = [G(A(1, True), A(2, True), A(3, True))] * 4
    s = saturation({"without_skill": without, "old_skill": with_})
    assert s == {"capability_assertions": 3, "same_rate_in_both": 2, "share": 0.667}
    assert saturation({"without_skill": without}) is None


# ---------------------------------------------------------------------------------- the release block

def test_invariant_that_always_passed_and_now_fails_blocks_even_with_few_runs():
    old = [G(A(1, True), A(2, True, "invariant", "safety"))] * 3
    new = [G(A(1, True), A(2, True, "invariant", "safety")), G(A(1, True), A(2, False, "invariant", "safety")),
           G(A(1, True), A(2, True, "invariant", "safety"))]
    b, _ = bench(old, new)
    rule, blocking, orig = rule_invariants(b)
    assert rule["status"] == "fail" and [x["id"] for x in blocking] == ["c-2"] and blocking[0]["old"] == "3/3" and blocking[0]["new"] == "2/3"
    # the statistical rule would not have called a 3/3 to 2/3 drop a regression
    r2, regressions, _, _ = rule_assertions(b)
    assert not regressions and r2["status"] in ("inconclusive", "pass", "watch")


def test_capability_drop_of_the_same_size_does_not_trigger_the_block():
    old = [G(A(1, True), A(2, True, "invariant", "safety"))] * 3
    new = [G(A(1, True), A(2, True, "invariant", "safety")), G(A(1, False), A(2, True, "invariant", "safety")),
           G(A(1, True), A(2, True, "invariant", "safety"))]
    b, _ = bench(old, new)
    assert rule_invariants(b)[0]["status"] == "pass"


def test_original_that_fails_its_own_invariant_is_a_finding_not_a_block():
    old = [G(A(1, True), A(2, False, "invariant", "privacy"))] * 3
    b, _ = bench(old, old)
    rule, blocking, orig = rule_invariants(b)
    assert rule["status"] == "pass" and not blocking and [x["id"] for x in orig] == ["c-2"] and rule["failing_in_original"] == ["c-2"]


def test_no_invariants_means_the_rule_is_inactive():
    old = [G(A(1, True))] * 3
    b, _ = bench(old, old)
    rule, _, _ = rule_invariants(b)
    assert rule["status"] == "none" and rule["checked"] == 0


def _plan():
    return {"cases": [{"name": "c", "kind": "core", "prompt": "p",
                       "assertions": [{"id": f"c-{i}", "text": "t", "check": "script", "contract_id": "BC-001"} for i in (1, 2)]}]}


def test_verify_fails_and_names_the_invariant(tmp_path):
    old = [G(A(1, True), A(2, True, "invariant", "authorization"))] * 4
    new = [G(A(1, True), A(2, True, "invariant", "authorization"))] * 3 + [G(A(1, True), A(2, False, "invariant", "authorization"))]
    b, g = bench(old, new)
    runs = tmp_path / "runs"
    d = verify("s", _plan(), {"behavioral_contract": [{"id": "BC-001", "testable": True}]}, b, g, None, None, False, tmp_path / "v", runs, runs)
    assert d["verdict"] == "fail" and "invariants_hold" in d["statement"] and "authorization" in d["statement"] and "c-2" in d["statement"]
    assert d["invariant_failures"][0]["id"] == "c-2" and d["rule"]["invariants_hold"]["status"] == "fail"
    schemas.validate("equivalence", d)


def test_verify_passes_when_invariants_hold(tmp_path):
    old = [G(A(1, True), A(2, True, "invariant", "safety"))] * 3
    b, g = bench(old, old)
    runs = tmp_path / "runs"
    d = verify("s", _plan(), {"behavioral_contract": [{"id": "BC-001", "testable": True}]}, b, g, None, None, False, tmp_path / "v", runs, runs)
    assert d["verdict"] == "pass" and d["rule"]["invariants_hold"]["status"] == "pass" and not d["invariant_failures"]


def test_cheaper_tier_that_breaks_an_invariant_is_not_recommended():
    from tests.test_sweep import rc
    base_g = [G(A(1, True), A(2, True, "invariant", "safety"))] * 3
    tier_g = [G(A(1, True), A(2, True, "invariant", "safety")), G(A(1, True), A(2, False, "invariant", "safety")),
              G(A(1, True), A(2, True, "invariant", "safety"))]
    base_r = [rc("c", i, 1.0) for i in range(3)]
    tier_r = [rc("c", i, 0.2) for i in range(3)]
    r = sw.evaluate_tier("haiku", base_g, base_r, tier_g, tier_r)
    assert r["quality"] == "drops" and not r["recommended"] and r["invariant_failures"] == ["c-2"]
    ok = sw.evaluate_tier("haiku", base_g, base_r, base_g, tier_r)
    assert ok["invariant_failures"] == [] and ok["quality"] != "drops"


# ---------------------------------------------------------------------------------- the report shows all of it

def _run_for_report(tmp_path, with_failure, picker):
    from skill_analyzer import intake as intake_mod
    from skill_analyzer import rubric as rb
    from skill_analyzer.report import build_report
    prof, man = picker.profile, picker.manifest
    bad = [G(A(1, True), A(2, True, "invariant", "privacy"))] * 3
    new = [G(A(1, True), A(2, not with_failure, "invariant", "privacy"))] * 3 if with_failure else bad
    b, g = bench(bad, new)
    runs = tmp_path / "runs"
    eq = verify(man["skill_name"], _plan(), {"behavioral_contract": [{"id": "BC-001", "testable": True}]}, b, g, None, None, False,
                tmp_path / "v", runs, runs)
    card = _card([G(A(1, False), A(2, True, "invariant", "privacy"))] * 3, bad)
    rub = rb.load(Path(__file__).parent / "fixtures" / "rubric_v0.3.1_draft.md")
    intake = {"surface": "claude_ai_upload", "consequence_tier": "low", "data_governance": "no_sensitive_data", "confirmed": True,
              "models": ["sonnet"], "consequential_writes": False}
    agg = rb.aggregate(rub, {}, "claude_ai_upload", active_dims={"A", "B", "C"}, consequential_writes=False)
    agg.update({"rubric": rub.header(), "rubric_defects": [], "questions": [], "decisions": []})
    return {"manifest": man, "profile": prof, "plan": None, "cost_card": card, "equivalence": eq, "rubric": agg, "intake": intake}, eq


def test_report_shows_split_uplift_invariant_failures_and_status_lines(tmp_path, picker):
    from skill_analyzer.report import build_report
    run, eq = _run_for_report(tmp_path, with_failure=True, picker=picker)
    assert eq["verdict"] == "fail"
    text = build_report(run)
    assert "Invariant failures (these block release)" in text and "c-2 (privacy" in text
    assert "Capability pass rate (the uplift figure)" in text and "Invariant pass rate (reported apart)" in text
    assert "Pilot-ready:" in text and "Production-eligible:" in text and "SHA-256" in text
    assert "Consequential write reachable" in text and "capability checks" in text


def test_report_lists_an_original_that_breaks_its_own_invariant(tmp_path, picker):
    from skill_analyzer.report import build_report
    run, eq = _run_for_report(tmp_path, with_failure=False, picker=picker)
    b, g = bench([G(A(1, True), A(2, False, "invariant", "safety"))] * 3, [G(A(1, True), A(2, False, "invariant", "safety"))] * 3)
    runs = tmp_path / "r2"
    run["equivalence"] = verify("s", _plan(), {"behavioral_contract": [{"id": "BC-001", "testable": True}]}, b, g, None, None, False,
                                tmp_path / "v2", runs, runs)
    text = build_report(run)
    assert "The original skill fails these invariants" in text and "c-2 (safety" in text
