"""Recorded stand-ins for connectors: cassette handling, privacy lint, MCP config, and import from a trace.

Why: a live connector run reads real tenant data and sends it through a path that is not covered by zero data
retention. Test runs therefore replay stand-ins by default. Live connectors need a clearance record per skill
(see `clearance.py`). A stand-in holds synthetic data written for a case, or data recorded from an approved run
and scrubbed (`import_trace`).
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

SERVER = Path(__file__).with_name("standin_server.py")
NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
EMAIL_RE = re.compile(r"[\w.+-]+@((?:[\w-]+\.)+[A-Za-z]{2,})")
SAFE_DOMAIN = re.compile(r"(^|\.)(example\.(com|org|net)|example|test|invalid|localhost)$", re.I)
LONG_DIGITS = re.compile(r"\b\d{9,}\b")


class StandinError(ValueError):
    pass


def normalize(c: dict) -> dict:
    """Return a clean cassette dict or raise StandinError."""
    if not isinstance(c, dict):
        raise StandinError("stand-in must be an object")
    server = str(c.get("server", "")).strip()
    if not NAME_RE.match(server):
        raise StandinError(f"stand-in server name {server!r} must be letters, digits, '_' or '-'")
    tools = []
    for t in c.get("tools") or []:
        if isinstance(t, str):
            t = {"name": t}
        if not isinstance(t, dict) or not t.get("name"):
            raise StandinError("each tool needs a name")
        tools.append({"name": str(t["name"]), "description": str(t.get("description", ""))[:400],
                      **({"input_schema": t["input_schema"]} if isinstance(t.get("input_schema"), dict) else {})})
    responses = []
    for r in c.get("responses") or []:
        if not isinstance(r, dict) or not r.get("tool") or "result" not in r:
            raise StandinError("each response needs a tool and a result")
        responses.append({"tool": str(r["tool"]), "match": r.get("match") or {}, "result": r["result"]})
    names = {t["name"] for t in tools}
    for r in responses:
        if r["tool"] not in names:
            tools.append({"name": r["tool"], "description": ""})
            names.add(r["tool"])
    if not tools:
        raise StandinError("stand-in declares no tools")
    return {"server": server, "tools": tools, "responses": responses}


def lint(c: dict, blocked_domains: list[str]) -> list[dict]:
    """Privacy lint. Blocked company domains are errors; other real-looking addresses and long numbers warn."""
    text = json.dumps(c)
    issues = []
    for m in EMAIL_RE.finditer(text):
        domain = m.group(1).lower()
        if any(domain == b or domain.endswith("." + b) for b in blocked_domains):
            issues.append({"severity": "error", "code": "standin_real_domain",
                           "detail": f"{m.group(0)} uses a company domain; use example.com instead"})
        elif not SAFE_DOMAIN.search(domain):
            issues.append({"severity": "warn", "code": "standin_real_looking_email",
                           "detail": f"{m.group(0)} looks real; use an example.com address"})
    if LONG_DIGITS.search(text):
        issues.append({"severity": "warn", "code": "standin_long_number",
                       "detail": "a number of 9 or more digits may be an account or ID number"})
    return issues


def prepare(cassettes: list, run_dir: Path, python: str | None = None, blocked_domains: list[str] | None = None) -> dict:
    """Write cassette files and an MCP config for one run. Returns {config, servers, log}."""
    run_dir.mkdir(parents=True, exist_ok=True)
    log = run_dir / "standin.jsonl"
    log.write_text("", encoding="utf-8")
    servers, cfg = [], {"mcpServers": {}}
    for i, raw in enumerate(cassettes):
        c = normalize(raw)
        bad = [x for x in lint(c, blocked_domains or []) if x["severity"] == "error"]
        if bad:
            raise StandinError("; ".join(x["detail"] for x in bad))
        path = run_dir / f"standin-{i}.json"
        path.write_text(json.dumps(c, indent=1), encoding="utf-8")
        cfg["mcpServers"][c["server"]] = {"command": python or sys.executable, "args": [str(SERVER), str(path), str(log)]}
        servers.append(c["server"])
    cfg_path = run_dir / "standin-mcp.json"
    cfg_path.write_text(json.dumps(cfg, indent=1), encoding="utf-8")
    return {"config": cfg_path, "servers": servers, "log": log}


def summarize(log: Path) -> dict:
    rows = []
    if log.exists():
        rows = [json.loads(ln) for ln in log.read_text(encoding="utf-8").splitlines() if ln.strip()]
    return {"calls": len(rows), "misses": [{"tool": r["tool"], "args": r["args"]} for r in rows if r.get("miss")],
            "calls_detail": [{"tool": r["tool"], "args": r["args"], "matched": r.get("matched")} for r in rows]}


def import_trace(trace_text: str, server: str) -> dict:
    """Build a cassette from the connector calls in a stream-json trace of an approved live run.

    The result must be scrubbed by a person (names, emails, amounts) before use; `lint` catches company domains.
    """
    id_to = {}
    responses, tools = [], {}
    prefix = f"mcp__{server}__"
    for raw in trace_text.splitlines():
        try:
            e = json.loads(raw)
        except json.JSONDecodeError:
            continue
        content = (e.get("message") or {}).get("content")
        if not isinstance(content, list):
            continue
        for b in content:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "tool_use" and str(b.get("name", "")).startswith(prefix):
                id_to[b["id"]] = (b["name"][len(prefix):], b.get("input") or {})
                tools.setdefault(b["name"][len(prefix):], {"name": b["name"][len(prefix):]})
            elif b.get("type") == "tool_result" and b.get("tool_use_id") in id_to and not b.get("is_error"):
                tool, args = id_to[b["tool_use_id"]]
                body = b.get("content")
                if isinstance(body, list):
                    body = "\n".join(str(x.get("text", "")) for x in body if isinstance(x, dict))
                responses.append({"tool": tool, "match": {k: v for k, v in args.items() if isinstance(v, (str, int, bool))},
                                  "result": body})
    return {"server": server, "tools": list(tools.values()), "responses": responses}
