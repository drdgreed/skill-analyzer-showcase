"""Load and apply the JSON Schemas that define the data contracts between stages."""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

import jsonschema

SCHEMA_DIR = Path(__file__).parent / "schemas"
NAMES = ("manifest", "profile", "cost_card", "recommendations", "test_plan", "equivalence")


@lru_cache(maxsize=None)
def load_schema(name: str) -> dict:
    if name not in NAMES:
        raise KeyError(f"unknown schema {name!r}")
    return json.loads((SCHEMA_DIR / f"{name}.schema.json").read_text(encoding="utf-8"))


def validate(name: str, obj) -> None:
    """Raise jsonschema.ValidationError with a readable path if obj does not match."""
    jsonschema.Draft202012Validator(load_schema(name)).validate(obj)


def errors(name: str, obj) -> list[str]:
    v = jsonschema.Draft202012Validator(load_schema(name))
    return [f"{'/'.join(map(str, e.absolute_path)) or '<root>'}: {e.message}" for e in v.iter_errors(obj)]
