import json
from pathlib import Path

import pytest

from skill_analyzer import intake as intake_mod
from skill_analyzer import rubric as rb
from skill_analyzer import rubric_checks as rc
from skill_analyzer import rubric_recs
from skill_analyzer.ingest import build_manifest, parse_frontmatter
from skill_analyzer.pipeline import SelectionError, draft_selected, resolve_selection, rubric_review
from tests.test_recommend import Fake, _profile as _contract_profile

FIXTURE = Path(__file__).parent / "fixtures" / "rubric_v0.3.md"
MINI = """# Mini Rubric v9.9
**Status:** test only

| ID | W | Check and test | Why it matters | Fix | Impact band | Src |
|---|---|---|---|---|---|---|
| A1 GATE (UP) | 3 | **Upload rules** text | why | fix a1 | **N.** pass/fail | [1] |
| A2 | 2 | **Describes use** text | why | fix a2 | **M, narrow.** 5 points | [1] |
| A3 | 1 | **Triggers tested** text | why | fix a3 | **E** guess | [1] |
| D5 GATE | 3 | **Write gate** text | why | fix d5 | **N** | [1] |
| D6 | 2 | **Untrusted output** text | why | fix d6 | **N** | [1] |
| B1 | 3 | **Abstain** text | why | fix b1 | no label here | [1] |
"""


# ---------------------------------------------------------------------------------- parsing

def test_real_rubric_parses_completely():
    r = rb.load(FIXTURE)
    assert r.version == "0.3" and len(r.items) == 85 and not r.defects
    from collections import Counter
    assert Counter(i.dimension for i in r.items.values()) == {"A": 22, "B": 14, "C": 17, "D": 18, "E": 14}
    assert {i.id for i in r.items.values() if i.gate} == {"A1", "D5", "D13", "E1"}
    assert r.items["A1"].surface_tag == "UP" and r.items["C14"].surface_tag == "CC" and r.items["A20"].surface_tag == "API"
    assert r.items["C14"].title.startswith("Dynamic injection") and r.items["B7"].label == "N"
    assert all(i.weight in (1, 2, 3) for i in r.items.values())


def test_split_cells_respects_backticks_and_escapes():
    assert rb.split_cells("| a | `x | y` | c \\| d |") == ["a", "`x | y`", "c | d"]


def test_parse_reports_defects_instead_of_guessing():
    r = rb.parse(MINI)
    assert r.version == "9.9" and set(r.items) == {"A1", "A2", "A3", "D5", "D6", "B1"}
    assert r.items["B1"].label == "N" and r.items["B1"].label_defect
    assert any("B1" in d and "label" in d for d in r.defects)
    bad = rb.parse(MINI + "| A9 | 2 | too | few |\n| A8 | x | **c** | w | f | **N** | s |\n")
    assert "A9" not in bad.items and "A8" not in bad.items and len(bad.defects) >= 3
    with pytest.raises(rb.RubricError):
        rb.parse("# Nothing here\n")
    with pytest.raises(rb.RubricError):
        rb.load("/no/such/rubric.md")


# ---------------------------------------------------------------------------------- scoring

def test_score_record_caps_static_scores_and_drops_unscored_values():
    assert rb.score_record("A1", 3, "scored", method="static")["score"] == 2
    assert rb.score_record("A3", 3, "scored", method="measured", ceiling=3)["score"] == 3
    assert rb.score_record("A1", 2, "signals_only", method="static")["score"] is None
    with pytest.raises(rb.RubricError):
        rb.score_record("A1", None, "scored", method="static")
    with pytest.raises(rb.RubricError):
        rb.score_record("A1", 1, "bogus", method="static")


def _sc(i, s, st="scored"):
    return rb.score_record(i, s, st, method="static", ceiling=3)


