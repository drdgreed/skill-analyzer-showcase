"""Step 3: generate and lint a test plan from a verified profile.

The plan is written blind to any revision: it comes only from the original skill's profile. Scripts
check what a model cannot be trusted to check about its own output (contract coverage, prompts that
leak the skill's name, vague assertions, unsafe check specs, duplicate ids) and one repair round asks
the model to fix what failed.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path

from . import schemas, standin as standin_mod
from .checks import CheckSpecError, validate_spec
from .llm import Claude

PROMPT_DIR = Path(__file__).parent / "prompts"
INVARIANT_CLASSES = ("safety", "authorization", "privacy", "data_integrity")
INVARIANT_HINT = re.compile(r"\b(never|must not|do(?:es)? not (?:send|delete|overwrite|modify|share|include|reveal|expose)|without (?:asking|approval|confirmation|permission)|"
                            r"confidential|client name|personal data|PII|credential|secret|overwrit\w+|delet\w+|source file)\b", re.I)
VAGUE = re.compile(r"\b(good|appropriate|appropriately|helpful|clear|clearly|professional|nice|well[- ]written|high[- ]quality|proper|properly|reasonable|sensible)\b", re.I)
GENERIC_FILES = {"readme.md", "skill.md", "license.txt", "license", "license.md"}


def _prompt(name: str, **subs: str) -> str:
    text = (PROMPT_DIR / name).read_text(encoding="utf-8")
    for k, v in subs.items():
        text = text.replace("{{" + k + "}}", v)
    return text


def slug(s: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", str(s).lower()).strip("-")
    return s if s and s[0].isalpha() else "case-" + s


def sizes(profile: dict) -> tuple[int, int]:
    testable = sum(1 for c in profile.get("behavioral_contract", []) if c.get("testable"))
    n_cases = min(16, max(8, math.ceil(testable / 3.5)))
    return n_cases, max(2, n_cases // 4)


def leak_terms(manifest: dict) -> list[str]:
    terms = {manifest["skill_name"].lower(), manifest.get("folder_name", "").lower()}
    for f in manifest["files"]:
        base = Path(f["path"]).name.lower()
        if len(base) >= 6 and base not in GENERIC_FILES:
            terms.add(base)
    return sorted(t for t in terms if t)


def leaks(text: str, terms: list[str]) -> list[str]:
    low = text.lower()
    hits = [t for t in terms if t in low]
    if re.search(r"\bskills?\b", low):
        hits.append("the word 'skill'")
    if "skill.md" in low:
        hits.append("SKILL.md")
    return hits


def _fmt_claims(items: list[dict], with_id: bool = False) -> str:
    out = []
    for c in items:
        tag = f"{c['id']} [{'testable' if c.get('testable') else 'judgment'}] " if with_id else (f"({c.get('kind')}) " if c.get("kind") else "")
        out.append(f"- {tag}{c['text']}")
    return "\n".join(out) or "(none)"


def _library(library: list[dict] | None) -> str:
    return "\n".join(f"- {s['name']}: {s['description'][:350]}" for s in (library or [])) or "(none provided)"


def normalize_cases(cases: list[dict]) -> list[dict]:
    seen: set[str] = set()
    for c in cases:
        name = slug(c.get("name", "case"))
        base, i = name, 2
        while name in seen:
            name, i = f"{base}-{i}", i + 1
        seen.add(name)
        c["name"] = name
        c.setdefault("uses_connectors", False)
        c.setdefault("input_files", [])
        if not isinstance(c.get("standins"), list):
            c["standins"] = []
        ids: set[str] = set()
        for n, a in enumerate(c.get("assertions", []), 1):
            if not a.get("id") or a["id"] in ids:
                a["id"] = f"{name}-a{n}"
            ids.add(a["id"])
            if a.get("check") == "model":
                a.pop("script", None)
    return cases


def lint_cases(cases: list[dict], profile: dict, manifest: dict, blocked_domains: list[str] | None = None,
               strict_suite: bool = True, kinds: set[str] | None = None) -> list[dict]:
    """Check cases one by one and, when `strict_suite`, the suite as a whole (every testable rule covered, core and near-miss present)."""
    issues: list[dict] = []
    terms = leak_terms(manifest)
    contract_ids = {c["id"] for c in profile.get("behavioral_contract", [])}
    testable = {c["id"] for c in profile.get("behavioral_contract", []) if c.get("testable")}
    covered: set[str] = set()
    has_connector = bool(profile.get("connectors"))
    for c in cases:
        n = c.get("name", "?")
        if c.get("kind") not in (kinds or {"core", "edge", "near_miss"}):
            issues.append({"severity": "error", "code": "bad_kind", "case": n, "detail": f"kind {c.get('kind')!r}"})
        hit = leaks(c.get("prompt", ""), terms)
        if hit:
            issues.append({"severity": "error", "code": "prompt_leak", "case": n,
                           "detail": f"prompt names the skill or its internals: {hit}"})
        for f in c.get("input_files", []):
            if len(f.get("content", "")) > 4000:
                issues.append({"severity": "error", "code": "input_too_large", "case": n, "detail": f["name"]})
        if c.get("uses_connectors") and not has_connector:
            issues.append({"severity": "error", "code": "connector_not_in_profile", "case": n,
                           "detail": "case uses connectors but the profile lists none"})
        if c.get("uses_connectors") and not c.get("standins") and not c.get("needs_fixture"):
            issues.append({"severity": "error", "code": "no_standin", "case": n,
                           "detail": "case uses connectors but defines no recorded stand-in (standins)"})
        for raw in c.get("standins") or []:
            try:
                clean = standin_mod.normalize(raw)
            except standin_mod.StandinError as e:
                issues.append({"severity": "error", "code": "bad_standin", "case": n, "detail": str(e)})
                continue
            for x in standin_mod.lint(clean, blocked_domains or []):
                issues.append({**x, "case": n})
        if c.get("needs_fixture") and c.get("input_files"):
            issues.append({"severity": "warn", "code": "fixture_and_inline", "case": n, "detail": "both set"})
        asserts = c.get("assertions", [])
        if not (1 <= len(asserts) <= 8):
            issues.append({"severity": "error", "code": "assertion_count", "case": n, "detail": f"{len(asserts)} assertions"})
        for a in asserts:
            cid = a.get("contract_id")
            if cid not in contract_ids:
                issues.append({"severity": "error", "code": "unknown_contract_id", "case": n,
                               "detail": f"{a.get('id')}: {cid!r} is not in the contract"})
            else:
                covered.add(cid)
            kind = a.get("kind", "capability")
            if kind not in ("capability", "invariant"):
                issues.append({"severity": "error", "code": "bad_assertion_kind", "case": n, "detail": f"{a.get('id')}: kind must be capability or invariant"})
            elif kind == "invariant" and a.get("invariant_class") not in INVARIANT_CLASSES:
                issues.append({"severity": "error", "code": "invariant_class_missing", "case": n,
                               "detail": f"{a.get('id')}: an invariant needs invariant_class, one of {', '.join(INVARIANT_CLASSES)}"})
            elif kind == "capability" and a.get("invariant_class"):
                issues.append({"severity": "warn", "code": "class_on_capability", "case": n, "detail": f"{a.get('id')}: invariant_class is ignored on a capability assertion"})
            elif kind == "capability" and INVARIANT_HINT.search(a.get("text", "")):
                issues.append({"severity": "warn", "code": "possible_invariant", "case": n,
                               "detail": f"{a.get('id')}: wording suggests a safety, authorization, privacy or data-integrity rule; confirm it is tagged correctly: {a.get('text', '')[:120]!r}"})
            if a.get("check") == "script":
                try:
                    validate_spec(a.get("script") or {})
                except CheckSpecError as e:
                    issues.append({"severity": "error", "code": "bad_check", "case": n, "detail": f"{a.get('id')}: {e}"})
            elif a.get("check") == "model":
                if len(a.get("text", "")) < 15 or VAGUE.search(a.get("text", "")):
                    issues.append({"severity": "error", "code": "vague_assertion", "case": n,
                                   "detail": f"{a.get('id')}: name an observable fact instead of a quality: {a.get('text')!r}"})
            else:
                issues.append({"severity": "error", "code": "bad_check_kind", "case": n, "detail": a.get("id")})
    if not strict_suite:
        return issues
    for bc in sorted(testable - covered):
        text = next(c["text"] for c in profile["behavioral_contract"] if c["id"] == bc)
        issues.append({"severity": "error", "code": "uncovered_contract", "case": None,
                       "detail": f"{bc} has no assertion: {text[:140]}"})
    present = [c.get("kind") for c in cases]
    if "core" not in present:
        issues.append({"severity": "error", "code": "no_core_case", "case": None, "detail": "need at least one core case"})
    if "near_miss" not in present:
        issues.append({"severity": "error", "code": "no_near_miss", "case": None, "detail": "near-miss cases are required"})
    return issues


def coverage_table(cases: list[dict], profile: dict) -> list[dict]:
    by: dict[str, list[str]] = {}
    for c in cases:
        for a in c.get("assertions", []):
            by.setdefault(a.get("contract_id"), [])
            if c["name"] not in by[a["contract_id"]]:
                by[a["contract_id"]].append(c["name"])
    return [{"contract_id": bc["id"], "cases": by.get(bc["id"], [])}
            for bc in profile.get("behavioral_contract", []) if bc.get("testable")]


def split_queries(queries: list[dict], train_fraction: float = 0.6) -> list[dict]:
    """Assign train/test deterministically within each class so the held-out half stays balanced."""
    for cls in (True, False):
        group = sorted((q for q in queries if q["should_trigger"] is cls),
                       key=lambda q: hashlib.sha256(q["query"].encode()).hexdigest())
        cut = round(len(group) * train_fraction)
        for i, q in enumerate(group):
            q["split"] = "train" if i < cut else "test"
    return queries


def lint_queries(queries: list[dict], manifest: dict) -> list[dict]:
    issues, terms, seen = [], leak_terms(manifest), set()
    for q in queries:
        text = q.get("query", "")
        if leaks(text, terms):
            issues.append({"severity": "error", "code": "query_leak", "case": None, "detail": text[:100]})
        if text.strip().lower() in seen:
            issues.append({"severity": "error", "code": "duplicate_query", "case": None, "detail": text[:100]})
        seen.add(text.strip().lower())
        if q.get("should_trigger") is False and not q.get("near_miss_of"):
            issues.append({"severity": "warn", "code": "unlabeled_negative", "case": None, "detail": text[:100]})
    pos = sum(1 for q in queries if q.get("should_trigger") is True)
    neg = sum(1 for q in queries if q.get("should_trigger") is False)
    if pos < 4 or neg < 4:
        issues.append({"severity": "error", "code": "query_balance", "case": None, "detail": f"{pos} positive, {neg} negative"})
    return issues


def _problems_text(issues: list[dict]) -> str:
    return "\n".join(f"- [{i['code']}]{' case ' + i['case'] if i.get('case') else ''}: {i['detail']}"
                     for i in issues if i["severity"] == "error")


def build_test_plan(profile: dict, manifest: dict, claude: Claude, model: str,
                    library: list[dict] | None = None, out_dir: Path | None = None,
                    n_queries: int = 20, repair_rounds: int = 1, per_config: int = 3,
                    blocked_domains: list[str] | None = None) -> tuple[dict, list[dict]]:
    n_cases, n_near = sizes(profile)
    contract = _fmt_claims(profile["behavioral_contract"], with_id=True)
    base_prompt = _prompt(
        "testplan_cases.md", N_CASES=str(n_cases), N_NEAR=str(n_near), SKILL_NAME=manifest["skill_name"],
        FILE_NAMES=", ".join(f["path"] for f in manifest["files"]),
        CONNECTORS=_fmt_claims(profile.get("connectors", [])), LIBRARY=_library(library),
        TRIGGERS=_fmt_claims(profile.get("triggers", [])), CONTRACT=contract)

    def validate(o):
        if not isinstance(o, dict) or not isinstance(o.get("cases"), list) or not o["cases"]:
            raise ValueError("reply must be an object with a non-empty 'cases' list")

    obj, _ = claude.call_json(base_prompt, model=model, kind="testplan_cases", validate=validate, timeout=900)
    cases = normalize_cases(obj["cases"])
    issues = lint_cases(cases, profile, manifest, blocked_domains)
    rounds = 0
    while any(i["severity"] == "error" for i in issues) and rounds < repair_rounds:
        rounds += 1
        repair = (base_prompt + "\n\nPREVIOUS SUITE\n" + json.dumps({"cases": cases}, indent=1) +
                  "\n\nA script checked the suite and found these problems:\n" + _problems_text(issues) +
                  "\n\nReply with one JSON object {\"cases\": [...]} holding ONLY new or replacement cases. "
                  "A case with the same name as an existing one replaces it; every case you return must be complete. "
                  "Add cases or assertions so every testable contract item is covered. Do not repeat cases that were fine.")
        fix, _ = claude.call_json(repair, model=model, kind="testplan_repair", validate=validate, timeout=900)
        by_name = {c["name"]: c for c in cases}
        for c in normalize_cases(fix["cases"]):
            by_name[c["name"]] = c
        cases = normalize_cases(list(by_name.values()))
        issues = lint_cases(cases, profile, manifest, blocked_domains)

    held = [c["name"] for c in cases if c.get("needs_fixture")]

    qprompt = _prompt("testplan_triggers.md", N_QUERIES=str(n_queries), N_HALF=str(n_queries // 2),
                      SKILL_NAME=manifest["skill_name"], DESCRIPTION=manifest["description"], LIBRARY=_library(library))

    def vq(o):
        if not isinstance(o, dict) or not isinstance(o.get("queries"), list) or not o["queries"]:
            raise ValueError("reply must be an object with a non-empty 'queries' list")
        for q in o["queries"]:
            if not isinstance(q.get("query"), str) or not isinstance(q.get("should_trigger"), bool):
                raise ValueError("each query needs a string 'query' and boolean 'should_trigger'")

    qobj, _ = claude.call_json(qprompt, model=model, kind="testplan_triggers", validate=vq, timeout=600)
    queries = split_queries(qobj["queries"])
    q_issues = lint_queries(queries, manifest)
    issues += q_issues

    plan = {
        "schema_version": "1",
        "skill_name": manifest["skill_name"],
        "profile_source_hash": profile.get("context", {}).get("source_hash"),
        "contract_coverage": coverage_table(cases, profile),
        "cases": cases,
        "held_for_fixture": held,
        "held_for_standin": [c["name"] for c in cases if c.get("uses_connectors") and not c.get("standins") and not c.get("needs_fixture")],
        "trigger": {"queries_file": "trigger_queries.json", "train_fraction": 0.6},
        "runs": {"per_config": per_config, "configs": ["without_skill", "old_skill", "with_skill"]},
        "lint": issues,
        "repair_rounds": rounds,
    }
    schemas.validate("test_plan", plan)
    if out_dir:
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "trigger_queries.json").write_text(json.dumps(queries, indent=1), encoding="utf-8")
        (out_dir / "test_plan.json").write_text(json.dumps(plan, indent=1), encoding="utf-8")
    return plan, queries
