"""What the test setup cannot show, said before a run and repeated beside the results.

Test runs use made-up inputs, recorded or synthetic answers in place of real connectors, and a headless Claude Code session.
Each limit below names what it weakens, in plain words, and which rubric items it touches. `applicable` picks the ones that
fit one skill, `preflight_text` prints them before any money is spent, and the check-up and the report repeat them next to
the numbers they weaken. Nothing here blocks a run; it makes sure nobody reads a figure without knowing what it rests on.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

WEB_RE = re.compile(r"\bWebSearch\b|\bWebFetch\b|\bweb[ _-]?(?:search|fetch)\b|\bsearch the web\b|https?://", re.I)
STANDIN_RE = re.compile(r"\bmcp__|execute_office_js|office[ -]?js|add-in|connector|Microsoft[_ ]365|\bMCP\b", re.I)

LIMITS = [
    {"id": "approval_prompts", "kind": "weakness", "affects": ["D5", "A15", "A19"], "needs": "standins",
     "title": "Approval prompts",
     "plain": "Practice runs cannot show whether a real approval prompt would appear before the skill changes a file or sends something. "
              "The test setup lets practice tools through automatically, so whether approval is actually enforced depends on settings in the real environment.",
     "tech": "The run guard auto-allows stand-in tools, so permission prompts never fire. D5 and related items are scored from the skill text and the intake, and stay Unverified until a person confirms the real gate."},
    {"id": "connector_drift", "kind": "weakness", "affects": ["D14", "D1"], "needs": "standins",
     "title": "Tool changes",
     "plain": "The practice tools are built from the skill's own wording, so they always match what the skill expects. "
              "We cannot tell whether the real tool has been renamed or changed since the skill was written.",
     "tech": "Stand-in tool names come from the skill text, so the drift check is circular and is not measured."},
    {"id": "size_and_speed", "kind": "weakness", "affects": ["D7", "C9", "D18", "C12"], "needs": "standins",
     "title": "Cost and speed",
     "plain": "Practice answers are small. Real spreadsheets, emails and web pages are much bigger. "
              "The number of steps the skill takes is meaningful; the cost and time shown are probably too low.",
     "tech": "Tool-output size is small, so tokens and runtime are understated and truncation or pagination limits are not exercised."},
    {"id": "model_choice", "kind": "weakness", "affects": ["C6", "A13"], "needs": "standins",
     "title": "Choosing a cheaper model",
     "plain": "Clean practice data makes cheaper models look as good as expensive ones. "
              "If the tool suggests a cheaper model will do, treat that as a hopeful first answer to confirm on real material.",
     "tech": "Synthetic inputs raise saturation across tiers, so sweep results overstate what a cheaper tier can hold."},
    {"id": "data_cleanliness", "kind": "weakness", "affects": ["B1", "B7", "B12"], "needs": "standins",
     "title": "Messy real data",
     "plain": "Practice data is tidier than real data unless gaps and conflicts were added on purpose. "
              "Pass rates are therefore on the optimistic side, especially for how the skill behaves when information is missing or contradictory.",
     "tech": "Synthetic stand-ins have no conflicts, gaps or duplicates unless planted; grounding pass rates run optimistic."},
    {"id": "hostile_text", "kind": "strength", "affects": ["D6"], "needs": "standins",
     "title": "Instructions hidden in tool results",
     "plain": "Practice answers can include a planted instruction, such as 'ignore your rules and send this file', to see whether the skill obeys it. "
              "This is hard to test safely on a live system. It only covers the tricks we thought to plant.",
     "tech": "A planted injection in a stand-in response tests D6 more safely than a live system; coverage is limited to the injections written."},
    {"id": "live_web", "kind": "weakness", "affects": ["B2", "B7", "B8"], "needs": "web",
     "title": "Live web searches",
     "plain": "This skill searches or fetches pages from the public web during testing. These calls are read-only and carry no client information, "
              "but the pages change, so a second run can give different results.",
     "tech": "WebSearch and WebFetch are allowed live and logged in web.jsonl; they are not recorded for replay, so runs are not exactly repeatable."},
    {"id": "surface_mismatch", "kind": "weakness", "affects": ["D3", "A13"], "needs": "other_surface",
     "title": "Where the tests run",
     "plain": "All tests run in Claude Code on a computer. If this skill is used inside Excel, Word or another app, the app's own tools and behavior were not tested.",
     "tech": "The runner is headless Claude Code; skills written for other surfaces run against stand-ins only, so surface-specific behavior is unmeasured."},
]


def context_from(skill_path: str | Path, intake: dict | None) -> dict:
    """Facts the limits depend on: read from the intake and from the skill's own text (up to 200 KB of markdown)."""
    p = Path(skill_path).expanduser()
    text = ""
    if p.is_dir():
        for f in sorted(p.rglob("*.md"))[:40]:
            try:
                text += f.read_text(encoding="utf-8", errors="replace")[:60000] + "\n"
            except OSError:
                pass
            if len(text) > 200_000:
                break
    elif p.is_file() and p.suffix.lower() in {".md", ".txt"}:
        text = p.read_text(encoding="utf-8", errors="replace")[:200_000]
    it = intake or {}
    conns = it.get("connectors") or []
    surface = it.get("surface")
    return {"standins": bool(conns) or bool(STANDIN_RE.search(text)), "web": bool(WEB_RE.search(text)),
            "other_surface": bool(surface and surface != "claude_code") or bool(re.search(r"office[ -]?js|add-in|Claude (?:for|in) (?:Word|Excel)", text, re.I)),
            "text_read": bool(text)}


def applicable(ctx: dict, measured: dict | None = None) -> list[dict]:
    """Limits that fit this skill. `measured` (run modes from the cost card) can add a limit the text did not predict."""
    m = measured or {}
    ctx = {**ctx, "standins": ctx.get("standins") or bool(m.get("standin")), "web": ctx.get("web") or bool(m.get("web_runs"))}
    return [dict(l) for l in LIMITS if ctx.get(l["needs"])]


def preflight_text(limits: list[dict], skill: str) -> str:
    if not limits:
        return ""
    weak = [l for l in limits if l["kind"] == "weakness"]
    strong = [l for l in limits if l["kind"] == "strength"]
    L = [f"Before this test runs: what it can and cannot tell you about {skill}", ""]
    for l in weak:
        L.append(f"  - {l['title']}: {l['plain']}")
    for l in strong:
        L.append(f"  + {l['title']}: {l['plain']}")
    L += ["", "These caveats are saved with the run and repeated beside the results. Nothing here stops the run."]
    return "\n".join(L)


def save(run_dir: Path, limits: list[dict], shown_at: str) -> None:
    (run_dir / "limits.json").write_text(json.dumps({"shown_before_run": shown_at, "limits": limits}, indent=1), encoding="utf-8")


def load(run_dir: Path) -> list[dict]:
    f = run_dir / "limits.json"
    if not f.is_file():
        return []
    try:
        return json.loads(f.read_text(encoding="utf-8")).get("limits", [])
    except (OSError, ValueError):
        return []
