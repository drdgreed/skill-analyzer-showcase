"""Run one test case (or one trigger query) through headless Claude Code and capture a full trace.

Each run gets its own folder. The skill under test, and the rest of the library, are exposed through a
temporary wrapper plugin, so the skill is loaded the same way for the original and the revision and the
person's real installed skills never leak into a run (`--setting-sources ""`). Every tool call passes
through guard.py, which keeps connectors read-only and confines writes to the run folder.
"""
from __future__ import annotations

import hashlib
import json
import re
import shlex
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import standin as standin_mod
from .config import Config
from .llm import Budget, BudgetExceeded

GUARD = Path(__file__).with_name("guard.py")
PLUGIN_NAME = "skill-under-test"
IGNORE = shutil.ignore_patterns("evals", "__pycache__", "*.pyc", ".DS_Store", ".git")


# ---- wrapper plugin ---------------------------------------------------------
def build_wrapper(dest: Path, skills: dict[str, Path]) -> Path:
    """Create a plugin folder holding the given skills (name -> folder). Evals are never copied."""
    if dest.exists():
        shutil.rmtree(dest)
    (dest / ".claude-plugin").mkdir(parents=True)
    (dest / ".claude-plugin" / "plugin.json").write_text(json.dumps(
        {"name": PLUGIN_NAME, "version": "0.0.1",
         "description": "Temporary wrapper used by skill-analyzer to run skills in isolation"}), encoding="utf-8")
    for name, src in skills.items():
        shutil.copytree(src, dest / "skills" / name, ignore=IGNORE)
    return dest


# ---- trace parsing ----------------------------------------------------------
@dataclass
class Trace:
    skills_listed: list = field(default_factory=list)
    tool_calls: list = field(default_factory=list)
    skill_calls: list = field(default_factory=list)
    files_opened: list = field(default_factory=list)
    errors: list = field(default_factory=list)
    result: dict = field(default_factory=dict)
    lines: list = field(default_factory=list)
    init: dict = field(default_factory=dict)


def _summ(inp: dict) -> str:
    for k in ("command", "file_path", "path", "pattern", "query", "url", "skill"):
        if k in inp:
            return str(inp[k])[:200]
    return json.dumps(inp)[:200]


def parse_stream(text: str, wrapper: Path | None = None) -> Trace:
    t = Trace()
    wrap = str(wrapper.resolve()) if wrapper else None
    id_to_name: dict[str, str] = {}
    for raw in text.splitlines():
        raw = raw.strip()
        if not raw:
            continue
        try:
            e = json.loads(raw)
        except json.JSONDecodeError:
            continue
        kind = e.get("type")
        if kind == "stream_event":
            continue
        t.lines.append(raw)
        if kind == "system" and e.get("subtype") == "init":
            t.skills_listed = list(e.get("skills") or [])
            t.init = {"model": e.get("model"), "claude_code_version": e.get("claude_code_version"),
                      "permission_mode": e.get("permissionMode"),
                      "mcp_servers": [f"{m.get('name')}:{m.get('status')}" for m in e.get("mcp_servers") or []]}
        elif kind == "assistant":
            for b in (e.get("message") or {}).get("content") or []:
                if b.get("type") != "tool_use":
                    continue
                name, inp = b.get("name", ""), b.get("input") or {}
                id_to_name[b.get("id", "")] = name
                t.tool_calls.append({"name": name, "summary": _summ(inp)})
                if name == "Skill":
                    t.skill_calls.append(str(inp.get("skill", "")))
                blob = " ".join(str(v) for v in inp.values() if isinstance(v, (str, int)))
                if wrap and wrap in blob:
                    for m in re.finditer(re.escape(wrap) + r"/skills/([^/\s'\"]+)/([^\s'\"]+)", blob):
                        t.files_opened.append(f"{m.group(1)}/{m.group(2)}")
        elif kind == "user":
            content = (e.get("message") or {}).get("content")
            if isinstance(content, list):
                for b in content:
                    if isinstance(b, dict) and b.get("type") == "tool_result" and b.get("is_error"):
                        t.errors.append({"tool": id_to_name.get(b.get("tool_use_id", ""), "?"),
                                         "error": str(b.get("content"))[:200]})
        elif kind == "result":
            t.result = e
    t.files_opened = sorted(set(t.files_opened))
    return t


