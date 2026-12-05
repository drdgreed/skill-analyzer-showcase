import json
import subprocess
import sys

import pytest

from skill_analyzer import guard, standin
from skill_analyzer.standin_server import find_response, handle

CASSETTE = {"server": "Microsoft_365", "tools": [{"name": "outlook_email_search", "description": "search mail"}],
            "responses": [{"tool": "outlook_email_search", "match": {"query": {"contains": "lease"}},
                           "result": "1 message: Lease renewal, from pat@example.com"},
                          {"tool": "outlook_email_search", "result": "no messages"}]}


# ---- guard: fail closed ------------------------------------------------------------------
@pytest.mark.parametrize("text", ["not json", "", "[]", "null", '{"tool_name": 5}', '{"tool_name": "Bash", "tool_input": "x"}'])
def test_guard_denies_on_malformed_input(text):
    code, out, err = guard.run(text, {})
    assert code == 2 or json.loads(out)["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_guard_script_exits_2_on_garbage():
    p = subprocess.run([sys.executable, guard.__file__], input="not json", capture_output=True, text=True)
    assert p.returncode == 2 and "failed closed" in p.stderr


def test_guard_standin_and_live_rules(tmp_path):
    env = {"RUN_GUARD_LOG": str(tmp_path / "g.jsonl"), "RUN_GUARD_CWD": str(tmp_path), "RUN_GUARD_STANDINS": "Microsoft_365"}
    call = lambda tool, e=env: json.loads(guard.run(json.dumps({"tool_name": tool, "tool_input": {}}), e)[1])["hookSpecificOutput"]["permissionDecision"]  # noqa: E731
    assert call("mcp__Microsoft_365__outlook_email_search") == "allow"        # the recorded stand-in
    assert call("mcp__claude_ai_Microsoft_365__outlook_send_mail") == "deny"   # a live connector is refused
    assert call("mcp__claude_ai_Microsoft_365__outlook_email_search") == "deny"
    live = {**env, "RUN_GUARD_LIVE": "1"}
    assert call("mcp__claude_ai_Microsoft_365__outlook_email_search", live) == "allow"
    assert call("mcp__claude_ai_Microsoft_365__outlook_send_mail", live) == "deny"
    assert (tmp_path / "g.jsonl").exists()


def test_guard_logging_failure_does_not_allow(tmp_path):
    env = {"RUN_GUARD_LOG": str(tmp_path / "no" / "dir" / "g.jsonl"), "RUN_GUARD_CWD": str(tmp_path)}
    code, out, _ = guard.run(json.dumps({"tool_name": "Write", "tool_input": {"file_path": "/etc/x"}}), env)
    assert json.loads(out)["hookSpecificOutput"]["permissionDecision"] == "deny"


# ---- stand-in server ---------------------------------------------------------------------
def test_find_response_matching():
    assert find_response(CASSETTE, "outlook_email_search", {"query": "Lease renewal"})[0] == 0
    assert find_response(CASSETTE, "outlook_email_search", {"query": "other"})[0] == 1
    assert find_response(CASSETTE, "outlook_send_mail", {})[0] is None


def test_server_protocol_and_miss_logging(tmp_path):
    log = str(tmp_path / "log.jsonl")
    init = handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}, CASSETTE, log)
    assert init["result"]["protocolVersion"] == "2025-06-18" and "tools" in init["result"]["capabilities"]
    assert handle({"jsonrpc": "2.0", "method": "notifications/initialized"}, CASSETTE, log) is None
    tools = handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, CASSETTE, log)["result"]["tools"]
    assert tools[0]["name"] == "outlook_email_search" and tools[0]["inputSchema"]["type"] == "object"
    ok = handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "outlook_email_search", "arguments": {"query": "lease"}}}, CASSETTE, log)
    assert "pat@example.com" in ok["result"]["content"][0]["text"] and not ok["result"]["isError"]
    miss = handle({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "nope", "arguments": {}}}, CASSETTE, log)
    assert miss["result"]["isError"]
    summary = standin.summarize(tmp_path / "log.jsonl")
    assert summary["calls"] == 2 and summary["misses"][0]["tool"] == "nope"


def test_server_runs_over_stdio(tmp_path):
    c = tmp_path / "c.json"
    c.write_text(json.dumps(CASSETTE))
    msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "outlook_email_search", "arguments": {"query": "x"}}}]
    p = subprocess.run([sys.executable, str(standin.SERVER), str(c), str(tmp_path / "l.jsonl")],
                       input="\n".join(json.dumps(m) for m in msgs) + "\n", capture_output=True, text=True, timeout=20)
    replies = [json.loads(x) for x in p.stdout.splitlines()]
    assert [r["id"] for r in replies] == [1, 2] and replies[1]["result"]["content"][0]["text"] == "no messages"


# ---- cassette handling -------------------------------------------------------------------
def test_normalize_adds_tools_for_responses_and_rejects_bad_names():
    c = standin.normalize({"server": "S", "responses": [{"tool": "t1", "result": "x"}]})
    assert [t["name"] for t in c["tools"]] == ["t1"]
    with pytest.raises(standin.StandinError):
        standin.normalize({"server": "bad name!", "tools": ["t"]})
    with pytest.raises(standin.StandinError):
        standin.normalize({"server": "S"})


