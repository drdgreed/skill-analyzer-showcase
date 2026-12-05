"""Step 7a: the review report. Plain markdown a person can read in any editor and a diff-friendly JSON twin."""
from __future__ import annotations

import json
from pathlib import Path


def _fmt(v, nd=2):
    return "n/a" if v is None else (f"{v:,.{nd}f}" if isinstance(v, float) else f"{v:,}")


def _stat(s, nd=0):
    return "n/a" if not s else f"{_fmt(s['mean'], nd)} (range {_fmt(s['min'], nd)}-{_fmt(s['max'], nd)}, n={s['n']})"


GOVERNANCE_TEXT = {
    "no_sensitive_data": "No sensitive data is handled, so Gate 0 is clear.",
    "sensitive_board_cleared": "The skill handles sensitive data and the AI Governance Board has cleared it.",
    "sensitive_not_cleared": "**OPEN.** The skill handles sensitive data and has not been cleared. Resolve this with the AI Governance Board's process before relying on any result below.",
    "unknown": "**OPEN.** Not known whether the skill handles tenant PII, lease terms or valuation data. Agent Skills are not covered by zero data retention. Answer this with the AI Governance Board's process first.",
}


def _rubric_section(run: dict) -> list[str]:
    rs, it = run["rubric"], run.get("intake") or {}
    L: list[str] = []
    add = L.append
    hdr = rs["rubric"]
    add("## Rubric review\n")
    add(f"Scored against rubric v{hdr['version']} ({hdr['checks']} checks; status: {hdr['status']}; SHA-256 {hdr.get('sha256', 'unknown')}) "
        f"on the surface **{rs.get('surface')}**. **This is triage, not measurement.** The rubric's author calls its verdict bands his "
        "judgment, to be recalibrated after the first reviews, and no source shows that a higher score improves outcomes. "
        "A static score reaches 2 at most; 3 needs eval or trace evidence.\n")
    add(f"**Gate 0, data governance:** {GOVERNANCE_TEXT.get(it.get('data_governance'), 'not answered')}\n")
    prov = " **Provisional:** " + "; ".join(rs["reasons"]) + "." if rs["provisional"] else (" " + "; ".join(rs["reasons"]) if rs["reasons"] else "")
    pct = "n/a" if rs["overall_percent"] is None else f"{rs['overall_percent']}%"
    add(f"**{rs['verdict']}.** {pct} of the available points, counted over the {int(rs['coverage'] * 100)}% of applicable weight that could be scored here.{prov}\n")
    add("The percentage measures conformance with the rubric, not demonstrated uplift.\n")
    if "pilot_ready" in rs:
        tail = " (provisional)" if rs["provisional"] else ""
        add(f"**Pilot-ready:** {'yes' if rs['pilot_ready'] else 'no'}{tail}. "
            + ("" if rs["pilot_ready"] else "Blocked by: " + "; ".join(rs["pilot_blockers"]) + ". ") + "\n")
        add(f"**Production-eligible:** {'yes' if rs['production_eligible'] else 'no'}. "
            + ("Approval still belongs to the skill's owner and, for client data, the AI Governance Board.\n" if rs["production_eligible"]
               else "Blocked by: " + "; ".join(rs["production_blockers"]) + ".\n"))
    wa = rs.get("with_advisory") or {}
    if wa and wa.get("overall_percent") is not None and wa["overall_percent"] != rs["overall_percent"]:
        add(f"With the model's unconfirmed scores added: {wa['overall_percent']}% ({wa['verdict']}), over {int(wa['coverage'] * 100)}% of the weight. "
            "That figure rests on scores nobody has confirmed yet.\n")
    add("| Dimension | Score | Items scored | Weight coverage |\n|---|---|---|---|")
    for d, row in rs["dimensions"].items():
        if not row["active"] and not row["applicable"]:
            add(f"| {d}. {row['name']} | not applicable | | |")
        else:
            pct_s = "n/a" if row["percent"] is None else f"{row['percent']}%"
            cov_s = "n/a" if row["coverage"] is None else f"{int(row['coverage'] * 100)}%"
            add(f"| {d}. {row['name']} | {pct_s} | {row['scored']} of {row['applicable']} | {cov_s} |")
    add("")
    fails = [r for r in rs["items"] if r.get("gate") and r["status"] == "scored" and r["score"] < 2 and not r["excluded"]]
    if fails:
        add("**Gate failures** (a gate scored 0 or 1 caps the verdict at Needs work whatever the percentage):\n")
        for r in fails:
            add(f"- **{r['id']} {r['title']}.** {r['finding']}")
        add("")
    if rs.get("gate_unscored"):
        add("**Unverified gates** (the verdict stays Unverified, and no status line can be yes, until each is scored or recorded "
            f"as not applicable with a surface and reason): {', '.join(rs['gate_unscored'])}.\n")
    if rs.get("gate_na"):
        add("**Gates recorded as not applicable:**\n")
        for g in rs["gate_na"]:
            add(f"- {g['id']} on {g['surface']}: {g['reason']}")
        add("")
    if rs.get("questions"):
        add("**Questions that stop an item being scored** (answer them in the intake file):\n")
        for q in rs["questions"]:
            add(f"- {q['id']}{' (gate)' if q['gate'] else ''}: {q['ask']}")
        add("")
    scored = [r for r in rs["items"] if r["status"] == "scored" and not r["excluded"]]
    awaiting = [r for r in rs["items"] if r["status"] == "signals_only" and not r["excluded"] and "awaiting a person" in r.get("reason", "")]
    signals = [r for r in rs["items"] if r["status"] == "signals_only" and not r["excluded"] and "awaiting a person" not in r.get("reason", "")]
    unscored = [r for r in rs["items"] if r["status"] in ("not_assessed",) and not r["excluded"]]
    add(f"Of the applicable items, {len(scored)} were scored by a mechanical check, {len(signals)} have mechanical signals only "
        f"(a person or the judged pass must score them), and {len(unscored)} have no automatic check here. "
        "The percentage ignores items that were not scored, so it flatters a skill whose weak points need judgment.\n")
    if awaiting:
        add("**Model-judged scores awaiting your confirmation.** Each quote was checked against the skill text by a script, but the "
            "judgment is the model's. Confirm with `skill-analyzer score <run> --accept B1 --by <name>`, or set your own with `--set B1=1 --note \"why\"`.\n")
        add("| Item | Proposed | Why | Evidence |\n|---|---|---|---|")
        for r in awaiting:
            prop = r.get("proposed", r.get("score"))
            ev = "; ".join(r.get("evidence", [])[:2]).replace("|", "/")
            add(f"| {r['id']} {r['title'][:50]} | {'n/a' if prop is None else prop} | {r.get('finding', '')[:200].replace('|', '/')} | {ev[:240]} |")
        add("")
    if rs.get("decisions"):
        add("**Decisions already made by a person:** " + "; ".join(
            f"{d['id']} {d['action']}{'=' + str(d['score']) if d.get('score') is not None else ''} by {d.get('by')}" for d in rs["decisions"]) + "\n")
    if signals:
        add("<details><summary>Signals for items that need judgment</summary>\n")
        for r in signals:
            add(f"- {r['id']} {r['title']}: " + "; ".join(r["signals"][:3]))
        add("\n</details>\n")
    add("**What was read from the intake**\n")
    from .intake import summary
    add("| Question | Answer |\n|---|---|")
    for k, v in summary(it):
        add(f"| {k} | {v} |")
    add("")
    if rs.get("rubric_defects"):
        add("Problems found in the rubric file itself: " + "; ".join(rs["rubric_defects"]) + "\n")
    return L


