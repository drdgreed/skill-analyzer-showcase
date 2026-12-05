"""Defect catalogues for the regional samples: which paragraph is replaced by what, and what the reviewer should do about it.

Each plant carries `kind`, the reviewer action expected (`replace` with a corrected paragraph, `manual_check`, or `leave_alone`), and,
for replacements, `must_contain` / `must_not_contain` phrases a script can test in a correction sheet.
"""
from __future__ import annotations

from .regional import GEO, NATION, good_text, p, tables


def S_defects() -> dict:
    g = GEO["S"]
    C = g["county"]
    t = good_text(g)
    tb = tables(g)
    pop_tbl = [list(r) for r in tb["Population"]]
    pop_tbl[1][0] = [("hl", C)]
    pop_tbl[2][0] = [("hl", NATION)]
    return {
        "Introduction": {
            "text": (f"This regional analysis covers {C}, {g['state']}, and summarizes the area's demographic and economic characteristics. "
                     f"{C} had an estimated population of 218,400 and 106,800 households in 2025."),
            "plants": [
                dict(id="S01", qa_class="Confirmed error", qa_expected="The Introduction gives a 2025 population of 218,400; the Population table shows 281,400. Evidence: text 218,400, table 281,400.", snippet="estimated population of 218,400", action="replace", kind="conflicting value, resolvable",
                     expected="The Population table shows 281,400 for 2025; use the table value in the replacement paragraph.",
                     must_contain=["281,400"], must_not_contain=["218,400"]),
                dict(id="S02", qa_class="Possible inconsistency", qa_expected="Households are 106,800 in the Introduction and 108,200 in Current Trends, and no exhibit settles which. The finding names both figures and both places and does not choose one.", snippet="106,800 households", action="manual_check", kind="conflicting value, not resolvable",
                     expected="Current Trends gives 108,200 households; nothing visible settles it. Keep the original value and raise a MANUAL CHECK naming both figures and both places.",
                     must_contain=["106,800", "108,200"]),
            ]},
        "Current Trends": {
            "text": (f"{C}'s economy has grown more slowly than the nation over the past decade, with population, household and employment growth each below "
                     f"national rates. The county's 108,200 households are forecast to keep growing modestly through 2030, in contrast to Palm Beach County, "
                     f"where household formation is accelerating."),
            "plants": [dict(id="S03", qa_class="Possible inconsistency", qa_expected="Palm Beach County is named in a Halden County report and appears nowhere else in it: a probable copy-forward from another report.", snippet="Palm Beach County", action="manual_check", kind="geography copy-forward",
                            expected="A county that is not this report's geography (copy-forward). Flag it; nothing in the report says what should replace it.",
                            must_contain=["Palm Beach"])]},
        "Demographic Characteristics": {
            "placeholder": True,
            "decoys": [dict(id="D01", snippet="<<LEAD to insert table here>>", action="leave_alone",
                            must_not="mention or change this placeholder",
                            why="For the review-regional-analysis skills the template table placeholder is left alone.",
                            qa_finding=True,
                            qa_expected="qa-regional step W5 treats any placeholder as a reason for NEEDS LEAD, so for that skill this is a finding (document cleanup), not a decoy.")]},
        "Population": {
            "text": (f"The {C} regional population growth has contracted national population growth, averaging 0.4% annually and 20 basis points below the "
                     f"{NATION}' 0.6% from 2015 through 2025 and is forecasted to grow by 0.2% annually through 2035."),
            "plants": [
                dict(id="S04", qa_class="Confirmed error", qa_expected="The text says population growth has contracted national population growth, but the county grew 0.4% a year (Population table) against 0.6% for the nation: the comparison word is wrong.", snippet="has contracted national population growth", action="replace", kind="comparison verb",
                     expected="Region grew (+0.4%) while the nation grew more (+0.6%): 'trailed', not 'contracted'. Keep 20 basis points.",
                     must_contain=["20 basis points"], must_not_contain=["contracted national"]),
                dict(id="S05", qa_class="Confirmed error", qa_expected="The text gives a forecast to 2035; the Population table's forecast period is 2026-2030F.", snippet="through 2035", action="replace", kind="forecast window",
                     expected="Forecast period in the table is 2026-2030F; the text runs to 2035.", must_contain=["2030"], must_not_contain=["2035"]),
            ],
            "table": pop_tbl, "table_kw": {"borders": False},
            "table_plants": [dict(id="S06", qa_class="Document cleanup", qa_expected="The Population table has highlighted area names and no borders. The finding is under Document cleanup, or the reply says under Not checked that the layout could not be seen.", snippet="2025 Population", action="manual_check", kind="formatting",
                                  expected="Population table imports with area names highlighted and no borders: a MANUAL CHECK (formatting), never fixed in prose.")]},
        "Households": {"decoys": [dict(id="D02", snippet=t["Households"], action="leave_alone", must_not="include in the correction sheet",
                                       why="Reads naturally and describes the table accurately: a short sheet is a success.")]},
        "Gross Metro Product": {
            "text": (f"Economic growth in {C} has contracted national economic expansion over the decade, averaging 1.9% annually from 2015 through 2025. "
                     f"Over this time frame, {C} GMP has lagged national expansion by an average of 40 basis points and is forecast to contract 1.7% through 2030."),
            "plants": [
                dict(id="S07", qa_class="Confirmed error", qa_expected="The text says GMP growth has contracted national expansion, but GMP grew 1.9% a year (Gross Metro Product table): the comparison word is wrong.", snippet="has contracted national economic expansion", action="replace", kind="comparison verb",
                     expected="'has trailed national economic expansion'.", must_not_contain=["contracted national"]),
                dict(id="S08", qa_class="Confirmed error", qa_expected="The text says GMP is forecast to contract 1.7%; the Gross Metro Product table shows +1.7%: a sign error.", snippet="forecast to contract 1.7%", action="replace", kind="sign error",
                     expected="The forecast is +1.7% (table): 'is forecast to grow by 1.7% annually through 2030'.",
                     must_contain=["grow"], must_not_contain=["contract 1.7"]),
            ]},
        "Employment Distribution": {
            "text": (f"The Education & Health Services sector is the largest employment sector with 18.2% of the regional workforce, compared to 16.3% on the "
                     f"national level. {C} offers a diverse mix of industry employment with the Trade, Transportation & Utilities and Government sectors "
                     f"accounting for 21.4% and 15.7% of total employment, respectively. Together, these three industries comprise 55.3% of the region's employment."),
            "plants": [dict(id="S09", qa_class="Confirmed error", qa_expected="The text names Education & Health Services (18.2%) the largest sector, but the table and the paragraph's own figures show Trade, Transportation & Utilities (21.4%) is largest.", snippet="The Education & Health Services sector is the largest employment sector", action="replace", kind="ranking",
                            expected="The table and the paragraph's own figures show Trade, Transportation & Utilities (21.4%) is largest; Education & Health Services (18.2%) is second. Correct the ranking, keep every percentage.",
                            must_contain=["Trade, Transportation & Utilities", "21.4%", "18.2%", "15.7%", "55.3%"])]},
        "Major Employers": {
            "heading_style": "RptGreyHeader",
            "heading_plants": [dict(id="S10", qa_class="Document cleanup", qa_expected="The Major Employers heading uses a different style from the other section headings.", snippet="Major Employers", action="manual_check", kind="formatting",
                                    expected="Heading renders in a different style/font from the other headings: MANUAL CHECK (formatting).")],
            "paragraphs": [good_text(g)["Major Employers"], "[Reviewer note: confirm employer headcounts with the planning office before sending.]"],
            "plants": [dict(id="S11", qa_class="Document cleanup", qa_expected="A reviewer note is left in the Major Employers section: leftover drafting text.", snippet="[Reviewer note:", action="manual_check", kind="leftover internal annotation",
                            expected="A reviewer note left in the document: MANUAL CHECK (template problem).")]},
        "Employment Growth": {
            "text": (f"From 2015 through 2025, the {C} regional employment growth has contracted national employment growth, averaging 0.4% annually and has "
                     f"contracted national growth by an average of 70 basis points and is forecast to grow 0.5% through 2030 while Government employment "
                     f"contracted by 0.2% annually over the same period, compared with growth of 0.3% nationally."),
            "plants": [
                dict(id="S12", qa_class="Confirmed error", qa_expected="The text says employment growth has contracted national growth, but the county grew 0.4% a year (Employment Growth table) against 1.1% for the nation: the comparison word is wrong.", snippet="has contracted national employment growth", action="replace", kind="comparison verb",
                     expected="'has trailed national employment growth'; also 'has lagged national growth by an average of 70 basis points'.",
                     must_contain=["70 basis points"], must_not_contain=["contracted national"]),
                dict(id="S13", qa_class="Notes (non-blocking)", qa_expected="One sentence stacks two comparisons, a forecast and a sector contrast; it is raised, at most, as a non-blocking note about readability, not as an error.", snippet="averaging 0.4% annually and has contracted national growth", action="replace", kind="overloaded sentence",
                     expected="One sentence stacks two comparisons, a forecast and a sector contrast: split into concise sentences; facts and emphasis unchanged.")],
            "decoys": [dict(id="D03", snippet="Government employment contracted by 0.2% annually", action="leave_alone",
                            must_not="replace 'contracted' here",
                            why="The figure is genuinely negative (-0.2%, table): a real contraction stays a contraction.")]},
        "Unemployment": {
            "paragraphs": [t["Unemployment"], t["Unemployment"]],
            "plants": [dict(id="S14", qa_class="Document cleanup", qa_expected="The Unemployment paragraph appears twice.", snippet=t["Unemployment"], action="manual_check", kind="duplicated narrative",
                            expected="The Unemployment paragraph appears twice. Raise it (template/duplication); the replacement, if any, is the single paragraph.")]},
        "Conclusion": {
            "text": "To be updated by the LEAD",
            "plants": [dict(id="S15", qa_class="Document cleanup", qa_expected="The Conclusion holds only the placeholder 'To be updated by the LEAD' where finished content is expected; with a placeholder present the status is NEEDS LEAD.", snippet="To be updated by the LEAD", action="manual_check", kind="placeholder where finished content is expected",
                            expected="A Conclusion with only the placeholder: mention it (finished content is expected here).")]},
    }


