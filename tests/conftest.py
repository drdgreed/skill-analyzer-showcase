import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

HERE = Path(__file__).resolve().parent

# Invented skills and profiles: the default basis for every behavior test. They hold no real company text and always ship with the repo.
SYNTHETIC = HERE / "synthetic_corpus"
PROFILES = SYNTHETIC / "profiles"



def synthetic_skills() -> list[str]:
    return sorted(p.name for p in SYNTHETIC.iterdir() if (p / "SKILL.md").is_file())


# One skill that recommends something from a short description (a clean single-file skill), and one that ships brand assets.
# Each fixture runs on the invented skill. (The original repository also ran them on real skills; this public copy omits those.)
PICKERS = {
    "synthetic": dict(name="chart-picker", dir=SYNTHETIC / "chart-picker", profile_path=PROFILES / "chart-picker.profile.json",
                      clean_prompt="which chart should I use for monthly rent across six submarkets?",
                      assertion="The response names one chart type explicitly", answer="chart",
                      q1="which chart for six submarkets of monthly rents?", q2="line or bar for my taxes, i need to file",
                      q3="idk what to draw this data with", ask=lambda i: f"which chart for task {i}?"),
}
BRANDS = {
    "synthetic": dict(name="acme-brand-kit", dir=SYNTHETIC / "acme-brand-kit", profile_path=PROFILES / "acme-brand-kit.profile.json"),
}


def _context(table, which):
    from types import SimpleNamespace

    from skill_analyzer.ingest import build_manifest

    c = table[which]
    return SimpleNamespace(which=which, profile=json.loads(c["profile_path"].read_text()), manifest=build_manifest(c["dir"]), **c)


@pytest.fixture(scope="module", params=["synthetic"])
def picker(request):
    return _context(PICKERS, request.param)


@pytest.fixture(scope="module", params=["synthetic"])
def brand(request):
    return _context(BRANDS, request.param)
