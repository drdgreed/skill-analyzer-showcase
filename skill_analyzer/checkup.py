"""The Skill Check-up: a short, plain-language page for the people who wrote the skill.

One content model (a list of blocks) is built from a run's saved results and rendered twice, to a self-contained HTML
page and to a Word file. The technical report (`report.md`) is unchanged and is linked as "For reviewers".

Writing rules this module follows, so a reader with no technical background can act on it:
- no term that needs a glossary in the first two sections; "invariant" is "must-never rule", "gate" is "must-pass check",
  "stand-in" is "practice data", "uplift" is "improvement over Claude alone", tokens are shown as cents;
- every number comes with its denominator and what it was measured on;
- say what is known and what is not; never turn "not checked" into "fine";
- every action says what to do, why, how long it takes, who does it, and what it unlocks.
Lessons come from a fixed library (`lessons/lessons.json`) that a person reviews; the analyzer only picks and fills in.
"""
from __future__ import annotations

import html
import json
import re
from datetime import date
from pathlib import Path

LESSONS_FILE = Path(__file__).with_name("lessons") / "lessons.json"

GLOSSARY = [
    ("Skill", "A set of written instructions (and sometimes scripts) that Claude follows for one kind of job."),
    ("Description", "The two or three lines at the top of a skill. Claude reads only this to decide whether to use the skill."),
    ("Practice data", "Made-up inputs and made-up answers from tools, used so no real client information is touched during testing."),
    ("Checks", "Specific things a good answer must contain or must avoid. Each practice task has several."),
    ("Improvement over Claude alone", "How many more checks Claude passes with your skill than without it, on the same practice tasks."),
    ("Must-never rule", "A rule about never doing something harmful, such as inventing a figure, changing the original file or revealing private data. These are tested separately and reported apart from the improvement figure."),
    ("Must-pass check", "A review item that has to be satisfied before a skill is used even in a small trial, whatever the overall score."),
    ("Needs a person", "The analyzer cannot decide this by itself. Someone with the right knowledge or authority has to."),
    ("Cost per use", "What one run of the skill costs in computing charges, in cents or dollars. Longer skills and bigger inputs cost more."),
    ("AI Governance Board", "The group that clears skills for use with client or sensitive data."),
]

BUSINESS_VERDICTS = {
    "green_prod": ("green", "Ready for everyday use", "This skill meets the review's bar for everyday use. Approval still belongs to its owner and, for client data, the AI Governance Board."),
    "green_pilot": ("green", "Ready for a small trial", "This skill is ready to try with a small group. A few items remain before it is ready for everyday use."),
    "red": ("red", "Fix these first", "Some must-pass checks failed or the score is low. The actions below say what to change."),
    "amber": ("amber", "We could not confirm everything yet", "Nothing here has failed outright, but some must-pass items still need a person's answer before this skill can be called ready."),
    "thin": ("amber", "Too early to judge", "Only part of the review could be scored automatically, and nothing has failed a must-pass check. Measure the skill on practice tasks and confirm the model's proposed scores to get a fair result."),
    "plain": ("grey", "Reviewed", "No rubric score was produced for this run."),
}


def load_lessons(path: Path | None = None) -> list[dict]:
    return json.loads((path or LESSONS_FILE).read_text(encoding="utf-8"))["lessons"]


# ---------------------------------------------------------------- small helpers

def money(x: float | None) -> str:
    if x is None:
        return "not measured"
    if x < 1:
        c = x * 100
        return f"about {c:.0f} cents" if c >= 1 else "under 1 cent"
    return f"about ${x:.2f}"


def _mean(stat: dict | None) -> float | None:
    return None if not stat else stat.get("mean")


def _of100(rate: float | None) -> str:
    return "n/a" if rate is None else f"{round(100 * rate)} of 100"


def _clean(text: str, n: int = 240) -> str:
    t = re.sub(r"\s+", " ", (text or "").replace("`", "")).strip()
    return t if len(t) <= n else t[: n - 1].rstrip() + "…"


def _item_map(rs: dict | None) -> dict[str, dict]:
    return {r["id"]: r for r in (rs or {}).get("items", [])}


def _lesson_for(lessons: list[dict], rubric_id: str | None = None, analyzer: str | None = None) -> dict | None:
    for l in lessons:
        if rubric_id and rubric_id in l.get("rubric", []):
            return l
        if analyzer and analyzer in l.get("analyzer", []):
            return l
    return None


def _first_sentence(text: str, n: int = 150) -> str:
    t = re.sub(r"\s+", " ", (text or "").replace("`", "")).strip()
    m = re.match(r"(.+?[.!?])(\s|$)", t)
    first = m.group(1) if m else t
    return first if len(first) <= n else _clean(first, n)


