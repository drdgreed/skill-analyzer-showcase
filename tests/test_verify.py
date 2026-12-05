import json
from pathlib import Path

from skill_analyzer.cost import build_benchmark
from skill_analyzer.verify import (fisher_lower, holm_reject, read_human_review, rule_assertions, rule_pass_rate,
                                   rule_trigger, verify)


def gr(case, passes, prefix="a"):
    return {"case": case, "pass_rate": sum(passes) / len(passes),
            "assertions": [{"id": f"{case}-{prefix}{i}", "contract_id": "BC-001", "text": "t", "check": "script", "passed": p}
                           for i, p in enumerate(passes)]}


def rec(case, i):
    return {"name": case, "idx": i, "status": "ok", "usage": {"total_tokens": 10}, "cost_usd": 0.1, "seconds": 1}


def bench(old, new):
    gradings = {"old_skill": old, "with_skill": new}
    records = {c: [rec(g["case"], i) for i, g in enumerate(gs)] for c, gs in gradings.items()}
    return build_benchmark("s", records, gradings), gradings


def _g(case, rates):
    return [{"case": case, "pass_rate": r} for r in rates]


def test_pass_rate_rule_states():
    old = _g("c", [1, 1, 1, 1, 1])
    assert rule_pass_rate(old, _g("c", [1, 1, 1, 1, 1]))["status"] == "pass"
    assert rule_pass_rate(old, _g("c", [.5] * 5))["status"] == "fail"                 # far outside chance
    r = rule_pass_rate(old, _g("c", [.8, 1, 1, 1, .8]))
    assert r["status"] == "inconclusive" and r["needs_more_runs"] == ["c"]          # lower, but chance could explain it
    assert rule_pass_rate(old, _g("c", [.8, 1, 1, 1, .8]), max_runs=5)["status"] == "watch"   # run limit reached
    assert rule_pass_rate(_g("c", [.9, 1, .8]), _g("c", [.95, 1, .9]))["status"] == "pass"


def test_pass_rate_rule_is_deterministic_and_stratified_by_case():
    old = _g("a", [1, 1, 1]) + _g("b", [0, 0, 0])
    new = _g("a", [1, 1, 1]) + _g("b", [0, 0, 0])
    assert rule_pass_rate(old, new) == rule_pass_rate(old, new)
    assert rule_pass_rate(old, new)["status"] == "pass"


def test_stable_assertion_regression_fails_even_when_mean_improves():
    old = [gr("c", [True, True, False])] * 6
    new = [gr("c", [False, True, True])] * 6   # a0 broke completely, a2 fixed: same mean
    b, _ = bench(old, new)
    rule, regs, unstable, base_fail = rule_assertions(b)
    assert rule["status"] == "fail" and [r["id"] for r in regs] == ["c-a0"] and regs[0]["p_value"] < 0.01
    assert [x["id"] for x in base_fail] == ["c-a2"] and base_fail[0]["now_passes"]


def test_small_drop_triggers_more_runs_not_failure():
    old = [gr("c", [True, True])] * 3
    new = [gr("c", [True, False]), gr("c", [True, True]), gr("c", [True, True])]   # one miss in three runs
    b, _ = bench(old, new)
    rule, regs, _, _ = rule_assertions(b)
    assert rule["status"] == "inconclusive" and rule["needs_more_runs"] == ["c"] and not regs
    rule, regs, _, _ = rule_assertions(b, max_runs=3)      # run limit reached: noise, not a failure
    assert rule["status"] == "pass" and rule["within_noise"] == 1


def test_borderline_after_correction_goes_to_watch_list_at_run_limit():
    # 10/10 vs 6/10 is p=0.043: below 0.05 alone, not significant once 13 tests are corrected for
    a = [True] * 10
    old = [{"case": "c", "pass_rate": 1.0, "assertions": [{"id": f"x{i}", "contract_id": "BC-001", "text": "t", "check": "script", "passed": True} for i in range(13)]}
           for _ in range(10)]
    new = [{"case": "c", "pass_rate": 1.0, "assertions": [{"id": f"x{i}", "contract_id": "BC-001", "text": "t", "check": "script",
                                                           "passed": not (i == 0 and k < 4)} for i in range(13)]} for k in range(10)]
    b, _ = bench(old, new)
    rule, regs, _, _ = rule_assertions(b)
    assert rule["status"] == "watch" and not regs and rule["watch"][0]["id"] == "x0"


def test_holm_correction():
    assert holm_reject([0.001, 0.04, 0.5], 3) == [True, False, False]
    assert holm_reject([0.012, 0.02], 2) == [True, True]