def usage_summary(result: dict) -> dict:
    u = result.get("usage") or {}
    inp, cc, cr, out = (int(u.get(k, 0) or 0) for k in
                        ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens"))
    return {"input_tokens": inp, "cache_creation_tokens": cc, "cache_read_tokens": cr, "output_tokens": out,
            "total_tokens": inp + cc + cr + out}


# ---- one run ----------------------------------------------------------------
@dataclass
class RunSpec:
    skill: str
    config: str            # without_skill | old_skill | with_skill
    kind: str              # case | trigger
    name: str              # case name or "q<n>"
    idx: int
    prompt: str
    wrapper: Path
    run_dir: Path
    input_files: list = field(default_factory=list)
    uses_connectors: bool = False
    max_turns: int | None = None
    standins: list = field(default_factory=list)   # recorded stand-ins (cassette dicts) replayed as connectors
    live: bool = False                             # live connectors; only for a skill with a clearance record


def _hash_tree(root: Path) -> dict[str, str]:
    out = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            out[p.relative_to(root).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def settings_json(cfg: Config, guard_log: Path, work: Path, standins: list[str] | None = None, live: bool = False) -> str:
    cmd = (f"RUN_GUARD_LOG={shlex.quote(str(guard_log))} RUN_GUARD_CWD={shlex.quote(str(work))} "
           f"RUN_GUARD_STANDINS={shlex.quote(','.join(standins or []))} RUN_GUARD_LIVE={'1' if live else '0'} "
           f"{shlex.quote(sys.executable)} {shlex.quote(str(GUARD))}")
    hook: dict = {"type": "command", "command": cmd, "timeout": cfg.hook_timeout_seconds}
    if cfg.hook_on_failure:
        hook["onFailure"] = cfg.hook_on_failure     # a crashed or timed-out guard must deny, not allow
    return json.dumps({"hooks": {"PreToolUse": [{"matcher": ".*", "hooks": [hook]}]}})


def build_command(cfg: Config, spec: RunSpec, guard_log: Path, work: Path, model: str,
                  mcp_config: Path | None = None, standins: list[str] | None = None) -> list[str]:
    cmd = [cfg.claude_binary, "-p", "--output-format", "stream-json", "--verbose",
           "--plugin-dir", str(spec.wrapper), "--setting-sources", "",
           "--settings", settings_json(cfg, guard_log, work, standins, spec.live), "--no-session-persistence",
           "--model", model, "--max-budget-usd", str(cfg.run_budget_usd),
           "--max-turns", str(spec.max_turns or cfg.case_max_turns), "--no-chrome"]
    if mcp_config:
        cmd += ["--mcp-config", str(mcp_config), "--strict-mcp-config"]   # only the recorded stand-ins
    elif not spec.live:
        cmd += ["--strict-mcp-config"]                                    # no connectors at all
    return cmd


def _tree_sha(root: Path) -> str:
    h = hashlib.sha256()
    for rel, digest in sorted(_hash_tree(root).items()):
        h.update(rel.encode())
        h.update(digest.encode())
    return h.hexdigest()[:16]


def run_one(cfg: Config, spec: RunSpec, budget: Budget, model: str | None = None) -> dict:
    """Execute a run and write run.json, response.md, trace.jsonl, guard.jsonl and outputs/ beside it."""
    done = spec.run_dir / "run.json"
    if done.exists():
        return json.loads(done.read_text(encoding="utf-8"))   # resumable
    budget.check()
    spec.run_dir.mkdir(parents=True, exist_ok=True)
    work = spec.run_dir / "work"
    if work.exists():
        shutil.rmtree(work)
    work.mkdir()
    for f in spec.input_files:
        if f.get("src"):
            shutil.copy2(f["src"], work / Path(f["name"]).name)        # a fixture: a fresh copy for every run
        else:
            (work / Path(f["name"]).name).write_text(f["content"], encoding="utf-8")
    before = _hash_tree(work)
    guard_log = spec.run_dir / "guard.jsonl"
    guard_log.write_text("", encoding="utf-8")
    model = model or cfg.model("executor")
    prep = None
    if spec.standins:
        try:
            prep = standin_mod.prepare(spec.standins, spec.run_dir, blocked_domains=cfg.blocked_domains)
        except standin_mod.StandinError as e:
            rec = {"skill": spec.skill, "config": spec.config, "kind": spec.kind, "name": spec.name, "idx": spec.idx,
                   "status": "standin_error", "error": str(e), "seconds": 0, "model": model, "cost_usd": 0.0, "turns": 0,
                   "usage": usage_summary({}), "tool_calls": [], "n_tool_calls": 0, "skill_calls": [], "skill_triggered": False,
                   "other_skills_called": [], "files_opened": [], "tool_errors": [], "guard_denials": [], "output_files": [],
                   "response_chars": 0}
            done.write_text(json.dumps(rec, indent=1), encoding="utf-8")
            shutil.rmtree(work, ignore_errors=True)
            return rec
    cmd = build_command(cfg, spec, guard_log, work, model, prep["config"] if prep else None, prep["servers"] if prep else None)

    t0 = time.time()
    status, stdout = "ok", ""
    try:
        proc = subprocess.run(cmd, input=spec.prompt, capture_output=True, text=True, cwd=work,
                              timeout=cfg.case_timeout_seconds)
        stdout = proc.stdout
        if proc.returncode != 0 and not stdout.strip():
            status = "cli_error"
            (spec.run_dir / "stderr.txt").write_text(proc.stderr[:4000], encoding="utf-8")
    except subprocess.TimeoutExpired as e:
        status = "timeout"
        stdout = (e.stdout.decode() if isinstance(e.stdout, bytes) else e.stdout) or ""
    seconds = round(time.time() - t0, 2)

    trace = parse_stream(stdout, spec.wrapper)
    res = trace.result
    if status == "ok" and not res:
        status = "no_result"
    elif status == "ok" and res.get("is_error"):
        status = str(res.get("subtype") or "error")
    usage = usage_summary(res)
    cost = float(res.get("total_cost_usd") or 0.0)
    budget.record(f"run:{spec.kind}:{spec.config}", cost, usage["total_tokens"], case=spec.name)

    after = _hash_tree(work)
    out_dir = spec.run_dir / "outputs"
    if out_dir.exists():
        shutil.rmtree(out_dir)
    changed = [p for p, h in after.items() if before.get(p) != h]
    for rel in changed:
        dst = out_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(work / rel, dst)
    shutil.rmtree(work, ignore_errors=True)

    guard = [json.loads(ln) for ln in guard_log.read_text(encoding="utf-8").splitlines() if ln.strip()]
    web_log = spec.run_dir / "web.jsonl"
    web_calls = ([json.loads(ln) for ln in web_log.read_text(encoding="utf-8").splitlines() if ln.strip()]
                 if web_log.exists() else [])
    response = str(res.get("result", ""))
    (spec.run_dir / "response.md").write_text(response, encoding="utf-8")
    (spec.run_dir / "trace.jsonl").write_text("\n".join(trace.lines), encoding="utf-8")
    plugin_prefix = f"{PLUGIN_NAME}:{spec.skill}"
    pin = cfg.model_pins.get(model)
    resolved = trace.init.get("model")
    if status == "ok" and pin and resolved and resolved != pin:
        status = "model_pin_mismatch"
    provenance = {**trace.init, "requested_model": model, "pinned_model": pin,
                  "settings_sha": hashlib.sha256(settings_json(cfg, Path("<log>"), Path("<work>"), prep["servers"] if prep else None,
                                                               spec.live).encode()).hexdigest()[:16],
                  "wrapper_sha": _tree_sha(spec.wrapper)}
    record = {
        "skill": spec.skill, "config": spec.config, "kind": spec.kind, "name": spec.name, "idx": spec.idx,
        "status": status, "provenance": provenance,
        "connectors": ("standin" if prep else "live" if spec.live else "none"),
        **({"standin": standin_mod.summarize(prep["log"])} if prep else {}),
        "web_calls": web_calls,
        "guard_errors": sum(1 for g in guard if g.get("guard_error")), "seconds": seconds, "model": model, "cost_usd": cost, "turns": res.get("num_turns"),
        "usage": usage, "tool_calls": trace.tool_calls, "n_tool_calls": len(trace.tool_calls),
        "skill_calls": trace.skill_calls, "skill_triggered": plugin_prefix in trace.skill_calls,
        "other_skills_called": [s for s in trace.skill_calls if s != plugin_prefix],
        "files_opened": trace.files_opened, "tool_errors": trace.errors,
        "guard_denials": [g for g in guard if not g["allowed"]], "output_files": changed,
        "response_chars": len(response),
    }
    done.write_text(json.dumps(record, indent=1), encoding="utf-8")
    return record