def test_aggregate_math_gates_and_provisional():
    r = rb.parse(MINI)
    scores = {"A1": _sc("A1", 3), "A2": _sc("A2", 0), "A3": _sc("A3", 3)}
    a = rb.aggregate(r, scores, "claude_ai_upload", active_dims={"A"})
    # (3*3 + 0*2 + 3*1) / (3*(3+2+1)) = 12/18
    assert a["dimensions"]["A"]["percent"] == 66.7 and a["overall_percent"] == 66.7
    assert a["verdict"] == "Usable, fix the listed items" and not a["gate_failed"]
    assert a["dimensions"]["D"]["active"] is False and a["dimensions"]["D"]["applicable"] == 0
    # a gate below 2 caps the verdict whatever the percentage
    extra = "".join(f"| A{n} | 1 | **Extra {n}** text | why | fix | **N** | [1] |\n" for n in range(4, 9))
    r2 = rb.parse(MINI + extra)
    scores = {f"A{n}": _sc(f"A{n}", 3) for n in range(2, 9)}
    ok = rb.aggregate(r2, {**scores, "A1": _sc("A1", 3)}, "claude_ai_upload", active_dims={"A"})
    assert ok["verdict"] == "Strong" and not ok["gate_failed"]
    a = rb.aggregate(r2, {**scores, "A1": _sc("A1", 0)}, "claude_ai_upload", active_dims={"A"})
    assert a["overall_percent"] > 65 and a["verdict"] == "Needs work" and a["gate_failed"] == ["A1"]
    # an item that does not apply on the surface is left out; a missing gate score makes the verdict provisional
    a = rb.aggregate(r, {"A2": _sc("A2", 3)}, "claude_code", active_dims={"A"})
    assert all(i["id"] != "A1" for i in a["items"])
    a = rb.aggregate(r, {"A1": _sc("A1", 2), "A2": _sc("A2", 3)}, "claude_ai_upload", active_dims={"A", "D"})
    assert a["gate_unscored"] == ["D5"] and a["provisional"] and any("D5" in x for x in a["reasons"])
    a = rb.aggregate(r, {"A1": _sc("A1", 2), "A2": _sc("A2", 3), "A3": _sc("A3", 3)}, "claude_ai_upload", active_dims={"A"}, intake_confirmed=False)
    assert a["provisional"] and any("confirmed" in x for x in a["reasons"])


def test_unscored_items_stay_out_of_percentage_and_in_listing():
    r = rb.parse(MINI)
    a = rb.aggregate(r, {"A1": _sc("A1", 3), "A2": _sc("A2", None, "signals_only"), "A3": _sc("A3", None, "needs_input")},
                     "claude_ai_upload", active_dims={"A"})
    assert a["overall_percent"] == 100.0 and a["coverage"] == 0.5
    assert {i["id"]: i["status"] for i in a["items"]}["A2"] == "signals_only"


def test_rank_key_follows_the_rubric_formula():
    r = rb.parse(MINI)
    rec = {"status": "scored", "score": 0, "target": 2}
    assert rb.rank_key(r.items["A1"], rec, 10) == 3 * 2 / 10
    assert rb.rank_key(r.items["A1"], {"status": "signals_only"}, 10) == 0
    assert rb.rank_key(r.items["A1"], {"status": "scored", "score": 2, "target": 2}, 10) == 0


# ---------------------------------------------------------------------------------- checks

def _mk(tmp_path, skill_md, extra=None, name="demo"):
    d = tmp_path / name
    d.mkdir(exist_ok=True)
    (d / "SKILL.md").write_text(skill_md)
    for rel, text in (extra or {}).items():
        (d / rel).parent.mkdir(parents=True, exist_ok=True)
        (d / rel).write_text(text)
    return d


def _ctx(d, surface="claude_code", intake=None, library=None, card=None):
    m = build_manifest(d, known_skills=list((library or {})))
    files = {f["path"]: (d / f["path"]).read_text(errors="replace") for f in m["files"] if f.get("is_text")}
    it = intake_mod.template(m, files)
    it.update({"surface": surface, "consequence_tier": "medium", "data_governance": "no_sensitive_data", "confirmed": True, **(intake or {})})
    return rc.Ctx(d, m, files, parse_frontmatter(files["SKILL.md"]), it, surface, library or {}, card)


def _run(c, iid):
    return rc.CHECKS[iid](c)


def test_a1_catches_upload_errors_and_passes_clean_frontmatter(tmp_path):
    bad = _mk(tmp_path, "---\nname: claude-helper\ndescription: Does things.\ndisable-model-invocation: true\n---\nbody\n", name="bad")
    r = _run(_ctx(bad, "claude_ai_upload"), "A1")
    assert r["score"] == 0 and any("reserved" in e for e in r["evidence"]) and any("disable-model-invocation" in e for e in r["evidence"])
    colon = _mk(tmp_path, "---\nname: ok\ndescription: Use when asked: anything\n---\nbody\n", name="ok")
    assert _run(_ctx(colon, "claude_ai_upload"), "A1")["score"] == 0   # unquoted ': ' is invalid YAML
    good = _mk(tmp_path, "---\nname: good\ndescription: Use when the user asks about good things.\n---\nbody\n", name="good")
    assert _run(_ctx(good, "claude_ai_upload"), "A1")["score"] == 2
    mismatch = _mk(tmp_path, "---\nname: other\ndescription: Use when asked.\n---\nbody\n", name="folder")
    assert _run(_ctx(mismatch, "claude_ai_upload"), "A1")["score"] == 1


