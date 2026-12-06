"""The JSON Schemas for an env's values files (schema/*.schema.json, and a feature's settings
schema in its own folder). A schema is the one home of its file's shape: keys, types, patterns and
defaults. Its errors are the validator's own."""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from jarvis.paths import PRODUCT_ROOT

SCHEMA_DIR = PRODUCT_ROOT / "schema"
CLUSTER_VARS = "cluster-vars"


@cache
def schema(name: str | Path) -> dict[str, Any]:
    """schema/<name>.schema.json, or the schema file at a path (a feature's)."""
    path = name if isinstance(name, Path) else SCHEMA_DIR / f"{name}.schema.json"
    return json.loads(path.read_text(encoding="utf-8"))


@cache
def _validator(name: str | Path) -> Draft202012Validator:
    Draft202012Validator.check_schema(schema(name))
    return Draft202012Validator(schema(name))


@cache
def _key_validator(key: str) -> Draft202012Validator:
    return Draft202012Validator(schema(CLUSTER_VARS)["properties"][key])


def cluster_var_ok(key: str, value: Any) -> bool:
    """The schema's rule for one cluster-vars key, for the guards that act on a value before an
    env's files are read or written."""
    return _key_validator(key).is_valid(value)


def env_name_ok(name: str) -> bool:
    return cluster_var_ok("jarvis_env", name)


def defaults(name: str | Path) -> dict[str, Any]:
    """Each top-level key's default, as the schema states it."""
    return {key: spec["default"] for key, spec in schema(name)["properties"].items() if "default" in spec}


def problems(name: str | Path, data: Any, rel_path: str) -> list[str]:
    """Each way data breaks schema <name>, as '<rel_path>: <where>: <message>'."""
    return [
        f"{rel_path}: {'.'.join(map(str, error.absolute_path)) or '(top level)'}: {error.message}"
        for error in sorted(_validator(name).iter_errors(data), key=lambda item: list(map(str, item.absolute_path)))
    ]