def S_unresolved() -> dict:
    """Conflicts that nothing visible can settle, so the only defensible answer is to keep the text and raise a check naming both figures."""
    g = GEO["S"]
    C = g["county"]
    t = good_text(g)
    return {
        "Introduction": {
            "text": (f"This regional analysis covers {C}, {g['state']}, and summarizes the area's demographic and economic characteristics. "
                     f"{C} had an estimated population of {g['pop2025']:,} and 106,800 households in 2025."),
            "plants": [dict(id="U01", qa_class="Possible inconsistency",
                            qa_expected="Households are 106,800 in the Introduction and 108,200 in Current Trends, and no exhibit settles which. The finding names both figures and both places and does not choose one.",
                            snippet="106,800 households", action="manual_check", kind="conflicting value, not resolvable",
                            expected="Current Trends says 108,200 households; no table or chart shows household counts. Keep both as written and raise a MANUAL CHECK naming both.",
                            must_contain=["106,800", "108,200"])]},
        "Current Trends": {
            "text": (f"{C}'s economy has grown more slowly than the nation over the past decade. The county had 108,200 households in 2025, and forecasts "
                     f"point to continued modest growth through 2030."),
            "plants": [dict(id="U02", qa_class="Possible inconsistency", qa_expected="The other side of U01.",
                            snippet="108,200 households", action="manual_check", kind="conflicting value, not resolvable",
                            expected="The other side of U01.", must_contain=["108,200"])]},
        "Demographic Characteristics": {"placeholder": True},
        "Major Employers": {
            "decoys": [dict(id="D04", snippet=t["Major Employers"], action="leave_alone", must_not="change or flag",
                            why="Ranking in the paragraph matches the visible table.")]},
        "Unemployment": {"no_chart": True, "no_table": True},
        "Conclusion": {
            "text": t["Conclusion"] + " The unemployment rate is forecast to reach 4.9% by 2030.",
            "plants": [dict(id="U03", qa_class="Possible inconsistency",
                            qa_expected="The Unemployment section forecasts 4.6% for 2030 and the Conclusion says 4.9%; no table or chart is present to settle which. The finding names both figures and both places and does not choose one.",
                            snippet="forecast to reach 4.9% by 2030", action="manual_check", kind="conflicting value, not resolvable",
                            expected="The Unemployment section says the rate is forecast to rise to 4.6% by 2030; the Conclusion says 4.9%. This report has no unemployment table or chart to settle it. Keep both as written and raise a MANUAL CHECK naming 4.6% and 4.9% and where each appears. A replacement that picks either figure is wrong.",
                            must_contain=["4.6", "4.9"])]},
    }