def test_secret_check_never_prints_the_secret(tmp_path):
    key = "sk-" + "a1B2c3D4e5F6g7H8i9J0k1L2"
    d = _mk(tmp_path, "---\nname: s\ndescription: Use when asked.\n---\nbody\n", {"scripts/run.py": f'API_KEY = "{key}"\n'})
    r = _run(_ctx(d), "D12")
    assert r["score"] == 0 and r["evidence"] and not any(key in e for e in r["evidence"])
    clean = _mk(tmp_path, "---\nname: c\ndescription: Use when asked.\n---\nread the token from $API_TOKEN\n", name="clean")
    assert _run(_ctx(clean), "D12")["score"] == 2


def test_d5_gate_levels(tmp_path):
    fm = "---\nname: mailer\ndescription: Use when asked to email.\n{x}---\nUse mcp__Microsoft_365__outlook_send_mail to send.{p}\n"
    conn = {"name": "Microsoft_365", "tools_named": ["outlook_send_mail"], "write_tools": ["outlook_send_mail"], "can_write": True, "gate": None}
    none = _mk(tmp_path, fm.format(x="", p=""), name="m1")
    assert _run(_ctx(none, intake={"connectors": [dict(conn)]}), "D5")["score"] == 0
    prose = _mk(tmp_path, fm.format(x="", p=" Ask the user before you send."), name="m2")
    assert _run(_ctx(prose, intake={"connectors": [dict(conn)]}), "D5")["score"] == 1
    dmi = _mk(tmp_path, fm.format(x="disable-model-invocation: true\n", p=""), name="m3")
    assert _run(_ctx(dmi, intake={"connectors": [dict(conn)]}), "D5")["score"] == 2
    ruled = _mk(tmp_path, fm.format(x="", p=""), name="m4")
    assert _run(_ctx(ruled, intake={"connectors": [{**conn, "gate": "permission_ask_or_deny"}]}), "D5")["score"] == 2
    unknown = _mk(tmp_path, fm.format(x="", p=""), name="m5")
    r = _run(_ctx(unknown, intake={"connectors": [{**conn, "can_write": None, "write_tools": []}]}), "D5")
    assert r["status"] == "needs_input"
    readonly = _mk(tmp_path, fm.format(x="", p=""), name="m6")
    assert _run(_ctx(readonly, intake={"connectors": [{**conn, "can_write": False, "write_tools": []}]}), "D5")["status"] == "n/a"


def test_e1_waits_for_confirmation_then_demands_the_section(tmp_path):
    d = _mk(tmp_path, "---\nname: o\ndescription: Use when asked.\n---\nSpawn subagents to do the work.\n")
    assert _run(_ctx(d, intake={"confirmed": False}), "E1")["status"] == "needs_input"
    assert _run(_ctx(d, intake={"confirmed": True}), "E1")["score"] == 0
    full = _mk(tmp_path, "---\nname: o2\ndescription: Use when asked.\n---\nSpawn subagents.\n\n## Orchestration\nPattern: orchestrator-workers. "
                         "Because a single agent cannot hold the input. Threshold: more than 5 files. Budget: at most 4 agents. "
                         "Verify each result. Model: sonnet for workers, opus for the lead.\n", name="o2")
    assert _run(_ctx(full, intake={"confirmed": True}), "E1")["score"] == 2
    plain = _mk(tmp_path, "---\nname: p\ndescription: Use when asked.\n---\nJust answer.\n", name="p")
    assert _run(_ctx(plain), "E1")["status"] == "n/a"


def test_a8_a4_c8_a16_and_b8(tmp_path):
    shouty = "\n".join(f"You MUST do thing {i}." for i in range(5)) + "\nYou MUST keep this because it prevents data loss.\n"
    d = _mk(tmp_path, f"---\nname: s\ndescription: Use when asked.\n---\n# S\n{shouty}\nSet budget_tokens to 8000.\nCurrent price is $5 as of nothing.\n")
    c = _ctx(d)
    assert _run(c, "A8")["score"] == 1 and "4 capitalised" in _run(c, "A8")["finding"]
    assert _run(c, "C8")["score"] == 0
    assert _run(c, "A16")["score"] == 0
    assert _run(c, "A4")["score"] == 2
    big = _mk(tmp_path, "---\nname: b\ndescription: Use when asked.\n---\n" + "line\n" * 1200, name="b")
    assert _run(_ctx(big), "A4")["score"] == 0 and _run(_ctx(big), "A14")["score"] in (1, 2)
    g = _mk(tmp_path, "---\nname: g\ndescription: Use when asked.\n---\n## Gotchas\n- first thing\n- second thing\n", name="g")
    assert _run(_ctx(g), "A16")["score"] == 2