def test_fisher_matches_known_values():
    assert abs(fisher_lower(3, 3, 0, 3) - 0.05) < 1e-9 and abs(fisher_lower(2, 2, 1, 2) - 0.5) < 1e-9


def _t(p, r, n=10):
    blk = {"n": n, "precision": p, "recall": r}
    return {"overall": blk, "test": blk, "train": blk, "per_query": []}


def test_trigger_rule():
    assert rule_trigger(None, None, False)["status"] == "pass"
    assert rule_trigger(None, None, True)["status"] == "inconclusive"
    assert rule_trigger(_t(1.0, 1.0), _t(1.0, 0.9), True)["status"] == "fail"
    assert rule_trigger(_t(0.9, 0.9), _t(1.0, 0.9), True)["status"] == "pass"


def _plan(kind="script"):
    return {"cases": [{"name": "c", "kind": "core", "prompt": "p",
                       "assertions": [{"id": f"c-a{i}", "text": "t", "check": kind, "contract_id": "BC-001"} for i in range(2)]}]}


def _profile(testable=True):
    return {"behavioral_contract": [{"id": "BC-001", "testable": testable}]}


def test_verify_pass_fail_and_human_gate(tmp_path):
    old = [gr("c", [True, True])] * 3
    good, bad = [gr("c", [True, True])] * 3, [gr("c", [True, False])] * 6
    b, g = bench(old, good)
    runs = tmp_path / "runs"
    d = verify("s", _plan(), _profile(), b, g, None, None, False, tmp_path / "v1", runs, runs)
    assert d["verdict"] == "pass" and d["statement"].startswith("No regression detected in 3 runs across 1 cases")
    b, g = bench([gr("c", [True, True])] * 6, bad)
    d = verify("s", _plan(), _profile(), b, g, None, None, False, tmp_path / "v2", runs, runs)
    assert d["verdict"] == "fail" and d["assertion_regressions"]


def test_human_gate_needs_review_then_passes(tmp_path):
    old = [gr("c", [True, True])] * 3
    b, g = bench(old, old)
    runs = tmp_path / "runs"
    for cfg in ("old", "new"):
        (runs / cfg / "c" / "run-1").mkdir(parents=True)
        (runs / cfg / "c" / "run-1" / "response.md").write_text(f"{cfg} answer")
    out = tmp_path / "v"
    d = verify("s", _plan("model"), _profile(False), b, g, None, None, False, out, runs / "old", runs / "new")
    assert d["verdict"] == "needs_human" and d["judgment_review"] == "pending"
    packet = (out / "review_packet.md").read_text()
    assert "old answer" in packet and "new answer" in packet and "Response A" in packet
    key = json.loads((out / "review_key.json").read_text())["c"]
    # a reviewer who prefers the revised response, whichever side it landed on
    votes = {"c": "A_better" if key["A"] == "revised" else "B_better"}
    (out / "human_review.json").write_text(json.dumps(votes))
    assert read_human_review(out)["better"] == ["c"]
    d = verify("s", _plan("model"), _profile(False), b, g, None, None, False, out, runs / "old", runs / "new")
    assert d["verdict"] == "pass" and d["judgment_review"] == "done"
    worse = {"c": "B_better" if key["A"] == "revised" else "A_better"}
    (out / "human_review.json").write_text(json.dumps(worse))
    d = verify("s", _plan("model"), _profile(False), b, g, None, None, False, out, runs / "old", runs / "new")
    assert d["verdict"] == "fail"


def _prov(model, version="2.1.327"):
    return {"provenance": {"model": model, "claude_code_version": version, "settings_sha": "x"}}


def test_model_drift_makes_comparison_inconclusive(tmp_path):
    from skill_analyzer.verify import provenance_check
    old = [gr("c", [True, True])] * 3
    b, g = bench(old, old)
    runs = tmp_path / "runs"
    same = {"old_skill": [_prov("m-1")] * 3, "with_skill": [_prov("m-1")] * 3}
    drift = {"old_skill": [_prov("m-1")] * 3, "with_skill": [_prov("m-2")] * 3}
    assert provenance_check(same)["consistent"] and provenance_check(None) == {"checked": False}
    d = verify("s", _plan(), _profile(), b, g, None, None, False, tmp_path / "a", runs, runs, records=same)
    assert d["verdict"] == "pass" and d["provenance"]["models"] == ["m-1"]
    d = verify("s", _plan(), _profile(), b, g, None, None, False, tmp_path / "b", runs, runs, records=drift)
    assert d["verdict"] == "inconclusive" and "different model ids" in d["statement"]
    ver = {"old_skill": [_prov("m-1", "2.1.300")] * 3, "with_skill": [_prov("m-1", "2.1.327")] * 3}
    assert not provenance_check(ver)["consistent"]
