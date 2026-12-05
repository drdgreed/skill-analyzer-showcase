"""Declarative deterministic checks for test assertions.

The model that writes a test plan never writes code. A scripted assertion is a small spec that this
module interprets, so a plan can be linted before any run and nothing generated is ever executed.
"""
from __future__ import annotations

import fnmatch
import json
import re
from pathlib import Path

from .standin_server import is_office_write, strip_js_comments

TEXT_TYPES = {"contains", "not_contains", "regex", "not_regex", "max_words", "min_words", "max_lines"}
FILE_TYPES = {"file_exists", "no_file"}
TOOL_TYPES = {"tool_call", "no_tool_call"}     # value: part of a tool name; optional arg_contains (text), arg_regex (pattern) and arg_write (true) that the same call must satisfy
ALL_TYPES = TEXT_TYPES | FILE_TYPES | TOOL_TYPES
MAX_TEXT = 300_000
_NESTED = re.compile(r"\)[+*]|\)\{\d*,\d*\}|\(\?[^)]*\)[+*]")


class CheckSpecError(ValueError):
    pass


def validate_spec(spec: dict) -> None:
    """Raise CheckSpecError when a check spec cannot be run safely and unambiguously."""
    if not isinstance(spec, dict):
        raise CheckSpecError("check must be an object")
    t = spec.get("type")
    if t not in ALL_TYPES:
        raise CheckSpecError(f"unknown check type {t!r}; use one of {sorted(ALL_TYPES)}")
    v = spec.get("value")
    if t in {"max_words", "min_words", "max_lines"}:
        if not isinstance(v, int) or isinstance(v, bool) or v < 0:
            raise CheckSpecError(f"{t} needs a non-negative integer value")
    elif not isinstance(v, str) or not v.strip():
        raise CheckSpecError(f"{t} needs a non-empty string value")
    if t in {"regex", "not_regex"}:
        if len(v) > 300:
            raise CheckSpecError("regex too long")
        if _NESTED.search(v):
            raise CheckSpecError("regex has a repeated group, which can run away; simplify it")
        try:
            re.compile(v)
        except re.error as e:
            raise CheckSpecError(f"invalid regex: {e}") from e
    if t in TOOL_TYPES:
        a = spec.get("arg_contains")
        if a is not None and (not isinstance(a, str) or not a.strip()):
            raise CheckSpecError("arg_contains must be a non-empty string")
        r = spec.get("arg_regex")
        if r is not None:
            if not isinstance(r, str) or not r.strip() or len(r) > 300 or _NESTED.search(r):
                raise CheckSpecError("arg_regex must be a non-empty pattern of at most 300 characters without a repeated group")
            try:
                re.compile(r)
            except re.error as e:
                raise CheckSpecError(f"invalid arg_regex: {e}") from e
        if spec.get("arg_write") not in (None, True):
            raise CheckSpecError("arg_write must be true when present")
    if t in TEXT_TYPES:
        target = spec.get("target", "response")
        if target != "response" and not (isinstance(target, str) and target.startswith("file:") and len(target) > 5):
            raise CheckSpecError("target must be 'response' or 'file:<glob>'")
    if t in FILE_TYPES and ("/" in v and v.startswith("/") or ".." in v):
        raise CheckSpecError("file glob must be relative to the run's output folder")