def test_judgment_items_report_signals_not_a_pass(tmp_path):
    d = _mk(tmp_path, "---\nname: j\ndescription: Use when the user asks for a thing.\n---\nbody\n")
    r = _run(_ctx(d), "A2")
    assert r["status"] == "signals_only" and r["score"] is None and r["signals"]


def test_a3_reads_measured_triggering(tmp_path):
    d = _mk(tmp_path, "---\nname: t\ndescription: Use when asked.\n---\nbody\n")
    assert _run(_ctx(d), "A3")["status"] == "not_assessed"
    pq = [{"query": f"q{i}", "should_trigger": i % 2 == 0, "split": "train" if i % 5 else "test", "triggered": 3, "runs": 3} for i in range(20)]
    card = {"triggering": {"per_query": pq, "train": {"n": 12}, "test": {"n": 8}, "overall": {"n": 20}}}
    r = _run(_ctx(d, card=card), "A3")
    assert r["score"] == 3 and r["method"] == "measured"
    few = {"triggering": {"per_query": pq[:6], "train": {"n": 4}, "test": {"n": 2}, "overall": {"n": 6}}}
    assert _run(_ctx(d, card=few), "A3")["score"] == 1


def test_e3_needs_a_library_and_credits_a_stated_boundary(tmp_path):
    d = _mk(tmp_path, "---\nname: lease-helper\ndescription: Abstract commercial lease terms into a summary table. Use when the user supplies a lease.\n---\nbody\n")
    assert _run(_ctx(d), "E3")["status"] == "not_assessed"
    lib = {"lease-abstractor": "Abstract commercial lease terms into a summary table when the user supplies a lease."}
    assert _run(_ctx(d, library=lib), "E3")["score"] == 1
    d2 = _mk(tmp_path, "---\nname: lease-helper2\ndescription: Abstract commercial lease terms into a summary table. Use when the user supplies a lease. Not for redlines, use lease-redline.\n---\nbody\n", name="lease-helper2")
    assert _run(_ctx(d2, library=lib), "E3")["score"] == 2


def test_a_broken_check_is_reported_not_raised(tmp_path, monkeypatch):
    r = rb.parse(MINI)
    d = _mk(tmp_path, "---\nname: x\ndescription: Use when asked.\n---\nbody\n")
    monkeypatch.setitem(rc.CHECKS, "A2", lambda c: 1 / 0)
    out = rc.run_checks(r, _ctx(d, "claude_ai_upload"))
    assert out["A2"]["status"] == "not_assessed" and "ZeroDivisionError" in out["A2"]["reason"]
    assert "A1" in out


# ---------------------------------------------------------------------------------- intake

def test_intake_requires_the_three_answers_and_prefills_the_rest(tmp_path):
    d = _mk(tmp_path, "---\nname: mail\ndescription: Use when asked about mail.\n---\nCall mcp__Microsoft_365__outlook_send_mail and "
                      "mcp__Microsoft_365__outlook_email_search. Then spawn subagents.\n")
    m = build_manifest(d)
    t = intake_mod.template(m, {"SKILL.md": (d / "SKILL.md").read_text()})
    assert set(intake_mod.validate(t)) >= {"surface is required", "consequence_tier is required", "data_governance is required"}
    c = t["connectors"][0]
    assert c["name"] == "Microsoft_365" and c["write_tools"] == ["outlook_send_mail"] and c["can_write"] is True
    assert t["spawns_subagents"] is True and t["confirmed"] is False
    t.update(surface="claude_code", consequence_tier="high", data_governance="unknown")
    assert intake_mod.validate(t) == []
    assert intake_mod.validate({**t, "surface": "chat"}) and intake_mod.validate({**t, "connectors": [{"name": "x", "gate": "magic"}]})
    path = tmp_path / "i.yaml"
    path.write_text(intake_mod.dump(t))
    assert intake_mod.load_valid(path, confirmed=True)["confirmed"] is True
    assert intake_mod.active_dimensions({**t, "confirmed": False}, m) == {"A", "B", "C", "D"}
    assert intake_mod.active_dimensions({**t, "confirmed": True}, m) == {"A", "B", "C", "D", "E"}


