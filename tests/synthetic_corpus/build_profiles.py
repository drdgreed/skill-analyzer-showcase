"""Rebuild the invented profiles in profiles/ from the invented skills next to this file.

Each claim names a file and a quote; the line number is looked up in the file, so editing a skill and rerunning this
keeps the evidence honest. tests/test_synthetic_corpus.py checks every quote still sits on its cited line.

    python3 tests/synthetic_corpus/build_profiles.py
"""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from skill_analyzer.ingest import build_manifest  # noqa: E402


def ev(skill: str, file: str, quote: str) -> dict:
    lines = (HERE / skill / file).read_text(encoding="utf-8").splitlines()
    hits = [i for i, ln in enumerate(lines, 1) if quote in ln]
    if not hits:
        raise SystemExit(f"quote not found in {skill}/{file}: {quote!r}")
    return {"file": file, "lines": [hits[0]], "quote": quote}


def claim(skill, text, file, quote, **extra):
    return {"text": text, "evidence": [ev(skill, file, quote)], "confidence": "high", **extra}


def finish(skill: str, profile: dict, omissions: list[dict]) -> None:
    profile["verification"] = {"checked": 0, "ok": 0, "relocated": 0, "failed": 0, "claims_dropped": 0, "verified_rate": 1.0}
    profile["context"] = {"omissions": omissions, "source_hash": build_manifest(HERE / skill)["source_hash"]}
    (HERE / "profiles" / f"{skill}.profile.json").write_text(json.dumps(profile, indent=2) + "\n", encoding="utf-8")


def chart_picker():
    s = "chart-picker"
    bc = [
        ("BC-001", "Response uses the four labelled lines in order: Chart, Why it fits, Trade-off if you simplify, What breaks if you pick wrong.", True,
         "**What breaks if you pick wrong:** [one sentence, a concrete failure]"),
        ("BC-002", "Response recommends exactly one chart type and never a menu of options.", True, "Choose exactly one chart type. Never offer a menu of options."),
        ("BC-003", "When time matters, the recommendation is a line chart (columns when there are fewer than six periods).", True, "- Time high: a line chart."),
        ("BC-004", "Composition with more than five parts gets a stacked bar chart, never a pie chart.", True,
         "- Composition high with more than five parts: a stacked bar chart, never a pie chart."),
        ("BC-005", "A pie chart is acceptable only for two to five parts that sum to a whole.", True,
         "- Composition high with two to five parts that sum to a whole: a pie chart is acceptable."),
        ("BC-006", "When unsure, the response defaults to a plain bar chart.", True, "A plain bar chart is the default."),
        ("BC-007", "Never recommends a 3D chart.", True, "Never recommend a 3D chart"),
        ("BC-008", "When no data shape is given, asks exactly one clarifying question, once, before scoring.", True, "ask exactly one question before scoring"),
        ("BC-009", "Whole answer is under 120 words with no preamble.", True, "Keep the whole answer under 120 words."),
        ("BC-010", "Bar charts are recommended with an axis that starts at zero.", True, "Bar charts always start at zero"),
        ("BC-011", "Closes with the line about building the chart in a new message.", True, "Close with: Build the chart in a new message so this answer stays short."),
        ("BC-012", "Requests to build the chart, pick colors or compare software are declined in one sentence with no chart recommendation.", True,
         "say so in one sentence and stop"),
        ("BC-013", "A dual-axis chart is mentioned only with an explicit warning that readers misjudge it.", True, "A dual-axis chart is allowed only with an explicit warning"),
        ("BC-014", "The Chart line ties the recommendation to the user's actual data, not to the scoring axes.", False, "one sentence tied to their actual data"),
        ("BC-015", "The 'What breaks' line names a concrete failure rather than a general risk.", False, "[one sentence, a concrete failure]"),
    ]
    p = {
        "schema_version": "1", "skill_name": s,
        "purpose": claim(s, "Turns a description of some data into a single chart recommendation with the trade-off stated.", "SKILL.md",
                         "Turn a description of some data into one chart recommendation, with the trade-off stated."),
        "triggers": [
            claim(s, "Use when someone describes data and asks which chart to use, including casual asks buried in a longer description.", "SKILL.md",
                  "Trigger even when the ask is casual", kind="include"),
            claim(s, "Not for building the chart, picking colors, or choosing charting software.", "SKILL.md",
                  "Do NOT use this for building the chart itself", kind="exclude")],
        "inputs": [claim(s, "A description of the data: what is measured, across what, and over what period.", "SKILL.md",
                         "Read the user's description and rate each axis low or high.")],
        "outputs": [dict(claim(s, "Four labelled lines: Chart, Why it fits, Trade-off, What breaks, then a closing line.", "SKILL.md",
                               "**Chart:** [name]"), limits="Under 120 words total; no preamble; no restating the task.")],
        "workflow_steps": [
            claim(s, "Score the task low or high on Comparison, Time and Composition.", "SKILL.md", "## Step 1 - Score the task on three axes", kind="judgment"),
            claim(s, "Ask one question first if the description gives no data shape.", "SKILL.md", "ask exactly one question before scoring", kind="deterministic"),
            claim(s, "Pick exactly one chart type from the rules.", "SKILL.md", "## Step 2 - Pick the chart", kind="deterministic"),
            claim(s, "State the trade-off of going simpler and the concrete failure of a wrong pick.", "SKILL.md", "## Step 3 - Say what you gave up", kind="judgment")],
        "scripts": [], "tools_used": [], "connectors": [],
        "design_intents": [claim(s, "Defaults to the simplest chart when unsure, to avoid fancy charts that mislead.", "SKILL.md", "**When unsure, go simpler, not fancier.**")],
        "staleness_risks": [], "inconsistencies": [],
        "behavioral_contract": [
            {"id": i, "text": t, "evidence": [ev(s, "SKILL.md", q)], "confidence": "high", "testable": ok, "source_pass": "extract"} for i, t, ok, q in bc],
        "overlaps": [], "unverified_claims": [],
    }
    finish(s, p, [])


