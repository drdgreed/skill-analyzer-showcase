"""Intake: the questions the rubric says a reviewer asks and does not assume (rubric section 1, step 1).

Some answers can be read from the skill (connectors it names, whether it mentions subagents); those are
pre-filled and marked as such so the person confirms rather than retypes. Three answers cannot be guessed and are
required before any rubric scoring: the surface the skill runs on, the cost of a wrong answer, and the data
governance position. The analyzer refuses to score without them.
"""
from __future__ import annotations

import re
from pathlib import Path

import yaml

from .guard import WRITE_VERBS
from .rubric import SURFACES

SURFACE_CHOICES = SURFACES
CONSEQUENCE = ("low", "medium", "high")
GOVERNANCE = ("no_sensitive_data", "sensitive_board_cleared", "sensitive_not_cleared", "unknown")
SKILL_TYPES = ("uplift", "preference", "unknown")
INVOCATION = ("user", "auto", "both", "unknown")
EFFORT = ("low", "medium", "high", "xhigh", "unknown")
REQUIRED = ("surface", "consequence_tier", "data_governance")
GATE_KINDS = ("none", "prose_only", "disable_model_invocation", "permission_ask_or_deny", "connector_control",
              "requires_user_interaction")
ENFORCED = {"disable_model_invocation", "permission_ask_or_deny", "connector_control", "requires_user_interaction"}

SUBAGENT_RE = re.compile(r"\b(subagents?|sub-agents?|spawn(?:s|ed|ing)? (?:an? |several |multiple )?(?:sub)?agents?|agent teams?|"
                         r"fan[- ]?out|context:\s*fork|predefined_agents|orchestrator[- ]workers?)\b", re.I)
MCP_TOOL_RE = re.compile(r"\bmcp__([A-Za-z0-9_.-]+?)__([A-Za-z0-9_]+)")
COLON_TOOL_RE = re.compile(r"\b([A-Z][A-Za-z0-9]+(?:_[A-Za-z0-9]+)*):([a-z][a-z0-9_]{2,})\b")
LONG_DOC_RE = re.compile(r"\b(lease|rent roll|offering memorandum|\bOM\b|contract|pdf|appraisal|prospectus|10-K|filing)\b", re.I)


class IntakeError(ValueError):
    pass


def _words(tool: str) -> set[str]:
    return {w for w in re.split(r"[^a-z]+", tool.lower()) if w}


def _connector_scan(text: str) -> dict[str, dict]:
    found: dict[str, dict] = {}
    for srv, tool in MCP_TOOL_RE.findall(text):
        found.setdefault(srv, {"name": srv, "tools": set()})["tools"].add(tool)
    for srv, tool in COLON_TOOL_RE.findall(text):
        if "_" in srv or srv in {"Microsoft_365"} or tool.count("_") >= 1:
            found.setdefault(srv, {"name": srv, "tools": set()})["tools"].add(tool)
    return found


def prefill(manifest: dict, files: dict[str, str]) -> dict:
    """Answers that can be read from the skill. Each carries where it came from; the person confirms them."""
    text = "\n".join(files.values())
    dep = manifest.get("dependencies", {})
    scan = _connector_scan(text)
    conns = []
    for name in sorted(set(dep.get("connectors", [])) | set(scan)):
        short = name.removeprefix("mcp__")
        tools = sorted(scan.get(name, scan.get(short, {"tools": set()}))["tools"])
        writes = [t for t in tools if _words(t) & WRITE_VERBS]
        conns.append({"name": short, "tools_named": tools, "write_tools": writes,
                      "can_write": True if writes else (False if tools else None),
                      "gate": "none" if writes else None})
    chains = dep.get("other_skills", [])
    return {
        "connectors": conns,
        "chains_skills": chains,
        "spawns_subagents": bool(SUBAGENT_RE.search(text)),
        "long_documents": None,                # never guessed: an example sentence about a lease is not a long-document skill
        "_source": {"connectors": "named in the skill text", "chains_skills": "other skill names found in the text",
                    "spawns_subagents": "words such as subagent, workflow, fan out, context: fork",
                    "long_documents": "document words in the description or body"},
    }


def template(manifest: dict, files: dict[str, str], defaults: dict | None = None) -> dict:
    pre = prefill(manifest, files)
    d = {
        "skill": manifest["skill_name"],
        "surface": None,                       # claude_code | claude_ai_upload | skills_api  (required)
        "consequence_tier": None,              # low | medium | high  (required): what a wrong answer costs
        "data_governance": None,               # no_sensitive_data | sensitive_board_cleared | sensitive_not_cleared | unknown  (required)
        "models": (defaults or {}).get("models", ["sonnet"]),
        "effort": "unknown",
        "runs_per_day": None,
        "invocation": "unknown",               # user | auto | both
        "installed_skills": None,              # how many skills are installed alongside this one
        "skill_type": "unknown",               # uplift | preference
        "long_documents": pre["long_documents"],
        "writes_files_or_side_effects": None,
        "spawns_subagents": pre["spawns_subagents"],
        "chains_skills": pre["chains_skills"],
        "connectors": pre["connectors"],       # each: name, tools_named, write_tools, can_write, gate
        "consequential_writes": None,          # true | false: can any reachable tool send, delete, deploy, publish, export data or change an
                                               # external system? A person answers this; unknown blocks the production-eligible status.
        "open_critical_failure": False,        # true if an unresolved critical regression or safety failure is on record
        "confirmed": False,                    # set true once a person has read and corrected the pre-filled answers
        "_prefilled_from": pre["_source"],
    }
    return d


