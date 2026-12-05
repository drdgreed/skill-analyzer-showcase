"""Configuration for a skill-analyzer library root (config.yaml)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field, asdict
from pathlib import Path

import yaml

DEFAULTS = {
    # Model tiers map a role to a model alias the `claude` CLI accepts. Edit when the lineup changes.
    "tiers": {"fast": "haiku", "strong": "sonnet", "executor": "sonnet"},
    # Repetitions per case and configuration (Design: default 3, at least 3 for a verdict).
    "runs_per_case": 3,
    # Spend cap in US dollars for one analyzer run (one skill). $25 approved by the owner for full runs on 18 Nov 2026.
    "spend_cap_usd": 25.0,
    # Exact token counting by differencing headless runs; falls back to an estimate when false or unavailable.
    "exact_token_counts": True,
    "claude_binary": "claude",
    "max_workers": 3,
    "case_timeout_seconds": 600,
    "case_max_turns": 20,
    # Hard ceiling for one test run, enforced by the CLI itself, so a runaway case cannot drain the cap.
    "run_budget_usd": 0.75,
    # Repetitions per trigger query and configuration (the rubric's A3 protocol says 3).
    "trigger_runs": 3,
    # Hook settings for the test-run guard. "block" makes a crashed or timed-out guard deny the tool call
    # (needs Claude Code 2.1.295 or later; `doctor --live` proves it on your machine).
    "hook_on_failure": "block",
    "hook_timeout_seconds": 10,
    # Company domains that must never appear in a recorded stand-in or synthetic test data.
    "blocked_domains": ["example-firm.com", "examplefirm.com"],
    # Optional pins: alias -> the model id a run must resolve to. Runs record what they resolved to either way.
    "model_pins": {},
    # Rubric file (markdown) the analyzer scores against. Relative paths are taken from the library root.
    "rubric_path": "rubric/skill-review-rubric.md",
    # A drafted improvement may not cost more than this multiple of the original's tokens per run without a person deciding.
    "max_cost_ratio": 1.5,
    # Model tiers swept by `tiers` (aliases or ids).
    "sweep_tiers": ["haiku", "sonnet", "opus"],
}


@dataclass
class Config:
    root: Path
    tiers: dict = field(default_factory=lambda: dict(DEFAULTS["tiers"]))
    runs_per_case: int = DEFAULTS["runs_per_case"]
    spend_cap_usd: float = DEFAULTS["spend_cap_usd"]
    exact_token_counts: bool = DEFAULTS["exact_token_counts"]
    claude_binary: str = DEFAULTS["claude_binary"]
    max_workers: int = DEFAULTS["max_workers"]
    case_timeout_seconds: int = DEFAULTS["case_timeout_seconds"]
    case_max_turns: int = DEFAULTS["case_max_turns"]
    run_budget_usd: float = DEFAULTS["run_budget_usd"]
    trigger_runs: int = DEFAULTS["trigger_runs"]
    hook_on_failure: str = DEFAULTS["hook_on_failure"]
    hook_timeout_seconds: int = DEFAULTS["hook_timeout_seconds"]
    blocked_domains: list = field(default_factory=lambda: list(DEFAULTS["blocked_domains"]))
    model_pins: dict = field(default_factory=dict)
    rubric_path: str = DEFAULTS["rubric_path"]
    max_cost_ratio: float = DEFAULTS["max_cost_ratio"]
    sweep_tiers: list = field(default_factory=lambda: list(DEFAULTS["sweep_tiers"]))

    @property
    def library_dir(self) -> Path:
        return self.root / "library"

    @property
    def runs_dir(self) -> Path:
        return self.root / "runs"

    @property
    def approved_dir(self) -> Path:
        return self.root / "approved"

    @property
    def rubric_file(self) -> Path:
        p = Path(self.rubric_path).expanduser()
        return p if p.is_absolute() else self.root / p

    def model(self, tier: str) -> str:
        return self.tiers.get(tier, tier)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["root"] = str(self.root)
        return d


def load_config(root: str | os.PathLike) -> Config:
    root = Path(root).expanduser().resolve()
    data: dict = {}
    path = root / "config.yaml"
    if path.exists():
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    merged = {**DEFAULTS, **{k: v for k, v in data.items() if k in DEFAULTS}}
    merged["tiers"] = {**DEFAULTS["tiers"], **(data.get("tiers") or {})}
    return Config(root=root, **merged)


def init_root(root: str | os.PathLike) -> Config:
    """Create the folder layout and a default config.yaml if missing."""
    root = Path(root).expanduser().resolve()
    for sub in ("library", "runs", "approved", "rubric"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    path = root / "config.yaml"
    if not path.exists():
        path.write_text(
            "# skill-analyzer configuration. Tiers map a role to a model alias.\n"
            + yaml.safe_dump(DEFAULTS, sort_keys=False),
            encoding="utf-8",
        )
    return load_config(root)