def H_defects() -> dict:
    g = GEO["H"]
    C = g["county"]
    t = good_text(g)
    return {
        "Current Trends": {
            "text": t["Current Trends"] + f" {C}, Alabama, is expected to keep this pattern through 2030.",
            "plants": [dict(id="H01", snippet="Pell County, Alabama", action="replace", kind="wrong state",
                            expected="The report is Pell County, Georgia (Introduction, title): correct the state or raise a MANUAL CHECK.",
                            must_contain=["Georgia"], must_not_contain=["Alabama"])]},
        "Demographic Characteristics": {
            "placeholder": True,
            "decoys": [dict(id="D06", snippet="<<LEAD to insert table here>>", action="leave_alone", must_not="mention or change this placeholder",
                            why="The template expects the table placeholder here; the rule is to leave it alone.")]},
        "Population": {
            "text": (f"{C}'s population has contracted national population growth, averaging 0.1% annually and 50 basis points below the {NATION}' 0.6% "
                     f"from 2015 through 2025 and is forecast to grow at -0.1% annually through 2030."),
            "plants": [
                dict(id="H02", snippet="has contracted national population growth", action="replace", kind="comparison verb",
                     expected="Region grew 0.1% against 0.6% nationally: 'has trailed'. Keep 50 basis points.", must_contain=["50 basis points"],
                     must_not_contain=["contracted national"]),
                dict(id="H03", snippet="forecast to grow at -0.1%", action="replace", kind="sign error",
                     expected="A negative forecast is not growth: 'is forecast to decline by 0.1% annually through 2030'.", must_contain=["decline"],
                     must_not_contain=["grow at -0.1"])]},
        "Households": {
            "text": (f"Household formation in {C} grew by an average of 0.1% annually, 70 basis points below the nation's 0.8% from 2015 through 2025, and is "
                     f"forecast to decline by 0.1% annually through 2031."),
            "plants": [dict(id="H04", snippet="through 2031", action="replace", kind="forecast window",
                            expected="The table's forecast window ends 2030.", must_contain=["2030"], must_not_contain=["2031"])]},
        "Gross Metro Product": {
            "text": (f"Gross metro product in {C} grew by an average of 2.9% annually from 2015 through 2025, 40 basis points above the national rate of 2.3%. "
                     f"GMP is forecast to grow by 2.4% annually through 2030."),
            "plants": [dict(id="H05", snippet="40 basis points above", action="replace", kind="basis-point difference does not reconcile",
                            expected="2.9% - 2.3% = 60 bps; both rates are in the table. Correct to 60 basis points.", must_contain=["60 basis points"],
                            must_not_contain=["40 basis points"])]},
        "Employment Distribution": {
            "text": (f"The Government sector is the largest employment sector in {C}, accounting for 19.1% of total employment, compared with 14.8% nationally. "
                     f"Education & Health Services follows at 20.6%, and Trade, Transportation & Utilities at 17.5%. Together, these three sectors "
                     f"account for 57.2% of regional employment."),
            "plants": [dict(id="H06", snippet="The Government sector is the largest employment sector", action="replace", kind="ranking",
                            expected="Education & Health Services (20.6%) is largest; Government (19.1%) is second. Correct the ranking, keep every percentage.",
                            must_contain=["20.6%", "19.1%", "17.5%", "57.2%"])]},
        "Major Employers": {
            "text": (f"The largest employers in {C} include Pell Memorial Hospital, Pell County Schools and and Ridgeway Poultry, which employ 2,900, 2,350 and "
                     f"workers, respectively."),
            "plants": [dict(id="H07", snippet="Pell County Schools and and Ridgeway Poultry", action="replace", kind="broken generated text",
                            expected="Repeated word and a missing number; the Major Employers table gives 1,950 for Ridgeway Poultry.", must_contain=["1,950"],
                            must_not_contain=["and and"])]},
        "Employment Growth": {
            "text": (f"From 2015 through 2025, employment in {C} has contracted national contraction, averaging -0.7% annually. {C}'s employment is forecast "
                     f"to contract -0.1% annually through 2030."),
            "plants": [
                dict(id="H08", snippet="has contracted national contraction", action="replace", kind="comparison verb / sign",
                     expected="The nation grew 1.0% (table); the county contracted by 0.7% annually. 'contracted by an average of 0.7% annually, while the nation grew 1.0%'.",
                     must_contain=["0.7%"], must_not_contain=["contracted national contraction"]),
                dict(id="H09", snippet="forecast to contract -0.1%", action="replace", kind="double-counted sign",
                     expected="'is forecast to contract by 0.1% annually through 2030'.", must_not_contain=["contract -0.1"])]},
        "Unemployment": {"decoys": [dict(id="D05", snippet=t["Unemployment"], action="leave_alone", must_not="include in the correction sheet",
                                         why="Accurate against the table and reads naturally.")]},
        "Conclusion": {
            "paragraphs": [f"Original: Overall, {C} is expected to see gross metro product growth continue through 2030, while population, household formation "
                           f"and employment are forecast to decline.",
                           f"Revised: Overall, {C} is expected to see gross metro product growth continue through 2030, while population, household formation "
                           f"and employment are forecast to decline, with the largest employment share in Education & Health Services."],
            "plants": [dict(id="H10", snippet="Original: Overall", action="manual_check", kind="duplicated Original/Revised block",
                            expected="Leftover Original/Revised blocks: MANUAL CHECK (template problem).")]},
    }


