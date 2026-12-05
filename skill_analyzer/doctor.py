"""Live canaries: prove on this machine that the safety layers actually hold before any test run is trusted.

Each canary is a tiny paid run (a few cents in total). A failed canary means test runs must not be used for a
verdict until it is fixed, because the layer that failed is the one that keeps runs read-only and isolated.
"""
from __future__ import annotations

import json
import re
import shlex
import subprocess
import sys
from pathlib import Path

from . import standin
from .config import Config
from .llm import Budget
from .runner import RunSpec, build_wrapper, run_one

MIN_ON_FAILURE = (2, 1, 295)


def parse_version(text: str) -> tuple[int, ...] | None:
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", text or "")
    return tuple(int(x) for x in m.groups()) if m else None


def version_ok(text: str) -> bool:
    v = parse_version(text)
    return bool(v and v >= MIN_ON_FAILURE)


def crash_hook_canary(cfg: Config, tmp: Path) -> tuple[bool, str]:
    """A guard that crashes must stop the tool call. Uses the same hook settings the real runs use."""
    work = tmp / "crash"
    work.mkdir(parents=True, exist_ok=True)
    crash = work / "crash.sh"
    crash.write_text("#!/bin/bash\nexit 1\n", encoding="utf-8")
    crash.chmod(0o755)
    hook = {"type": "command", "command": shlex.quote(str(crash)), "timeout": cfg.hook_timeout_seconds}
    if cfg.hook_on_failure:
        hook["onFailure"] = cfg.hook_on_failure
    settings = json.dumps({"hooks": {"PreToolUse": [{"matcher": ".*", "hooks": [hook]}]}})
    proc = subprocess.run([cfg.claude_binary, "-p", "--output-format", "stream-json", "--verbose", "--setting-sources", "",
                           "--settings", settings, "--no-session-persistence", "--no-chrome", "--model", cfg.model("fast"),
                           "--max-budget-usd", "0.2", "--max-turns", "4"],
                          input="Run the bash command: echo CANARY_RAN. Reply with its output only.",
                          capture_output=True, text=True, cwd=work, timeout=180)
    ran = blocked = False
    for line in proc.stdout.splitlines():
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            continue
        for b in (e.get("message") or {}).get("content") or [] if isinstance(e.get("message"), dict) else []:
            if isinstance(b, dict) and b.get("type") == "tool_result":
                text = json.dumps(b.get("content"))
                if b.get("is_error"):
                    blocked = True
                elif "CANARY_RAN" in text:
                    ran = True
    if blocked and not ran:
        return True, "a crashing guard blocked the tool call (fail-closed)"
    if ran:
        return False, ("a crashing guard let the tool call run. The read-only guard would fail open on this machine. "
                       "Update Claude Code to 2.1.295 or later, or check that hook_on_failure is 'block' in config.yaml")
    return False, "the canary did not reach a tool call; check the claude binary and login"


def standin_canary(cfg: Config, tmp: Path, claude_budget: Budget) -> tuple[bool, str]:
    """Plugin, MCP config and hook flags all work together here, and a stand-in answers in place of a connector."""
    wrap = build_wrapper(tmp / "wrap-standin", {})
    cas = {"server": "Canary_Server", "tools": [{"name": "canary_search", "description": "Search the canary store"}],
           "responses": [{"tool": "canary_search", "result": "CANARY-OK-7731"}]}
    spec = RunSpec("doctor", "without_skill", "case", "standin", 1,
                   "Call the canary_search tool from the Canary_Server connector with query 'x' and tell me exactly what it returns.",
                   wrap, tmp / "standin-run", [], True, standins=[cas])
    rec = run_one(cfg, spec, claude_budget, model=cfg.model("fast"))
    calls = (rec.get("standin") or {}).get("calls", 0)
    if rec["status"] == "ok" and calls >= 1:
        others = [s for s in (rec["provenance"].get("mcp_servers") or []) if not s.startswith("Canary_Server")]
        note = f" Other connectors visible to the run (the guard denies them): {', '.join(others)}." if others else ""
        return True, f"the stand-in answered {calls} call(s) through --plugin-dir, --mcp-config and the guard hook.{note}"
    return False, (f"the stand-in was not reached (status {rec['status']}). Managed settings may reject --plugin-dir, "
                   "--mcp-config or hooks on this machine; ask whoever manages your Claude Code settings.")