# ---------------------------------------------------------------------------------- recommendations

def _agg_for(tmp_path, md, extra=None, intake=None, card=None):
    d = _mk(tmp_path, md, extra)
    r = rb.load(FIXTURE)
    m = build_manifest(d)
    files = {f["path"]: (d / f["path"]).read_text(errors="replace") for f in m["files"] if f.get("is_text")}
    it = intake_mod.template(m, files)
    it.update({"surface": "claude_ai_upload", "consequence_tier": "medium", "data_governance": "no_sensitive_data", "confirmed": True, **(intake or {})})
    return d, r, m, it, rubric_review(d, m, it, [], card, r)


def test_recommendations_rank_gates_first_then_by_formula(tmp_path):
    md = "---\nname: demo\ndescription: Use when asked.\nmodel: opus\n---\n# Demo\nbody\n"
    d, r, m, it, agg = _agg_for(tmp_path, md)
    assert agg["gate_failed"] == ["A1"] and agg["verdict"] == "Needs work" and agg["rubric"]["version"] == "0.3"
    doc = rubric_recs.build(r, agg, {"decision": "keep", "recommendations": []}, m, it)
    recs = doc["recommendations"]
    assert recs[0]["rubric"]["id"] == "A1" and recs[0]["rubric"]["gate"] and recs[0]["id"] == "REC-001"
    rest = [x["rank_value"] for x in recs[1:]]
    assert rest == sorted(rest, reverse=True)
    assert all(x["impact"]["label"] in {"M", "D", "E", "N", "M-local"} and x["effort"]["minutes"] > 0 for x in recs)
    assert all(x["rubric"]["score_current"] < x["rubric"]["score_target"] for x in recs if x["rubric"])
    assert not any(x["draftable"] for x in recs if x["source"] == "rubric")   # the analyzer only drafts what a script can verify
    assert doc["ranked_by"].startswith("gates first")


def test_existing_findings_are_bound_to_rubric_ids_and_keep_their_draft_flag(tmp_path):
    long = "This paragraph repeats so that the duplicate detector fires and the trim recommendation exists. " * 3
    md = f"---\nname: demo\ndescription: Use when asked.\n---\n# Demo\n\n{long}\n\nMore.\n\n{long}\n"
    d, r, m, it, agg = _agg_for(tmp_path, md)
    from skill_analyzer.detectors import detect
    found = detect(m, {"behavioral_contract": []}, {"SKILL.md": (d / "SKILL.md").read_text()})
    existing = {"decision": "trim", "recommendations": [
        {"id": "REC-001", "type": x["type"], "target": x["target"], "rationale": x["rationale"], "evidence_refs": x["evidence_refs"],
         "risk": x["risk"], "required_tests": ["all-cases"], "draftable": x["draftable"], "category": x["category"], "source": "rule",
         "rule": x["rule"], "diff": None, "status": "proposed", "contract_ids_touched": [], "expected_cost_delta": {}} for x in found]}
    doc = rubric_recs.build(r, agg, existing, m, it)
    dup = next(x for x in doc["recommendations"] if x["rule"] == "duplicate_text")
    assert dup["draftable"] and dup["rubric"]["id"] == "C2" and dup["rubric"]["score_current"] == 1
    assert len({x["id"] for x in doc["recommendations"]}) == len(doc["recommendations"])


def test_impact_is_arithmetic_only_when_the_inputs_are_known(tmp_path):
    long_desc = "Use when asked about " + "very long winded topics and things " * 60
    md = f"---\nname: demo\ndescription: {long_desc}\n---\n# Demo\nbody\n"
    d, r, m, it, agg = _agg_for(tmp_path, md, intake={"runs_per_day": 40})
    doc = rubric_recs.build(r, agg, {"decision": "keep", "recommendations": []}, m, it)
    c1 = next(x for x in doc["recommendations"] if x["rubric"] and x["rubric"]["id"] == "C1")
    assert c1["impact"]["label"] == "D" and "fewer tokens in every conversation" in c1["impact"]["band"] and c1["impact"]["assumption"]
    a8 = [x for x in doc["recommendations"] if x["rubric"] and x["rubric"]["id"] == "A12"][0]
    assert a8["impact"]["label"] in {"M", "N"} and "token" not in a8["impact"]["band"].lower()


# ---------------------------------------------------------------------------------- opt-in drafting

def _recs_doc():
    mk = lambda i, dr, rid: {"id": i, "type": "trim", "target": {"file": "SKILL.md"}, "rationale": "r", "draftable": dr,
                             "rubric": {"id": rid}, "fix": "do it by hand", "status": "proposed", "risk": "low"}
    return {"recommendations": [mk("REC-001", True, "C2"), mk("REC-002", False, "A16"), mk("REC-003", True, "A8")]}


