import json
import zipfile
from pathlib import Path

import pytest

from conftest import SYNTHETIC, synthetic_skills
from skill_analyzer import ingest, schemas
from skill_analyzer.ingest import build_manifest, parse_frontmatter


def make_skill(root: Path, name="demo", body=None, extra_files=None, frontmatter=None):
    d = root / name
    d.mkdir(parents=True)
    fm = frontmatter if frontmatter is not None else f"name: {name}\ndescription: Does demo things. Use when asked about demos."
    body = body if body is not None else "# Demo\n\nDo the demo thing.\n"
    (d / "SKILL.md").write_text(f"---\n{fm}\n---\n{body}", encoding="utf-8")
    for rel, content in (extra_files or {}).items():
        p = d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            p.write_bytes(content)
        else:
            p.write_text(content, encoding="utf-8")
    return d


def codes(manifest):
    return {i["code"] for i in manifest["issues"]}


def test_frontmatter_parse_and_body_line_offset():
    fm = parse_frontmatter("---\nname: x\ndescription: y\n---\nline1\nline2\n")
    assert fm["data"] == {"name": "x", "description": "y"}
    assert fm["body"].startswith("line1")
    assert fm["body_start_line"] == 5
    assert fm["error"] is None


def test_missing_frontmatter_is_recorded_not_fatal(tmp_path):
    d = tmp_path / "bare"
    d.mkdir()
    (d / "SKILL.md").write_text("# no frontmatter\n", encoding="utf-8")
    m = build_manifest(d)
    assert "bad_frontmatter" in codes(m)
    assert "missing_description" in codes(m)
    schemas.validate("manifest", m)


def test_no_skill_md_raises(tmp_path):
    (tmp_path / "empty").mkdir()
    with pytest.raises(ingest.IngestError):
        build_manifest(tmp_path / "empty")


def test_basic_manifest_levels_and_roles(tmp_path):
    d = make_skill(
        tmp_path,
        body="# Demo\n\nRead `references/guide.md` and run `scripts/go.py`.\n",
        extra_files={"references/guide.md": "# Guide\nsome text\n", "scripts/go.py": "import os\nprint('hi')\n",
                     "assets/logo.png": b"\x89PNG\r\n\x00\x00binary"},
    )
    m = build_manifest(d)
    roles = {f["path"]: f["role"] for f in m["files"]}
    assert roles == {"SKILL.md": "skill", "references/guide.md": "reference", "scripts/go.py": "script",
                     "assets/logo.png": "asset"}
    files = {f["path"]: f for f in m["files"]}
    assert files["references/guide.md"]["mentioned_in_body"] is True
    assert files["assets/logo.png"]["is_text"] is False and files["assets/logo.png"]["tokens"] is None
    assert m["levels"]["on_demand_tokens"] > 0
    assert m["tokens_method"] == "estimate"
    assert m["levels"]["body_lines"] >= 3
    assert m["skill_name"] == "demo"


def test_dangling_references_high_and_low_confidence(tmp_path):
    body = (
        "# Demo\n\nAlways load `palette.json` first.\n\n"
        "| File | Purpose |\n|---|---|\n| `theme.thmx` | Office theme |\n| `fonts/web/` | web fonts |\n\n"
        "The output is saved as `summary.xlsx`.\n"
    )
    d = make_skill(tmp_path, body=body, extra_files={"palette.json": "{}"})
    m = build_manifest(d)
    refs = {r["ref"]: r for r in m["dangling_refs"]}
    assert "palette.json" not in refs
    assert refs["theme.thmx"]["confidence"] == "high"
    assert refs["fonts/web/"]["confidence"] == "high"
    assert refs["summary.xlsx"]["confidence"] == "low"
    flagged = [i for i in m["issues"] if i["code"] == "dangling_reference"]
    assert len(flagged) == 2  # low confidence references are listed but not raised as issues
    assert all(i["line"] > 1 for i in flagged)