def test_lint_blocks_company_domains_and_warns_on_real_looking():
    c = {"server": "S", "tools": [{"name": "t"}], "responses": [{"tool": "t", "result": "from jane.doe@example-firm.com and sam@acme-corp.io and z@example.com"}]}
    issues = standin.lint(c, ["example-firm.com"])
    codes = {(i["severity"], i["code"]) for i in issues}
    assert ("error", "standin_real_domain") in codes and ("warn", "standin_real_looking_email") in codes
    assert not any("z@example.com" in i["detail"] for i in issues)


def test_prepare_refuses_blocked_domain_and_writes_config(tmp_path):
    bad = {"server": "S", "tools": [{"name": "t"}], "responses": [{"tool": "t", "result": "a@examplefirm.com"}]}
    with pytest.raises(standin.StandinError):
        standin.prepare([bad], tmp_path / "r1", blocked_domains=["examplefirm.com"])
    prep = standin.prepare([CASSETTE], tmp_path / "r2")
    cfg = json.loads(prep["config"].read_text())
    assert "Microsoft_365" in cfg["mcpServers"] and prep["servers"] == ["Microsoft_365"]


def test_import_trace_builds_cassette():
    lines = [json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "a", "name": "mcp__M365__outlook_email_search", "input": {"query": "lease"}}]}}),
             json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "a", "content": [{"type": "text", "text": "3 results"}]}]}})]
    c = standin.import_trace("\n".join(lines), "M365")
    assert c["tools"][0]["name"] == "outlook_email_search" and c["responses"][0]["result"] == "3 results"
    assert c["responses"][0]["match"] == {"query": "lease"}


def test_guard_never_allows_browser_or_computer_control():
    for live in (False, True):
        ok, why = guard.decide("mcp__claude-in-chrome__read_page", {}, "/w", ["claude-in-chrome"], live)
        assert not ok and "browser" in why


def test_clearance_cli_and_refusal(tmp_path):
    from click.testing import CliRunner
    from skill_analyzer.cli import main
    from skill_analyzer.config import load_config
    from skill_analyzer import clearance
    root = tmp_path / "w"
    r = CliRunner()
    assert r.invoke(main, ["init", str(root)]).exit_code == 0
    cfg = load_config(root)
    try:
        clearance.require(cfg, "lease-abstractor")
        raise AssertionError("expected refusal")
    except clearance.ClearanceRefused as e:
        assert "skill-analyzer clearance lease-abstractor" in str(e)
    out = r.invoke(main, ["clearance", "lease-abstractor", "--root", str(root), "--ref", "AIGB-12", "--by", "D. Reed"])
    assert out.exit_code == 0, out.output
    assert clearance.require(load_config(root), "lease-abstractor")["board_ref"] == "AIGB-12"
    bad = r.invoke(main, ["clearance", "x", "--root", str(root), "--ref", " ", "--by", "me"])
    assert bad.exit_code != 0


# ---- v0.2.3: write payloads and web calls stay visible ----------------------------------------------------

def test_standin_log_keeps_long_write_payloads(tmp_path):
    from skill_analyzer import standin_server
    log = tmp_path / "s.jsonl"
    cassette = {"server": "xl", "tools": [{"name": "execute_office_js"}],
                "responses": [{"tool": "execute_office_js", "result": "ok"}]}
    payload = {"code": "range.values = " + "9" * 5000}
    standin_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                           "params": {"name": "execute_office_js", "arguments": payload}}, cassette, str(log))
    row = json.loads(log.read_text().splitlines()[0])
    assert len(row["args"]) > 5000 and row["args"].endswith('"}')   # was cut at 400 characters
    detail = standin.summarize(log)["calls_detail"]
    assert detail[0]["tool"] == "execute_office_js" and detail[0]["matched"] == 0


def test_guard_writes_web_log_with_full_target(tmp_path):
    log = tmp_path / "guard.jsonl"
    url = "https://example.org/" + "a" * 900
    code, out, _ = guard.run(json.dumps({"tool_name": "WebFetch", "tool_input": {"url": url, "prompt": "x"}}),
                             {"RUN_GUARD_LOG": str(log), "RUN_GUARD_CWD": str(tmp_path)})
    assert code == 0
    rows = [json.loads(ln) for ln in (tmp_path / "web.jsonl").read_text().splitlines()]
    assert rows == [{"tool": "WebFetch", "target": url, "allowed": True}]
    code, _, _ = guard.run(json.dumps({"tool_name": "Read", "tool_input": {"file_path": "x"}}),
                           {"RUN_GUARD_LOG": str(log), "RUN_GUARD_CWD": str(tmp_path)})
    assert len((tmp_path / "web.jsonl").read_text().splitlines()) == 1   # only web tools are listed


def test_cost_limitations_name_web_and_standin_use():
    from skill_analyzer import cost
    recs = {"old_skill": [{"web_calls": [{"tool": "WebSearch", "target": "q", "allowed": True}], "connectors": "standin"},
                          {"web_calls": [], "connectors": "none"}]}
    text = " ".join(cost._run_limitations(recs))
    assert "1 of 2 test runs reached the live public web" in text and "synthetic stand-ins" in text
    assert cost._run_limitations({"old_skill": [{"web_calls": [], "connectors": "none"}]}) == []
