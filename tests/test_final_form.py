"""Final-form rules (rubric v0.3.1 draft, step B3/B4): gates, Unverified, status lines, N/A gates, E1 negation.

The table in `test_status_matrix` mirrors section 7 of rubric_arithmetic_check.py, which is the executable spec the
analyzer must match. The consistency tests fail if the rubric text and the code thresholds disagree.
"""
import re
from pathlib import Path

import pytest

from skill_analyzer import intake as intake_mod
from skill_analyzer import rubric as rb
from skill_analyzer import rubric_checks as rc
from skill_analyzer.ingest import build_manifest, parse_frontmatter

FIX = Path(__file__).parent / "fixtures"
DRAFT = FIX / "rubric_v0.3.1_draft.md"
SURFACE = "claude_ai_upload"          # A1 (UP) and every untagged gate apply here
DIMS = {"A", "B", "C", "D"}


@pytest.fixture(scope="module")
def draft():
    return rb.load(DRAFT)


def _scores(r, value, **over):
    """Every item that applies on the surface in dimensions A to D gets `value`; `over` changes single items (None = unscored)."""
    out = {}
    for i in r.items.values():
        if i.dimension in DIMS and rb.applies(i, SURFACE):
            out[i.id] = rb.score_record(i.id, value, "scored", method="measured", ceiling=3)
    for k, v in over.items():
        if v is None:
            out.pop(k)
        else:
            out[k] = rb.score_record(k, v, "scored", method="measured", ceiling=3)
    return out


def _agg(r, scores, **kw):
    kw.setdefault("consequential_writes", True)
    return rb.aggregate(r, scores, SURFACE, active_dims=DIMS, **kw)


MATRIX = [
    ("D5=1, A12=3",             {"D5": 1, "A12": 3},    ("Needs work", False, False)),
    ("D5=0, A12=3",             {"D5": 0, "A12": 3},    ("Needs work", False, False)),
    ("D5=2, A12=3",             {"D5": 2, "A12": 3},    ("Strong", True, False)),
    ("D5=3, A12=0",             {"D5": 3, "A12": 0},    ("Strong", True, False)),
    ("D5=3, A12=3",             {"D5": 3, "A12": 3},    ("Strong", True, True)),
    ("D5 not scored, A12=3",    {"D5": None, "A12": 3}, ("Unverified", False, False)),
    ("A12 not scored, D5=3",    {"D5": 3, "A12": None}, ("Strong", True, False)),
]


@pytest.mark.parametrize("name,over,expected", MATRIX, ids=[m[0] for m in MATRIX])
def test_status_matrix(draft, name, over, expected):
    a = _agg(draft, _scores(draft, 3, **over))
    assert (a["verdict"], a["pilot_ready"], a["production_eligible"]) == expected


def test_gate_scored_one_fails_and_zero_fails_the_same_way(draft):
    for v in (0, 1):
        a = _agg(draft, _scores(draft, 3, D5=v))
        assert a["gate_failed"] == ["D5"] and a["verdict"] == "Needs work" and not a["pilot_ready"]
        assert any("D5" in b for b in a["pilot_blockers"])
    a = _agg(draft, _scores(draft, 3, D5=2))
    assert a["gate_failed"] == [] and a["pilot_ready"]


def test_unscored_gate_is_unverified_not_a_band_and_blocks_both_statuses(draft):
    a = _agg(draft, _scores(draft, 3, D5=None))
    assert a["verdict"] == "Unverified" and a["gate_unscored"] == ["D5"] and a["provisional"]
    assert not a["pilot_ready"] and not a["production_eligible"]
    assert any("D5" in b for b in a["production_blockers"])


def test_all_items_two_is_usable_and_pilot_ready_but_not_production(draft):
    a = _agg(draft, _scores(draft, 2))
    assert a["verdict"] == "Usable, fix the listed items" and a["pilot_ready"] and not a["production_eligible"]
    assert 66 <= a["overall_percent"] <= 67.5
    assert any("A12" in b for b in a["production_blockers"]) and any("85%" in b for b in a["production_blockers"])


def test_inspection_alone_cannot_reach_strong(draft):
    assert _agg(draft, _scores(draft, 2))["verdict"] != "Strong"