def test_embedded_blob_and_script_risk_flags(tmp_path):
    blob = "A" * 6000
    d = make_skill(
        tmp_path,
        body="Use `logos.json` and `scripts/fetch.py`.\n",
        extra_files={
            "logos.json": json.dumps({"logo": "data:image/png;base64," + blob}),
            "scripts/fetch.py": "import requests\nimport os\nrequests.get('http://x')\nos.remove('a')\neval('1')\n",
        },
    )
    m = build_manifest(d)
    files = {f["path"]: f for f in m["files"]}
    assert "embedded_blob" in files["logos.json"]["flags"]
    flags = set(files["scripts/fetch.py"]["flags"])
    assert {"risk:network", "risk:delete", "risk:dynamic_exec"} <= flags
    assert "embedded_blob" in codes(m) and "risky_script_pattern" in codes(m)
    assert "requests" in m["dependencies"]["packages"]


def test_name_mismatch_and_extra_keys(tmp_path):
    d = make_skill(tmp_path, name="folder-name",
                   frontmatter="name: Fancy Name\ndescription: x\nversion: 2\nauthor: me")
    m = build_manifest(d)
    assert {"name_mismatch", "extra_frontmatter_keys"} <= codes(m)
    assert m["skill_name"] == "Fancy Name" and m["folder_name"] == "folder-name"


def test_dependencies_tools_connectors_and_other_skills(tmp_path):
    body = ("Use the `Bash` tool. Search SharePoint and Outlook. Call mcp__meridian__map_create. "
            "For decks use general-deck instead.\nRead the user's task.\n")
    d = make_skill(tmp_path, body=body)
    m = build_manifest(d, known_skills=["general-deck", "demo"])
    deps = m["dependencies"]
    assert deps["tools"] == ["Bash"]  # plain English "Read" is not a tool mention
    assert {"SharePoint", "Outlook", "mcp__meridian"} <= set(deps["connectors"])
    assert deps["other_skills"] == ["general-deck"]


def test_evals_folder_is_excluded_from_counts(tmp_path):
    d = make_skill(tmp_path, extra_files={"evals/case/prompt.md": "x" * 5000})
    m = build_manifest(d)
    assert all(not f["path"].startswith("evals/") for f in m["files"])
    assert "existing_evals" in codes(m)


def test_source_hash_changes_with_content(tmp_path):
    d = make_skill(tmp_path)
    h1 = build_manifest(d)["source_hash"]
    (d / "SKILL.md").write_text((d / "SKILL.md").read_text() + "\nmore\n")
    assert build_manifest(d)["source_hash"] != h1


def test_skill_package_zip(tmp_path):
    d = make_skill(tmp_path / "src")
    pkg = tmp_path / "demo.skill"
    with zipfile.ZipFile(pkg, "w") as z:
        for p in d.rglob("*"):
            if p.is_file():
                z.write(p, Path("demo") / p.relative_to(d))
    m = build_manifest(pkg)
    assert m["skill_name"] == "demo"


def test_zip_slip_rejected(tmp_path):
    pkg = tmp_path / "evil.skill"
    with zipfile.ZipFile(pkg, "w") as z:
        z.writestr("../escape.txt", "x")
    with pytest.raises(ingest.IngestError):
        build_manifest(pkg)


# ---- the worked examples from the Design, reproduced on invented skills (these always run) ----
def test_synthetic_brand_kit_dangling_and_blob():
    m = build_manifest(SYNTHETIC / "acme-brand-kit")
    high = {r["ref"] for r in m["dangling_refs"] if r["confidence"] == "high"}
    assert {"acme-theme.thmx", "acme-colors.idml", "fonts/desktop/", "fonts/web/", "logos/acme-main/", "logos/acme-dark/",
            "logos/acme-tagline/", "logos/acme-apac/"} <= high
    assert {r["ref"] for r in m["dangling_refs"] if r["confidence"] == "low"} == {"Display-Bold.otf"}
    files = {f["path"]: f for f in m["files"]}
    assert "embedded_blob" in files["logos.json"]["flags"]
    assert "embedded_blob" not in files["palette.json"]["flags"]
    assert "name_mismatch" in codes(m) and "extra_frontmatter_keys" in codes(m)
    assert m["skill_name"] == "Acme Brand Kit" and m["folder_name"] == "acme-brand-kit"
    assert "dangling_reference" in codes(m)
    schemas.validate("manifest", m)


