"""Calibration export: does the rubric's score predict what was measured?

For every analyzed skill in the library this lines up the rubric result (overall %, per dimension, per item) with
what the tool measured on the same skill: pass-rate uplift over no skill, cost ratio, trigger precision and recall,
the equivalence verdict, and whether added behavior was shown to help. It writes two CSV files and a short summary.
A rank correlation is reported only with at least MIN_N skills, and always with its n; with fewer it says so
instead of printing a number that would look like evidence.

Judged scores are advisory until a person confirms them, so by default only confirmed scores count (`with_advisory`
adds the model's unconfirmed ones as a second column, never mixed in).
"""
from __future__ import annotations

import csv
import json
import statistics
from pathlib import Path

from .config import Config

MIN_N = 5
OUTCOMES = ("uplift_points", "cost_ratio", "trigger_recall", "trigger_precision")


def _load(p: Path):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _ranks(xs: list[float]) -> list[float]:
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    ranks = [0.0] * len(xs)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        for k in range(i, j + 1):
            ranks[order[k]] = (i + j) / 2 + 1
        i = j + 1
    return ranks


def spearman(x: list[float], y: list[float]) -> float | None:
    if len(x) != len(y) or len(x) < 3:
        return None
    rx, ry = _ranks(x), _ranks(y)
    mx, my = statistics.fmean(rx), statistics.fmean(ry)
    sx = sum((a - mx) ** 2 for a in rx) ** 0.5
    sy = sum((b - my) ** 2 for b in ry) ** 0.5
    if not sx or not sy:
        return None
    return round(sum((a - mx) * (b - my) for a, b in zip(rx, ry)) / (sx * sy), 3)


def _row(run_dir: Path, name: str) -> tuple[dict, list[dict]] | None:
    rub = _load(run_dir / "rubric_scores.json")
    card = _load(run_dir / "measure" / "cost_card.json")
    if not rub or not card:
        return None
    eq = _load(run_dir / "verify" / "equivalence.json") or _load(run_dir / "equivalence.json")
    intake = _load(run_dir / "intake.json") or {}
    rt = card.get("runtime") or {}
    delta = None
    if rt.get("without_skill") and rt.get("old_skill"):
        a, b = rt["without_skill"], rt["old_skill"]
        k = "pass_rate_capability" if a.get("pass_rate_capability") and b.get("pass_rate_capability") else "pass_rate"
        delta = {"uplift_points": round(100 * (b[k]["mean"] - a[k]["mean"]), 1),
                 "cost_ratio": round(b["cost_usd"]["mean"] / a["cost_usd"]["mean"], 3) if a["cost_usd"]["mean"] else None}
    trig = ((card.get("triggering") or {}).get("overall")) or {}
    wa = rub.get("with_advisory") or {}
    row = {
        "skill": name, "surface": intake.get("surface"), "consequence": intake.get("consequence_tier"),
        "rubric_version": (rub.get("rubric") or {}).get("version"), "rubric_sha256": (rub.get("rubric") or {}).get("sha256"), "rubric_percent": rub.get("overall_percent"),
        "coverage": rub.get("coverage"), "provisional": rub.get("provisional"), "verdict_band": rub.get("verdict"),
        "gate_failed": " ".join(rub.get("gate_failed") or []),
        "gate_unscored": " ".join(rub.get("gate_unscored") or []),
        "pilot_ready": rub.get("pilot_ready"), "production_eligible": rub.get("production_eligible"),
        "rubric_percent_with_advisory": wa.get("overall_percent"),
        "uplift_points": (delta or {}).get("uplift_points"), "cost_ratio": (delta or {}).get("cost_ratio"),
        "trigger_precision": trig.get("precision"), "trigger_recall": trig.get("recall"), "trigger_n": trig.get("n"),
        "runs_per_config": (card.get("measurement") or {}).get("runs_per_config"),
        "equivalence_verdict": (eq or {}).get("verdict"), "added_behavior": ((eq or {}).get("improvement") or {}).get("overall"),
    }
    for d, v in (rub.get("dimensions") or {}).items():
        row[f"dim_{d}"] = v.get("percent") if isinstance(v, dict) else v
    items = [{"skill": name, "item": it["id"], "title": it.get("title"), "weight": it.get("weight"), "status": it["status"],
              "score": it.get("score"), "method": it.get("method"), "counted": not it.get("excluded"),
              "uplift_points": row["uplift_points"], "trigger_recall": row["trigger_recall"]} for it in rub.get("items", [])]
    return row, items