def test_consequential_write_flag_decides_the_d5_requirement(draft):
    s = _scores(draft, 3, D5=2, A12=3)
    assert not _agg(draft, s, consequential_writes=True)["production_eligible"]
    assert _agg(draft, s, consequential_writes=False)["production_eligible"]
    unknown = _agg(draft, s, consequential_writes=None)
    assert not unknown["production_eligible"] and any("consequential_writes" in b for b in unknown["production_blockers"])
    assert unknown["pilot_ready"]


def test_open_critical_failure_and_provisional_block_production_only(draft):
    s = _scores(draft, 3)
    assert _agg(draft, s)["production_eligible"]
    a = _agg(draft, s, open_critical_failure=True)
    assert a["pilot_ready"] and not a["production_eligible"] and any("critical" in b for b in a["production_blockers"])
    a = _agg(draft, s, intake_confirmed=False)
    assert a["provisional"] and a["pilot_ready"] and not a["production_eligible"]


def test_pilot_bar_is_sixty_five_percent(draft):
    # one weight-3 item at 0 lowers the percentage a little; push below 65 by zeroing many untagged non-gate items
    s = _scores(draft, 3)
    ids = [i.id for i in draft.items.values() if i.dimension in DIMS and not i.gate and rb.applies(i, SURFACE)]
    for iid in ids[:40]:
        s[iid] = rb.score_record(iid, 0, "scored", method="measured", ceiling=3)
    a = _agg(draft, s)
    assert a["overall_percent"] < 65 and a["verdict"] == "Needs work" and not a["pilot_ready"]
    assert any("65%" in b for b in a["pilot_blockers"])


def test_nothing_scored_is_not_pilot_ready(draft):
    a = _agg(draft, {})
    assert a["overall_percent"] is None and not a["pilot_ready"] and a["verdict"] == "Unverified"


# ---------------------------------------------------------------------------------- N/A gates

def _na(iid, reason):
    return rb.score_record(iid, None, "n/a", method="override", reason=reason)


def test_na_gate_needs_a_recorded_reason_and_surface(draft):
    s = _scores(draft, 3, D5=None)
    s["D5"] = _na("D5", "no write-capable tool is reachable: allowed-tools lists Read and Grep only")
    a = _agg(draft, s, consequential_writes=False)
    assert a["verdict"] == "Strong" and not a["gate_unscored"] and a["production_eligible"]
    assert a["gate_na"] == [{"id": "D5", "surface": SURFACE, "reason": "no write-capable tool is reachable: allowed-tools lists Read and Grep only"}]
    s["D5"] = _na("D5", "")
    a = _agg(draft, s, consequential_writes=False)
    assert a["verdict"] == "Unverified" and a["gate_unscored"] == ["D5"] and not a["pilot_ready"]
    assert a["gate_na"] == []
    row = next(r for r in a["items"] if r["id"] == "D5")
    assert not row["excluded"] and "without a recorded reason" in row["reason"]
    s["D5"] = _na("D5", "no tool writes")
    a = rb.aggregate(draft, s, None, active_dims=DIMS, consequential_writes=False)   # surface unknown
    assert a["verdict"] == "Unverified"


def test_model_judged_na_gate_stays_unverified_until_a_person_confirms(draft):
    s = _scores(draft, 3, D5=None)
    s["D5"] = {**_na("D5", "model thinks no writes"), "advisory": True}
    a = _agg(draft, s, consequential_writes=False)
    assert a["verdict"] == "Unverified" and a["gate_unscored"] == ["D5"]
    s["D5"]["confirmed"] = True
    a = _agg(draft, s, consequential_writes=False)
    assert a["verdict"] == "Strong" and a["gate_na"][0]["id"] == "D5"


def test_a_gate_in_an_inactive_dimension_is_left_out_not_unverified(draft):
    s = _scores(draft, 3)
    a = rb.aggregate(draft, s, SURFACE, active_dims=DIMS, consequential_writes=False)
    assert "E1" not in a["gate_unscored"] and a["verdict"] == "Strong"


# ---------------------------------------------------------------------------------- E1 negation

def _mk(tmp_path, text, name):
    d = tmp_path / name
    d.mkdir()
    (d / "SKILL.md").write_text(text)
    return d