def _snapshot_lines(snap: Path | None, rec: dict) -> str | None:
    if not snap:
        return None
    tgt = rec.get("target") or {}
    f = snap / tgt.get("file", "SKILL.md")
    if not f.is_file():
        return None
    lines = f.read_text(encoding="utf-8", errors="replace").splitlines()
    span = tgt.get("lines") or []
    if not span:
        return None
    a, b = span[0], span[-1]
    text = " ".join(x.strip() for x in lines[max(a - 1, 0):b] if x.strip())
    return _clean(text, 260) or None


def _diff_after(rec: dict) -> str | None:
    d = rec.get("diff")
    if not d:
        return None
    added = [ln[1:].strip() for ln in d.splitlines() if ln.startswith("+") and not ln.startswith("+++") and ln[1:].strip()]
    return _clean(" ".join(added), 300) or None


# ---------------------------------------------------------------- the content model

def build_checkup(run: dict, *, snapshot: Path | None = None, lessons: list[dict] | None = None, today: str | None = None) -> list[dict]:
    """Return the page as a list of blocks. `run` is the dict `collect_run` builds; `snapshot` is the saved copy of the skill text."""
    lessons = lessons if lessons is not None else load_lessons()
    m, rs, card = run["manifest"], run.get("rubric"), run.get("cost_card")
    recs, eq, plan, it = run.get("recommendations"), run.get("equivalence"), run.get("plan") or {}, run.get("intake") or {}
    items = _item_map(rs)
    B: list[dict] = []
    add = B.append
    add({"t": "title", "text": f"Skill Check-up: {m['skill_name']}", "sub": f"{today or date.today().isoformat()}  ·  version {m['source_hash'][:8]}"})

    # ---- 1. headline
    gate_fails = [r for r in (rs or {}).get("items", []) if r.get("gate") and r["status"] == "scored" and r["score"] is not None
                  and r["score"] < 2 and not r["excluded"]]
    unverified = (rs or {}).get("gate_unscored") or []
    if eq:
        v = eq["verdict"]
        color = {"pass": "green", "fail": "red", "needs_human": "amber", "inconclusive": "amber"}[v]
        head = {"pass": "The revised skill holds up in testing", "fail": "The revision made something worse",
                "needs_human": "A person needs to look at a few outputs", "inconclusive": "The tests could not settle it"}[v]
        text = _clean(eq["statement"], 400)
        small = "Verification result: " + v.replace("_", " ") + ". No difference found is not the same as no difference."
    elif rs:
        thin = bool(rs.get("provisional")) and (rs.get("coverage") or 0) < 0.5
        if gate_fails:
            key = "red"
        elif thin and not rs.get("pilot_ready"):
            key = "thin"
        elif unverified:
            key = "amber"
        elif rs.get("production_eligible"):
            key = "green_prod"
        elif rs.get("pilot_ready"):
            key = "green_pilot"
        elif rs["verdict"] == "Needs work":
            key = "red"
        else:
            key = "amber"
        color, head, text = BUSINESS_VERDICTS[key]
        bits = []
        if gate_fails:
            bits.append(f"{len(gate_fails)} must-pass check{'s' if len(gate_fails) != 1 else ''} failed")
        if unverified:
            bits.append(f"{len(unverified)} must-pass item{'s' if len(unverified) != 1 else ''} still need{'s' if len(unverified) == 1 else ''} a person's answer")
        if bits:
            text = text + " (" + "; ".join(bits) + ".)"
        pct = "n/a" if rs["overall_percent"] is None else f"{rs['overall_percent']}%"
        small = (f"Review label: {rs['verdict']}, {pct} of available points. Pilot-ready: {'yes' if rs.get('pilot_ready') else 'no'}. "
                 f"Production-eligible: {'yes' if rs.get('production_eligible') else 'no'}."
                 + (" Provisional: " + "; ".join(rs.get("reasons", [])) + "." if rs.get("provisional") else ""))
    else:
        color, head, text = BUSINESS_VERDICTS["plain"]
        small = ""
    inv_rate = (((card or {}).get("runtime") or {}).get("old_skill") or {}).get("pass_rate_invariant")
    if inv_rate and inv_rate["mean"] < 1 and not eq:
        color, head = "red", "Fix these first"
        text = ("A rule this skill must never break was broken in the practice runs "
                f"({round(100 * (1 - inv_rate['mean']))} of every 100 must-never checks). " + text)
    add({"t": "banner", "color": color, "head": head, "text": text, "small": small})

    # ---- what the skill does
    add({"t": "h2", "text": "What this skill does"})
    add({"t": "p", "text": _clean(run["profile"]["purpose"]["text"], 500)})

    # ---- 2. how much it helps
    add({"t": "h2", "text": "How much it helps"})
    rt = (card or {}).get("runtime") or {}
    ws, os_ = rt.get("without_skill") or {}, rt.get("old_skill") or {}
    if card and ws and os_:
        key = "pass_rate_capability" if (ws.get("pass_rate_capability") and os_.get("pass_rate_capability")) else "pass_rate"
        a, b = _mean(ws.get(key)), _mean(os_.get(key))
        rows = [["Claude alone", _of100(a) + " checks right"],
                ["Claude with your skill", _of100(b) + " checks right" + (f"  ({round(100 * (b - a)):+d})" if a is not None and b is not None else "")],
                ["Cost of one use", money(_mean(os_.get("cost_usd")))],
                ["Time for one use", f"about {round(_mean(os_.get('seconds')) or 0)} seconds"]]
        add({"t": "table", "rows": rows})
        n = os_.get("total_runs")
        add({"t": "p", "text": f"Measured on {n} practice runs with made-up inputs. This is how much better Claude does on these tasks with your skill; "
                               "it is not a promise about every real task."})
        if a is not None and b is not None:
            if a >= 1:
                add({"t": "p", "text": "Claude alone already passed every check, so there was no room for the skill to improve on these tasks."})
            else:
                add({"t": "p", "text": f"Of the distance between Claude alone ({_of100(a)}) and a perfect score, the skill closed {round(100 * (b - a) / (1 - a))}%."})
        add({"t": "note", "text": "How to read these numbers. Each practice task has several yes/no checks written from the skill's own rules, such as "
                                  "'the draft names no other tenant'. The figure is the share of checks passed across all runs. It is not an exam grade: "
                                  "easy checks that Claude passes on its own pull both lines up, so a high score alone does not mean a strong skill, and "
                                  "a modest score does not mean a weak one. What matters is the gap between the two lines, which checks made the "
                                  "difference, and which important checks are still missed."})
        moved, missed = _moved_and_missed(run.get("benchmark"))
        if moved:
            add({"t": "h3", "text": "Where the skill made the difference"})
            add({"t": "list", "items": moved})
        if missed:
            add({"t": "h3", "text": "What it still gets wrong"})
            add({"t": "list", "items": missed})
        n_runs = os_.get("total_runs") or 0
        if n_runs and n_runs < 12:
            add({"t": "note", "text": f"Small sample: {n_runs} runs for each line. With this few runs a difference of a few points can be luck. "
                                      "Treat this as a first look; a full run repeats each task more times."})
        sat = rt.get("saturation")
        if sat and sat.get("same_rate_in_both"):
            add({"t": "p", "text": f"{sat['same_rate_in_both']} of the {sat['capability_assertions']} checks were passed just as often without the skill, "
                                   "so the skill adds nothing there. That is not a fault, but those checks do not show what the skill is for."})
        inv = os_.get("pass_rate_invariant")
        if inv:
            r = inv["mean"]
            if r >= 1:
                add({"t": "good", "text": f"Must-never rules: kept every time ({inv.get('n', '')} checks across the practice runs)."})
            else:
                add({"t": "bad", "text": f"Must-never rules: broken in {round(100 * (1 - r))} of every 100 checks. This matters more than the improvement figure; see the actions below."})
        else:
            add({"t": "note", "text": "No must-never rules were written down for this skill, so none were tested. Lesson 3 below explains why that is worth doing."})
    else:
        add({"t": "note", "text": "Not measured yet. This check-up so far reads the skill's text only; it cannot say how much the skill helps."})

    # ---- how far to trust it
    lims = run.get("limits") or []
    if lims:
        add({"t": "h2", "text": "How far to trust these numbers"})
        add({"t": "p", "text": "The tests use made-up inputs and practice versions of any tools, so no real client information is touched. "
                               "That limits what they can show. Please read these before relying on a number above."})
        weak = [l for l in lims if l["kind"] == "weakness"]
        strong = [l for l in lims if l["kind"] == "strength"]
        if weak:
            add({"t": "list", "items": [f"{l['title']}: {l['plain']}" for l in weak]})
        for l in strong:
            add({"t": "good", "text": f"{l['title']}: {l['plain']}"})

    # ---- 3. what to do next
    add({"t": "h2", "text": "What to do next"})
    actions = _actions(recs, items, lessons, snapshot)
    _, missed_all = _moved_and_missed(run.get("benchmark"))
    broken = [m[len("Must-never rule: "):] for m in missed_all if m.startswith("Must-never rule: ")]
    if broken:
        actions.insert(0, {"title": "Make the skill keep its must-never rules", "rec_id": None, "rubric": None, "yours": None, "diff_after": None,
                           "why": "These rules were broken in the practice runs, so the skill can still cause the harm it is meant to prevent: "
                                  + "; ".join(b.split("  (")[0] for b in broken[:3]) + ".",
                           "effort": "30 minutes to 1 hour", "who": "You, the author", "unlock": "Required before a small trial",
                           "needs_person": True, "gate": True})
    if actions:
        for i, a in enumerate(actions[:3], 1):
            add({"t": "action", "n": i, **a})
        rest = actions[3:]
        if rest:
            add({"t": "h3", "text": "Also worth doing"})
            add({"t": "list", "items": [a["title"] + f"  ({a['effort']})" for a in rest]})
    else:
        add({"t": "p", "text": "Nothing to fix from the checks that could be run."})

    # ---- 4. what we could not check
    add({"t": "h2", "text": "What we could not check"})
    cant: list[str] = []
    gov = it.get("data_governance")
    if gov in ("unknown", "sensitive_not_cleared"):
        cant.append("Whether this skill may handle sensitive or client data. The AI Governance Board decides; until it does, treat any result here as provisional.")
    qs = {q["id"]: q for q in (rs or {}).get("questions") or []}
    for gid in unverified:
        if gid in qs:
            cant.append(_clean(qs[gid]["ask"], 220))
        else:
            cant.append(f"A must-pass item ({_clean((items.get(gid) or {}).get('title', gid), 100)}) needs a person's answer before the skill can be called ready.")
    for qid, q in list(qs.items())[:4]:
        if qid not in unverified:
            cant.append(_clean(q["ask"], 200))
    awaiting = [r for r in (rs or {}).get("items", []) if r["status"] == "signals_only" and "awaiting a person" in r.get("reason", "") and not r["excluded"]]
    if awaiting:
        cant.append(f"{len(awaiting)} score{'s' if len(awaiting) != 1 else ''} proposed by the model are waiting for a person to confirm; until then they do not count.")
    if it and not it.get("confirmed"):
        cant.append("The intake answers (what tools the skill uses, how it is run) were filled in automatically and have not been confirmed by a person.")
    if plan.get("held_for_standin"):
        cant.append("Some practice tasks were held back because they need a tool that has no practice data yet: " + ", ".join(plan["held_for_standin"]) + ".")
    if plan.get("held_for_fixture"):
        cant.append("Some practice tasks need a sample file nobody has supplied yet: " + ", ".join(plan["held_for_fixture"]) + ".")
    fz = run.get("freeze") or {}
    if fz.get("state") == "drift":
        cant.insert(0, "This run does not match the frozen setup (" + "; ".join(fz["problems"]) + "). It was run anyway on request and does not count as a held-out result.")
    if rs and (rs.get("coverage") or 0) < 0.5:
        cant.insert(0, f"Only {int((rs.get('coverage') or 0) * 100)}% of the review (by weight) could be scored automatically. The rest needs a person's judgment or a measured test run, so the percentage is not a fair verdict yet.")
    if not card:
        cant.append("No practice runs have been done yet, so how much the skill improves quality, and what it costs per use, is unknown.")
    add({"t": "list", "items": cant or ["Everything the analyzer could check was checked. Reviewers may still ask for more."]})

    # ---- 5. lessons
    picks = _pick_lessons(actions, rs, lessons, has_invariants=bool((os_ or {}).get("pass_rate_invariant")), strong=bool(card and os_))
    if picks:
        add({"t": "h2", "text": "Skill-writing lessons from this review"})
        add({"t": "p", "text": "These are habits that make skills work better and cost less. Each one comes from something found in this skill."})
        for i, p in enumerate(picks[:3], 1):
            add({"t": "lesson", "n": i, **p})
    good = _strengths(rs, items, lessons)
    if good:
        add({"t": "h2", "text": "What you did well"})
        add({"t": "list", "items": good})

    # ---- footer
    add({"t": "h2", "text": "Words used on this page"})
    add({"t": "glossary", "rows": [[a, b] for a, b in GLOSSARY]})
    spend = ((card or {}).get("measurement") or {}).get("spend_usd")
    add({"t": "foot", "text": "Made by the skill analyzer from automated tests. Scores marked as model-judged are advisory until a person confirms them. "
                              "The full technical report for reviewers is report.md, in the same folder."
                              + (f" Computing cost of this analysis: ${spend:.2f}." if spend is not None else "")})
    return B


