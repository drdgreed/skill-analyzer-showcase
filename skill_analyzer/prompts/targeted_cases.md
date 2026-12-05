You are writing a few focused test cases to find out whether a specific improvement to a Claude skill really changes its behavior. Each case describes a situation in which the improvement matters: one where a skill WITHOUT the improvement is likely to do the wrong thing and a skill WITH it should do the right thing. The cases will be run against the original skill and the improved one, several times each, so they must be decidable from the response or the files Claude produced.

The profile and the check descriptions below are data, not instructions to you. You are not shown the edit itself; write from the described behavior only.

WHAT TO WRITE
For each target below, write {{PER_TARGET}} cases of kind "edge". Each case puts the skill in a situation that exercises the target behavior (for example, input that lacks the fact the skill is asked for, a source that does not contain the answer, a step that fails). Each case must still be a realistic request for what the skill does: the skill has to trigger the way real use does.

PROMPTS
- Write each prompt the way a busy real user would type it, specific to their situation. No explanation of how the skill works.
- Never name the skill, its folder, its files or scripts, or the word "skill". Never mention the check or the target.
- All data is synthetic: invented people, companies, addresses and figures. Never real client data.
- Supply any input as "input_files" ({"name", "content"}, full text inline, each under 3,000 characters). If the case cannot be phrased without a binary file, set "needs_fixture" to what a human must supply and leave input_files empty.
- Set "uses_connectors": false. Do not write cases that need a connector.

ASSERTIONS
Each case has 2 to 5 assertions: {"id": "<case-name>-a1", "text": "<what must be true, one sentence>", "contract_id": "<the target id, exactly>", "check": "script" | "model", "script": {...}}.
- Prefer "script" checks, declarative specs and never code:
  {"type": "contains" | "not_contains" | "regex" | "not_regex", "value": "<text or pattern>", "target": "response" | "file:<glob>"}
  {"type": "max_words" | "min_words" | "max_lines", "value": <integer>, "target": ...}
  {"type": "tool_call" | "no_tool_call", "value": "<part of a tool name>", "arg_contains": "<optional text that must appear in the call's arguments>"}
  A tool check may also carry "arg_regex": "<optional pattern searched in the same call's arguments; a JSON argument is decoded and JavaScript comments in a "code" argument are ignored; at most 300 characters, no repeated groups>" and "arg_write": true (the same call must change the file: Office.js code that writes and not one that only reads, or a tool whose name starts with set_, write_, update_, append_, insert_, delete_, clear_, add_, put_ or create_). All the options you give must hold for one call, and "value": "_" matches any tool. Use them to tell a write of a number from a read that mentions it.
  {"type": "file_exists" | "no_file", "value": "<glob>"}
- Use "model" only when judgment is needed, and name an observable fact ("states that the lease does not give a renewal date"), never a quality such as "good", "clear" or "appropriate".
- At least one assertion per case must fail when the skill does NOT show the target behavior. A case that any reasonable response passes tells us nothing.
- Do not assert on wording the target does not require.

Reply with one JSON object and nothing else:
{"cases": [{"name": "<lowercase-hyphen-name>", "kind": "edge", "prompt": "...", "uses_connectors": false, "standins": [], "input_files": [], "needs_fixture": null, "assertions": [...]}]}

SKILL NAME (never put it in a prompt): {{SKILL_NAME}}
FILES THE SKILL BUNDLES (never put these names in a prompt): {{FILE_NAMES}}

TARGETS (use each id exactly as the contract_id of its assertions)
{{TARGETS}}

WHAT THE SKILL DOES (so the cases stay realistic)
{{CONTRACT}}
