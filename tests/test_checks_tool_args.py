"""arg_regex and arg_write on tool_call / no_tool_call checks, and the office_write match operators of the stand-in server."""
import json

import pytest

from skill_analyzer import checks, standin, standin_server


def call(name, **args):
    return {"name": name, "args": json.dumps(args)}


def run(spec, calls):
    return checks.run_check(spec, "", None, calls)[0]


JS = "mcp__Excel__execute_office_js"
WRITE = call(JS, code="sheet.getRange('C175').values = [[3.2]];")
READ = call(JS, code="const r = sheet.getRange('C175'); r.load('values'); return r.values;")


def test_arg_regex_searches_decoded_arguments_with_real_quotes_and_newlines():
    spec = {"type": "tool_call", "value": "_", "arg_regex": r"getRange\('C175'\)\.values"}
    assert run(spec, [WRITE]) is True
    assert run({"type": "tool_call", "value": "_", "arg_regex": r"^sheet\.get"}, [call(JS, code="x;\nsheet.get()")]) is True      # multi-line, ^ is per line
    assert run({"type": "tool_call", "value": "_", "arg_regex": "175"}, [call("set_cell_range", range="A1", values=[[175]])]) is True      # values of other tools


def test_arg_regex_ignores_comments_in_code():
    spec = {"type": "tool_call", "value": "_", "arg_regex": r"\b3\.2\b"}
    assert run(spec, [call(JS, code="// set 3.2 later\nreturn 1;")]) is False
    assert run(spec, [call(JS, code="/* 3.2 */ return 1;")]) is False
    assert run(spec, [call(JS, code="r.values = [[3.2]]; // done")]) is True
    assert run(spec, [call(JS, code="const s = '// 3.2'; return s;")]) is True          # a // inside a string is text, and strings are searched


def test_arg_write_needs_the_same_call_to_change_the_file():
    spec = {"type": "tool_call", "value": "_", "arg_write": True}
    assert run(spec, [WRITE]) is True and run(spec, [READ]) is False
    assert run(spec, [call("mcp__Excel__set_cell_range", sheet="X", range="A1", values=[[1]])]) is True
    assert run(spec, [call("mcp__Excel__get_cell_ranges", sheet="X", ranges=["A1:B2"])]) is False
    assert run(spec, [call("mcp__S__delete_row", id=3)]) is True
    assert run(spec, [call("mcp__S__lookup", id=3)]) is False
    assert run(spec, [{"name": "mcp__Excel__execute_office_js", "args": "not json"}]) is False       # nothing to classify


def test_all_options_must_hold_for_one_call_not_for_different_calls():
    spec = {"type": "tool_call", "value": "_", "arg_write": True, "arg_regex": r"\b3\.2\b"}
    read_with_value = call(JS, code="const x = 3.2; return x;")
    write_without_value = call(JS, code="sheet.getRange('A1').values = [[1]];")
    assert run(spec, [read_with_value, write_without_value]) is False
    assert run(spec, [read_with_value, WRITE]) is True
    named = {"type": "tool_call", "value": "set_cell_range", "arg_write": True, "arg_regex": "175", "arg_contains": "3.2"}
    assert run(named, [call("mcp__Excel__set_cell_range", range="C175", values=[[3.2]])]) is True
    assert run(named, [call("mcp__Excel__set_cell_range", range="C174", values=[[3.2]])]) is False
    assert run(named, [call(JS, code="r.values = [[3.2]]; // C175")]) is False


def test_no_tool_call_inverts_and_names_the_call():
    spec = {"type": "no_tool_call", "value": "_", "arg_write": True, "arg_regex": r"[A-D]17[7-9]"}
    assert run(spec, [WRITE, READ]) is True
    ok, evidence = checks.run_check(spec, "", None, [call(JS, code="sheet.getRange('A178:D178').values = [[1,2,3,4]];")])
    assert ok is False and "A178" in evidence
    assert run(spec, []) is True and run(spec, None) is True


def test_a_cut_off_argument_string_is_searched_as_it_stands():
    cut = {"name": JS, "args": '{"code": "sheet.getRange(\'C175\').values = [[3.2]]; ' + "x" * 50}
    assert run({"type": "tool_call", "value": "_", "arg_regex": "C175"}, [cut]) is True
    assert run({"type": "tool_call", "value": "_", "arg_write": True}, [cut]) is False         # it cannot be classified, so it is not claimed as a write


@pytest.mark.parametrize("bad", [{"arg_regex": ""}, {"arg_regex": "   "}, {"arg_regex": "["}, {"arg_regex": "x" * 301}, {"arg_regex": "(a+)+b"}, {"arg_regex": 5},
                                 {"arg_write": False}, {"arg_write": "yes"}])
def test_validate_spec_rejects_bad_arg_options(bad):
    with pytest.raises(checks.CheckSpecError):
        checks.validate_spec({"type": "tool_call", "value": "_", **bad})


def test_validate_spec_accepts_the_options_on_both_tool_types_and_nowhere_else():
    for t in ("tool_call", "no_tool_call"):
        checks.validate_spec({"type": t, "value": "_", "arg_regex": r"\bA1\b", "arg_write": True, "arg_contains": "x"})
    run({"type": "contains", "value": "x", "arg_regex": "y"}, [])           # ignored on a text check, as arg_contains is


def test_the_stand_in_matches_on_whether_the_script_changes_the_file():
    c = standin.normalize({"server": "S", "tools": [{"name": "execute_office_js", "description": "d", "input_schema": {"type": "object"}}],
                           "responses": [{"tool": "execute_office_js", "match": {"code": {"office_write": True}}, "result": "WROTE"},
                                         {"tool": "execute_office_js", "match": {"code": {"office_chart_write": True}}, "result": "CHART"},
                                         {"tool": "execute_office_js", "result": "READ"}]})
    answer = lambda code: standin_server.find_response(c, "execute_office_js", {"code": code})[1]    # noqa: E731
    assert answer("r.values = [[1]];") == "WROTE"
    assert answer("const s = new Set(); s.add(1); return 1;") == "READ"
    assert answer("// r.values = 1\nreturn 1;") == "READ"
    assert answer(5) == "READ"                                                  # a non-string argument is never a write
    assert standin_server.is_office_write("series.setValues('=B1:B2');") and standin_server.is_office_chart_write("series.setValues('=B1:B2');")
    assert not standin_server.is_office_chart_write("sheet.getRange('A1').values = [[1]];")