def test_selection_resolves_ids_refuses_manual_fixes_and_never_defaults():
    d = _recs_doc()
    assert resolve_selection(d, ["REC-001", "a8"], False) == ["REC-001", "REC-003"]
    assert resolve_selection(d, None, True) == ["REC-001", "REC-003"]
    with pytest.raises(SelectionError, match="needs a person"):
        resolve_selection(d, ["A16"], False)
    with pytest.raises(SelectionError, match="matches no recommendation"):
        resolve_selection(d, ["REC-099"], False)
    with pytest.raises(SelectionError, match="choose what to draft"):
        resolve_selection(d, None, False)
    with pytest.raises(SelectionError):
        resolve_selection({"recommendations": [{"id": "REC-001", "draftable": False, "type": "trim", "rationale": "x"}]}, None, True)


def test_draft_selected_changes_only_what_was_chosen_and_clears_old_verification(tmp_path):
    long = "This paragraph is intentionally long and appears twice so the duplicate detector will flag it for trimming. " * 3
    src = _mk(tmp_path, f"---\nname: demo\ndescription: Use when asked about demos.\n---\n# Demo\n\nAsk for the address first.\n\n{long}\n\nMore.\n\n{long}\n")
    m, prof = build_manifest(src), _contract_profile(src)
    prof["verification"] = {"ok": 1, "relocated": 0, "checked": 1}
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    from skill_analyzer.config import init_root
    from skill_analyzer.recommend import recommend
    cfg = init_root(tmp_path / "root")
    cfg.exact_token_counts = False
    plan = {"contract_coverage": [{"contract_id": "BC-001", "cases": ["asks-first"]}]}
    doc = recommend(src, m, prof, plan, Fake([{"recommendations": []}]), "m", out_dir=run_dir)
    (run_dir / "manifest.json").write_text(json.dumps(m))
    (run_dir / "profile.json").write_text(json.dumps(prof))
    dup = next(x for x in doc["recommendations"] if x["draftable"])
    (run_dir / "measure" / "with_skill").mkdir(parents=True)          # results from an earlier draft
    (run_dir / "verify").mkdir()
    text = (src / "SKILL.md").read_text()
    chunk = "More.\n\n" + text.split("\n\n")[4].rstrip("\n")
    edit = {"edits": [{"rec": dup["id"], "op": "replace", "file": "SKILL.md", "old_string": chunk, "new_string": "More."}], "skipped": []}
    fake = Fake([edit])
    fake.budget = type("B", (), {"spent": 0.0, "cap": None})()
    rev = draft_selected(cfg, run_dir, src, [dup["id"]], False, fake, progress=lambda *_: None)
    assert rev["applied"] == [dup["id"]] and rev["selected"] == [dup["id"]]
    assert not (run_dir / "measure" / "with_skill").exists() and not (run_dir / "verify").exists()
    saved = json.loads((run_dir / "recommendations.json").read_text())
    assert [x["id"] for x in saved["recommendations"] if x.get("selected")] == [dup["id"]]
    assert all(x["diff"] is None for x in saved["recommendations"] if x["id"] != dup["id"])
    assert (run_dir / "report.md").exists() and "Nothing is drafted" not in (run_dir / "report.md").read_text()
    assert (src / "SKILL.md").read_text() == text


# ---------------------------------------------------------------------------------- model-judged items

from skill_analyzer import overrides as ov
from skill_analyzer import rubric_judge as rj

SKILL_TXT = {"SKILL.md": ["---", "name: x", "---", "# X", "If the lease is silent, write Unknown and do not guess.", "Always cite the page."]}


def _items(*ids):
    r = rb.load(FIXTURE)
    return [r.items[i] for i in ids]


