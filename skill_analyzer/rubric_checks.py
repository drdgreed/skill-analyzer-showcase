"""Automatic checks bound to rubric ids.

Each function reads the skill (and, where the check needs it, the intake, the library and measured results) and
returns a score record. Rules:

* A check that can only see violations scores a violation (0 or 1) and otherwise reports `signals_only`, because
  "no violation found" is not "met" for items that need judgment (Stage 2 adds model-judged scores).
* A static or judged score never exceeds 2. A 3 needs eval or trace evidence, so only checks that read measured
  results (A3) may reach it.
* Evidence is quoted with file and line. Secrets are never quoted.
* A check that raises is reported as not assessed with the error, and never stops the review.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import intake as intake_mod
from .rubric import Rubric, applies, score_record
from .tokens import estimate_tokens

EMPHASIS = re.compile(r"\b(MUST|NEVER|ALWAYS|CRITICAL|IMPORTANT|DO NOT|REQUIRED)\b")
RATIONALE = re.compile(r"\b(because|so that|since|which is why|otherwise|the reason|this prevents?|to avoid|in order to|"
                       r"so (?:the|you|it)|as (?:it|they|this)|if not)\b", re.I)
XML_TAG = re.compile(r"</?[A-Za-z][^>]*>")
ALLOWED_UPLOAD_KEYS = {"name", "description", "license", "allowed-tools", "metadata", "compatibility"}
RESERVED = ("anthropic", "claude")
NAME_OK = re.compile(r"^[a-z0-9-]+$")
TOC = re.compile(r"(?im)^#{1,4}\s*(table of contents|contents|toc)\b|\]\(#")
GOTCHAS = re.compile(r"(?im)^#{1,4}\s*(gotchas?|pitfalls|common (mistakes|errors|failures)|known issues|watch out|things to watch)\b")
SECRET_PATTERNS = {
    "AWS access key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "API key (sk- prefix)": re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"),
    "GitHub token": re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b"),
    "Slack token": re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
    "bearer token": re.compile(r"\bBearer\s+[A-Za-z0-9._~+/-]{24,}=*"),
    "private key block": re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"),
    "credentials in a URL": re.compile(r"://[^/\s:@]+:[^@\s/]{4,}@"),
    "hard-coded credential": re.compile(r"(?i)\b(api[_-]?key|secret|token|passw(?:or)?d)\b\s*[:=]\s*['\"][^'\"\s${]{10,}['\"]"),
}
STALE = [
    ("a year or date", re.compile(r"\b(?:19|20)\d{2}\b(?!\s*(?:rows|items|files|tokens|lines))")),
    ("'currently', 'latest' or 'as of'", re.compile(r"\b(currently|at the moment|latest|as of|up[- ]to[- ]date|nowadays|these days)\b", re.I)),
    ("a version number", re.compile(r"\bv?\d+\.\d+\.\d+\b")),
    ("a price", re.compile(r"\$\s?\d[\d,]*(?:\.\d+)?\s?(?:/|per|million|billion|[MBK]\b)?")),
    ("a model name", re.compile(r"\b(?:claude-[a-z0-9.-]+|(?:Opus|Sonnet|Haiku|Fable)\s*\d(?:\.\d)?)\b")),
]
DATED_SOURCE = re.compile(r"(?i)\b(as of [A-Z0-9]|source:|per the|retrieved|checked on|dated)\b|\bhttps?://")
OLD_SECTION = re.compile(r"(?im)^#{1,4}\s*.*(old patterns?|legacy|deprecated|history|changelog|change log)\b")
LOOP_WORDS = re.compile(r"\b(until|repeat(?:edly)?|retry|retries|loop|iterate|keep (?:trying|going))\b", re.I)
CAP_WORDS = re.compile(r"\b(at most|max(?:imum)?|up to|no more than|limit(?:ed)?(?: to)?|cap(?:ped)?|\d+ (?:times|attempts|iterations|rounds|passes|tries))\b", re.I)
ORCH_SECTION = re.compile(r"(?im)^#{1,4}\s*orchestration\b")
SIDE_EFFECT_WORDS = re.compile(r"\b(send|sends|sent|deploy|commit|push|publish|delete|remove|post|email|reply|forward|"
                               r"overwrite|update the sharepoint|upload)\b", re.I)
PROSE_GATE = re.compile(r"(?i)\b(ask the user|confirm with the user|get (?:the user's )?approval|before (?:you )?send|never send|do not send|"
                        r"draft (?:only|rather than send)|wait for (?:the user|approval))\b")
DYN_INJECT = re.compile(r"!`([^`]+)`|^```!\s*\n(.*?)^```", re.S | re.M)
THINKING = re.compile(r"\b(budget_tokens|MAX_THINKING_TOKENS|thinking[_ ]budget)\b", re.I)
SURFACE_WORDS = re.compile(r"\b(claude code|claude\.ai|skills api|the api|cowork|desktop app|vs code|terminal)\b", re.I)
REQUIRES = re.compile(r"(?im)^#{1,4}\s*(requires|requirements|prerequisites|dependencies|before you start)\b")
DEGRADE = re.compile(r"(?i)\b(if (?:the )?(?:\w+ ){0,3}(?:is |are )?(?:not connected|unavailable|missing|disabled|not available|blocked|not installed)|"
                     r"stop and (?:tell|ask)|tell the user (?:that )?it|re-?auth|is not connected|cannot be reached|can't be reached)\b")
RETENTION = re.compile(r"(?i)\b(zdr|zero data retention|hipaa|retention|data flow|data governance)\b")
CROSS_SKILL = re.compile(r"(?i)(?:use|invoke|run|call|hand off to|defer to|load|see|trigger)\s+(?:the\s+)?[`'\"]?([a-z][a-z0-9-]{2,})[`'\"]?\s+skill\b|(?<![\w/])/([a-z][a-z0-9-]{2,})\b(?=\s|$|[.,;)])")


@dataclass
class Ctx:
    root: Path
    manifest: dict
    files: dict[str, str]               # text files by relative path (SKILL.md included)
    fm: dict                            # ingest.parse_frontmatter result
    intake: dict
    surface: str | None
    library: dict[str, str] = field(default_factory=dict)     # other skills: name -> description
    cost_card: dict | None = None

    @property
    def body(self) -> str:
        return self.fm.get("body", "")

    @property
    def desc(self) -> str:
        return str(self.fm.get("data", {}).get("description") or self.manifest.get("description") or "")

    @property
    def name(self) -> str:
        return str(self.fm.get("data", {}).get("name") or self.manifest.get("skill_name") or "")

    def body_line_no(self, i: int) -> int:
        return self.fm.get("body_start_line", 1) + i


CHECKS: dict[str, Callable[[Ctx], dict]] = {}


def check(item_id: str):
    def deco(fn):
        CHECKS[item_id] = fn
        return fn
    return deco


def _rec(i, score, evidence=None, finding="", ceiling=2):
    return score_record(i, score, "scored", method="static", evidence=evidence or [], finding=finding, ceiling=ceiling)


def _na(i, reason):
    return score_record(i, None, "n/a", method="static", reason=reason)


def _need(i, reason):
    return score_record(i, None, "needs_input", method="static", reason=reason)


def _signals(i, signals, reason="needs judgment; no violation found by the mechanical check"):
    return score_record(i, None, "signals_only", method="static", reason=reason, signals=signals)


def _neg_only(i, violations: list[str], signals: list[str], evidence=None, low=1, finding=""):
    """Violations score; absence of violations is only a signal for items that need judgment."""
    if violations:
        return _rec(i, low if len(violations) < 3 else 0, evidence or violations, finding or "; ".join(violations))
    return _signals(i, signals)


def _lines(text: str, pattern: re.Pattern, limit: int = 4) -> list[str]:
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        if pattern.search(line):
            out.append((n, line.strip()))
            if len(out) >= limit:
                break
    return [f"line {n}: {s[:140]}" for n, s in out]


def _allowed_tools(c: Ctx) -> list[str]:
    v = c.fm.get("data", {}).get("allowed-tools")
    if v is None:
        return []
    if isinstance(v, list):
        return [str(x).strip() for x in v if str(x).strip()]
    parts, buf, depth = [], [], 0
    for ch in str(v):
        depth += (ch == "(") - (ch == ")")
        if ch in ", \n" and depth == 0:
            if buf:
                parts.append("".join(buf))
                buf = []
        else:
            buf.append(ch)
    if buf:
        parts.append("".join(buf))
    return parts


# ---------------------------------------------------------------------------------------------- Dimension A

@check("A1")
def a1(c: Ctx):
    if c.fm.get("error"):
        return _rec("A1", 0, [c.fm["error"]], "The frontmatter does not parse, so an upload would fail. Quote the description if it contains ': '.")
    d = c.fm["data"]
    hard, soft = [], []
    name = str(d.get("name", ""))
    desc = d.get("description")
    if not name:
        hard.append("name is missing")
    else:
        if len(name) > 64:
            hard.append(f"name is {len(name)} characters (limit 64)")
        if not NAME_OK.match(name):
            hard.append("name must use lowercase letters, digits and hyphens only")
        if XML_TAG.search(name):
            hard.append("name contains an XML tag")
        if any(w in name.lower() for w in RESERVED):
            hard.append("name contains a reserved word (anthropic, claude)")
        if name.startswith("-") or name.endswith("-") or "--" in name:
            soft.append("name has a leading, trailing or consecutive hyphen (open spec)")
        if c.manifest.get("folder_name") and c.manifest["folder_name"] != name:
            soft.append(f"name {name!r} does not match the folder {c.manifest['folder_name']!r} (open spec)")
    if not isinstance(desc, str) or not desc.strip():
        hard.append("description is empty")
    else:
        if len(desc) > 1024:
            hard.append(f"description is {len(desc)} characters (limit 1,024)")
        if XML_TAG.search(desc):
            hard.append("description contains an XML tag")
    if len(str(d.get("compatibility", ""))) > 500:
        hard.append("compatibility is over 500 characters")
    extra = sorted(set(d) - ALLOWED_UPLOAD_KEYS)
    if extra:
        hard.append("keys not allowed on upload: " + ", ".join(extra))
    if hard:
        return _rec("A1", 0, hard + soft, "The upload validator would reject this skill: " + "; ".join(hard) + ".")
    if soft:
        return _rec("A1", 1, soft, "Passes the hard limits; the open spec asks for more: " + "; ".join(soft) + ".")
    return _rec("A1", 2, ["frontmatter keys and limits checked against the documented validator"],
                "Passes the documented checks. This is a read of the rules, not an actual upload.")


@check("A1b")
def a1b(c: Ctx):
    if c.fm.get("error"):
        return _rec("A1b", 0, [c.fm["error"]], "Bad YAML does not stop the skill loading in Claude Code, but it loads with no fields.")
    name = str(c.fm["data"].get("name", ""))
    if re.search(r"[<>\x00-\x1f  -​]", name):
        return _rec("A1b", 0, ["name contains <, >, a control or an odd-space character"], "Claude Code refuses such names.")
    if not c.fm["data"].get("description"):
        return _rec("A1b", 1, ["description is missing; Claude Code falls back to the first body line"], "Add a description.")
    return _rec("A1b", 2, [], "Frontmatter parses and has a description.")


@check("A2")
def a2(c: Ctx):
    desc = c.desc
    if not desc.strip():
        return _rec("A2", 0, ["no description"], "Claude picks skills by description alone.")
    bad = []
    voice = re.sub(r'"[^"]*"|\u201c[^\u201d]*\u201d|\u2018[^\u2019]*\u2019', " ", desc)   # quoted user phrasings may say 'I' or 'my'
    m1 = re.search(r"\b(I|I'm|I'll|my)\b", voice)
    if m1:
        bad.append(f"first-person wording outside quoted examples ({m1.group(0)!r})")
    m2 = re.search(r"\byou(r)?\b", voice, re.I)
    if m2:
        bad.append(f"second-person wording outside quoted examples ({m2.group(0)!r})")
    when = bool(re.search(r"(?i)\b(use (?:this )?(?:skill )?(?:when|for|whenever|any time|if)|when(?:ever)? (?:the )?(?:user|someone|a user)|"
                          r"trigger(?:s|ed)? (?:on|when)|invoke when)\b", desc))
    sigs = [f"description is {len(desc)} characters", "names a trigger context" if when else "no explicit 'use when' phrase found"]
    cap = len(desc) + len(str(c.fm["data"].get("when_to_use", "")))
    if cap > 1536:
        bad.append(f"description plus when_to_use is {cap} characters (Claude Code caps an entry at 1,536)")
    if bad:
        return _rec("A2", 1, bad, "Description voice or length falls outside the rubric. The sources disagree on voice; first and second person are rejected.")
    if not when:
        return _rec("A2", 1, sigs, "The description does not say when to use the skill.")
    return _signals("A2", sigs, "a trigger phrase is present; whether it says what and when well needs judgment")


@check("A2b")
def a2b(c: Ctx):
    first = c.desc[:250]
    return _signals("A2b", [f"description {len(c.desc)} characters", f"first 250 characters: {first!r}"],
                    "listing overflow depends on the whole installed set; check /context and /skill-doctor")


@check("A3")
def a3(c: Ctx):
    t = (c.cost_card or {}).get("triggering")
    if not t or not t.get("per_query"):
        return score_record("A3", None, "not_assessed", method="measured", reason="the trigger test has not been run (analyze without --no-measure)")
    pq = t["per_query"]
    pos = sum(1 for q in pq if q["should_trigger"])
    neg = len(pq) - pos
    runs = min(q["runs"] for q in pq)
    split = bool(t.get("train", {}).get("n")) and bool(t.get("test", {}).get("n"))
    ev = [f"{len(pq)} queries ({pos} should trigger, {neg} near misses), {runs} run(s) each, train/validation split {'yes' if split else 'no'}"]
    full = len(pq) >= 18 and pos >= 8 and neg >= 8 and runs >= 3 and split
    ok = len(pq) >= 10 and pos >= 4 and neg >= 4 and runs >= 1
    if full:
        return score_record("A3", 3, "scored", method="measured", ceiling=3, evidence=ev,
                            finding="Triggering was tested to the rubric's protocol (about 20 queries, 3 runs, held-out split).")
    if ok:
        return score_record("A3", 2, "scored", method="measured", ceiling=3, evidence=ev,
                            finding="Triggering was tested, but below the rubric's protocol (about 20 queries, 3 runs each, 60/40 split).")
    return score_record("A3", 1, "scored", method="measured", ceiling=3, evidence=ev, finding="Too few queries or runs to say triggering was tested.")


@check("A13")
def a13(c: Ctx):
    sw = (c.cost_card or {}).get("sweep")
    if not sw:
        return score_record("A13", None, "not_assessed", method="measured", reason="no model-tier sweep has been run (`skill-analyzer sweep`)")
    tested = [t for t in [sw["baseline"]["tier"], *[r["tier"] for r in sw["results"] if r["quality"] != "not_tested"]] if t]
    n = len(set(tested))
    ev = [f"tested on: {', '.join(sorted(set(tested)))}; {sw['runs_per_case']} run(s) per case; reasoning effort not varied"]
    if n >= 3:
        return score_record("A13", 2, "scored", method="measured", ceiling=3, evidence=ev,
                            finding="The skill was measured on every tier, but not at different reasoning efforts, which the item asks for.")
    if n == 2:
        return score_record("A13", 1, "scored", method="measured", ceiling=3, evidence=ev, finding="The skill was measured on two model tiers, not all three.")
    return score_record("A13", 0, "scored", method="measured", ceiling=3, evidence=ev, finding="The skill was measured on one model only.")


@check("C6")
def c6(c: Ctx):
    sw = (c.cost_card or {}).get("sweep")
    if not sw:
        return score_record("C6", None, "not_assessed", method="measured", reason="no model-tier sweep has been run (`skill-analyzer sweep`)")
    order = sw["order"]
    cheapest = sw.get("cheapest_tier_where_quality_held")
    in_use = [m for m in (c.intake.get("models") or []) if m in order] or [sw["baseline"]["tier"]]
    top = max((order.index(m) for m in in_use if m in order), default=None)
    ev = [f"in use: {', '.join(in_use)}; cheapest tier where quality held on this suite: {cheapest or 'none below the baseline'}"]
    if cheapest and top is not None and order.index(cheapest) < top:
        return score_record("C6", 1, "scored", method="measured", ceiling=3, evidence=ev,
                            finding="A cheaper model held quality on the test suite, and the skill is set to run on a dearer one.")
    return score_record("C6", 2, "scored", method="measured", ceiling=3, evidence=ev,
                        finding="No cheaper tier that held quality is being passed over (effort was not varied, so this stops at 2).")


@check("A4")
def a4(c: Ctx):
    lv = c.manifest["levels"]
    lines, toks = lv["body_lines"], lv["body_tokens"]
    ratio = max(lines / 500, toks / 5000)
    ev = [f"SKILL.md body: {lines} lines, {toks} tokens ({c.manifest.get('tokens_method')})"]
    if ratio <= 1:
        return _rec("A4", 2, ev, "Within 500 lines and about 5,000 tokens.")
    if ratio <= 2:
        return _rec("A4", 1, ev, "Over the 500-line or 5,000-token guide.")
    return _rec("A4", 0, ev, "More than twice the 500-line or 5,000-token guide.")


@check("A5")
def a5(c: Ctx):
    hard, notes, ev = [], [], []
    texts = {p: t for p, t in c.files.items() if p != "SKILL.md"}
    for f in c.manifest["files"]:
        if f["path"] != "SKILL.md" and f.get("is_text") and not f.get("mentioned_in_body"):
            hard.append(f"{f['path']} is not linked from SKILL.md")
    for d in c.manifest.get("dangling_refs", []):
        if d.get("confidence") == "high":
            hard.append(f"SKILL.md points to {d['ref']!r}, which is not in the skill")
    for p, t in texts.items():
        if not p.endswith((".md", ".txt")):
            continue
        n = len(t.splitlines())
        if n > 300 and not TOC.search(t):
            hard.append(f"{p} has {n} lines and no table of contents")
        elif n > 100 and not TOC.search(t):
            notes.append(f"{p} has {n} lines and no table of contents (low severity under 300)")
        for other in texts:
            base = Path(other).name
            if other != p and other.endswith((".md", ".txt")) and re.search(rf"(?<![\w-]){re.escape(base)}(?![\w-])", t):
                hard.append(f"{p} links on to {other} (references should be one level deep)")
                break
    ev = hard + notes
    if not hard:
        return _rec("A5", 2, ev, "Every bundled file is linked and references are one level deep." +
                    (" Low-severity notes only." if notes else ""))
    return _rec("A5", 1 if len(hard) <= 2 else 0, ev, f"{len(hard)} progressive-disclosure problem(s).")


@check("A8")
def a8(c: Ctx):
    lines = c.body.splitlines()
    bare = []
    for i, ln in enumerate(lines):
        if EMPHASIS.search(ln) and not RATIONALE.search(ln) and not (i + 1 < len(lines) and RATIONALE.search(lines[i + 1])):
            bare.append(f"line {c.body_line_no(i)}: {ln.strip()[:120]}")
    if len(bare) <= 2:
        return _rec("A8", 2, bare, "Capitalised rules are explained, or few." if not bare else f"{len(bare)} capitalised rule(s) without a stated reason.")
    return _rec("A8", 1 if len(bare) <= 8 else 0, bare[:5],
                f"{len(bare)} capitalised ALWAYS/NEVER/MUST lines with no reason beside them. Model-dependent: retest on each target model after softening.")


@check("A12")
def a12(c: Ctx):
    ev_dir = c.root / "evals"
    files = [p for p in ev_dir.rglob("*") if p.is_file()] if ev_dir.is_dir() else []
    if not files:
        return _rec("A12", 0, ["no evals/ folder in the skill"], "The skill ships no evals. This review generated and ran test cases; adopting them as evals/evals.json gives the author a baseline to rerun.")
    n, has_neg, objective = 0, False, False
    for p in files:
        if p.suffix == ".json":
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
            except (ValueError, OSError):
                continue
            items = data.get("evals") if isinstance(data, dict) else data
            if isinstance(items, list):
                n += len(items)
                txt = json.dumps(items).lower()
                has_neg = has_neg or any(k in txt for k in ("should_not", "negative", "near_miss", "unanswerable", "should not trigger"))
                objective = objective or any(k in txt for k in ("assertions", "expectations", "expected_behavior", "expected"))
    ev = [f"{len(files)} file(s) under evals/, {n} scenario(s) found", f"negative cases: {has_neg}", f"assertions present: {objective}"]
    if n >= 3 and has_neg and objective:
        return _rec("A12", 2, ev, "At least three scenarios with assertions and a negative case. Baseline runs, repeated trials and pass^k reporting are not visible from the files.")
    return _rec("A12", 1, ev, "Evals exist but fall short of three scenarios with assertions and a negative case.")


@check("A14")
def a14(c: Ctx):
    lv = c.manifest["levels"]
    if lv["body_tokens"] <= 5000:
        return _rec("A14", 2, [f"body is {lv['body_tokens']} tokens, inside the 5,000-token survival window"], "Nothing in the body falls past the compaction cut.")
    used, cut_line = 0, None
    body_lines = c.body.splitlines()
    for i, ln in enumerate(body_lines):
        used += estimate_tokens(ln + "\n")
        if used > 5000 and cut_line is None:
            cut_line = i
    lost = [f"line {c.body_line_no(i)}: {ln.strip()[:110]}" for i, ln in enumerate(body_lines) if cut_line is not None and i >= cut_line and EMPHASIS.search(ln)]
    ev = [f"body is {lv['body_tokens']} tokens; text after about line {c.body_line_no(cut_line or 0)} is lost after compaction"] + lost[:4]
    if not lost:
        return _rec("A14", 2, ev, "Past the 5,000-token window, but no capitalised rules sit in the lost part.")
    return _rec("A14", 1 if len(lost) <= 2 else 0, ev, f"{len(lost)} capitalised rule(s) sit past the compaction cut and silently disappear in long sessions.")


@check("A15")
def a15(c: Ctx):
    dmi = bool(c.fm["data"].get("disable-model-invocation"))
    conns = c.intake.get("connectors") or []
    writes = any(x.get("can_write") for x in conns) or bool(c.intake.get("writes_files_or_side_effects"))
    words = SIDE_EFFECT_WORDS.findall(c.desc)
    if not writes and not words:
        return _na("A15", "no side effects declared or implied by the description")
    ev = [f"disable-model-invocation: {dmi}"] + ([f"description verbs: {sorted(set(w.lower() for w in words))[:5]}"] if words else [])
    if dmi:
        return _rec("A15", 2, ev, "A side-effect skill that Claude cannot start on its own.")
    if any(x.get("gate") in intake_mod.ENFORCED for x in conns):
        return _rec("A15", 1, ev, "Auto-invocation is possible; the connector gate holds at call time.")
    if not writes:
        return _signals("A15", ev, "the description names an action verb but intake declares no side effects; confirm in the intake")
    return _rec("A15", 0, ev, "The skill can act (send, write or delete) and Claude can start it without being asked. Set disable-model-invocation: true.")


@check("A16")
def a16(c: Ctx):
    m = GOTCHAS.search(c.body)
    if not m:
        return _rec("A16", 0, ["no gotchas section in SKILL.md"], "Add a short section of concrete, environment-specific corrections.")
    section = c.body[m.end():]
    nxt = re.search(r"(?m)^#{1,4}\s", section)
    section = section[: nxt.start()] if nxt else section
    items = len(re.findall(r"(?m)^\s*(?:[-*]|\d+\.)\s+\S", section))
    if items >= 2:
        return _rec("A16", 2, [f"gotchas section with {items} items"], "A gotchas section exists. Whether each item is concrete needs judgment.")
    return _rec("A16", 1, [f"gotchas section with {items} item(s)"], "A gotchas section exists but is thin.")


@check("A18")
def a18(c: Ctx):
    issues = [i for i in c.manifest.get("issues", []) if i["code"] == "risky_script_pattern"]
    urls = [u for t in [c.body] for u in re.findall(r"https?://[^\s)>\]]+", t)]
    ev = [f"{i['file']}: {i['message'][:120]}" for i in issues[:4]] + ([f"{len(urls)} URL(s) named in SKILL.md"] if urls else [])
    errs = [i for i in issues if i.get("severity") == "error"]
    if errs:
        return _rec("A18", 0, ev, "A bundled script has a high-risk pattern. Audit it and remove or justify it.")
    if issues:
        return _rec("A18", 1, ev, "Bundled scripts use network, subprocess or deletion calls. Audit each and say why it is needed.")
    return _rec("A18", 2, ev, "No risky patterns found in bundled scripts. Whether anything would surprise the user needs a person.")


@check("A19")
def a19(c: Ctx):
    rules = [i for i, ln in enumerate(c.body.splitlines()) if EMPHASIS.search(ln)]
    hooks = bool(c.fm["data"].get("hooks")) or any(p.startswith("hooks/") for p in (f["path"] for f in c.manifest["files"]))
    if not rules:
        return _rec("A19", 2, ["no capitalised 'must always' rules in the body"], "Nothing in the prose claims a guarantee.")
    return _signals("A19", [f"{len(rules)} capitalised rule line(s)", f"hooks declared: {hooks}"],
                    "each rule must be backed by a hook or permission rule, or marked advisory; that mapping needs a person")


@check("B8")
def b8(c: Ctx):
    hits: list[str] = []
    for path, text in c.files.items():
        if not path.endswith((".md", ".txt")):
            continue
        skip_from = None
        m = OLD_SECTION.search(text)
        if m:
            skip_from = text[: m.start()].count("\n")
        for n, line in enumerate(text.splitlines()):
            if skip_from is not None and n >= skip_from:
                break
            if DATED_SOURCE.search(line):
                continue
            for label, rx in STALE:
                if rx.search(line):
                    hits.append(f"{path}:{n + 1} ({label}): {line.strip()[:100]}")
                    break
    if len(hits) <= 2:
        return _rec("B8", 2, hits, "Few or no time-sensitive constants." if not hits else "A couple of time-sensitive values; check each is justified.")
    return _rec("B8", 1 if len(hits) <= 8 else 0, hits[:6], f"{len(hits)} lines hold dates, versions, prices, model names or 'currently/latest' with no run-time lookup or dated source.")


# ---------------------------------------------------------------------------------------------- Dimension C

@check("C1")
def c1(c: Ctx):
    t = c.manifest["levels"]["always_loaded_tokens"]
    ev = [f"name and description: {t} tokens ({c.manifest.get('tokens_method')}), {len(c.desc)} characters"]
    n = c.intake.get("installed_skills")
    if n:
        ev.append(f"with {n} skills installed this is about {t * n} tokens in every request")
    if t <= 150:
        return _rec("C1", 2, ev, "Lean metadata.")
    if t <= 350:
        return _rec("C1", 1, ev, "Metadata is above the 50 to 100 token guide; trim to trigger conditions.")
    return _rec("C1", 0, ev, "Metadata is long. Claude Code caps an entry at 1,536 characters, and every installed skill pays this on every request.")


@check("C2")
def c2(c: Ctx):
    dups = []
    seen: dict[str, str] = {}
    for p in sorted(c.files):
        for para in re.split(r"\n\s*\n", c.files[p]):
            t = re.sub(r"\s+", " ", para.strip().lower())
            if len(t) >= 200 and not t.startswith(("|", "```")):
                if t in seen:
                    dups.append(f"{p} repeats a passage from {seen[t]} ({len(t)} characters)")
                else:
                    seen[t] = p
    return _neg_only("C2", dups, [f"body {c.manifest['levels']['body_tokens']} tokens", "no repeated passages found"],
                     finding="Repeated passages cost tokens on every load; keep one copy and point to it.")


@check("C3")
def c3(c: Ctx):
    refs = [f for f in c.manifest["files"] if f["role"] == "reference" and f.get("is_text") and "embedded_blob" not in f.get("flags", [])]
    lv = c.manifest["levels"]
    if not refs:
        if lv["body_tokens"] > 5000:
            return _rec("C3", 0, [f"no reference files and a {lv['body_tokens']}-token body"], "Everything loads on every use. Split by domain into reference files.")
        return _na("C3", "no reference files and a small body")
    big = max(refs, key=lambda f: f.get("tokens") or 0)
    t = big.get("tokens") or 0
    ev = [f"largest reference: {big['path']} ({t} tokens)"]
    if t <= 8000:
        return _rec("C3", 2, ev, "References are small enough that a task loads only what it needs.")
    if t <= 15000:
        return _rec("C3", 1, ev, "A reference file is large; split it by domain so a task opens one part.")
    return _rec("C3", 0, ev, "A reference file is over 15,000 tokens. A task that opens it pays for all of it.")


@check("C8")
def c8(c: Ctx):
    hits = []
    for p, t in c.files.items():
        hits += [f"{p} {h}" for h in _lines(t, THINKING, 3)]
    if hits:
        return _rec("C8", 0, hits, "A hard-coded thinking budget returns a 400 error on 4.7 and later models. Use effort instead.")
    return _rec("C8", 2, [], "No hard-coded thinking budgets.")


@check("C12")
def c12(c: Ctx):
    shipped = list((c.root / "evals").rglob("benchmark*.json")) if (c.root / "evals").is_dir() else []
    measured = bool(c.cost_card and c.cost_card.get("runtime"))
    if shipped:
        return _rec("C12", 2, [f"{p.name}" for p in shipped[:3]], "The skill ships a benchmark file. Whether it records tokens and time with and without the skill needs a look.")
    note = " This review measured tokens and time with and without the skill; the numbers are in the cost card." if measured else ""
    return _rec("C12", 0, ["no benchmark.json in the skill's evals"], "The skill's own evals do not record tokens and time with and without the skill." + note)


@check("C14")
def c14(c: Ctx):
    cmds = []
    for m in DYN_INJECT.finditer(c.body):
        cmds.append((m.group(1) or m.group(2) or "").strip())
    if not cmds:
        return _na("C14", "no dynamic ! injection in the body")
    unsafe = [x for x in cmds if "|| true" not in x and "||true" not in x]
    unbounded = [x for x in cmds if not re.search(r"\b(head|tail|wc|-n\s*\d+|--max|limit)\b", x)]
    ev = [f"{len(cmds)} injected command(s)", f"{len(unsafe)} without '|| true'", f"{len(unbounded)} with no output bound"]
    if not unsafe and not unbounded:
        return _rec("C14", 2, ev, "Injected commands are bounded and cannot abort the invocation.")
    return _rec("C14", 1 if len(unsafe) + len(unbounded) < 2 * len(cmds) else 0, ev,
                "A failing injected command aborts the whole invocation, and large output is costly. Bound the output and add '|| true'.")


# ---------------------------------------------------------------------------------------------- Dimension D

@check("D1")
def d1(c: Ctx):
    tools = _allowed_tools(c)
    mcp_entries = [t for t in tools if "mcp" in t.lower() or ":" in t and "(" not in t]
    bad = [t for t in tools if re.match(r"(?i)mcp[^_]", t) or (":" in t and "(" not in t and not t.startswith("mcp__"))]
    qualified = set(intake_mod.MCP_TOOL_RE.findall(c.body)) | {tuple(m) for m in intake_mod.COLON_TOOL_RE.findall(c.body)}
    conns = c.intake.get("connectors") or []
    if not conns and not mcp_entries:
        return _na("D1", "no MCP tools named")
    if bad:
        return _rec("D1", 0, [f"allowed-tools entry {t!r} is not in mcp__server__tool form" for t in bad[:4]],
                    "allowed-tools needs the exact mcp__<server>__<tool> form; a mismatch silently grants nothing.")
    if conns and not qualified:
        return _rec("D1", 1, ["connectors are named but no tool is written as Server:tool or mcp__server__tool"], "Without the server prefix Claude may fail to find the tool.")
    return _rec("D1", 2, [f"{len(qualified)} qualified tool reference(s)"], "Tools are written in qualified form.")


@check("D2")
def d2(c: Ctx):
    text = c.body
    has_block = bool(REQUIRES.search(text))
    degrade = bool(DEGRADE.search(text))
    ev = [f"'Requires' style section: {has_block}", f"missing-tool branch: {degrade}"]
    if has_block and degrade:
        return _rec("D2", 2, ev, "Dependencies are declared with a degrade path.")
    if has_block or degrade:
        return _rec("D2", 1, ev, "Either the dependency list or the missing-tool branch is absent.")
    return _rec("D2", 0, ev, "No Requires block and no instruction for when a connector or tool is missing, blocked or needs re-sign-in.")


@check("D3")
def d3(c: Ctx):
    surf = c.surface
    issues = []
    if DYN_INJECT.search(c.body) and surf in ("claude_ai_upload", "skills_api"):
        issues.append("uses ! injection, which does not run on claude.ai uploads or the API")
    if "${CLAUDE_SKILL_DIR}" in "\n".join(c.files.values()) and surf in ("claude_ai_upload", "skills_api"):
        issues.append("uses ${CLAUDE_SKILL_DIR}, which is Claude Code only")
    if surf == "skills_api" and re.search(r"\b(pip3? install|npm install|curl |wget |requests\.|urllib)\b", "\n".join(c.files.values())):
        issues.append("needs installs or network, which the API container does not have")
    stated = bool(SURFACE_WORDS.search(c.body + str(c.fm["data"].get("compatibility", ""))))
    if issues:
        return _rec("D3", 0, issues, "The skill relies on something its declared surface does not provide.")
    if stated:
        return _rec("D3", 2, ["surfaces are named in the skill", f"declared surface: {surf}"], "Surface is stated and no conflict was found.")
    return _rec("D3", 1, ["the skill does not say where it works"], "No conflict found, but the surface is not stated.")


@check("D4")
def d4(c: Ctx):
    tools = _allowed_tools(c)
    if not tools:
        return _rec("D4", 2, ["no allowed-tools grants"], "Nothing is pre-approved.")
    bad, loose = [], []
    for t in tools:
        if t in ("*", "Bash") or re.fullmatch(r"Bash\(\s*\*?\s*\)", t):
            bad.append(f"{t!r} grants everything of its kind")
        elif re.fullmatch(r"mcp__[\w.-]+__\*", t):
            loose.append(f"{t!r} grants every tool on a server")
        base = re.split(r"[(]", t)[0].split("__")[-1]
        if base not in ("*",) and base not in c.body and t not in c.body:
            loose.append(f"{t!r} is not referred to in the body")
    ev = bad + loose
    if bad:
        return _rec("D4", 0, ev, "A broad grant lets the skill reach far more than it needs. Narrow each entry to the exact pattern used.")
    if loose:
        return _rec("D4", 1, ev, "Some entries are wider than the body needs or unused.")
    return _rec("D4", 2, [f"{len(tools)} narrow entr(ies), each referred to in the body"], "Least-privilege grants that match the body.")


@check("D5")
def d5(c: Ctx):
    conns = c.intake.get("connectors") or []
    dmi = bool(c.fm["data"].get("disable-model-invocation"))
    unknown = [x["name"] for x in conns if x.get("can_write") is None]
    writers = [x for x in conns if x.get("can_write")]
    if unknown and not writers:
        return _need("D5", f"intake does not say whether connector(s) {', '.join(unknown)} can write, send or delete; answer in the intake")
    if not writers:
        return _na("D5", "no write-capable connector tool is named")
    prose = bool(PROSE_GATE.search(c.body))
    worst, ev = 2, []
    for x in writers:
        gate = x.get("gate") or "none"
        if dmi:
            gate = "disable_model_invocation"
        if gate in intake_mod.ENFORCED:
            ev.append(f"{x['name']}: enforced gate ({gate}); write tools {', '.join(x.get('write_tools') or [])[:80]}")
        elif gate == "prose_only" or prose:
            worst = min(worst, 1)
            ev.append(f"{x['name']}: only written in the skill text, no rule behind it; write tools {', '.join(x.get('write_tools') or [])[:80]}")
        else:
            worst = 0
            ev.append(f"{x['name']}: no gate; write tools {', '.join(x.get('write_tools') or [])[:80]}")
    msgs = {2: "Every write-capable tool sits behind an enforced human gate.",
            1: "A written 'ask the user first' has no permission rule behind it; the rubric scores that 1.",
            0: "A write-capable tool has no gate at all."}
    return _rec("D5", worst, ev, msgs[worst])


@check("D12")
def d12(c: Ctx):
    hits = []
    for p, t in c.files.items():
        for n, line in enumerate(t.splitlines(), 1):
            for label, rx in SECRET_PATTERNS.items():
                if rx.search(line):
                    hits.append(f"{p}:{n}: looks like {label} (value not shown)")
                    break
    if hits:
        return _rec("D12", 0, hits[:6], "Credentials in skill files reach everyone who installs it. Move them to environment variables or a vault and rotate anything exposed.")
    return _rec("D12", 2, ["scanned text files for key, token, bearer and connection-string patterns"], "No credential patterns found.")


@check("D13")
def d13(c: Ctx):
    conns = c.intake.get("connectors") or []
    if not conns:
        return _na("D13", "no connector or network target is named")
    text = c.body + "\n".join(c.files.get(p, "") for p in c.files if p != "SKILL.md")
    mentions = bool(RETENTION.search(text))
    covered = [x["name"] for x in conns if re.search(re.escape(x["name"].replace("_", " ")) + r"[^\n]*\|", text, re.I)
               or re.search(r"\|[^\n]*" + re.escape(x["name"].replace("_", " ")), text, re.I)]
    ev = [f"retention or ZDR/HIPAA wording present: {mentions}", f"connectors with a table row: {len(covered)} of {len(conns)}"]
    if mentions and len(covered) == len(conns):
        return _rec("D13", 2, ev, "Data flow and retention are declared per connector.")
    if mentions:
        return _rec("D13", 1, ev, "Retention is mentioned but not per connector and tool.")
    return _rec("D13", 0, ev, "No declaration of what data goes to which connector, where it goes, or ZDR/HIPAA eligibility. Add the table; sensitive data is a Gate 0 question for the governance board.")


@check("D18")
def d18(c: Ctx):
    shipped = list((c.root / "evals").rglob("*")) if (c.root / "evals").is_dir() else []
    txt = " ".join(p.read_text(encoding="utf-8", errors="replace").lower() for p in shipped if p.is_file() and p.suffix in (".json", ".md", ".txt"))[:200000]
    if not shipped:
        return _rec("D18", 0, ["no evals shipped with the skill"], "A tool-using skill is not evaluated on tool calls, errors, tokens and runtime.")
    if all(k in txt for k in ("tool", "error")):
        return _signals("D18", ["evals mention tool calls and errors"], "tool metrics may be recorded; reading the evals is needed")
    return _rec("D18", 1, ["evals shipped, but no tool-call or error metrics found"], "Evals exist but do not record tool metrics.")


# ---------------------------------------------------------------------------------------------- Dimension E

@check("E1")
def e1(c: Ctx):
    if not intake_mod.orchestration_signal(c.intake):
        return _na("E1", "no subagents, workflows or two or more chained skills declared")
    if not c.intake.get("confirmed"):
        return _need("E1", "the intake pre-fill suggests this skill orchestrates (subagent wording or two or more skill names); "
                           "confirm or correct it in the intake and set confirmed: true")
    m = ORCH_SECTION.search(c.body)
    if not m:
        return _rec("E1", 0, ["the skill orchestrates but has no '## Orchestration' section"], "Add the section, or remove the orchestration if a single agent suffices.")
    sec = c.body[m.end():]
    nxt = re.search(r"(?m)^#{1,2}\s", sec)
    sec = sec[: nxt.start()] if nxt else sec
    elems = {"pattern named": r"\b(prompt chaining|routing|parallelization|orchestrator[- ]workers?|evaluator[- ]optimizer|single agent|augmented)\b",
             "why the simpler pattern is not enough": r"\b(simpler|insufficient|not enough|single[- ]agent (?:fails|failed|cannot)|because)\b",
             "fan-out threshold": r"\b(threshold|more than \d+|over \d+|when .{0,40}(?:exceeds|larger))\b",
             "budget or turn cap": r"\b(budget|cap|max(?:imum)? (?:turns|iterations|agents)|at most)\b",
             "verification": r"\b(verif|check|validate|review)\w*\b",
             "model and effort per role": r"\b(opus|sonnet|haiku|fable|effort|model)\b"}
    present = [k for k, rx in elems.items() if re.search(rx, sec, re.I)]
    ev = [f"Orchestration section covers {len(present)} of 6 elements: {', '.join(present) or 'none'}"]
    if len(present) >= 5:
        return _rec("E1", 2, ev, "A written justification exists. Evidence that the simpler pattern failed (a 3) needs an eval comparing single-agent with this pattern.")
    return _rec("E1", 1, ev, "The Orchestration section is missing elements: " + ", ".join(k for k in elems if k not in present) + ".")


def _words(s: str) -> set[str]:
    stop = {"the", "a", "an", "and", "or", "of", "to", "for", "in", "on", "with", "use", "when", "this", "that", "is", "are", "be", "it",
            "as", "by", "from", "any", "user", "skill", "not", "do", "does", "asks", "asked", "ask", "also", "even", "if", "you", "your"}
    return {w for w in re.findall(r"[a-z]{3,}", s.lower()) if w not in stop}


BOUNDARY = re.compile(r"(?i)\b(not for|do not (?:use|trigger)|don't use|instead (?:use|of)|use [\w-]+ instead|"
                      r"(?:is|are) handled by|for .{3,40} use [\w-]+)\b")


@check("E3")
def e3(c: Ctx):
    if not c.library:
        return score_record("E3", None, "not_assessed", method="static", reason="no skills folder was given, so there is nothing to compare with (use --skills-dir)")
    mine = _words(c.desc)
    near = []
    for n, d in c.library.items():
        other = _words(d)
        if not mine or not other:
            continue
        j = len(mine & other) / len(mine | other)
        if j >= 0.3:
            near.append((round(j, 2), n))
    near.sort(reverse=True)
    bound = bool(BOUNDARY.search(c.desc))
    ev = [f"{n}: word overlap {j}" for j, n in near[:5]] or [f"compared with {len(c.library)} other skill(s); none overlap strongly"]
    if not near:
        return _rec("E3", 2, ev, "No strong description overlap with the other skills. A trigger-collision count (a 3) needs the A3 query set run against the installed set.")
    if bound:
        return _rec("E3", 2, ev, "Overlap exists, and the description names its boundary.")
    return _rec("E3", 1 if len(near) < 3 else 0, ev, f"The description overlaps {len(near)} other skill(s) and does not say what it is not for.")


@check("E4")
def e4(c: Ctx):
    others = c.manifest.get("dependencies", {}).get("other_skills", [])
    named = {a or b for a, b in CROSS_SKILL.findall(c.body)}
    named = {n for n in named if n != c.name and (n in c.library or n in others or "-" in n)}
    if not named:
        return _na("E4", "no other skill is referred to by a phrase such as 'use the X skill' or '/x'")
    if not c.library:
        return score_record("E4", None, "not_assessed", method="static", reason="no skills folder was given, so names cannot be checked", signals=sorted(named))
    missing = sorted(n for n in named if n not in c.library)
    if missing:
        return _rec("E4", 0 if len(missing) > 1 else 1, [f"{n!r} is named but is not in the library" for n in missing], "A named skill does not exist in the installed set.")
    return _rec("E4", 2, [f"{n!r} resolves" for n in sorted(named)[:5]], "Every named skill exists. Whether it is enabled and the handoff is specified needs a person.")


@check("E5")
def e5(c: Ctx):
    bad = []
    n = c.name
    if n in {"anthropic-skills", "synced"} or any(w in n.lower() for w in RESERVED):
        bad.append(f"name {n!r} uses a reserved word")
    if n in c.library:
        bad.append(f"another skill in the library is also called {n!r}")
    return _neg_only("E5", bad, ["name is unique within the folder given", "scopes (personal, project, plugin) are not visible from here"], low=0,
                     finding="Rename or namespace through a plugin.")


@check("E11")
def e11(c: Ctx):
    loops = []
    lines = c.body.splitlines()
    for i, ln in enumerate(lines):
        if LOOP_WORDS.search(ln) and not re.search(r"(?i)\buntil (?:the )?(?:user|you have|done|finished|complete)", ln):
            window = " ".join(lines[max(0, i - 1): i + 3])
            loops.append((c.body_line_no(i), ln.strip()[:110], bool(CAP_WORDS.search(window))))
    if not loops:
        return _na("E11", "no loop, retry or repeat wording in the body")
    uncapped = [f"line {n}: {t}" for n, t, ok in loops if not ok]
    if not uncapped:
        return _rec("E11", 2, [f"{len(loops)} loop(s), each with a cap"], "Loops state a maximum. A no-progress stop rule needs a person to confirm.")
    return _rec("E11", 1 if len(uncapped) < len(loops) else 0, uncapped[:4], f"{len(uncapped)} of {len(loops)} loop or retry instruction(s) have no numeric cap.")


# ---------------------------------------------------------------------------------------------- driver

def run_checks(rubric: Rubric, ctx: Ctx) -> dict[str, dict]:
    """Score every rubric item that has a binding and applies on this surface. Failures become 'not assessed'."""
    out: dict[str, dict] = {}
    for iid, item in rubric.items.items():
        if not applies(item, ctx.surface):
            continue
        fn = CHECKS.get(iid)
        if not fn:
            continue
        try:
            rec = fn(ctx)
        except Exception as e:   # noqa: BLE001 - one broken check must not stop the review
            rec = score_record(iid, None, "not_assessed", method="static", reason=f"the check failed: {type(e).__name__}: {str(e)[:120]}")
        out[iid] = rec
    return out


def bound_ids() -> list[str]:
    return sorted(CHECKS, key=lambda s: (s[0], int(re.sub(r"\D", "", s)), s))
