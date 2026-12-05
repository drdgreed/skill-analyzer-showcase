"""Model-judged rubric items, with every score tied to quotes a script verifies.

Items that need reading comprehension (does the description say what and when; is abstention allowed; are
tool errors handled) cannot be scored by a pattern. A model proposes a score of 0 to 2 with quotes; this module
checks each quote against the skill text and discards a score whose evidence is not there. What survives is marked
`advisory`: it is shown, and it is counted in a separate "with advisory scores" figure, but it does not move the
main percentage or the verdict until a person confirms it (see `overrides.py`). The model never gives a 3.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import intake as intake_mod
from .characterize import _prompt, gather_context
from .evidence import check_evidence
from .llm import Claude
from .rubric import Rubric, applies, score_record

JUDGED_IDS = ["A2", "A6", "A7", "A9", "A10", "A11", "B1", "B2", "B3", "B4", "B5", "B7", "B9", "B11", "C7", "D6", "D7", "D11", "E2"]
BATCH = 7


def judge_applicable(item, intake: dict, manifest: dict) -> tuple[bool, str]:
    if item.id == "B3" and intake.get("long_documents") is False:
        return False, "the skill does not read long documents (intake)"
    if item.id in {"D6", "D7", "D11"} and "D" not in intake_mod.active_dimensions(intake, manifest):
        return False, "the skill reaches no tools or connectors"
    if item.id == "E2" and not intake_mod.uses_orchestration(intake):
        return False, "the skill does not orchestrate (or the intake is unconfirmed)"
    return True, ""


def _checks_text(items, signals: dict[str, list[str]]) -> str:
    out = []
    for it in items:
        sig = signals.get(it.id)
        out.append(f"[{it.id}] weight {it.weight}\n{it.check}" + (f"\nMechanical signals: {'; '.join(sig)}" if sig else ""))
    return "\n\n".join(out)


def _intake_text(intake: dict) -> str:
    return "\n".join(f"- {k}: {v}" for k, v in intake_mod.summary(intake))


def _verify(ev_list, files: dict[str, list[str]]) -> tuple[list[dict], int]:
    good, bad = [], 0
    for ev in ev_list if isinstance(ev_list, list) else []:
        v, _ = check_evidence(ev, files)
        if v is None:
            bad += 1
        else:
            good.append(v)
    return good, bad


def _fmt_ev(ev: dict) -> str:
    ln = ev["lines"]
    return f"{ev['file']}:{ln[0]}{'-' + str(ln[-1]) if len(ln) > 1 and ln[-1] != ln[0] else ''}: {ev['quote'][:160]}"


def interpret(raw_items: list, wanted: list, files: dict[str, list[str]], model: str) -> dict[str, dict]:
    """Turn the model's reply into score records. Pure, so tests can hand it hostile or sloppy output."""
    by_id = {str(i.get("id")): i for i in raw_items if isinstance(i, dict)}
    out: dict[str, dict] = {}
    for it in wanted:
        raw = by_id.get(it.id)
        if raw is None:
            out[it.id] = score_record(it.id, None, "not_assessed", method="model", reason="the model did not return this item")
            continue
        if raw.get("applies") is False:
            rec = score_record(it.id, None, "n/a", method="model", reason=str(raw.get("reason", "judged not applicable"))[:200])
            rec.update({"advisory": True, "confirmed": False, "model": model})
            out[it.id] = rec
            continue
        score = raw.get("score")
        if isinstance(score, bool) or not isinstance(score, int) or score not in (0, 1, 2, 3):
            out[it.id] = score_record(it.id, None, "not_assessed", method="model", reason=f"the model returned an unusable score {score!r}")
            continue
        capped = min(score, 2)
        good, bad = _verify(raw.get("evidence"), files)
        absent = bool(raw.get("absent"))
        finding = str(raw.get("finding", ""))[:500]
        needs_quotes = capped >= 1 or not absent
        if needs_quotes and not good:
            rec = score_record(it.id, None, "signals_only", method="model", signals=[f"model proposed {capped}: {finding[:200]}"],
                               reason="the model's score was dropped because none of its quotes were found in the skill text")
            rec.update({"advisory": True, "confirmed": False, "model": model, "proposed": capped, "quotes_failed": bad})
            out[it.id] = rec
            continue
        rec = score_record(it.id, capped, "scored", method="model", ceiling=2, evidence=[_fmt_ev(e) for e in good],
                           finding=finding + (f" ({bad} quote(s) could not be verified and were dropped.)" if bad else ""))
        rec.update({"advisory": True, "confirmed": False, "model": model, "quotes_failed": bad, "capped": score > 2})
        out[it.id] = rec
    return out


def judge(rubric: Rubric, root: Path, manifest: dict, intake: dict, static: dict[str, dict], claude: Claude, model: str,
          ids: list[str] | None = None, surface: str | None = None) -> dict[str, dict]:
    """Ask the model to score the judged items that apply and that no mechanical check has already scored."""
    skill_text, shown, _ = gather_context(root, manifest)
    files = {p: t.splitlines() for p, t in shown.items()}
    results: dict[str, dict] = {}
    todo = []
    for iid in ids or JUDGED_IDS:
        it = rubric.items.get(iid)
        if not it or not applies(it, surface or intake.get("surface")):
            continue
        if (static.get(iid) or {}).get("status") == "scored":
            continue
        ok, why = judge_applicable(it, intake, manifest)
        if not ok:
            rec = score_record(iid, None, "n/a", method="model", reason=why)
            results[iid] = rec
            continue
        todo.append(it)
    signals = {i: (static.get(i) or {}).get("signals", []) for i in [t.id for t in todo]}
    for n in range(0, len(todo), BATCH):
        batch = todo[n:n + BATCH]
        prompt = _prompt("rubric_judge.md", INTAKE=_intake_text(intake), CHECKS=_checks_text(batch, signals), SKILL_TEXT=skill_text)

        def validate(o):
            if not isinstance(o, dict) or not isinstance(o.get("items"), list):
                raise ValueError("reply must be an object with an 'items' list")

        obj, _ = claude.call_json(prompt, model=model, kind="rubric_judge", validate=validate, timeout=900)
        results.update(interpret(obj["items"], batch, files, model))
    return results


def save(results: dict[str, dict], run_dir: Path, name: str = "rubric_judged.json") -> None:
    (run_dir / name).write_text(json.dumps(results, indent=1), encoding="utf-8")
