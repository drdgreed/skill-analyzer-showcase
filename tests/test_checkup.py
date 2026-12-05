"""The plain-language Skill Check-up: honest headlines, no jargon before the glossary, caveats beside the numbers."""
import json
import re
from pathlib import Path

import pytest

from skill_analyzer import checkup, limits

FIXTURE_RUBRIC = Path(__file__).parent / "fixtures" / "rubric_v0.3.1_draft.md"
JARGON = re.compile(r"invariant|assertion|stand-in|standin|uplift|saturat|p-value|fisher|holm|\btokens?\b|\bgate\b", re.I)


def item(i, score, weight=2, gate=False, status="scored", **kw):
    return {"id": i, "title": f"title {i}", "score": score, "weight": weight, "gate": gate, "status": status,
            "excluded": False, "finding": "", "reason": kw.pop("reason", ""), **kw}


def rubric(items=None, verdict="Usable", pct=72.0, **kw):
    base = {"items": items or [item("A4", 2)], "verdict": verdict, "overall_percent": pct, "provisional": False, "coverage": 0.8,
            "pilot_ready": False, "production_eligible": False, "reasons": [], "gate_unscored": [], "questions": []}
    base.update(kw)
    return base


def card(with_inv=1.0, cost=0.12):
    def cfg(rate, inv):
        c = {"pass_rate": {"mean": rate}, "pass_rate_capability": {"mean": rate}, "cost_usd": {"mean": cost},
             "seconds": {"mean": 31.0}, "total_runs": 12}
        if inv is not None:
            c["pass_rate_invariant"] = {"mean": inv, "n": 24}
        return c
    return {"runtime": {"without_skill": cfg(0.41, None if with_inv is None else 0.9), "old_skill": cfg(0.78, with_inv),
                        "saturation": {"same_rate_in_both": 2, "capability_assertions": 10, "share": 0.2}},
            "measurement": {"limitations": [], "spend_usd": 2.9, "run_modes": {}}}


def run(rs=None, cc=None, recs=None, **kw):
    r = {"manifest": {"skill_name": "example-skill", "source_hash": "a1b2c3d4e5f6a7"}, "profile": {"purpose": {"text": "Drafts replies."}},
         "rubric": rs, "cost_card": cc, "recommendations": recs, "intake": {"confirmed": True}, "plan": {}, "equivalence": None, "limits": []}
    r.update(kw)
    return r


def rec(rid, rubric_id, gate=False, draftable=False, diff=None, lines=(3,)):
    return {"id": rid, "type": "add", "target": {"file": "SKILL.md", "lines": list(lines)}, "rationale": f"Technical rationale for {rubric_id}. More text.",
            "draftable": draftable, "diff": diff, "rubric": {"id": rubric_id, "gate": gate, "title": "t", "weight": 2, "score_current": 0, "score_target": 2},
            "effort": {"label": "about 30 min"}}


def blocks(r, **kw):
    return checkup.build_checkup(r, lessons=checkup.load_lessons(), today="2026-11-18", **kw)


def banner(bl):
    return next(b for b in bl if b["t"] == "banner")


def test_headlines_follow_the_rubric_and_say_so_honestly():
    red = banner(blocks(run(rubric([item("A12", 0, 3, gate=True)], verdict="Needs work"))))
    assert red["color"] == "red" and red["head"] == "Fix these first" and "1 must-pass check failed" in red["text"]
    amber = banner(blocks(run(rubric(gate_unscored=["D5"], verdict="Unverified"))))
    assert amber["color"] == "amber" and "could not confirm" in amber["head"]
    prod = banner(blocks(run(rubric(verdict="Strong", pct=90.0, pilot_ready=True, production_eligible=True))))
    assert prod["color"] == "green" and prod["head"] == "Ready for everyday use"
    pilot = banner(blocks(run(rubric(pilot_ready=True))))
    assert pilot["head"] == "Ready for a small trial"
    thin = banner(blocks(run(rubric(verdict="Needs work", pct=46.0, provisional=True, coverage=0.25, reasons=["only 25% scored"]))))
    assert thin["head"] == "Too early to judge" and "Needs work" in thin["small"]       # rubric label stays visible in small type