def _rubric_delta(run: dict) -> list[str]:
    a, b = run.get("rubric"), run.get("rubric_revised")
    if not (a and b):
        return []
    old = {r["id"]: r for r in a["items"] if not r["excluded"] and r["status"] == "scored"}
    new = {r["id"]: r for r in b["items"] if not r["excluded"] and r["status"] == "scored"}
    common = sorted(set(old) & set(new))
    ch = [(i, old[i]["score"], new[i]["score"]) for i in common if old[i]["score"] != new[i]["score"]]
    L = ["## Rubric score after the revision\n"]
    pts_o = sum(old[i]["score"] * old[i]["weight"] for i in common)
    pts_n = sum(new[i]["score"] * new[i]["weight"] for i in common)
    mx = sum(3 * old[i]["weight"] for i in common) or 1
    L.append(f"Over the {len(common)} items scored both times: {100 * pts_o / mx:.1f}% before, {100 * pts_n / mx:.1f}% after.\n")
    if ch:
        L.append("| Item | Before | After |\n|---|---|---|")
        for i, o, n in ch:
            L.append(f"| {i} {old[i]['title'][:60]} | {o} | {n} |")
        L.append("")
    else:
        L.append("No item changed score.\n")
    return L


_IMP_WORDS = {"improved": "improved", "no_evidence_of_improvement": "no evidence of improvement", "regression_on_target": "WORSE than the original",
              "inconclusive": "inconclusive (more repetitions needed)", "no_room_to_improve": "no room to improve (the original already passes)",
              "not_testable": "could not be tested", "partly_shown": "shown for some fixes only", "not_shown": "not shown"}