def _moved_and_missed(bench: dict | None) -> tuple[list[str], list[str]]:
    """Plain lines for the checks the skill turned from missed to passed, and the checks it still misses (must-never rules first)."""
    if not bench:
        return [], []
    moved, missed = [], []
    for row in (bench.get("assertions") or {}).values():
        w, o = row["results"].get("without_skill") or [], row["results"].get("old_skill") or []
        if not w or not o:
            continue
        wr, orr = sum(w) / len(w), sum(o) / len(o)
        line = f"{row['text'].rstrip('.')}  (without the skill: {sum(w)} of {len(w)} runs; with it: {sum(o)} of {len(o)})"
        must = row.get("kind") == "invariant"
        if orr - wr >= 0.5:
            moved.append((-(orr - wr), line))
        if orr < 1:
            missed.append((0 if must else 1, orr, ("Must-never rule: " if must else "") + line))
    moved.sort()
    missed.sort(key=lambda x: (x[0], x[1]))
    return [m[1] for m in moved[:5]], [m[2] for m in missed[:6]]


def _actions(recs: dict | None, items: dict[str, dict], lessons: list[dict], snapshot: Path | None) -> list[dict]:
    out = []
    for r in (recs or {}).get("recommendations", []):
        rb = r.get("rubric") or {}
        les = _lesson_for(lessons, rb.get("id")) or (_lesson_for(lessons, analyzer="must_never") if r.get("class") == "improving" and "invariant" in r.get("rationale", "").lower() else None)
        title = les["title"] if les else _first_sentence(r["rationale"], 150)
        why = les["why"] if les else _clean(r["rationale"], 260)
        eff = (r.get("effort") or {}).get("label")
        effort = ("Depends on the approver" if les and les["effort"] == "Needs an approver" else les["effort"]) if les else (str(eff).replace("_", " ") if eff and eff != "unknown" else "a few minutes to an hour")
        needs_person = not r.get("draftable")
        who = "You. The analyzer can draft the wording if you ask." if r.get("draftable") else "You, the author"
        if les and les["effort"] == "Needs an approver":
            who = "An approver (your administrator or the AI Governance Board)"
        unlock = ("Required before a small trial" if rb.get("gate") else
                  "Raises the review score" if rb else "Housekeeping; improves reliability")
        mine = _snapshot_lines(snapshot, r) if (les or {}).get("quote_ok") else None   # quote the author only where the text is the problem
        out.append({"title": title, "why": why, "effort": effort, "who": who, "unlock": unlock, "rec_id": r["id"],
                    "rubric": rb.get("id"), "yours": mine, "diff_after": _diff_after(r), "needs_person": needs_person,
                    "gate": bool(rb.get("gate"))})
    out.sort(key=lambda a: (not a["gate"],))      # must-pass items first; ranking inside each group is the analyzer's
    seen, uniq = set(), []
    for a in out:                                   # two rubric items can lead to the same advice; say it once
        if a["title"] in seen:
            continue
        seen.add(a["title"])
        uniq.append(a)
    return uniq