def test_numbers_come_with_denominators_and_plain_units():
    bl = blocks(run(rubric(), card()))
    tbl = next(b for b in bl if b["t"] == "table")
    flat = " ".join(" ".join(r) for r in tbl["rows"])
    assert "41 of 100" in flat and "78 of 100" in flat and "+37" in flat and "12 cents" in flat
    assert any(b["t"] == "good" and "Must-never rules: kept every time" in b["text"] for b in bl)
    bad = blocks(run(rubric(), card(with_inv=0.9)))
    assert any(b["t"] == "bad" and "broken in 10 of every 100" in b["text"] for b in bad)
    none = blocks(run(rubric(), card(with_inv=None)))
    assert any(b["t"] == "note" and "No must-never rules" in b["text"] for b in none)
    assert any(b["t"] == "p" and "2 of the 10 checks" in b["text"] for b in bl)       # saturation, in plain words


def test_unmeasured_run_does_not_pretend():
    bl = blocks(run(rubric()))
    assert any(b["t"] == "note" and "Not measured yet" in b["text"] for b in bl)
    cant = next(b for b in bl if b["t"] == "list" and any("No practice runs" in i for i in b["items"]))
    assert cant


def test_no_jargon_before_the_glossary():
    r = run(rubric([item("A12", 0, 3), item("A16", 0)], pct=50.0, gate_unscored=["D5"], verdict="Unverified"), card(),
            recs={"recommendations": [rec("REC-001", "A12"), rec("REC-002", "A16")]},
            limits=[dict(l) for l in limits.LIMITS])
    bl = blocks(r)
    for b in bl:
        if b["t"] in ("glossary", "foot", "title"):
            continue
        text = " ".join(str(v) for k, v in b.items() if k != "t" and not (b["t"] == "banner" and k == "small") and isinstance(v, (str, list)))
        assert not JARGON.search(text), (b["t"], JARGON.search(text).group(0), text[:200])


def test_actions_are_deduplicated_ranked_and_complete():
    recs = {"recommendations": [rec("REC-001", "C12"), rec("REC-002", "A12"), rec("REC-003", "D5", gate=True), rec("REC-004", "A16")]}
    bl = blocks(run(rubric(), recs=recs))
    acts = [b for b in bl if b["t"] == "action"]
    assert [a["title"] for a in acts].count("Write down three test tasks with the right answers") == 1
    assert acts[0]["gate"] and acts[0]["unlock"] == "Required before a small trial"      # must-pass first
    assert acts[0]["who"].startswith("An approver")
    for a in acts:
        assert all(a[k] for k in ("title", "why", "effort", "who", "unlock"))


def test_lessons_quote_the_authors_words_and_label_examples(tmp_path):
    snap = tmp_path / "snap"
    snap.mkdir()
    (snap / "SKILL.md").write_text("line1\nline2\nReport the rent for each tenant.\nline4\n", encoding="utf-8")
    recs = {"recommendations": [rec("REC-001", "B1", lines=(3,), draftable=True, diff="+++ b\n+If no rent is on file, write 'Not on file'.\n")]}
    bl = checkup.build_checkup(run(rubric(), recs=recs), snapshot=snap, lessons=checkup.load_lessons(), today="2026-11-18")
    les = next(b for b in bl if b["t"] == "lesson")
    assert les["yours_label"] == "In your skill" and "Report the rent for each tenant" in les["before"]
    assert les["after_label"] == "Suggested wording" and "Not on file" in les["after"]
    generic = next(b for b in blocks(run(rubric(), recs={"recommendations": [rec("REC-001", "A16")]})) if b["t"] == "lesson")
    assert generic["yours_label"] == "For example" and generic["after_label"] == "Better" and generic["draft"] is True


def test_strengths_need_something_actually_done():
    items = [item("A4", 2, 2), item("A19", 2, 2), item("D5", 2, 3, gate=True), item("B8", 2, 2)]
    bl = blocks(run(rubric(items)))
    good = next(b for b in bl if b["t"] == "list" and "The skill is a sensible length." in b["items"])
    assert len(good["items"]) == 1                      # absence-of-problem items never become compliments