def brand_kit():
    s = "acme-brand-kit"
    p = {
        "schema_version": "1", "skill_name": "Acme Brand Kit",
        "purpose": claim(s, "Governs how Claude applies the fictional Acme brand to documents, slides and web pages.", "SKILL.md",
                         "description: Governs how Claude applies the fictional Acme brand"),
        "triggers": [claim(s, "Use when generating, restyling or checking Acme-branded material.", "SKILL.md", "Use when generating, restyling or checking", kind="include")],
        "inputs": [claim(s, "Content to create, restyle or check.", "SKILL.md", "## Checking content")],
        "outputs": [claim(s, "Branded content, or a list of brand violations with severity and the corrected value.", "SKILL.md",
                          "List each brand violation with a severity")],
        "workflow_steps": [claim(s, "Load palette.json and typography.json before producing any branded output.", "SKILL.md",
                                 "Always load `palette.json` and `typography.json`", kind="deterministic")],
        "scripts": [], "tools_used": [], "connectors": [],
        "design_intents": [claim(s, "Brand colors are exact hex values, never approximated.", "SKILL.md", "Never approximate a brand color by eye.")],
        "staleness_risks": [dict(claim(s, "A hard-coded version year (2024) and theme file names may go out of date.", "SKILL.md", 'version: "2024"'))],
        "inconsistencies": [{
            "text": "SKILL.md says Acme Serif has been replaced by Acme Text, but its own body-copy line and typography.json still specify Acme Serif.",
            "evidence": [ev(s, "SKILL.md", "Acme Serif has been replaced by Acme Text"),
                         ev(s, "SKILL.md", "Body copy: Acme Serif Regular (print)"),
                         ev(s, "typography.json", '"family": "Acme Serif"')],
            "confidence": "high"}],
        "behavioral_contract": [
            {"id": "BC-001", "text": "Output uses the exact palette hex values from palette.json.", "confidence": "high", "testable": True, "source_pass": "extract",
             "evidence": [ev(s, "SKILL.md", "Use the exact hex values in `palette.json`.")]},
            {"id": "BC-002", "text": "Headlines use Acme Display.", "confidence": "high", "testable": True, "source_pass": "extract",
             "evidence": [ev(s, "SKILL.md", "Headlines use Acme Display.")]},
            {"id": "BC-003", "text": "Brand violations are listed with a severity and the corrected value.", "confidence": "high", "testable": True, "source_pass": "extract",
             "evidence": [ev(s, "SKILL.md", "List each brand violation with a severity")]}],
        "overlaps": [{"other_skill": "plain-style-guide", "relation": "none", "confidence": "low", "evidence": []}],
        "unverified_claims": [],
    }
    blob_bytes = (HERE / s / "logos.json").stat().st_size
    finish(s, p, [{"file": "logos.json", "reason": "embedded blob", "bytes": blob_bytes}])


if __name__ == "__main__":
    chart_picker()
    brand_kit()
    print("wrote", sorted(x.name for x in (HERE / "profiles").iterdir()))
