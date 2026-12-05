import json
from pathlib import Path

import pytest

from skill_analyzer import __version__, checkup, freeze


def setup(tmp_path):
    rub = tmp_path / "rubric.md"
    rub.write_text("rubric v1")
    return rub


def test_freeze_records_and_checks(tmp_path):
    rub = setup(tmp_path)
    rec = freeze.write(tmp_path, rub, {"a": "h1", "b": "h2", "c": "h3"}, ["a", "b"], ["c"], "David", "first split")
    assert rec["holdout"] == ["a", "b"] and rec["shakedown"] == ["c"] and rec["analyzer_version"] == __version__
    assert freeze.check(tmp_path, rub, "a", "h1")["state"] == "frozen"
    assert freeze.check(tmp_path, rub, "c", "anything")["state"] == "not_held_out"          # shakedown skills may change
    assert freeze.check(tmp_path, rub, "zzz", "x")["state"] == "not_held_out"


def test_drift_is_caught_for_each_cause(tmp_path):
    rub = setup(tmp_path)
    freeze.write(tmp_path, rub, {"a": "h1"}, ["a"], [], "David")
    d = freeze.check(tmp_path, rub, "a", "CHANGED")
    assert d["state"] == "drift" and "content of a changed" in d["problems"][0]
    rub.write_text("rubric v2")
    d = freeze.check(tmp_path, rub, "a", "h1")
    assert d["state"] == "drift" and "rubric file" in d["problems"][0]
    d = freeze.check(tmp_path, tmp_path / "missing.md", "a", "h1")
    assert d["state"] == "drift"


def test_no_freeze_file_means_no_check(tmp_path):
    assert freeze.check(tmp_path, tmp_path / "r.md", "a", "h")["state"] == "no_freeze"


def test_write_refuses_unknown_and_overlapping_names(tmp_path):
    rub = setup(tmp_path)
    with pytest.raises(freeze.FreezeRefused, match="not found"):
        freeze.write(tmp_path, rub, {"a": "h"}, ["a", "nope"], [], "D")
    with pytest.raises(freeze.FreezeRefused, match="both"):
        freeze.write(tmp_path, rub, {"a": "h"}, ["a"], ["a"], "D")


def test_checkup_says_a_drifted_run_does_not_count():
    from test_checkup import run, rubric
    r = run(rubric(), freeze={"state": "drift", "problems": ["the rubric file is not the one that was frozen"]})
    bl = checkup.build_checkup(r, lessons=checkup.load_lessons(), today="2026-11-18")
    cant = next(b for b in bl if b["t"] == "list" and any("does not count as a held-out result" in i for i in b["items"]))
    assert cant