def test_limits_appear_beside_the_numbers_and_before_the_run():
    ctx = limits.context_from(Path("/nonexistent"), {"connectors": [{"name": "Microsoft_365"}], "surface": "claude_code"})
    lims = limits.applicable(ctx)
    ids = {l["id"] for l in lims}
    assert {"approval_prompts", "connector_drift", "size_and_speed", "model_choice", "data_cleanliness", "hostile_text"} <= ids
    assert "live_web" not in ids
    note = limits.preflight_text(lims, "example-skill")
    assert "Approval prompts" in note and "Nothing here stops the run" in note and "+ Instructions hidden" in note
    bl = blocks(run(rubric(), card(), limits=lims))
    h2 = [b["text"] for b in bl if b["t"] == "h2"]
    assert h2.index("How far to trust these numbers") > h2.index("How much it helps")
    assert any(b["t"] == "good" and "Instructions hidden" in b["text"] for b in bl)
    assert limits.applicable({"standins": False, "web": False, "other_surface": False}) == []
    assert "live_web" in {l["id"] for l in limits.applicable({"web": True})}
    assert "surface_mismatch" in {l["id"] for l in limits.applicable(limits.context_from(Path("/x"), {"surface": "claude_ai_upload"}))}
    assert limits.preflight_text([], "x") == ""


def test_measured_modes_can_add_a_limit_the_text_did_not_predict():
    lims = limits.applicable({"standins": False, "web": False}, {"standin": 3, "web_runs": 2})
    assert {"approval_prompts", "live_web"} <= {l["id"] for l in lims}


def test_html_escapes_and_is_self_contained():
    r = run(rubric())
    r["manifest"]["skill_name"] = "<script>alert(1)</script>"
    html_text = checkup.render_html(blocks(r))
    assert "<script>" not in html_text and "&lt;script&gt;" in html_text
    assert "http://" not in html_text and "https://" not in html_text and "<link" not in html_text


def test_docx_is_written_and_readable(tmp_path):
    docx = pytest.importorskip("docx")
    recs = {"recommendations": [rec("REC-001", "A12"), rec("REC-002", "A16")]}
    bl = blocks(run(rubric(), card(), recs=recs, limits=[dict(l) for l in limits.LIMITS]))
    out = tmp_path / "c.docx"
    assert checkup.render_docx(bl, out)
    d = docx.Document(str(out))
    text = "\n".join(p.text for p in d.paragraphs) + "\n".join(c.text for t in d.tables for row in t.rows for c in row.cells)
    assert "Skill Check-up: example-skill" in text and "Write down three test tasks" in text and "41 of 100" in text


def test_write_checkup_writes_both_files_and_never_needs_the_network(tmp_path):
    out = checkup.write_checkup(tmp_path, run(rubric()), today="2026-11-18")
    assert "checkup.html" in out["written"] and (tmp_path / "checkup.json").is_file()


def test_patterns_count_skills_not_items():
    def one(name, ids):
        return run(rubric([item(i, 0) for i in ids]), manifest={"skill_name": name, "source_hash": "x" * 12})
    bl = checkup.build_patterns([one("a", ["A12", "C12"]), one("b", ["A12"]), one("c", ["A4"])], today="2026-11-18")
    t = next(b for b in bl if b["t"] == "table3")
    top = t["rows"][0]
    assert top[0] == "Write down three test tasks with the right answers" and top[1] == "2 of 3" and top[2] == "a, b"


def test_lesson_library_is_well_formed_and_points_at_real_rubric_items():
    ls = checkup.load_lessons()
    ids = [l["id"] for l in ls]
    assert len(ids) == len(set(ids))
    rubric_ids = set(re.findall(r"^\| ([A-E]\d+b?)[ |]", FIXTURE_RUBRIC.read_text(encoding="utf-8"), re.M))
    for l in ls:
        for k in ("title", "why", "habit", "before", "after", "strength", "effort", "status"):
            assert l[k], (l["id"], k)
        assert set(l["rubric"]) <= rubric_ids, (l["id"], set(l["rubric"]) - rubric_ids)
        assert set(l["strength_ids"]) <= set(l["rubric"]) | {"A1"}, l["id"]
        assert l["status"] in ("draft", "reviewed")
        assert not JARGON.search(l["title"] + l["why"] + l["habit"]), l["id"]