def _pick_lessons(actions: list[dict], rs: dict | None, lessons: list[dict], *, has_invariants: bool, strong: bool) -> list[dict]:
    picks, seen = [], set()

    def take(les, a=None):
        if not les or les["id"] in seen:
            return
        seen.add(les["id"])
        yours = (a or {}).get("yours")
        after = (a or {}).get("diff_after")
        picks.append({"title": les["title"], "why": les["why"], "habit": les["habit"],
                      "yours": yours, "yours_label": "In your skill" if yours else "For example",
                      "before": yours or les["before"],
                      "after": after or les["after"],
                      "after_label": "Suggested wording" if after else "Better",
                      "draft": les.get("status") != "reviewed"})
    for a in actions:
        les = next((l for l in lessons if a["rubric"] in l.get("rubric", [])), None)
        take(les, a)
    if not has_invariants and strong:
        take(_lesson_for(lessons, analyzer="must_never"))
    return picks


def _strengths(rs: dict | None, items: dict[str, dict], lessons: list[dict]) -> list[str]:
    """Only items where a good score means something was done, not where nothing was found to be wrong."""
    if not rs:
        return []
    ok = [r for r in rs["items"] if r["status"] == "scored" and not r["excluded"] and r["score"] is not None and r["score"] >= 2]
    ok.sort(key=lambda r: -(r.get("weight") or 0))
    out = []
    for r in ok:
        les = next((l for l in lessons if r["id"] in l.get("strength_ids", [])), None)
        if les and les["strength"] not in out:
            out.append(les["strength"])
        if len(out) >= 4:
            break
    return out