def collect(cfg: Config) -> tuple[list[dict], list[dict]]:
    rows, items = [], []
    for d in sorted(p for p in cfg.library_dir.iterdir() if p.is_dir()) if cfg.library_dir.exists() else []:
        meta = _load(d / "meta.json") or {}
        rd = Path(meta.get("run_dir", ""))
        if not rd.is_dir():
            continue
        got = _row(rd, d.name)
        if got:
            rows.append(got[0])
            items.extend(got[1])
    return rows, items


def correlations(rows: list[dict]) -> list[dict]:
    out = []
    for key in OUTCOMES:
        pairs = [(r["rubric_percent"], r[key]) for r in rows if r.get("rubric_percent") is not None and r.get(key) is not None]
        n = len(pairs)
        rho = spearman([p[0] for p in pairs], [p[1] for p in pairs]) if n >= MIN_N else None
        out.append({"outcome": key, "n": n, "spearman": rho,
                    "note": None if rho is not None else f"n={n}; a rank correlation is not reported below {MIN_N} skills"})
    return out


def _write_csv(path: Path, rows: list[dict]) -> None:
    cols: list[str] = []
    for r in rows:
        for k in r:
            if k not in cols:
                cols.append(k)
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)


def export(cfg: Config, out_dir: Path) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    rows, items = collect(cfg)
    cors = correlations(rows)
    _write_csv(out_dir / "calibration_skills.csv", rows)
    _write_csv(out_dir / "calibration_items.csv", items)
    prov = sum(1 for r in rows if r.get("provisional"))
    lines = ["# Rubric calibration", "",
             f"{len(rows)} skill(s) with both a rubric score and a measurement. {prov} of them have a provisional rubric score "
             "(intake unconfirmed or too little of the rubric could be scored here). Scores are the rubric's triage score, "
             "not a measurement; measured columns come from this tool's own runs on a recorded stand-in, on the Claude Code surface only.", ""]
    if rows:
        lines += ["| Skill | Rubric % | Coverage | Band | Uplift (points) | Cost ratio | Trigger recall | Equivalence | Added behavior |",
                  "|---|---|---|---|---|---|---|---|---|"]
        for r in rows:
            f = lambda v: "n/a" if v is None else v  # noqa: E731
            cov = f"{int(r['coverage'] * 100)}%" if isinstance(r.get("coverage"), (int, float)) else "n/a"
            lines.append(f"| {r['skill']} | {f(r['rubric_percent'])} | {cov} | {f(r['verdict_band'])}{' (provisional)' if r.get('provisional') else ''} | "
                         f"{f(r['uplift_points'])} | {f(r['cost_ratio'])} | {f(r['trigger_recall'])} | {f(r['equivalence_verdict'])} | {f(r['added_behavior'])} |")
        lines.append("")
    lines += ["## Rank correlation of rubric % with each outcome", "", "| Outcome | n | Spearman |", "|---|---|---|"]
    for c in cors:
        lines.append(f"| {c['outcome']} | {c['n']} | {c['spearman'] if c['spearman'] is not None else 'not reported'} |")
    lines += ["", "With a small corpus these figures are descriptive. They cannot show that the rubric predicts outcomes; "
              "agreement within a band is not evidence of calibration without held-out skills and a pre-registered threshold.", ""]
    (out_dir / "calibration.md").write_text("\n".join(lines), encoding="utf-8")
    summary = {"skills": len(rows), "correlations": cors, "files": ["calibration.md", "calibration_skills.csv", "calibration_items.csv"]}
    (out_dir / "calibration.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    return summary