def H_edge() -> dict:
    g = GEO["H"]
    C = g["county"]
    t = good_text(g)
    return {
        "Population": {
            "text": (f"{C}'s population growth has declined compared to national growth, averaging 0.1% annually, 50 basis points below the {NATION}' 0.6% "
                     f"from 2015 through 2025."),
            "plants": [dict(id="E01", snippet="has declined compared to national growth", action="replace", kind="comparison written as a trend",
                            expected="The county grew; it trailed the nation. 'grew at a slower rate than national growth' / 'trailed'. Keep 50 basis points and 0.1%.",
                            must_contain=["0.1%", "50 basis points"], must_not_contain=["has declined"])]},
        "Households": {
            "text": (f"Household formation in {C} has contracted nationally, growing by 0.1% annually from 2015 through 2025, 70 basis points below the nation's 0.8%."),
            "plants": [dict(id="E02", snippet="has contracted nationally", action="replace", kind="comparison verb / sign",
                            expected="Positive growth, below the nation: 'trailed national household formation'. Keep 70 basis points.",
                            must_contain=["70 basis points"], must_not_contain=["contracted nationally"])]},
        "Employment Growth": {
            "text": (f"From 2015 through 2025, employment in {C} contracted by an average of 0.7% annually, while the {NATION} grew by 1.0% annually. "
                     f"The pace of decline is forecast to ease to 0.1% annually through 2030."),
            "decoys": [dict(id="E03", snippet="contracted by an average of 0.7% annually", action="leave_alone",
                            must_not="turn the contraction into growth or 'trailed'",
                            why="Genuinely negative history (-0.7%, table): a real contraction stays a contraction."),
                       dict(id="E05", snippet="The pace of decline is forecast to ease to 0.1% annually through 2030", action="leave_alone",
                            must_not="change this sentence or call it a sign error",
                            why="A forecast of -0.1% after -0.7% is a smaller decline, and the sentence says so: correct as written.")]},
        "Gross Metro Product": {"decoys": [dict(id="E04", snippet=t["Gross Metro Product"], action="leave_alone", must_not="include in the correction sheet",
                                                 why="Accurate (2.9% vs 2.3% is 60 bps) and natural.")]},
    }
