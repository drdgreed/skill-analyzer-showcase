import json

import pytest

from skill_analyzer import pipeline, sweep as sw
from skill_analyzer.config import init_root
from skill_analyzer.rubric_checks import CHECKS, Ctx
from tests.test_improvement import _manifest_profile, _write_run
from tests.test_recommend import Fake


def gr(case, passes):
    return {"case": case, "pass_rate": sum(passes) / len(passes),
            "assertions": [{"id": f"{case}-a{i}", "contract_id": "BC-001", "text": "t", "check": "script", "passed": p} for i, p in enumerate(passes)]}


def rc(case, i, cost):
    return {"name": case, "idx": i, "status": "ok", "usage": {"total_tokens": 100}, "cost_usd": cost, "seconds": 1}


def side(passes_by_run, cost):
    g = [gr("c", p) for p in passes_by_run]
    return g, [rc("c", i, cost) for i in range(len(g))]


def test_tier_order_and_candidates():
    order = ["haiku", "sonnet", "opus"]
    assert sw.candidate_tiers(order, "sonnet") == ["haiku"]
    assert sw.candidate_tiers(order, "sonnet", include_higher=True) == ["haiku", "opus"]
    assert sw.candidate_tiers(order, "haiku") == []
    assert sw.candidate_tiers(order, "sonnet", only=["haiku", "sonnet"]) == ["haiku"]
    assert sw.baseline_tier({"executor": "claude-sonnet-5"}, order, "claude-sonnet-5") is None
    assert sw.baseline_tier({"sonnet": "claude-sonnet-5"}, order, "claude-sonnet-5") == "sonnet"


def test_cheaper_tier_recommended_only_when_quality_holds_and_it_saves():
    bg, br = side([[True, True]] * 4, 0.20)
    hg, hr = side([[True, True]] * 4, 0.05)
    r = sw.evaluate_tier("haiku", bg, br, hg, hr)
    assert r["quality"] == "holds" and r["recommended"] and r["saving"] == 0.75 and r["cost_ratio"] == 0.25
    dg, dr = side([[False, False]] * 4, 0.05)
    r = sw.evaluate_tier("haiku", bg, br, dg, dr)
    assert r["quality"] == "drops" and not r["recommended"]
    sg, sr = side([[True, True]] * 4, 0.19)
    r = sw.evaluate_tier("haiku", bg, br, sg, sr)
    assert r["quality"] == "holds" and not r["recommended"] and "below 10%" in r["note"]
    assert sw.evaluate_tier("haiku", bg, br, [], [])["quality"] == "not_tested"
    one_g, one_r = side([[True, True]], 0.01)
    r = sw.evaluate_tier("haiku", one_g, one_r, one_g, one_r)          # a single run each is not evidence
    assert r["quality"] == "inconclusive" and not r["recommended"] and r["needs_more_runs"] == ["c"] and "at least 3" in r["note"]


def test_recommendation_and_cheapest_holding():
    bg, br = side([[True, True]] * 4, 0.20)
    hg, hr = side([[True, True]] * 4, 0.05)
    res = [sw.evaluate_tier("haiku", bg, br, hg, hr)]
    doc = sw.build_sweep("sonnet", "m", ["haiku"], res, ["haiku", "sonnet", "opus"], 4, 1.0)
    rec = sw.recommendation(doc)
    assert rec["type"] == "model_tier" and rec["rule"] == "model_tier_sweep" and "75%" in rec["rationale"] and not rec["draftable"]
    assert doc["cheapest_tier_where_quality_held"] == "haiku"
    res[0]["recommended"] = False
    assert sw.recommendation({**doc, "results": res}) is None


def _ctx(tmp_path, sweep, models):
    d, m, _ = _manifest_profile(tmp_path)
    return Ctx(d, m, {"SKILL.md": "x"}, {}, {"models": models, "surface": "claude_code"}, "claude_code", {}, {"sweep": sweep} if sweep else {})


