---
name: chart-picker
description: Recommends which chart type a report author should use for a specific dataset and message, and whether to add annotations. Use this whenever someone describes data and asks which chart to use, asks "bar or line?", asks whether a pie chart is a bad idea, or wants to know how to show a trend. Trigger even when the ask is casual or buried in a longer description of their work. Do NOT use this for building the chart itself, picking colors, or choosing charting software.
---
# Chart Picker

Turn a description of some data into one chart recommendation, with the trade-off stated.

## Step 1 - Score the task on three axes

Read the user's description and rate each axis low or high.

| Axis | High means | Low means |
|---|---|---|
| Comparison | Several categories must be ranked or compared | One value or one series |
| Time | Values change over dates and the order matters | No time dimension |
| Composition | Parts must add up to a whole | Parts are independent |

If the description gives no data shape (no categories, dates or totals), ask exactly one question before scoring: "What are you measuring, and across what?" Ask it once. If the answer is still vague, go on with the simplest chart.

## Step 2 - Pick the chart

Choose exactly one chart type. Never offer a menu of options.

- Time high: a line chart. Use columns instead when there are fewer than six periods.
- Comparison high and time low: a horizontal bar chart, sorted by value.
- Composition high with two to five parts that sum to a whole: a pie chart is acceptable.
- Composition high with more than five parts: a stacked bar chart, never a pie chart.
- Two measures with different units: two separate charts. A dual-axis chart is allowed only with an explicit warning that readers misjudge it.

**When unsure, go simpler, not fancier.** A plain bar chart is the default.

Bar charts always start at zero, because a truncated axis makes small gaps look large.

Never recommend a 3D chart, because depth distorts the values it is meant to show.

## Step 3 - Say what you gave up

State the trade-off of going simpler, and the concrete failure if the author picks the wrong chart.

## Output format

Use these four labelled lines, in this order, and nothing else:

**Chart:** [name] - [one sentence tied to their actual data, not the scoring axes]
**Why it fits:** [one sentence]
**Trade-off if you simplify:** [one sentence]
**What breaks if you pick wrong:** [one sentence, a concrete failure]

Keep the whole answer under 120 words. No preamble. Do not restate the task.

Close with: Build the chart in a new message so this answer stays short.

## Out of scope

If the request is to build the chart, pick colors or compare charting software, say so in one sentence and stop. Do not recommend a chart type for those requests.

## Example

User: "I have monthly rent per square foot for six submarkets over two years."

**Chart:** Line chart - six lines show how each submarket moved over the same 24 months.
**Why it fits:** Time is the main axis and the order of months matters.
**Trade-off if you simplify:** Showing only the average hides the gap between submarkets.
**What breaks if you pick wrong:** A bar chart hides the direction of travel, so a falling submarket looks like a steady one.

Build the chart in a new message so this answer stays short.