# ---------------------------------------------------------------- the team-patterns page

def build_patterns(runs: list[dict], lessons: list[dict] | None = None, today: str | None = None) -> list[dict]:
    """`runs` are collect_run results, one per skill (latest). Shows which habits are most often missed across the library."""
    lessons = lessons if lessons is not None else load_lessons()
    n = len(runs)
    B: list[dict] = [{"t": "title", "text": "Skill library: common patterns", "sub": f"{today or date.today().isoformat()}  ·  {n} skills"}]
    miss: dict[str, list[str]] = {}
    for r in runs:
        rs = r.get("rubric")
        if not rs:
            continue
        for it in rs["items"]:
            if it["excluded"] or it["status"] != "scored" or it["score"] is None or it["score"] >= 2:
                continue
            les = _lesson_for(lessons, it["id"])
            if les:
                miss.setdefault(les["id"], []).append(r["manifest"]["skill_name"])
    B.append({"t": "h2", "text": "Habits most often missed"})
    if not miss:
        B.append({"t": "p", "text": "No scored items fell below the bar in these runs."})
    else:
        rows = []
        by_id = {l["id"]: l for l in lessons}
        for lid, skills in sorted(miss.items(), key=lambda kv: -len(set(kv[1]))):
            sk = sorted(set(skills))
            rows.append([by_id[lid]["title"], f"{len(sk)} of {n}", ", ".join(sk[:6]) + ("…" if len(sk) > 6 else "")])
        B.append({"t": "table3", "head": ["Habit", "Skills affected", "Which"], "rows": rows})
        top = sorted(miss.items(), key=lambda kv: -len(set(kv[1])))[:3]
        B.append({"t": "p", "text": "Best places for training or a shared template: " + "; ".join(
            f"{by_id[lid]['habit'][0].lower() + by_id[lid]['habit'][1:]}" for lid, _ in top)})
    B.append({"t": "foot", "text": "Counts come from rubric items that were scored mechanically; items that need a person are not counted. Skill names are listed so authors can find their own."})
    return B


