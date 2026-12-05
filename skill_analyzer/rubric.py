"""Load the review rubric from its markdown file and aggregate scores against it.

The rubric is data, not code. Its author edits the markdown; this module reads the check tables, so a new
version of the file changes the checks, weights, gates and surface tags without a code change. Checks the
analyzer can score by itself are bound to rubric ids in `rubric_checks.py`; any id the analyzer has no binding
for stays on the list as "not scored here", never silently dropped.

Scoring follows the rubric's section 2: 0 to 3 points, weight 1 to 3, dimension score = sum(points x weight) /
sum(3 x weight) over applicable, scored items. A gate scored 0 or 1 caps the verdict at "Needs work"; an applicable gate
that is not scored makes the verdict "Unverified"; a gate is N/A only with a recorded reason (v0.3.1 final-form rules).
Pilot-ready and Production-eligible are reported beside the verdict and are never folded into the percentage.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

DIMENSIONS = {"A": "Output quality", "B": "Hallucination risk", "C": "Cost and token efficiency",
              "D": "Tool and connector discipline", "E": "Architecture and composition"}
SURFACES = ("claude_code", "claude_ai_upload", "skills_api")
SURFACE_TAGS = {"CC": {"claude_code"}, "API": {"skills_api"}, "UP": {"claude_ai_upload", "skills_api"}}
ID_CELL = re.compile(r"^([A-E]\d+[a-z]?)\s*(GATE)?\s*(?:\(([A-Z]+)\))?\s*$")
LABEL = re.compile(r"\*\*([MDEN])\b")
BANDS = {"strong": 85.0, "usable": 65.0}
GATE_PASS = 2                      # an applicable gate scored below this fails
PILOT_MIN = BANDS["usable"]        # pilot-ready needs at least this percentage
PRODUCTION_MIN = BANDS["strong"]   # production-eligible needs at least this percentage
EVIDENCE_SCORE = 3                 # A12 (and D5 when a consequential write is reachable) must be 3 for production
STATUSES = {"scored", "signals_only", "not_assessed", "needs_input", "n/a"}


class RubricError(ValueError):
    pass


@dataclass
class Item:
    id: str
    dimension: str
    weight: int
    gate: bool
    surface_tag: str | None
    title: str
    check: str
    why: str
    fix: str
    impact_raw: str
    label: str
    label_defect: bool
    src: str

    @property
    def surfaces(self) -> set[str]:
        return set(SURFACE_TAGS.get(self.surface_tag or "", SURFACES))


@dataclass
class Rubric:
    version: str
    status: str
    path: str
    sha256: str
    items: dict[str, Item] = field(default_factory=dict)
    defects: list[str] = field(default_factory=list)

    def by_dimension(self, d: str) -> list[Item]:
        return [i for i in self.items.values() if i.dimension == d]

    def header(self) -> dict:
        return {"version": self.version, "status": self.status, "sha256": self.sha256[:12], "checks": len(self.items),
                "path": self.path}


def split_cells(line: str) -> list[str]:
    """Split a markdown table row on pipes, ignoring pipes inside backticks and escaped pipes."""
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    cells, buf, tick, i = [], [], False, 0
    while i < len(s):
        ch = s[i]
        if ch == "\\" and i + 1 < len(s) and s[i + 1] == "|":
            buf.append("|")
            i += 2
            continue
        if ch == "`":
            tick = not tick
        if ch == "|" and not tick:
            cells.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
        i += 1
    cells.append("".join(buf).strip())
    return cells


def _title(check: str) -> str:
    m = re.match(r"\*\*(.+?)\*\*", check)
    t = (m.group(1) if m else check.split(". ")[0]).strip().rstrip(".")
    return t[:140]


def parse(text: str, path: str = "") -> Rubric:
    head = text[:3000]
    v = re.search(r"^#\s*(.+?)\s*$", text, re.M)
    ver = re.search(r"\bv(\d+\.\d+(?:\.\d+)?)", v.group(1)) if v else None
    status = re.search(r"\*\*Status:\*\*\s*(.+)", head)
    rb = Rubric(version=ver.group(1) if ver else "unknown", status=(status.group(1).strip() if status else "unknown"),
                path=path, sha256=hashlib.sha256(text.encode("utf-8")).hexdigest())
    for line in text.splitlines():
        if not re.match(r"^\|\s*[A-E]\d", line):
            continue
        cells = split_cells(line)
        if len(cells) != 7:
            rb.defects.append(f"row {cells[0][:20]!r} has {len(cells)} columns, expected 7; skipped")
            continue
        m = ID_CELL.match(cells[0])
        if not m or not cells[1].strip().isdigit():
            rb.defects.append(f"row {cells[0][:20]!r} has an unreadable id or weight; skipped")
            continue
        iid, gate, tag = m.group(1), bool(m.group(2)), m.group(3)
        if iid in rb.items:
            rb.defects.append(f"{iid} appears twice; the first row is used")
            continue
        if tag and tag not in SURFACE_TAGS:
            rb.defects.append(f"{iid} has an unknown surface tag ({tag})")
            tag = None
        lab = LABEL.search(cells[5])
        if not lab:
            rb.defects.append(f"{iid} has an impact band with no M, D, E or N label (the rubric calls this a defect); treated as N")
        weight = int(cells[1])
        if weight not in (1, 2, 3):
            rb.defects.append(f"{iid} has weight {weight}; expected 1 to 3")
        rb.items[iid] = Item(iid, iid[0], weight, gate, tag, _title(cells[2]), cells[2], cells[3], cells[4], cells[5],
                             lab.group(1) if lab else "N", lab is None, cells[6])
    if not rb.items:
        raise RubricError("no check rows found; expected tables with columns ID | W | Check and test | Why | Fix | Impact band | Src")
    return rb


def load(path: str | Path) -> Rubric:
    p = Path(path).expanduser()
    if not p.is_file():
        raise RubricError(f"rubric file not found: {p}. Set rubric_path in config.yaml or copy the rubric there.")
    return parse(p.read_text(encoding="utf-8"), str(p))


def applies(item: Item, surface: str | None) -> bool:
    """A tagged item applies only on its surfaces. With the surface unknown, everything is kept and flagged elsewhere."""
    return surface is None or surface in item.surfaces


def score_record(item_id: str, score: int | None, status: str, *, method: str, evidence: list[str] | None = None,
                 finding: str = "", reason: str = "", ceiling: int = 2, signals: list[str] | None = None) -> dict:
    """One scored item. A static or model-judged item can reach 2 at most; 3 needs eval or trace evidence."""
    if status not in STATUSES:
        raise RubricError(f"unknown status {status!r}")
    if status == "scored":
        if score is None or not 0 <= score <= 3:
            raise RubricError(f"{item_id}: scored items need a score of 0 to 3")
        score = min(score, ceiling)
    else:
        score = None
    return {"id": item_id, "score": score, "status": status, "method": method, "ceiling": ceiling,
            "evidence": evidence or [], "finding": finding, "reason": reason, "signals": signals or []}


def counted(rec: dict) -> bool:
    """A model-judged score counts toward the verdict only after a person has confirmed it."""
    return rec["status"] == "scored" and (not rec.get("advisory") or bool(rec.get("confirmed")))


def _view(rec: dict, include_advisory: bool) -> dict:
    """The record as seen by one of the two tallies. Unconfirmed model output is 'signals only' in the main tally."""
    if include_advisory or not rec.get("advisory") or rec.get("confirmed") or rec["status"] not in ("scored", "n/a"):
        return rec
    sig = [f"model proposed {rec['score']}: {rec['finding'][:160]}"] if rec["status"] == "scored" else [f"model judged not applicable: {rec['reason'][:120]}"]
    return {**rec, "status": "signals_only", "score": None, "signals": sig, "reason": "model-judged, awaiting a person's confirmation"}


def _tally(rubric: Rubric, scores: dict[str, dict], surface: str | None, active: set[str], extra: set[str],
           include_advisory: bool) -> dict:
    dims, listed = {}, []
    tot_pts = tot_max = tot_w = tot_w_scored = 0
    gate_failed, gate_unscored, gate_na = [], [], []
    for d in DIMENSIONS:
        items = [i for i in rubric.by_dimension(d) if applies(i, surface)]
        row = {"name": DIMENSIONS[d], "applicable": 0, "scored": 0, "points": 0, "max": 0, "percent": None, "coverage": None,
               "active": d in active}
        w_all = w_scored = 0
        for it in items:
            raw = scores.get(it.id) or score_record(it.id, None, "not_assessed", method="none",
                                                    reason="no automatic check is bound to this item")
            rec = _view(raw, include_advisory)
            if rec["status"] == "n/a" and it.gate and not (d not in active and it.id not in extra):
                # a gate is N/A only with a recorded surface and reason; otherwise it stays unverified
                if (rec.get("reason") or "").strip() and surface:
                    gate_na.append({"id": it.id, "surface": surface, "reason": rec["reason"].strip()})
                else:
                    gate_unscored.append(it.id)
                    rec = {**rec, "reason": "marked not applicable without a recorded reason or surface, so the gate stays unverified"}
                    listed.append({**rec, "weight": it.weight, "title": it.title, "gate": it.gate, "excluded": False})
                    row["applicable"] += 1
                    w_all += it.weight
                    continue
            if rec["status"] == "n/a" or (d not in active and it.id not in extra):
                listed.append({**rec, "weight": it.weight, "title": it.title, "gate": it.gate, "excluded": True})
                continue
            row["applicable"] += 1
            w_all += it.weight
            listed.append({**rec, "weight": it.weight, "title": it.title, "gate": it.gate, "excluded": False})
            if rec["status"] == "scored":
                row["scored"] += 1
                w_scored += it.weight
                row["points"] += rec["score"] * it.weight
                row["max"] += 3 * it.weight
            if it.gate:
                if rec["status"] == "scored" and rec["score"] < GATE_PASS:
                    gate_failed.append(it.id)
                elif rec["status"] != "scored":
                    gate_unscored.append(it.id)
        if row["max"]:
            row["percent"] = round(100.0 * row["points"] / row["max"], 1)
        if w_all:
            row["coverage"] = round(w_scored / w_all, 2)
        dims[d] = row
        tot_pts += row["points"]
        tot_max += row["max"]
        tot_w += w_all
        tot_w_scored += w_scored
    overall = round(100.0 * tot_pts / tot_max, 1) if tot_max else None
    coverage = round(tot_w_scored / tot_w, 2) if tot_w else 0.0
    return {"overall": overall, "coverage": coverage, "dimensions": dims, "items": listed,
            "gate_failed": gate_failed, "gate_unscored": gate_unscored, "gate_na": gate_na}


def _band(overall: float | None) -> str:
    if overall is None:
        return "not scored"
    return "Strong" if overall >= BANDS["strong"] else "Usable, fix the listed items" if overall >= BANDS["usable"] else "Needs work"


def _verdict(overall: float | None, gate_failed: list[str], gate_unscored: list[str]) -> str:
    """An unscored applicable gate gives 'Unverified'; a gate below 2 caps at 'Needs work'; otherwise the percentage band."""
    if gate_unscored:
        return "Unverified"
    if gate_failed:
        return "Needs work"
    return _band(overall)


def _item_score(tally: dict, item_id: str) -> int | None:
    for r in tally["items"]:
        if r["id"] == item_id and not r.get("excluded") and r["status"] == "scored":
            return r["score"]
    return None


def status_lines(tally: dict, *, provisional: bool, consequential_writes: bool | None, open_critical_failure: bool) -> dict:
    """Pilot-ready and Production-eligible, from the main tally only. Neither feeds the percentage.

    Pilot-ready: no applicable gate below 2, none unverified, at least 65%.
    Production-eligible: pilot-ready, at least 85%, A12 scored 3, no open critical failure, D5 scored 3 when a consequential
    write is reachable, and the score is not provisional. Whether a consequential write is reachable is a person's answer;
    unknown means not eligible.
    """
    overall = tally["overall"]
    why_not_pilot, why_not_prod = [], []
    if tally["gate_unscored"]:
        why_not_pilot.append(f"gate not yet scored: {', '.join(tally['gate_unscored'])}")
    if tally["gate_failed"]:
        why_not_pilot.append(f"gate below {GATE_PASS}: {', '.join(tally['gate_failed'])}")
    if overall is None or overall < PILOT_MIN:
        why_not_pilot.append("below 65% of the available points" if overall is not None else "nothing scored yet")
    pilot = not why_not_pilot
    why_not_prod.extend(why_not_pilot)
    if overall is not None and overall < PRODUCTION_MIN and overall >= PILOT_MIN:
        why_not_prod.append("below 85% of the available points")
    if _item_score(tally, "A12") != EVIDENCE_SCORE:
        why_not_prod.append("A12 (task-outcome evidence) is not scored 3")
    if consequential_writes is None:
        why_not_prod.append("whether a consequential write is reachable has not been recorded (intake: consequential_writes)")
    elif consequential_writes and _item_score(tally, "D5") != EVIDENCE_SCORE:
        why_not_prod.append("a consequential write is reachable and D5 is not scored 3")
    if open_critical_failure:
        why_not_prod.append("an unresolved critical regression or safety failure is recorded")
    if provisional:
        why_not_prod.append("the score is provisional")
    prod = pilot and not why_not_prod
    return {"pilot_ready": pilot, "production_eligible": prod,
            "pilot_blockers": why_not_pilot, "production_blockers": [] if prod else list(dict.fromkeys(why_not_prod))}


def aggregate(rubric: Rubric, scores: dict[str, dict], surface: str | None, *, active_dims: set[str] | None = None,
              extra_items: set[str] | None = None, min_coverage: float = 0.6, intake_confirmed: bool = True,
              consequential_writes: bool | None = None, open_critical_failure: bool = False) -> dict:
    """Dimension percentages, coverage, gates, a verdict and two status lines. Unscored items stay out of the percentage.

    The main figures use mechanical scores and scores a person confirmed. A second tally adds the model's unconfirmed
    scores, so a reader can see how much of the picture rests on them.
    """
    active = set(DIMENSIONS) if active_dims is None else active_dims
    extra = extra_items or set()
    main = _tally(rubric, scores, surface, active, extra, include_advisory=False)
    adv = _tally(rubric, scores, surface, active, extra, include_advisory=True)
    overall, coverage = main["overall"], main["coverage"]
    band = _verdict(overall, main["gate_failed"], main["gate_unscored"])
    reasons = []
    if main["gate_failed"]:
        reasons.append(f"gate below {GATE_PASS}: {', '.join(main['gate_failed'])}")
    provisional = bool(main["gate_unscored"]) or coverage < min_coverage
    if main["gate_unscored"]:
        reasons.append(f"gate not yet scored: {', '.join(main['gate_unscored'])}")
    if coverage < min_coverage:
        reasons.append(f"only {int(coverage * 100)}% of the applicable weight is scored here")
    if not intake_confirmed:
        provisional = True
        reasons.append("the intake has not been confirmed by a person; connectors, subagents and chaining were read from the skill text")
    pending = sum(1 for r in main["items"] if r["status"] == "signals_only" and "awaiting a person" in r.get("reason", ""))
    if pending:
        reasons.append(f"{pending} model-judged score(s) await a person's confirmation and are not counted")
    status = status_lines(main, provisional=provisional, consequential_writes=consequential_writes,
                          open_critical_failure=open_critical_failure)
    with_adv = {"overall_percent": adv["overall"], "coverage": adv["coverage"],
                "verdict": _verdict(adv["overall"], adv["gate_failed"], adv["gate_unscored"]), "gate_failed": adv["gate_failed"]}
    return {"overall_percent": overall, "coverage": coverage, "verdict": band, "provisional": provisional,
            "reasons": reasons, "gate_failed": main["gate_failed"], "gate_unscored": main["gate_unscored"],
            "gate_na": main["gate_na"], **status,
            "dimensions": main["dimensions"], "items": main["items"], "surface": surface, "with_advisory": with_adv}


def rank_key(item: Item, rec: dict, effort_minutes: float) -> float:
    """The rubric's order: (weight x points missing) / effort. Scores of 3 and not-scored items have nothing missing."""
    if rec.get("status") != "scored":
        return 0.0
    missing = max(0, rec.get("target", 2) - rec["score"])
    return item.weight * missing / max(effort_minutes, 1.0)


def to_dict(r: Rubric) -> dict:
    return {**r.header(), "defects": r.defects, "items": {k: asdict(v) for k, v in r.items.items()}}
