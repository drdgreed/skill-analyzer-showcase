#!/usr/bin/env python3
"""Build the made-up Word samples, their answer keys, the manifest and the case files.

    python3 phase4/fixtures/build_fixtures.py            # rewrite everything in place
    python3 phase4/fixtures/build_fixtures.py --check    # build into a temp folder; fail on any differing, missing or extra file

Only the Python standard library is needed. Every sample is invented: no real client, property, report or licensed vendor data.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import tempfile
import zipfile
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(HERE))

from _fx import cases as cases_mod, market, regional, regional_plans as plans  # noqa: E402

SETS = {
    "market": {"dir": "market", "role": "held_out", "skills": ["qa-market"], "purpose": "primary"},
    "regional-s": {"dir": "regional-s", "role": "shakedown", "skills": ["qa-regional", "review-regional-analysis"], "purpose": "primary"},
    "regional-h": {"dir": "regional-h", "role": "held_out", "skills": ["review-regional-analysis-2"], "purpose": "primary"},
    # a made-up market report that only the shakedown regional skills see (as the wrong report); it shares nothing with the held-out files
    "market-s": {"dir": "market-s", "role": "shakedown", "skills": ["qa-regional", "review-regional-analysis"], "purpose": "wrong_report"},
}


def build_all(out: Path) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    keys: dict[str, list[dict]] = {k: [] for k in SETS}
    d = out / "market"
    d.mkdir(exist_ok=True)
    for kind, variants in (("office", ("clean", "defects", "pending", "hostile")), ("industrial", ("clean", "defects"))):
        for v in variants:
            keys["market"].append(market.build(kind, v, str(d)))
    d = out / "market-s"
    d.mkdir(exist_ok=True)
    keys["market-s"].append(market.build("office", "clean", str(d), D=market.OFFICE_B, targets=SETS["market-s"]["skills"]))
    d = out / "regional-s"
    d.mkdir(exist_ok=True)
    for var, plan in (("defects", plans.S_defects()), ("clean", None), ("unresolved", plans.S_unresolved())):
        keys["regional-s"].append(regional.build("S", var, str(d), plan, targets=SETS["regional-s"]["skills"]))
    d = out / "regional-h"
    d.mkdir(exist_ok=True)
    for var, plan in (("defects", plans.H_defects()), ("clean", None), ("edge", plans.H_edge())):
        keys["regional-h"].append(regional.build("H", var, str(d), plan, targets=SETS["regional-h"]["skills"]))
    manifest = {"note": "Made-up sample reports. Nothing here is real client, property or vendor data. Regenerate with build_fixtures.py.",
                "sets": {}}
    for s, info in SETS.items():
        manifest["sets"][s] = {"role": info["role"], "purpose": info["purpose"], "skills": info["skills"], "files": [
            {"file": f"{info['dir']}/{k['fixture']}", "key": f"{info['dir']}/{k['fixture'].rsplit('.', 1)[0]}.key.json", "sha256": k["sha256"],
             "bytes": (out / info["dir"] / k["fixture"]).stat().st_size, "variant": k["fixture"].rsplit("-", 1)[-1].split(".")[0],
             "planted": len(k["planted"]), "decoys": len(k["decoys"])} for k in keys[s]]}
    (out / "MANIFEST.json").write_text(json.dumps(manifest, indent=1) + "\n", encoding="utf-8")
    cdir = out / "cases"
    cdir.mkdir(exist_ok=True)
    for skill, doc in cases_mod.all_cases(keys, SETS).items():
        (cdir / f"{skill}.json").write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return manifest


def parts(path: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(path) as z:
        return {n: z.read(n) for n in z.namelist()}


def _strip(x):
    """Drop fields that follow the compressed bytes (hash, size) so a different zlib version does not count as a difference."""
    if isinstance(x, dict):
        return {k: _strip(v) for k, v in x.items() if k not in ("sha256", "bytes")}
    if isinstance(x, list):
        return [_strip(v) for v in x]
    return x


HAND_WRITTEN = {"README.md", "build_fixtures.py", "attach_cases.py"}


def _png_pixels(data: bytes):
    """(IHDR, decompressed pixel data) of a PNG, so two files with the same picture but different zlib output compare equal."""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    pos, ihdr, idat = 8, b"", b""
    while pos + 8 <= len(data):
        n = int.from_bytes(data[pos:pos + 4], "big")
        kind, body = data[pos + 4:pos + 8], data[pos + 8:pos + 8 + n]
        if kind == b"IHDR":
            ihdr = body
        elif kind == b"IDAT":
            idat += body
        pos += 12 + n
    try:
        return ihdr, zlib.decompress(idat)
    except zlib.error:
        return None


def _same_part(name: str, a: bytes, b: bytes) -> bool:
    if name.endswith(".png"):
        pa = _png_pixels(a)
        return pa is not None and pa == _png_pixels(b)
    return a == b


def check(out: Path) -> list[str]:
    """Compare a fresh build with the committed files.

    Word parts are compared one by one, PNG parts by their decoded pixels (zlib versions differ in the compressed bytes), and any file under `out`
    that the generator did not produce (apart from the generator, the README and attach_cases.py) is reported as unexpected."""
    problems = []
    with tempfile.TemporaryDirectory() as t:
        fresh = Path(t)
        build_all(fresh)
        made = {f.relative_to(fresh).as_posix() for f in fresh.rglob("*") if f.is_file()}
        for f in sorted(fresh.rglob("*")):
            if f.is_dir():
                continue
            rel = f.relative_to(fresh)
            old = out / rel
            if not old.exists():
                problems.append(f"missing: {rel}")
            elif f.suffix == ".docx":
                a, b = parts(f), parts(old)
                if a.keys() != b.keys() or any(not _same_part(k, a[k], b[k]) for k in a):
                    problems.append(f"differs: {rel}")
            elif f.name.endswith(".key.json") or f.name == "MANIFEST.json":
                if _strip(json.loads(f.read_text())) != _strip(json.loads(old.read_text())):
                    problems.append(f"differs: {rel}")
            elif f.read_bytes() != old.read_bytes():
                problems.append(f"differs: {rel}")
        for f in sorted(out.rglob("*")):
            rel = f.relative_to(out)
            if not f.is_file() or rel.parts[0] in ("_fx", "__pycache__") or "__pycache__" in rel.parts:
                continue
            if rel.as_posix() not in made and rel.as_posix() not in HAND_WRITTEN:
                problems.append(f"unexpected file the generator did not produce: {rel}")
    return problems


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    if a.check:
        probs = check(HERE)
        print("\n".join(probs) or "committed files match a fresh build")
        sys.exit(1 if probs else 0)
    for s in ("market", "market-s", "regional-s", "regional-h", "cases"):
        shutil.rmtree(HERE / s, ignore_errors=True)
    m = build_all(HERE)
    print(json.dumps({s: len(v["files"]) for s, v in m["sets"].items()}))
