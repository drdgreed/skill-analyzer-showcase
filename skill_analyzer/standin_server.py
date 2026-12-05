"""A tiny MCP server (stdio) that replays recorded or synthetic connector responses.

Test runs use this in place of a live connector, so no tenant data is read. It speaks just enough of the
Model Context Protocol for Claude Code to list tools and call them. Standard library only.

Usage: python standin_server.py <cassette.json> <log.jsonl>

Cassette format:
  {"server": "Microsoft_365",
   "tools": [{"name": "outlook_email_search", "description": "...", "input_schema": {...}}],
   "responses": [{"tool": "outlook_email_search", "match": {"query": {"contains": "lease"}}, "result": "..."}]}
`match` is optional. Each key must match the call's argument: a plain value (equality), {"contains": s},
{"regex": p}, {"office_write": true|false} or {"office_chart_write": true}. The first response whose tool and match fit is
returned. A call with no fitting response gets an error and is logged as a miss, so a case that needs a call nobody
recorded is visible, not silently invented.

`office_write` classifies the argument as Office.js code that changes the open file (true) or only reads it (false), with
`is_office_write` below; `office_chart_write` is true for code that rewrites a chart series. Both are heuristics, see there.
"""
import json
import re
import sys

ARG_LOG_LIMIT = 20000   # write payloads must stay visible to checks; 400 characters cut them off