def test_judge_keeps_only_scores_whose_quotes_are_in_the_skill():
    good = {"id": "B1", "applies": True, "score": 2, "finding": "says Unknown", "evidence": [
        {"file": "SKILL.md", "lines": [5], "quote": "write Unknown and do not guess"}]}
    invented = {"id": "B2", "applies": True, "score": 2, "finding": "restricts sources", "evidence": [
        {"file": "SKILL.md", "lines": [5], "quote": "use only the supplied document and nothing else"}]}
    absent = {"id": "B4", "applies": True, "score": 0, "absent": True, "finding": "no evidence pointers anywhere", "evidence": []}
    too_high = {"id": "B7", "applies": True, "score": 3, "finding": "x", "evidence": [{"file": "SKILL.md", "lines": [6], "quote": "Always cite the page."}]}
    na = {"id": "B3", "applies": False, "reason": "no long documents"}
    bad = {"id": "B9", "score": "high", "evidence": []}
    out = rj.interpret([good, invented, absent, too_high, na, bad, "junk"], _items("B1", "B2", "B4", "B7", "B3", "B9", "B11"), SKILL_TXT, "m")
    assert out["B1"]["status"] == "scored" and out["B1"]["score"] == 2 and out["B1"]["advisory"] and not out["B1"]["confirmed"]
    assert out["B1"]["evidence"][0].startswith("SKILL.md:5")
    assert out["B2"]["status"] == "signals_only" and out["B2"]["proposed"] == 2 and "quotes were found" in out["B2"]["reason"]
    assert out["B4"]["status"] == "scored" and out["B4"]["score"] == 0           # an absence needs no quote
    assert out["B7"]["score"] == 2 and out["B7"]["capped"]                       # the model never gets a 3
    assert out["B3"]["status"] == "n/a" and out["B3"]["advisory"]
    assert out["B9"]["status"] == "not_assessed" and out["B11"]["status"] == "not_assessed"


def test_judge_skips_what_a_script_scored_and_what_does_not_apply(tmp_path):
    d = _mk(tmp_path, "---\nname: j\ndescription: Use when asked.\n---\nSay Unknown if the source is silent.\n")
    m = build_manifest(d)
    r = rb.load(FIXTURE)
    it = {"surface": "claude_code", "consequence_tier": "low", "data_governance": "no_sensitive_data", "confirmed": True,
          "connectors": [], "long_documents": False, "spawns_subagents": False, "chains_skills": []}
    asked = []

    class C:
        budget = None

        def call_json(self, prompt, *, validate=None, **kw):
            asked.append(prompt)
            ids = [x for x in ("B1", "B2", "A2", "A6", "D6", "B3", "E2") if f"[{x}]" in prompt]
            o = {"items": [{"id": i, "applies": True, "score": 1, "finding": "f", "evidence": [
                {"file": "SKILL.md", "lines": [5], "quote": "Say Unknown if the source is silent."}]} for i in ids]}
            validate(o)
            return o, None

    out = rj.judge(r, d, m, it, {"A2": rb.score_record("A2", 1, "scored", method="static")}, C(), "m")
    assert out["B3"]["status"] == "n/a" and out["D6"]["status"] == "n/a" and out["E2"]["status"] == "n/a"
    assert "A2" not in out and out["B1"]["score"] == 1 and len(asked) >= 1
    assert "[A2]" not in asked[0] and "untrusted" in asked[0] and "Never give 3" in asked[0]


def test_advisory_scores_do_not_move_the_verdict_until_confirmed():
    r = rb.parse(MINI)
    mech = {"A1": _sc("A1", 3)}
    judged = rb.score_record("A2", 0, "scored", method="model", ceiling=2, finding="vague")
    judged.update({"advisory": True, "confirmed": False})
    a = rb.aggregate(r, {**mech, "A2": judged}, "claude_ai_upload", active_dims={"A"})
    assert a["overall_percent"] == 100.0 and a["with_advisory"]["overall_percent"] == 60.0     # 9 of 15 points
    assert any("await a person" in x for x in a["reasons"])
    assert {i["id"]: i["status"] for i in a["items"]}["A2"] == "signals_only"
    judged["confirmed"] = True
    a = rb.aggregate(r, {**mech, "A2": judged}, "claude_ai_upload", active_dims={"A"})
    assert a["overall_percent"] == 60.0 and not any("await" in x for x in a["reasons"])