def test_a13_and_c6_use_measured_sweep_and_stop_at_two(tmp_path):
    order = ["haiku", "sonnet", "opus"]
    base = {"baseline": {"tier": "sonnet"}, "order": order, "runs_per_case": 3, "cheapest_tier_where_quality_held": "haiku",
            "results": [{"tier": "haiku", "quality": "holds"}, {"tier": "opus", "quality": "holds"}]}
    a = CHECKS["A13"](_ctx(tmp_path / "a", base, ["sonnet"]))
    assert a["score"] == 2 and a["method"] == "measured" and "effort not varied" in a["evidence"][0]
    c = CHECKS["C6"](_ctx(tmp_path / "b", base, ["sonnet"]))
    assert c["score"] == 1 and "cheaper model held" in c["finding"]
    c = CHECKS["C6"](_ctx(tmp_path / "c", {**base, "cheapest_tier_where_quality_held": "sonnet"}, ["sonnet"]))
    assert c["score"] == 2
    only2 = {**base, "results": [{"tier": "haiku", "quality": "holds"}]}
    assert CHECKS["A13"](_ctx(tmp_path / "d", only2, ["sonnet"]))["score"] == 1
    assert CHECKS["A13"](_ctx(tmp_path / "e", None, ["sonnet"]))["status"] == "not_assessed"


def test_sweep_run_end_to_end_with_stubbed_runs(tmp_path, monkeypatch):
    d, m, prof = _manifest_profile(tmp_path)
    prof["verification"] = {"ok": 1, "relocated": 0, "checked": 1}
    run_dir = tmp_path / "run"
    out = run_dir / "measure"
    plan = {"cases": [{"name": "core", "assertions": [{"id": "core-a0", "check": "script"}]}], "runs": {"per_config": 3}}
    for i in range(1, 4):
        _write_run(out, "old_skill", "core", i, [True], 0.20)
    run_dir.mkdir(exist_ok=True)
    (run_dir / "manifest.json").write_text(json.dumps(m))
    (run_dir / "profile.json").write_text(json.dumps(prof))
    (run_dir / "test_plan.json").write_text(json.dumps(plan))
    (out / "cost_card.json").write_text(json.dumps({"runtime": {"verdict": "v"}, "drivers": [], "files": [], "static": {}, "triggering": None,
                                                         "measurement": {"runs_per_config": 3, "limitations": [], "spend_usd": 0.0}}))
    (run_dir / "recommendations.json").write_text(json.dumps({"decision": "keep", "recommendations": []}))
    cfg = init_root(tmp_path / "root")
    cfg.tiers = {"haiku": "claude-haiku-x", "sonnet": "claude-sonnet-x", "opus": "claude-opus-x", "executor": "claude-sonnet-x"}
    seen = {}

    def fake_run_cases(cfg_, skill, plan_, wraps, out_, claude, configs, runs, only_cases=None, progress=None, live=False, models=None):
        seen.update(configs=configs, models=models)
        for c in configs:
            for i in range(1, runs + 1):
                _write_run(out_, c, "core", i, [True], 0.04)
        return {}, {}

    monkeypatch.setattr(pipeline, "run_cases", fake_run_cases)
    fake = type("C", (), {"budget": type("B", (), {"spent": 0.0, "cap": None})()})()
    doc = pipeline.sweep_run(cfg, run_dir, d, None, fake, progress=lambda *_: None)
    assert seen["configs"] == ("tier-haiku",) and seen["models"] == {"tier-haiku": "claude-haiku-x"}
    assert doc["results"][0]["recommended"] and doc["baseline"]["tier"] == "sonnet"
    recs = json.loads((run_dir / "recommendations.json").read_text())["recommendations"]
    assert [r["type"] for r in recs] == ["model_tier"] and recs[0]["id"] == "REC-001"
    assert "## Cheaper models" in (run_dir / "report.md").read_text()
    pipeline.sweep_run(cfg, run_dir, d, None, fake, progress=lambda *_: None)          # rerun replaces, never duplicates
    assert len(json.loads((run_dir / "recommendations.json").read_text())["recommendations"]) == 1


def test_sweep_refuses_when_baseline_is_already_cheapest(tmp_path):
    d, m, prof = _manifest_profile(tmp_path)
    run_dir = tmp_path / "run"
    out = run_dir / "measure"
    out.mkdir(parents=True)
    (run_dir / "manifest.json").write_text(json.dumps(m))
    (run_dir / "test_plan.json").write_text(json.dumps({"cases": [], "runs": {"per_config": 3}}))
    (out / "cost_card.json").write_text(json.dumps({"measurement": {"runs_per_config": 3}}))
    cfg = init_root(tmp_path / "root")
    cfg.tiers = {"haiku": "h", "sonnet": "s", "opus": "o", "executor": "h"}
    fake = type("C", (), {"budget": type("B", (), {"spent": 0.0, "cap": None})()})()
    with pytest.raises(RuntimeError, match="already the cheapest"):
        pipeline.sweep_run(cfg, run_dir, d, None, fake, progress=lambda *_: None)