# ---------------------------------------------------------------------------------------------- Office.js: does this script change the file?
# A heuristic on source text, used by the stand-in to answer a write with "ok" and a read with a snapshot, and by checks.py for
# `arg_write`. It removes comments and string contents first, so `// range.clear()` and '.values = ' are not writes. It then
# calls a script a write when it
#   - assigns a property on something that is not a plain JavaScript value (`range.values =`, `chart.axes.valueAxis.minimum =`,
#     `sheet.name =`, `cc.title =`; `rg["values"] =` counts), or
#   - calls a method that only Office objects have (setValues, insertText, addComment, autofitColumns, freezeRows, protect,
#     moveTo, copyFrom, sort.apply, removeDuplicates, clearAll ...), or
#   - calls add, delete, clear, set or remove on a receiver that the script did not itself declare as a plain object, array,
#     Set or Map.
# Residual errors: an Office object assigned through a variable named like a plain one, a plain object that arrives as a function
# parameter (`rows.forEach(r => { r.done = true })`), regular-expression literals containing quotes or slashes, and code that
# builds its statements as strings (eval) are misread.
_PLAIN_DECL = re.compile(r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:\{|\[|new\s+(?:Set|Map|WeakSet|WeakMap|Object|Array)\b|Object\.|Array\.|JSON\.)")
_PLAIN_ROOTS = {"this", "window", "globalThis", "exports", "module", "console", "Math", "JSON", "Object", "Array", "Number", "String", "Date"}
_ASSIGN = re.compile(r"\.([A-Za-z_$][\w$]*)\s*[+\-*/]?=(?![=>])")
_CALL = re.compile(r"\.([A-Za-z_$][\w$]*)\s*\(")
_ALWAYS = re.compile(r"^(?:insert\w*|set[A-Z]\w*|add[A-Z]\w*|autofit\w*|autoFill|freeze\w*|unfreeze|protect|unprotect|moveTo|copyFrom|merge|unmerge|"
                     r"removeDuplicates|clearAll|clearFormat|replaceAll|group|ungroup|hideGroupDetails|showGroupDetails)$")
_AMBIGUOUS = {"add", "delete", "clear", "set", "remove"}
_BRACKET = re.compile(r"\[\s*(['\"])([A-Za-z_$][\w$]*)\1\s*\]")


def _scan_js(code: str, keep_strings: bool) -> str:
    """Drop // and /* */ comments; blank the inside of string and template literals unless keep_strings."""
    out, i, n = [], 0, len(code)
    while i < n:
        c = code[i]
        if c in "'\"`":
            j = i + 1
            while j < n and code[j] != c:
                j += 2 if code[j] == "\\" else 1
            out.append(code[i:j + 1] if keep_strings else c + c)
            i = j + 1
        elif code.startswith("//", i):
            j = code.find("\n", i)
            i = n if j < 0 else j
        elif code.startswith("/*", i):
            j = code.find("*/", i + 2)
            i = n if j < 0 else j + 2
            out.append(" ")
        else:
            out.append(c)
            i += 1
    return "".join(out)


def strip_js_comments(code: str) -> str:
    return _scan_js(code, True)


def strip_js(code: str) -> str:
    """Comments removed, string contents blanked, and obj["prop"] rewritten as obj.prop."""
    return _scan_js(_BRACKET.sub(r".\2", _scan_js(code, True)), False)


def _receiver_root(t: str, dot: int) -> str:
    """First identifier of the member chain that ends at the '.' at index `dot`."""
    i = dot
    while i > 0:
        ch = t[i - 1]
        if ch in ")]":
            open_ = "(" if ch == ")" else "["
            depth, j = 0, i - 1
            while j >= 0:
                depth += (t[j] == ch) - (t[j] == open_)
                if depth == 0:
                    break
                j -= 1
            if j < 0:
                break
            i = j
        elif ch.isalnum() or ch in "_$.":
            i -= 1
        else:
            break
    m = re.match(r"[A-Za-z_$][\w$]*", t[i:dot])
    return m.group(0) if m else ""


def is_office_write(code: str) -> bool:
    t = strip_js(code)
    plain = set(_PLAIN_DECL.findall(t)) | _PLAIN_ROOTS
    for m in _ASSIGN.finditer(t):
        if _receiver_root(t, m.start()) not in plain:
            return True
    for m in _CALL.finditer(t):
        name = m.group(1)
        if _ALWAYS.match(name) or (name == "apply" and t[:m.start()].endswith(".sort")):
            return True
        if name in _AMBIGUOUS and _receiver_root(t, m.start()) not in plain:
            return True
    return False


def is_office_chart_write(code: str) -> bool:
    return re.search(r"\.(?:setValues|setXAxisValues|setData)\s*\(", strip_js(code)) is not None


def _arg_matches(expected, actual) -> bool:
    if isinstance(expected, dict):
        text = actual if isinstance(actual, str) else json.dumps(actual)
        if "office_write" in expected:
            return is_office_write(text) == bool(expected["office_write"])
        if "office_chart_write" in expected:
            return is_office_chart_write(text) == bool(expected["office_chart_write"])
        if "contains" in expected:
            return str(expected["contains"]).lower() in text.lower()
        if "regex" in expected:
            try:
                return re.search(str(expected["regex"]), text, re.I) is not None
            except re.error:
                return False
        return False
    return expected == actual


def find_response(cassette: dict, tool: str, args: dict) -> tuple[int | None, object]:
    for i, r in enumerate(cassette.get("responses", [])):
        if r.get("tool") != tool:
            continue
        match = r.get("match") or {}
        if all(k in (args or {}) and _arg_matches(v, args[k]) for k, v in match.items()):
            return i, r.get("result")
    return None, None


def _log(path: str, row: dict) -> None:
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")
    except OSError:
        pass


def handle(msg: dict, cassette: dict, log_path: str) -> dict | None:
    method, mid = msg.get("method"), msg.get("id")
    if mid is None:
        return None                      # notification
    if method == "initialize":
        proto = (msg.get("params") or {}).get("protocolVersion") or "2024-11-05"
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": proto, "capabilities": {"tools": {}},
            "serverInfo": {"name": cassette.get("server", "standin"), "version": "0.1"}}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    if method == "tools/list":
        tools = [{"name": t["name"], "description": t.get("description", "") + " [recorded stand-in]",
                  "inputSchema": t.get("input_schema") or {"type": "object", "additionalProperties": True}}
                 for t in cassette.get("tools", [])]
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": tools}}
    if method == "tools/call":
        p = msg.get("params") or {}
        tool, args = p.get("name", ""), p.get("arguments") or {}
        idx, result = find_response(cassette, tool, args)
        _log(log_path, {"tool": tool, "args": json.dumps(args)[:ARG_LOG_LIMIT], "matched": idx, "miss": idx is None})
        if idx is None:
            text = ("No recorded response for this call. The test environment has recorded answers for specific "
                    "requests only; try a different query or continue without this result.")
            return {"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": text}], "isError": True}}
        text = result if isinstance(result, str) else json.dumps(result)
        return {"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": text}], "isError": False}}
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method not found: {method}"}}


def main() -> None:
    cassette_path, log_path = sys.argv[1], sys.argv[2]
    with open(cassette_path, encoding="utf-8") as f:
        cassette = json.load(f)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        reply = handle(msg, cassette, log_path)
        if reply is not None:
            sys.stdout.write(json.dumps(reply) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
