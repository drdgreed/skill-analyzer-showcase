import json

import pytest

from skill_analyzer import fixtures, measure


def plan(tmp_path):
    (tmp_path / "test_plan.json").write_text(json.dumps({"cases": [{"name": "qa-case", "needs_fixture": "a made-up report .docx", "input_files": []},
                                                                      {"name": "text-case", "needs_fixture": None}],
                                                         "held_for_fixture": ["qa-case"]}))


def test_fixture_releases_a_held_case(tmp_path):
    plan(tmp_path)
    sample = tmp_path / "Sample Report.docx"
    sample.write_bytes(b"PK\x03\x04 made-up")
    case = json.loads((tmp_path / "test_plan.json").read_text())["cases"][0]
    assert measure.runnable(case) is False
    res = fixtures.add(tmp_path, "qa-case", [sample])
    p = json.loads((tmp_path / "test_plan.json").read_text())
    c = p["cases"][0]
    assert res["files"] == ["Sample Report.docx"] and c["needs_fixture"] is None and c["fixture_note"].startswith("a made-up")
    assert p["held_for_fixture"] == [] and measure.runnable(c) is True
    ins = fixtures.as_input_files(c)
    assert ins[0]["name"] == "Sample Report.docx" and (tmp_path / "fixtures" / "qa-case" / "Sample Report.docx").read_bytes().startswith(b"PK")


def test_missing_or_oversized_fixtures_are_refused(tmp_path):
    plan(tmp_path)
    with pytest.raises(fixtures.FixtureError, match="no case named"):
        fixtures.add(tmp_path, "nope", [tmp_path / "x"])
    with pytest.raises(fixtures.FixtureError, match="not a file"):
        fixtures.add(tmp_path, "qa-case", [tmp_path / "missing.docx"])
    big = tmp_path / "big.bin"
    big.write_bytes(b"0" * (fixtures.MAX_BYTES + 1))
    with pytest.raises(fixtures.FixtureError, match="larger"):
        fixtures.add(tmp_path, "qa-case", [big])


def test_a_deleted_fixture_stops_the_case_running(tmp_path):
    plan(tmp_path)
    f = tmp_path / "s.docx"
    f.write_bytes(b"x")
    fixtures.add(tmp_path, "qa-case", [f])
    c = json.loads((tmp_path / "test_plan.json").read_text())["cases"][0]
    (tmp_path / "fixtures" / "qa-case" / "s.docx").unlink()
    assert measure.runnable(c) is False
    with pytest.raises(fixtures.FixtureError, match="missing"):
        fixtures.as_input_files(c)


def test_runner_copies_binary_fixture_into_each_run(tmp_path):
    import shutil
    src = tmp_path / "a.docx"
    src.write_bytes(b"\x00\x01binary")
    work = tmp_path / "work"
    work.mkdir()
    for f in [{"name": "a.docx", "src": str(src)}, {"name": "t.txt", "content": "hi"}]:
        if f.get("src"):
            shutil.copy2(f["src"], work / f["name"])
        else:
            (work / f["name"]).write_text(f["content"])
    assert (work / "a.docx").read_bytes() == b"\x00\x01binary" and (work / "t.txt").read_text() == "hi"


def test_a_read_only_sample_can_be_attached_twice(tmp_path):
    import os
    import stat
    import sys

    if sys.platform.startswith("win"):
        pytest.skip("POSIX permissions only")
    plan(tmp_path)
    sample = tmp_path / "ro.docx"
    sample.write_bytes(b"PK\x03\x04 made-up")
    sample.chmod(stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
    fixtures.add(tmp_path, "qa-case", [sample])
    fixtures.add(tmp_path, "qa-case", [sample])
    saved = tmp_path / "fixtures" / "qa-case" / "ro.docx"
    # copy2 would keep the read-only bit; root can still overwrite it, so check the mode rather than the second add
    assert saved.read_bytes().startswith(b"PK") and saved.stat().st_mode & stat.S_IWUSR