def test_overrides_are_validated_recorded_and_applied(tmp_path):
    r = rb.load(FIXTURE)
    with pytest.raises(ov.OverrideError):
        ov.add(tmp_path, r, {"id": "Z9", "action": "accept", "by": "D"})
    with pytest.raises(ov.OverrideError):
        ov.add(tmp_path, r, {"id": "B1", "action": "set", "score": 1, "by": "D"})                      # no note
    with pytest.raises(ov.OverrideError):
        ov.add(tmp_path, r, {"id": "B1", "action": "set", "score": 3, "note": "n", "by": "D"})         # 3 needs evidence
    with pytest.raises(ov.OverrideError):
        ov.add(tmp_path, r, {"id": "B1", "action": "accept", "by": " "})
    ov.add(tmp_path, r, {"id": "B1", "action": "accept", "by": "David"})
    ov.add(tmp_path, r, {"id": "A6", "action": "set", "score": 3, "note": "reviewed", "evidence": "eval run 14", "by": "David"})
    ov.add(tmp_path, r, {"id": "B1", "action": "set", "score": 1, "note": "second thoughts", "by": "David"})   # replaces the accept
    assert [e["id"] for e in ov.load(tmp_path)] == ["A6", "B1"]
    judged = rb.score_record("A6", 2, "scored", method="model", ceiling=2)
    judged.update({"advisory": True, "confirmed": False})
    out, skipped = ov.apply({"A6": judged, "B1": rb.score_record("B1", 0, "scored", method="model")}, ov.load(tmp_path))
    assert out["A6"]["score"] == 3 and out["A6"]["method"] == "override" and out["A6"]["previous"]["score"] == 2
    assert out["B1"]["score"] == 1 and not skipped
    acc, sk = ov.apply({"C2": rb.score_record("C2", 1, "scored", method="static")}, [{"id": "C2", "action": "accept", "by": "D"}])
    assert sk and "nothing to confirm" in sk[0]


def test_rescore_applies_decisions_and_rebuilds_ranking(tmp_path):
    from skill_analyzer.config import init_root
    from skill_analyzer.pipeline import collect_run, rescore
    import shutil
    d, r, m, it, agg = _agg_for(tmp_path, "---\nname: demo\ndescription: Use when asked.\n---\n# Demo\nbody\n",
                                intake={"surface": "claude_code"})
    cfg = init_root(tmp_path / "root")
    shutil.copy(FIXTURE, cfg.rubric_file)
    run = tmp_path / "run"
    run.mkdir()
    judged = rb.score_record("B1", 0, "scored", method="model", ceiling=2, finding="no abstention rule")
    judged.update({"advisory": True, "confirmed": False})
    agg = rubric_review(d, m, it, [], None, r, judged={"B1": judged})
    raw = agg.pop("_raw")
    (run / "manifest.json").write_text(json.dumps(m))
    (run / "intake.json").write_text(json.dumps(it))
    (run / "rubric_raw.json").write_text(json.dumps(raw))
    (run / "rubric_judged.json").write_text(json.dumps({"B1": judged}))
    (run / "rubric_scores.json").write_text(json.dumps(agg))
    (run / "recommendations.analyzer.json").write_text(json.dumps({"schema_version": "1", "skill_name": "demo", "decision": "keep", "recommendations": []}))
    (run / "profile.json").write_text(json.dumps({**_contract_profile(d), "verification": {"ok": 1, "relocated": 0, "checked": 1}}))
    before = rescore(cfg, run, d)
    assert not any(x["id"] == "B1" and x["status"] == "scored" for x in before["items"])
    ov.add(run, r, {"id": "B1", "action": "accept", "by": "David"})
    after = rescore(cfg, run, d)
    assert any(x["id"] == "B1" and x["status"] == "scored" and x["score"] == 0 for x in after["items"])
    recs = json.loads((run / "recommendations.json").read_text())["recommendations"]
    assert any(x["rubric"] and x["rubric"]["id"] == "B1" for x in recs)
    (run / "revision.json").write_text(json.dumps({"selected": ["REC-001"], "applied": []}))
    with pytest.raises(RuntimeError, match="already been drafted"):
        rescore(cfg, run, d)
    assert collect_run(run)["rubric"]["decisions"][0]["id"] == "B1"


def test_quoted_user_phrasings_do_not_trip_the_voice_check(tmp_path):
    d = _mk(tmp_path, '---\nname: q\ndescription: Recommends a model. Use when someone asks "what should I run this on?" or says "my task is hard".\n---\nbody\n')
    assert _run(_ctx(d), "A2")["status"] == "signals_only"
    d2 = _mk(tmp_path, "---\nname: q2\ndescription: Use when you want a model recommendation.\n---\nbody\n", name="q2")
    r = _run(_ctx(d2), "A2")
    assert r["score"] == 1 and "second-person" in r["evidence"][0]


def test_impact_band_keeps_the_rubric_qualifier_without_repeating_the_label():
    q, t = rubric_recs._split_band("**M, narrow preprint.** SkillsBench (non-Anthropic) gained +19 points. More text here that continues.")
    assert q == "M, narrow preprint" and t.startswith("SkillsBench") and not t.startswith("M,")
    assert rubric_recs._split_band("**N**") == ("N", "not quantifiable")
    assert rubric_recs._split_band("**N.** Pass/fail.")[1] == "Pass/fail."
