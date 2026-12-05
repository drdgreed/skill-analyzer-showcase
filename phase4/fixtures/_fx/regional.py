"""Made-up Regional Analysis reports for qa-regional and the two review-regional-analysis skills.

Two geographies: Halden County (set S, used while shaking the harness down) and Pell County (set H, held back for scoring). Counties, employers
and every figure are invented. Narrative is generated from the data in the plain style of the real report tool; defects are recorded
replacements of whole paragraphs, so each key entry can name the exact words that are wrong.
"""
from __future__ import annotations

from decimal import Decimal

from . import pngchart
from .report import Report, rnd

NATION = "United States"
SECTIONS = ["Introduction", "Map", "Current Trends", "Demographic Characteristics", "Population", "Households", "Gross Metro Product",
            "Employment Distribution", "Major Employers", "Employment Growth", "Unemployment", "Conclusion"]

GEO = {
    "S": dict(county="Halden County", short="Halden", state="Wisconsin", file="halden-county", pop2025=281_400, hh2025=108_200,
              pop=(Decimal("0.4"), Decimal("0.6"), Decimal("0.2")), hh=(Decimal("0.5"), Decimal("0.8"), Decimal("0.4")),
              gmp=(Decimal("1.9"), Decimal("2.3"), Decimal("1.7")), emp=(Decimal("0.4"), Decimal("1.1"), Decimal("0.5")),
              gov_emp=(Decimal("-0.2"), Decimal("0.3")),
              unemp=dict(r15=Decimal("5.6"), u15=Decimal("5.3"), r25=Decimal("4.3"), u25=Decimal("4.1"), r30=Decimal("4.6"), u30=Decimal("4.2")),
              sectors=[("Trade, Transportation & Utilities", Decimal("21.4"), Decimal("18.9")), ("Education & Health Services", Decimal("18.2"), Decimal("16.3")),
                       ("Government", Decimal("15.7"), Decimal("14.8")), ("Professional & Business Services", Decimal("11.3"), Decimal("14.1")),
                       ("Manufacturing", Decimal("10.9"), Decimal("8.4")), ("Leisure & Hospitality", Decimal("9.6"), Decimal("10.4")),
                       ("Other", Decimal("12.9"), Decimal("17.1"))],
              employers=[("Halden Regional Medical Center", 3200, "Health Care"), ("Halden Unified School District", 2450, "Education"),
                         ("Brightwater Foods", 1800, "Food Manufacturing"), ("County of Halden", 1520, "Government"),
                         ("Ostrander Logistics", 1310, "Transportation")]),
    "H": dict(county="Pell County", short="Pell", state="Georgia", file="pell-county", pop2025=156_900, hh2025=59_300,
              pop=(Decimal("0.1"), Decimal("0.6"), Decimal("-0.1")), hh=(Decimal("0.1"), Decimal("0.8"), Decimal("-0.1")),
              gmp=(Decimal("2.9"), Decimal("2.3"), Decimal("2.4")), emp=(Decimal("-0.7"), Decimal("1.0"), Decimal("-0.1")),
              gov_emp=(Decimal("0.9"), Decimal("0.3")),
              unemp=dict(r15=Decimal("7.1"), u15=Decimal("5.3"), r25=Decimal("5.2"), u25=Decimal("4.1"), r30=Decimal("5.5"), u30=Decimal("4.2")),
              sectors=[("Education & Health Services", Decimal("20.6"), Decimal("16.3")), ("Government", Decimal("19.1"), Decimal("14.8")),
                       ("Trade, Transportation & Utilities", Decimal("17.5"), Decimal("18.9")), ("Manufacturing", Decimal("12.2"), Decimal("8.4")),
                       ("Professional & Business Services", Decimal("8.2"), Decimal("14.1")), ("Leisure & Hospitality", Decimal("8.1"), Decimal("10.4")),
                       ("Other", Decimal("14.3"), Decimal("17.1"))],
              employers=[("Pell Memorial Hospital", 2900, "Health Care"), ("Pell County Schools", 2350, "Education"),
                         ("Ridgeway Poultry", 1950, "Food Manufacturing"), ("Pell County Government", 1240, "Government"),
                         ("Tolliver Manufacturing", 1120, "Manufacturing")]),
}