def test_synthetic_style_guide_loads_four_references_and_has_no_dangling():
    m = build_manifest(SYNTHETIC / "plain-style-guide")
    refs = [f for f in m["files"] if f["role"] == "reference"]
    assert len(refs) == 4 and all(f["mentioned_in_body"] for f in refs)
    assert m["dangling_refs"] == []
    assert m["levels"]["body_lines"] < 40
    assert not [i for i in m["issues"] if i["code"] == "unreferenced_bundled_text"]


def test_synthetic_chart_picker_is_clean():
    m = build_manifest(SYNTHETIC / "chart-picker")
    assert [f["path"] for f in m["files"]] == ["SKILL.md"]
    assert not [i for i in m["issues"] if i["severity"] == "error"]
    assert m["issues"] == [] and m["dangling_refs"] == []


def test_synthetic_script_paths_outside_the_skill_are_not_dangling():
    m = build_manifest(SYNTHETIC / "slide-assembler")
    named = {r["ref"] for r in m["dangling_refs"]}
    assert "clean.py" not in named and "thumbnail.py" not in named   # their lines give an absolute path outside the skill
    assert not [r for r in m["dangling_refs"] if r["confidence"] == "high"]
    assert "dangling_reference" not in codes(m)


def test_there_are_at_least_ten_synthetic_skills():
    assert len(synthetic_skills()) >= 10


@pytest.mark.parametrize("name", synthetic_skills())
def test_every_synthetic_skill_ingests_and_validates(name):
    m = build_manifest(SYNTHETIC / name)
    schemas.validate("manifest", m)
    assert m["levels"]["body_tokens"] > 0


def test_synthetic_skills_cover_the_different_shapes():
    by = {n: build_manifest(SYNTHETIC / n) for n in ("rent-table-tool", "market-summary", "map-pinner", "brief-writer", "lead-scrubber")}
    assert {"risk:network", "risk:subprocess"} <= set(by["rent-table-tool"]["files"][1]["flags"])
    assert "risky_script_pattern" in codes(by["rent-table-tool"])
    assert "SharePoint" in by["market-summary"]["dependencies"]["connectors"]
    assert {f["role"] for f in by["market-summary"]["files"]} >= {"asset", "reference"}
    assert "mcp__AtlasMaps" in by["map-pinner"]["dependencies"]["connectors"]
    assert {"existing_evals", "unreferenced_bundled_text"} <= codes(by["brief-writer"])
    assert " " in by["lead-scrubber"]["description"] and "\n" not in by["lead-scrubber"]["description"]   # folded text becomes one line


def test_reference_on_line_with_absolute_path_is_external(tmp_path):
    body = "Run `clean.py` from /mnt/skills/public/pptx/scripts/ before saving.\n"
    d = make_skill(tmp_path, body=body)
    m = build_manifest(d)
    assert m["dangling_refs"] == []


def test_verb_context_alone_is_only_low_confidence(tmp_path):
    d = make_skill(tmp_path, body="Then run `build.py` to finish.\n")
    m = build_manifest(d)
    assert [r["confidence"] for r in m["dangling_refs"]] == ["low"]


def test_re_compile_is_not_dynamic_exec():
    from skill_analyzer.ingest import _scan_script
    assert not [h for h in _scan_script('import re\nX = re.compile(r"a+")\n') if h["kind"] == "dynamic_exec"]
    assert [h for h in _scan_script('exec(code)\n') if h["kind"] == "dynamic_exec"]