def _improvement_section(eq: dict) -> list[str]:
    imp = eq.get("improvement")
    if not imp:
        return []
    L = ["### Did the added behavior change anything?\n",
         f"Overall: **{_IMP_WORDS.get(imp['overall'], imp['overall'])}**. Cases were written from the rubric text alone, so the edit "
         f"could not shape the test, and a gain counts only if it is at least {imp['thresholds']['min_gain']:.0%} of checks and "
         f"unlikely to be chance (p at most {imp['thresholds']['alpha']}).\n",
         "| Fix | Rubric item | Original | Revision | Gain | Result |\n|---|---|---|---|---|---|"]
    for t in imp["targets"]:
        L.append(f"| {t['rec']} | {t['rubric_id']} | {_fmt(t.get('old_mean'))} | {_fmt(t.get('new_mean'))} | "
                 f"{_fmt(t.get('gain'))} | {_IMP_WORDS.get(t['status'], t['status'])} |")
    L.append("")
    c = imp.get("cost")
    if c:
        L.append(f"Cost per run on the original cases: {c['ratio']:.2f}x the original (limit {c['limit']}x), "
                 f"{'**over the limit**' if c['exceeded'] else 'within the limit'}.\n")
    L.append(f"*{imp['caveat']}*\n")
    return L


_Q_WORDS = {"holds": "held", "drops": "DROPPED", "inconclusive": "inconclusive", "needs_human": "a person should look", "not_tested": "not tested"}


def _sweep_section(sw: dict | None) -> list[str]:
    if not sw:
        return []
    b = sw["baseline"]
    L = ["## Cheaper models\n",
         f"The original skill was run on the same cases on other model tiers and compared with the baseline ({b['tier'] or b['model']}). "
         "A tier counts as holding quality only if its pass rate is not lower than chance explains and no check that always passed got worse; "
         f"it is recommended only if it also costs at least 10% less per run. {sw['not_covered']}\n",
         "| Tier | Quality | Pass rate (baseline to tier) | Cost per run vs baseline | Runs | Recommended |\n|---|---|---|---|---|---|"]
    for r in sw["results"]:
        pr = r.get("pass_rate") or {}
        cr = f"{r['cost_ratio']:.2f}x" if r.get("cost_ratio") is not None else "n/a"
        L.append(f"| {r['tier']} | {_Q_WORDS.get(r['quality'], r['quality'])} | {_fmt(pr.get('baseline'))} to {_fmt(pr.get('tier'))} | {cr} | "
                 f"{r.get('runs', 0)} | {'yes' if r.get('recommended') else 'no'} |")
    L.append("")
    for r in sw["results"]:
        if r.get("note"):
            L.append(f"- {r['tier']}: {r['note']}")
    L.append("")
    return L