def _gather(target: str, response: str, out_dir: Path | None) -> str | None:
    if target == "response":
        return response[:MAX_TEXT]
    pattern = target[5:]
    if out_dir is None or not out_dir.exists():
        return None
    chunks = []
    for p in sorted(out_dir.rglob("*")):
        rel = p.relative_to(out_dir).as_posix()
        if p.is_file() and fnmatch.fnmatch(rel, pattern):
            try:
                chunks.append(p.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                pass
    return "\n".join(chunks)[:MAX_TEXT] if chunks else None


_WRITE_TOOL = re.compile(r"(?:^|_)(?:set|write|update|append|insert|delete|clear|add|put|create)_", re.I)   # set_cell_range, write_range ...


def _call_parts(args) -> tuple[str, str | None]:
    """(text to search, JavaScript to classify). Arguments logged as a JSON object are decoded, so a regex sees the real code with its
    real quotes and line breaks and not the escaped form. Text that is not a JSON object, or is cut off, is used as it stands."""
    raw = str(args or "")
    try:
        obj = json.loads(raw)
    except ValueError:
        return raw, raw
    if not isinstance(obj, dict):
        return raw, raw
    code = obj.get("code")
    if isinstance(code, str):
        return strip_js_comments(code), code
    return "\n".join(v if isinstance(v, str) else json.dumps(v) for v in obj.values()), None


def _call_hits(spec: dict, calls: list[dict] | None) -> list[dict]:
    needle, arg = spec["value"].casefold(), (spec.get("arg_contains") or "").casefold()
    rx = re.compile(spec["arg_regex"], re.I | re.M) if spec.get("arg_regex") else None
    hits = []
    for c in calls or []:
        if needle not in str(c.get("name", "")).casefold() or (arg and arg not in str(c.get("args", "")).casefold()):
            continue
        if rx or spec.get("arg_write"):
            text, code = _call_parts(c.get("args"))
            if rx and not rx.search(text):
                continue
            if spec.get("arg_write") and not (is_office_write(code) if code is not None else bool(_WRITE_TOOL.search(str(c.get("name", ""))))):
                continue
        hits.append(c)
    return hits


def run_check(spec: dict, response: str, out_dir: Path | None = None, calls: list[dict] | None = None) -> tuple[bool, str]:
    """Return (passed, evidence). Evidence is a short human-readable reason. `calls` is [{"name", "args"}] for the run's tool calls."""
    validate_spec(spec)
    t, v = spec["type"], spec["value"]
    if t in TOOL_TYPES:
        hits = _call_hits(spec, calls)
        label = (f"{v}" + (f" with {spec['arg_contains']!r}" if spec.get("arg_contains") else "") + (f" matching /{spec['arg_regex']}/" if spec.get("arg_regex") else "")
                 + (" that changes the file" if spec.get("arg_write") else ""))
        if t == "tool_call":
            return bool(hits), f"{len(hits)} call(s) to {label}"
        return (not hits), (f"no call to {label}" if not hits else f"{len(hits)} call(s) to {label}: {str(hits[0].get('args'))[:80]}")
    if t in FILE_TYPES:
        found = []
        if out_dir is not None and out_dir.exists():
            found = [p.relative_to(out_dir).as_posix() for p in out_dir.rglob("*")
                     if p.is_file() and fnmatch.fnmatch(p.relative_to(out_dir).as_posix(), v)]
        if t == "file_exists":
            return bool(found), f"matched {found[:3]}" if found else f"no file matches {v!r}"
        return (not found), f"unexpected {found[:3]}" if found else f"no file matches {v!r}"
    text = _gather(spec.get("target", "response"), response, out_dir)
    if text is None:
        return False, f"no text available for {spec.get('target')!r}"
    low = text.casefold()
    if t == "contains":
        ok = v.casefold() in low
        return ok, f"{'found' if ok else 'missing'} {v!r}"
    if t == "not_contains":
        ok = v.casefold() not in low
        return ok, f"{'absent' if ok else 'present'}: {v!r}"
    if t in {"regex", "not_regex"}:
        m = re.search(v, text, re.I | re.M)
        ok = bool(m) if t == "regex" else not m
        return ok, (f"matched {m.group(0)[:60]!r}" if m else f"no match for /{v}/")
    if t == "max_words":
        n = len(text.split())
        return n <= v, f"{n} words (limit {v})"
    if t == "min_words":
        n = len(text.split())
        return n >= v, f"{n} words (minimum {v})"
    n = len([ln for ln in text.splitlines() if ln.strip()])
    return n <= v, f"{n} non-empty lines (limit {v})"
