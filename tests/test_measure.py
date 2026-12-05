import json
from pathlib import Path

from skill_analyzer.cost import build_benchmark, stat, trigger_summary
from skill_analyzer.grade import grade_run
from skill_analyzer.guard import decide
from skill_analyzer.runner import parse_stream, usage_summary

FIX = Path(__file__).parent / "fixtures"


def test_parse_real_stream():
    t = parse_stream((FIX / "stream_skill_call.jsonl").read_text())
    assert t.skill_calls == ["skill-under-test:spike-greeter"]
    assert "skill-under-test:spike-greeter" in t.skills_listed
    assert t.result["type"] == "result"
    u = usage_summary(t.result)
    assert u["total_tokens"] == u["input_tokens"] + u["cache_creation_tokens"] + u["cache_read_tokens"] + u["output_tokens"] > 0
    assert all(json.loads(l).get("type") != "stream_event" for l in t.lines)


def test_files_opened_detected(tmp_path):
    wrap = tmp_path / "w"
    line = json.dumps({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": "1", "name": "Read", "input": {"file_path": f"{wrap}/skills/ex-x/references/a.md"}}]}})
    t = parse_stream(line, wrap)
    assert t.files_opened == ["ex-x/references/a.md"]


def test_stat():
    assert stat([]) is None
    s = stat([1, 2, 3])
    assert s["mean"] == 2 and s["min"] == 1 and s["max"] == 3 and s["n"] == 3


def test_guard_policy():
    live = lambda t: decide(t, {}, "/w", [], True)       # noqa: E731 - a skill cleared for live connectors
    assert not live("mcp__X__outlook_send_mail")[0]
    assert not live("mcp__X__outlook_create_draft")[0]
    assert not live("mcp__X__mystery_tool")[0]
    assert live("mcp__X__sharepoint_search")[0]
    assert live("mcp__X__teams_list_chats")[0]
    assert not decide("mcp__X__sharepoint_search", {}, "/w")[0]    # not cleared: no live connector at all
    assert not decide("Write", {"file_path": "/etc/passwd"}, "/w")[0]
    assert not decide("Write", {"file_path": "/w/../etc/passwd"}, "/w")[0]
    assert decide("Write", {"file_path": "/w/out.txt"}, "/w")[0]
    assert not decide("Bash", {"command": "sudo rm -rf /"}, "/w")[0]
    assert decide("Bash", {"command": "python3 script.py input.csv"}, "/w")[0]


def test_trigger_summary():
    qs = [{"query": "a", "should_trigger": True, "split": "train"}, {"query": "b", "should_trigger": True, "split": "test"},
          {"query": "c", "should_trigger": False, "split": "train"}, {"query": "d", "should_trigger": False, "split": "test"}]
    s = trigger_summary(qs, {"a": [True, True], "b": [False, False], "c": [True, False], "d": [False, False]})
    o = s["overall"]
    assert (o["tp"], o["fn"], o["fp"], o["tn"]) == (1, 1, 1, 1)   # c is 1 of 2 runs, counted as triggered
    assert o["precision"] == 0.5 and o["recall"] == 0.5
    assert s["test"]["recall"] == 0.0


def test_grade_run_scripted(tmp_path):
    rd = tmp_path / "r"
    (rd / "outputs").mkdir(parents=True)
    (rd / "response.md").write_text("**Model:** Sonnet. Start a new chat.")
    (rd / "outputs" / "t.csv").write_text("a,b")
    case = {"name": "c", "prompt": "p", "assertions": [
        {"id": "c-a1", "text": "t", "contract_id": "BC-001", "check": "script", "script": {"type": "contains", "value": "Sonnet"}},
        {"id": "c-a2", "text": "t", "contract_id": "BC-002", "check": "script", "script": {"type": "max_words", "value": 3}},
        {"id": "c-a3", "text": "t", "contract_id": "BC-003", "check": "script", "script": {"type": "file_exists", "value": "*.csv"}}]}
    g = grade_run(rd, case, {"status": "ok"}, None, "m")
    assert [a["passed"] for a in g["assertions"]] == [True, False, True]
    assert g["pass_rate"] == round(2 / 3, 4)
    assert (rd / "grading.json").exists()


def test_failed_run_fails_model_assertions_without_calling_model(tmp_path):
    rd = tmp_path / "r"
    rd.mkdir()
    case = {"name": "c", "prompt": "p", "assertions": [
        {"id": "c-a1", "text": "something judged", "contract_id": "BC-001", "check": "model"}]}
    g = grade_run(rd, case, {"status": "timeout"}, None, "m")   # claude=None would crash if called
    assert g["assertions"][0]["passed"] is False and "did not complete" in g["assertions"][0]["evidence"]


def test_benchmark_stability_classes():
    def rec(n, c):
        return {"name": n, "idx": 1, "status": "ok", "usage": {"total_tokens": 1}, "cost_usd": 0.1, "seconds": 1}
    def gr(case, passes):
        return {"case": case, "pass_rate": sum(passes) / len(passes),
                "assertions": [{"id": f"x{i}", "contract_id": "BC-001", "text": "t", "check": "script", "passed": p}
                               for i, p in enumerate(passes)]}
    gradings = {"old_skill": [gr("c", [True, False, True]), gr("c", [True, False, False])]}
    records = {"old_skill": [rec("c", 1), rec("c", 2)]}
    b = build_benchmark("s", records, gradings)
    assert b["old_always_pass"] == ["x0"] and b["old_always_fail"] == ["x1"] and b["old_unstable"] == ["x2"]


def test_budget_resumes_from_ledger(tmp_path):
    from skill_analyzer.llm import Budget, BudgetExceeded
    led = tmp_path / "l.jsonl"
    b = Budget(1.0, led)
    b.record("x", 0.6)
    b2 = Budget(1.0, led)           # a new process on the same run folder
    assert abs(b2.spent - 0.6) < 1e-9
    b2.record("y", 0.5)
    try:
        b2.check()
        assert False
    except BudgetExceeded:
        pass
