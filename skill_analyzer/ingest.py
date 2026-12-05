"""Step 1: ingest a skill folder or .skill package into manifest.json.

Everything here is mechanical. No model reads the skill; the only model use is exact token counting,
which sends file text to a tool-free headless call and reads back the token usage.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import sys
import tempfile
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

from . import schemas
from .tokens import TokenCounter, estimate_tokens

SCHEMA_VERSION = "1"
STANDARD_KEYS = {"name", "description", "license", "allowed-tools", "metadata", "compatibility"}
SKIP_DIRS = {".git", "__pycache__", "node_modules", ".DS_Store", "evals"}
TEXT_EXT = {
    ".md", ".txt", ".py", ".js", ".mjs", ".ts", ".tsx", ".jsx", ".json", ".yaml", ".yml", ".html",
    ".css", ".csv", ".sh", ".xml", ".toml", ".cfg", ".ini", ".rst", ".mermaid", ".svg", ".tex",
}
BINARY_EXT = {
    ".pptx", ".potx", ".docx", ".dotx", ".xlsx", ".xlsm", ".pdf", ".png", ".jpg", ".jpeg", ".gif",
    ".webp", ".otf", ".ttf", ".woff", ".woff2", ".eps", ".zip", ".idml", ".thmx", ".ico", ".mp4",
}
REF_EXT = (
    r"md|json|py|js|mjs|ts|sh|ya?ml|txt|csv|html|css|pptx?|docx?|xlsx?|pdf|thmx|idml|otf|ttf|"
    r"woff2?|png|jpe?g|eps|svg|zip|potx|dotx"
)
BUNDLE_DIRS = {"references", "scripts", "assets", "templates", "fonts", "logos", "resources",
               "examples", "agents", "lib", "bin", "data", "docs", "schemas"}
TOOL_NAMES = ["Read", "Write", "Edit", "MultiEdit", "Bash", "Glob", "Grep", "WebFetch", "WebSearch",
              "Task", "TaskCreate", "AskUserQuestion", "NotebookEdit", "Skill", "SendUserFile",
              "Artifact"]
CONNECTOR_NAMES = ["SharePoint", "Outlook", "Teams", "Slack", "Meridian", "Google Drive", "Gmail",
                   "Notion", "Asana", "Jira", "Salesforce", "Box", "OneDrive", "Fabric", "Snowflake"]

RISK_PATTERNS = {
    "network": re.compile(r"\b(requests\.|urllib|http\.client|httpx|aiohttp|socket\.|curl\s|wget\s|fetch\(|XMLHttpRequest)"),
    "delete": re.compile(r"\b(os\.remove|os\.unlink|shutil\.rmtree|rm\s+-rf?|rmdir|\.unlink\()"),
    "credential": re.compile(r"(\.ssh|\.aws|\.netrc|keychain|os\.environ\[?.*(KEY|TOKEN|SECRET|PASSWORD)|getenv\(.*(KEY|TOKEN|SECRET|PASSWORD))", re.I),
    "dynamic_exec": re.compile(r"\b(eval\(|exec\(|(?<!re\.)compile\(|__import__|os\.system|shell\s*=\s*True)"),
    "subprocess": re.compile(r"\b(subprocess\.|Popen\(|child_process)"),
}
BLOB_RE = re.compile(r"[A-Za-z0-9+/]{500,}={0,2}")
FM_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)(.*)\Z", re.S)


class IngestError(Exception):
    pass


def open_skill(path: str | Path) -> tuple[Path, Path | None]:
    """Return (skill_root, tempdir_to_clean). Accepts a folder or a .skill/.zip package."""
    path = Path(path).expanduser().resolve()
    if path.is_dir():
        return path, None
    if path.is_file() and path.suffix.lower() in {".skill", ".zip"}:
        tmp = Path(tempfile.mkdtemp(prefix="skill-analyzer-pkg-"))
        with zipfile.ZipFile(path) as z:
            for member in z.namelist():
                target = (tmp / member).resolve()
                if not str(target).startswith(str(tmp.resolve())):
                    raise IngestError(f"unsafe path in package: {member}")
            z.extractall(tmp)
        entries = [p for p in tmp.iterdir() if not p.name.startswith("__MACOSX")]
        root = entries[0] if len(entries) == 1 and entries[0].is_dir() else tmp
        return root, tmp
    raise IngestError(f"not a skill folder or .skill package: {path}")


def parse_frontmatter(text: str) -> dict:
    """Split SKILL.md into frontmatter and body, keeping absolute line numbers for the body."""
    out = {"data": {}, "raw": "", "body": text, "body_start_line": 1, "error": None}
    m = FM_RE.match(text)
    if not m:
        out["error"] = "no YAML frontmatter block found"
        return out
    raw, body = m.group(1), m.group(2)
    out["raw"] = raw
    out["body"] = body
    out["body_start_line"] = text[: m.start(2)].count("\n") + 1
    try:
        data = yaml.safe_load(raw)
        if not isinstance(data, dict):
            raise ValueError("frontmatter is not a mapping")
        out["data"] = data
    except Exception as e:  # noqa: BLE001
        out["error"] = f"frontmatter did not parse: {str(e)[:120]}"
    return out


def _is_text(path: Path) -> bool:
    ext = path.suffix.lower()
    if ext in TEXT_EXT:
        return True
    if ext in BINARY_EXT:
        return False
    try:
        chunk = path.read_bytes()[:8000]
    except OSError:
        return False
    if b"\x00" in chunk:
        return False
    try:
        chunk.decode("utf-8")
        return True
    except UnicodeDecodeError:
        return False


def _role(rel: str) -> str:
    if rel == "SKILL.md":
        return "skill"
    top = rel.split("/")[0]
    if "/" in rel:
        return {"references": "reference", "scripts": "script", "assets": "asset",
                "templates": "template"}.get(top, "other")
    return "reference" if Path(rel).suffix.lower() in {".md", ".txt"} else "other"


def _file_hash(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _scan_script(text: str) -> list[dict]:
    found = []
    for i, line in enumerate(text.splitlines(), 1):
        for kind, rx in RISK_PATTERNS.items():
            if rx.search(line):
                found.append({"kind": kind, "line": i, "snippet": line.strip()[:80]})
    return found[:25]


def _find_refs(body: str, start_line: int, root: Path, rel_files: set[str]) -> list[dict]:
    """Find files the body names that do not exist in the skill."""
    basenames = {Path(f).name for f in rel_files}
    seen: dict[str, dict] = {}
    token_rx = re.compile(r"`([^`\n]+)`")
    abs_rx = re.compile(r"(?<![\w.`-])/(?:mnt|usr|opt|home|tmp|var|etc)/[\w./-]+")
    lines = body.splitlines()
    # A file named on a line that also gives an absolute path lives outside the skill on purpose
    # (for example a sibling skill's scripts), so it is not a missing file.
    external_text = "\n".join(ln for ln in lines if abs_rx.search(ln))
    for idx, line in enumerate(lines):
        stripped = line.lstrip()
        is_table = stripped.startswith("|")
        for m in token_rx.finditer(line):
            ref = m.group(1).strip().rstrip(".,;:)")
            if not re.fullmatch(r"[\w@.\-/]+", ref):
                continue
            is_dir = ref.endswith("/")
            if not is_dir and not re.search(rf"\.(?:{REF_EXT})$", ref, re.I):
                continue
            if ref.startswith(("http", "/", "~", ".", "-")) or "*" in ref:
                continue
            clean = ref.rstrip("/")
            if (root / clean).exists() or (not is_dir and "/" not in clean and clean in basenames):
                continue
            if is_dir and any(f.startswith(clean + "/") for f in rel_files):
                continue
            if clean in external_text or Path(clean).name in external_text:
                continue
            first_dir = clean.split("/")[0] if "/" in clean else None
            in_first_cell = is_table and line.find("|", line.find("|") + 1) > m.start()
            high = bool((first_dir and first_dir in BUNDLE_DIRS) or in_first_cell)
            if clean not in seen:
                seen[clean] = {"ref": ref, "line": start_line + idx,
                               "confidence": "high" if high else "low",
                               "context": line.strip()[:120]}
            elif high and seen[clean]["confidence"] == "low":
                seen[clean]["confidence"] = "high"
    return list(seen.values())


def _dependencies(body: str, desc: str, scripts: dict[str, str], known_skills: list[str],
                  self_name: str) -> dict:
    text = f"{desc}\n{body}"
    tools = sorted({
        t for t in TOOL_NAMES
        if re.search(rf"`{t}`|\b{t} tool\b|\b{t}\(|allowed-tools[^\n]*\b{t}\b", text)
    })
    connectors = set(re.findall(r"mcp__[A-Za-z0-9_]+?(?=__)", text))
    for c in CONNECTOR_NAMES:
        if re.search(rf"\b{re.escape(c)}\b", text):
            connectors.add(c)
    packages: set[str] = set()
    stdlib = getattr(sys, "stdlib_module_names", set())
    for rel, content in scripts.items():
        if rel.endswith(".py"):
            for m in re.finditer(r"^\s*(?:import|from)\s+([A-Za-z_]\w*)", content, re.M):
                if m.group(1) not in stdlib:
                    packages.add(m.group(1))
        elif rel.endswith((".js", ".mjs", ".ts")):
            for m in re.finditer(r"(?:require\(|from\s+)['\"]([^./'\"][^'\"]*)['\"]", content):
                packages.add(m.group(1))
    for m in re.finditer(r"(?:pip3?|npm)\s+install\s+(?:--[\w-]+\s+)*([\w\-\[\]=<>.@/]+)", text):
        packages.add(m.group(1))
    others = sorted({
        s for s in known_skills
        if s != self_name and re.search(rf"(?<![\w-]){re.escape(s)}(?![\w-])", text)
    })
    return {"tools": tools, "connectors": sorted(connectors), "packages": sorted(packages),
            "other_skills": others}


def build_manifest(path: str | Path, counter: TokenCounter | None = None,
                   known_skills: list[str] | None = None, max_workers: int = 3) -> dict:
    root, tmp = open_skill(path)
    try:
        return _build(root, counter, known_skills or [], max_workers)
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)


def _build(root: Path, counter: TokenCounter | None, known_skills: list[str], max_workers: int) -> dict:
    counter = counter or TokenCounter(exact=False)
    issues: list[dict] = []

    skill_md = root / "SKILL.md"
    if not skill_md.exists():
        raise IngestError(f"no SKILL.md in {root}")
    text = skill_md.read_text(encoding="utf-8", errors="replace")
    fm = parse_frontmatter(text)
    if fm["error"]:
        issues.append({"code": "bad_frontmatter", "severity": "error", "message": fm["error"],
                       "file": "SKILL.md", "line": 1})
    data = fm["data"]
    name = str(data.get("name") or root.name)
    description = " ".join(str(data.get("description") or "").split())
    if not description:
        issues.append({"code": "missing_description", "severity": "error", "file": "SKILL.md",
                       "message": "frontmatter has no description, so the skill cannot be triggered"})
    if name != root.name:
        issues.append({"code": "name_mismatch", "severity": "warn", "file": "SKILL.md", "line": 1,
                       "message": f"frontmatter name {name!r} differs from folder name {root.name!r}"})
    extra = sorted(set(data) - STANDARD_KEYS)
    if extra:
        issues.append({"code": "extra_frontmatter_keys", "severity": "info", "file": "SKILL.md",
                       "message": "non-standard frontmatter keys: " + ", ".join(extra)})

    # Walk files.
    entries: list[tuple[str, Path]] = []
    skipped_evals = 0
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(root).as_posix()
        parts = rel.split("/")
        if parts[0] == "evals":
            skipped_evals += 1
            continue
        if any(part in SKIP_DIRS or part.startswith(".") for part in parts):
            continue
        entries.append((rel, p))
    if skipped_evals:
        issues.append({"code": "existing_evals", "severity": "info",
                       "message": f"{skipped_evals} files under evals/ were left out of the size counts"})
    rel_set = {rel for rel, _ in entries}

    body = fm["body"]
    start_line = fm["body_start_line"]

    texts: dict[str, str] = {}
    for rel, p in entries:
        if rel != "SKILL.md" and _is_text(p):
            texts[rel] = p.read_text(encoding="utf-8", errors="replace")

    # Token counts (exact when possible), run in parallel because each exact count is a model call.
    to_count = {"__listing__": f"{name}: {description}", "__frontmatter__": fm["raw"],
                "__body__": body}
    to_count.update(texts)
    with ThreadPoolExecutor(max_workers=max_workers if counter.exact else 1) as pool:
        futures = {k: pool.submit(counter.count, v) for k, v in to_count.items()}
        counts = {k: f.result() for k, f in futures.items()}

    basename_counts: dict[str, int] = {}
    for rel in rel_set:
        basename_counts[Path(rel).name] = basename_counts.get(Path(rel).name, 0) + 1

    files = []
    scripts_text: dict[str, str] = {}
    for rel, p in entries:
        role = _role(rel)
        size = p.stat().st_size
        is_text = rel == "SKILL.md" or rel in texts
        flags: list[str] = []
        tokens, method, lines = None, "none", None
        if rel == "SKILL.md":
            tokens, method = counts["__body__"][0], counts["__body__"][1]
            lines = text.count("\n") + 1
            mentioned = True
        else:
            mentioned = (rel in body) or (
                basename_counts[Path(rel).name] == 1 and Path(rel).name in body)
            if is_text:
                content = texts[rel]
                tokens, method = counts[rel]
                lines = content.count("\n") + 1
                blob_chars = sum(len(m.group(0)) for m in BLOB_RE.finditer(content))
                if blob_chars > 5000 or "data:image" in content[:200000] and blob_chars > 1000:
                    flags.append("embedded_blob")
                    issues.append({
                        "code": "embedded_blob", "severity": "warn", "file": rel,
                        "message": f"about {blob_chars:,} characters of encoded data inside a text file; "
                                   "reading it whole would load it all into context"})
                if tokens and tokens > 20000:
                    flags.append("oversize_text")
                    issues.append({"code": "oversize_text", "severity": "warn", "file": rel,
                                   "message": f"{tokens:,} tokens if read whole"})
                if role == "script" or Path(rel).suffix in {".py", ".js", ".sh", ".mjs", ".ts"}:
                    scripts_text[rel] = content
                    for hit in _scan_script(content):
                        flags.append(f"risk:{hit['kind']}")
                    kinds = sorted({h["kind"] for h in _scan_script(content)})
                    for kind in kinds:
                        sev = "info" if kind in {"delete", "subprocess"} else "warn"
                        first = next(h for h in _scan_script(content) if h["kind"] == kind)
                        issues.append({"code": "risky_script_pattern", "severity": sev, "file": rel,
                                       "line": first["line"],
                                       "message": f"{kind} pattern: {first['snippet']}"})
                    flags = sorted(set(flags))
        files.append({"path": rel, "role": role, "bytes": size, "is_text": is_text, "lines": lines,
                      "tokens": tokens, "tokens_method": method if tokens is not None else "none",
                      "mentioned_in_body": bool(mentioned), "flags": flags})

    body_lines = body.count("\n") + 1
    if body_lines > 500:
        issues.append({"code": "body_over_500_lines", "severity": "warn", "file": "SKILL.md",
                       "message": f"body is {body_lines} lines; the guideline is about 500 or fewer"})

    dangling = _find_refs(body, start_line, root, rel_set)
    for d in dangling:
        if d["confidence"] == "high":
            issues.append({"code": "dangling_reference", "severity": "warn", "file": "SKILL.md",
                           "line": d["line"],
                           "message": f"body names {d['ref']!r}, which is not in the skill"})

    text_files = [f for f in files if f["is_text"] and f["path"] != "SKILL.md"]
    on_demand = sum(f["tokens"] or 0 for f in text_files if f["mentioned_in_body"])
    unref = sum(f["tokens"] or 0 for f in text_files if not f["mentioned_in_body"])
    for f in text_files:
        if not f["mentioned_in_body"]:
            issues.append({"code": "unreferenced_bundled_text", "severity": "info", "file": f["path"],
                           "message": "bundled text file is not mentioned in the SKILL.md body"})

    methods = {m for _, m in counts.values()} | {f["tokens_method"] for f in files if f["tokens"] is not None}
    method = methods.pop() if len(methods) == 1 else "mixed"

    h = hashlib.sha256()
    for rel, p in entries:
        h.update(f"{rel}\0{_file_hash(p)}\n".encode())

    manifest = {
        "schema_version": SCHEMA_VERSION,
        "skill_name": name,
        "folder_name": root.name,
        "description": description,
        "source_hash": h.hexdigest(),
        "frontmatter_keys": sorted(data),
        "tokens_method": method,
        "files": files,
        "levels": {
            "always_loaded_tokens": counts["__listing__"][0],
            "frontmatter_tokens": counts["__frontmatter__"][0],
            "body_tokens": counts["__body__"][0],
            "body_lines": body_lines,
            "on_demand_tokens": on_demand,
            "unreferenced_text_tokens": unref,
        },
        "dependencies": _dependencies(body, description, scripts_text, known_skills, name),
        "dangling_refs": dangling,
        "issues": issues,
    }
    schemas.validate("manifest", manifest)
    return manifest


def numbered_text(root: Path, rel: str, text: str | None = None) -> str:
    """File text with absolute line numbers, so a model can cite lines that a script can verify."""
    content = text if text is not None else (root / rel).read_text(encoding="utf-8", errors="replace")
    return "\n".join(f"{i:>4}: {line}" for i, line in enumerate(content.splitlines(), 1))


def write_manifest(manifest: dict, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "manifest.json"
    path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return path