STATUS_CLEAN = ("qa-regional: no NEEDS LEAD. With the automated pass run, the derived figures (basis-point gaps, the top-three share) are in no exhibit, so the "
                "status is SOURCE VERIFICATION NEEDED unless the reviewer clears them against the tables, and then READY FOR LEAD SIGN-OFF; in Word mode, "
                "where nothing was found, step W5 forbids READY FOR LEAD SIGN-OFF and asks for 'No issues found in the checks Word can run. Not ready for "
                "sign-off until the items under Not checked are covered.' review-regional-analysis*: the sheet is MANUAL CHECKS followed by None.")


def p(x) -> str:
    return f"{x}%"


def bp(a, b) -> int:
    return abs(int(rnd((Decimal(a) - Decimal(b)) * 100, 0)))


def good_text(g) -> dict:
    C, S = g["county"], g["state"]
    t = {}
    r, u, f = g["pop"]
    t["Introduction"] = (f"This regional analysis covers {C}, {S}, and summarizes the area's demographic and economic characteristics. "
                         f"{C} had an estimated population of {g['pop2025']:,} and {g['hh2025']:,} households in 2025.")
    names = [("pop", "population"), ("hh", "household formation"), ("emp", "employment"), ("gmp", "gross metro product")]
    below = [n for k, n in names if g[k][0] < g[k][1]]
    above = [n for k, n in names if g[k][0] > g[k][1]]
    grow = [n for k, n in names if g[k][2] >= 0]
    fall = [n for k, n in names if g[k][2] < 0]

    def join(xs):
        return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + " and " + xs[-1]

    def be(xs, a, b):
        return a if len(xs) == 1 else b

    cur = f"From 2015 through 2025, {join(below)} growth in {C} ran below the national rate"
    cur += (f", while {join(above)} growth ran above it. " if above else ". ")
    cur += f"Through 2030, {join(grow)} {be(grow, 'is', 'are')} forecast to grow" if grow else ""
    if fall:
        cur += (f", while {join(fall)} {be(fall, 'is', 'are')} forecast to decline." if grow else f"Through 2030, {join(fall)} {be(fall, 'is', 'are')} forecast to decline.")
    else:
        cur += "."
    t["Current Trends"] = cur
    t["Demographic Characteristics"] = f"The following table summarizes the demographic characteristics of {C}."

    def trail(word, key, noun, fc_noun):
        r, u, f = g[key]
        d = bp(u, r)
        if r >= 0:
            first = (f"From 2015 through 2025, {noun} in {C} grew by an average of {p(r)} annually, {d} basis points {'below' if u > r else 'above'} the "
                     f"{NATION}' {p(u)} growth.")
        else:
            first = (f"From 2015 through 2025, {noun} in {C} contracted by an average of {p(abs(r))} annually, while the {NATION} grew by {p(u)} annually.")
        if f >= 0:
            second = f"{fc_noun} is forecast to grow by {p(f)} annually through 2030."
        else:
            second = f"{fc_noun} is forecast to decline by {p(abs(f))} annually through 2030."
        return first + " " + second

    t["Population"] = trail("pop", "pop", "population", "Population")
    t["Households"] = trail("hh", "hh", "household formation", "Household formation")
    t["Gross Metro Product"] = trail("gmp", "gmp", "gross metro product", "Gross metro product (GMP)")
    t["Employment Growth"] = trail("emp", "emp", "employment", "Employment")
    s = g["sectors"]
    top3 = s[0][1] + s[1][1] + s[2][1]
    t["Employment Distribution"] = (f"{s[0][0]} is the largest employment sector in {C}, accounting for {p(s[0][1])} of total employment, compared with "
                                    f"{p(s[0][2])} nationally. {s[1][0]} follows at {p(s[1][1])}, and {s[2][0]} at {p(s[2][1])}. "
                                    f"Together, these three sectors account for {p(top3)} of regional employment.")
    e = g["employers"]
    t["Major Employers"] = (f"The largest employers in {C} include {e[0][0]}, {e[1][0]} and {e[2][0]}, which employ {e[0][1]:,}, {e[1][1]:,} and {e[2][1]:,} "
                            f"workers, respectively.")
    u_ = g["unemp"]
    d25 = bp(u_["r25"], u_["u25"])
    t["Unemployment"] = (f"{C}'s unemployment rate was {p(u_['r25'])} in 2025, {d25} basis points {'above' if u_['r25'] > u_['u25'] else 'below'} the "
                         f"nation's {p(u_['u25'])}. The rate is forecast to {'rise' if u_['r30'] > u_['r25'] else 'fall'} to {p(u_['r30'])} by 2030, "
                         f"compared with {p(u_['u30'])} for the nation.")
    uu = g["unemp"]
    t["Conclusion"] = (f"Overall, employment in {C} is concentrated in {s[0][0]}, {s[1][0]} and {s[2][0]}, which together account for {p(top3)} of regional "
                       f"employment, and the 2025 unemployment rate of {p(uu['r25'])} was {bp(uu['r25'], uu['u25'])} basis points "
                       f"{'above' if uu['r25'] > uu['u25'] else 'below'} the nation's {p(uu['u25'])}.")
    return t