def build_report(run: dict) -> str:
    """`run` holds manifest, profile, plan, cost_card, recommendations, revision, equivalence (any may be None)."""
    m, prof, plan = run["manifest"], run["profile"], run.get("plan")
    card, recs, rev, eq = run.get("cost_card"), run.get("recommendations"), run.get("revision"), run.get("equivalence")
    L: list[str] = []
    add = L.append
    add(f"# Skill analysis: {m['skill_name']}\n")
    if eq:
        add(f"**Verdict on the revision: {eq['verdict'].upper().replace('_', ' ')}.** {eq['statement']}\n")
    elif recs:
        add(f"**Recommendation: {recs['decision']}.** {recs.get('decision_reason', '')} No revision has been verified yet.\n")
    add(f"*Source hash {m['source_hash'][:12]}. Figures are from synthetic test inputs. A passing result means no "
        "difference was found, not that none exists.*\n")

    if run.get("rubric"):
        L.extend(_rubric_section(run))

    add("## What the skill does\n")
    add(prof["purpose"]["text"] + ("  *(purpose could not be matched to the text; treat as unverified)*" if prof["purpose"].get("unverified") else "") + "\n")
    v = prof["verification"]
    add(f"The profile lists {len(prof['behavioral_contract'])} behavioral rules "
        f"({sum(1 for b in prof['behavioral_contract'] if b.get('testable'))} testable). Every cited quote was checked against the "
        f"skill text: {v['ok'] + v['relocated']} of {v['checked']} found"
        + (f", {len(prof.get('unverified_claims', []))} claims dropped as unverified" if prof.get("unverified_claims") else "") + ".\n")
    if prof.get("inconsistencies"):
        add("**Inconsistencies in the skill itself** (a person should decide which side is right):\n")
        for c in prof["inconsistencies"]:
            add(f"- {c['text']}")
        add("")

    lv = m["levels"]
    add("## What it costs\n")
    add(f"Always in context: **{lv['always_loaded_tokens']:,} tokens** (name and description). Each use adds the body, "
        f"**{lv['body_tokens']:,} tokens**, plus any reference files opened (**{lv['on_demand_tokens']:,} tokens** available). "
        f"Token method: {m.get('tokens_method')}.\n")
    if card:
        rt = card["runtime"]
        add(f"{rt['verdict']}\n")
        add("| | Without skill | With original skill |\n|---|---|---|")
        for label, key, nd in (("Tokens per run", "tokens", 0), ("Cost per run (USD)", "cost_usd", 3), ("Seconds", "seconds", 1),
                               ("Tool calls", "tool_calls", 1), ("Check pass rate (all assertions)", "pass_rate", 2),
                               ("Capability pass rate (the uplift figure)", "pass_rate_capability", 2),
                               ("Invariant pass rate (reported apart)", "pass_rate_invariant", 2)):
            ws, os_ = (rt.get('without_skill') or {}), (rt.get('old_skill') or {})
            if key in ("pass_rate_capability", "pass_rate_invariant") and not (ws.get("pass_rate_invariant") and os_.get("pass_rate_invariant")):
                continue          # no invariant assertions in this suite: the all-assertions row is the capability row
            add(f"| {label} | {_stat(ws.get(key), nd)} | {_stat(os_.get(key), nd)} |")
        add("")
        sat = rt.get("saturation")
        if sat:
            add(f"{sat['same_rate_in_both']} of {sat['capability_assertions']} capability checks ({int(sat['share'] * 100)}%) passed at the same rate with and without the skill, "
                "so they cannot show uplift. They stay in the figure: choosing checks by their outcome would inflate it.\n")
        add("Where the skill's own tokens go per use:\n")
        for d in card["drivers"]:
            add(f"- {d['driver']}: {d['tokens']:,} tokens ({d['share']:.0%})")
        add("")
        t = card.get("triggering")
        if t:
            o = t["overall"]
            add(f"Triggering on {o['n']} queries: precision {_fmt(o['precision'])}, recall {_fmt(o['recall'])}.\n")
    else:
        add("*No runtime measurement yet.*\n")

    if recs:
        add("## Recommendations\n")
        add(f"Decision: **{recs['decision']}**. {recs.get('decision_reason', '')}\n")
        if recs.get("ranked_by"):
            add(f"Ranked: {recs['ranked_by']}. Impact bands are never added together, because savings overlap. "
                "**Nothing has been rewritten.** Choose the fixes you want; the analyzer drafts only those.\n")
        status = {s["id"]: s for s in (eq or {}).get("recommendation_status", [])}
        applied = set((rev or {}).get("applied", []))
        for r in recs["recommendations"]:
            tag = "drafted" if r["id"] in applied else ("needs a person" if not r.get("draftable") else "can be drafted on request")
            st = status.get(r["id"])
            if st:
                tag += f", {st['status']} by tests"
            if r.get("class") == "improving":
                tag += ", adds behavior" + (f", result: {r['improvement_status'].replace('_', ' ')}" if r.get("improvement_status") else "")
            add(f"### {r['id']}: {r['type'].replace('_', ' ')} ({r['risk']} risk, {tag})\n")
            lines = r["target"].get("lines")
            add(f"`{r['target']['file']}`{' lines ' + '-'.join(map(str, lines)) if lines else ''}\n")
            add(r["rationale"] + "\n")
            rb = r.get("rubric")
            if rb:
                imp, eff = r.get("impact") or {}, r.get("effort") or {}
                add(f"**Rubric {rb['id']}, {rb['title']}** (weight {rb['weight']}{', gate' if rb['gate'] else ''}; score {rb['score_current']} now, "
                    f"target {rb['score_target']}). Impact: {imp.get('band', 'n/a')} **[{imp.get('label_detail') or imp.get('label', '?')}]**, confidence {imp.get('confidence', '?')}. "
                    f"Assumption: {imp.get('assumption', 'none stated')} Effort: {eff.get('label', 'unknown')} (estimate).\n")
                ev = [e for e in r.get("evidence_refs", []) if not e.startswith("rubric:")]
                if ev and r.get("source") == "rubric":
                    add("Evidence: " + "; ".join(e.replace("`", "'")[:160] for e in ev[:4]) + "\n")
            elif r.get("source") != "rubric":
                add("*Analyzer finding, not tied to a failing rubric item.*\n")
            if r.get("risk_note"):
                add(f"*{r['risk_note']}*\n")
            cd = r.get("expected_cost_delta") or {}
            if cd.get("static_tokens"):
                add(f"Expected saving: about {cd['static_tokens']:,} tokens ({cd['basis']}).\n")
            if r.get("contract_ids_touched"):
                add(f"Rules touched: {', '.join(r['contract_ids_touched'])}. Tests that must pass: {', '.join(r['required_tests'][:6])}.\n")
            if r.get("diff"):
                add("```diff\n" + r["diff"].rstrip() + "\n```\n")

    if rev and rev.get("checks"):
        c = rev["checks"]
        add("## The drafted revision\n")
        t = c["tokens"]
        add(f"Per-use tokens {c['per_use_tokens']['before']:,} to {c['per_use_tokens']['after']:,}; always-loaded "
            f"{t['always_loaded_tokens']['before']:,} to {t['always_loaded_tokens']['after']:,}. Structure check: "
            f"{'passed' if c['passed_structure'] else 'FAILED'}. "
            f"Contract quotes still present word for word: {c['contract_retention']['retained_rate']:.0%}.\n")
        for q in c["contract_retention"]["missing_quotes"][:8]:
            add(f"- {q['contract_id']}: wording no longer present: \"{q['quote']}\"")
        if rev.get("rejected"):
            add("\nEdits that could not be applied: " + "; ".join(f"{x['rec']} ({x['reason']})" for x in rev["rejected"]) + "\n")

    L.extend(_rubric_delta(run))
    L.extend(_sweep_section(run.get("sweep")))

    if eq:
        add("## Verification\n")
        for name, r in eq["rule"].items():
            add(f"- **{name.replace('_', ' ')}**: {r['status']}")
        add("")
        if eq["assertion_regressions"]:
            add("Assertions that got worse beyond chance:\n")
            for a in eq["assertion_regressions"]:
                add(f"- {a['id']} ({a['contract_id']}): {a['old']} to {a['new']}, p={a['p_value']}. {a['text']}")
            add("")
        if eq.get("invariant_failures"):
            add("**Invariant failures (these block release):**\n")
            for a in eq["invariant_failures"]:
                add(f"- {a['id']} ({a['invariant_class']}, {a['contract_id']}): {a['old']} to {a['new']}. {a['text']}")
            add("")
        if eq.get("invariants_failing_in_original"):
            add("**The original skill fails these invariants** (a finding about the original, not charged to the revision):\n")
            for a in eq["invariants_failing_in_original"]:
                add(f"- {a['id']} ({a['invariant_class']}, {a['contract_id']}): {a['old']} passed in the original. {a['text']}")
            add("")
        watch = eq["rule"].get("stable_assertions_still_pass", {}).get("watch") or []
        if watch:
            add("Watch list (worse than chance usually allows, not provably a regression; review these outputs):\n")
            for a in watch:
                add(f"- {a['id']}: {a['old']} to {a['new']}, p={a['p_value']}. {a['text']}")
            add("")
        if eq.get("baseline_failing_assertions"):
            add("**The original skill fails these checks every time.** Either the skill falls short of its own rule or the check is "
                "wrong; a person should decide which:\n")
            for a in eq["baseline_failing_assertions"]:
                add(f"- {a['id']} ({a['contract_id']}): {a['text']}")
            add("")
        if eq.get("cost_delta"):
            add(f"Cost change measured on the revision: {json.dumps(eq['cost_delta'])}\n")
        L.extend(_improvement_section(eq))

    add("## What a person needs to do\n")
    todo = []
    if eq and eq["verdict"] == "needs_human":
        todo.append("Review `verify/review_packet.md` and fill in `verify/human_review.json`.")
    if run.get("rubric") and any("awaiting a person" in r.get("reason", "") for r in run["rubric"]["items"]):
        todo.append("Confirm or change the model-judged rubric scores listed under Rubric review (`skill-analyzer score`). Until you do they do not count toward the verdict.")
    if run.get("rubric") and run["rubric"].get("questions"):
        todo.append("Answer the open questions listed under Rubric review so those items can be scored.")
    if run.get("intake") and not run["intake"].get("confirmed"):
        todo.append("Check the pre-filled intake answers (connectors, subagents, chained skills) and set confirmed: true.")
    if recs and not rev and any(r.get("draftable") for r in recs["recommendations"]):
        todo.append("Choose which recommendations to apply, then run `skill-analyzer draft <run> --select REC-001,...`. Nothing is drafted until you do.")
    if recs and any(not r.get("draftable") for r in recs["recommendations"]):
        todo.append("Decide the recommendations marked 'needs a person'; the analyzer drafts nothing for them.")
    if eq and eq.get("baseline_failing_assertions"):
        todo.append("Look at the checks the original always fails.")
    if eq and eq["verdict"] == "pass":
        todo.append("Approve the revision with `skill-analyzer approve`, or reject it.")
    if not eq and rev and rev.get("applied"):
        todo.append("Run `skill-analyzer verify` to test the drafted revision against the original.")
    for t in todo or ["Nothing outstanding."]:
        add(f"- {t}")
    add("")
    if plan and plan.get("held_for_fixture"):
        add(f"Cases held back until someone supplies a real file: {', '.join(plan['held_for_fixture'])}.\n")
    if plan and plan.get("held_for_standin"):
        add(f"Cases held back because they use a connector and have no recorded stand-in: {', '.join(plan['held_for_standin'])}. "
            "Add a stand-in to the case, or ask the AI Governance Board to clear the skill for live connector runs.\n")
    if card:
        add("## Limits of these measurements\n")
        for lim in card["measurement"]["limitations"]:
            add(f"- {lim}")
        add(f"- Spend for this analysis: ${card['measurement']['spend_usd']:.2f}.")
    if run.get("limits"):
        add("\n## What this test setup cannot show\n")
        for l in run["limits"]:
            add(f"- **{l['title']}** ({'strengthens' if l['kind'] == 'strength' else 'weakens'} {', '.join(l['affects'])}): {l['tech']}")
    return "\n".join(L) + "\n"


def write_report(run_dir: Path, run: dict) -> Path:
    path = run_dir / "report.md"
    path.write_text(build_report(run), encoding="utf-8")
    summary = {"skill": run["manifest"]["skill_name"], "verdict": (run.get("equivalence") or {}).get("verdict"),
               "decision": (run.get("recommendations") or {}).get("decision"),
               "recommendations": len((run.get("recommendations") or {}).get("recommendations", [])),
               "source_hash": run["manifest"]["source_hash"]}
    (run_dir / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    try:                      # the plain-language check-up must never be the reason a report fails to save
        from .checkup import write_checkup
        write_checkup(run_dir, run)
    except Exception as e:    # noqa: BLE001
        (run_dir / "checkup_error.txt").write_text(f"{type(e).__name__}: {e}", encoding="utf-8")
    return path