# ---------------------------------------------------------------- renderers

CSS = """
:root{--bg:#fff;--fg:#1d2330;--mut:#5b6475;--line:#d9dde5;--card:#f6f7fa;--green:#1d7a46;--amber:#a15c00;--red:#b3261e;--grey:#5b6475;--accent:#0b5cad}
@media (prefers-color-scheme:dark){:root{--bg:#14171d;--fg:#e8ebf1;--mut:#a0a8b8;--line:#2e3441;--card:#1c2029;--green:#5cc489;--amber:#f0b35a;--red:#f28b82;--grey:#a0a8b8;--accent:#7fb4f5}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.55 system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
main{max-width:760px;margin:0 auto;padding:28px 16px 60px}
h1{font-size:1.7rem;margin:0 0 2px}h2{font-size:1.25rem;margin:34px 0 8px;padding-top:6px;border-top:1px solid var(--line)}h3{font-size:1.02rem;margin:18px 0 4px}
.sub{color:var(--mut);margin:0 0 18px}.banner{border-left:8px solid var(--c);background:var(--card);padding:14px 16px;border-radius:6px;margin:10px 0}
.banner .head{font-size:1.35rem;font-weight:700;color:var(--c)}.banner .small{color:var(--mut);font-size:.85rem;margin-top:8px}
table{border-collapse:collapse;width:100%;margin:8px 0}td,th{padding:7px 10px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}th{color:var(--mut);font-weight:600;font-size:.85rem}
.good,.bad,.note{padding:9px 12px;border-radius:6px;margin:8px 0;background:var(--card)}.good{border-left:5px solid var(--green)}.bad{border-left:5px solid var(--red)}.note{border-left:5px solid var(--grey)}
.card{border:1px solid var(--line);border-radius:8px;padding:12px 14px;margin:12px 0;background:var(--card)}.card .ttl{font-weight:700}
.meta{display:flex;flex-wrap:wrap;gap:6px 18px;color:var(--mut);font-size:.88rem;margin-top:6px}.meta b{color:var(--fg)}
.cmp{display:grid;grid-template-columns:1fr;gap:8px;margin:10px 0}@media(min-width:620px){.cmp{grid-template-columns:1fr 1fr}}
.cmp>div{border:1px solid var(--line);border-radius:6px;padding:8px 10px;background:var(--bg);font-size:.95rem}.cmp .l{font-size:.78rem;color:var(--mut);text-transform:uppercase;letter-spacing:.04em}
.tag{font-size:.75rem;border:1px solid var(--amber);color:var(--amber);border-radius:10px;padding:1px 8px;margin-left:8px}
.habit{margin-top:8px;font-weight:600}.foot{color:var(--mut);font-size:.85rem;margin-top:30px}dt{font-weight:600;margin-top:8px}dd{margin:0 0 0 0;color:var(--mut)}
@media print{body{font-size:12px}main{padding:0}h2{break-after:avoid}.card,.banner{break-inside:avoid}}
"""


