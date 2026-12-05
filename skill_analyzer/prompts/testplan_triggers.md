You are writing trigger-test queries for a Claude skill. Each query is a single message a user might send. The skill's name and description are visible to Claude when it decides whether to use the skill, so these queries test whether the description alone routes correctly. Your queries will be run against the original description first, and later against a revised one.

Write {{N_QUERIES}} queries: {{N_HALF}} that SHOULD trigger the skill and {{N_HALF}} that should NOT.

SHOULD-TRIGGER queries
- Vary phrasing: formal and casual, short and long, with and without the skill's own vocabulary, one buried inside a longer description of the user's work, one with a typo or abbreviation.
- Cover every distinct "use when" situation in the description at least once. Include a few that are valid but do not use the obvious keywords.

SHOULD-NOT queries (near misses)
- Each must share vocabulary or subject matter with the skill yet fall under an exclusion in the description or under another skill in the library. Draw from the exclusions first, then from the other skills' descriptions.
- Do NOT write easy negatives (unrelated topics such as the weather). A negative that no description could confuse tests nothing.
- Label each with "near_miss_of": the exclusion or other skill it resembles.

Rules: write the way a real user types. Never include the skill's name, the word "skill", or any internal file name. All details are invented; no real client data. Every query must be distinct.

Reply with one JSON object and nothing else:
{"queries": [ {"query": "...", "should_trigger": true|false, "near_miss_of": "<only for should_trigger=false>", "covers": "<which use-when situation or exclusion>"} ]}

SKILL NAME (never put it in a query): {{SKILL_NAME}}

DESCRIPTION UNDER TEST
{{DESCRIPTION}}

OTHER SKILLS IN THE LIBRARY
{{LIBRARY}}