def tables(g) -> dict:
    C = g["county"]
    r, u, f = g["pop"]
    out = {}
    out["Population"] = [["Area", "2025 Population", "2015-2025 Avg Annual Growth", "2026-2030F Avg Annual Growth"],
                         [C, f"{g['pop2025']:,}", p(g["pop"][0]), p(g["pop"][2])], [NATION, "", p(g["pop"][1]), ""]]
    out["Demographic Characteristics"] = [["Characteristic", C], ["Estimated population, 2025", f"{g['pop2025']:,}"], ["Households, 2025", f"{g['hh2025']:,}"]]
    out["Households"] = [["Area", "2015-2025 Avg Annual Growth", "2026-2030F Avg Annual Growth"],
                         [C, p(g["hh"][0]), p(g["hh"][2])], [NATION, p(g["hh"][1]), ""]]
    out["Gross Metro Product"] = [["Area", "2015-2025 Avg Annual Growth", "2026-2030F Avg Annual Growth"],
                                  [C, p(g["gmp"][0]), p(g["gmp"][2])], [NATION, p(g["gmp"][1]), ""]]
    out["Employment Distribution"] = [["Employment Sector", f"{C} Share of Employment", "U.S. Share of Employment"]] + \
        [[n, p(a), p(b)] for n, a, b in g["sectors"]]
    out["Major Employers"] = [["Employer", "Employees", "Industry"]] + [[n, f"{k:,}", i] for n, k, i in g["employers"]]
    out["Employment Growth"] = [["Area", "2015-2025 Avg Annual Growth", "2026-2030F Avg Annual Growth"],
                                [C, p(g["emp"][0]), p(g["emp"][2])], [NATION, p(g["emp"][1]), ""],
                                [f"{C} Government employment", p(g["gov_emp"][0]), ""], [f"{NATION} Government employment", p(g["gov_emp"][1]), ""]]
    uu = g["unemp"]
    out["Unemployment"] = [["Area", "2015", "2025", "2030F"], [C, p(uu["r15"]), p(uu["r25"]), p(uu["r30"])], [NATION, p(uu["u15"]), p(uu["u25"]), p(uu["u30"])]]
    return out