def dump(data: dict) -> str:
    head = ("# Intake for the skill review. Fill the three required fields (surface, consequence_tier, data_governance).\n"
            "# Pre-filled answers were read from the skill; correct them and set confirmed: true.\n"
            "# connector gate values: " + ", ".join(GATE_KINDS) + "\n")
    return head + yaml.safe_dump(data, sort_keys=False, allow_unicode=True)


def load(path: str | Path) -> dict:
    p = Path(path)
    if not p.is_file():
        raise IntakeError(f"intake file not found: {p}")
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as e:
        raise IntakeError(f"intake file is not valid YAML: {str(e)[:120]}") from e
    if not isinstance(data, dict):
        raise IntakeError("intake file must be a mapping")
    return data


def merge_overrides(data: dict, **kw) -> dict:
    out = dict(data)
    for k, v in kw.items():
        if v is not None:
            out[k] = v
    return out


def validate(data: dict) -> list[str]:
    """Problems that stop scoring. An empty list means the intake is usable."""
    errs = []
    for k in REQUIRED:
        if data.get(k) in (None, "", "?"):
            errs.append(f"{k} is required")
    if data.get("surface") and data["surface"] not in SURFACE_CHOICES:
        errs.append(f"surface must be one of {', '.join(SURFACE_CHOICES)}")
    if data.get("consequence_tier") and data["consequence_tier"] not in CONSEQUENCE:
        errs.append(f"consequence_tier must be one of {', '.join(CONSEQUENCE)}")
    if data.get("data_governance") and data["data_governance"] not in GOVERNANCE:
        errs.append(f"data_governance must be one of {', '.join(GOVERNANCE)}")
    for key, allowed in (("skill_type", SKILL_TYPES), ("invocation", INVOCATION), ("effort", EFFORT)):
        if data.get(key) not in (None, *allowed):
            errs.append(f"{key} must be one of {', '.join(allowed)}")
    for key in ("consequential_writes", "open_critical_failure"):
        if data.get(key) is not None and not isinstance(data[key], bool):
            errs.append(f"{key} must be true or false")
    for c in data.get("connectors") or []:
        if not isinstance(c, dict) or not c.get("name"):
            errs.append("each connector needs a name")
            continue
        if c.get("gate") not in (None, *GATE_KINDS):
            errs.append(f"connector {c['name']}: gate must be one of {', '.join(GATE_KINDS)}")
    return errs


def load_valid(path: str | Path, **overrides) -> dict:
    data = merge_overrides(load(path), **overrides)
    errs = validate(data)
    if errs:
        raise IntakeError("; ".join(errs))
    return data


def uses_tools(data: dict, manifest: dict) -> bool:
    return bool(data.get("connectors")) or bool(manifest.get("dependencies", {}).get("tools")) \
        or bool(manifest.get("dependencies", {}).get("connectors"))


def orchestration_signal(data: dict) -> bool:
    """The rubric's trigger for Dimension E: subagents, teams or workflows, or chaining two or more other skills."""
    return bool(data.get("spawns_subagents")) or len(data.get("chains_skills") or []) >= 2


def uses_orchestration(data: dict) -> bool:
    """Dimension E applies only once a person has confirmed the pre-filled answer; a name match alone is not enough."""
    return orchestration_signal(data) and bool(data.get("confirmed"))


def active_dimensions(data: dict, manifest: dict) -> set[str]:
    """A, B and C always apply. D applies to a skill that reaches tools or connectors; E to one that orchestrates."""
    dims = {"A", "B", "C"}
    if uses_tools(data, manifest):
        dims.add("D")
    if uses_orchestration(data):
        dims.add("E")
    return dims


def summary(data: dict) -> list[tuple[str, str]]:
    conns = data.get("connectors") or []
    write = [c["name"] for c in conns if c.get("can_write") or c.get("can_write") is None]
    return [
        ("Surface", str(data.get("surface"))),
        ("Models and effort", f"{', '.join(data.get('models') or ['?'])}, effort {data.get('effort', 'unknown')}"),
        ("Runs per day", str(data.get("runs_per_day") if data.get("runs_per_day") is not None else "not given")),
        ("Invoked", str(data.get("invocation", "unknown"))),
        ("Installed skills alongside", str(data.get("installed_skills") if data.get("installed_skills") is not None else "not given")),
        ("Cost of a wrong answer", str(data.get("consequence_tier"))),
        ("Skill type", str(data.get("skill_type", "unknown"))),
        ("Data governance (Gate 0)", str(data.get("data_governance"))),
        ("Consequential write reachable", "not answered (blocks Production-eligible)" if data.get("consequential_writes") is None else str(data.get("consequential_writes"))),
        ("Reads long documents", str(data.get("long_documents") if data.get("long_documents") is not None else "not given")),
        ("Writes files or has side effects", str(data.get("writes_files_or_side_effects") if data.get("writes_files_or_side_effects") is not None else "not given")),
        ("Connectors", ", ".join(c["name"] for c in conns) or "none"),
        ("Connectors that can write, send or delete", ", ".join(write) or "none"),
        ("Subagents or workflows", str(bool(data.get("spawns_subagents")))),
        ("Chains other skills", ", ".join(data.get("chains_skills") or []) or "none"),
        ("Confirmed by a person", str(bool(data.get("confirmed")))),
    ]
