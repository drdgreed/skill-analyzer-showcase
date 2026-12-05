import json
from pathlib import Path

import pytest

from skill_analyzer.checks import CheckSpecError, run_check, validate_spec
from skill_analyzer.ingest import build_manifest
from skill_analyzer.testplan import (build_test_plan, leaks, leak_terms, lint_cases, lint_queries,
                                     normalize_cases, sizes, split_queries)


# ---- checks -------------------------------------------------------------
def test_text_checks():
    assert run_check({"type": "contains", "value": "Trade-off"}, "the trade-off is x")[0]
    assert not run_check({"type": "not_contains", "value": "Haiku"}, "use Haiku")[0]
    assert run_check({"type": "regex", "value": r"^model:\s+sonnet"}, "x\nModel: Sonnet")[0]
    assert run_check({"type": "max_words", "value": 5}, "one two three")[0]
    assert not run_check({"type": "max_words", "value": 2}, "one two three")[0]
    assert run_check({"type": "max_lines", "value": 2}, "a\n\nb\n")[0]


def test_file_checks(tmp_path):
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "tracker.csv").write_text("a,b\n1,2")
    assert run_check({"type": "file_exists", "value": "out/*.csv"}, "", tmp_path)[0]
    assert run_check({"type": "no_file", "value": "*.xlsx"}, "", tmp_path)[0]
    assert run_check({"type": "contains", "value": "1,2", "target": "file:out/*.csv"}, "", tmp_path)[0]
    assert not run_check({"type": "contains", "value": "x", "target": "file:nothing/*"}, "", tmp_path)[0]


@pytest.mark.parametrize("spec", [
    {"type": "exec", "value": "rm -rf /"},
    {"type": "regex", "value": "(a+)+$"},
    {"type": "regex", "value": "("},
    {"type": "max_words", "value": "5"},
    {"type": "contains", "value": ""},
    {"type": "contains", "value": "x", "target": "elsewhere"},
    {"type": "file_exists", "value": "../secret"},
])
def test_unsafe_or_bad_specs_rejected(spec):
    with pytest.raises(CheckSpecError):
        validate_spec(spec)


# ---- lint ---------------------------------------------------------------
def case(name, prompt, bc, kind="core", check="script", script=None, text="The response names one recommended option explicitly", answer="the", **kw):
    a = {"id": f"{name}-a1", "text": text, "contract_id": bc, "check": check}
    if check == "script":
        a["script"] = script or {"type": "contains", "value": answer}
    return {"name": name, "kind": kind, "prompt": prompt, "assertions": [a], **kw}


def test_prompt_leaks_detected(picker):
    """Runs on the invented chart-picker skill."""
    terms = leak_terms(picker.manifest)
    assert picker.name in terms
    assert leaks(f"use the {picker.name} skill for this", terms)
    assert leaks("which skill should I pick", terms)
    assert not leaks(picker.clean_prompt, terms)


def test_lint_flags_coverage_leak_vague_and_missing_kinds(picker):
    prof, man = picker.profile, picker.manifest
    cases = normalize_cases([
        case("a", f"use {picker.name} on this", "BC-001", text=picker.assertion, answer=picker.answer),
        case("b", "which one for my deck?", "BC-999", text=picker.assertion, answer=picker.answer),
        case("c", "what should i run this on", "BC-002", check="model", text=picker.assertion),
    ])
    cases[2]["assertions"][0]["text"] = "The answer is helpful"
    codes = {i["code"] for i in lint_cases(cases, prof, man)}
    assert {"prompt_leak", "unknown_contract_id", "vague_assertion", "uncovered_contract", "no_near_miss"} <= codes


def test_normalize_fixes_names_and_ids():
    cs = normalize_cases([{"name": "My Case!", "assertions": [{"id": "x"}, {"id": "x"}]},
                          {"name": "my case", "assertions": []}])
    assert cs[0]["name"] == "my-case" and cs[1]["name"] == "my-case-2"
    assert len({a["id"] for a in cs[0]["assertions"]}) == 2


def test_split_is_stratified_and_deterministic():
    qs = [{"query": f"q{i}", "should_trigger": i % 2 == 0} for i in range(20)]
    b = [q["split"] for q in split_queries(json.loads(json.dumps(qs)))]
    a = [q["split"] for q in split_queries(qs)]
    assert a == b
    for cls in (True, False):
        g = [q["split"] for q in qs if q["should_trigger"] is cls]
        assert g.count("test") == 4 and g.count("train") == 6


def test_query_lint(picker):
    man = picker.manifest
    qs = [{"query": f"ask {picker.name}", "should_trigger": True}] * 2
    codes = {i["code"] for i in lint_queries(qs, man)}
    assert {"query_leak", "duplicate_query", "query_balance"} <= codes


def test_sizes_scale(picker):
    n, near = sizes(picker.profile)
    assert 8 <= n <= 16 and near >= 2


# ---- end to end with a fake model ----------------------------------------
class Fake:
    def __init__(self, replies):
        self.replies, self.prompts = list(replies), []

    def call_json(self, prompt, *, validate=None, **kw):
        self.prompts.append(prompt)
        o = self.replies.pop(0)
        if validate:
            validate(o)
        return o, None


def test_repair_round_fills_coverage(picker, tmp_path):
    prof, man = picker.profile, picker.manifest
    testable = [c["id"] for c in prof["behavioral_contract"] if c["testable"]]
    kw = dict(text=picker.assertion, answer=picker.answer)
    first = {"cases": [case("c1", picker.q1, testable[0], **kw),
                       case("c2", picker.q2, testable[1], kind="near_miss", **kw),
                       case("c3", picker.q3, testable[2], kind="edge", **kw)]}
    repair = {"cases": [case(f"x{i}", picker.ask(i), bc, **kw) for i, bc in enumerate(testable[3:])]}
    qs = {"queries": [{"query": f"q{i}", "should_trigger": i % 2 == 0, "near_miss_of": "x" if i % 2 else None} for i in range(20)]}
    fake = Fake([first, repair, qs])
    plan, queries = build_test_plan(prof, man, fake, "m", out_dir=tmp_path)
    assert plan["repair_rounds"] == 1
    assert not [i for i in plan["lint"] if i["severity"] == "error"], plan["lint"]
    assert all(c["cases"] for c in plan["contract_coverage"])
    assert "uncovered_contract" in fake.prompts[1] and "PREVIOUS SUITE" in fake.prompts[1]
    assert (tmp_path / "test_plan.json").exists() and len(queries) == 20
    assert {q["split"] for q in queries} == {"train", "test"}