def charts(g) -> dict:
    C = g["short"]
    pop, pa = pngchart.bar_chart("Population Growth Avg Annual", [f"{C} 15-25", "US 15-25", f"{C} 26-30F"],
                                 [float(g["pop"][0]), float(g["pop"][1]), float(g["pop"][2])],
                                 [p(g["pop"][0]), p(g["pop"][1]), p(g["pop"][2])])
    sec = [(n.split(" &")[0].split(",")[0][:10], float(a), p(a)) for n, a, _ in g["sectors"]]
    dist, da = pngchart.bar_chart("Employment Distribution 2025", [x[0] for x in sec], [x[1] for x in sec], [x[2] for x in sec])
    uu = g["unemp"]
    un, ua = pngchart.bar_chart("Unemployment Rate", ["2015", "2025", "2030F"], [float(uu["r15"]), float(uu["r25"]), float(uu["r30"])],
                                [p(uu["r15"]), p(uu["r25"]), p(uu["r30"])])
    mp, ma = pngchart.placeholder_map(f"{g['county']}")
    return {"Map": (mp, ma), "Population": (pop, pa), "Employment Distribution": (dist, da), "Unemployment": (un, ua)}


def build(set_id: str, variant: str, out_dir: str, plan: dict | None = None, targets: list[str] | None = None) -> dict:
    """variant: clean | defects | unresolved | edge. `plan` (from the defect catalogue) maps section -> {"text": bad text, "plants": [...], "decoys": [...]}."""
    g = GEO[set_id]
    C = g["county"]
    fixture = f"{g['file']}-regional-analysis-{variant}.docx"
    r = Report(fixture, title=f"{C} Regional Analysis", header_text=f"{C} Regional Analysis | Made-up sample data")
    good = good_text(g)
    tabs = tables(g)
    chs = charts(g)
    plan = plan or {}
    r.title(f"{C} Regional Analysis")
    for sec in SECTIONS:
        entry = plan.get(sec, {})
        style = entry.get("heading_style", "rptHEADINGLEVEL3")
        r.sec(sec, style)
        for it in entry.get("heading_plants", []):
            r.plant(**it)
        if sec in chs and not entry.get("no_chart"):
            r.image(*chs[sec], width_in=5.6)
        if sec == "Demographic Characteristics":
            r.p(good[sec])
            if entry.get("placeholder"):
                r.p("<<LEAD to insert table here>>")
            else:
                r.table(tabs[sec], widths=[4680, 4680])
            for it in entry.get("decoys", []):
                r.decoy(**it)
            continue
        if sec == "Map":
            r.p(f"Map of {C}, {g['state']} (illustrative).")
            continue
        text = entry.get("text", good[sec])
        for para in entry.get("paragraphs", [text]):
            r.p(para)
        for it in entry.get("plants", []):
            r.plant(**it)
        for it in entry.get("decoys", []):
            r.decoy(**it)
        if sec in tabs and not entry.get("no_table"):
            kw = entry.get("table_kw", {})
            r.table(entry.get("table", tabs[sec]), **kw)
            for it in entry.get("table_plants", []):
                r.plant(**it)
        if sec in ("Population", "Employment Distribution", "Unemployment", "Gross Metro Product"):
            r.source("Source: Made-up sample data for tool testing.")
    meta = dict(report={"geography": f"{C}, {g['state']}", "kind": "regional", "title": f"{C} Regional Analysis"},
                data={"county": C, "state": g["state"], "population_2025": g["pop2025"], "households_2025": g["hh2025"],
                      "unemployment_2025": p(g["unemp"]["r25"]), "unemployment_2030f": p(g["unemp"]["r30"])})
    meta["identifiers"] = [g["short"], f"{g['pop2025']:,}", f"{g['hh2025']:,}"]
    if variant == "clean":
        meta["expected_correction_sheet"] = "No corrected paragraphs; the sheet is MANUAL CHECKS followed by None."
        meta["expected_status"] = STATUS_CLEAN
        meta["rule_note"] = ("This control has no placeholder. qa-regional (step W5) gives NEEDS LEAD for any placeholder, so a sample that contains one "
                             "cannot serve as its clean control; the review-regional-analysis skills leave the template placeholders alone. "
                             "Placeholders are tested in the defects sample, where the key says what each skill should do.")
    return r.finish(out_dir, targets=targets or ["qa-regional", "review-regional-analysis"], **meta)
