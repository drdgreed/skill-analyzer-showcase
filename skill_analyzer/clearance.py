"""Per-skill clearance for live connector test runs.

Test runs replay recorded stand-ins by default because a live connector run sends real tenant data through a
path that is not covered by zero data retention. Only the AI Governance Board's process can clear a skill for
live use; this file records that decision (who, when, reference) and the analyzer refuses live runs without it.
"""
from __future__ import annotations

import time
from pathlib import Path

import yaml

from .config import Config


class ClearanceRefused(RuntimeError):
    pass


def _path(cfg: Config) -> Path:
    return cfg.root / "clearance.yaml"


def load(cfg: Config) -> dict:
    p = _path(cfg)
    return (yaml.safe_load(p.read_text(encoding="utf-8")) or {}) if p.exists() else {}


def record(cfg: Config, skill: str, board_ref: str, approved_by: str, scope: str = "read-only live connectors") -> dict:
    if not board_ref.strip() or not approved_by.strip():
        raise ClearanceRefused("a clearance needs the board reference and the name of who cleared it")
    data = load(cfg)
    data[skill] = {"board_ref": board_ref.strip(), "approved_by": approved_by.strip(), "scope": scope,
                   "recorded": time.strftime("%Y-%m-%d")}
    _path(cfg).write_text("# Live-connector clearances. Absence means replay stand-ins only.\n" + yaml.safe_dump(data, sort_keys=True),
                          encoding="utf-8")
    return data[skill]


def live_allowed(cfg: Config, skill: str) -> bool:
    return skill in load(cfg)


def require(cfg: Config, skill: str) -> dict:
    c = load(cfg).get(skill)
    if not c:
        raise ClearanceRefused(
            f"'{skill}' has no clearance for live connector runs. Test runs use recorded stand-ins. If the AI Governance "
            f"Board has cleared this skill, record it with: skill-analyzer clearance {skill} --root {cfg.root} --ref <board ref> --by <name>")
    return c