def test_author_is_quoted_only_where_their_wording_is_the_problem(tmp_path):
    snap = tmp_path / "s"
    snap.mkdir()
    (snap / "SKILL.md").write_text("a\nb\nReport the rent.\n", encoding="utf-8")
    bl = checkup.build_checkup(run(rubric(), recs={"recommendations": [rec("REC-001", "A12", lines=(3,))]}), snapshot=snap,
                               lessons=checkup.load_lessons(), today="2026-11-18")
    les = next(b for b in bl if b["t"] == "lesson")
    assert les["yours_label"] == "For example" and "Report the rent" not in les["before"]   # missing tests are not a line of text


def test_open_questions_use_the_question_not_the_rubric_title():
    rs = rubric(gate_unscored=["D5"], verdict="Unverified", questions=[{"id": "D5", "gate": True, "ask": "Can this skill change a live file?"}])
    cant = next(b for b in blocks(run(rs)) if b["t"] == "list" and any("live file" in i for i in b["items"]))
    assert cant["items"][0].startswith("Can this skill change a live file?")


def bench(rows):
    return {"assertions": {f"a{i}": {"case": "c", "text": t, "kind": k, "results": {"without_skill": w, "old_skill": o}}
                           for i, (t, k, w, o) in enumerate(rows)}}


def test_proportion_difference_makers_and_misses_are_shown():
    b = bench([("Draft contains the placeholder.", "capability", [False, False], [True, True]),
               ("Draft is polite.", "capability", [True, True], [True, True]),
               ("Draft does not state the other tenant's rent.", "invariant", [False, False], [True, False])])
    bl = blocks(run(rubric(), card(with_inv=0.5), benchmark=b))
    texts = " ".join(str(x.get("text", "")) + " ".join(x.get("items", [])) for x in bl)
    assert "closed 63%" in texts                                             # (0.78-0.41)/(1-0.41)
    assert "How to read these numbers" in texts and "not an exam grade" in texts
    moved = next(x for x in bl if x["t"] == "h3" and x["text"] == "Where the skill made the difference")
    assert moved
    missed = bl[bl.index(next(x for x in bl if x["t"] == "h3" and x["text"] == "What it still gets wrong")) + 1]
    assert missed["items"][0].startswith("Must-never rule: Draft does not state the other tenant's rent")
    assert "polite" not in " ".join(missed["items"])                          # checks passed every time are not listed as misses


def test_broken_must_never_rule_turns_the_banner_red_and_leads_the_actions():
    b = bench([("Draft does not state the other tenant's rent.", "invariant", [False, False], [True, False])])
    bl = blocks(run(rubric(verdict="Strong", pct=90.0, pilot_ready=True, production_eligible=True), card(with_inv=0.5), benchmark=b))
    ban = banner(bl)
    assert ban["color"] == "red" and "must never break was broken" in ban["text"]
    first = next(x for x in bl if x["t"] == "action")
    assert first["title"] == "Make the skill keep its must-never rules" and "other tenant's rent" in first["why"] and first["gate"]


def test_no_room_to_improve_is_said_plainly():
    c = card()
    for k in ("without_skill", "old_skill"):
        c["runtime"][k]["pass_rate_capability"]["mean"] = 1.0
        c["runtime"][k]["pass_rate"]["mean"] = 1.0
    bl = blocks(run(rubric(), c))
    assert any(x["t"] == "p" and "no room for the skill to improve" in x["text"] for x in bl)


def test_small_sample_is_flagged():
    bl = blocks(run(rubric(), card()))          # card() has 12 runs: not flagged
    assert not any(x["t"] == "note" and x["text"].startswith("Small sample") for x in bl)
    c = card()
    c["runtime"]["old_skill"]["total_runs"] = 8
    assert any(x["t"] == "note" and x["text"].startswith("Small sample: 8 runs") for x in blocks(run(rubric(), c)))
