"""PreToolUse hook for test runs: connectors limited to recorded stand-ins, writes confined to the run folder.

Runs as a separate process, so it works whatever the model or the skill under test tries to do. Every
decision is appended to the run's guard log, which the analyzer reports. Environment:
  RUN_GUARD_LOG       path of the jsonl log
  RUN_GUARD_CWD       the run's working folder (writes outside it are denied)
  RUN_GUARD_STANDINS  comma-separated names of the stand-in MCP servers allowed in this run (default none)
  RUN_GUARD_LIVE      "1" only for a skill with a recorded clearance: live connectors then pass the read-only rule

Fail-closed: any internal error (bad input, missing field, unwritable log) ends in exit code 2, because a hook
that exits 1 or prints invalid output is treated as a non-blocking error and the tool call would go ahead.
The guard is the argument-level layer. It is not an isolation boundary; see README, "Isolation".
"""
import json
import os
import re
import sys

READ_VERBS = {"search", "list", "get", "read", "find", "query", "fetch", "view", "lookup", "describe", "count"}
WRITE_VERBS = {"send", "create", "delete", "update", "modify", "move", "copy", "rename", "upload", "reply",
               "forward", "respond", "set", "trash", "untrash", "write", "post", "publish", "share", "batch",
               "edit", "remove", "add", "archive", "draft", "unshare", "certify", "uncertify", "label"}
BASH_DENY = [
    r"\bsudo\b", r"\bssh\b", r"\bscp\b", r"\bgit\s+push\b", r"\bmkfs\b", r"\bdd\s+if=", r"chmod\s+-R",
    r"\brm\s+(-[a-zA-Z]*\s+)*(/|~|\$HOME|\.\.)", r"(curl|wget)[^|;]*\|\s*(ba)?sh",
    r">\s*/(etc|usr|bin|home|root|var)\b", r"\bcrontab\b", r"\bsystemctl\b",
]


# Tools that drive the person's browser or computer are never part of a test run, cleared or not.
NEVER = ("mcp__claude-in-chrome__", "mcp__remote-devices__", "mcp__Claude_Browser__", "mcp__plugin_")


def connector_decision(tool: str, standins: list[str] | None = None, live: bool = False) -> tuple[bool, str]:
    standins = standins or []
    if tool.startswith(NEVER):
        return False, "browser and computer-control tools are not available in test runs"
    for name in standins:
        if tool.startswith(f"mcp__{name}__"):
            return True, f"recorded stand-in {name!r}"
    if not live:
        return False, "live connectors are not allowed in this run (replay stand-ins only)"
    short = tool.split("__")[-1].lower()
    words = set(re.split(r"[^a-z]+", short))
    if words & WRITE_VERBS:
        return False, f"connector tool {short!r} can change data; test runs are read-only"
    if words & READ_VERBS:
        return True, "read-only connector call (cleared for live use)"
    return False, f"connector tool {short!r} is not recognized as read-only (default deny)"


def decide(tool: str, inp: dict, cwd: str, standins: list[str] | None = None, live: bool = False) -> tuple[bool, str]:
    if not isinstance(tool, str) or not isinstance(inp, dict):
        return False, "malformed tool call"
    if tool.startswith("mcp__"):
        return connector_decision(tool, standins, live)
    if tool in {"Write", "Edit", "NotebookEdit", "MultiEdit"}:
        path = inp.get("file_path") or inp.get("notebook_path") or ""
        if not isinstance(path, str) or not path:
            return False, "write without a path"
        real = os.path.realpath(path if os.path.isabs(path) else os.path.join(cwd, path))
        if not (real == os.path.realpath(cwd) or real.startswith(os.path.realpath(cwd) + os.sep)):
            return False, "writes are confined to the run folder"
        return True, "write inside run folder"
    if tool == "Bash":
        cmd = str(inp.get("command", ""))
        for pat in BASH_DENY:
            if re.search(pat, cmd):
                return False, f"command blocked by test-run policy ({pat})"
        return True, "bash"
    return True, "other tool"


INPUT_LOG_LIMIT = 4000
WEB_TOOLS = ("WebSearch", "WebFetch")


def web_target(tool: str, inp: dict) -> str:
    """What a web tool call reached for: the query or the URL, kept whole so a person can see what left the machine."""
    return str(inp.get("query") or inp.get("url") or "")[:2000]


def _log(path: str | None, row: dict) -> None:
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")
    except OSError:
        pass   # logging is best effort; the decision below never depends on it


def run(stdin_text: str, env: dict) -> tuple[int, str, str]:
    """Return (exit code, stdout, stderr). Pure, so tests can call it with hostile input."""
    log = env.get("RUN_GUARD_LOG")
    try:
        data = json.loads(stdin_text)
        if not isinstance(data, dict):
            raise ValueError("hook input is not an object")
        tool, inp = data.get("tool_name", ""), data.get("tool_input")
        inp = {} if inp is None else inp
        cwd = env.get("RUN_GUARD_CWD") or data.get("cwd") or os.getcwd()
        standins = [s for s in (env.get("RUN_GUARD_STANDINS") or "").split(",") if s]
        ok, why = decide(tool, inp, cwd, standins, env.get("RUN_GUARD_LIVE") == "1")
        if log and tool in WEB_TOOLS:
            _log(os.path.join(os.path.dirname(log), "web.jsonl"),
                 {"tool": tool, "target": web_target(tool, inp), "allowed": ok})
        _log(log, {"tool": tool, "input": json.dumps(inp)[:INPUT_LOG_LIMIT], "allowed": ok, "reason": why})
        payload = {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                          "permissionDecision": "allow" if ok else "deny",
                                          "permissionDecisionReason": why}}
        return 0, json.dumps(payload), ""
    except BaseException as e:   # noqa: BLE001 - every failure path must deny
        _log(log, {"tool": "?", "input": "", "allowed": False, "reason": f"guard error: {type(e).__name__}: {e}"[:300],
                   "guard_error": True})
        return 2, "", f"skill-analyzer guard failed closed: {type(e).__name__}"


def main() -> None:
    try:
        text = sys.stdin.read()
    except BaseException:   # noqa: BLE001
        sys.stderr.write("skill-analyzer guard failed closed: unreadable input\n")
        sys.exit(2)
    code, out, err = run(text, dict(os.environ))
    if out:
        sys.stdout.write(out + "\n")
    if err:
        sys.stderr.write(err + "\n")
    sys.exit(code)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except BaseException:   # noqa: BLE001
        sys.stderr.write("skill-analyzer guard failed closed\n")
        sys.exit(2)