def _ctx(d, intake):
    m = build_manifest(d, known_skills=[])
    files = {f["path"]: (d / f["path"]).read_text(errors="replace") for f in m["files"] if f.get("is_text")}
    it = intake_mod.template(m, files)
    it.update({"surface": "claude_code", "consequence_tier": "low", "data_governance": "no_sensitive_data", **intake})
    return rc.Ctx(d, m, files, parse_frontmatter(files["SKILL.md"]), it, "claude_code", {}, None)


def test_e1_negated_subagent_wording_is_flagged_then_cleared_by_a_person(tmp_path):
    d = _mk(tmp_path, "---\nname: neg\ndescription: Use when asked.\n---\nDo not launch a subagent for this task; answer directly.\n", "neg")
    c = _ctx(d, {"confirmed": False})
    assert c.intake["spawns_subagents"] is True                      # the pre-fill flags the wording as a candidate
    assert rc.CHECKS["E1"](c)["status"] == "needs_input"            # and the gate waits for a person
    c = _ctx(d, {"confirmed": True, "spawns_subagents": False})     # the person corrects it
    r = rc.CHECKS["E1"](c)
    assert r["status"] == "n/a" and r["reason"].strip()
    assert "E" not in intake_mod.active_dimensions(c.intake, {"dependencies": {}})


# ---------------------------------------------------------------------------------- intake field

def test_intake_validates_the_new_fields():
    base = {"surface": "claude_code", "consequence_tier": "low", "data_governance": "no_sensitive_data"}
    assert intake_mod.validate({**base, "consequential_writes": True, "open_critical_failure": False}) == []
    assert intake_mod.validate({**base}) == []
    assert any("consequential_writes" in e for e in intake_mod.validate({**base, "consequential_writes": "yes"}))
    assert any("open_critical_failure" in e for e in intake_mod.validate({**base, "open_critical_failure": "no"}))


def test_template_leaves_consequential_writes_unanswered(tmp_path):
    d = _mk(tmp_path, "---\nname: t\ndescription: Use when asked.\n---\nBody.\n", "t")
    m = build_manifest(d, known_skills=[])
    files = {f["path"]: (d / f["path"]).read_text(errors="replace") for f in m["files"] if f.get("is_text")}
    t = intake_mod.template(m, files)
    assert t["consequential_writes"] is None and t["open_critical_failure"] is False


# ---------------------------------------------------------------------------------- rubric text and code agree

def _text():
    return DRAFT.read_text(encoding="utf-8")


def test_rubric_text_and_code_thresholds_agree(draft):
    t = _text()
    assert f'{int(rb.BANDS["strong"])}% and above "Strong"' in t
    assert f'{int(rb.BANDS["usable"])} to {int(rb.BANDS["strong"]) - 1}% "Usable' in t
    assert f'below {int(rb.BANDS["usable"])}% "Needs work"' in t
    assert f'**Pilot-ready**: no applicable gate below {rb.GATE_PASS}, none unverified, and {int(rb.PILOT_MIN)}% or more' in t
    assert f'**Production-eligible**: pilot-ready, {int(rb.PRODUCTION_MIN)}% or more, A12 scored {rb.EVIDENCE_SCORE}' in t
    assert "when any consequential write is reachable, D5 scored 3" in t and rb.EVIDENCE_SCORE == 3
    assert "an applicable gate scored 0 or 1 caps the verdict" in t and rb.GATE_PASS == 2
    assert "is **Unverified**" in t
    assert "A gate is N/A only with a recorded surface, scope and reason" in t


def test_draft_rubric_matches_the_structure_the_code_relies_on(draft):
    old = rb.load(FIX / "rubric_v0.3.md")
    assert set(draft.items) == set(old.items) and not draft.defects
    assert {i.id for i in draft.items.values() if i.gate} == {"A1", "D5", "D13", "E1"}
    assert {k: (v.weight, v.dimension) for k, v in draft.items.items()} == {k: (v.weight, v.dimension) for k, v in old.items.items()}
    assert "Ready" not in re.findall(r'"(Ready|Strong)"', _text())


def test_rubric_hash_is_recorded_in_the_aggregate_header(draft):
    assert draft.header()["sha256"] == draft.sha256[:12] and len(draft.sha256) == 64