def _e(s) -> str:
    return html.escape(str(s), quote=True)


def render_html(blocks: list[dict]) -> str:
    out = []
    title = next((b["text"] for b in blocks if b["t"] == "title"), "Skill Check-up")
    for b in blocks:
        t = b["t"]
        if t == "title":
            out.append(f"<h1>{_e(b['text'])}</h1><p class='sub'>{_e(b['sub'])}</p>")
        elif t == "banner":
            c = {"green": "var(--green)", "amber": "var(--amber)", "red": "var(--red)", "grey": "var(--grey)"}[b["color"]]
            out.append(f"<div class='banner' style='--c:{c}'><div class='head'>{_e(b['head'])}</div><div>{_e(b['text'])}</div>"
                       + (f"<div class='small'>{_e(b['small'])}</div>" if b.get("small") else "") + "</div>")
        elif t == "h2":
            out.append(f"<h2>{_e(b['text'])}</h2>")
        elif t == "h3":
            out.append(f"<h3>{_e(b['text'])}</h3>")
        elif t == "p":
            out.append(f"<p>{_e(b['text'])}</p>")
        elif t in ("good", "bad", "note"):
            out.append(f"<div class='{t}'>{_e(b['text'])}</div>")
        elif t == "table":
            out.append("<table>" + "".join(f"<tr><td>{_e(r[0])}</td><td><b>{_e(r[1])}</b></td></tr>" for r in b["rows"]) + "</table>")
        elif t == "table3":
            out.append("<table><tr>" + "".join(f"<th>{_e(h)}</th>" for h in b["head"]) + "</tr>"
                       + "".join("<tr>" + "".join(f"<td>{_e(c)}</td>" for c in r) + "</tr>" for r in b["rows"]) + "</table>")
        elif t == "list":
            out.append("<ul>" + "".join(f"<li>{_e(i)}</li>" for i in b["items"]) + "</ul>")
        elif t == "action":
            out.append(f"<div class='card'><div class='ttl'>{b['n']}. {_e(b['title'])}</div><div>{_e(b['why'])}</div>"
                       f"<div class='meta'><span><b>Time:</b> {_e(b['effort'])}</span><span><b>Who:</b> {_e(b['who'])}</span>"
                       f"<span><b>Result:</b> {_e(b['unlock'])}</span></div></div>")
        elif t == "lesson":
            tag = "<span class='tag'>draft lesson, not yet reviewed</span>" if b.get("draft") else ""
            out.append(f"<div class='card'><div class='ttl'>Lesson {b['n']}: {_e(b['title'])}{tag}</div><div>{_e(b['why'])}</div>"
                       f"<div class='cmp'><div><div class='l'>{_e(b['yours_label'])}</div>{_e(b['before'])}</div>"
                       f"<div><div class='l'>{_e(b['after_label'])}</div>{_e(b['after'])}</div></div>"
                       f"<div class='habit'>Habit: {_e(b['habit'])}</div></div>")
        elif t == "glossary":
            out.append("<dl>" + "".join(f"<dt>{_e(a)}</dt><dd>{_e(c)}</dd>" for a, c in b["rows"]) + "</dl>")
        elif t == "foot":
            out.append(f"<p class='foot'>{_e(b['text'])}</p>")
    return ("<!doctype html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"<title>{_e(title)}</title><style>{CSS}</style></head><body><main>" + "\n".join(out) + "</main></body></html>\n")


def render_docx(blocks: list[dict], path: Path) -> bool:
    """Write the Word version. Returns False (and writes nothing) if python-docx is not installed."""
    try:
        from docx import Document
        from docx.enum.table import WD_TABLE_ALIGNMENT  # noqa: F401
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn
        from docx.shared import Pt, RGBColor
    except ImportError:
        return False
    d = Document()
    st = d.styles["Normal"]
    st.font.name, st.font.size = "Calibri", Pt(11)
    colors = {"green": "1D7A46", "amber": "A15C00", "red": "B3261E", "grey": "5B6475"}

    def shade(cell, hexfill):
        tcPr = cell._tc.get_or_add_tcPr()
        sh = OxmlElement("w:shd")
        sh.set(qn("w:val"), "clear")
        sh.set(qn("w:color"), "auto")
        sh.set(qn("w:fill"), hexfill)
        tcPr.append(sh)

    def para(text, bold=False, size=None, color=None, italic=False, style=None):
        p = d.add_paragraph(style=style)
        r = p.add_run(text)
        r.bold, r.italic = bold, italic
        if size:
            r.font.size = Pt(size)
        if color:
            r.font.color.rgb = RGBColor.from_string(color)
        return p

    for b in blocks:
        t = b["t"]
        if t == "title":
            d.add_heading(b["text"], 0)
            para(b["sub"], color="5B6475")
        elif t == "banner":
            tb = d.add_table(rows=1, cols=1)
            tb.style = "Table Grid"
            c = tb.rows[0].cells[0]
            shade(c, "F3F4F7")
            p = c.paragraphs[0]
            r = p.add_run(b["head"])
            r.bold, r.font.size = True, Pt(16)
            r.font.color.rgb = RGBColor.from_string(colors[b["color"]])
            c.add_paragraph(b["text"])
            if b.get("small"):
                q = c.add_paragraph()
                rr = q.add_run(b["small"])
                rr.font.size, rr.font.color.rgb = Pt(9), RGBColor.from_string("5B6475")
            d.add_paragraph()
        elif t == "h2":
            d.add_heading(b["text"], 1)
        elif t == "h3":
            d.add_heading(b["text"], 2)
        elif t == "p":
            para(b["text"])
        elif t in ("good", "bad", "note"):
            tb = d.add_table(rows=1, cols=1)
            tb.style = "Table Grid"
            c = tb.rows[0].cells[0]
            shade(c, {"good": "E6F4EC", "bad": "FBE9E7", "note": "F3F4F7"}[t])
            c.paragraphs[0].add_run(b["text"])
            d.add_paragraph()
        elif t in ("table", "table3"):
            head = b.get("head")
            rows = b["rows"]
            tb = d.add_table(rows=(1 if head else 0) + len(rows), cols=len(rows[0]) if rows else 2)
            tb.style = "Light Grid Accent 1" if head else "Table Grid"
            i0 = 0
            if head:
                for j, h in enumerate(head):
                    tb.rows[0].cells[j].text = h
                i0 = 1
            for i, r in enumerate(rows):
                for j, v in enumerate(r):
                    cell = tb.rows[i0 + i].cells[j]
                    cell.text = str(v)
                    if t == "table" and j == 1:
                        for run in cell.paragraphs[0].runs:
                            run.bold = True
            d.add_paragraph()
        elif t == "list":
            for i in b["items"]:
                d.add_paragraph(i, style="List Bullet")
        elif t == "action":
            tb = d.add_table(rows=1, cols=1)
            tb.style = "Table Grid"
            c = tb.rows[0].cells[0]
            shade(c, "F6F7FA")
            r = c.paragraphs[0].add_run(f"{b['n']}. {b['title']}")
            r.bold = True
            c.add_paragraph(b["why"])
            m = c.add_paragraph()
            for lab, val in (("Time: ", b["effort"]), ("   Who: ", b["who"]), ("   Result: ", b["unlock"])):
                x = m.add_run(lab)
                x.bold = True
                m.add_run(val)
            d.add_paragraph()
        elif t == "lesson":
            tb = d.add_table(rows=1, cols=1)
            tb.style = "Table Grid"
            c = tb.rows[0].cells[0]
            shade(c, "F6F7FA")
            r = c.paragraphs[0].add_run(f"Lesson {b['n']}: {b['title']}" + ("   [draft lesson, not yet reviewed]" if b.get("draft") else ""))
            r.bold = True
            c.add_paragraph(b["why"])
            for lab, val in ((b["yours_label"], b["before"]), (b["after_label"], b["after"])):
                q = c.add_paragraph()
                x = q.add_run(lab + ": ")
                x.bold = True
                q.add_run(val)
            q = c.add_paragraph()
            x = q.add_run("Habit: " + b["habit"])
            x.bold = True
            d.add_paragraph()
        elif t == "glossary":
            for a, c in b["rows"]:
                p = d.add_paragraph()
                x = p.add_run(a + ": ")
                x.bold = True
                p.add_run(c)
        elif t == "foot":
            para(b["text"], size=9, color="5B6475", italic=True)
    d.save(str(path))
    return True


def write_checkup(run_dir: Path, run: dict, *, today: str | None = None) -> dict:
    """Write checkup.html (always) and checkup.docx (when python-docx is installed). Returns what was written."""
    snap = run_dir / "skill_snapshot"
    blocks = build_checkup(run, snapshot=snap if snap.is_dir() else None, today=today)
    (run_dir / "checkup.json").write_text(json.dumps(blocks, indent=1), encoding="utf-8")
    (run_dir / "checkup.html").write_text(render_html(blocks), encoding="utf-8")
    wrote = ["checkup.html"]
    if render_docx(blocks, run_dir / "checkup.docx"):
        wrote.append("checkup.docx")
    return {"written": wrote, "docx_available": "checkup.docx" in wrote}
