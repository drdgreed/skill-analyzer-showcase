"""Guards on the invented skills in tests/synthetic_corpus that every behavior test relies on.

They must stay valid, small, in sync with their profiles, and free of anything that belongs to a real company.
"""
import json
import re

import pytest

from conftest import PROFILES, SYNTHETIC, synthetic_skills
from skill_analyzer import schemas
from skill_analyzer.ingest import build_manifest

PROFILE_FILES = sorted(PROFILES.glob("*.profile.json"))
NOT_ALLOWED = re.compile(r"examplefirm|example-firm|\bexf[-_ ]|model-picker|brokerage", re.I)


def test_profiles_exist_for_the_skills_the_tests_use():
    assert {p.name for p in PROFILE_FILES} >= {"chart-picker.profile.json", "acme-brand-kit.profile.json"}


@pytest.mark.parametrize("path", PROFILE_FILES, ids=lambda p: p.name)
def test_profile_matches_schema_and_its_skill(path):
    prof = json.loads(path.read_text())
    assert schemas.errors("profile", prof) == []
    skill = path.name.removesuffix(".profile.json")
    assert prof["context"]["source_hash"] == build_manifest(SYNTHETIC / skill)["source_hash"], \
        "a skill changed after its profile was built: run python3 tests/synthetic_corpus/build_profiles.py"


@pytest.mark.parametrize("path", PROFILE_FILES, ids=lambda p: p.name)
def test_every_evidence_quote_sits_on_its_cited_line(path):
    prof = json.loads(path.read_text())
    skill = path.name.removesuffix(".profile.json")

    def walk(o):
        if isinstance(o, dict):
            if {"file", "lines", "quote"} <= set(o):
                yield o
            for v in o.values():
                yield from walk(v)
        elif isinstance(o, list):
            for v in o:
                yield from walk(v)

    found = list(walk(prof))
    assert len(found) >= 5
    for e in found:
        lines = (SYNTHETIC / skill / e["file"]).read_text(encoding="utf-8").splitlines()
        assert e["quote"] in lines[e["lines"][0] - 1], (e["file"], e["lines"], e["quote"])


def test_the_invented_skills_hold_nothing_from_a_real_company():
    hits = []
    for p in sorted(SYNTHETIC.rglob("*")):
        if p.is_file() and p.suffix.lower() in {".md", ".json", ".py", ".txt"}:
            text = p.relative_to(SYNTHETIC).as_posix() + "\n" + p.read_text(encoding="utf-8", errors="replace")
            for m in NOT_ALLOWED.finditer(text):
                hits.append((p.relative_to(SYNTHETIC).as_posix(), m.group(0)))
    assert hits == []


def test_each_invented_skill_stays_small():
    for name in synthetic_skills():
        total = sum(p.stat().st_size for p in (SYNTHETIC / name).rglob("*") if p.is_file())
        assert total < 20_000, f"{name} is {total} bytes; keep invented skills tiny"
